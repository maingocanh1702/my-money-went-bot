"""Security round 1, money pipeline robustness: each test reproduces an audit PoC and fails on the base.

FT-014  a failure after the append stranded the row (no picker, never confirmed, never ledgered)
FT-015  the cross-source dedup ignored the account and dropped a different real purchase
FT-029  the unbounded legacy-ref lookup, and same_ref drops, left no trace
FT-032  a late-cancel notice whose record failed could cancel a second purchase
FT-018  the Sheets backoff slept up to 15 s on the event loop, with no HTTP timeout
FT-044  cron tasks were created without a reference
FT-040  a non-ASCII cron Authorization header was a 500
"""
import asyncio
import json
from datetime import timedelta
from unittest.mock import Mock

import gspread
import httpx
import pytest
from google.auth.credentials import AnonymousCredentials
from gspread.exceptions import APIError
from gspread.http_client import HTTPClient
from httpx import ASGITransport, AsyncClient

import handlers.sepay as sepay
import sheets as sh
import telegram_api as tg
from config import CHAT_ID
from i18n.core import t
from tests.unit.test_cake_cancellation import (  # noqa: F401  (fixture import)
    SUBJECT_CANCELLED, SUBJECT_OK, _body, _live_rows, _reasons, _stamp, world,
)
from tests.unit.test_cake_cancellation import _payload as _cake_mail
from tests.unit.test_excluded_events import _excluded_rows
from tests.unit.test_noti_webhook import (  # noqa: F401  (fixture import)
    EMAIL_SECRET, bot, now_vn, seed_tcb, transactions,
)
from tests.unit.test_phase1_sepay_flow import _seed_account, fake_world  # noqa: F401  (fixture import)
from tests.unit.test_sepay_event_identity import _now_str, _payload, _tx_rows

REAL_TG = {n: getattr(tg, n) for n in ("send_text", "send_with_buttons", "edit_message")}
CRON = "cron-secret-for-tests"


def _sepay_out(n, when, amount=250_000, account="1903999888", content="WINMART HOMYLAND"):
    """A SePay debit as SePay delivers it (the audit's PoC payload)."""
    return {"id": 660000 + n, "gateway": "Techcombank", "transactionDate": when.strftime("%Y-%m-%d %H:%M:%S"),
            "accountNumber": account, "transferType": "out", "transferAmount": amount,
            "content": content, "referenceCode": f"FT26348{n:07d}"}


def _tcb_reached_by_sepay():
    seed_tcb("1111")
    sh.add_source_key_to_account("tcb_1111", "sepay:1903999888")


# ─── FT-014: nothing after the append may strand the row ─────────────────────

async def test_ft014_a_telegram_timeout_on_the_autocat_notice_still_finalizes_and_ledgers_the_row(
        fake_world, monkeypatch):
    """MSG-5 PoC: the 🤖 notice went out BEFORE _finalize. A ReadTimeout on it raised after the row was committed,
    the retry was a same_ref duplicate, and the row stayed uncategorised and out of the Account Ledger."""
    _seed_account()
    sh.add_keyword_rule("highland", "daily_spending", "")
    sent = []

    def handler(request):
        text = str(json.loads(request.content).get("text", ""))
        sent.append(text)
        if text.startswith("🤖"):
            raise httpx.ReadTimeout("simulated Telegram timeout", request=request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})

    monkeypatch.setattr(tg, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    for name, real in REAL_TG.items():
        monkeypatch.setattr(tg, name, real)

    await sepay.handle_sepay_webhook(_payload(sepay_id=99001, desc="HIGHLANDS COFFEE Q1", amount=45000))

    row = sh.get_transaction_row(2)
    assert sh.is_confirmed(row) and row[10] == "daily_spending"
    assert row[19] == "TRUE", "the Account Ledger entry was never written"
    assert any(text.startswith("🤖") for text in sent)


async def test_ft014_the_retry_after_a_failure_past_the_append_puts_the_picker_out(bot, monkeypatch):
    """ML-4 PoC: a Sheets 429 in the picker step answered 503 after the row was written; SePay's retry was a
    same_ref duplicate that returned at once. Now that retry finds the row stranded and shows the picker, once."""
    _tcb_reached_by_sepay()
    pickers = []

    async def picker(text, keyboard, chat_id=None):
        pickers.append(text)
        return {"ok": True, "result": {"message_id": len(pickers)}}

    monkeypatch.setattr(tg, "send_with_buttons", picker)
    real_frequent = sh.get_frequent_categories
    calls = []

    def quota_once(k=3):
        calls.append(k)
        if len(calls) == 1:
            raise RuntimeError("APIError 429 RESOURCE_EXHAUSTED")
        return real_frequent(k)

    monkeypatch.setattr(sh, "get_frequent_categories", quota_once)
    payload = _sepay_out(1, now_vn() - timedelta(seconds=20))

    with pytest.raises(RuntimeError):
        await sepay.handle_sepay_webhook(dict(payload), authenticated=True)     # main.webhook answers 503
    assert len(transactions()) == 1 and pickers == []

    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)         # SePay's retry
    assert len(pickers) == 1, "the retry never put the row in front of the owner"
    assert (sh.get_state(CHAT_ID) or {}).get("row_num") == 2

    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)         # a later duplicate: no second picker
    assert len(pickers) == 1 and len(transactions()) == 1


async def test_ft014_a_telegram_outage_on_the_income_notice_is_not_a_503_and_the_prompt_still_goes_out(
        fake_world, monkeypatch):
    """An income row is never re-notified on a retry, so a transport error on its notice lost every step after
    it (the transfer pairing, the onboarding prompt) and answered 503 for nothing."""
    prompts = []

    async def telegram_down(*_args, **_kwargs):
        raise httpx.ConnectError("Telegram unreachable")

    async def prompt(text, keyboard, chat_id=None):
        prompts.append(text)
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(tg, "send_text", telegram_down)
    monkeypatch.setattr(tg, "send_with_buttons", prompt)

    # An account number the bot has not seen: the onboarding prompt follows the notice.
    await sepay.handle_sepay_webhook(_payload(sepay_id=99002, amount=500_000, tx_type="in", account="1903777666"))

    assert len(_tx_rows()) == 1
    assert len(prompts) == 1


# ─── FT-015: two accounts are two purchases ──────────────────────────────────

async def test_ft015_two_purchases_of_one_amount_on_two_accounts_minutes_apart_are_two_rows(bot, monkeypatch):
    """ML-5 PoC: a Cake card lunch of 85,000 by e-mail, then a TCB debit of 85,000 by SePay two minutes later.
    The dedup paired them on amount and time alone: one row, the other purchase only in Excluded Events."""
    import main

    monkeypatch.setattr(main, "EMAIL_SECRET", EMAIL_SECRET)
    _tcb_reached_by_sepay()
    sh.add_account(account_id="cake_cc", name="Cake CC", acc_type="credit", currency="VND",
                   source_keys=["email_cake:cake_cc"], credit_limit=50_000_000, statement_day=15, due_day=25)
    sh.invalidate_accounts_cache()
    t0 = now_vn() - timedelta(minutes=5)

    assert await main._process_email({
        "secret": EMAIL_SECRET, "from": "Cake <no-reply@cake.vn>", "subject": "[CAKE] Giao dịch thẻ Cake thành công",
        "body": f"Giao dịch: Thanh toán POS\nGiá trị: 85.000 đ\nVào lúc: {t0:%H:%M %d/%m/%Y}\nTại: COM TAM 123\n"
                "Tình trạng: Thành công\n", "date": t0.isoformat()})
    await sepay.handle_sepay_webhook(_sepay_out(2, t0 + timedelta(minutes=2), amount=85_000,
                                                content="QR TRA TIEN NUOC"), authenticated=True)

    rows = transactions()
    assert len(rows) == 2, "a different real purchase was dropped as a duplicate"
    assert sorted(r[16] for r in rows) == ["cake_cc", "tcb_1111"]
    assert [r for r in _excluded_rows() if r[7] == "cross_source_duplicate"] == []


@pytest.mark.parametrize("row_account, new_account, paired", [
    ("tcb_1111", "cake_cc", False),     # booked to two accounts: two purchases
    ("tcb_1111", "tcb_1111", True),     # one account, seen by two families: one purchase
    ("", "cake_cc", True),              # an unknown account on either side pairs as before
    ("tcb_1111", "", True),
    ("", "", True),
])
def test_ft015_the_dedup_pairs_two_families_only_when_the_accounts_do_not_differ(
        monkeypatch, row_account, new_account, paired):
    when = _now_str()
    row = [""] * 22
    row[1], row[6], row[7], row[15], row[16], row[20] = (
        when, "Tiền ra", "45000", "VND", row_account, "email_cake:cake_cc")
    monkeypatch.setattr(sh, "_get_tx_rows", lambda *a, **k: [row])
    assert sh.find_recent_duplicate(45000, "Tiền ra", when, source="sepay", account_id=new_account) is paired


# ─── FT-029: no silent same_ref drop, no unbounded legacy lookup ─────────────

async def test_ft029_a_sepay_delivery_sharing_an_old_rows_bank_ref_is_recorded_by_default(bot):
    """ML-7 PoC: with the legacy lookup on (the old default) a 990,000 debit whose referenceCode equals ANY row's
    reference, here a 20-day-old one, was dropped with no Excluded Events line."""
    _tcb_reached_by_sepay()
    when = now_vn() - timedelta(seconds=30)
    old = when - timedelta(days=20)
    sh.append_transaction(old, "old row", 1_000, "FT26348ABCDEF", sh.fmt_month(old), tx_type="Tiền vào")
    payload = _sepay_out(3, when, amount=990_000)
    payload["referenceCode"] = "FT26348ABCDEF"

    await sepay.handle_sepay_webhook(payload, authenticated=True)

    assert len(transactions()) == 2


async def test_ft029_a_same_ref_duplicate_is_written_down(fake_world):
    _seed_account()
    payload = _payload(sepay_id=2901, when=_now_str())
    await sepay.handle_sepay_webhook(dict(payload))
    await sepay.handle_sepay_webhook(dict(payload))

    assert len(_tx_rows()) == 1
    assert [(r[2], r[3]) for r in _excluded_rows() if r[7] == "duplicate_same_ref"] == [
        ("sepay", "dup:sepay:2901")]


async def test_ft029_a_legacy_lookup_drop_is_written_down_when_the_lookup_is_on(fake_world, monkeypatch):
    monkeypatch.setattr(sepay, "SEPAY_LEGACY_REF_LOOKUP", True)
    _seed_account()
    when = _now_str()
    await sepay.handle_sepay_webhook(_payload(ref="FT2902", when=when))                  # pre-upgrade identity
    await sepay.handle_sepay_webhook(_payload(sepay_id=2902, ref="FT2902", when=when))

    assert len(_tx_rows()) == 1
    assert [r[3] for r in _excluded_rows() if r[7] == "duplicate_same_ref"] == ["dup:sepay:2902"]


async def test_ft029_a_same_ref_line_does_not_make_a_same_minute_cancellation_look_applied(world):
    """Guard for the "dup:" ref: a Cake cancellation mailed in the purchase's minute hashes to the purchase's ref,
    and _handle_cancellation treats any Excluded Events line with that ref as the notice already applied."""
    purchase = _cake_mail(SUBJECT_OK, _body(_stamp(18, 23), "Thành công"))
    await sepay.handle_trusted_email_transaction(dict(purchase))
    await sepay.handle_trusted_email_transaction(dict(purchase))       # Apps Script retry: a same_ref drop
    cancellation = _cake_mail(SUBJECT_CANCELLED, _body(_stamp(18, 23), "Thất bại"))
    assert cancellation["referenceCode"] == purchase["referenceCode"]

    await sepay.handle_trusted_email_transaction(cancellation)

    assert _live_rows() == [], "the cancellation was read as already applied"


# ─── FT-032: one notice, one cancelled purchase ──────────────────────────────

async def test_ft032_a_notice_whose_record_fails_cancels_one_purchase_and_tells_the_owner(world, monkeypatch):
    """ML-14: the late cancel ran, then its "notice used" record failed: 503, the retry was a same_ref duplicate,
    and the notice stayed live, so the next identical purchase dated before it was cancelled as well."""
    await sepay.handle_trusted_email_transaction(_cake_mail(SUBJECT_CANCELLED, _body(_stamp(19, 4), "Thất bại")))
    assert "cancellation_no_match" in _reasons()

    real_record = sh.record_excluded_event

    def late_record_fails(**fields):
        if fields.get("reason") == "cancellation_applied_late":
            return False
        return real_record(**fields)

    monkeypatch.setattr(sh, "record_excluded_event", late_record_fails)
    refused = []

    async def deliver(mail):
        try:
            await sepay.handle_trusted_email_transaction(mail)
        except sepay.ExcludedEventNotRecorded:            # the base answered 503 here
            refused.append(mail["referenceCode"])

    await deliver(_cake_mail(SUBJECT_OK, _body(_stamp(18, 23), "Thành công")))
    await deliver(_cake_mail(SUBJECT_OK, _body(_stamp(18, 40), "Thành công")))   # a second, real purchase

    assert len(_live_rows()) == 1, "one notice cancelled two purchases"
    assert refused == [], "the cancel stood, yet the request failed"
    warning = t("sepay.notify_cancellation_applied.2").strip()
    assert any(warning in text for text in world["sent"]), "the owner was not told the record is missing"


# ─── FT-018: bounded backoff, and a timeout on every Sheets request ─────────

def _quota_error() -> APIError:
    response = Mock()
    response.status_code = 429
    response.json.return_value = {"error": {"code": 429, "message": "simulated quota"}}
    return APIError(response)


def test_ft018_the_quota_backoff_sleeps_at_most_three_seconds_in_all(monkeypatch):
    """time.sleep runs on the event loop: 1+2+4+8 s froze every webhook for 15 s per call."""
    sleeps = []

    def always_429(_self, *_args, **_kwargs):
        raise _quota_error()

    monkeypatch.setattr(HTTPClient, "request", always_429)
    monkeypatch.setattr(sh.time, "sleep", sleeps.append)

    with pytest.raises(APIError):
        sh.QuotaBackoffHTTPClient(AnonymousCredentials()).request("GET", "https://example.invalid")
    assert sleeps and sum(sleeps) <= 3


def test_ft018_the_authorized_sheets_client_sends_every_request_with_a_timeout(monkeypatch):
    """gspread passes timeout=None to requests unless told otherwise: a hung call blocked the bot for good."""
    client = gspread.authorize(AnonymousCredentials(), http_client=sh.QuotaBackoffHTTPClient).http_client
    seen = {}

    def request(**kwargs):
        seen.update(kwargs)
        return Mock(ok=True)

    monkeypatch.setattr(client.session, "request", request)
    client.request("get", "https://example.invalid")
    assert seen["timeout"] is not None


# ─── FT-044 / FT-040: the cron routes ────────────────────────────────────────

async def test_ft044_a_cron_task_is_held_until_it_is_done(monkeypatch):
    import main

    started, release = asyncio.Event(), asyncio.Event()

    async def weekly():
        started.set()
        await release.wait()

    monkeypatch.setattr(main, "CRON_SECRET", CRON)
    monkeypatch.setattr(main, "run_weekly_summary", weekly)
    before = set(main._background_tasks)

    assert await main.trigger_weekly(authorization=f"Bearer {CRON}") == {"ok": True}
    await started.wait()
    (task,) = main._background_tasks - before
    assert not task.done()

    release.set()
    await task
    await asyncio.sleep(0)                         # the done callback runs on the next loop pass
    assert task not in main._background_tasks


async def test_ft040_a_non_ascii_cron_header_is_a_403_not_a_crash(monkeypatch):
    import main

    started = []

    async def weekly():
        started.append(1)

    monkeypatch.setattr(main, "CRON_SECRET", CRON)
    monkeypatch.setattr(main, "run_weekly_summary", weekly)
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post("/trigger/weekly",
                                      headers={"Authorization": f"Bearer {CRON}\xe9".encode("latin-1")})

    assert response.status_code == 403 and started == []
    assert main._cron_authorized(f"Bearer {CRON}") is True


# ─── Review of 3c15fac: the resume is bounded, best-effort and never doubles up ─────

async def test_review1_a_failure_that_repeats_is_resumed_at_most_three_times_and_then_acknowledged(
        bot, monkeypatch):
    """Decision rows 3 and 4. The owner is mid-flow and every state write fails (a cell over Sheets' limit).
    Each SePay retry re-ran every post-append step and answered 503 again, for as long as the sender retried.
    Now a failed resume is a 503 until its last try, which answers 200 and tells the owner once, with the
    row's own memo."""
    _tcb_reached_by_sepay()
    sh.set_state(CHAT_ID, {"step": "await_manage_daily_cap"})
    runs = []
    real_frequent = sh.get_frequent_categories

    def counting(k=3):
        runs.append(k)
        return real_frequent(k)

    def overflow(*_args, **_kwargs):
        raise RuntimeError("APIError 400: more than 50000 characters in a single cell")

    monkeypatch.setattr(sh, "get_frequent_categories", counting)
    monkeypatch.setattr(sh, "set_state", overflow)
    payload = _sepay_out(11, now_vn() - timedelta(seconds=20))
    outcomes = []
    for _ in range(5):
        try:
            await sepay.handle_sepay_webhook(dict(payload), authenticated=True)
            outcomes.append(200)
        except Exception:
            outcomes.append(503)

    assert outcomes == [503, 503, 503, 200, 200], "a resume that can still succeed must be retried"
    assert len(runs) == 1 + sepay._RESUME_LIMIT, "the post-append steps re-ran without a bound"
    alerts = [text for text in bot.sent if "/recat 2" in text]
    assert len(alerts) == 1, "the owner is told exactly once"
    assert alerts[0] == t("sepay.followup_failed", row=2, description="WINMART HOMYLAND",
                          amount=sh.fmt_amount(250_000))


def test_review2_a_pair_kept_because_the_accounts_differ_is_logged(monkeypatch, capsys):
    """One real account split across two Accounts rows now records every copy twice: it must show in the log."""
    when = _now_str()
    row = [""] * 22
    row[1], row[6], row[7], row[15], row[16], row[20] = (
        when, "Tiền ra", "45000", "VND", "tcb_1111", "email_cake:cake_cc")
    monkeypatch.setattr(sh, "_get_tx_rows", lambda *a, **k: [row])

    assert sh.find_recent_duplicate(45000, "Tiền ra", when, source="sepay", account_id="cake_cc") is False
    assert "cross-source pair kept: accounts differ" in capsys.readouterr().out


async def test_review3_a_late_cancel_that_raises_once_is_finished_by_the_retry(world, monkeypatch):
    """The notice was consumed before ctx.cancel; when the cancel raised (Sheets), the retry found no notice and
    the reversed purchase stayed booked as spending, with nothing said."""
    await sepay.handle_trusted_email_transaction(_cake_mail(SUBJECT_CANCELLED, _body(_stamp(19, 4), "Thất bại")))
    assert "cancellation_no_match" in _reasons()
    real_cancel = sepay.ctx.cancel
    calls = []

    def flaky(row_num):
        calls.append(row_num)
        if len(calls) == 1:
            raise RuntimeError("APIError 429 RESOURCE_EXHAUSTED")
        return real_cancel(row_num)

    monkeypatch.setattr(sepay.ctx, "cancel", flaky)
    purchase = _cake_mail(SUBJECT_OK, _body(_stamp(18, 23), "Thành công"))
    with pytest.raises(RuntimeError):
        await sepay.handle_trusted_email_transaction(dict(purchase))
    await sepay.handle_trusted_email_transaction(dict(purchase))          # Apps Script's retry

    assert _live_rows() == [], "the reversed purchase stays booked as spending"
    assert "cancellation_applied_late" in _reasons()


async def test_review4_a_plain_retry_skips_the_row_lookup_and_is_acknowledged_without_its_trace_line(
        bot, monkeypatch):
    """A retry of a delivered expense needed no row lookup before FT-014. The resume added one (a Transactions
    read once the 30 s row cache is cold), and the trace line failed closed: a 503 when the Excluded Events
    append hit the quota."""
    _tcb_reached_by_sepay()
    payload = _sepay_out(12, now_vn() - timedelta(seconds=20))
    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)  # the picker is out
    lookups = []
    real_lookup = sh.find_transaction_row_by_ref

    def counting_lookup(*args, **kwargs):
        lookups.append(1)
        return real_lookup(*args, **kwargs)

    monkeypatch.setattr(sh, "find_transaction_row_by_ref", counting_lookup)
    monkeypatch.setattr(sh, "record_excluded_event", lambda **_kwargs: False)   # Sheets 429 on the append

    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)  # acknowledged, not a 503

    assert lookups == [], "a plain retry looked its row up again"
    assert len(transactions()) == 1


async def test_review5_a_retry_overlapping_the_first_attempt_sends_one_picker(bot, monkeypatch):
    """Decision row 1. SePay timed out on a slow picker send and retried: the resume ran beside the first
    attempt. The retry is now a 503 (claim in progress), never a second picker."""
    _tcb_reached_by_sepay()
    gate = asyncio.Event()
    pickers = []

    async def picker(text, keyboard, chat_id=None):
        pickers.append(text)
        if len(pickers) == 1:
            await gate.wait()
        return {"ok": True, "result": {"message_id": len(pickers)}}

    monkeypatch.setattr(tg, "send_with_buttons", picker)
    payload = _sepay_out(13, now_vn() - timedelta(seconds=20))
    first = asyncio.ensure_future(sepay.handle_sepay_webhook(dict(payload), authenticated=True))
    while not pickers:
        await asyncio.sleep(0)
    with pytest.raises(sh.TransactionClaimInProgressError):
        await sepay.handle_sepay_webhook(dict(payload), authenticated=True)  # the retry, while the first awaits
    gate.set()
    await first

    assert len(pickers) == 1


async def test_round2_a_retry_answered_while_the_first_attempt_runs_is_not_final_when_that_attempt_dies(
        bot, monkeypatch):
    """Decision row 1 (probe 6). The overlapping retry used to get a 200; the first attempt then timed out on
    the picker, so SePay never retried again and the owner never saw the row. The retry is a 503 now, and the
    next delivery finishes the job."""
    _tcb_reached_by_sepay()
    gate = asyncio.Event()
    calls = []

    async def picker(text, keyboard, chat_id=None):
        calls.append(text)
        if len(calls) == 1:
            await gate.wait()
            raise httpx.ReadTimeout("Telegram slow, then timed out")
        return {"ok": True, "result": {"message_id": len(calls)}}

    monkeypatch.setattr(tg, "send_with_buttons", picker)
    payload = _sepay_out(16, now_vn() - timedelta(seconds=20))
    first = asyncio.ensure_future(sepay.handle_sepay_webhook(dict(payload), authenticated=True))
    while not calls:
        await asyncio.sleep(0)
    with pytest.raises(sh.TransactionClaimInProgressError):
        await sepay.handle_sepay_webhook(dict(payload), authenticated=True)  # SePay timed out: its retry
    gate.set()
    with pytest.raises(httpx.ReadTimeout):
        await first

    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)      # SePay retries the 503
    assert len(calls) == 2 and sh.get_state(CHAT_ID)["row_num"] == 2


async def test_review6_a_ref_collision_resumes_the_row_with_its_own_memo(bot, monkeypatch):
    """No SePay id, so the bank ref is the identity. Row 2 (WINMART) is stranded; a different event with that
    ref and amount (HIGHLANDS) arrives and the resume ran row 2's steps with HIGHLANDS' memo: its keyword rule
    filed WINMART under the coffee category."""
    _tcb_reached_by_sepay()
    sh.add_keyword_rule("highland", "daily_spending", "")
    real_frequent = sh.get_frequent_categories
    calls = []

    def quota_once(k=3):
        calls.append(k)
        if len(calls) == 1:
            raise RuntimeError("APIError 429")
        return real_frequent(k)

    monkeypatch.setattr(sh, "get_frequent_categories", quota_once)
    stranded = _sepay_out(14, now_vn() - timedelta(seconds=40))
    stranded.pop("id")
    with pytest.raises(RuntimeError):
        await sepay.handle_sepay_webhook(dict(stranded), authenticated=True)
    other = dict(stranded, content="HIGHLANDS COFFEE Q1",
                 transactionDate=(now_vn() - timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S"))

    await sepay.handle_sepay_webhook(other, authenticated=True)

    (row,) = transactions()
    assert row[10] != "daily_spending", "another event's memo categorised this row"
    assert (sh.get_state(CHAT_ID) or {}).get("description") == "WINMART HOMYLAND"


async def test_review7_a_picker_telegram_refused_is_not_saved_as_shown_and_the_retry_sends_it(bot, monkeypatch):
    """telegram_api answers a refusal (429, a bad button) instead of raising: the state was saved anyway, the
    owner saw nothing, and the resume then skipped the row as already shown."""
    _tcb_reached_by_sepay()
    answers = [{"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 5"}]
    shown = []

    async def picker(text, keyboard, chat_id=None):
        if answers:
            return answers.pop(0)
        shown.append(text)
        return {"ok": True, "result": {"message_id": 7}}

    monkeypatch.setattr(tg, "send_with_buttons", picker)
    payload = _sepay_out(15, now_vn() - timedelta(seconds=20))

    with pytest.raises(RuntimeError):
        await sepay.handle_sepay_webhook(dict(payload), authenticated=True)  # 503: SePay retries
    assert (sh.get_state(CHAT_ID) or {}).get("row_num") is None, "a picker nobody saw became the live one"

    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)
    assert len(shown) == 1 and sh.get_state(CHAT_ID)["row_num"] == 2


async def test_review8_a_failure_after_the_autocat_confirm_is_not_a_503(fake_world, monkeypatch):
    """_finalize confirms the row, then sends its budget feedback. A transport error there answered 503 for a
    retry that finds the row confirmed and does nothing: the 🤖 notice and the onboarding prompt were lost."""
    _seed_account()
    sh.add_keyword_rule("highland", "daily_spending", "")
    texts = []

    async def text(message, chat_id=None):
        texts.append(message)
        return {"ok": True, "result": {"message_id": len(texts)}}

    async def buttons_down(*_args, **_kwargs):
        raise httpx.ConnectError("Telegram unreachable")

    monkeypatch.setattr(tg, "send_text", text)
    monkeypatch.setattr(tg, "send_with_buttons", buttons_down)

    await sepay.handle_sepay_webhook(_payload(sepay_id=99008, desc="HIGHLANDS COFFEE Q1", amount=45000))

    row = sh.get_transaction_row(2)
    assert sh.is_confirmed(row) and row[19] == "TRUE"
    assert any(message.startswith("🤖") for message in texts)


# ─── Review of 14527c3: one decision table for a same_ref delivery of an expense ────

def _state_overflow(*_args, **_kwargs):
    raise RuntimeError("APIError 400: more than 50000 characters in a single cell")


async def test_round2_a_telegram_outage_spanning_the_first_retry_still_ends_with_the_picker(bot, monkeypatch):
    """Decision rows 3 and 5 (probe 7). A sender stops at its first 200: the first resume failed while Telegram
    was still down and answered 200, so the picker never came. It is a 503 now until a try works."""
    _tcb_reached_by_sepay()
    up = {"telegram": False}
    pickers = []

    async def buttons(text, keyboard, chat_id=None):
        if not up["telegram"]:
            raise httpx.ConnectError("Telegram unreachable")
        pickers.append(text)
        return {"ok": True, "result": {"message_id": 9}}

    async def text(message, chat_id=None):
        if not up["telegram"]:
            raise httpx.ConnectError("Telegram unreachable")
        return {"ok": True, "result": {"message_id": 10}}

    monkeypatch.setattr(tg, "send_with_buttons", buttons)
    monkeypatch.setattr(tg, "send_text", text)
    payload = _sepay_out(17, now_vn() - timedelta(seconds=20))
    outcomes = []
    for attempt in range(6):                    # re-deliver on a 503, stop at the first 200
        up["telegram"] = attempt >= 2           # Telegram is back before the second retry
        try:
            await sepay.handle_sepay_webhook(dict(payload), authenticated=True)
            outcomes.append(200)
            break
        except Exception:
            outcomes.append(503)

    assert outcomes == [503, 503, 200] and len(pickers) == 1


async def test_round2_after_a_restart_a_plain_retry_of_a_confirmed_row_alerts_nobody(bot, monkeypatch):
    """Decision row 2 (probe 8): handled is read from the row first. After a restart, a plain retry whose state
    read failed told the owner to /recat a row that was already categorised."""
    _tcb_reached_by_sepay()
    sh.add_keyword_rule("winmart", "daily_spending", "")
    payload = _sepay_out(18, now_vn() - timedelta(seconds=20))
    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)    # auto-categorised: confirmed
    assert sh.is_confirmed(transactions()[0])
    sepay._followups.clear()                                                # a restart forgets the follow-ups

    def state_down(*_args, **_kwargs):
        raise RuntimeError("APIError 429")

    monkeypatch.setattr(sh, "get_state", state_down)
    before = len(bot.sent)
    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)    # a plain retry: 200

    assert [text for text in bot.sent[before:] if "/recat" in text] == []


async def test_round2_the_alert_names_the_rows_own_memo_not_the_deliverys(bot, monkeypatch):
    """F: the deliveries that give up may be another event that only shares the reference (no SePay id). The
    alert named that event's memo; it must name the stranded row's own."""
    _tcb_reached_by_sepay()
    sh.set_state(CHAT_ID, {"step": "await_manage_daily_cap"})
    monkeypatch.setattr(sh, "set_state", _state_overflow)
    stranded = _sepay_out(19, now_vn() - timedelta(seconds=40))
    stranded.pop("id")
    with pytest.raises(RuntimeError):
        await sepay.handle_sepay_webhook(dict(stranded), authenticated=True)
    other = dict(stranded, content="HIGHLANDS COFFEE Q1")                   # same bank ref and amount
    for _ in range(sepay._RESUME_LIMIT):
        try:
            await sepay.handle_sepay_webhook(dict(other), authenticated=True)
        except RuntimeError:
            pass

    (alert,) = [text for text in bot.sent if "/recat 2" in text]
    assert "WINMART HOMYLAND" in alert and "HIGHLANDS" not in alert


async def test_round2_a_row_booked_before_its_account_was_set_up_is_still_resumed(bot, monkeypatch):
    """G: accounts are compared only when both sides have one. The row was written before the owner set the
    account up, so it carries none; the retry resolves it, and the row was taken for another event."""
    real_frequent = sh.get_frequent_categories
    calls, pickers = [], []

    def quota_once(k=3):
        calls.append(k)
        if len(calls) == 1:
            raise RuntimeError("APIError 429")
        return real_frequent(k)

    async def picker(text, keyboard, chat_id=None):
        pickers.append(text)
        return {"ok": True, "result": {"message_id": len(pickers)}}

    monkeypatch.setattr(sh, "get_frequent_categories", quota_once)
    monkeypatch.setattr(tg, "send_with_buttons", picker)
    payload = _sepay_out(20, now_vn() - timedelta(seconds=20))
    with pytest.raises(RuntimeError):
        await sepay.handle_sepay_webhook(dict(payload), authenticated=True)  # its account is unknown yet
    assert transactions()[0][16] == ""
    _tcb_reached_by_sepay()                                                  # the owner sets the account up

    await sepay.handle_sepay_webhook(dict(payload), authenticated=True)     # SePay's retry
    assert len(pickers) == 1


async def test_round2_a_confirm_that_committed_then_timed_out_still_reaches_the_ledger(fake_world, monkeypatch):
    """D (probe 9): _finalize raised on its confirm write, which had in fact landed; the row read as confirmed,
    the error was swallowed, and the Account Ledger entry that follows the confirm was never written."""
    _seed_account()
    sh.add_keyword_rule("highland", "daily_spending", "")
    real_finalize = sh.finalize_transaction

    def committed_then_timed_out(*args, **kwargs):
        real_finalize(*args, **kwargs)
        raise httpx.ReadTimeout("Sheets answered too late")

    monkeypatch.setattr(sh, "finalize_transaction", committed_then_timed_out)

    await sepay.handle_sepay_webhook(_payload(sepay_id=99009, desc="HIGHLANDS COFFEE Q1", amount=45000))

    row = sh.get_transaction_row(2)
    assert sh.is_confirmed(row) and row[19] == "TRUE"


async def test_round2_a_cancel_that_committed_then_timed_out_uses_up_its_notice(world, monkeypatch):
    """E: the late cancel's write landed but the call raised, so the notice stayed live, and the next identical
    purchase dated before it was cancelled as well."""
    await sepay.handle_trusted_email_transaction(_cake_mail(SUBJECT_CANCELLED, _body(_stamp(19, 4), "Thất bại")))
    real_cancel = sepay.ctx.cancel

    def committed_then_timed_out(row_num):
        real_cancel(row_num)
        raise RuntimeError("APIError 503 after the write landed")

    monkeypatch.setattr(sepay.ctx, "cancel", committed_then_timed_out)
    with pytest.raises(RuntimeError):
        await sepay.handle_trusted_email_transaction(_cake_mail(SUBJECT_OK, _body(_stamp(18, 23), "Thành công")))
    monkeypatch.setattr(sepay.ctx, "cancel", real_cancel)

    await sepay.handle_trusted_email_transaction(_cake_mail(SUBJECT_OK, _body(_stamp(18, 40), "Thành công")))

    assert len(_live_rows()) == 1, "one notice cancelled two purchases"


def test_round2_the_fake_sheets_fixture_forgets_the_followups(request):
    """H: sepay keeps each ref's follow-up for the process. The shared fixture forgets it with the processed
    refs, or a ref another test already finished would skip its resume here."""
    sepay._followups["dup-probe"] = sepay._FOLLOWUP_DONE
    sepay._followups_running.add("dup-probe")

    request.getfixturevalue("fake_ss")

    assert "dup-probe" not in sepay._followups and "dup-probe" not in sepay._followups_running
