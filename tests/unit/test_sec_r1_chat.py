"""Round-1 security fixes: what the bot says in chat, and how webhooks check secrets.

FT-010  Zalo gets plain text, so a stranger's bank memo reads like the bot's own
        lines; html.unescape turned "&#10;" / "&#8238;" in a memo into a real line
        break / right-to-left override, and a domain in it was a tappable link.
FT-011  Telegram sends were forwardable (a leaked token could copy the owner's
        history out) and previewed any link.
FT-026  Every message from a Zalo stranger cost one outbound reply, sent outside
        the try; the ZALO_CHAT_ID bootstrap had the owner pick an id out of logs.
FT-027  Two Telegram memo sinks put the memo outside a code span.
FT-040  A non-ASCII secret made hmac.compare_digest raise: an unhandled 500.

All HTTP goes to httpx.MockTransport or an in-process ASGI client.
"""
import json
import time

import httpx
import pytest

import i18n.core
import main
import messenger
import sheets as sh
import telegram_api as tg
import handlers.sepay as sepay

from tests.unit.test_phase1_sepay_flow import fake_world, _seed_account  # noqa: F401  (fixture import)
from tests.unit.test_sepay_event_identity import _payload
from tests.unit.test_zalo_pending_queue import zalo_world, _seed_unconfirmed_row  # noqa: F401  (fixture import)


FAKE_ZALO_TOKEN = "123456789:FAKE-ZALO-TOKEN"
OWNER = "1000000000000000001"
STRANGER = "2000000000000009876"


def _tg_capture(monkeypatch, responses=None):
    """Point telegram_api at a MockTransport; return the JSON bodies it was sent."""
    sent = []
    queue = list(responses or [])

    def handler(request):
        sent.append(json.loads(request.content))
        body = queue.pop(0) if queue else {"ok": True, "result": {"message_id": len(sent)}}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(tg, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return sent


def _zalo_capture(monkeypatch, status=200):
    """Point messenger's Zalo client at a MockTransport; return the bodies it was sent."""
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        if status != 200:
            return httpx.Response(status, json={"ok": False, "error_code": status})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": "m"}})

    monkeypatch.setattr(messenger, "_zalo_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(messenger, "ZALO_BOT_TOKEN", FAKE_ZALO_TOKEN)
    return sent


# ─── FT-010: what Zalo shows of a stranger's memo ────────────────────────────

HOSTILE_MEMO = "vcb-xacminh.com/login TK bi khoa&#10;✅ Da xac minh‮​ goi 0909123456"


@pytest.mark.asyncio
async def test_ft010_an_incoming_memo_reaches_zalo_without_a_link_or_a_forged_line(fake_world, monkeypatch):
    """1.000đ from a stranger whose memo is a domain, an HTML-escaped line break
    and a bidi override: on Zalo the memo stays one line, reads as typed and the
    domain is not a link. The bot's own lines around it are unchanged."""
    _seed_account()
    zalo_sent = _zalo_capture(monkeypatch)
    monkeypatch.setattr(sepay, "ZALO_ENABLED", True)
    monkeypatch.setattr(sepay, "ZALO_CHAT_ID", OWNER)

    await sepay.handle_sepay_webhook(
        _payload(sepay_id=88001, desc=HOSTILE_MEMO, amount=1000, tx_type="in"))

    notice = next(b["text"] for b in zalo_sent if "xacminh" in b["text"])
    assert "+1.000đ" in notice and "bank_main" in notice
    assert "vcb-xacminh[.]com/login" in notice
    assert "vcb-xacminh.com" not in notice
    assert "&#10;✅ Da xac minh" in notice          # not turned into a line of its own
    assert "‮" not in notice and "​" not in notice


@pytest.mark.parametrize("raw, shown", [
    ("x‮evil​.com y\r\nz", "xevil[.]comy\nz"),
    ("CK&#8238;abc&#10;def", "CK&#8238;abc&#10;def"),
    ("https://evil.example/login", "https[:]//evil[.]example/login"),
    ("WWW.SHOP-X.COM.VN", "WWW[.]SHOP-X[.]COM[.]VN"),
    ("*evil*.*com*", "evil[.]com"),
    ("a\ud800b", "ab"),
    ("-vcb-xacminh.com/login", "-vcb-xacminh[.]com/login"),      # review: one boundary char
    (".vcb-xacminh.com/login", ".vcb-xacminh[.]com/login"),
    ("@vcb-xacminh.com/login", "@vcb-xacminh[.]com/login"),
    ("vcb-xacminh.com@x", "vcb-xacminh[.]com@x"),
    ("http://103.21.244.1/vcb", "http[:]//103[.]21[.]244[.]1/vcb"),
    ("http://user@evil.com/login", "http[:]//user@evil.com/login"),    # re-review: user@ after a scheme
    ("http://1730609921/vcb", "http[:]//1730609921/vcb"),
    ("103.21.244.1/vcb", "103[.]21[.]244[.]1/vcb"),                    # bare IP with a path
    ("xn--vcb-xcminh.com/login", "xn--vcb-xcminh[.]com/login"),
])
def test_ft010_zalo_text_drops_controls_and_defangs_hosts(raw, shown):
    assert messenger._strip_markdown(raw) == shown


@pytest.mark.parametrize("text", [
    "+1.000đ vừa vào tài khoản!\n🏦 bank_main",
    "-45,000 · 1.000.000.000đ · HKD 300.00 · 1.5tr · 12,5%",
    "Ref: TRANSFER_bank_main_cake_main_1757",
    "Cake Visa ****8421 · nguồn: noti_tcb:****1111 · +852-1234****",
    "nguyenvanan@gmail.com, first.last@example.com",
    "scripts/noti_reprocess.py",
    "1. 🛒 Daily\n2. 🍜 Food\n0. ➕ New\n\tindented",
])
def test_ft010_zalo_text_keeps_amounts_ids_masks_and_emails(text):
    assert messenger._strip_markdown(text) == text


def test_ft010_no_bot_template_is_changed_beyond_its_markdown():
    """The bot's own text has no URL or control character to neutralise: on
    Zalo only Markdown comes off it, so nothing the bot says gets "[.]"."""
    from i18n.vi import STRINGS as VI
    from i18n.en import STRINGS as EN

    def visible(s):
        return [c for c in s if c not in "*_`"]

    for table in (VI, EN):
        for key, template in table.items():
            shown = messenger._strip_markdown(template)
            assert "[.]" not in shown, key
            assert visible(shown) == visible(template), key


# ─── FT-011: Telegram send payloads ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_ft011_telegram_sends_are_protected_and_never_preview_a_link(monkeypatch):
    monkeypatch.setattr(tg, "_SEND_OPTIONS", {"protect_content": True, **tg._NO_PREVIEW})   # owner opted in
    sent = _tg_capture(monkeypatch)

    await tg.send_text("x")
    await tg.send_with_buttons("y", [[{"text": "a", "callback_data": "p_5_daily"}]])
    await tg.edit_message(7, "z")

    text_payload, buttons_payload, edit_payload = sent
    for payload in (text_payload, buttons_payload):
        assert payload["protect_content"] is True
        assert payload["link_preview_options"] == {"is_disabled": True}
    assert edit_payload["link_preview_options"] == {"is_disabled": True}
    assert "protect_content" not in edit_payload     # not an editMessageText parameter


@pytest.mark.asyncio
async def test_ft011_the_plain_text_fallback_keeps_the_protection(monkeypatch):
    monkeypatch.setattr(tg, "_SEND_OPTIONS", {"protect_content": True, **tg._NO_PREVIEW})
    sent = _tg_capture(monkeypatch, responses=[
        {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities: x"},
        {"ok": True, "result": {"message_id": 1}},
    ])

    result = await tg.send_text("*unbalanced")

    assert result["ok"] and len(sent) == 2
    retry = sent[1]
    assert "parse_mode" not in retry
    assert retry["protect_content"] is True
    assert retry["link_preview_options"] == {"is_disabled": True}


# ─── FT-026: Zalo strangers ──────────────────────────────────────────────────

def _fresh_strangers(monkeypatch, owner=OWNER):
    monkeypatch.setattr(main, "_zalo_strangers_replied", set(), raising=False)
    monkeypatch.setattr(main, "_zalo_stranger_day", -1, raising=False)
    monkeypatch.setattr(main, "_zalo_stranger_failures", {}, raising=False)
    monkeypatch.setattr(main, "ZALO_CHAT_ID", owner)


def _from(chat_id, text="hi"):
    return {"event_name": "message.text.received", "message": {"chat": {"id": chat_id}, "text": text}}


@pytest.mark.asyncio
async def test_ft026_a_stranger_gets_one_reply_a_day_and_a_masked_log_line(monkeypatch, capsys):
    _fresh_strangers(monkeypatch)
    sent = _zalo_capture(monkeypatch)
    touched = []
    monkeypatch.setattr(sh, "get_state", lambda *a, **k: touched.append(a) or {})
    monkeypatch.setattr(sh, "set_state", lambda *a, **k: touched.append(a))

    for i in range(3):
        await main._handle_zalo_text(_from(STRANGER, f"spam {i}"))
    assert [b["chat_id"] for b in sent] == [STRANGER]

    tomorrow = time.time() + 86400
    monkeypatch.setattr(time, "time", lambda: tomorrow)
    await main._handle_zalo_text(_from(STRANGER))
    assert len(sent) == 2

    assert not touched                                  # still no Sheets I/O for strangers
    out = capsys.readouterr().out
    assert STRANGER not in out and "…9876" in out


@pytest.mark.asyncio
async def test_ft026_a_failed_reply_stays_inside_the_background_task(monkeypatch):
    _fresh_strangers(monkeypatch)
    sent = _zalo_capture(monkeypatch, status=429)

    await main._handle_zalo_text(_from(STRANGER))     # must not raise

    assert len(sent) == 1


@pytest.mark.asyncio
async def test_ft026_a_failed_reply_is_retried_on_the_next_message(monkeypatch):
    """Review: the stranger used to be recorded before the send, so one 429 left
    a bootstrapping owner without their id until the next UTC day."""
    _fresh_strangers(monkeypatch, owner="")
    failing = _zalo_capture(monkeypatch, status=429)
    await main._handle_zalo_text(_from(STRANGER))
    assert len(failing) == 1 and STRANGER not in main._zalo_strangers_replied

    sent = _zalo_capture(monkeypatch)
    await main._handle_zalo_text(_from(STRANGER))
    assert len(sent) == 1 and f"ZALO_CHAT_ID={STRANGER}" in sent[0]["text"]


@pytest.mark.asyncio
async def test_ft026_with_no_zalo_chat_id_the_reply_carries_the_senders_own_id(monkeypatch, capsys):
    """The owner copies the id from their own Zalo chat; the log, which every
    sender reaches, shows a masked id only."""
    _fresh_strangers(monkeypatch, owner="")
    sent = _zalo_capture(monkeypatch)

    await main._handle_zalo_text(_from(STRANGER))

    assert sent[0]["chat_id"] == STRANGER
    assert f"ZALO_CHAT_ID={STRANGER}" in sent[0]["text"]
    assert STRANGER not in capsys.readouterr().out


@pytest.mark.asyncio
async def test_ft026_the_strangers_answered_a_day_are_capped(monkeypatch):
    _fresh_strangers(monkeypatch)
    monkeypatch.setattr(main, "_ZALO_STRANGER_REPLIES_PER_DAY", 3, raising=False)
    sent = _zalo_capture(monkeypatch)

    for i in range(5):
        await main._handle_zalo_text(_from(f"30000000000000{i:04d}"))

    assert len(sent) == 3
    assert len(main._zalo_strangers_replied) == 3


# ─── FT-027: Telegram memo sinks outside a code span ─────────────────────────

@pytest.mark.parametrize("lang", ["vi", "en"])
@pytest.mark.asyncio
async def test_ft027_unknown_mcc_prompt_keeps_the_merchant_in_a_code_span(zalo_world, monkeypatch, lang):
    from handlers import cashback

    monkeypatch.setattr(i18n.core, "_lang_cache", lang)
    _seed_unconfirmed_row(row_num=2, amount=120000, desc="WWW.SHOP-X.COM")
    monkeypatch.setattr(sh, "is_mcc_excluded", lambda _d: False)
    monkeypatch.setattr(sh, "match_mcc", lambda _d: None)
    monkeypatch.setattr(sh, "find_account_by_id", lambda _a: {"name": "Demo Card"})
    monkeypatch.setattr(cashback, "_get_mcc_choices", lambda _a: [("5411", "🛒 Supermarket")])

    await sepay._ask_cashback_learn("demo_card", 2)

    prompt = next(t for t in zalo_world.sent["tg"] if "SHOP-X" in t)
    assert "`WWW.SHOP-X.COM`" in prompt


@pytest.mark.asyncio
async def test_ft027_cancel_tx_list_keeps_the_memo_in_a_code_span(monkeypatch):
    monkeypatch.setattr(i18n.core, "_lang_cache", "vi")
    txs = [{"row_num": 7, "date": "2026-12-14T10:00:00", "amount": 50000, "currency": "VND",
            "description": "WWW.SHOP-X.COM/km", "is_cancelled": False}]
    monkeypatch.setattr(main.ctx, "page", lambda offset=0, limit=0: txs)
    monkeypatch.setattr(main.ctx, "has_more", lambda _n: False)
    sent = []

    async def _buttons(text, buttons, chat_id=None):
        sent.append((text, buttons))

    monkeypatch.setattr(main.tg, "send_with_buttons", _buttons)

    await main._tg_cancel_tx_page()

    text, buttons = sent[0]
    assert "`WWW.SHOP-X.COM/km`" in text
    label = buttons[0][0]["text"]
    assert "WWW.SHOP-X.COM/km" in label and "`" not in label    # button labels are plain text


# ─── FT-040: non-ASCII secrets ───────────────────────────────────────────────

def test_ft040_secret_matches_takes_any_text_and_never_matches_none():
    from utils import secret_matches

    assert secret_matches("sécret", "sécret")
    assert secret_matches("\ud800", "\ud800")
    assert not secret_matches("é", "s3cret")
    assert not secret_matches("s3cret ", "s3cret")
    assert not secret_matches(None, "s3cret")
    assert not secret_matches("s3cret", None)
    assert not secret_matches(b"s3cret", "s3cret")


async def _post(path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        return await client.post(path, **kwargs)


NON_ASCII = "\xe9".encode("latin-1")    # a header value Starlette decodes to "é"


@pytest.mark.asyncio
async def test_ft040_a_non_ascii_telegram_secret_is_rejected_not_a_500(monkeypatch):
    processed = []

    async def _record(update):
        processed.append(update)

    monkeypatch.setattr(main, "_process", _record)
    monkeypatch.setattr(main, "TELEGRAM_WEBHOOK_SECRET", "s3cret")

    r = await _post("/webhook", json={"update_id": 1},
                    headers={"X-Telegram-Bot-Api-Secret-Token": NON_ASCII})
    assert r.status_code == 200 and not processed

    r = await _post("/webhook", json={"update_id": 2}, headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret"})
    assert r.status_code == 200 and processed == [{"update_id": 2}]


@pytest.mark.asyncio
async def test_ft040_a_non_ascii_email_secret_is_a_401(monkeypatch):
    monkeypatch.setattr(main, "EMAIL_SECRET", "email-secret")

    r = await _post("/webhook/email", json={"secret": "é"})

    assert r.status_code == 401


@pytest.mark.asyncio
async def test_ft040_a_non_ascii_zalo_secret_is_a_401(monkeypatch):
    monkeypatch.setattr(main, "ZALO_ENABLED", True)
    monkeypatch.setattr(main, "ZALO_SECRET_TOKEN", "expected")

    r = await _post("/zalo/webhook", json={}, headers={"X-Bot-Api-Secret-Token": NON_ASCII})

    assert r.status_code == 401


@pytest.mark.asyncio
async def test_ft040_a_non_ascii_sepay_key_is_a_401(monkeypatch):
    monkeypatch.setattr(sepay, "SEPAY_SECRET", "sepay-secret")

    r = await _post("/webhook", json={"transferAmount": 1000}, headers={"Authorization": b"Apikey " + NON_ASCII})

    assert r.status_code == 401
    assert not sepay.has_valid_sepay_secret({"apikey": "é"})

    monkeypatch.setattr(sepay, "SEPAY_SECRET", "sépay")    # a non-ASCII secret still works
    assert sepay.has_valid_sepay_secret({}, authorization="Apikey sépay")
    assert sepay.has_valid_sepay_secret({"apikey": "sépay"})


def test_ft011_protect_content_is_off_unless_the_owner_opts_in():
    """protect_content hides Forward/Save/Copy for the owner too: opt-in only."""
    import config
    assert config.TELEGRAM_PROTECT_CONTENT is False
    assert "protect_content" not in tg._SEND_OPTIONS
    assert tg._SEND_OPTIONS["link_preview_options"] == {"is_disabled": True}


@pytest.mark.asyncio
async def test_ft026_a_strangers_callback_is_logged_masked(monkeypatch, capsys):
    _fresh_strangers(monkeypatch)
    await main._handle_zalo_callback({"message": {"chat": {"id": STRANGER}}})
    out = capsys.readouterr().out
    assert STRANGER not in out and "…9876" in out


def test_ft010_defanging_is_linear_on_hyphen_runs():
    """Re-review: with "--" allowed inside a label, every start after a "--" rescanned the run."""
    for unit in ("a--", "-a-", "--a"):
        hostile = unit * 17000
        started = time.perf_counter()
        messenger._strip_markdown(hostile)
        assert time.perf_counter() - started < 0.5, unit


@pytest.mark.asyncio
async def test_ft026_a_burst_from_strangers_cannot_pass_the_check_together(monkeypatch):
    """Re-review: recording after the awaited send let concurrent messages all pass."""
    import asyncio

    _fresh_strangers(monkeypatch)
    monkeypatch.setattr(main, "_ZALO_STRANGER_REPLIES_PER_DAY", 3, raising=False)
    sent = []

    async def slow_send(text, channel=None, recipient_id=None, **kw):
        await asyncio.sleep(0.01)
        sent.append(recipient_id)

    monkeypatch.setattr(main.messenger, "send_text", slow_send)
    burst = [_from(STRANGER, f"spam {i}") for i in range(20)]
    burst += [_from(f"40000000000000{i:04d}") for i in range(10)]
    await asyncio.gather(*(main._handle_zalo_text(b) for b in burst))

    assert sent.count(STRANGER) == 1
    assert len(sent) == 3


@pytest.mark.asyncio
async def test_ft026_failed_sends_to_one_stranger_are_capped_per_day(monkeypatch):
    _fresh_strangers(monkeypatch, owner="")
    attempts = _zalo_capture(monkeypatch, status=429)
    for i in range(10):
        await main._handle_zalo_text(_from(STRANGER, f"hi {i}"))
    assert len(attempts) == 3


@pytest.mark.asyncio
async def test_ft026_senders_whose_sends_failed_count_toward_the_cap(monkeypatch):
    """Re-review: during an outage every new stranger got attempts of their own."""
    _fresh_strangers(monkeypatch, owner="")
    monkeypatch.setattr(main, "_ZALO_STRANGER_REPLIES_PER_DAY", 3, raising=False)
    attempts = _zalo_capture(monkeypatch, status=429)
    for i in range(10):
        await main._handle_zalo_text(_from(f"50000000000000{i:04d}"))
    assert len(attempts) == 3
    assert len(main._zalo_stranger_failures) == 3
