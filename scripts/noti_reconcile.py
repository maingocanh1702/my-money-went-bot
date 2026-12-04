#!/usr/bin/env python3
"""scripts/noti_reconcile.py — the shadow-week tool: did every transaction land ONCE, and did the phone see it?

Run locally with your own credentials (the same .env the bot uses), every day of the shadow week. Read-only:

  .venv/bin/python scripts/noti_reconcile.py                          # the last 7 days, Vietnam time
  .venv/bin/python scripts/noti_reconcile.py --from 2026-12-01 --to 2026-12-07
  .venv/bin/python scripts/noti_reconcile.py --bank tcb               # one bank; it counts as ON notifications

It reads the Transactions tab, the Excluded Events tab and the Noti Inbox, and prints per bank and day:

  matched            the notification and an email / SePay copy are ONE transaction (one recorded, the other
                     declined as a cross-source duplicate)
  email_only         the email arrived and no notification did: a notification MISSED. Counted only for a bank
                     that has at least one notification in the range (else it is listed as "no notifications
                     for this bank"); `--bank X` says X is on notifications, so its emails count either way
  notification_only  the notification arrived and no email / SePay copy did (not a gate failure)
  both_recorded      a DUPLICATE that slipped through: the notification and an email / SePay copy were BOTH
                     recorded as rows
  sepay_only         SePay without a notification (SePay covers banks the phone does not; never a miss)
  declined_unpaired  a copy the bot DECLINED as a duplicate (an Excluded Events line) with no recorded copy beside
                     it: that transaction may be in no tab. Two same-amount purchases, the second push missed,
                     leave the second email declined against the first push and nowhere else. A line carries no
                     bank, so it is listed under bank "-" and shown whatever --bank says
  possible_duplicate_noti
                     pairs of RECORDED notification rows with the same amount, direction and currency, not in
                     conflict on account, inside the window: one push seen twice (two forwarding devices, a key
                     that changed). Two real coffees look the same, so it is a count to check by hand

plus the OTP-dropped notifications per bank and day (tx_shaped = the dropped text also looked like a
transaction), then a totals line and `GATE: clean` or `GATE: NOT clean (<n> duplicates, <m> misses[, <k> declined
copies with no partner])`. The gate is clean with no both_recorded, no email_only and no declined_unpaired
(possible_duplicate_noti is a hand-check line above the gate, not a failure). Exit 0 either way (it is a report), 1
when a sheet cannot be read. Output is counts, bank labels and dates: never a notification's text, a memo, an
account number or a reference.

A DELIVERY is one copy that reached the bot through one channel: a Transactions row, or an Excluded Events line
with reason cross_source_duplicate (lines with the same ref_code count once: a retried push writes it once per
retry). Deliveries are the same transaction when they have the same amount (within
1), direction and currency, are less than sheets.DEDUP_WINDOW_SEC apart (the bot's own rule), come from
different families, and do not contradict each other on bank or account (last 4 digits): the bot's dedup looks
at neither, so pairing a copy with ANOTHER account's transaction would hide a copy it wrongly dropped. One
delivery per family per transaction, closest first: two same-family deliveries are two transactions.
"""
import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple

# Repo root on sys.path so `import sheets` works no matter the cwd.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A sibling module: scripts/ is sys.path[0] when this file is run as a script.
from noti_timing_report import bank_label
from handlers.parse_utils import parse_posted_at  # pure module: no config, no credentials

VIETNAM = timezone(timedelta(hours=7))  # no daylight saving, so a fixed offset is exact
FAMILIES = ("noti", "email", "sepay")
COLUMNS = ("matched", "email_only", "notification_only", "both_recorded", "sepay_only", "declined_unpaired",
           "possible_duplicate_noti")
NO_BANK = "-"


class Delivery(NamedTuple):
    """One copy of a transaction that reached the bot through one channel."""
    family: str           # noti | email | sepay
    recorded: bool        # True: a Transactions row. False: an Excluded Events cross_source_duplicate line
    amount: float
    direction: str        # sheets._normalize_type: "tiền vào" | "tiền ra"
    currency: str
    at: datetime          # aware
    bank: str = ""        # "" when the source says none: SePay rows and Excluded Events lines
    account: str = ""     # last 4 digits of the account identifier; "" when unknown (compatible with anything)


class Cluster(NamedTuple):
    deliveries: tuple
    kind: str             # matched | email_only | notification_only | both_recorded | sepay_only | declined_unpaired
                          # | no_noti_bank
    bank: str             # NO_BANK when no delivery carries one
    day: date             # Vietnam date of the earliest delivery


# ─── The pure core ───────────────────────────────────────────────

def _alike(a: Delivery, b: Delivery, window_sec: float) -> bool:
    """Same amount (within 1), direction and currency, less than the window apart, no clash on bank or account."""
    return (
        a.direction == b.direction
        and a.currency == b.currency
        and abs(a.amount - b.amount) < 1
        and abs((a.at - b.at).total_seconds()) < window_sec  # strict, like sheets.find_recent_duplicate
        and not (a.bank and b.bank and a.bank != b.bank)
        and not (a.account and b.account and a.account != b.account)
    )


def _same_transaction(a: Delivery, b: Delivery, window_sec: float) -> bool:
    return a.family != b.family and _alike(a, b, window_sec)


def _cluster(deliveries: list, window_sec: float) -> list[list]:
    """Group deliveries into transactions: closest pairs first, at most one delivery per family in a group."""
    order = sorted(range(len(deliveries)), key=lambda i: deliveries[i].at)
    pairs = []
    for position, i in enumerate(order):
        for j in order[position + 1:]:
            gap = (deliveries[j].at - deliveries[i].at).total_seconds()
            if gap > window_sec:
                break  # sorted by time: every later one is farther (the edge itself is _same_transaction's rule)
            if _same_transaction(deliveries[i], deliveries[j], window_sec):
                pairs.append((gap, min(i, j), max(i, j)))
    pairs.sort()
    group_of = list(range(len(deliveries)))
    members = {i: [i] for i in group_of}
    for _, i, j in pairs:
        keep, drop = group_of[i], group_of[j]
        # Every cross pair must be the same transaction too: that also rules out a second delivery of a family.
        if keep == drop or not all(
            _same_transaction(deliveries[x], deliveries[y], window_sec)
            for x in members[keep] for y in members[drop]
        ):
            continue
        for k in members[drop]:
            group_of[k] = keep
        members[keep] += members.pop(drop)
    return [[deliveries[k] for k in sorted(group)] for group in members.values()]


def _kind(group: list, bank: str, banks_with_noti: set) -> str:
    if not any(d.recorded for d in group):
        # Only declined copies: the row they were declined against is nowhere in the data. Whatever they say,
        # the transaction may be in no tab (the second of two same-amount purchases, say, when its push was missed
        # and the bot declined both emails against the first push), so this is a failure, not "matched".
        return "declined_unpaired"
    families = {d.family for d in group}
    if "noti" in families:
        if len(families) == 1:
            return "notification_only"
        # a cluster holds one delivery per family: two recorded rows are two families, i.e. a slipped duplicate
        return "both_recorded" if sum(d.recorded for d in group) >= 2 else "matched"
    if "email" in families:
        return "email_only" if bank in banks_with_noti else "no_noti_bank"
    return "sepay_only"


def possible_duplicate_noti(deliveries: list, window_sec: float) -> list[tuple[str, date]]:
    """[(bank, Vietnam day of the earlier row)], one per pair of RECORDED notification rows that could be one push.

    Same amount, direction and currency, inside the window, no clash on bank or account: the cases the two
    rows of a push forwarded by two devices (or under a key that changed) look like. Two real purchases of the
    same price look the same, so this is a count to check by hand, never a failure. Pure.
    """
    rows = sorted((d for d in deliveries if d.family == "noti" and d.recorded), key=lambda d: d.at)
    found = []
    for position, first in enumerate(rows):
        for second in rows[position + 1:]:
            if (second.at - first.at).total_seconds() > window_sec:
                break
            if _alike(first, second, window_sec):
                found.append((first.bank or second.bank or NO_BANK, first.at.astimezone(VIETNAM).date()))
    return found


def reconcile(deliveries: list, window_sec: float, expected_banks=()) -> list[Cluster]:
    """Deliveries -> transactions, each classified. Pure: no sheet access.

    A bank is on notifications when a transaction with a notification delivery has that bank. That includes a
    notification declined as a duplicate (an Excluded Events line carries no bank): its bank is its partner's.

    `expected_banks` are banks that count as being on notifications even with none in `deliveries`
    (--bank X): without that, a phone that never delivered anything would make every email "no notifications
    for this bank" and the gate clean.
    """
    groups = _cluster(list(deliveries), window_sec)
    banks = [next((d.bank for d in sorted(group, key=lambda d: d.family != "noti") if d.bank), NO_BANK)
             for group in groups]
    banks_with_noti = {bank for group, bank in zip(groups, banks)
                       if bank != NO_BANK and any(d.family == "noti" for d in group)} | set(expected_banks)
    return [
        Cluster(tuple(group), _kind(group, bank, banks_with_noti), bank,
                min(d.at for d in group).astimezone(VIETNAM).date())
        for group, bank in zip(groups, banks)
    ]


# ─── Sheets rows -> deliveries ───────────────────────────────────

def _key_parts(key) -> tuple[str, str]:
    """(bank, account last 4) from a column-U key: "noti_tcb:****1111" -> ("tcb", "1111"); "" for what it lacks."""
    prefix, _, identifier = str(key).partition(":")
    prefix = prefix.strip().lower()
    bank = prefix.split("_", 1)[1] if prefix.startswith(("email_", "noti_")) else ""
    tail = re.search(r"\d{4}$", identifier.strip())
    # bank_label: the report is pasted into a committed file, so only a bank-shaped value is ever printed.
    return bank_label(bank) if bank else "", tail.group() if tail else ""


def load_deliveries(tx_rows: list, excluded_rows: list) -> list[Delivery]:
    """Transactions rows (no header) and Excluded Events rows (no header) -> deliveries.

    A cancelled row is no delivery; a row without a source family (a /transfer, a legacy row) cannot be tied to a
    channel; an unreadable amount or time cannot be placed. All three are left out. Excluded Events lines with the
    same source and ref_code are one copy delivered more than once (a retried push writes the same ref once per
    retry), so they count once; a line with no ref_code is never merged.
    """
    import sheets as sh  # late: it needs the bot's env (--help must not)

    found, declined_refs = [], set()
    for row in tx_rows:
        family = sh.row_source_family(row)
        if family not in FAMILIES or sh.is_cancelled(row):
            continue
        amount = sh._to_num(row[7]) if len(row) > 7 else None
        at = sh._parse_dt(row[1]) if len(row) > 1 else None
        if not amount or at is None:
            continue
        bank, account = _key_parts(row[20])
        found.append(Delivery(family, True, abs(amount), sh._normalize_type(str(row[6])), sh.row_currency(row),
                              at, bank, account))
    for row in excluded_rows:  # recorded_at, occurred_at, source, ref_code, amount, currency, tx_type, reason, ...
        if len(row) < 8 or str(row[7]).strip() != "cross_source_duplicate":
            continue
        family, amount, at = sh.source_family(row[2]), sh._to_num(row[4]), sh._parse_dt(row[1])
        if family not in FAMILIES or not amount or at is None:
            continue
        ref = str(row[3]).strip()
        if ref and (family, ref) in declined_refs:
            continue
        declined_refs.add((family, ref))
        found.append(Delivery(family, False, abs(amount), sh._normalize_type(str(row[6])),
                              str(row[5]).upper().strip() or "VND", at))
    return found


def read_excluded_events(sh) -> list:
    """The Excluded Events rows below the header; [] when the tab does not exist. A READ: it never creates the tab."""
    import gspread

    try:
        return sh._get_spreadsheet().worksheet(sh.S.EXCLUDED_EVENTS).get_all_values()[1:]
    except gspread.WorksheetNotFound:
        return []


def dropped_otp_counts(inbox: list, first: date, last: date, bank: str | None = None) -> dict:
    """{(bank, day): [dropped, tx_shaped]} for the OTP-dropped rows in the range (their text was never stored)."""
    counts: dict = defaultdict(lambda: [0, 0])
    for row in inbox:
        if str(row.get("status") or "").strip().lower() != "dropped_otp":
            continue
        received = parse_posted_at(row.get("received_at"))
        label = bank_label(row.get("bank_hint"))
        if received is None or (bank and label != bank):
            continue
        day = received.astimezone(VIETNAM).date()
        if first <= day <= last:
            cell = counts[(label, day)]
            cell[0] += 1
            cell[1] += str(row.get("note") or "").strip() == "tx_shaped"
    return dict(counts)


def _near(deliveries: list, first: date, last: date, window_sec: float) -> list:
    """The deliveries within one window of the range: pairing needs the ones just outside it."""
    low = datetime.combine(first, time.min, tzinfo=VIETNAM)
    high = datetime.combine(last + timedelta(days=1), time.min, tzinfo=VIETNAM)
    margin = timedelta(seconds=window_sec)
    return [d for d in deliveries if low - margin <= d.at < high + margin]


def clusters_in_range(deliveries: list, first: date, last: date, window_sec: float,
                      bank: str | None = None) -> list[Cluster]:
    """The transactions whose earliest delivery falls on a day of [first, last], optionally of one bank.

    Deliveries up to one window outside the range are used for pairing, so a notification at 23:59:50 on the day
    before and its email at 00:00:20 are not reported as two orphans; the transaction belongs to its first day.
    A declined copy with no partner has no bank, so it is kept whichever bank is asked for: it could be any one's.
    """
    found = reconcile(_near(deliveries, first, last, window_sec), window_sec, expected_banks=(bank,) if bank else ())
    return [c for c in found if first <= c.day <= last
            and (bank is None or c.bank == bank or c.kind == "declined_unpaired")]


def pairs_in_range(deliveries: list, first: date, last: date, window_sec: float,
                   bank: str | None = None) -> list[tuple[str, date]]:
    """possible_duplicate_noti for the days of [first, last] (and one bank when asked)."""
    return [(name, day) for name, day in possible_duplicate_noti(_near(deliveries, first, last, window_sec), window_sec)
            if first <= day <= last and (bank is None or name == bank)]


# ─── The report ──────────────────────────────────────────────────

def format_report(clusters: list, otp: dict, first: date, last: date, window_sec: float,
                  bank: str | None = None, possible_duplicates: list = ()) -> str:
    table: dict = defaultdict(lambda: defaultdict(Counter))
    no_noti: Counter = Counter()
    for c in clusters:
        if c.kind == "no_noti_bank":
            no_noti[c.bank] += 1
        else:
            table[c.bank][c.day][c.kind] += 1
    for name, day in possible_duplicates:
        table[name][day]["possible_duplicate_noti"] += 1
    total = Counter(c.kind for c in clusters)
    total["possible_duplicate_noti"] = len(possible_duplicates)
    lines = [
        f"Reconcile {first} .. {last} (Vietnam time); a copy is the same transaction when it is less than "
        f"{window_sec:g} s from the other (sheets.DEDUP_WINDOW_SEC).",
        "Counts only: no notification text, memo, account number or reference is printed.",
    ]
    if bank:
        lines.append(f"Only bank {bank}, counted as being on notifications: its emails without one are misses. "
                     "Declined copies with no partner are shown too: a line carries no bank, so it could be any one's.")
    width = {col: len(col) + 2 for col in COLUMNS}
    head = f"  {'day':<12}" + "".join(f"{col:>{width[col]}}" for col in COLUMNS)
    for name in sorted(table):
        lines += ["", f"bank {name}" + ("   (no bank on the source: SePay rows, Excluded Events lines)"
                                         if name == NO_BANK else ""), head]
        for day in sorted(table[name]):
            lines.append(f"  {day!s:<12}" + "".join(f"{table[name][day][col]:>{width[col]}}" for col in COLUMNS))
    if no_noti:
        lines += ["", "No notifications for this bank (its emails are NOT counted as misses): "
                  + ", ".join(f"{name} {n}" for name, n in sorted(no_noti.items()))]
    if otp:
        lines += ["", "dropped_otp: notifications the server dropped as an OTP (tx_shaped: it also looked like a "
                  "transaction)", f"  {'bank':<12}{'day':<12}{'dropped':>9}{'tx_shaped':>11}"]
        lines += [f"  {name:<12}{day!s:<12}{dropped:>9}{shaped:>11}" for (name, day), (dropped, shaped) in sorted(otp.items())]
    if not clusters and not otp and not possible_duplicates:
        lines += ["", "No deliveries in this range."]
    duplicates, misses, unpaired = total["both_recorded"], total["email_only"], total["declined_unpaired"]
    lines += ["", "TOTAL  " + "  ".join(f"{col} {total[col]}" for col in COLUMNS)]
    if unpaired:
        lines.append(f"declined_unpaired: {unpaired} copy(ies) the bot declined as a duplicate with no recorded copy "
                     "beside them (Excluded Events): that transaction may be in no tab. Check each by hand.")
    if possible_duplicates:
        n = len(possible_duplicates)
        lines.append(f"Check {n} possible duplicate notification {'pair' if n == 1 else 'pairs'} by hand: recorded "
                     "notifications with the same amount, direction and currency inside the window (two real "
                     "purchases of one price look the same).")
    if not (duplicates or misses or unpaired):
        lines.append("GATE: clean")
    else:
        detail = f"{duplicates} duplicates, {misses} misses" + (f", {unpaired} declined copies with no partner" if unpaired else "")
        lines.append(f"GATE: NOT clean ({detail})")
    return "\n".join(lines)


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Shadow-week report: per bank and day, matched / email_only / notification_only / "
                    "both_recorded, the OTP-dropped counts, and the gate")
    parser.add_argument("--from", dest="first", type=_day, metavar="DATE", help="first day, YYYY-MM-DD (default: 6 days before --to)")
    parser.add_argument("--to", dest="last", type=_day, metavar="DATE", help="last day, YYYY-MM-DD (default: today, Vietnam time)")
    parser.add_argument("--bank", help="one bank (for example tcb); counted as being on notifications")
    args = parser.parse_args(argv)
    last = args.last or datetime.now(VIETNAM).date()
    first = args.first or last - timedelta(days=6)
    if first > last:
        parser.error("--from is after --to")
    bank = args.bank.strip().lower() if args.bank else None
    if bank and bank_label(bank) == "?":
        parser.error("--bank is a bank code such as tcb")

    import sheets as sh  # imported late so --help works without credentials

    try:
        tx_rows = sh._get_tx_rows(force_refresh=True)
        excluded = read_excluded_events(sh)
        inbox = sh.read_noti_inbox()
    except Exception as exc:  # the type only: a message can quote what was read
        print(f"Cannot read the sheets ({type(exc).__name__}). Nothing to report.", file=sys.stderr)
        return 1
    window_sec = sh.DEDUP_WINDOW_SEC  # the bot's own window, not a copy
    deliveries = load_deliveries(tx_rows, excluded)
    clusters = clusters_in_range(deliveries, first, last, window_sec, bank)
    print(format_report(clusters, dropped_otp_counts(inbox, first, last, bank), first, last, window_sec, bank,
                        pairs_in_range(deliveries, first, last, window_sec, bank)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
