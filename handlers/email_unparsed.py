"""handlers/email_unparsed.py — stop retrying a bank email nobody can read.

A bank email that LOOKS like a transaction but matches no parser is answered 503
so the sender retries: a parser fix may arrive and recover it, and acknowledging
it at once would lose a possible financial event. But the sender (the Google Apps
Script) retries every minute for a week, so one unreadable email becomes
thousands of 503s and hides every real error in the log.

This bounds that. The email is retried a few times (MAX_ATTEMPTS, or MAX_AGE
whichever comes first); then it is written, with long digit runs cut to their
last 4, to the "Email Unparsed" tab, the owner gets one alert, and only then is
it acknowledged. The original stays in Gmail, so nothing is lost: the row says
which sender and subject need a parser, and it can be re-sent after the fix.

The attempt counter lives in memory (one Railway process). A restart only
restarts the count; the email is retried a few more times, never forever.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime

import pytz

import sheets as sh
from config import TIMEZONE
from handlers import email_parser, noti_alerts
from handlers.noti_payload import mask_long_digit_runs
from i18n.core import t

MAX_ATTEMPTS = 5
MAX_AGE_SECONDS = 30 * 60
_MAX_TRACKED = 500
_BODY_CHARS = 3000
_ALERT_GAP_SECONDS = 3600

_attempts: dict[str, list] = {}     # fingerprint -> [attempts, first_seen_epoch]
_last_alert: dict[str, float] = {}  # bank -> epoch of the last alert


def reset() -> None:
    _attempts.clear()
    _last_alert.clear()


def fingerprint(from_addr: str, subject: str, body: str, date: str) -> str:
    raw = "\x1f".join(str(x or "") for x in (from_addr, subject, date, body))
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:20]


def should_give_up(fp: str, *, now: float | None = None) -> bool:
    """Count one more failed attempt for `fp`; True once the retry budget is spent."""
    now = time.time() if now is None else now
    entry = _attempts.get(fp)
    if entry is None:
        if len(_attempts) >= _MAX_TRACKED:
            _attempts.pop(next(iter(_attempts)))     # oldest first
        entry = _attempts[fp] = [0, now]
    entry[0] += 1
    return entry[0] >= MAX_ATTEMPTS or now - entry[1] >= MAX_AGE_SECONDS


def _clean(text: str, limit: int) -> str:
    return mask_long_digit_runs(re.sub(r"[ \t]+", " ", str(text or "")))[:limit]


async def quarantine(payload: dict, fp: str) -> int | None:
    """Write the email to the sheet and alert the owner. Raises if the sheet write fails,
    so the caller keeps answering 503 rather than acknowledging an email held nowhere."""
    from_addr = str(payload.get("from", ""))
    body = str(payload.get("body", ""))
    bank = email_parser._bank_for_email(from_addr, body) or "?"
    attempts = (_attempts.get(fp) or [0])[0]
    now = datetime.now(pytz.timezone(TIMEZONE)).strftime("%Y-%m-%d %H:%M:%S")
    row = sh.append_email_unparsed_row([
        now, bank, _clean(from_addr, 200), _clean(payload.get("subject", ""), 300),
        _clean(payload.get("date", ""), 60), _clean(body, _BODY_CHARS), attempts, "quarantined",
    ])
    _attempts.pop(fp, None)
    await _alert(bank, row)
    return row


async def _alert(bank: str, row: int | None) -> None:
    """One alert per bank per hour; the text carries a bank code and a row number, never email text."""
    try:
        now = time.time()
        if now - _last_alert.get(bank, 0.0) < _ALERT_GAP_SECONDS:
            return
        _last_alert[bank] = now
        await noti_alerts._deliver(
            "email_unparsed",
            t("email.alert.unparsed", bank=bank, row=row if isinstance(row, int) else "?",
              tab=sh.S.EMAIL_UNPARSED),
        )
    except Exception as exc:
        print(f"[email-unparsed] alert: {type(exc).__name__}")
