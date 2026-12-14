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

When. Event-driven, never polled: a round is scheduled when a notification ended `error` (noti_ingest) and once at
startup (rows cut off by a restart). Nothing happens, and no Sheets read is spent, while nothing fails. A batch is up
to len(ROUND_DELAYS) rounds with growing waits (2, 5, 15, 30 minutes after the previous one), BATCH rows each; it
stops as soon as a round finds nothing left that failed. A failure during a batch is picked up by it or, if it is at
its last round, starts one more batch. A batch that ends with rows still failing alerts the owner once a day (a
count, never notification text) and leaves the rows `error` for the script, which keeps working as before.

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
KINDS = frozenset({"error", "processing"})

_task: asyncio.Task | None = None    # the running batch; a reference is kept so it is not garbage collected
_again = False                       # a failure arrived while a batch was running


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
    _task, _again = None, False


def request_sweep(first_delay: float | None = None) -> None:
    """Ask for a batch of retries (call from the event loop). One batch at a time; a request during one is remembered."""
    global _task, _again
    if not ENABLED:
        return
    if _task is not None and not _task.done():
        _again = True
        return
    _again = False
    first = ROUND_DELAYS[0] if first_delay is None else first_delay
    _task = asyncio.get_running_loop().create_task(_run(first))


async def _run(first_delay: float) -> None:
    global _again
    while True:
        try:
            await _batch(first_delay)
        except Exception as exc:  # the class only; BaseException (a cancel) is not caught
            print(f"[noti-selfheal] batch failed: {type(exc).__name__}")
        if not _again:
            return
        _again, first_delay = False, ROUND_DELAYS[0]


async def _batch(first_delay: float) -> None:
    left = 0
    for delay in (first_delay, *ROUND_DELAYS[1:]):
        await _sleep(delay)
        left = await _round()
        if left == 0:
            return
    print(f"[noti-selfheal] gave up with {left} row(s) still failing")
    await noti_alerts.alert_selfheal_gave_up(left)


async def _round() -> int:
    """One run over the failed rows. How many are still failing (0: nothing left to retry)."""
    from handlers import noti_reprocess   # here, not at the top: noti_reprocess imports noti_ingest, which imports this
    try:
        result = await noti_reprocess.run_reprocess(
            since=_now() - MAX_ROW_AGE, dry_run=False, limit=BATCH, kinds=KINDS)
    except Exception as exc:
        print(f"[noti-selfheal] round failed: {type(exc).__name__}")
        return 1
    if "refused" in result:
        return 0                   # NOTI_MODE is not process: recording is switched off on purpose
    if "busy" in result or "error" in result:
        return 1                   # another run is going / the inbox could not be read: try again later
    if not result.get("selected"):
        return 0
    failed_again = int(result.get("by_status", {}).get("error", 0)) + int(result.get("status_not_written", 0))
    left = int(result.get("remaining", 0)) + failed_again
    print(f"[noti-selfheal] round: processed={result.get('processed')} left={left}")
    return left
