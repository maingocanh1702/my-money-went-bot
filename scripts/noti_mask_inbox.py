#!/usr/bin/env python3
"""scripts/noti_mask_inbox.py — mask the full account numbers that rows stored before Phase 1 still hold.

Run locally with your own credentials (the same .env the bot uses). Dry run is the default:

  .venv/bin/python scripts/noti_mask_inbox.py            # DRY RUN: counts how many rows and cells would change
  .venv/bin/python scripts/noti_mask_inbox.py --apply    # write them

Since Phase 1 the server masks every run of 8 or more digits to its last 4 digits (handlers.noti_payload.
mask_long_digit_runs) in every stored field but platform, which is an enum (noti_ingest._masked): bank_hint, app_id,
title, subtitle, body, posted_at, notif_key, device_id and client_version, columns C to K. Techcombank pushes print
the WHOLE account number, and a macro that maps the text to the wrong key puts it in any of them, so rows stored
before that may still hold one. This tool applies the same rule to them.

--apply changes only the cells that change, in columns C to K, written RAW, and only after it re-reads that row and
finds it still holds what the tool read (received_at, platform and the nine fields). A row that does not
(retention deleted a row above it and the rows moved, or the bot rewrote it) is skipped and counted: run the tool
again. Safe to repeat: a masked run is 4 digits, which is not masked again, so the second run finds nothing. It
pauses between rows so a long run does not eat the Sheets quota the live bot shares. Run it when no notification is
arriving (it is another process from the bot and has no lock in common with it), and not at the 02:30 (Vietnam
time) maintenance run, which deletes old rows.

Output: counts only, never a notification's text or an account number. Exit 0, or 1 when the sheet cannot be
read or the run stopped on an error.
"""
import argparse
import os
import sys
import time
from collections import Counter

# Repo root on sys.path so `import sheets` works no matter the cwd.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from handlers.noti_payload import mask_long_digit_runs  # pure module: no config, no credentials

# Every stored field but platform (an enum): columns C to K of the Noti Inbox, the rule noti_ingest._masked applies.
TEXT_COLUMNS = ("bank_hint", "app_id", "title", "subtitle", "body", "posted_at", "notif_key", "device_id",
                "client_version")
# Noti Inbox column index by name: A is received_at, B platform, C..K the text columns. The re-read check compares all
# of them; a test pins them against sheets.NOTI_INBOX_HEADER.
COLUMN_INDEX = {"received_at": 0, "platform": 1, **{name: 2 + n for n, name in enumerate(TEXT_COLUMNS)}}
PAUSE_SEC = 2.0  # between rows: a read and a write each, about half of a minute's quota of each


def plan_masking(rows: list) -> list[tuple[int, dict]]:
    """[(sheet row number, {column: masked text})] for the rows with a run of 8+ digits in any text column (C to K).

    Only the columns that change are listed. Pure: no sheet access. A row with nothing to mask is not listed.
    """
    plan = []
    for row in rows:
        changes = {}
        for column in TEXT_COLUMNS:
            text = str(row.get(column) or "")
            masked = mask_long_digit_runs(text)
            if masked != text:
                changes[column] = masked
        if changes:
            plan.append((row["_row"], changes))
    return plan


def summarise(plan: list) -> tuple[int, int, Counter]:
    """(rows, cells, cells per column) of a plan."""
    per_column = Counter(column for _, changes in plan for column in changes)
    return len(plan), sum(per_column.values()), per_column


def _still_holds(live: list, read: dict) -> bool:
    """Whether the live sheet row (as ws.row_values returns it) still has what this tool read: A to K."""
    cells = ["" if cell is None else str(cell) for cell in live]
    cells += [""] * (max(COLUMN_INDEX.values()) + 1 - len(cells))
    return all(cells[index] == str(read.get(name) or "") for name, index in COLUMN_INDEX.items())


def apply_masking(ws, plan: list, rows: list, pause: float = 0.0) -> tuple[int, int]:
    """Write the planned cells; returns (rows masked, rows skipped because they changed or moved).

    `rows` are the rows as they were read (with "_row"): the live row must still equal them, else it is skipped.
    One re-read and then its writes, row by row: the shortest gap between the check and the write that the
    Sheets API allows (it has no compare-and-set). Only the cells in the plan are written, RAW; a Sheets error
    propagates (the rows done so far stay done, and a second run continues).
    """
    read = {row["_row"]: row for row in rows}
    masked = skipped = 0
    for index, (row_number, changes) in enumerate(plan):
        if index and pause:
            time.sleep(pause)
        if not _still_holds(ws.row_values(row_number), read[row_number]):
            skipped += 1
            continue
        for column, text in changes.items():
            letter = chr(ord("A") + COLUMN_INDEX[column])
            ws.update(f"{letter}{row_number}", [[text]], value_input_option="RAW")
        masked += 1
    return masked, skipped


def _describe(per_column: Counter) -> str:
    return ", ".join(f"{column} {per_column[column]}" for column in TEXT_COLUMNS if per_column[column])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Mask runs of 8+ digits (account numbers) in every text field of stored Noti Inbox rows "
                    "(columns C to K, every field but platform). Dry run unless --apply.")
    parser.add_argument("--apply", action="store_true", help="write the changes (default: count them, write nothing)")
    args = parser.parse_args(argv)

    import sheets as sh  # imported late so --help works without credentials

    try:
        rows = sh.read_noti_inbox()  # a read: creates nothing when the tab does not exist
    except Exception as exc:  # the type only: a message can quote what was read
        print(f"Cannot read the Noti Inbox ({type(exc).__name__}). Nothing was changed.", file=sys.stderr)
        return 1
    plan = plan_masking(rows)
    row_count, cell_count, per_column = summarise(plan)
    if not plan:
        print(f"Nothing to mask: none of the {len(rows)} stored row(s) holds a run of 8 or more digits "
              "in a text field.")
        return 0
    found = f"{row_count} of {len(rows)} stored row(s) hold a run of 8+ digits: {cell_count} cell(s) ({_describe(per_column)})"
    if not args.apply:
        print(f"DRY RUN: {found}.\nNothing was written. Run again with --apply to mask them.")
        return 0

    ws = sh._existing_noti_inbox_tab()
    if ws is None:
        print("The Noti Inbox tab is gone. Nothing was changed.", file=sys.stderr)
        return 1
    try:
        masked, skipped = apply_masking(ws, plan, rows, PAUSE_SEC)
    except Exception as exc:
        print(f"Stopped on a Sheets error ({type(exc).__name__}). Rows done before it stay done: run the tool "
              "again, it continues where it stopped.", file=sys.stderr)
        return 1
    print(f"{found}.\nMasked {masked} row(s); skipped {skipped} (the row changed or moved since it was read).")
    if skipped:
        print("Run the tool again to pick up the skipped rows.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
