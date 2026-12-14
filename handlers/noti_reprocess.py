"""
handlers/noti_reprocess.py — run Noti Inbox rows through the transaction pipeline again, INSIDE the bot process.

Why inside. The pipeline's write ordering is per process: append_transaction picks its row as
len(col_values(2)) + 1 under an in-process lock, the processed-refs claim takes its next row from its own index,
and the bot trusts its in-memory state cache. A second process (the owner's laptop) running the same pipeline while
the bot serves a transaction can put two writes on one row, and the second overwrites the first. So the writing
happens here, on the bot's event loop like POST /webhook/notification, with the bot's own settings
(INGESTION_START_AT, the age windows). POST /trigger/noti-reprocess (main.py) is the only way in;
scripts/noti_reprocess.py is a thin client of that route and imports nothing from the bot.

What runs (select_rows). `parse_failed` and `error` rows, always. `captured` rows received more than 10 minutes ago
(a newer one may still be in flight), by what their note says about why they are still `captured`:
  * `processing`: a process-mode run that was cut off before its status update. It runs.
  * `capture_mode`: stored on purpose while the bot only captured, never meant to become a transaction. Left alone
    unless include_capture.
  * empty: a Phase 0 sample, a real bank notification of the capture week. It may well exist already as a
    transaction through its email or SePay copy, so it is left alone unless include_unmarked.
The rows left alone are counted in the answer, and the answer says how many selected rows are of each kind, so a dry
run shows what exists before anything is recorded.

A REAL run is refused while the bot is not in process mode: NOTI_MODE=capture is the documented "never records"
switch and this route must not record behind its back. A dry run is still answered, so the owner can look.

Order, cursor, pacing, time box. Rows run in (received_at, sheet row) order. A call answers where it stopped
(`next_since`: the received_at of the last row it ran, `next_after_row`: its sheet row) and a repeat of the call that
sends them back starts strictly after that row, so every row is visited once per client loop, however many share a
second. A row that is still parse_failed is selected again by a LATER run: the cursor only governs one loop. (Rows
moving up because retention deleted some between two calls can make a loop skip rows that a later run then picks up;
they can never be run twice by one loop.)
Each recovered transaction costs about 9-13 reads and 6-7 writes of the shared ~60 a minute Sheets quota, runs inline
on the event loop, and the quota backoff sleeps there. So after a row that reached the pipeline the loop waits
PIPELINE_PAUSE_SEC before the next one: one per 20 s is the 3 a minute the webhook's own pipeline ceiling allows
(PROCESS_LIMIT_PER_MIN, decision 24 in prompts/noti-ingestion/notes/phase1.md). Rows that never reached it only wait
PAUSE_SEC (STATUS_WRITE_PAUSE_SEC when its status had to be rewritten, a row that ends as it already says is not
written at all). The wait is paid even after the last row of a batch when more follow, so the spacing holds between two
calls too. A call also stops starting rows once it has run MAX_RUN_SECONDS (`stopped_by_time`), so no HTTP call
outlives a proxy timeout; the client continues from the cursor.

Safe to repeat: the processed-refs ledger makes a row whose transaction is already recorded find its reference and
record nothing (status `duplicate`, note `same_ref`), and a row that ended recorded / duplicate / excluded is not
selected again. One run at a time per process. The answer is counts and a time, never notification text, and
nothing here logs more than counts. No owner alerts.
"""
import asyncio
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from starlette.concurrency import run_in_threadpool

import sheets as sh
from handlers import noti_ingest, noti_process
from handlers.parse_utils import parse_posted_at

RETRY_STATUSES = ("parse_failed", "error")
IN_FLIGHT_GRACE = timedelta(minutes=10)
CAPTURE_MODE_NOTE = "capture_mode"
# The Noti Inbox columns a row is identified by (received_at .. client_version): update_noti_inbox_status checks them
# before it writes status and note (L:M).
IDENTITY_COLUMNS = tuple(sh.NOTI_INBOX_HEADER[:11])
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
PAUSE_SEC = 1.0              # after a row that never reached the pipeline and whose status did not change: no Sheets call
STATUS_WRITE_PAUSE_SEC = 3.0  # after one whose status changed without reaching the pipeline: 2 reads + 1 write
PIPELINE_PAUSE_SEC = 20.0    # after a row that reached the pipeline: 3 a minute, the webhook's own ceiling (see above)
MAX_RUN_SECONDS = 120.0      # a call starts no new row once it has run this long

# Statuses that show the transaction pipeline ran for a row (and so spent Sheets quota). A parse_failed with the note
# pipeline_skipped is the pipeline refusing a parsed row; every other parse_failed (and skipped_non_tx) never got there.
_PIPELINE_STATUSES = frozenset({"recorded", "cancellation", "duplicate", "excluded", "error"})
_NO_TIME = datetime.min.replace(tzinfo=timezone.utc)  # where a row with no readable received_at sorts: first

_lock = asyncio.Lock()  # one run at a time; never waited on (a second call is answered "busy"), so it binds no loop


def _clock() -> float:
    """Monotonic seconds. An indirection so a test moves the clock instead of waiting."""
    return time.monotonic()


async def _sleep(seconds: float) -> None:
    """The one place this module waits. An indirection so a test never really sleeps."""
    await asyncio.sleep(seconds)


class Selection(NamedTuple):
    rows: list                  # the rows to run, in the order given
    by_kind: dict               # {kind: how many selected rows are of it}: parse_failed, error, processing, ...
    capture_mode_skipped: int   # old captured rows stored in capture mode that were left alone
    unmarked_skipped: int       # old captured rows with no note (Phase 0 samples) that were left alone


def parse_since(text) -> datetime | None:
    """?since=: "" is no limit; an ISO date (its midnight) or datetime as an aware datetime, Vietnam time when naive.

    ValueError when it is neither.
    """
    value = str(text or "").strip()
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        value += "T00:00"
    parsed = parse_posted_at(value)
    if parsed is None:
        raise ValueError("since")
    return parsed


def _order_key(row: dict) -> tuple:
    """Run order: received_at (a row with no readable time first), then sheet row."""
    return parse_posted_at(row.get("received_at")) or _NO_TIME, row.get("_row", 0)


def _after_cursor(received, row_number: int, since, after_row: int) -> bool:
    """Whether a row is past the cursor (since, after_row), in the run order of _order_key.

    `since` alone (after_row 0) keeps its owner-facing meaning: rows received AT or after it. With an after_row, a
    row received at exactly `since` must also have a sheet row beyond it; a later received_at always passes. A row
    with no readable received_at sorts first, so it can never be shown to be at or after a `since`; with no `since`
    it is past the cursor only when its sheet row is beyond after_row.
    """
    if since is not None and (received is None or received < since):
        return False
    at_the_cursor = received is None if since is None else received == since
    return not (at_the_cursor and after_row > 0 and row_number <= after_row)


def _kind(status: str, note: str) -> str:
    """What a selected-or-skipped row is: its status, or for a `captured` row what its note says about it."""
    if status in RETRY_STATUSES:
        return status
    if note == CAPTURE_MODE_NOTE:
        return "capture_mode"      # stored on purpose in capture mode
    return "unmarked" if note == "" else "processing"   # a Phase 0 sample, or a run cut off before its status update


def select_rows(rows: list, now: datetime, since: datetime | None = None, include_capture: bool = False,
                include_unmarked: bool = False, after_row: int = 0, kinds: frozenset | None = None) -> Selection:
    """The inbox rows to run again, in the order given. `now` and `since` are aware datetimes. Pure.

    parse_failed and error rows, plus captured rows received MORE than 10 minutes ago (exactly 10 minutes is still
    "maybe in flight"): note `processing` (any note but the two below) is a cut-off run and is selected; note
    `capture_mode` is counted and left alone unless include_capture; an empty note, a Phase 0 sample, is counted and
    left alone unless include_unmarked. A captured row with no readable received_at cannot be shown to be old, so it
    is left alone; under `since` a row with no readable time cannot be shown to be recent enough either.
    (since, after_row) is the cursor: see _after_cursor. The notes are compared lower-cased and stripped, so a
    hand-edited "Capture_Mode " still counts as capture mode.
    `kinds`, when given, keeps only rows of those kinds (see _kind); the others are not counted anywhere. The
    automatic retry (handlers/noti_selfheal.py) asks for `error` and `processing` only: a `parse_failed` row waits for
    a parser fix, so running it again changes nothing.
    """
    picked, by_kind, skipped = [], Counter(), Counter()
    for row in rows:
        status = str(row.get("status") or "").strip().lower()
        if status != "captured" and status not in RETRY_STATUSES:
            continue
        received = parse_posted_at(row.get("received_at"))
        if not _after_cursor(received, row.get("_row", 0), since, after_row):
            continue
        if status == "captured" and (received is None or now - received <= IN_FLIGHT_GRACE):
            continue
        kind = _kind(status, str(row.get("note") or "").strip().lower())
        if kinds is not None and kind not in kinds:
            continue
        if (kind == "capture_mode" and not include_capture) or (kind == "unmarked" and not include_unmarked):
            skipped[kind] += 1
            continue
        by_kind[kind] += 1
        picked.append(row)
    return Selection(picked, dict(by_kind), skipped["capture_mode"], skipped["unmarked"])


def _reached_pipeline(status: str, note: str) -> bool:
    """Whether a row's outcome shows the transaction pipeline ran: it recorded, declined or failed in there."""
    return status in _PIPELINE_STATUSES or (status == "parse_failed" and note == "pipeline_skipped")


class Ran(NamedTuple):
    rows: list              # the rows that ran, in run order
    counts: Counter         # {status: n}: the status each of them ended with
    unwritten: int          # rows that ran but whose status was not written
    stopped_by_time: bool   # MAX_RUN_SECONDS ended the run with rows still to go


async def reprocess(rows: list, process, update_status, *, more_after: bool = False,
                    started: float | None = None, max_seconds: float | None = None) -> Ran:
    """Run each row through `process` and write its outcome back, oldest first, paced and time-boxed.

    `process(fields, received_at)` and `update_status(row_number, identity, status, note)` are both coroutine
    functions: the first returns something with .status and .note (handlers.noti_process.process_notification),
    the second whether it wrote (a thread-pool call into the inbox writer). Both are arguments so a test injects fakes.
    `identity` is the row's first 11 columns exactly as read, which is what the writer checks the row against; the
    fields the processor gets are a separate dict it may do what it likes with.
    A processor that raises (it should not: process_notification answers `error` itself) counts as `error`, and
    a status writer that raises or declines is counted: the row keeps its old status, so the next run picks it
    up again, which is safe.

    A row whose outcome equals what it already says is not written again. Before each row after the first the loop
    waits what the previous row owes (PIPELINE_PAUSE_SEC after one that reached the pipeline, STATUS_WRITE_PAUSE_SEC
    after one whose status was rewritten, PAUSE_SEC after any other) and then, if the call has run `max_seconds` (default
    MAX_RUN_SECONDS, counted from `started`, default now), stops: the first row always runs, so a call makes progress.
    `more_after` says rows follow this batch: the wait owed by the last row is then paid before returning, so the
    next call may start at once and the spacing holds across calls. The constants and the clock are read when the
    loop runs.
    """
    started = _clock() if started is None else started
    box = MAX_RUN_SECONDS if max_seconds is None else max_seconds
    counts: Counter = Counter()
    ran, unwritten, owed = [], 0, 0.0
    for row in sorted(rows, key=_order_key):
        if ran:
            if owed:
                await _sleep(owed)
            if _clock() - started >= box:
                return Ran(ran, counts, unwritten, True)
        identity = {name: str(row.get(name) or "") for name in IDENTITY_COLUMNS}
        fields = {name: identity[name] for name in IDENTITY_COLUMNS[1:]}
        try:
            result = await process(fields, identity["received_at"])
            status, note = result.status, result.note
        except Exception as exc:  # the type only: a message can quote the text
            status, note = "error", type(exc).__name__
        counts[status] += 1
        # A row that ends exactly as it already says (a parse_failed the parser still cannot read) needs no write: the
        # write is 2 reads + 1 write of the shared Sheets quota, and a few hundred such rows would otherwise make a run
        # use more reads a minute than the whole quota (round 4 security review).
        unchanged = (status, note) == (str(row.get("status") or "").strip().lower(), str(row.get("note") or "").strip())
        written = True
        if not unchanged:
            try:
                written = await update_status(row["_row"], identity, status, note)
            except Exception:
                written = False
        unwritten += 0 if written else 1
        if _reached_pipeline(status, note):
            owed = PIPELINE_PAUSE_SEC
        else:
            owed = PAUSE_SEC if unchanged else STATUS_WRITE_PAUSE_SEC
        ran.append(row)
    if more_after and ran and owed:
        await _sleep(owed)
    return Ran(ran, counts, unwritten, False)


async def _write_status(row_number, identity, status, note):
    """The real status writer, off the event loop: it reads and writes the sheet under the inbox lock."""
    return await run_in_threadpool(sh.update_noti_inbox_status, row_number, identity, status, note)


def _cursor_after(last: dict) -> tuple[str | None, int]:
    """(received_at, sheet row) of the last row a call ran: where the next call of the loop starts, strictly after.

    received_at is the full ISO time, or None when the row has none that can be read (such a row sorts first, so
    only a loop with no `since` can end on one).
    """
    received = parse_posted_at(last.get("received_at"))
    return (received.isoformat() if received is not None else None), int(last.get("_row", 0))


async def run_reprocess(since: datetime | None = None, dry_run: bool = True, limit: int = DEFAULT_LIMIT,
                        include_capture: bool = False, include_unmarked: bool = False, after_row: int = 0,
                        now: datetime | None = None, kinds: frozenset | None = None) -> dict:
    """One call: counts only. {"refused": "capture_mode"} for a real run while NOTI_MODE is not process, {"busy": True}
    when a run is already going, {"error": "<ExceptionClass>"} when the inbox cannot be read. Never raises on a
    Sheets error.

    Dry run: nothing is processed or written; `selected`, `by_kind` and `by_status` describe every row that would
    run (by what it is and by the status it has now). A real run takes at most `limit` of them (1..100), oldest first,
    processes each inline on the event loop like the webhook does, and writes its status through the inbox writer.
    It stops early once it has run MAX_RUN_SECONDS (`stopped_by_time`). `remaining` is selected - processed;
    `next_since` / `next_after_row` are where a repeat of the call should start (None when nothing remains).
    `status_not_written` counts rows that ran but kept their old status.
    """
    # Read at call time from the module the webhook reads it from, so the one switch governs both.
    if not dry_run and noti_ingest.NOTI_MODE != "process":
        print("[noti-reprocess] refused: NOTI_MODE is not process")
        return {"refused": "capture_mode"}
    if _lock.locked():
        return {"busy": True}
    async with _lock:
        started = _clock()
        try:
            rows = await run_in_threadpool(sh.read_noti_inbox)
            selection = select_rows(rows, now or datetime.now(timezone.utc), since, include_capture,
                                    include_unmarked, after_row, kinds)
            ordered = sorted(selection.rows, key=_order_key)
            result = {
                "dry_run": bool(dry_run), "selected": len(ordered), "processed": 0, "remaining": len(ordered),
                "by_status": {}, "by_kind": selection.by_kind, "status_not_written": 0,
                "capture_mode_skipped": selection.capture_mode_skipped,
                "unmarked_skipped": selection.unmarked_skipped, "stopped_by_time": False,
                "next_since": None, "next_after_row": None,
            }
            if dry_run:
                result["by_status"] = dict(Counter(str(row.get("status") or "").strip().lower() for row in ordered))
                return result
            batch = ordered[:max(1, min(int(limit), MAX_LIMIT))]
            ran = await reprocess(batch, noti_process.process_notification, _write_status,
                                  more_after=len(ordered) > len(batch), started=started)
            result.update(processed=len(ran.rows), remaining=len(ordered) - len(ran.rows), by_status=dict(ran.counts),
                          status_not_written=ran.unwritten, stopped_by_time=ran.stopped_by_time)
            if result["remaining"] and ran.rows:
                result["next_since"], result["next_after_row"] = _cursor_after(ran.rows[-1])
            print(f"[noti-reprocess] selected={result['selected']} processed={result['processed']} "
                  f"remaining={result['remaining']} by_status={result['by_status']} "
                  f"stopped_by_time={result['stopped_by_time']}")
            return result
        except Exception as exc:  # the type only: a message can quote what was being read or written
            print(f"[noti-reprocess] failed: {type(exc).__name__}")
            return {"error": type(exc).__name__}
