"""
handlers/noti_inbox_maintenance.py — keeps the Noti Inbox tab bounded: retention by age, and the row cap.

The tab holds notification text (memos, names, masked account numbers) for reprocessing, so it must not
grow forever: rows older than NOTI_INBOX_RETENTION_DAYS are deleted daily (POST /trigger/noti-inbox-maintenance
and /trigger/daily-recap), and the endpoint trims the oldest rows when the tab passes NOTI_INBOX_MAX_ROWS,
because the 10M-cell limit is per workbook and a full workbook fails every append, the money path included.

Both run their Sheets calls on a worker thread (a quota backoff sleeps) and never raise: housekeeping must
not turn a notification that was already stored, or a cron call, into an error. Counts are logged, nothing else.
"""
from datetime import datetime, timedelta

import pytz
from starlette.concurrency import run_in_threadpool

import sheets as sh
from config import NOTI_INBOX_MAX_ROWS, NOTI_INBOX_RETENTION_DAYS, TIMEZONE
from handlers import noti_alerts


async def run_noti_inbox_maintenance(now: datetime | None = None) -> int:
    """Delete the inbox rows received more than NOTI_INBOX_RETENTION_DAYS before `now`; returns how many."""
    try:
        now = now or datetime.now(pytz.timezone(TIMEZONE))
        deleted = await run_in_threadpool(
            sh.delete_noti_inbox_rows_older_than, now - timedelta(days=NOTI_INBOX_RETENTION_DAYS))
    except Exception as exc:
        print(f"[noti-maint] retention failed: {type(exc).__name__}")
        return 0
    print(f"[noti-maint] retention deleted {deleted} rows")
    return deleted


async def enforce_inbox_row_cap(row_number: int | None) -> None:
    """After an append landed on `row_number`: past the cap, trim the oldest rows and alert (once a day)."""
    # Row 1 is the header, so row_number - 1 data rows are in the tab once this one is.
    if row_number is None or row_number - 1 <= NOTI_INBOX_MAX_ROWS:
        return
    try:
        deleted = await run_in_threadpool(sh.trim_noti_inbox_to_cap, NOTI_INBOX_MAX_ROWS)
        if deleted:
            await noti_alerts.alert_inbox_trimmed(deleted, NOTI_INBOX_MAX_ROWS)
    except Exception as exc:
        print(f"[noti-maint] row cap failed: {type(exc).__name__}")
