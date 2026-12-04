#!/usr/bin/env python3
"""scripts/noti_timing_report.py — how far apart do a notification and its email land?

Run locally with your own credentials (the same .env the bot uses), after a few
days of capture:

  python scripts/noti_timing_report.py                # pair within +-30 minutes
  python scripts/noti_timing_report.py --window-min 10

For every captured Noti Inbox row it crude-parses the amount, then looks in the
transactions tab for a row that came from EMAIL with the same amount (and the
same bank, when both are known) inside the window, and prints per bank how many
matched and the min / median / p95 / max of

    gap = notification time - email time     (seconds; negative = the push came first)

  notification time = posted_at (else received_at), read by handlers/parse_utils.parse_posted_at:
                      ISO 8601, or the locale form an iPhone Shortcut sends ("Dec 4, 2026 at 5:26 PM",
                      no time zone, read as Vietnam time, minute precision)
  email time        = the transaction date on the email-sourced row

Why it matters: the bot calls two deliveries "the same transaction" when they
are within sheets.DEDUP_WINDOW_SEC (180 s at the time of writing) of each other. A p95 gap above ~150 s means
that window is too tight for notification + email pairs; Phase 1 decides.

A notification with no parsable amount is counted separately: a bank whose push
never carries the amount stays on the email channel.
"""
import argparse
import math
import os
import re
import statistics
import sys
from collections import defaultdict

# Repo root on sys.path so `import sheets` works no matter the cwd.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A sibling module: scripts/ is sys.path[0] when this file is run as a script.
from noti_anonymise import remove_balances
from handlers.noti_payload import looks_like_label
from handlers.parse_utils import parse_posted_at  # pure module: no config, no credentials

_NUMBER = r"\d{1,3}(?:[.,]\d{3})+|\d+"
_FRACTION = r"(?:[.,]\d{1,2})?"  # "+2,000,000.00 VND": dong has no fraction, some feeds print one anyway
# 50.000đ  /  2,000,000.00 VND  /  VND 1,250,000  /  1.250.000 đồng  /  350,000d  /  2.000.000 dong
# (a bare "d" or "dong" only after a grouped number or 4+ digits: "5 dong" is not money;
# a unit must end the word, so "2 điểm" and "5 đi chơi" are not money either).
_AMOUNT = re.compile(
    rf"(?<![\w.,])(?:(?P<before>{_NUMBER}){_FRACTION}\s?(?:vnd|vnđ|₫|đồng|đ)(?![^\W\d_])"
    rf"|(?:vnd|vnđ|₫)\s?(?P<after>{_NUMBER}){_FRACTION}"
    rf"|(?P<bare>\d{{1,3}}(?:[.,]\d{{3}})+|\d{{4,}}){_FRACTION}\s?(?:dong|d)(?![a-z]))",
    re.IGNORECASE,
)
_SIGNS = {"+": "in", "-": "out", "\u2212": "out"}


def read_money(text: str) -> tuple:
    """(amount in dong, "in" | "out" | None) of the first currency-marked figure.

    A balance figure is removed first so "SD 5,000,000 VND" is never the amount.
    The direction is the sign written just before the figure, when there is one.
    """
    cleaned = remove_balances(text or "")
    match = _AMOUNT.search(cleaned)
    if not match:
        return None, None
    figure = match.group("before") or match.group("after") or match.group("bare")
    return int(re.sub(r"[.,]", "", figure)), _SIGNS.get(cleaned[:match.start()].rstrip()[-1:])


def bank_label(value) -> str:
    """bank_hint as a report label: only a bank-shaped value, otherwise "?".

    The report is pasted into a COMMITTED findings file, and a macro variable mapped to the wrong key puts
    the notification text in bank_hint (see looks_like_label).
    """
    label = str(value or "").strip().lower()
    return label if looks_like_label(label) else "?"


def notification_events(rows: list) -> tuple[list, dict]:
    """(events with an amount and a time, {bank: captured rows without an amount})."""
    events, no_amount = [], defaultdict(int)
    for row in rows:
        if str(row.get("status", "")).strip().lower() != "captured":
            continue
        bank = bank_label(row.get("bank_hint"))
        text = "\n".join(str(row.get(name) or "") for name in ("title", "subtitle", "body"))
        amount, direction = read_money(text)
        # The same reader the server uses: ISO 8601 or the iOS locale form; received_at stands in when posted_at
        # is empty or unreadable (or claims a time more than 10 minutes after the push arrived).
        when = parse_posted_at(row.get("posted_at"), row.get("received_at"))
        if amount is None or when is None:
            no_amount[bank] += 1
            continue
        events.append({"bank": bank, "amount": amount, "time": when, "direction": direction})
    return events, dict(no_amount)


def email_events(tx_rows: list) -> list:
    """Transactions-tab rows that came from email, as {bank, amount, time}."""
    import sheets as sh  # reused for the locale-safe money and date parsing; late, so --help needs no credentials

    events = []
    for row in tx_rows:
        if sh.row_source_family(row) != "email" or sh.row_currency(row) != "VND":
            continue
        amount = sh._to_num(row[7]) if len(row) > 7 else None
        when = sh._parse_local_datetime(row[1]) if len(row) > 1 else None
        if not amount or when is None:
            continue
        bank = str(row[20]).split(":", 1)[0].strip().lower().removeprefix("email_")
        kind = str(row[6]).strip().lower() if len(row) > 6 else ""
        direction = {"tiền vào": "in", "tien vao": "in", "tiền ra": "out", "tien ra": "out"}.get(kind)
        events.append({
            "bank": bank, "amount": int(round(abs(amount))), "time": when, "direction": direction,
        })
    return events


def pair_up(notis: list, emails: list, window_sec: float) -> list:
    """One-to-one pairs [(notification index, gap seconds)], closest pairs first.

    Same amount, same bank (when both are known) and the same direction (when
    both are known) inside the window.

    Greedy by smallest |gap|, so two same-amount purchases minutes apart pair
    each push with its own email rather than both with the nearer one.
    """
    by_amount = defaultdict(list)
    for j, email in enumerate(emails):
        by_amount[email["amount"]].append(j)
    candidates = []
    for i, noti in enumerate(notis):
        for j in by_amount.get(noti["amount"], ()):
            email = emails[j]
            if noti["bank"] != "?" and email["bank"] and noti["bank"] != email["bank"]:
                continue
            if noti.get("direction") and email.get("direction") and noti["direction"] != email["direction"]:
                continue  # a +500k and a -500k are not the same transaction
            gap = (noti["time"] - email["time"]).total_seconds()
            if abs(gap) <= window_sec:
                candidates.append((abs(gap), i, j, gap))
    candidates.sort()
    used_notis, used_emails, pairs = set(), set(), []
    for _, i, j, gap in candidates:
        if i not in used_notis and j not in used_emails:
            used_notis.add(i)
            used_emails.add(j)
            pairs.append((i, gap))
    return pairs


def percentile(values: list, pct: float) -> float:
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    return ordered[max(1, math.ceil(pct / 100 * len(ordered))) - 1]


def summarise(inbox_rows: list, tx_rows: list, window_sec: float) -> dict:
    """{bank: stats} with captured / no_amount / matched / unmatched and the gap figures."""
    notis, no_amount = notification_events(inbox_rows)
    pairs = pair_up(notis, email_events(tx_rows), window_sec)
    gaps = defaultdict(list)
    for i, gap in pairs:
        gaps[notis[i]["bank"]].append(gap)
    seen = defaultdict(int)
    for noti in notis:
        seen[noti["bank"]] += 1
    report = {}
    for bank in sorted({*seen, *no_amount}):
        g = gaps.get(bank, [])
        report[bank] = {
            "captured": seen[bank] + no_amount.get(bank, 0),
            "no_amount": no_amount.get(bank, 0),
            "matched": len(g),
            "unmatched": seen[bank] - len(g),
            "min": min(g) if g else None,
            "median": statistics.median(g) if g else None,
            "p95": percentile(g, 95) if g else None,
            "max": max(g) if g else None,
            "p95_abs": percentile([abs(x) for x in g], 95) if g else None,
        }
    return report


def format_report(report: dict, window_sec: float, dedup_window_sec: float) -> str:
    def cell(value):
        return "-" if value is None else f"{value:.0f}"

    lines = [
        "gap = notification time - email time, in seconds (negative = the push came first)",
        f"pairing window: +-{window_sec / 60:g} min; notification time = posted_at, else received_at",
        "",
        f"{'bank':<10}{'captured':>9}{'no_amount':>10}{'matched':>8}{'unmatched':>10}"
        f"{'min':>7}{'median':>8}{'p95':>7}{'max':>7}{'p95_abs':>9}",
    ]
    for bank, r in report.items():
        lines.append(
            f"{bank:<10}{r['captured']:>9}{r['no_amount']:>10}{r['matched']:>8}{r['unmatched']:>10}"
            f"{cell(r['min']):>7}{cell(r['median']):>8}{cell(r['p95']):>7}{cell(r['max']):>7}"
            f"{cell(r['p95_abs']):>9}"
        )
    lines += [
        "",
        f"DEDUP_WINDOW_SEC is {dedup_window_sec:g}. A p95_abs above {dedup_window_sec * 5 // 6:g} means "
        "the window is too tight for notification + email pairs: say so in "
        "notes/phase0-findings.md (Phase 1 decides).",
        "no_amount: the bank's push (or a non-transaction notification) carried no readable amount.",
        "A posted_at in the iOS locale form has minute precision: its gap is blurred by up to 60 s.",
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Notification vs email arrival-time gap, per bank")
    parser.add_argument("--window-min", type=float, default=30, help="pairing window in minutes (default 30)")
    args = parser.parse_args(argv)
    window_sec = args.window_min * 60

    import sheets as sh  # imported late so --help works without credentials

    inbox = sh.read_noti_inbox()
    if not any(str(r.get("status", "")).strip().lower() == "captured" for r in inbox):
        print("No captured notifications in the Noti Inbox tab.")
        return 0
    report = summarise(inbox, sh._get_tx_rows(force_refresh=True), window_sec)
    print(format_report(report, window_sec, sh.DEDUP_WINDOW_SEC))  # the bot's own window, not a copy
    return 0


if __name__ == "__main__":
    sys.exit(main())
