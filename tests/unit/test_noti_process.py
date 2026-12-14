"""noti_process and the day ceilings around it (noti-ingestion Phase 1, review round 2).

A leaked token can aim forged debits at a credit card (its last four digits are on every receipt), and every
expense on a card rebuilds the cashback of the whole statement cycle; it can also push the pipeline all day long.
Pinned here: the day ceilings that bound both, what each kind of notification really costs in Sheets calls
(measured, not typed in), that a stored row keeps its age from when it was received, and three failure paths the
other suites did not drive. The real parser and the real pipeline, over the fake sheets.
"""
import math
from datetime import datetime, time, timedelta

import pytest
import pytz

import handlers.sepay as sepay
import sheets as sh
from handlers import noti_alerts, noti_ingest, noti_process
from i18n.core import t
from tests.conftest import FakeSpreadsheet, FakeWorksheet

from tests.unit.test_noti_webhook import (  # noqa: F401  (fixture import)
    ACCEPTED,
    OTP_PLAIN,
    PROMO,
    UNREADABLE,
    bot,
    excluded,
    fake_world,
    inbox,
    limiter_clock,
    live,
    now_vn,
    post,
    push,
    reprocess,
    seed_tcb,
    statuses,
    transactions,
)

CARD = "3333"   # the last four digits of the TCB credit card these tests onboard through email
VN = pytz.timezone("Asia/Ho_Chi_Minh")


def outgoing(n: int, account: str = "1111") -> dict:
    """The n-th of several different outgoing TCB pushes: its own amount, balance, memo and bank reference."""
    return push(3, title=f"- VND {n + 1},000",
                body=f"Account: ******{account}\nBalance: VND {n + 1},999,999\n"
                     f"WINMART HOMYLAND {n}. Ma tham chieu {100000 + n}")


def seed_credit_card(expenses_in_cycle: int = 0) -> None:
    """A TCB credit card onboarded through email, cashback active, as test_cashback_email_flow._seed_cc seeds Cake's,
    with `expenses_in_cycle` earlier expenses in the current statement cycle and their ledger lines."""
    sh.add_account(account_id="tcb_cc", name="TCB CC", acc_type="credit", currency="VND",
                   source_keys=[f"email_tcb:****{CARD}"], credit_limit=50_000_000, statement_day=15, due_day=25)
    sh.invalidate_accounts_cache()
    sh.upsert_card_config("tcb_cc", cashback_rate=0.20, min_eligible_spend=0, cap_period="statement_cycle",
                          alert_pct=0.80, active=True)
    sh.add_cashback_rule("tcb_cc", "Sieu thi", "mcc", "5411", monthly_cap=200000, per_tx_cap_tier="cakefreedom",
                         max_eligible_tx_per_day=1)
    sh._ensure_cashback_tiers_tab().update(
        "A2:D3", [["cakefreedom", 0, 199999, 10000], ["cakefreedom", 200000, "", 50000]])
    sh.add_mcc_map("WINMART", "5411", "Sieu thi")
    sh.invalidate_cashback_caches()
    last = None
    for n in range(expenses_in_cycle):
        when = now_vn() - timedelta(minutes=30 + n)
        last = sh.append_transaction(when, f"WINMART SEED {n}", 50_000 + n, f"seed{n}", sh.fmt_month(when),
                                     account_id="tcb_cc", ledger_tx_type="expense",
                                     account_source_key=f"noti_tcb:****{CARD}")
    if last is not None:
        sh.recompute_cashback_for_tx(last)       # the cycle's ledger lines, as the earlier expenses left them


@pytest.fixture
def day(monkeypatch):
    """The calendar day (Vietnam) of both day ceilings and of the alerts, movable. The alerts' clock is noon of it."""
    today = [now_vn().date()]
    monkeypatch.setattr(noti_process, "_today", lambda: today[0])
    monkeypatch.setattr(noti_ingest, "_vn_today", lambda: today[0])
    monkeypatch.setattr(noti_alerts, "_now", lambda: VN.localize(datetime.combine(today[0], time(12, 0))))
    return today


@pytest.fixture
def unthrottled(bot, monkeypatch):
    """The minute ceilings out of the way: these tests are about the day ceilings."""
    for name in ("PROCESS_LIMIT_PER_MIN", "PROCESS_TOKEN_LIMIT_PER_MIN", "NOTI_RATE_LIMIT_PER_MIN",
                 "AUTHENTICATED_LIMIT_PER_MIN", "INCOMING_LIMIT_PER_MIN", "DEFERRED_ROWS_PER_MIN"):
        monkeypatch.setattr(noti_ingest, name, 10_000)
    return bot


# ─── The credit-card expense ceiling (noti_process) ─────────────────────────

async def test_the_31st_credit_card_expense_of_a_day_is_kept_unrecorded_and_goes_through_the_next_day(unthrottled,
                                                                                                    day):
    seed_tcb("1111")
    seed_credit_card()
    ceiling = noti_process.CREDIT_EXPENSES_PER_DAY
    for n in range(ceiling):
        assert (await post(outgoing(n, account=CARD))).json() == ACCEPTED
    assert len(transactions()) == ceiling

    over = await post(outgoing(ceiling, account=CARD))

    assert over.status_code == 200 and over.json() == ACCEPTED
    assert statuses()[-1] == ("parse_failed", "credit_daily_cap")          # kept, and said why
    assert len(transactions()) == ceiling                                 # not recorded
    row = inbox()[-1]
    # The owner is told once, in so many words, and not as "could not read".
    assert unthrottled.sent.count(t("noti.alert.credit_cap", cap=ceiling)) == 1
    assert t("noti.alert.parse_failed", bank="tcb", row=row["_row"]) not in unthrottled.sent
    day[0] += timedelta(days=1)
    result = await reprocess(row)
    assert (result.status, result.note) == ("recorded", "")
    assert len(transactions()) == ceiling + 1


async def test_the_credit_ceiling_alert_goes_out_once_a_day_and_carries_only_the_ceiling(unthrottled, day,
                                                                                       monkeypatch):
    monkeypatch.setattr(noti_process, "CREDIT_EXPENSES_PER_DAY", 1)
    seed_tcb("1111")
    seed_credit_card()
    cap_alert = t("noti.alert.credit_cap", cap=1)
    await post(outgoing(0, account=CARD))                                 # the one allowed today
    await post(outgoing(1, account=CARD))                                 # held back: the owner is told
    await post(outgoing(2, account=CARD))                                 # held back again: not told again

    assert unthrottled.sent.count(cap_alert) == 1
    assert not any(text in cap_alert for text in ("WINMART", "HOMYLAND", "1903", CARD, "2,000", "tham chieu"))
    held = [row["_row"] for row in inbox() if row["note"] == "credit_daily_cap"]
    assert len(held) == 2
    assert not any(t("noti.alert.parse_failed", bank="tcb", row=r) in unthrottled.sent for r in held)
    await post(push(1, **UNREADABLE))                                     # really unreadable: the generic alert
    assert t("noti.alert.parse_failed", bank="tcb", row=inbox()[-1]["_row"]) in unthrottled.sent

    day[0] += timedelta(days=1)
    await post(outgoing(3, account=CARD))                                 # the next day's one
    await post(outgoing(4, account=CARD))                                 # held back: told again
    assert unthrottled.sent.count(cap_alert) == 2


async def test_only_outgoing_expenses_on_a_credit_card_count(unthrottled, day, monkeypatch):
    monkeypatch.setattr(noti_process, "CREDIT_EXPENSES_PER_DAY", 1)
    seed_tcb("1111")
    seed_credit_card()
    await post(outgoing(0))                                               # a bank account
    await post(outgoing(1))
    await post(push(1, title="+ VND 5,000",                                # money coming back onto the card
                    body=f"Account: ******{CARD}\nBalance: VND 1,000,000\nHOAN TIEN WINMART"))
    await post(outgoing(2, account=CARD))                                 # the one credit expense allowed today
    await post(outgoing(3, account=CARD))

    assert statuses() == [("recorded", "")] * 4 + [("parse_failed", "credit_daily_cap")]


async def test_an_account_lookup_that_fails_falls_through_to_the_pipeline(unthrottled, day, monkeypatch, capsys):
    """A lookup error must not turn into a transaction left unrecorded."""
    def unreadable(_parsed):
        raise RuntimeError("Accounts tab unreadable")

    monkeypatch.setattr(noti_process, "CREDIT_EXPENSES_PER_DAY", 0)       # any credit expense counted is refused
    monkeypatch.setattr(noti_process, "resolve_account", unreadable)
    seed_tcb("1111")
    seed_credit_card()

    assert (await post(outgoing(0, account=CARD))).json() == ACCEPTED

    assert statuses() == [("recorded", "")]
    assert "[noti-process] account check skipped: RuntimeError" in capsys.readouterr().out


# ─── The pipeline day ceiling (noti_ingest) ─────────────────────────────────

async def test_the_101st_pipeline_notification_of_a_day_is_deferred_and_promos_do_not_spend_it(unthrottled, day):
    for _ in range(5):
        assert (await post(push(1, **PROMO))).json() == ACCEPTED
    ceiling = noti_ingest.PROCESS_LIMIT_PER_DAY
    for _ in range(ceiling):
        assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED

    deferred = await post(push(1, **UNREADABLE))

    assert deferred.status_code == 200 and deferred.json() == ACCEPTED   # FT-005: stored, the bot runs it later
    assert len(inbox()) == 5 + ceiling + 1 and statuses()[-1] == ("captured", "deferred:day_in")
    assert (await post(push(1, **PROMO))).json() == ACCEPTED              # no amount: not this ceiling's business
    day[0] += timedelta(days=1)
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED
    assert statuses()[-1] == ("parse_failed", "")                         # a new day: run at once again


async def test_the_day_ceiling_is_spent_only_together_with_the_minute_ones(bot, day, limiter_clock, monkeypatch):
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_DAY", 2)
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_MIN", 1)
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED          # day 1 of 2
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED          # the minute ceiling: deferred
    assert statuses()[-1] == ("captured", "deferred:pipeline")
    limiter_clock[0] += 61
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED          # day 2 of 2: the deferral spent no day
    assert statuses()[-1] == ("parse_failed", "")
    limiter_clock[0] += 61
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED          # over the day: deferred
    assert statuses()[-1] == ("captured", "deferred:day_in")
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_DAY", 3)
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED          # and it spent no minute either
    assert statuses()[-1] == ("parse_failed", "")


# ─── What each kind of notification costs, measured ─────────────────────────

READ_CALLS = ("get_all_values", "col_values", "row_values", "cell")
WRITE_CALLS = ("append_row", "update", "update_cell", "delete_rows", "resize")


@pytest.fixture
def sheets_calls(monkeypatch):
    """{"reads", "writes"}: the Sheets API calls the fake receives. A tab lookup is a read, as in gspread (it fetches
    the spreadsheet metadata); creating a tab and a batch_update are one write each."""
    calls = {"reads": 0, "writes": 0}
    real_update = FakeWorksheet.update
    for name in READ_CALLS + WRITE_CALLS:
        def counted(self, *args, _real=getattr(FakeWorksheet, name),
                    _kind="reads" if name in READ_CALLS else "writes", **kwargs):
            calls[_kind] += 1
            return _real(self, *args, **kwargs)
        monkeypatch.setattr(FakeWorksheet, name, counted)

    def batch_update(self, data):
        calls["writes"] += 1
        for entry in data:
            real_update(self, entry["range"], entry["values"])

    real_lookup, real_add = FakeSpreadsheet.worksheet, FakeSpreadsheet.add_worksheet

    def lookup(self, name):
        calls["reads"] += 1
        return real_lookup(self, name)

    def add_worksheet(self, title, rows=100, cols=26):
        calls["writes"] += 1
        return real_add(self, title, rows, cols)

    monkeypatch.setattr(FakeWorksheet, "batch_update", batch_update)
    monkeypatch.setattr(FakeSpreadsheet, "worksheet", lookup)
    monkeypatch.setattr(FakeSpreadsheet, "add_worksheet", add_worksheet)
    return calls


async def test_the_minute_ceilings_hold_a_leaked_token_inside_its_share_of_the_sheets_quota(bot, limiter_clock,
                                                                                            sheets_calls):
    """About 60 reads and 60 writes a minute, shared with SePay, email and Telegram: at its minute ceilings (3 that
    reach the pipeline, the rest of the 6 without an amount) a token may take 70 percent of the reads and 60 percent
    of the writes. Measured with warm caches. A credit-card expense does not fit that share (it rebuilds the
    cycle's cashback); what bounds it is the credit ceiling, at most a few minutes of such bursts a day."""
    seed_tcb("1111")
    seed_credit_card(expenses_in_cycle=20)

    async def cost(payload):
        limiter_clock[0] += 61                                    # each in its own minute: the ceilings stay real
        sheets_calls.update(reads=0, writes=0)
        assert (await post(payload)).status_code == 200
        return sheets_calls["reads"], sheets_calls["writes"]

    for payload in (outgoing(0), outgoing(50, account=CARD), push(1, **PROMO)):
        await cost(payload)                                       # warm the caches, create the tabs
    plain = await cost(outgoing(1))
    credit = await cost(outgoing(51, account=CARD))
    duplicate = await cost(outgoing(1))
    promo = await cost(push(1, **PROMO))
    assert [s for s, _ in statuses()[-4:]] == ["recorded", "recorded", "duplicate", "skipped_non_tx"]

    through = noti_ingest.PROCESS_LIMIT_PER_MIN
    others = noti_ingest.PROCESS_TOKEN_LIMIT_PER_MIN - through
    pipeline = (max(plain[0], duplicate[0]), max(plain[1], duplicate[1]))
    assert through * pipeline[0] + others * promo[0] <= 42, (plain, duplicate, promo)
    assert through * pipeline[1] + others * promo[1] <= 36, (plain, duplicate, promo)

    assert noti_process.CREDIT_EXPENSES_PER_DAY < noti_ingest.PROCESS_LIMIT_PER_DAY
    if through * credit[0] + others * promo[0] > 42 or through * credit[1] + others * promo[1] > 36:
        assert math.ceil(noti_process.CREDIT_EXPENSES_PER_DAY / through) <= 10, credit


# ─── A stored row keeps its age from when it was received ───────────────────

async def test_a_row_received_ten_days_ago_and_reprocessed_today_is_recorded(bot):
    seed_tcb("1111")
    received = now_vn() - timedelta(days=10)
    fields = push(1, posted_at=(received - timedelta(minutes=1)).isoformat())

    result = await noti_process.process_notification(fields, received.isoformat())

    assert (result.status, result.note) == ("recorded", "")
    assert len(transactions()) == 1 and excluded() == []


async def test_a_row_reprocessed_weeks_later_still_pairs_with_its_email_copy_far_back(bot):
    """as_of moves the age window, not the pairing: a pair with the noti family is looked for in every
    Transactions row, so an email copy recorded 60+ rows earlier still makes the reprocess a duplicate."""
    seed_tcb("1111")
    when = (now_vn() - timedelta(days=20)).replace(second=0)
    sh.append_transaction(when, "NGUYEN VAN A chuyen tien", 10000.0, "email-ref-20d", sh.fmt_month(when),
                          tx_type="Tiền vào", account_id="tcb_1111", ledger_tx_type="income",
                          account_source_key="email_tcb:****1111")
    for n in range(65):                                       # out of the old 50-row reach
        later = now_vn() - timedelta(days=19, minutes=-n)
        sh.append_transaction(later, f"other {n}", 1_000 + n, f"other{n}", sh.fmt_month(later),
                              account_source_key="sepay:1903999888")
    rows_before = len(transactions())

    result = await noti_process.process_notification(push(1, posted_at=when.isoformat()),
                                                     (when + timedelta(minutes=1)).isoformat())

    assert (result.status, result.note) == ("duplicate", "cross_source")
    assert len(transactions()) == rows_before
    assert excluded() == [("noti", "cross_source_duplicate")]


async def test_a_naive_received_at_is_read_as_vietnam_time(bot):
    seed_tcb("1111")
    received = (now_vn() - timedelta(days=10)).replace(tzinfo=None)
    fields = push(1, posted_at=(received - timedelta(days=7) + timedelta(hours=3)).isoformat())

    result = await noti_process.process_notification(fields, received.isoformat())

    assert (result.status, result.note) == ("recorded", "")


async def test_a_push_received_now_about_a_transaction_ten_days_old_is_still_excluded(bot):
    seed_tcb("1111")
    assert (await post(push(1, posted_at=(now_vn() - timedelta(days=10)).isoformat()))).json() == ACCEPTED
    assert statuses() == [("excluded", "older_than_max_age")]
    assert transactions() == []


async def test_a_received_at_in_the_future_counts_as_now(bot):
    """A wrong received_at cell must not push a fresh transaction out of its window."""
    seed_tcb("1111")
    fields = push(1, posted_at=(now_vn() - timedelta(days=1)).isoformat())

    result = await noti_process.process_notification(fields, (now_vn() + timedelta(days=7)).isoformat())

    assert (result.status, result.note) == ("recorded", "")


async def test_before_the_ingestion_start_is_still_excluded_when_reprocessed(bot, monkeypatch):
    monkeypatch.setattr(sepay, "INGESTION_START_AT", (now_vn() - timedelta(days=5)).date().isoformat())
    seed_tcb("1111")
    received = now_vn() - timedelta(days=10)
    fields = push(1, posted_at=(received - timedelta(minutes=1)).isoformat())

    result = await noti_process.process_notification(fields, received.isoformat())

    assert (result.status, result.note) == ("excluded", "before_ingestion_start")
    assert transactions() == []


# ─── Failure paths ──────────────────────────────────────────────────────────

async def test_a_failure_after_the_row_is_written_is_a_503_and_the_retry_a_same_ref_duplicate(bot, monkeypatch):
    """A Sheets failure in the picker step of an expense. (A Telegram failure on a notice no longer fails the
    request at all, FT-014; the retry now also puts the picker out, see tests/unit/test_sec_r1_pipeline.py.)"""
    seed_tcb("1111")
    calls = []
    real_frequent = sh.get_frequent_categories

    def sheets_down_once(k=3):
        calls.append(k)
        if len(calls) == 1:
            raise ConnectionError("Sheets unreachable")
        return real_frequent(k)

    monkeypatch.setattr(sh, "get_frequent_categories", sheets_down_once)
    payload = live(3)

    failed = await post(payload)

    assert failed.status_code == 503 and failed.json() == {"ok": False, "error": "retryable processing failure"}
    assert len(transactions()) == 1                               # the row was written before the failure
    retried = await post(payload)
    assert retried.json() == ACCEPTED
    assert statuses() == [("error", "ConnectionError"), ("duplicate", "same_ref")]
    assert len(transactions()) == 1


async def test_two_different_pushes_of_one_amount_in_one_minute_are_two_transactions(bot):
    """Same title, same memo, the same posted minute: only the Balance line tells them apart, and it does."""
    seed_tcb("1111")
    minute = now_vn().replace(second=0).isoformat()
    for balance in ("1,010,000", "1,020,000"):
        payload = push(1, posted_at=minute,
                       body=f"Account: ******1111\nBalance: VND {balance}\nNGUYEN VAN A chuyen tien")
        assert (await post(payload)).json() == ACCEPTED
    assert statuses() == [("recorded", "")] * 2
    assert len(transactions()) == 2


@pytest.mark.parametrize("posted_at", ["", "Dec 4, 2026", "hom nay", "2026-12-04", "04/12/2026"])
async def test_a_push_without_a_usable_time_is_kept_and_alerted_not_recorded(bot, posted_at):
    """With no time to key it by, two different transfers could share one key (Slice A's guard). A date alone is
    what a Shortcut's Format Date step without its time option sends: the key would be the day, so two pushes of
    one day with the same memo and resulting balance would share it (round 4 code review)."""
    seed_tcb("1111")
    assert (await post(push(1, posted_at=posted_at))).json() == ACCEPTED
    assert statuses() == [("parse_failed", "")]
    assert len(bot.sent) == 1 and transactions() == []
