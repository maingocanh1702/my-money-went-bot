"""Phone notifications through the transaction pipeline (noti-ingestion Phase 1).

A notification is a third copy of a transaction the bot may already have from
SePay or from the bank's email. What that means for money is pinned here: one
row per real transaction whichever copy arrives first, never one row for two
real transactions, every declined copy written down, and an outcome the inbox
can show for every path.

Payloads are shaped like the parsers' output (parse_notification / parse_email).
"""
import hashlib
import importlib.util
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import gspread
import pytest
import pytz

import sheets as sh
from config import SHEETS as S
import handlers.sepay as sepay
from handlers.account_resolver import resolve_account
from handlers.sepay import TxOutcome

from tests.unit.test_phase1_sepay_flow import (  # noqa: F401  (fixture import)
    fake_world,
    _seed_account,
)
from tests.unit.test_sepay_event_identity import _payload as _sepay_payload

TZ = pytz.timezone("Asia/Ho_Chi_Minh")
WEEK = 7 * 24 * 60
ROOT = Path(__file__).resolve().parents[2]
RECORDED = TxOutcome("recorded")


@pytest.fixture
def world(fake_world, monkeypatch):
    """fake_world with the age windows pinned: a developer's environment must not move them."""
    monkeypatch.setattr(sepay, "INGESTION_START_AT", "")
    monkeypatch.setattr(sepay, "TX_MAX_AGE_MINUTES", 10)
    monkeypatch.setattr(sepay, "EMAIL_TX_MAX_AGE_MINUTES", WEEK)
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", WEEK)
    return fake_world


def _now():
    return datetime.now(TZ).replace(microsecond=0)


def _tx(source, *, amount=50_000, direction="out", hint="****1111", when=None,
        desc="CHUYEN TIEN CAFE", kind=None):
    """A parser-shaped payload. Each copy carries its own reference, as the real
    parsers produce: a notification and an email of one transaction never share one."""
    when = when or _now()
    payload = {
        "transferAmount": amount,
        "transferType": direction,
        "currency": "VND",
        "description": desc,
        "content": desc,
        "transactionDate": when.isoformat(),
        "referenceCode": hashlib.md5(
            f"{source}|{desc}|{when.isoformat()}|{amount}|{direction}|{kind}".encode()
        ).hexdigest()[:16],
        "_source": source,
        "_account_hint": hint,
    }
    if kind:
        payload["_event_kind"] = kind
    return payload


def _noti(**kw):
    return _tx("noti_tcb", **kw)


def _email(**kw):
    return _tx("email_tcb", **kw)


def _copy(family, when, *, amount=50_000, direction="out", hint="****1111",
          desc="CHUYEN TIEN CAFE", sepay_id=8001):
    """One copy of a transaction as its family's parser or provider delivers it."""
    if family in ("noti", "email"):
        return _tx(f"{family}_tcb", when=when, amount=amount, direction=direction, hint=hint, desc=desc)
    return _sepay_payload(sepay_id=sepay_id, amount=amount, tx_type=direction, desc=desc,
                          when=when.strftime("%Y-%m-%dT%H:%M:%S"))


async def _send(family, when, **kw):
    """Deliver one copy of a transaction through the entry point its family uses."""
    payload = _copy(family, when, **kw)
    if family == "noti":
        return await sepay.handle_trusted_noti_transaction(payload)
    if family == "email":
        return await sepay.handle_trusted_email_transaction(payload)
    return await sepay.handle_sepay_webhook(payload)


async def _outcome(family, when, **kw):
    """The same delivery through _handle_transaction itself, so email and SePay report an outcome too."""
    return await sepay._handle_transaction(_copy(family, when, **kw), trusted_email=family != "sepay")


def _unrelated_rows(count=60, family="sepay"):
    """Rows that pair with nothing (other amounts), recorded after the copy under test."""
    key = {"sepay": "sepay:555{:04d}", "noti": "noti_tcb:****{:04d}"}[family]
    for i in range(count):
        sh.append_transaction(_now().isoformat(), f"unrelated {i}", 1_000 + i, f"UNRELATED-{i}",
                              sh.fmt_month(_now()), account_source_key=key.format(i))


def _rows():
    """Transactions rows, header excluded."""
    return sh._sheet(S.TRANSACTIONS).get_all_values()[1:]


def _excluded():
    """Excluded Events rows as (source, ref_code, reason)."""
    try:
        rows = sh._sheet(S.EXCLUDED_EVENTS).get_all_values()[1:]
    except gspread.WorksheetNotFound:
        return []
    return [(r[2], r[3], r[7]) for r in rows]


def _seed_tcb(*hints):
    """TCB accounts onboarded through email, as they are in production today."""
    for hint in hints:
        _seed_account(account_id=f"tcb_{hint[-4:]}", source=f"email_tcb:{hint}")


def _seed_one_account_for_all_families():
    """One TCB account that every family's copy resolves to: SePay by its number, email and noti
    by the last four. The dedup no longer pairs copies booked to two accounts (FT-015)."""
    _seed_tcb("****1111")
    sh.add_source_key_to_account("tcb_1111", "sepay:1903999888")


# ─── The family ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("label, family", [
    ("noti_tcb", "noti"), ("NOTI_TCB", "noti"), (" noti_cake ", "noti"), ("noti", "noti"),
    ("email_tcb", "email"), ("email_cake", "email"), ("email", "email"),
    ("sepay", "sepay"), (" SePay ", "sepay"),
    ("", ""), (None, ""),
])
def test_source_family(label, family):
    assert sh.source_family(label) == family


def _row_with_u(value):
    return [""] * 20 + [value]


@pytest.mark.parametrize("row, family", [
    (_row_with_u("noti_tcb:****1111"), "noti"),
    (_row_with_u("email_cake:cake_cc"), "email"),
    (_row_with_u("sepay:123"), "sepay"),
    (_row_with_u(""), ""),
    ([""] * 20, ""),        # a legacy row has no column U at all
    ([], ""),
])
def test_row_source_family(row, family):
    assert sh.row_source_family(row) == family


@pytest.mark.parametrize("row_key, source, paired", [
    ("noti_tcb:****1111", "noti", False),
    ("noti_tcb:****1111", "noti_tcb", False),
    ("noti_tcb:****1111", "noti_cake", False),     # another bank's notification is still the same family
    ("noti_tcb:****1111", "email_tcb", True),
    ("noti_tcb:****1111", "email", True),
    ("noti_tcb:****1111", "sepay", True),
    ("noti_tcb:****1111", "", False),              # unknown never blocks
    ("email_tcb:****1111", "noti", True),
    ("email_tcb:****1111", "email_tcb", False),
    ("sepay:1903999888", "noti", True),
    ("", "noti", False),
])
def test_find_recent_duplicate_pairs_only_another_family(world, row_key, source, paired):
    when = _now().isoformat()
    sh.append_transaction(when, "cafe", 50_000, "REF-1", sh.fmt_month(_now()),
                          account_source_key=row_key)
    assert sh.find_recent_duplicate(50_000, "Tiền ra", when, source=source) is paired


# ─── Cross-source pairs, either order ───────────────────────────────────────

@pytest.mark.parametrize("first, second", [
    ("noti", "email"), ("email", "noti"), ("noti", "sepay"), ("sepay", "noti"),
])
async def test_one_transaction_seen_by_two_families_is_one_row(world, first, second):
    _seed_one_account_for_all_families()
    when = _now()

    first_outcome = await _send(first, when)
    second_outcome = await _send(second, when + timedelta(seconds=40))

    rows = _rows()
    assert len(rows) == 1, "one real transaction, one row"
    assert sh.row_source_family(rows[0]) == first
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        (second, "cross_source_duplicate")]
    if first == "noti":
        assert first_outcome == RECORDED
    if second == "noti":
        assert second_outcome == TxOutcome("duplicate", "cross_source")


# ─── Depth: the other copy was recorded long before ─────────────────────────
#
# A push can arrive days late (an offline phone) or be re-run by noti_reprocess
# long after its email or SePay copy was recorded. Past the last 50 rows the pair
# must still be found, or the push, which has its own reference, is a second row.

@pytest.mark.parametrize("first, age", [("email", timedelta(days=2)), ("sepay", timedelta(minutes=5))])
async def test_a_late_push_pairs_with_a_copy_recorded_sixty_rows_earlier(world, first, age):
    _seed_one_account_for_all_families()
    when = _now() - age                   # SePay's own window is 10 minutes, so its copy is recent
    assert await _outcome(first, when) == RECORDED
    _unrelated_rows()

    push = _noti(when=when)               # its transactionDate is the other copy's
    assert await sepay.handle_trusted_noti_transaction(push) == TxOutcome("duplicate", "cross_source")

    assert len(_rows()) == 61
    assert push["referenceCode"] not in [row[8] for row in _rows()]
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        ("noti", "cross_source_duplicate")]


@pytest.mark.parametrize("late", ["email", "sepay"])
async def test_a_late_email_or_sepay_copy_pairs_with_an_old_noti_row(world, late):
    _seed_one_account_for_all_families()
    when = _now() - timedelta(minutes=5)
    assert await sepay.handle_trusted_noti_transaction(_noti(when=when)) == RECORDED
    _unrelated_rows()

    assert await _outcome(late, when + timedelta(seconds=30)) == TxOutcome("duplicate", "cross_source")
    assert len(_rows()) == 61
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        (late, "cross_source_duplicate")]


@pytest.mark.parametrize("first, second", [("email", "sepay"), ("sepay", "email")])
@pytest.mark.parametrize("between, family, paired", [
    (49, "sepay", True), (51, "sepay", False),    # the old 50-row reach, unchanged
    (60, "noti", True),                           # noti rows do not count toward it
])
async def test_email_and_sepay_keep_their_fifty_row_reach_counted_without_noti_rows(
        world, first, second, between, family, paired):
    """Those two copies land minutes apart, and past the last 50 rows they were
    never compared. A burst of notifications in between (a busy hour, or forged
    with a leaked NOTI_SECRET) must not push the first copy out of reach."""
    _seed_one_account_for_all_families()
    when = _now() - timedelta(minutes=5)
    assert await _outcome(first, when) == RECORDED
    _unrelated_rows(between, family)

    expected = TxOutcome("duplicate", "cross_source") if paired else RECORDED
    assert await _outcome(second, when) == expected
    assert len(_rows()) == 1 + between + (0 if paired else 1)
    assert [(source, reason) for source, _ref, reason in _excluded()] == (
        [(second, "cross_source_duplicate")] if paired else [])


@pytest.mark.parametrize("family", ["noti", "email", "sepay"])
async def test_one_family_never_pairs_with_itself_at_any_depth(world, family):
    """Same amount, same second, three distinct transactions: three rows, near or far."""
    _seed_account()
    _seed_tcb("****1111")
    when = _now() - timedelta(minutes=5)
    assert await _outcome(family, when, desc="CAFE 1", sepay_id=8101) == RECORDED
    assert await _outcome(family, when, desc="CAFE 2", sepay_id=8102) == RECORDED
    _unrelated_rows()
    assert await _outcome(family, when, desc="CAFE 3", sepay_id=8103) == RECORDED
    assert len(_rows()) == 63
    assert _excluded() == []


async def test_a_reprocessed_masked_inbox_row_pairs_with_its_old_email_copy(world):
    """noti_reprocess runs the row as stored: the account number masked to its last 4."""
    from handlers.noti_process import process_notification

    _seed_tcb("****1111")
    when = (_now() - timedelta(hours=6)).replace(second=0)
    await sepay.handle_trusted_email_transaction(_email(when=when))      # 50,000 out of ****1111
    _unrelated_rows()
    stored = {
        "platform": "ios", "bank_hint": "tcb", "app_id": "",
        "title": "- VND 50,000", "subtitle": "",
        "body": "Account: **********1111\nBalance: VND 1,234,567\nTHANH TOAN CAFE",
        "posted_at": when.isoformat(), "notif_key": "", "device_id": "device-1",
        "client_version": "ios-shortcut-1",
    }

    result = await process_notification(stored, _now().isoformat(timespec="seconds"))

    assert (result.status, result.note, result.http_status) == ("duplicate", "cross_source", 200)
    assert len(_rows()) == 61
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        ("noti", "cross_source_duplicate")]


def _tx_row(when, *, amount=50_000, tx_type="Tiền ra", currency="VND",
            key="email_tcb:****1111", cancelled=""):
    """A Transactions row (A:V) holding only what the dedup reads."""
    row = [""] * 22
    row[1], row[6], row[7], row[15], row[20], row[21] = (
        when.isoformat(), tx_type, str(amount), currency, key, cancelled)
    return row


def _cache_rows(rows):
    """Serve these rows as the Transactions tab (the dedup reads the cached list)."""
    sh._tx_rows_cache.update({"ts": time.time(), "rows": rows})


@pytest.mark.parametrize("depth", [0, 60], ids=["recent", "past_50_rows"])
@pytest.mark.parametrize("change, source, paired", [
    ({}, "noti", True),
    ({"amount": 50_000.5}, "noti", True),
    ({"amount": 50_001}, "noti", False),                   # "within 1" is strict
    ({"tx_type": "Tiền vào"}, "noti", False),
    ({"currency": "HKD"}, "noti", False),
    ({"cancelled": "2026-12-01T10:00:00+07:00"}, "noti", False),
    ({"seconds": 179}, "noti", True),
    ({"seconds": 180}, "noti", False),                    # the window is strict
    ({"key": ""}, "noti", False),                         # an unknown family never blocks
    ({"key": "noti_tcb:****1111"}, "noti", False),        # a family never pairs with itself
    ({"key": "noti_tcb:****1111"}, "email", True),
    ({"key": "noti_tcb:****1111"}, "sepay", True),
    ({"key": "sepay:1903999888"}, "noti", True),
    ({}, "", False),
])
def test_the_pairing_rules_hold_at_every_depth(world, depth, change, source, paired):
    when = _now() - timedelta(days=1)
    change = dict(change)
    row_when = when - timedelta(seconds=change.pop("seconds", 0))
    unrelated = [_tx_row(when, amount=1_000 + i, key="sepay:1903999888") for i in range(depth)]
    _cache_rows([_tx_row(row_when, **change)] + unrelated)
    assert sh.find_recent_duplicate(50_000, "Tiền ra", when.isoformat(), source=source) is paired


@pytest.mark.parametrize("cell, value", [(1, "not a date"), (7, "not an amount")])
def test_an_unreadable_row_is_skipped_and_the_scan_goes_on(world, cell, value):
    """One broken row must not switch the check off for the older rows behind it."""
    when = _now() - timedelta(days=1)
    broken = _tx_row(when)
    broken[cell] = value
    filler = [_tx_row(when, amount=1_000 + i, key="sepay:1903999888") for i in range(60)]
    _cache_rows([_tx_row(when)] + filler + [broken])      # the pair is the oldest row, the broken one the newest
    assert sh.find_recent_duplicate(50_000, "Tiền ra", when.isoformat(), source="noti") is True


@pytest.mark.parametrize("notis_between", [0, 100])
@pytest.mark.parametrize("depth, paired", [(49, True), (50, False)])
def test_an_email_sepay_pair_reaches_back_fifty_rows_that_are_not_noti_rows(
        world, depth, paired, notis_between):
    """Every row the old window counted still counts: the delivery's own family,
    another family, no family (transfers, card payments) and cancelled rows.
    Noti rows, even a hundred right after the target, do not."""
    when = _now()
    kinds = [{"key": "email_cake:cake_cc"}, {"key": ""}, {"key": "sepay:1903999888"},
             {"key": "sepay:1903999888", "cancelled": "2026-12-01T10:00:00+07:00"}]
    counted = [_tx_row(when, amount=1_000 + i, **kinds[i % 4]) for i in range(depth)]
    notis = [_tx_row(when, amount=2_000 + i, key="noti_tcb:****9999") for i in range(notis_between)]
    _cache_rows([_tx_row(when, key="sepay:1903999888")] + notis + counted)
    assert sh.find_recent_duplicate(50_000, "Tiền ra", when.isoformat(), source="email") is paired


def test_a_noti_check_over_twenty_thousand_rows_stays_cheap(world):
    """A smoke bound, not a benchmark: the scan of every row must not parse every
    date. The pair it has to find is the oldest row, visited last."""
    when = _now()
    oldest = when - timedelta(days=14)
    rows = [_tx_row(oldest)] + [
        _tx_row(oldest + timedelta(minutes=i), amount=10_000 + i,
                key="email_tcb:****1111" if i % 2 else "sepay:1903999888")
        for i in range(1, 20_000)]
    _cache_rows(rows)

    started = time.perf_counter()
    missed = sh.find_recent_duplicate(5_000, "Tiền ra", when.isoformat(), source="noti")
    found = sh.find_recent_duplicate(50_000, "Tiền ra", (oldest + timedelta(seconds=30)).isoformat(),
                                     source="noti")
    elapsed = time.perf_counter() - started

    assert (missed, found) == (False, True)
    assert elapsed < 0.5, f"two scans of 20,000 rows took {elapsed:.3f}s"


async def test_two_notifications_of_the_same_amount_a_minute_apart_are_two_rows(world):
    """Same family, same text, same amount: two coffees, two rows."""
    _seed_tcb("****1111")
    when = _now()
    first = await sepay.handle_trusted_noti_transaction(_noti(when=when))
    second = await sepay.handle_trusted_noti_transaction(_noti(when=when + timedelta(seconds=60)))

    assert (first, second) == (RECORDED, RECORDED)
    assert len(_rows()) == 2
    assert _excluded() == []


# ─── The age window ─────────────────────────────────────────────────────────

async def test_a_notification_twelve_hours_late_is_recorded(world):
    """A phone that was offline sends late; SePay's ten minutes must not apply."""
    _seed_tcb("****1111")
    outcome = await sepay.handle_trusted_noti_transaction(_noti(when=_now() - timedelta(hours=12)))
    assert outcome == RECORDED
    assert len(_rows()) == 1


async def test_a_notification_older_than_its_window_is_excluded_and_written_down(world, monkeypatch):
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", 60)
    payload = _noti(when=_now() - timedelta(hours=2))

    assert await sepay.handle_trusted_noti_transaction(payload) == TxOutcome(
        "excluded", "older_than_max_age")
    assert _rows() == []
    assert _excluded() == [("noti", payload["referenceCode"], "older_than_max_age")]


async def test_a_notification_from_before_the_ingestion_start_is_excluded(world, monkeypatch):
    monkeypatch.setattr(sepay, "INGESTION_START_AT", "2026-09-01")
    payload = _noti(when=TZ.localize(datetime(2026, 8, 15, 9, 0)))

    assert await sepay.handle_trusted_noti_transaction(payload) == TxOutcome(
        "excluded", "before_ingestion_start")
    assert _excluded() == [("noti", payload["referenceCode"], "before_ingestion_start")]


async def test_with_an_ingestion_start_a_late_notification_after_it_is_recorded(world, monkeypatch):
    """INGESTION_START_AT replaces the age windows for noti exactly as for the other sources."""
    monkeypatch.setattr(sepay, "INGESTION_START_AT", "2026-01-01")
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", 60)
    outcome = await sepay.handle_trusted_noti_transaction(_noti(when=_now() - timedelta(hours=2)))
    assert outcome == RECORDED


@pytest.mark.parametrize("family, rows_left", [("noti", 0), ("email", 1), ("sepay", 0)])
async def test_each_family_keeps_its_own_window(world, monkeypatch, family, rows_left):
    """Three different windows, one two-hour-old transaction: only email's week takes it."""
    monkeypatch.setattr(sepay, "TX_MAX_AGE_MINUTES", 10)
    monkeypatch.setattr(sepay, "EMAIL_TX_MAX_AGE_MINUTES", WEEK)
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", 60)
    _seed_account()
    _seed_tcb("****1111")

    await _send(family, _now() - timedelta(hours=2))

    assert len(_rows()) == rows_left
    assert [reason for _s, _r, reason in _excluded()] == ["older_than_max_age"] * (1 - rows_left)


# ─── Cancellation ───────────────────────────────────────────────────────────

async def test_a_cancellation_notification_reverses_the_purchase(world):
    _seed_tcb("****1111")
    bought_at = _now() - timedelta(minutes=30)
    bought = await sepay.handle_trusted_noti_transaction(
        _noti(when=bought_at, amount=18_000, desc="GRAB RIDE"))
    assert bought == RECORDED

    outcome = await sepay.handle_trusted_noti_transaction(_noti(
        when=bought_at + timedelta(minutes=20), amount=18_000, desc="GRAB RIDE", kind="cancellation"))

    assert outcome == TxOutcome("cancellation")
    rows = _rows()
    assert len(rows) == 1, "a cancellation reverses a row, it does not add one"
    assert sh.is_cancelled(rows[0])
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        ("noti", "cancellation_applied")]


async def test_a_cancellation_with_nothing_to_reverse_is_still_written_down(world):
    _seed_tcb("****1111")
    outcome = await sepay.handle_trusted_noti_transaction(
        _noti(amount=18_000, desc="GRAB RIDE", kind="cancellation"))
    assert outcome == TxOutcome("cancellation")
    assert _rows() == []
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        ("noti", "cancellation_no_match")]


# ─── The resolver alias ─────────────────────────────────────────────────────

def test_an_account_onboarded_from_email_is_found_by_its_notification(world):
    _seed_tcb("****1111")
    result = resolve_account(_noti())
    assert (result.status, result.account_id) == ("matched", "tcb_1111")
    assert result.source_key == "noti_tcb:****1111", "column U must keep the noti family"
    assert result.identifier == "****1111"


async def test_the_row_keeps_the_noti_key_so_the_later_email_is_a_duplicate(world):
    """The regression the contract warns about: with the email-form key in column U
    the noti row would count as email, and the bank's own email of the same
    transaction would be recorded a second time."""
    _seed_tcb("****1111")
    when = _now()

    assert await sepay.handle_trusted_noti_transaction(_noti(when=when)) == RECORDED
    (row,) = _rows()
    assert row[16] == "tcb_1111"                  # col Q: the email-onboarded account
    assert row[20] == "noti_tcb:****1111"         # col U: the noti family

    await sepay.handle_trusted_email_transaction(_email(when=when + timedelta(seconds=90)))
    assert len(_rows()) == 1
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        ("email", "cross_source_duplicate")]


async def test_an_unknown_notification_account_is_onboarded_under_the_noti_key(world, monkeypatch):
    asked = []

    async def capture(source_key, identifier, row_num):
        asked.append((source_key, identifier, row_num))

    monkeypatch.setattr(sepay, "prompt_new_account", capture)
    assert resolve_account(_noti()).status == "new_identifier"

    assert await sepay.handle_trusted_noti_transaction(_noti()) == RECORDED
    assert asked == [("noti_tcb:****1111", "****1111", 2)]
    (row,) = _rows()
    assert (row[16], row[20]) == ("", "noti_tcb:****1111")


def test_the_noti_key_is_tried_before_the_email_alias(world):
    _seed_account(account_id="by_email", source="email_tcb:****1111")
    _seed_account(account_id="by_noti", source="noti_tcb:****1111")
    result = resolve_account(_noti())
    assert (result.account_id, result.source_key) == ("by_noti", "noti_tcb:****1111")


def test_the_alias_stays_inside_one_bank(world):
    _seed_account(account_id="cake_cc", source="email_cake:cake_cc")
    _seed_account(account_id="cake_1111", source="email_cake:****1111")

    cake = resolve_account({"_source": "noti_cake", "_account_hint": "cake_cc"})
    assert (cake.account_id, cake.source_key) == ("cake_cc", "noti_cake:cake_cc")
    tcb = resolve_account(_noti(hint="****1111"))
    assert (tcb.status, tcb.source_key) == ("new_identifier", "noti_tcb:****1111")


def test_an_email_does_not_try_the_noti_key(world):
    """The reverse alias is deferred: the email path is unchanged."""
    _seed_account(account_id="by_noti", source="noti_tcb:****1111")
    result = resolve_account(_email())
    assert (result.status, result.source_key) == ("new_identifier", "email_tcb:****1111")


def test_a_notification_without_a_hint_has_no_identifier(world):
    _seed_tcb("****1111")
    payload = _noti()
    del payload["_account_hint"]
    assert resolve_account(payload).status == "no_identifier"


# ─── Two Techcombank accounts ───────────────────────────────────────────────

def test_each_tcb_hint_resolves_to_its_own_account(world):
    _seed_tcb("****1111", "****2222")
    assert resolve_account(_noti(hint="****1111")).account_id == "tcb_1111"
    assert resolve_account(_noti(hint="****2222")).account_id == "tcb_2222"


async def test_a_transfer_between_own_accounts_records_both_legs(world):
    _seed_tcb("****1111", "****2222")
    when = _now()
    out = await sepay.handle_trusted_noti_transaction(
        _noti(amount=1_000_000, direction="out", hint="****1111", when=when, desc="CHUYEN A SANG B"))
    inn = await sepay.handle_trusted_noti_transaction(_noti(
        amount=1_000_000, direction="in", hint="****2222", when=when + timedelta(seconds=5),
        desc="CHUYEN A SANG B"))

    assert (out, inn) == (RECORDED, RECORDED)
    assert [(r[6], r[16], r[20]) for r in _rows()] == [
        ("Tiền ra", "tcb_1111", "noti_tcb:****1111"),
        ("Tiền vào", "tcb_2222", "noti_tcb:****2222"),
    ]
    assert _excluded() == []


async def test_the_email_and_noti_of_one_leg_pair_and_the_other_leg_is_kept(world):
    _seed_tcb("****1111", "****2222")
    when = _now()
    await sepay.handle_trusted_email_transaction(
        _email(amount=1_000_000, direction="out", hint="****1111", when=when))
    a_noti = await sepay.handle_trusted_noti_transaction(_noti(
        amount=1_000_000, direction="out", hint="****1111", when=when + timedelta(seconds=30)))
    b_noti = await sepay.handle_trusted_noti_transaction(_noti(
        amount=1_000_000, direction="in", hint="****2222", when=when + timedelta(seconds=35)))

    assert (a_noti, b_noti) == (TxOutcome("duplicate", "cross_source"), RECORDED)
    assert [(r[6], r[16], r[20]) for r in _rows()] == [
        ("Tiền ra", "tcb_1111", "email_tcb:****1111"),
        ("Tiền vào", "tcb_2222", "noti_tcb:****2222"),
    ]
    assert [(source, reason) for source, _ref, reason in _excluded()] == [
        ("noti", "cross_source_duplicate")]


# ─── A Sheets failure, then the retry ───────────────────────────────────────

async def test_a_failed_write_raises_and_the_retry_records_exactly_one_row(world, monkeypatch):
    """The HTTP layer answers 503 on the exception; the claim ledger makes the retry safe."""
    _seed_tcb("****1111")
    real_append = sh.append_transaction
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("Sheets 503")
        return real_append(*args, **kwargs)

    monkeypatch.setattr(sh, "append_transaction", flaky)
    payload = _noti()

    with pytest.raises(RuntimeError):
        await sepay.handle_trusted_noti_transaction(dict(payload))
    assert _rows() == []

    assert await sepay.handle_trusted_noti_transaction(dict(payload)) == RECORDED
    assert await sepay.handle_trusted_noti_transaction(dict(payload)) == TxOutcome(
        "duplicate", "same_ref")
    sh._processed_refs.clear()                  # as if the process had restarted
    sh._reset_processed_ref_cache()
    assert await sepay.handle_trusted_noti_transaction(dict(payload)) == TxOutcome(
        "duplicate", "same_ref")
    assert [r[8] for r in _rows()] == [payload["referenceCode"]]


async def test_an_exclusion_that_cannot_be_written_down_raises(world, monkeypatch):
    def down(*_a, **_k):
        raise RuntimeError("sheets unavailable")

    monkeypatch.setattr(sh, "_ensure_excluded_events_tab", down)
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", 60)
    with pytest.raises(sepay.ExcludedEventNotRecorded):
        await sepay.handle_trusted_noti_transaction(_noti(when=_now() - timedelta(hours=2)))


# ─── An outcome for every path ──────────────────────────────────────────────

async def test_an_incoming_notification_is_recorded(world):
    _seed_tcb("****1111")
    outcome = await sepay.handle_trusted_noti_transaction(_noti(direction="in"))
    assert outcome == RECORDED
    assert _rows()[0][6] == "Tiền vào"


async def test_an_auto_categorized_notification_is_recorded(world, monkeypatch):
    """The keyword-rule branch returns early; it must still report the row."""
    _seed_tcb("****1111")
    ran = []

    async def categorize(**kwargs):
        ran.append(kwargs["bucket_id"])

    monkeypatch.setattr(sepay, "_auto_categorize", categorize)
    monkeypatch.setattr(sh, "match_keyword_rule", lambda _desc: {
        "bucket_id": "daily_spending", "sub_label": "", "keyword": "cafe"})

    assert await sepay.handle_trusted_noti_transaction(_noti()) == RECORDED
    assert ran == ["daily_spending"]


@pytest.mark.parametrize("change, note", [
    ({"transferAmount": None}, "no_amount"),
    ({"transferAmount": "abc"}, "invalid_amount"),
    ({"transferAmount": "NaN"}, "non_finite_amount"),
    ({"transferAmount": "inf"}, "non_finite_amount"),
    ({"transferAmount": 0, "transferType": ""}, "unknown_type"),
])
async def test_an_unusable_payload_is_skipped_with_its_reason(world, change, note):
    outcome = await sepay.handle_trusted_noti_transaction({**_noti(), **change})
    assert outcome == TxOutcome("skipped", note)
    assert _rows() == [] and _excluded() == []


async def test_an_unauthenticated_sepay_delivery_is_skipped(world, monkeypatch):
    monkeypatch.setattr(sepay, "SEPAY_SECRET", "configured-secret")
    outcome = await sepay._handle_transaction(_sepay_payload(sepay_id=9001), trusted_email=False)
    assert outcome == TxOutcome("skipped", "invalid_secret")
    assert _rows() == []


async def test_a_notification_is_never_checked_against_the_sepay_secret(world, monkeypatch):
    """NOTI_SECRET was checked at the HTTP boundary; the payload carries no SePay key."""
    monkeypatch.setattr(sepay, "SEPAY_SECRET", "configured-secret")
    _seed_tcb("****1111")
    assert await sepay.handle_trusted_noti_transaction(_noti()) == RECORDED


async def test_a_retry_spanning_the_sepay_identity_upgrade_is_a_same_ref_duplicate(world, monkeypatch):
    monkeypatch.setattr(sepay, "SEPAY_LEGACY_REF_LOOKUP", True)   # opt-in since FT-029
    _seed_account()
    when = _now().strftime("%Y-%m-%dT%H:%M:%S")
    await sepay.handle_sepay_webhook(_sepay_payload(ref="FT99", when=when))
    outcome = await sepay._handle_transaction(
        _sepay_payload(sepay_id=4001, ref="FT99", when=when), trusted_email=False)
    assert outcome == TxOutcome("duplicate", "same_ref")
    assert len(_rows()) == 1


async def test_the_existing_entry_points_still_return_nothing(world):
    _seed_account()
    _seed_tcb("****1111")
    assert await sepay.handle_sepay_webhook(_sepay_payload(sepay_id=9101)) is None
    assert await sepay.handle_trusted_email_transaction(_email(amount=77_000)) is None
    assert len(_rows()) == 2


# ─── Configuration ──────────────────────────────────────────────────────────

_NEW_SETTINGS = ("NOTI_TX_MAX_AGE_MINUTES", "NOTI_INBOX_RETENTION_DAYS", "NOTI_INBOX_MAX_ROWS")


def _load_config(monkeypatch, **env):
    import dotenv

    for name in (*_NEW_SETTINGS, "EMAIL_TX_MAX_AGE_MINUTES"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda: False)   # ignore a developer's .env
    spec = importlib.util.spec_from_file_location("config_noti_pipeline_test", ROOT / "config.py")
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    return config


def test_the_new_settings_have_safe_defaults(monkeypatch):
    config = _load_config(monkeypatch)
    assert config.NOTI_TX_MAX_AGE_MINUTES == config.EMAIL_TX_MAX_AGE_MINUTES == WEEK
    assert config.NOTI_INBOX_RETENTION_DAYS == 30
    assert config.NOTI_INBOX_MAX_ROWS == 20000


def test_the_noti_window_follows_a_configured_email_window(monkeypatch):
    config = _load_config(monkeypatch, EMAIL_TX_MAX_AGE_MINUTES="500")
    assert config.NOTI_TX_MAX_AGE_MINUTES == 500


def test_the_new_settings_read_the_environment_and_keep_their_floors(monkeypatch):
    config = _load_config(monkeypatch, NOTI_TX_MAX_AGE_MINUTES="720",
                          NOTI_INBOX_RETENTION_DAYS="7", NOTI_INBOX_MAX_ROWS="5000")
    assert (config.NOTI_TX_MAX_AGE_MINUTES, config.NOTI_INBOX_RETENTION_DAYS,
            config.NOTI_INBOX_MAX_ROWS) == (720, 7, 5000)

    config = _load_config(monkeypatch, NOTI_TX_MAX_AGE_MINUTES="0",
                          NOTI_INBOX_RETENTION_DAYS="0", NOTI_INBOX_MAX_ROWS="5")
    assert (config.NOTI_TX_MAX_AGE_MINUTES, config.NOTI_INBOX_RETENTION_DAYS,
            config.NOTI_INBOX_MAX_ROWS) == (1, 1, 100)

    config = _load_config(monkeypatch, NOTI_INBOX_MAX_ROWS="lots")
    assert config.NOTI_INBOX_MAX_ROWS == 20000


def test_env_example_documents_the_new_settings():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in _NEW_SETTINGS:
        assert re.search(rf"^#?\s*{name}=", example, re.M), name
