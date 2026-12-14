"""Security round 1, slice E: the e-mail ingest (FT-006, FT-007, FT-016, FT-029, FT-033, FT-035, FT-038).

Every body here is synthetic, shaped like the repo's realistic fixtures (tests/unit/test_cake_cancellation.py,
tests/unit/test_security_boundaries.py). Sender text, memos and merchant names are attacker-written unless the
test says otherwise.
"""
import time
from datetime import datetime, timedelta

import pytest
import pytz
from freezegun import freeze_time

import config
import main
import sheets as sh
from config import SHEETS as S
import handlers.sepay as sepay
from handlers import email_parser as ep
from handlers import email_unparsed, noti_alerts
from handlers.parse_utils import find_ref_code

TZ = pytz.timezone("Asia/Ho_Chi_Minh")
CAKE = "no-reply@cake.vn"
SUBJ_OK = "[CAKE] Thông báo giao dịch qua thẻ Cake thành công"
SUBJ_CANCEL = "[CAKE] Thông báo giao dịch qua thẻ Cake bị huỷ"
SUBJ_ACCT = "[CAKE] Thông báo biến động số dư"
MERCHANT = "Grab* A-9QMTIBSWW36WAV 00 VN"
FWD = ("fyi\n\n---------- Forwarded message ---------\nFrom: Cake <no-reply@cake.vn>\n"
       "Date: Mon, 14 Dec 2026\nSubject: x\n\n")
FORWARDER = "your-forwarder@gmail.com"

GMAIL_PASS = (
    "mx.google.com;\r\n       dkim=pass header.i=@cake.vn header.s=selector1 header.b=Ab1Cd2Ef;\r\n"
    "       spf=pass (google.com: domain of no-reply@cake.vn designates 203.0.113.5 as permitted sender)"
    " smtp.mailfrom=no-reply@cake.vn;\r\n"
    "       dmarc=pass (p=QUARANTINE sp=QUARANTINE dis=NONE) header.from=cake.vn"
)
GMAIL_SPOOF = (
    "mx.google.com;\r\n       dkim=pass header.i=@evil.example header.s=s1 header.b=Zz9Yy8Xx;\r\n"
    "       spf=pass (google.com: domain of bounce@evil.example designates 198.51.100.7 as permitted sender)"
    " smtp.mailfrom=bounce@evil.example;\r\n"
    "       dmarc=fail (p=NONE sp=NONE dis=NONE) header.from=cake.vn"
)


def card_body(when: datetime, status: str = "Thành công", amount: str = "18.000 đ", merchant: str = MERCHANT,
              gd: str = "Thanh toán thẻ qua ECOM") -> str:
    return ("Kính gửi Quý khách NGUYEN VAN A\nCám ơn Quý khách đã sử dụng sản phẩm dịch vụ của Cake.\n"
            f"Thông tin giao dịch\nSố thẻ: ••1234\nGiao dịch: {gd}\nGiá trị: {amount}\n"
            f"Vào lúc: {when.strftime('%H:%M %d/%m/%Y')}\nTại: {merchant}\n"
            f"Nguồn tiền: Tài khoản tín dụng\nTình trạng: {status}\n")


def acct_body(when: datetime, memo: str, amount: str = "+1.000đ") -> str:
    return (f"{amount}\nSố dư: 5.000.000đ\nTừ: TRAN VAN B\nNội dung: {memo}\n"
            f"Lúc: {when.strftime('%d/%m/%Y %H:%M')}\n")


def _ago(**kw) -> datetime:
    return (datetime.now(TZ) - timedelta(**kw)).replace(second=0, microsecond=0)


@pytest.fixture(autouse=True)
def _fresh_unparsed_budget():
    email_unparsed.reset()
    yield
    email_unparsed.reset()


@pytest.fixture
def world(monkeypatch, fake_ss):
    ws = fake_ss.add_worksheet(S.TRANSACTIONS)
    ws.update("A1:U1", [["ID", "Date", "C", "D", "E", "Description", "Type", "Amount", "Ref", "Cumulative",
                         "ParentCat", "SubCat", "IsDaily", "Confirmed", "Month", "Currency", "account_id",
                         "tx_type", "linked_tx_row", "ledger_applied", "account_source_key"]])
    fake_ss.add_worksheet(S.BUDGET_CONFIG).update("A1:H1", [["Month", "Bucket", "Name", "Allocated", "DailyCap",
                                                             "Active", "Source", "X"]])
    sh.invalidate_buckets_cache()
    fake_ss.add_worksheet(S.BOT_STATE).update("A1:C1", [["chat_id", "state", "updated"]])
    sh.invalidate_cashback_caches()
    sh._ensure_excluded_events_tab()

    import telegram_api as tg
    sent: list[str] = []

    async def _send_text(text, *a, **k):
        sent.append(text)
        return {"ok": True, "result": {"message_id": 1}}

    async def _noop(*a, **k):
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(tg, "send_text", _send_text)
    monkeypatch.setattr(tg, "send_with_buttons", _send_text)
    for n in ("edit_message", "delete_message", "answer_callback"):
        monkeypatch.setattr(tg, n, _noop)

    async def _deliver(kind, text):
        sent.append(text)
        return True

    monkeypatch.setattr(noti_alerts, "_deliver", _deliver)
    # A developer's environment must not move the windows these tests rely on.
    monkeypatch.setattr(sepay, "INGESTION_START_AT", "")
    monkeypatch.setattr(sepay, "EMAIL_TX_MAX_AGE_MINUTES", 7 * 24 * 60)
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", 7 * 24 * 60)
    monkeypatch.setattr(config, "EMAIL_AUTH_MODE", "log", raising=False)
    monkeypatch.setattr(config, "EMAIL_FORWARDERS", {}, raising=False)
    monkeypatch.setattr(sepay, "_future_dated_alerted_on", None, raising=False)
    sh.add_account(account_id="cake_cc", name="Cake CC", acc_type="credit", currency="VND",
                   source_keys=["email_cake:cake_cc"], credit_limit=10_000_000, statement_day=18, due_day=4)
    sh.add_account(account_id="cake_main", name="Cake bank", acc_type="bank", currency="VND",
                   source_keys=["email_cake:cake_main"], starting_balance=1_000_000)
    sh.invalidate_accounts_cache()
    return {"sent": sent}


def live_rows():
    return [r for r in sh._get_tx_rows() if len(r) > 7 and str(r[7]).strip() and not sh.is_cancelled(r)]


def reasons():
    return [r[7] for r in sh._sheet(S.EXCLUDED_EVENTS).get_all_values()[1:] if len(r) > 7]


async def legit(subject, body):
    """A bank mail through the pipeline, as the trusted email path delivers it."""
    p = ep.parse_email(CAKE, subject, body, "")
    assert p is not None
    return await sepay._handle_transaction(p, trusted_email=True)


def mail(from_addr, subject, body, **extra):
    return {"from": from_addr, "subject": subject, "body": body,
            "date": datetime.now(pytz.utc).isoformat(), **extra}


# ─── FT-006: who a mail is from ─────────────────────────────────────────────

@pytest.mark.parametrize("sender", [
    "alerts@pancake.io", "x@cake.vn.evil.example", "noreply@cake-secure.example", "a@notcake.example",
])
def test_a_lookalike_domain_is_not_a_bank(sender):
    assert ep._route_by_sender(sender) is None
    assert ep.parse_email(sender, SUBJ_OK, card_body(_ago(minutes=5)), "") is None


def test_the_bank_list_is_exact_but_case_insensitive():
    assert ep._route_by_sender("No-Reply@CAKE.vn") == "cake"
    assert ep.parse_email("Cake by VPBank <No-Reply@Cake.VN>", SUBJ_OK, card_body(_ago(minutes=5)), "")


@pytest.mark.parametrize("header", [
    '"<no-reply@cake.vn>" <attacker@evil.example>',
    "<no-reply@cake.vn> <attacker@evil.example>",
    "no-reply@cake.vn <attacker@evil.example>",
    "attacker@evil.example (no-reply@cake.vn)",
])
def test_a_display_name_cannot_supply_the_bank_address(header):
    assert ep._extract_email_addr(header) in ("attacker@evil.example", "")
    assert ep.parse_email(header, SUBJ_CANCEL, card_body(_ago(minutes=5), "Thất bại"), "") is None


def test_a_header_of_nested_comments_is_nobody_not_a_recursion_error():
    hostile = "(" * 1_000 + ")" * 1_000 + " <no-reply@cake.vn>"
    assert ep._extract_email_addr(hostile) == ""
    assert ep.parse_email(hostile, SUBJ_OK, card_body(_ago(minutes=5)), "") is None
    assert ep.email_auth_verdict(GMAIL_PASS, hostile) == "fail"


@pytest.mark.parametrize("body", [
    FWD + card_body(_ago(minutes=5), "Thất bại"),
    FWD + card_body(_ago(minutes=5), amount="999.000 đ"),
])
def test_a_forwarded_block_from_anyone_else_is_never_parsed(body):
    assert ep.parse_email("Random Person <random.person@example.com>", "Fwd: Biến động số dư " + SUBJ_OK,
                          body, "") is None


def test_a_configured_forwarder_is_routed_but_never_cancels():
    cancel = FWD + card_body(_ago(minutes=5), "Thất bại")
    purchase = FWD + card_body(_ago(minutes=5))
    assert ep.parse_email(FORWARDER, "Fwd: " + SUBJ_CANCEL, cancel, "", forwarders={FORWARDER: "cake"}) is None
    p = ep.parse_email(f"Forwarder <{FORWARDER}>", "Fwd: " + SUBJ_OK, purchase, "", forwarders={FORWARDER: "cake"})
    assert p is not None and p["_source"] == "email_cake" and p["_event_kind"] == "transaction"


def test_a_forwarder_routes_only_its_own_bank():
    purchase = FWD + card_body(_ago(minutes=5))
    assert ep.parse_email(FORWARDER, "Fwd: " + SUBJ_OK, purchase, "", forwarders={FORWARDER: "tcb"}) is None
    assert ep.is_transaction_shaped_bank_email(FORWARDER, "Fwd: " + SUBJ_OK, purchase), "parked, not dropped"
    assert ep.parse_email(FORWARDER, "Fwd: " + SUBJ_OK, purchase, "", forwarders={FORWARDER: "cake"})


def test_forwarder_entries_name_their_bank(capsys):
    raw = "One@Gmail.com:tcb, two@gmail.com , three@gmail.com : CAKE,,"
    assert config._parse_email_forwarders(raw) == {"one@gmail.com": "tcb", "three@gmail.com": "cake"}
    out = capsys.readouterr().out
    assert out.count("no ':bank'") == 1 and "two@" not in out, "warned, without the address"
    assert config._parse_email_forwarders("") == {}


@pytest.mark.parametrize("header, subject, body, bank", [
    ("Cake by VPBank, Alerts <no-reply@cake.vn>", SUBJ_OK, card_body(_ago(minutes=5)), "cake"),
    ("[Cake] <no-reply@cake.vn>", SUBJ_OK, card_body(_ago(minutes=5)), "cake"),
    ("no-reply@cake.vn <no-reply@cake.vn>", SUBJ_OK, card_body(_ago(minutes=5)), "cake"),
    ("x@evil.example, Cake <no-reply@cake.vn>", SUBJ_OK, card_body(_ago(minutes=5)), "cake"),
])
@pytest.mark.asyncio
async def test_a_bank_header_strict_parsing_cannot_read_is_parked_never_silently_acknowledged(
        world, header, subject, body, bank):
    """Strict parsing reads these as no sender, so they are never parsed; they used to be acknowledged unread."""
    assert ep.parse_email(header, subject, body, "") is None
    payload = mail(header, subject, body)
    results = [await main._process_email(dict(payload)) for _ in range(email_unparsed.MAX_ATTEMPTS)]
    assert results == [False] * (email_unparsed.MAX_ATTEMPTS - 1) + [True]
    parked = sh._sheet(S.EMAIL_UNPARSED).get_all_values()[1:]
    assert len(parked) == 1 and parked[0][1] == bank
    assert live_rows() == []


@pytest.mark.asyncio
async def test_a_forged_forwarded_cancellation_cannot_reverse_a_real_purchase(world):
    """The audit's T1: one mail from an arbitrary sender cancelled a real card purchase."""
    await legit(SUBJ_OK, card_body(_ago(hours=1)))
    assert len(live_rows()) == 1
    ok = await main._process_email(mail("Random Person <random.person@example.com>", "Fwd: " + SUBJ_CANCEL,
                                        FWD + card_body(_ago(minutes=1), "Thất bại")))
    assert ok is False, "a transaction-shaped mail that is not believed is retried, then parked"
    assert len(live_rows()) == 1
    assert "cancellation_applied" not in reasons()


@pytest.mark.asyncio
async def test_an_unconfigured_forwarders_bank_mail_is_parked_with_an_alert_not_lost(world):
    payload = mail(f"Forwarder <{FORWARDER}>", "Fwd: " + SUBJ_OK, FWD + card_body(_ago(minutes=5)))
    results = [await main._process_email(dict(payload)) for _ in range(email_unparsed.MAX_ATTEMPTS)]
    assert results == [False] * (email_unparsed.MAX_ATTEMPTS - 1) + [True]
    assert live_rows() == []
    parked = sh._sheet(S.EMAIL_UNPARSED).get_all_values()[1:]
    assert len(parked) == 1 and parked[0][1] == "cake"
    assert any("cake" in text.lower() for text in world["sent"]), "the owner is told"




# ─── FT-006: Gmail's Authentication-Results ──────────────────────────────────

@pytest.mark.parametrize("auth, from_addr, verdict", [
    (GMAIL_PASS, CAKE, "pass"),
    (GMAIL_PASS.replace("header.from=cake.vn", "header.from=CAKE.VN"), CAKE, "pass"),
    ("mx.google.com; dkim=pass header.i=@cake.vn header.s=s header.b=x; spf=softfail (google.com: x) "
     "smtp.mailfrom=b@x.example", CAKE, "pass"),                                   # aligned DKIM alone
    ("mx.google.com; dkim=pass header.d=cake.vn header.s=s header.b=x",
     "no-reply@mail.cake.vn", "pass"),                                             # organisational domain
    ("mx.google.com; dkim=pass header.d=em.cake.vn header.s=s header.b=x", CAKE, "pass"),   # relaxed alignment
    ("mx.google.com; dkim=pass header.i=@mail.cake.vn header.s=s header.b=x",
     "no-reply@info.cake.vn", "pass"),                                             # sibling subdomain, same org
    ("mx.google.com; dkim=pass header.d=em.cake.vn.evil.example header.s=s header.b=x", CAKE, "fail"),
    (GMAIL_SPOOF, CAKE, "fail"),                                                   # spoofed From, own DKIM
    ("mx.google.com; dkim=pass header.i=@cake.vn.evil.example header.s=s header.b=x;"
     " dmarc=fail (p=NONE) header.from=cake.vn", CAKE, "fail"),                    # lookalike signer
    ("mx.google.com; dkim=pass header.i=@com.vn header.s=s header.b=x", CAKE, "fail"),
    (GMAIL_PASS, "attacker@evil.example", "fail"),                                 # the verdict is per domain
    (GMAIL_PASS, "cake.vn", "fail"),                                               # no address, no domain
    ("", CAKE, "missing"),
    ("   ", CAKE, "missing"),
])
def test_the_authentication_results_verdict(auth, from_addr, verdict):
    assert ep.email_auth_verdict(auth, from_addr) == verdict


@pytest.mark.parametrize("auth", [
    # Not Gmail's own header.
    "evil.example; dkim=pass header.i=@cake.vn header.s=s header.b=x; dmarc=pass header.from=cake.vn",
    # A second, forged header glued after Gmail's: does not parse as one header.
    "mx.google.com; dmarc=fail (p=NONE) header.from=cake.vn\r\n"
    "Authentication-Results: mx.google.com; dmarc=pass header.from=cake.vn",
    "mx.google.com; dmarc=fail (p=NONE) header.from=cake.vn; mx.google.com; dmarc=pass header.from=cake.vn",
    # Two DMARC results that disagree.
    "mx.google.com; dmarc=fail (p=NONE) header.from=cake.vn; dmarc=pass header.from=cake.vn",
    # The sender's envelope address, quoted, closing spf's comment early to plant clauses.
    'mx.google.com; spf=pass (google.com: domain of "a);dkim=pass header.d=cake.vn ("@evil.example designates'
    ' 198.51.100.7 as permitted sender) smtp.mailfrom="a);dkim=pass header.d=cake.vn ("@evil.example;'
    " dmarc=fail (p=NONE) header.from=cake.vn",
    # The same words inside a comment, and an unbalanced one.
    "mx.google.com; spf=pass (dmarc=pass header.from=cake.vn) smtp.mailfrom=x@evil.example",
    "mx.google.com; dmarc=pass (p=NONE header.from=cake.vn",
    # Too long to be the header the Apps Script sends.
    GMAIL_PASS + ";" + " arc=pass" * 600,
])
def test_forged_looking_authentication_results_never_pass(auth):
    assert ep.email_auth_verdict(auth, CAKE) == "fail"


@pytest.mark.asyncio
async def test_enforce_acknowledges_an_unauthenticated_mail_and_records_nothing(world, monkeypatch):
    monkeypatch.setattr(config, "EMAIL_AUTH_MODE", "enforce", raising=False)
    await legit(SUBJ_OK, card_body(_ago(hours=2), merchant="NETFLIX.COM"))
    assert len(live_rows()) == 1
    for subject, body in ((SUBJ_OK, card_body(_ago(minutes=3), amount="5.000.000 đ")),
                          (SUBJ_CANCEL, card_body(_ago(hours=1), "Thất bại", merchant="NETFLIX.COM")),
                          (SUBJ_OK, card_body(_ago(minutes=2), amount="7.000 đ"))):
        auth = GMAIL_SPOOF if "5.000.000" in body or "Thất bại" in body else ""
        assert await main._process_email(mail(CAKE, subject, body, auth_results=auth)) is True
    assert len(live_rows()) == 1, "neither the forged charge nor the forged cancellation took effect"
    assert reasons().count("email_auth_failed") == 3, "a missing header is refused under enforce too"
    assert await main._process_email(mail(CAKE, SUBJ_OK, card_body(_ago(minutes=1), amount="9.000 đ"),
                                          auth_results=GMAIL_PASS)) is True
    assert len(live_rows()) == 2


@pytest.mark.asyncio
async def test_log_mode_records_and_logs_one_verdict_line_without_pii(world, capsys):
    body = card_body(_ago(minutes=2))
    assert await main._process_email(mail("Cake <no-reply@cake.vn>", SUBJ_OK, body, auth_results=GMAIL_SPOOF)) is True
    assert len(live_rows()) == 1
    verdicts = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[email-auth]")]
    assert verdicts == ["[email-auth] email_cake verdict=fail mode=log"], "bank code and verdict only"


# ─── FT-007: dates after the receipt ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_card_mail_dated_next_month_is_not_booked(world):
    """The audit's T3."""
    outcome = await legit(SUBJ_OK, card_body(_ago(days=-40), amount="3.000.000 đ"))
    assert outcome == sepay.TxOutcome("excluded", "future_dated")
    assert sh._get_tx_rows() == [] and reasons() == ["future_dated"]


@pytest.mark.asyncio
async def test_a_cancellation_dated_ahead_never_waits_for_the_next_real_purchase(world):
    """The audit's T2, from the bank's own address: no orphan, the real charge stays."""
    netflix = dict(amount="250.000 đ", merchant="NETFLIX.COM 866-579-7172 NL")
    planted = await legit(SUBJ_CANCEL, card_body(_ago(days=-1), "Thất bại", **netflix))
    assert planted == sepay.TxOutcome("excluded", "future_dated")
    assert await legit(SUBJ_OK, card_body(_ago(minutes=-5), **netflix)) == sepay.TxOutcome("recorded")
    assert len(live_rows()) == 1
    assert "cancellation_no_match" not in reasons() and "cancellation_applied_late" not in reasons()


def test_a_notice_already_in_the_tab_dated_after_its_receipt_is_no_orphan(fake_ss):
    """One planted before this fix: priming must not bring it back."""
    now = datetime.now(TZ).replace(microsecond=0)
    ws = sh._ensure_excluded_events_tab()
    for ref, occurred in (("PLANTED", now + timedelta(hours=3)), ("REAL", now - timedelta(minutes=30))):
        ws.append_row([now.strftime("%Y-%m-%d %H:%M:%S"), occurred.strftime("%Y-%m-%d %H:%M:%S"), "email",
                       ref, 18_000, "VND", "Huỷ giao dịch", "cancellation_no_match", MERCHANT])
    sh._reset_orphan_cache()
    assert sh.find_orphan_cancellation(amount=18_000, currency="VND", description=MERCHANT,
                                       tx_dt=now + timedelta(hours=2)) is None
    found = sh.find_orphan_cancellation(amount=18_000, currency="VND", description=MERCHANT,
                                        tx_dt=now - timedelta(hours=1))
    assert found and found["ref_code"] == "REAL"


def test_a_notice_recorded_live_with_a_date_ahead_is_no_orphan(fake_ss):
    """Past the email/noti clock tolerance (POSTED_AT_MAX_AHEAD) it is no orphan; within it, it still is one."""
    now = datetime.now(TZ).replace(microsecond=0)
    sh._ensure_excluded_events_tab()
    assert sh.find_orphan_cancellation(amount=18_000, currency="VND", description=MERCHANT, tx_dt=now) is None

    def notice(ref, minutes_ahead):
        sh.record_excluded_event(ref_code=ref, source="email", reason="cancellation_no_match",
                                 occurred_at=(now + timedelta(minutes=minutes_ahead)).strftime("%Y-%m-%d %H:%M:%S"),
                                 amount=18_000, currency="VND", tx_type="Huỷ giao dịch", description=MERCHANT)

    notice("AHEAD", 15)
    assert sh.find_orphan_cancellation(amount=18_000, currency="VND", description=MERCHANT, tx_dt=now) is None
    notice("SKEW", 5)          # a bank clock a few minutes fast, as sepay tolerates
    found = sh.find_orphan_cancellation(amount=18_000, currency="VND", description=MERCHANT, tx_dt=now)
    assert found and found["ref_code"] == "SKEW"


@pytest.mark.asyncio
async def test_a_notification_dated_past_its_receipt_is_excluded(world):
    received = datetime.now(TZ).replace(microsecond=0)

    def noti(minutes_ahead, ref):
        when = received + timedelta(minutes=minutes_ahead)
        return {"transferAmount": 50_000, "transferType": "out", "currency": "VND", "description": "CAFE",
                "content": "CAFE", "transactionDate": when.isoformat(), "referenceCode": ref,
                "_source": "noti_tcb", "_account_hint": "****1111"}

    assert await sepay.handle_trusted_noti_transaction(noti(30, "N-AHEAD"), as_of=received) == \
        sepay.TxOutcome("excluded", "future_dated")
    assert await sepay.handle_trusted_noti_transaction(noti(5, "N-SKEW"), as_of=received) == \
        sepay.TxOutcome("recorded"), "a clock a few minutes fast is tolerated, as for posted_at"






@pytest.mark.asyncio
async def test_a_future_dated_event_alerts_the_owner_once_a_day_with_bank_and_time_only(world):
    def alerts():
        return [text for text in world["sent"] if "future_dated" in text]

    with freeze_time("2026-12-14T03:00:00Z"):                 # 10:00 in Vietnam
        for when in (datetime(2026, 12, 15, 10, 30), datetime(2026, 12, 16, 11, 0)):
            outcome = await legit(SUBJ_OK, card_body(when, merchant="SECRET MEMO SHOP"))
            assert outcome == sepay.TxOutcome("excluded", "future_dated")
        assert len(alerts()) == 1, "at most one a day"
        assert "cake" in alerts()[0] and "10:30 15/12/2026" in alerts()[0]
        assert "SECRET" not in alerts()[0]
    with freeze_time("2026-12-15T03:00:00Z"):                 # the next day
        await legit(SUBJ_OK, card_body(datetime(2026, 12, 20, 9, 0), merchant="OTHER SHOP"))
        assert len(alerts()) == 2
    assert reasons() == ["future_dated"] * 3


# ─── FT-016: identical purchases in one minute ───────────────────────────────

@pytest.mark.asyncio
async def test_two_identical_purchases_in_one_minute_are_two_rows(world):
    body = card_body(_ago(minutes=10), amount="45.000 đ", merchant="HIGHLANDS COFFEE")
    for message_id in ("18c0000000000001", "18c0000000000002", "18c0000000000002"):   # the last is a retry
        assert await main._process_email(mail(CAKE, SUBJ_OK, body, message_id=message_id)) is True
    assert len(live_rows()) == 2


@pytest.mark.asyncio
async def test_a_retry_that_spans_the_upgrade_is_still_a_duplicate(world):
    """Written under the old content hash (an old Apps Script, or before this change), then retried with an id."""
    purchase = card_body(_ago(minutes=10), amount="45.000 đ", merchant="HIGHLANDS COFFEE")
    cancel_body = card_body(_ago(minutes=5), "Thất bại", amount="45.000 đ", merchant="HIGHLANDS COFFEE")
    assert await main._process_email(mail(CAKE, SUBJ_OK, purchase)) is True
    assert await main._process_email(mail(CAKE, SUBJ_CANCEL, cancel_body)) is True
    assert live_rows() == [] and reasons() == ["cancellation_applied"]
    sh._reset_processed_ref_cache()                                   # as if the process had restarted
    assert await main._process_email(mail(CAKE, SUBJ_OK, purchase, message_id="18c00000000000aa")) is True
    assert await main._process_email(mail(CAKE, SUBJ_CANCEL, cancel_body, message_id="18c00000000000bb")) is True
    assert len(sh._get_tx_rows()) == 1 and reasons() == ["cancellation_applied"]


def test_the_identity_keeps_the_banks_reference_and_the_old_hash_when_there_is_no_id():
    body = card_body(_ago(minutes=10))
    old = ep.parse_email(CAKE, SUBJ_OK, body, "")
    new = ep.parse_email(CAKE, SUBJ_OK, body, "", message_id="18c0000000000001")
    assert "_legacy_ref" not in old
    assert new["_legacy_ref"] == old["referenceCode"] != new["referenceCode"]
    with_ref = ep.parse_email(CAKE, SUBJ_ACCT, acct_body(_ago(minutes=10), "an") + "Số tham chiếu: FT26348000123\n",
                              "", message_id="18c0000000000001")
    assert with_ref["referenceCode"] == "FT26348000123" and "_legacy_ref" not in with_ref


# ─── FT-033: bank label lines only ───────────────────────────────────────────

def test_an_account_memo_cannot_move_a_transfer_onto_the_credit_card():
    for memo in ("thanh toan qr", "giao dich: thanh toan", "the tin dung"):
        p = ep.parse_email(CAKE, SUBJ_ACCT, acct_body(_ago(minutes=5), memo), "")
        assert p["_account_hint"] == "cake_main", memo


def test_an_account_memo_cannot_turn_an_incoming_transfer_into_a_cancellation():
    memo = f"Tại: {MERCHANT} Tình trạng: Thất bại thanh toan pos"
    for subject in (SUBJ_ACCT, SUBJ_CANCEL):
        p = ep.parse_email(CAKE, subject, acct_body(_ago(minutes=5), memo, amount="+18.000đ"), "")
        assert (p["_event_kind"], p["transferType"], p["_account_hint"]) == ("transaction", "in", "cake_main")
        assert p["description"] == memo


def test_a_card_refund_is_money_in_on_the_card():
    p = ep.parse_email(CAKE, SUBJ_OK, card_body(_ago(minutes=5), gd="Hoàn tiền giao dịch"), "")
    assert (p["transferType"], p["_account_hint"], p["_event_kind"]) == ("in", "cake_cc", "transaction")


def test_a_real_card_purchase_and_cancellation_read_as_before():
    p = ep.parse_email(CAKE, SUBJ_OK, card_body(_ago(minutes=5)), "")
    assert (p["transferType"], p["_account_hint"], p["_event_kind"], p["description"]) == \
        ("out", "cake_cc", "transaction", MERCHANT)
    c = ep.parse_email(CAKE, SUBJ_CANCEL, card_body(_ago(minutes=5), "Thất bại"), "")
    assert (c["_event_kind"], c["_account_hint"], c["description"]) == ("cancellation", "cake_cc", MERCHANT)


NBSP = " "


def test_card_labels_led_by_a_no_break_space_still_count():
    led = "".join(f"{NBSP}{line}\n" for line in card_body(_ago(minutes=5), "Thất bại").splitlines())
    p = ep.parse_email(CAKE, SUBJ_OK, led, "")
    assert (p["_event_kind"], p["_account_hint"], p["description"]) == ("cancellation", "cake_cc", MERCHANT)


def test_card_values_on_the_line_after_a_crlf_still_count():
    split = ("Giao dịch", "Tại", "Tình trạng", "Nguồn tiền")
    lines = card_body(_ago(minutes=5), gd="Hoàn tiền giao dịch").splitlines()
    crlf = "".join((line.replace(": ", ":\r\n", 1) if line.startswith(split) else line) + "\r\n" for line in lines)
    p = ep.parse_email(CAKE, SUBJ_OK, crlf, "")
    assert (p["transferType"], p["_account_hint"], p["_event_kind"], p["description"]) == \
        ("in", "cake_cc", "transaction", MERCHANT)




def test_a_merchant_name_cannot_carry_the_status():
    p = ep.parse_email(CAKE, SUBJ_OK, card_body(_ago(minutes=5), merchant="SHOP Tình trạng: Thất bại"), "")
    assert p["_event_kind"] == "transaction" and p["description"] == "SHOP"










# ─── FT-029: the memo cannot choose the reference ────────────────────────────

def test_a_memo_cannot_choose_the_reference():
    body = acct_body(_ago(minutes=5), "Reference FT26348000777") + "Số tham chiếu: FT26348000123\n"
    assert find_ref_code(body) == "FT26348000123"
    assert find_ref_code(acct_body(_ago(minutes=5), "transaction id: abcdefgh12")) is None
    p = ep.parse_email(CAKE, SUBJ_ACCT, acct_body(_ago(minutes=5), "Reference FT26348000123"), "")
    assert p["referenceCode"] != "FT26348000123"


def test_the_banks_labels_keep_their_priority_and_a_value_on_the_next_line():
    assert find_ref_code("Reference: BBBB2222\nMã GD: AAAA1111\n") == "AAAA1111"
    assert find_ref_code("Số tham chiếu:\n   FT26348000123\n") == "FT26348000123"


def test_a_reference_label_led_by_a_no_break_space_or_broken_by_crlf_still_counts():
    assert find_ref_code(f"Nội dung: x\n{NBSP}Số tham chiếu: FT26348000123\n") == "FT26348000123"
    assert find_ref_code("Nội dung: x\r\n\tSố tham chiếu:\r\nFT26348000123\r\n") == "FT26348000123"
    assert find_ref_code(f"Nội dung: x{NBSP}Reference FT26348000777\n") is None, "a memo still never starts a line"


# ─── FT-035: logs ────────────────────────────────────────────────────────────

def test_skipped_mails_log_no_subject(capsys):
    secret = "SECRET-SUBJECT 1903999888"
    ep.parse_email(CAKE, secret, "x", "")
    ep.parse_email(CAKE, secret + " statement", "statement", "")
    out = capsys.readouterr().out
    assert out and "SECRET-SUBJECT" not in out and "1903" not in out


def test_a_queued_account_prompt_logs_only_the_last_four_digits(fake_ss, capsys):
    sh.add_pending_account("sepay:1903999888", "1903999888", 5)
    out = capsys.readouterr().out
    assert "1903999888" not in out and "9888" in out


# ─── FT-038: the amount ceiling ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_amount_above_the_push_ceiling_is_parked_not_booked(world):
    huge = card_body(_ago(minutes=5), amount="999.999.999.999.999 đ")
    assert ep.parse_email(CAKE, SUBJ_OK, huge, "") is None
    assert await main._process_email(mail(CAKE, SUBJ_OK, huge)) is False      # retried, then parked
    assert sh._get_tx_rows() == []
    edge = ep.parse_email(CAKE, SUBJ_OK, card_body(_ago(minutes=5), amount="1.000.000.000.000 đ"), "")
    assert edge["transferAmount"] == 10 ** 12


# ─── FT-019 stays true: every new pattern is linear ──────────────────────────

def _fast(fn, *args):
    started = time.perf_counter()
    fn(*args)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0, (fn.__name__, elapsed)


@pytest.mark.parametrize("body", [
    "Reference" + " " * 20_000,
    " " * 20_000 + "Số tham chiếu",
    "Mã GD\n" * 4_000,
    "Giao dịch:" + " " * 20_000,
    "Giao dịch" + " " * 20_000 + "x",
    "\nTại:" * 5_000,
    "Tại: " + "x " * 10_000,
    "Tại:\n" + " " * 20_000,
    "Tình trạng:" + "\t" * 20_000,
    "Nguồn tiền: " + "tin " * 5_000,
    "Nội dung" + "x" * 20_000,
    "\n".join(["Nội dung: Tiền vào"] * 2_000),
    "由" + " " * 20_000,
    "由 From:" + " " * 20_000,
    "由 " * 10_000,
    "\u00a0" * 20_000 + "x",
    "\u00a0" * 20_000 + "Giao dịch",
    "Giao dịch:" + "\r\u00a0" * 10_000,
    "\n\u00a0Nội dung" * 4_000,
])
def test_adversarial_bodies_parse_in_linear_time(body):
    _fast(find_ref_code, body)
    _fast(ep._label_value, body, "Giao dịch")
    for sender, subject in ((CAKE, SUBJ_OK), (CAKE, SUBJ_ACCT)):
        _fast(ep.parse_email, sender, subject, "Giá trị: 1 đ\nSố tiền GD: 1 VND\n" + body, "")
        _fast(ep.parse_email, sender, subject, "+1đ\n" + body, "")


@pytest.mark.parametrize("text", [
    "(" * 20_000, '"' * 20_000, "mx.google.com;" + " a=b" * 5_000, "mx.google.com; " + "(" * 3_000 + ")" * 3_000,
    "mx.google.com;" + ";" * 3_900, "\\" * 20_000, "<" * 20_000, "<a" * 10_000 + ">", "a <" * 7_000,
])
def test_adversarial_authentication_results_parse_in_linear_time(text):
    _fast(ep.email_auth_verdict, text, CAKE)
    _fast(ep.email_auth_verdict, text[:3_999], CAKE)
    _fast(ep._extract_email_addr, text)
    _fast(ep._claimed_bank, text, "")


def test_a_public_second_level_vn_or_hk_suffix_is_not_an_organisation():
    """Re-review: d=attacker.biz.vn passed relaxed alignment for fwd@company.biz.vn."""
    from handlers import email_parser as ep

    assert ep._org_domain("attacker.biz.vn") != ep._org_domain("company.biz.vn")
    assert ep._org_domain("mail.someone.idv.hk") == "someone.idv.hk"
    assert ep._org_domain("em.cake.vn") == "cake.vn"


def test_forwarder_entries_with_an_unknown_bank_are_ignored(capsys):
    import config

    parsed = config._parse_email_forwarders("a@gmail.com:vpbank, b@gmail.com:tcb, b@gmail.com:cake")
    assert parsed == {"b@gmail.com": "cake"}
    out = capsys.readouterr().out
    assert "vpbank" in out and "appears twice" in out and "@gmail.com" not in out
