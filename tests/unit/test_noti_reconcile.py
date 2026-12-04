"""scripts/noti_reconcile.py — the shadow-week report. Its verdict (`GATE: clean`) decides whether the notification
channel is trusted with real money, so the classification is pinned scenario by scenario: what pairs, what does
not, and what is a duplicate that slipped through versus a notification that was missed. Read-only, and never
prints a notification's text, a memo, an account number or a reference.
"""
import itertools
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import noti_reconcile as rc  # noqa: E402
from tests.unit.test_phase1_sepay_flow import fake_world  # noqa: E402,F401  (fixture import)

VN = timezone(timedelta(hours=7))
T0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=VN)
OUT, IN = "tiền ra", "tiền vào"


def d(family, at=0.0, *, recorded=True, amount=50_000, direction=OUT, currency="VND", bank=None, account=""):
    """A delivery `at` seconds after T0. noti and email rows are Techcombank unless told otherwise."""
    if bank is None:
        bank = "tcb" if family in ("noti", "email") and recorded else ""
    return rc.Delivery(family, recorded, amount, direction, currency, T0 + timedelta(seconds=at), bank, account)


def x(family, at=0.0, **kw):
    """The same, but an Excluded Events line (declined as a cross-source duplicate): no bank, no account."""
    return d(family, at, recorded=False, bank="", **kw)


def run(deliveries, window=180, expected=()):
    return rc.reconcile(list(deliveries), window, expected)


def kinds(deliveries, **kw):
    return sorted(c.kind for c in run(deliveries, **kw))


def shape(clusters):
    """Each cluster as the sorted (family, seconds after T0) of its deliveries."""
    return sorted(tuple(sorted((m.family, (m.at - T0).total_seconds()) for m in c.deliveries)) for c in clusters)


# ─── matched ─────────────────────────────────────────────────────

@pytest.mark.parametrize("deliveries", [
    [d("noti", 0), x("email", 40)],                  # the notification was recorded, the email declined as a duplicate
    [d("email", 0), x("noti", 40)],                  # the email was recorded first, the notification declined
    [x("noti", 0), d("email", 40)], [d("noti", 40), x("email", 0)],       # and in the other order in time
    [d("noti", 0), x("sepay", 20)], [d("sepay", 0), x("noti", 20)],
])
def test_one_recorded_and_one_declined_copy_is_one_matched_transaction(deliveries):
    assert kinds(deliveries) == ["matched"]


def test_a_matched_transaction_carries_its_banks_label_and_day():
    (cluster,) = run([x("noti", 0), d("email", 40)])
    assert cluster.kind == "matched" and cluster.bank == "tcb" and cluster.day == date(2026, 12, 3)


def test_a_transaction_belongs_to_the_vietnam_day_of_its_earliest_delivery():
    late = datetime(2026, 12, 3, 23, 59, 50, tzinfo=VN)
    noti = rc.Delivery("noti", True, 50_000, OUT, "VND", late, "tcb")
    email = rc.Delivery("email", False, 50_000, OUT, "VND", late + timedelta(seconds=40), "")
    (cluster,) = rc.reconcile([email, noti], 180)
    assert cluster.day == date(2026, 12, 3)          # 40 s later it is already Dec 4, but the first copy decides
    utc_evening = rc.Delivery("noti", True, 50_000, OUT, "VND", datetime(2026, 12, 3, 17, 30, tzinfo=timezone.utc), "tcb")
    assert rc.reconcile([utc_evening], 180)[0].day == date(2026, 12, 4)     # 17:30 UTC is 00:30 in Vietnam


# ─── duplicates and misses ───────────────────────────────────────

def test_a_notification_alone_is_notification_only():
    assert kinds([d("noti", 0)]) == ["notification_only"]


def test_an_email_alone_is_a_miss_when_the_bank_has_notifications_in_the_range():
    assert kinds([d("noti", 0), x("email", 30), d("email", 3600)]) == ["email_only", "matched"]


def test_an_email_alone_for_a_bank_without_any_notification_is_not_a_miss():
    """Cake is on email only: its emails must not turn the gate red."""
    got = kinds([d("noti", 0), x("email", 30), d("email", 100, bank="cake", amount=1), d("email", 5000, bank="hangseng", amount=2)])
    assert got == ["matched", "no_noti_bank", "no_noti_bank"]


def test_a_bank_the_owner_names_counts_as_on_notifications_even_with_none_in_the_data():
    """A phone that never delivered anything: without this every email would be "no notifications" and the gate clean."""
    assert kinds([d("email", 0), d("email", 600, amount=1)]) == ["no_noti_bank", "no_noti_bank"]
    assert kinds([d("email", 0), d("email", 600, amount=1)], expected=("tcb",)) == ["email_only", "email_only"]


def test_a_notification_declined_as_a_duplicate_still_shows_its_bank_is_on_notifications():
    """Every notification came AFTER its email, so each is only an Excluded Events line (no bank). The bank is
    still on notifications: its partner, the email row, names it. An email with no notification is then a miss."""
    got = kinds([x("noti", 0), d("email", 30), d("email", 3600, amount=2)])
    assert got == ["email_only", "matched"]
    assert kinds([x("noti", 0), d("email", 30), d("email", 3600, amount=2, bank="cake")]) == ["matched", "no_noti_bank"]


def test_an_email_declined_with_no_recorded_copy_beside_it_is_declined_unpaired_not_no_noti_bank():
    """CHANGED (review ~108): it used to read no_noti_bank, "not a miss", because an Excluded Events line carries no
    bank. But a declined copy with nothing recorded next to it is a transaction that may be in no tab."""
    assert kinds([d("noti", 0, amount=7), x("email", 5000)]) == ["declined_unpaired", "notification_only"]


@pytest.mark.parametrize("deliveries", [
    [d("noti", 0), d("email", 30)],                          # both recorded: the dedup let a duplicate through
    [d("email", 0), d("noti", 30)],
    [d("noti", 0), d("sepay", 30)],
    [d("noti", 0), x("email", 10), d("sepay", 20)],          # one declined, but two others were recorded
    [x("noti", 0), d("email", 10), d("sepay", 20)],
])
def test_two_recorded_copies_of_one_transaction_are_a_slipped_duplicate(deliveries):
    assert kinds(deliveries) == ["both_recorded"]


def test_a_recorded_noti_with_two_declined_copies_is_still_matched():
    assert kinds([d("noti", 0), x("email", 10), x("sepay", 20)]) == ["matched"]


def test_sepay_without_a_notification_is_sepay_only_and_never_a_miss():
    assert kinds([d("sepay", 0)]) == ["sepay_only"]
    # CHANGED (review ~134): the second is a declined line with no recorded copy beside it (the same family never
    # pairs), so it is declined_unpaired, no longer a second sepay_only.
    assert kinds([d("sepay", 0), x("sepay", 5)]) == ["declined_unpaired", "sepay_only"]


# ─── two of one family are two transactions ──────────────────────

def test_two_purchases_of_one_family_are_two_transactions_not_one_duplicate():
    assert kinds([d("noti", 0), d("noti", 60)]) == ["notification_only", "notification_only"]
    assert kinds([d("noti", 0), d("email", 5, recorded=False), d("noti", 60)]) == ["matched", "notification_only"]
    assert kinds([d("noti", 0), d("noti", 60), x("email", 30), x("email", 90)]) == ["matched", "matched"]


def test_two_same_amount_emails_with_notifications_around_are_two_misses():
    assert kinds([d("noti", 10_000, amount=1), d("email", 0), d("email", 60)]) == \
        ["email_only", "email_only", "notification_only"]


def test_closest_first_pairs_each_copy_with_its_own_partner():
    """Listed out of time order. Pairing in list order would cross them (0-65, 60-5); closest first does not."""
    got = run([d("noti", 0), d("noti", 60), x("email", 65), x("email", 5)])
    assert shape(got) == [(("email", 5.0), ("noti", 0.0)), (("email", 65.0), ("noti", 60.0))]


# ─── the account check ───────────────────────────────────────────

def test_conflicting_account_endings_never_pair():
    """The bot's dedup ignores the account. Pairing a notification of one account with the email of another would
    hide a copy it wrongly dropped, so the two show as what they are: a miss and a notification alone."""
    got = run([d("noti", 0, account="2222"), d("email", 20, account="1111")])
    assert sorted(c.kind for c in got) == ["email_only", "notification_only"]


@pytest.mark.parametrize("noti_account, email_account", [("1111", "1111"), ("1111", ""), ("", "1111"), ("", "")])
def test_the_same_or_an_unknown_account_pairs(noti_account, email_account):
    (cluster,) = run([d("noti", 0, account=noti_account), d("email", 20, account=email_account)])
    assert {m.family for m in cluster.deliveries} == {"noti", "email"}


def test_two_accounts_receiving_the_same_amount_in_the_same_minute_each_keep_their_own_email():
    """Without the account check the closest-first pairing crosses them: noti-1111 with the 2222 email at 2 s."""
    got = run([d("noti", 0, account="1111"), d("noti", 5, account="2222"),
               d("email", 8, account="1111"), d("email", 2, account="2222")])
    assert sorted(c.kind for c in got) == ["both_recorded", "both_recorded"]
    for cluster in got:
        accounts = {m.account for m in cluster.deliveries}
        assert len(accounts) == 1                     # never 1111 with 2222


def test_an_unknown_identity_in_the_middle_cannot_join_two_known_ones():
    """noti 1111 - email (no account) - sepay 2222: the email may pair with one of them, never bridge both."""
    got = run([d("noti", 0, account="1111"), d("email", 30), d("sepay", 60, account="2222")])
    assert sorted(c.kind for c in got) == ["both_recorded", "sepay_only"]
    assert shape(got) == [(("email", 30.0), ("noti", 0.0)), (("sepay", 60.0),)]


def test_two_known_banks_that_differ_never_pair():
    """Same amount in the same minute at Techcombank and at Cake: two transactions, whatever the dedup did."""
    got = run([d("noti", 0), d("email", 20, bank="cake")])
    assert sorted(c.kind for c in got) == ["no_noti_bank", "notification_only"]


# ─── what makes two copies the same transaction ──────────────────

@pytest.mark.parametrize("gap, paired", [(0, True), (1, True), (179, True), (179.99, True), (180, False), (181, False)])
def test_the_window_edge_is_the_bots_strict_less_than(gap, paired):
    got = run([d("noti", 0), x("email", gap)], window=180)
    assert (len(got) == 1) is paired


def test_the_window_is_the_one_it_is_given_not_a_copy_of_the_bots_180():
    assert len(run([d("noti", 0), x("email", 200)], window=240)) == 1
    assert len(run([d("noti", 0), x("email", 100)], window=60)) == 2


def test_gaps_before_and_after_pair_alike():
    assert len(run([d("noti", 100), x("email", 0)])) == 1 and len(run([d("noti", 0), x("email", 100)])) == 1


@pytest.mark.parametrize("other", [
    {"amount": 50_001}, {"amount": 49_999}, {"direction": IN}, {"currency": "HKD"},
])
def test_amount_direction_and_currency_must_agree(other):
    assert len(run([d("noti", 0), x("email", 20, **other)])) == 2


def test_an_amount_within_one_is_the_same_amount_like_the_bots_dedup():
    assert len(run([d("noti", 0, amount=300.00, currency="HKD"), x("email", 20, amount=300.40, currency="HKD")])) == 1
    assert len(run([d("noti", 0, amount=300.00, currency="HKD"), x("email", 20, amount=301.00, currency="HKD")])) == 2


def test_a_refund_of_the_same_amount_is_not_the_purchase_it_reverses():
    assert kinds([d("noti", 0, direction=OUT), d("email", 30, direction=IN)]) == ["email_only", "notification_only"]


def test_nothing_is_clustered_across_a_gap_of_a_day():
    # CHANGED: the declined email, a day away, has no recorded copy beside it: declined_unpaired (it read no_noti_bank)
    assert kinds([d("noti", 0), x("email", 86_400)]) == ["declined_unpaired", "notification_only"]


# ─── sheet rows -> deliveries ────────────────────────────────────

def _tx_row(at, amount, kind="Tiền ra", source="noti_tcb:****1111", currency="VND", cancelled="", ref="ref-1", desc="memo"):
    row = [""] * 22
    row[1], row[5], row[6], row[7], row[8], row[15], row[20], row[21] = (
        at.isoformat(), desc, kind, amount, ref, currency, source, cancelled)
    return row


_REFS = itertools.count(1)


def _excluded_row(at, amount, source="email", reason="cross_source_duplicate", kind="Tiền ra", currency="VND", ref=None,
                  desc="memo"):
    """An Excluded Events row. Every call gets its own ref_code unless a test names one: lines with the same
    source and ref count once."""
    ref = f"ref-{next(_REFS)}" if ref is None else ref
    return ["2026-12-03 12:00:05", at.strftime("%Y-%m-%d %H:%M:%S"), source, ref, amount, currency, kind, reason, desc]


@pytest.mark.parametrize("source, family, bank, account", [
    ("noti_tcb:****1111", "noti", "tcb", "1111"),
    ("email_tcb:19031234567888", "email", "tcb", "7888"),
    ("email_cake:cake_cc", "email", "cake", ""),                     # no 4 trailing digits: unknown account
    ("email_cake:cake_main", "email", "cake", ""),
    ("email_hangseng:123-456999-789", "email", "hangseng", ""),
    ("noti_tcb:1903***888", "noti", "tcb", ""),                      # only 3 digits visible: unknown, never guessed
    ("sepay:1903999888", "sepay", "", "9888"),                       # SePay names no bank
    ("NOTI_TCB:****2222", "noti", "tcb", "2222"),
])
def test_a_transaction_row_gives_family_bank_and_account_ending_from_column_u(fake_ss, source, family, bank, account):
    (delivery,) = rc.load_deliveries([_tx_row(T0, "50.000", source=source)], [])
    assert (delivery.family, delivery.bank, delivery.account, delivery.recorded) == (family, bank, account, True)


def test_a_transaction_row_gives_amount_direction_currency_and_time(fake_ss):
    rows = [_tx_row(T0, "2.000.000", "Tiền vào"), _tx_row(T0, "300.50", "Tiền ra", currency="hkd", source="email_hangseng:123")]
    one, two = rc.load_deliveries(rows, [])
    assert (one.amount, one.direction, one.currency, one.at) == (2_000_000, IN, "VND", T0)
    assert (two.amount, two.direction, two.currency) == (300.50, OUT, "HKD")


def test_rows_that_are_no_delivery_are_left_out(fake_ss):
    rows = [
        _tx_row(T0, "50.000", cancelled="2026-12-03 12:05"),         # cancelled by the owner
        _tx_row(T0, "50.000", source=""),                            # no source: a /transfer or a legacy row
        _tx_row(T0, "50.000", source="manual:abc"),                  # a family reconcile does not know
        _tx_row(T0, "", source="noti_tcb:****1111"), _tx_row(T0, "not money"), _tx_row(T0, "0"),
        [""] * 3,
        _tx_row(T0, "50.000"),                                       # the one that counts
    ]
    undated = _tx_row(T0, "50.000")
    undated[1] = "not a time"                                        # a source and an amount, but no instant to place it
    assert len(rc.load_deliveries(rows + [undated], [])) == 1


def test_excluded_events_count_only_when_declined_as_a_cross_source_duplicate(fake_ss):
    excluded = [
        _excluded_row(T0, 50_000, "email"), _excluded_row(T0, 50_000, "noti"), _excluded_row(T0, 50_000, "sepay"),
        _excluded_row(T0, 50_000, "email", reason="older_than_max_age"),
        _excluded_row(T0, 50_000, "email", reason="before_ingestion_start"),
        _excluded_row(T0, 50_000, "email", reason="cancellation_applied"),
        _excluded_row(T0, 50_000, "carrier-pigeon"),                 # a source reconcile does not know
        _excluded_row(T0, "", "email"), ["short"],
    ]
    got = rc.load_deliveries([], excluded)
    assert [(g.family, g.recorded, g.bank, g.account) for g in got] == [
        ("email", False, "", ""), ("noti", False, "", ""), ("sepay", False, "", "")]
    assert got[0].direction == OUT and got[0].amount == 50_000 and got[0].at == T0


def test_an_excluded_event_carries_its_own_currency_and_direction(fake_ss):
    (got,) = rc.load_deliveries([], [_excluded_row(T0, "300", "noti", currency="hkd", kind="Tiền vào")])
    assert (got.currency, got.direction, got.amount) == ("HKD", IN, 300)


def test_cancelled_rows_are_ignored_so_their_partner_is_alone(fake_ss):
    rows = [_tx_row(T0, "50.000", cancelled="x", source="noti_tcb:****1111"), _tx_row(T0, "9.000", source="noti_tcb:****1111")]
    deliveries = rc.load_deliveries(rows, [_excluded_row(T0 + timedelta(seconds=30), 50_000, "email")])
    # CHANGED: the declined email is left with no recorded copy beside it (the owner cancelled that row), so it reads
    # declined_unpaired; it used to read no_noti_bank. Cancelling a transaction that had a declined copy shows up here.
    assert sorted(c.kind for c in run(deliveries)) == ["declined_unpaired", "notification_only"]


# ─── the range ───────────────────────────────────────────────────

def _bank_row(family, at, bank="tcb", recorded=True):
    return rc.Delivery(family, recorded, 50_000, OUT, "VND", at, bank if recorded else "")


def test_a_pair_across_midnight_at_the_start_of_the_range_is_not_reported_as_an_orphan():
    """23:59:50 the day before and its email at 00:00:20: ONE transaction of the day before, not an email_only today."""
    before = datetime(2026, 12, 2, 23, 59, 50, tzinfo=VN)
    deliveries = [_bank_row("noti", before), _bank_row("email", before + timedelta(seconds=30), recorded=False),
                  _bank_row("noti", T0, bank="tcb"), _bank_row("email", T0 + timedelta(seconds=1000))]
    got = rc.clusters_in_range(deliveries, date(2026, 12, 3), date(2026, 12, 3), 180)
    assert sorted(c.kind for c in got) == ["email_only", "notification_only"]       # only today's two strays remain
    assert all(c.day == date(2026, 12, 3) for c in got)


def test_a_pair_across_midnight_at_the_end_of_the_range_is_one_matched_transaction_of_the_last_day():
    late = datetime(2026, 12, 3, 23, 59, 50, tzinfo=VN)
    deliveries = [_bank_row("noti", late), _bank_row("email", late + timedelta(seconds=30), recorded=False)]
    got = rc.clusters_in_range(deliveries, date(2026, 12, 3), date(2026, 12, 3), 180)
    assert [(c.kind, c.day) for c in got] == [("matched", date(2026, 12, 3))]


def test_deliveries_far_outside_the_range_are_not_reported():
    old = datetime(2026, 11, 1, 12, 0, tzinfo=VN)
    assert rc.clusters_in_range([_bank_row("noti", old)], date(2026, 12, 1), date(2026, 12, 7), 180) == []


def test_one_bank_only_and_it_counts_as_on_notifications():
    deliveries = [_bank_row("email", T0), _bank_row("email", T0 + timedelta(hours=1), bank="cake")]
    both = rc.clusters_in_range(deliveries, date(2026, 12, 3), date(2026, 12, 3), 180)
    assert sorted(c.kind for c in both) == ["no_noti_bank", "no_noti_bank"]
    only = rc.clusters_in_range(deliveries, date(2026, 12, 3), date(2026, 12, 3), 180, bank="tcb")
    assert [(c.kind, c.bank) for c in only] == [("email_only", "tcb")]


# ─── OTP-dropped notifications ───────────────────────────────────

def _otp(day="2026-12-03", bank="tcb", note="", status="dropped_otp", received="12:00:00"):
    return {"status": status, "bank_hint": bank, "note": note, "received_at": f"{day}T{received}+07:00"}


def test_dropped_otp_is_counted_per_bank_and_day_with_the_tx_shaped_split():
    inbox = [_otp(), _otp(note="tx_shaped"), _otp(note="tx_shaped", received="23:30:00"),
             _otp(day="2026-12-04"), _otp(bank="?"), _otp(bank="Ma xac thuc 482913"),
             _otp(status="captured"), _otp(status="recorded", note="tx_shaped")]
    got = rc.dropped_otp_counts(inbox, date(2026, 12, 1), date(2026, 12, 7))
    assert got == {("tcb", date(2026, 12, 3)): [3, 2], ("tcb", date(2026, 12, 4)): [1, 0], ("?", date(2026, 12, 3)): [2, 0]}


def test_dropped_otp_outside_the_range_or_without_a_time_is_not_counted():
    inbox = [_otp(day="2026-11-30"), _otp(day="2026-12-08"), {"status": "dropped_otp", "bank_hint": "tcb", "received_at": ""}]
    assert rc.dropped_otp_counts(inbox, date(2026, 12, 1), date(2026, 12, 7)) == {}


def test_dropped_otp_uses_the_vietnam_day_and_can_be_narrowed_to_one_bank():
    inbox = [_otp(day="2026-12-03", received="23:59:59"), {**_otp(), "received_at": "2026-12-03T17:30:00+00:00"}, _otp(bank="cake")]
    assert rc.dropped_otp_counts(inbox, date(2026, 12, 3), date(2026, 12, 3), "tcb") == {("tcb", date(2026, 12, 3)): [1, 0]}
    assert ("tcb", date(2026, 12, 4)) in rc.dropped_otp_counts(inbox, date(2026, 12, 3), date(2026, 12, 4), "tcb")


# ─── main, over fake sheets ──────────────────────────────────────

TX_HEADER = ["ID", "Date", "C", "D", "E", "Description", "Type", "Amount", "Ref", "Cumulative", "ParentCat", "SubCat",
             "IsDaily", "Confirmed", "Month", "Currency", "account_id", "tx_type", "linked_tx_row", "ledger_applied",
             "account_source_key", "cancelled"]


@pytest.fixture
def book(fake_ss):
    """Transactions and Excluded Events tabs (header only) and a handle to add rows to them."""
    import sheets as sh

    tx = fake_ss.add_worksheet(sh.S.TRANSACTIONS)
    tx.append_row(TX_HEADER)
    ex = fake_ss.add_worksheet(sh.S.EXCLUDED_EVENTS)
    ex.append_row(sh.EXCLUDED_EVENTS_HEADER)

    class Book:
        def row(self, at, amount, **kw):
            tx.append_row(_tx_row(at, amount, **kw))

        def excluded(self, at, amount, **kw):
            ex.append_row(_excluded_row(at, amount, **kw))

        def inbox(self, **values):
            base = {"received_at": T0.isoformat(timespec="seconds"), "platform": "ios", "bank_hint": "tcb",
                    "status": "dropped_otp", "note": ""}
            sh.append_noti_inbox_row({**base, **values})
    return Book()


def _table_all(out, bank):
    """{day: [matched, email_only, notification_only, both_recorded, sepay_only, declined_unpaired,
    possible_duplicate_noti]} of one bank's table."""
    lines = out.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"bank {bank}"))
    table = {}
    for ln in lines[start + 2:]:
        if not ln.strip():
            break
        day, *counts = ln.split()
        table[day] = [int(n) for n in counts]
    return table


def _table(out, bank):
    """The first five columns: matched, email_only, notification_only, both_recorded, sepay_only."""
    return {day: counts[:5] for day, counts in _table_all(out, bank).items()}


ARGS = ["--from", "2026-12-01", "--to", "2026-12-07"]


def test_a_clean_week_says_so(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="a")
    book.excluded(T0 + timedelta(seconds=40), 50_000, source="email")
    book.row(T0 + timedelta(hours=1), 70_000, source="email_tcb:****1111", ref="b")
    book.excluded(T0 + timedelta(hours=1, seconds=20), 70_000, source="noti")

    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert _table(out, "tcb") == {"2026-12-03": [2, 0, 0, 0, 0]}
    assert out.rstrip().endswith("GATE: clean") and "TOTAL  matched 2" in out


def test_a_miss_and_a_slipped_duplicate_turn_the_gate_red_and_exit_zero(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="a")                         # both copies recorded: a duplicate
    book.row(T0 + timedelta(seconds=30), 50_000, source="email_tcb:****1111", ref="b")
    book.row(T0 + timedelta(hours=1), 70_000, source="email_tcb:****1111", ref="c")   # an email, and no notification
    book.row(T0 + timedelta(hours=2), 90_000, source="noti_tcb:****1111", ref="d")    # a notification, and no email
    book.row(T0 + timedelta(hours=3), 11_000, source="sepay:1903999888", ref="e")     # SePay alone

    assert rc.main(ARGS) == 0                                                          # a report: exit 0 either way
    out = capsys.readouterr().out
    assert _table(out, "tcb") == {"2026-12-03": [0, 1, 1, 1, 0]}
    assert _table(out, "-") == {"2026-12-03": [0, 0, 0, 0, 1]}
    assert out.rstrip().endswith("GATE: NOT clean (1 duplicates, 1 misses)")


def test_a_bank_with_no_notifications_is_listed_not_charged_and_a_dead_phone_needs_bank(book, capsys):
    book.row(T0, 50_000, source="email_tcb:****1111", ref="a")
    book.row(T0 + timedelta(hours=1), 60_000, source="email_cake:cake_cc", ref="b")

    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert "No notifications for this bank" in out and "cake 1" in out and "tcb 1" in out
    assert out.rstrip().endswith("GATE: clean")                    # nothing proves the phone was ever on

    assert rc.main(ARGS + ["--bank", "tcb"]) == 0
    out = capsys.readouterr().out
    assert "counted as being on notifications" in out and "cake" not in out
    assert _table(out, "tcb") == {"2026-12-03": [0, 1, 0, 0, 0]}
    assert out.rstrip().endswith("GATE: NOT clean (0 duplicates, 1 misses)")


def test_dropped_otp_is_reported_per_bank_and_day(book, capsys):
    book.inbox(note="tx_shaped")
    book.inbox()
    book.inbox(bank_hint="cake", received_at=(T0 + timedelta(days=1)).isoformat(timespec="seconds"))
    book.inbox(status="captured")

    assert rc.main(ARGS) == 0
    lines = capsys.readouterr().out.splitlines()
    header = next(i for i, ln in enumerate(lines) if ln.startswith("  bank "))
    assert [ln.split() for ln in lines[header + 1:header + 3]] == [["cake", "2026-12-04", "1", "0"], ["tcb", "2026-12-03", "2", "1"]]


def test_the_cancelled_row_is_ignored_over_real_sheet_rows(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="a", cancelled="2026-12-03 12:30")
    book.row(T0 + timedelta(seconds=20), 50_000, source="email_tcb:****1111", ref="b")
    assert rc.main(ARGS) == 0
    assert "GATE: clean" in capsys.readouterr().out                    # no notification anywhere: not on notifications


def test_the_window_is_the_bots_own_not_a_copy(book, monkeypatch, capsys):
    import sheets as sh

    book.row(T0, 50_000, source="noti_tcb:****1111", ref="a")
    book.excluded(T0 + timedelta(seconds=90), 50_000, source="email")
    monkeypatch.setattr(sh, "DEDUP_WINDOW_SEC", 60)
    rc.main(ARGS)
    out = capsys.readouterr().out
    assert "less than 60 s" in out and _table(out, "tcb")["2026-12-03"][0] == 0         # 90 s apart: no longer one
    monkeypatch.setattr(sh, "DEDUP_WINDOW_SEC", 120)
    rc.main(ARGS)
    assert _table(capsys.readouterr().out, "tcb")["2026-12-03"][0] == 1


def test_the_default_range_is_the_last_seven_days_in_vietnam_time(book, capsys):
    now = datetime.now(VN)
    book.row(now - timedelta(days=6), 50_000, source="noti_tcb:****1111", ref="a")
    book.row(now - timedelta(days=8), 60_000, source="noti_tcb:****1111", ref="b")
    assert rc.main([]) == 0
    out = capsys.readouterr().out
    assert f"Reconcile {now.date() - timedelta(days=6)} .. {now.date()}" in out
    assert sum(sum(row) for row in _table(out, "tcb").values()) == 1       # the 8-day-old one is outside


def test_main_reads_the_inbox_without_creating_a_missing_excluded_events_tab(fake_ss, capsys):
    import sheets as sh

    tx = fake_ss.add_worksheet(sh.S.TRANSACTIONS)
    tx.append_row(TX_HEADER)
    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert "No deliveries in this range." in out and out.rstrip().endswith("GATE: clean")
    assert sorted(fake_ss._sheets) == [sh.S.TRANSACTIONS]                 # read-only: no tab was created


def test_a_sheet_that_cannot_be_read_is_a_non_zero_exit_with_the_error_type_only(monkeypatch, capsys):
    import sheets as sh

    def unreadable(force_refresh=False):
        raise RuntimeError("quota exceeded for 19031234567888 SECRET MEMO")

    monkeypatch.setattr(sh, "_get_tx_rows", unreadable)
    assert rc.main(ARGS) == 1
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err and "SECRET" not in captured.err + captured.out and "GATE" not in captured.out


def test_the_output_is_counts_dates_and_bank_labels_never_text_accounts_or_references(book, capsys):
    secret = "SECRET MEMO NGUYEN VAN A 19031234567888 ref-SECRET-9"
    book.row(T0, 50_000, source="noti_tcb:19031234567888", ref="ref-SECRET-9", desc=secret)
    book.row(T0 + timedelta(seconds=10), 50_000, source="email_tcb:19031234567888", ref="ref-SECRET-9", desc=secret)
    book.row(T0 + timedelta(hours=1), 11_000, source="sepay:1903999889", ref="ref-SECRET-9", desc=secret)
    book.excluded(T0 + timedelta(hours=2), 12_000, source="noti")
    book.inbox(note="tx_shaped", title=secret, body=secret, bank_hint="tcb")
    book.inbox(bank_hint="Ma xac thuc 482913 TK 19031234567888", body=secret)
    rc.main(ARGS)
    out = capsys.readouterr().out
    for leaked in ("SECRET", "MEMO", "NGUYEN", "19031234567888", "7888", "ref-", "482913"):
        assert leaked not in out, leaked


@pytest.mark.parametrize("args", [
    ["--from", "2026-12-08", "--to", "2026-12-01"], ["--from", "yesterday"], ["--to", "2026-13-40"],
    ["--bank", "19031234567888"], ["--bank", "a b"], ["--bank", "Ma xac thuc 482913"],
])
def test_bad_arguments_stop_before_any_sheet_is_read(args, capsys):
    with pytest.raises(SystemExit) as stop:
        rc.main(args)
    assert stop.value.code == 2


# ─── a declined copy with no partner ─────────────────────────────

def test_two_same_amount_purchases_with_the_second_push_missed_leave_one_email_declined_and_nowhere_else():
    """Push #2 never came, and the bot's dedup does not use up a match: it declined BOTH emails against push #1.
    Purchase #2 is in no tab. The first email pairs with its push; the second is declined_unpaired."""
    got = run([d("noti", 0), x("email", 5), x("email", 65)])
    assert sorted(c.kind for c in got) == ["declined_unpaired", "matched"]
    assert shape(got) == [(("email", 5.0), ("noti", 0.0)), (("email", 65.0),)]
    (lost,) = [c for c in got if c.kind == "declined_unpaired"]
    assert lost.bank == rc.NO_BANK                                 # a declined line carries no bank


@pytest.mark.parametrize("deliveries", [
    [x("email", 0)], [x("noti", 0)], [x("sepay", 0)],              # a declined copy alone, whatever its channel
    [x("noti", 0), x("email", 5)], [x("email", 0), x("sepay", 5)],  # declined copies only: the row they duplicated is gone
    [x("noti", 0), x("email", 5), x("sepay", 9)],
])
def test_declined_copies_with_no_recorded_copy_beside_them_are_one_declined_unpaired_each_transaction(deliveries):
    got = run(deliveries)
    assert [c.kind for c in got] == ["declined_unpaired"] and got[0].bank == rc.NO_BANK


def test_a_declined_copy_beside_a_recorded_one_is_never_unpaired():
    assert kinds([x("noti", 0), d("sepay", 10)]) == ["matched"]
    assert kinds([x("email", 0), d("noti", 10)]) == ["matched"]
    assert kinds([x("sepay", 0), d("email", 10)]) == ["no_noti_bank"]      # its copy is accounted for; no phone here


def test_a_declined_copy_outside_the_window_of_its_recorded_one_is_unpaired():
    assert kinds([d("noti", 0), x("email", 180)]) == ["declined_unpaired", "notification_only"]
    assert kinds([d("noti", 0), x("email", 179)]) == ["matched"]


def test_a_bank_with_no_notifications_is_still_not_charged_misses():
    """The old rule stays: an email row for a bank the phone never reported is no_noti_bank, not a failure."""
    assert kinds([d("email", 0, bank="cake")]) == ["no_noti_bank"]
    assert kinds([d("noti", 0), x("email", 10), d("email", 500, bank="cake", amount=3)]) == ["matched", "no_noti_bank"]


def test_the_lone_declined_copy_stays_visible_under_a_bank_filter():
    """A line with no bank could belong to any bank, so --bank must not make it vanish."""
    deliveries = [d("noti", 0), x("email", 5), x("email", 65)]
    day = date(2026, 12, 3)
    everyone = rc.clusters_in_range(deliveries, day, day, 180)
    only_tcb = rc.clusters_in_range(deliveries, day, day, 180, bank="tcb")
    for found in (everyone, only_tcb):
        assert sorted(c.kind for c in found) == ["declined_unpaired", "matched"]
    other_bank = rc.clusters_in_range(deliveries, day, day, 180, bank="cake")
    assert [c.kind for c in other_bank] == ["declined_unpaired"]       # cake has no noti and no matched copy here


def test_lines_with_the_same_source_and_ref_count_once_but_nothing_else_merges(fake_ss):
    lines = [_excluded_row(T0, 50_000, "email", ref="R1"), _excluded_row(T0 + timedelta(seconds=5), 50_000, "email", ref="R1"),
             _excluded_row(T0 + timedelta(seconds=9), 50_000, "email", ref="R1"),     # a retry, written again: still one copy
             _excluded_row(T0, 50_000, "noti", ref="R1"),                              # the same ref in another channel
             _excluded_row(T0, 50_000, "email", ref="R2"),                             # another copy
             _excluded_row(T0, 50_000, "email", ref=""), _excluded_row(T0, 50_000, "email", ref=" "),
             _excluded_row(T0, 50_000, "email", ref="")]                               # no ref: never merged
    got = rc.load_deliveries([], lines)
    assert [(g.family) for g in got] == ["email", "noti", "email", "email", "email", "email"]


def test_a_retried_declined_copy_is_one_failure_not_one_per_retry(fake_ss):
    """The lost purchase's email was declined and then delivered again by the Apps Script, twice more: one failure."""
    lines = [_excluded_row(T0 + timedelta(seconds=65 + 20 * n), 50_000, "email", ref="EMAIL-2") for n in range(3)]
    rows = [_tx_row(T0, "50.000", source="noti_tcb:****1111", ref="n1")]
    first = _excluded_row(T0 + timedelta(seconds=5), 50_000, "email", ref="EMAIL-1")
    got = run(rc.load_deliveries(rows, [first, *lines]))
    assert sorted(c.kind for c in got) == ["declined_unpaired", "matched"]


def test_two_different_lost_purchases_are_two_failures(fake_ss):
    lines = [_excluded_row(T0 + timedelta(seconds=5 + 60 * n), 50_000, "email", ref=f"EMAIL-{n}") for n in range(3)]
    got = run(rc.load_deliveries([_tx_row(T0, "50.000", source="noti_tcb:****1111", ref="n1")], lines))
    assert sorted(c.kind for c in got) == ["declined_unpaired", "declined_unpaired", "matched"]


def test_a_lone_declined_copy_turns_the_gate_red_and_is_listed_under_bank_dash(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="n1")
    book.excluded(T0 + timedelta(seconds=5), 50_000, source="email", ref="EMAIL-1")      # pairs with the push
    book.excluded(T0 + timedelta(seconds=65), 50_000, source="email", ref="EMAIL-2")     # declined against the same push

    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert _table_all(out, "tcb") == {"2026-12-03": [1, 0, 0, 0, 0, 0, 0]}
    assert _table_all(out, "-") == {"2026-12-03": [0, 0, 0, 0, 0, 1, 0]}
    assert "declined_unpaired: 1 copy(ies) the bot declined as a duplicate" in out
    assert out.rstrip().endswith("GATE: NOT clean (0 duplicates, 0 misses, 1 declined copies with no partner)")


def test_the_lone_declined_copy_is_still_shown_and_still_counted_under_bank(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="n1")
    book.excluded(T0 + timedelta(seconds=5), 50_000, source="email", ref="EMAIL-1")
    book.excluded(T0 + timedelta(seconds=65), 50_000, source="email", ref="EMAIL-2")

    assert rc.main(ARGS + ["--bank", "tcb"]) == 0
    out = capsys.readouterr().out
    assert _table_all(out, "-") == {"2026-12-03": [0, 0, 0, 0, 0, 1, 0]}                 # it did not vanish
    assert "Declined copies with no partner are shown too" in out
    assert out.rstrip().endswith("GATE: NOT clean (0 duplicates, 0 misses, 1 declined copies with no partner)")


def test_repeated_refs_in_the_sheet_count_the_lost_copy_once(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="n1")
    book.excluded(T0 + timedelta(seconds=5), 50_000, source="email", ref="EMAIL-1")
    for retry in range(3):
        book.excluded(T0 + timedelta(seconds=65 + retry), 50_000, source="email", ref="EMAIL-2")

    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert _table_all(out, "-") == {"2026-12-03": [0, 0, 0, 0, 0, 1, 0]}
    assert out.rstrip().endswith("(0 duplicates, 0 misses, 1 declined copies with no partner)")


def test_a_declined_copy_with_its_recorded_copy_keeps_the_gate_clean(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="n1")
    book.excluded(T0 + timedelta(seconds=40), 50_000, source="email", ref="EMAIL-1")
    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert "declined_unpaired:" not in out and out.rstrip().endswith("GATE: clean") and "bank -" not in out


def test_misses_duplicates_and_unpaired_copies_are_all_in_the_gate_line(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="a")                              # both recorded: a duplicate
    book.row(T0 + timedelta(seconds=30), 50_000, source="email_tcb:****1111", ref="b")
    book.row(T0 + timedelta(hours=1), 70_000, source="email_tcb:****1111", ref="c")        # an email, no notification
    book.excluded(T0 + timedelta(hours=2), 90_000, source="email", ref="d")                # declined, nothing beside it
    assert rc.main(ARGS) == 0
    assert capsys.readouterr().out.rstrip().endswith(
        "GATE: NOT clean (1 duplicates, 1 misses, 1 declined copies with no partner)")


def test_the_report_names_no_text_account_or_reference_for_the_unpaired_copy(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:19031234567888", ref="REF-SECRET-1")
    book.excluded(T0 + timedelta(seconds=65), 50_000, source="email", ref="REF-SECRET-2", desc="SECRETMEMO NGUYEN")
    rc.main(ARGS)
    out = capsys.readouterr().out
    for leaked in ("REF-", "SECRET", "NGUYEN", "19031234567888", "7888"):
        assert leaked not in out, leaked


# ─── one push seen twice ─────────────────────────────────────────

def test_two_recorded_notifications_of_one_push_still_read_matched_and_notification_only_but_are_counted():
    deliveries = [d("noti", 0, account="1111"), d("noti", 30, account="1111"), x("email", 10)]
    assert kinds(deliveries) == ["matched", "notification_only"]        # the classes do not change
    assert rc.possible_duplicate_noti(deliveries, 180) == [("tcb", date(2026, 12, 3))]


@pytest.mark.parametrize("second, paired", [
    (dict(at=30), True),
    (dict(at=179.9), True),
    (dict(at=180), False),                                      # the bot's own strict window
    (dict(at=30, amount=50_001), False), (dict(at=30, direction=IN), False), (dict(at=30, currency="HKD"), False),
    (dict(at=30, account="2222"), False),                       # two accounts: two real purchases
    (dict(at=30, account=""), True),                            # an unknown account does not clash
    (dict(at=30, bank="cake"), False),
    (dict(at=-30), True),                                       # the order in time does not matter
])
def test_what_makes_two_recorded_notifications_a_possible_duplicate(second, paired):
    at = second.pop("at")
    got = rc.possible_duplicate_noti([d("noti", 0, account="1111"), d("noti", at, **{"account": "1111", **second})], 180)
    assert bool(got) is paired


def test_only_recorded_notification_rows_make_a_possible_duplicate():
    assert rc.possible_duplicate_noti([d("noti", 0), x("noti", 20)], 180) == []          # a declined copy is no row
    assert rc.possible_duplicate_noti([d("noti", 0), d("email", 20)], 180) == []         # another channel is a match
    assert rc.possible_duplicate_noti([d("email", 0), d("email", 20)], 180) == []


def test_three_pairwise_alike_rows_are_three_pairs_and_each_is_counted_on_the_earlier_rows_day():
    late = datetime(2026, 12, 3, 23, 59, 10, tzinfo=VN)
    rows = [rc.Delivery("noti", True, 50_000, OUT, "VND", late + timedelta(seconds=n), "tcb") for n in (0, 20, 40)]
    assert rc.possible_duplicate_noti(rows, 180) == [("tcb", date(2026, 12, 3))] * 3
    next_day = rc.Delivery("noti", True, 50_000, OUT, "VND", late + timedelta(seconds=60), "tcb")
    assert rc.possible_duplicate_noti([rows[0], next_day], 180) == [("tcb", date(2026, 12, 3))]   # the earlier row's day


def test_pairs_in_range_keeps_the_days_and_the_bank_asked_for():
    deliveries = [d("noti", 0), d("noti", 30), d("noti", 7200, amount=9, bank="cake"), d("noti", 7230, amount=9, bank="cake")]
    day = date(2026, 12, 3)
    assert rc.pairs_in_range(deliveries, day, day, 180) == [("tcb", day), ("cake", day)]
    assert rc.pairs_in_range(deliveries, day, day, 180, bank="cake") == [("cake", day)]
    assert rc.pairs_in_range(deliveries, date(2026, 12, 4), date(2026, 12, 5), 180) == []


def test_a_possible_duplicate_is_a_hand_check_line_and_never_a_failure(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="n1")
    book.row(T0 + timedelta(seconds=30), 50_000, source="noti_tcb:****1111", ref="n2")
    book.excluded(T0 + timedelta(seconds=10), 50_000, source="email", ref="EMAIL-1")

    assert rc.main(ARGS) == 0
    out = capsys.readouterr().out
    assert _table_all(out, "tcb") == {"2026-12-03": [1, 0, 1, 0, 0, 0, 1]}
    assert "Check 1 possible duplicate notification pair by hand" in out
    assert out.rstrip().endswith("GATE: clean")
    assert out.rstrip().splitlines()[-2].startswith("Check 1 possible duplicate")        # just above the gate


def test_the_hand_check_line_counts_pairs_and_follows_bank(book, capsys):
    for n in range(3):
        book.row(T0 + timedelta(seconds=20 * n), 50_000, source="noti_tcb:****1111", ref=f"n{n}")
    book.row(T0 + timedelta(hours=1), 9_000, source="noti_tcb:****2222", ref="other")
    assert rc.main(ARGS) == 0
    assert "Check 3 possible duplicate notification pairs by hand" in capsys.readouterr().out
    assert rc.main(ARGS + ["--bank", "cake"]) == 0
    assert "possible duplicate" not in capsys.readouterr().out


def test_no_possible_duplicate_means_no_hand_check_line(book, capsys):
    book.row(T0, 50_000, source="noti_tcb:****1111", ref="n1")
    book.row(T0 + timedelta(seconds=30), 50_000, source="noti_tcb:****2222", ref="n2")        # another account
    rc.main(ARGS)
    assert "possible duplicate" not in capsys.readouterr().out


# ─── the offline contract ────────────────────────────────────────

def test_the_script_imports_without_touching_config_or_sheets():
    code = f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import noti_reconcile\n" \
           "assert 'config' not in sys.modules and 'sheets' not in sys.modules, sorted(sys.modules)\n"
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_help_works_with_an_empty_environment():
    done = subprocess.run([sys.executable, str(SCRIPTS / "noti_reconcile.py"), "--help"], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin"}, cwd=str(SCRIPTS.parent))
    assert done.returncode == 0, done.stderr
    assert "usage:" in done.stdout and "--from" in done.stdout and "--to" in done.stdout and "--bank" in done.stdout


def test_a_bad_date_exits_before_any_credential_is_needed():
    done = subprocess.run([sys.executable, str(SCRIPTS / "noti_reconcile.py"), "--from", "yesterday"],
                          capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, cwd=str(SCRIPTS.parent))
    assert done.returncode == 2 and "not a date" in done.stderr


# ─── what the REAL pipeline writes is what reconcile reads ───────

def _excluded_lines():
    import sheets as sh

    return sh._sheet(sh.S.EXCLUDED_EVENTS).get_all_values()[1:]


def _accounts(*endings):
    """One account per ending, known to the resolver under its notification AND its email key."""
    import sheets as sh

    for ending in endings:
        sh.add_account(account_id=f"tcb_{ending}", name=f"tcb_{ending}", acc_type="bank", currency="VND",
                       source_keys=[f"noti_tcb:****{ending}", f"email_tcb:****{ending}"], starting_balance=1_000_000)
    sh.invalidate_accounts_cache()


def _yesterday_noon() -> datetime:
    """The anchor of the real-pipeline tests: a fixed time of day, yesterday, Vietnam time.

    The deliveries below sit up to ~50 minutes apart. Measured from the real clock they straddle midnight for a few
    minutes every day, and the report is bucketed per day, so one day's table split in two and the test failed in that
    window (found at 00:22 ICT, 17:22 UTC on CI). Yesterday at noon is always one calendar day, always inside the
    default 7 day range and the pipeline's 7 day age window.
    """
    return (datetime.now(VN) - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)


def _delivery(source, ref, ending, *, seconds_ago, amount=50_000):
    """A parsed delivery `seconds_ago` seconds before yesterday noon (see _yesterday_noon)."""
    when = _yesterday_noon() - timedelta(seconds=seconds_ago)
    return {"transferAmount": amount, "transferType": "out", "currency": "VND", "description": "memo", "content": "memo",
            "transactionDate": when.strftime("%Y-%m-%dT%H:%M:%S"), "referenceCode": ref, "_source": source,
            "_account_hint": f"****{ending}"}


async def _arrive(noti=None, email=None):
    import handlers.sepay as sepay

    for payload, handler in ((noti, sepay.handle_trusted_noti_transaction), (email, sepay.handle_trusted_email_transaction)):
        if payload:
            await handler(payload)


@pytest.mark.parametrize("order", ["noti first", "email first"])
@pytest.mark.asyncio
async def test_a_notification_and_an_email_of_one_transaction_are_matched_in_either_order(fake_world, capsys, order):
    _accounts("1111")
    noti = _delivery("noti_tcb", "tcb:123456:aaaaaaaa", "1111", seconds_ago=300)
    email = _delivery("email_tcb", "EMAILREF0001", "1111", seconds_ago=290)
    if order == "noti first":
        await _arrive(noti=noti, email=email)
    else:
        await _arrive(email=email)
        await _arrive(noti=noti)

    assert rc.main([]) == 0
    out = capsys.readouterr().out
    assert sum(sum(row) for row in _table(out, "tcb").values()) == 1 and list(_table(out, "tcb").values())[0][0] == 1
    assert out.rstrip().endswith("GATE: clean")


@pytest.mark.asyncio
async def test_real_rows_show_a_notification_alone_and_an_email_alone(fake_world, capsys):
    _accounts("1111")
    await _arrive(noti=_delivery("noti_tcb", "tcb:111111:aaaaaaaa", "1111", seconds_ago=3000, amount=11_000))
    await _arrive(noti=_delivery("noti_tcb", "tcb:222222:bbbbbbbb", "1111", seconds_ago=2000, amount=22_000),
                  email=_delivery("email_tcb", "EMAILREF0002", "1111", seconds_ago=1990, amount=22_000))
    await _arrive(email=_delivery("email_tcb", "EMAILREF0003", "1111", seconds_ago=1000, amount=33_000))

    assert rc.main([]) == 0
    out = capsys.readouterr().out
    assert list(_table(out, "tcb").values()) == [[1, 1, 1, 0, 0]]          # matched, email_only, notification_only
    assert out.rstrip().endswith("GATE: NOT clean (0 duplicates, 1 misses)")


@pytest.mark.asyncio
async def test_the_bots_account_blind_dedup_shows_up_as_an_email_only(fake_world, capsys):
    """Account 1111's email arrived (its notification was missed). Seconds later account 2222 receives the SAME
    amount: its notification is declined as a duplicate of that email, because the bot's dedup ignores the account,
    and 2222's own email is then recorded. Two emails, one notification line between them: one is email_only.

    What reconcile CANNOT see: an Excluded Events line carries no account, so if 2222's email had never come,
    the dropped notification would pair with 1111's email and the loss would read as matched."""
    _accounts("1111", "2222")
    await _arrive(email=_delivery("email_tcb", "EMAILREF1111", "1111", seconds_ago=300))
    await _arrive(noti=_delivery("noti_tcb", "tcb:333333:cccccccc", "2222", seconds_ago=290))
    await _arrive(email=_delivery("email_tcb", "EMAILREF2222", "2222", seconds_ago=285))
    excluded = [r for r in _excluded_lines() if r[7] == "cross_source_duplicate"]
    assert [r[2] for r in excluded] == ["noti"]                              # the dedup really did drop 2222's notification

    assert rc.main([]) == 0
    out = capsys.readouterr().out
    assert list(_table(out, "tcb").values()) == [[1, 1, 0, 0, 0]]
    assert out.rstrip().endswith("GATE: NOT clean (0 duplicates, 1 misses)")

