"""
handlers/noti_selfheal.py — the bot retries by itself a notification it could not record.

Why. A notification that fails inside the pipeline (typically Google Sheets over its ~60 reads a minute) is answered
503 so the phone sends it again. The iPhone Shortcut never does: the transaction stayed missing until the owner ran
scripts/noti_reprocess.py by hand (2026-12-08: the incoming leg of a transfer, so the outgoing one sat unpaired with a
category picker). Here the bot does that run itself, after the burst that caused the failure has passed.

What runs. The same code as the owner's script, noti_reprocess.run_reprocess, INSIDE this process (so it cannot
collide with a webhook's write, which is the reason that module gives for running in the bot), on the rows of kind
`error` and `processing` only (a `parse_failed` row waits for a parser fix) received in the last MAX_ROW_AGE. A row
that was recorded meanwhile, by a retry from the phone, comes back `duplicate`/`same_ref`: the processed-refs ledger
makes a second run of one notification record nothing. The transaction keeps the time of the notification and is
judged by its age on arrival (as_of), so it still pairs with the other leg of a transfer, which pairs by transaction
time.

When. Event-driven, never polled: a round is scheduled when a notification ended `error` (noti_ingest), when one was
stored as deferred over a budget (FT-005: a `captured` row, note `deferred:<budget>`, which noti_reprocess runs as
kind `processing`) and once at startup (rows cut off by a restart). Nothing happens, and no Sheets read is spent,
while nothing fails. A batch runs rounds of BATCH rows; while rows fail, the rounds take growing waits (2, 5, 15, 30
minutes after the previous one, len(ROUND_DELAYS) rounds); a round that ran a full BATCH without a failure is a
backlog, and the next round follows 2 minutes later without using up a wait, until it is drained. It stops as soon
as a round finds nothing left. A deferred row's batch first waits DEFERRED_DELAY: noti_reprocess leaves a captured
row alone for its first 10 minutes (startup asks for one too, for rows deferred just before a restart). A request
during a batch is picked up by it or, if it is at its last round, starts one more batch, which waits the longest
first delay asked for meanwhile. A batch that ends with rows still failing (`error`, or a status not written)
alerts the owner once a day (a count, never notification text) and leaves the rows `error` for the script, which
keeps working as before; a backlog never uses that alert.

Not here: sources other than notifications (SePay and the email script retry on their own), anything that writes to
the sheet other than through the pipeline, and parser fixes.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from handlers import noti_alerts

ENABLED = True                       # a test switches it off; the process always runs it
STARTUP_DELAY = 90.0                 # seconds before the startup round: the app, the caches and the quota settle first
ROUND_DELAYS = (120.0, 300.0, 900.0, 1800.0)
BATCH = 5                            # rows per round: 20 s apart (the pipeline's pace), so about 100 s at most
MAX_ROW_AGE = timedelta(hours=12)
KINDS = frozenset({"error", "processing"})   # `processing` includes the rows noti_ingest deferred (FT-005)
# The first wait of a batch for a deferred row: noti_reprocess.IN_FLIGHT_GRACE (10 minutes, a captured row may still
# be in flight) and a minute more. Here as a number: this module cannot import noti_reprocess at load time.
DEFERRED_DELAY = 660.0

_task: asyncio.Task | None = None    # the running batch; a reference is kept so it is not garbage collected
_again: float | None = None          # a request arrived while a batch ran: the first delay the next batch waits


async def _sleep(seconds: float) -> None:
    """The one place this module waits. An indirection so a test never really sleeps."""
    await asyncio.sleep(seconds)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def reset() -> None:
    """For tests: forget the running batch."""
    global _task, _again
    if _task is not None and not _task.done():
        _task.cancel()
    _task, _again = None, None


def request_sweep(first_delay: float | None = None) -> None:
    """Ask for a batch of retries (call from the event loop). One batch at a time; a request during one is remembered,
    with the longest first delay asked for (a deferred row's batch must not start inside its 10 minutes)."""
    global _task, _again
    if not ENABLED:
        return
    first = ROUND_DELAYS[0] if first_delay is None else first_delay
    if _task is not None and not _task.done():
        _again = first if _again is None else max(_again, first)
        return
    _again = None
    _task = asyncio.get_running_loop().create_task(_run(first))


async def _run(first_delay: float) -> None:
    global _again
    while True:
        try:
            await _batch(first_delay)
        except Exception as exc:  # the class only; BaseException (a cancel) is not caught
            print(f"[noti-selfheal] batch failed: {type(exc).__name__}")
        if _again is None:
            return
        _again, first_delay = None, _again


async def _batch(first_delay: float) -> None:
    """Rounds until nothing is left. Failures walk the growing waits of ROUND_DELAYS; a round that ran a full BATCH
    without a failure is a backlog (deferred rows, FT-005), not trouble, so the next round follows ROUND_DELAYS[0]
    later and uses up no wait. Only rows that still fail (`error`, or a status not written) end in the alert: a
    backlog left over (a round stopped by its time box) waits for the next request and spends no alert slot."""
    waits = iter(ROUND_DELAYS[1:])
    delay: float | None = first_delay
    failed = 0
    while delay is not None:
        await _sleep(delay)
        failed, remaining, full = await _round()
        if not failed and not remaining:
            return
        delay = ROUND_DELAYS[0] if full and not failed else next(waits, None)
    if failed:
        print(f"[noti-selfheal] gave up with {failed} row(s) still failing")
        await noti_alerts.alert_selfheal_gave_up(failed)


async def _round() -> tuple[int, int, bool]:
    """One run over the failed rows: (rows still failing, rows not reached yet, whether it ran a full BATCH)."""
    from handlers import noti_reprocess   # here, not at the top: noti_reprocess imports noti_ingest, which imports this
    try:
        result = await noti_reprocess.run_reprocess(
            since=_now() - MAX_ROW_AGE, dry_run=False, limit=BATCH, kinds=KINDS)
    except Exception as exc:
        print(f"[noti-selfheal] round failed: {type(exc).__name__}")
        return 1, 0, False
    if "refused" in result:
        return 0, 0, False         # NOTI_MODE is not process: recording is switched off on purpose
    if "busy" in result or "error" in result:
        return 1, 0, False         # another run is going / the inbox could not be read: try again later
    if not result.get("selected"):
        return 0, 0, False
    if result.get("by_status", {}).get("parse_failed"):
        # A deferred row (FT-005) or a cut-off run that ended unread: the webhook's own alert never ran for it. The
        # answer has counts only, so the alert names no bank or row ("?": the slot unknown labels share, an hour).
        await noti_alerts.alert_parse_failed("?", None)
    failed = int(result.get("by_status", {}).get("error", 0)) + int(result.get("status_not_written", 0))
    remaining = int(result.get("remaining", 0))
    print(f"[noti-selfheal] round: processed={result.get('processed')} failed={failed} remaining={remaining}")
    return failed, remaining, int(result.get("processed", 0)) >= BATCH
