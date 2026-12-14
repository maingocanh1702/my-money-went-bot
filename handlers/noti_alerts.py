"""
handlers/noti_alerts.py — owner alerts from the notification ingest, on Telegram and on Zalo when it is enabled.

Alerts: a transaction-shaped notification the parser could not read (parse_failed), an OTP-looking
notification that was dropped although it also looked like a transaction (otp_tx_shaped), a trim of the
Noti Inbox tab at its row cap, credit-card expenses held back by the day's ceiling (credit_cap: possibly a
forged flood with a leaked token, so it says so instead of "could not read"), the bot's retry giving up, and
(FT-005) pushes stored as deferred over one of noti_ingest's budgets, or refused over the deferred rows' own
ceiling. They carry a bank code, an inbox row number, a time, counts and budget names from a closed list: never
notification text, which is attacker-controlled (whoever sends money writes the memo).

Rate limits are kept in memory, in the one process the deploy runs; a restart only loosens them. A slot is spent
as soon as a send is attempted, even when every channel then fails: a dead channel must not be hit again by
every notification that follows, and the notification itself stays in Noti Inbox with its status. Each alert
returns True when at least one channel accepted it, and never raises: an alert must not turn a request whose
money was already recorded into an error.
"""
from datetime import datetime, timedelta

import pytz

import messenger
import telegram_api as tg
from config import TIMEZONE, ZALO_CHAT_ID, ZALO_ENABLED
from handlers.noti_parser import known_banks
from i18n.core import t
from utils import md_safe

_VN = pytz.timezone(TIMEZONE)
_HOUR = timedelta(hours=1)

# Per alert kind, when each bank code was last alerted. The codes are the parser's known banks plus "?", so
# this stays a handful of entries whatever labels the client sends.
_last_sent: dict[str, dict[str, datetime]] = {"parse_failed": {}, "otp_tx_shaped": {}}
_last_day: dict = {}  # {once-a-day alert kind: the Vietnam calendar day it last went out}
# The budgets noti_ingest stores a push over as deferred (FT-005). A closed list: an unknown name is shown as "?",
# so the kinds of _last_day stay a handful and nothing a client chose reaches the text.
PUSH_BUDGETS = frozenset({"device", "token", "pipeline", "incoming", "day_in", "day_out"})


def _now() -> datetime:
    """Indirection so tests can move the clock."""
    return datetime.now(_VN)


def reset_alert_limits() -> None:
    for sent in _last_sent.values():
        sent.clear()
    _last_day.clear()


def _bank_label(value) -> str:
    """The bank code an alert names: a bank the parser knows (lower-cased), else "?".

    The label is client-chosen. With an hourly slot per label, made-up names would flood the owner's chat, and
    any cap on the number of slots would let them use the hour up and silence a real bank's alert. So every
    unknown label shares the one "?" slot, and a known bank keeps its own slot whatever else arrives.
    """
    value = "" if value is None else str(value).strip().lower()
    return value if value in known_banks() else "?"


def _time_label(received_at) -> str:
    """"14:05 04/12" in Vietnam time from the server's ISO received_at, or "?". Never raises."""
    try:
        when = datetime.fromisoformat(str(received_at))
        when = _VN.localize(when) if when.tzinfo is None else when.astimezone(_VN)
    except (ValueError, OverflowError):
        return "?"
    return when.strftime("%H:%M %d/%m")


async def _deliver(kind: str, text: str) -> bool:
    """Telegram, then Zalo when enabled, each on its own; True when at least one accepted the message."""
    accepted = False
    try:
        answer = await tg.send_text(text)
        # telegram_api answers Telegram's JSON instead of raising when Telegram refuses a message.
        accepted = isinstance(answer, dict) and bool(answer.get("ok"))
    except Exception as exc:
        print(f"[noti-alert] {kind}: telegram {type(exc).__name__}")
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(text, channel="zalo", recipient_id=ZALO_CHAT_ID)
            accepted = True
        except Exception as exc:
            print(f"[noti-alert] {kind}: zalo {type(exc).__name__}")
    return accepted


async def _alert_once_per_bank_hour(kind: str, bank, key: str, **values) -> bool:
    try:
        bank = _bank_label(bank)
        now = _now()
        sent = _last_sent[kind]
        if bank in sent and now - sent[bank] < _HOUR:
            return False
        text = t(key, bank=md_safe(bank), **values)  # before the slot is spent: nothing was attempted if it fails
        sent[bank] = now
        return await _deliver(kind, text)
    except Exception as exc:
        print(f"[noti-alert] {kind}: {type(exc).__name__}")
        return False


async def alert_parse_failed(bank: str, row_number: int | None) -> bool:
    """A notification looked like a transaction but was not recorded; at most one per bank per hour."""
    return await _alert_once_per_bank_hour(
        "parse_failed", bank, "noti.alert.parse_failed",
        row=row_number if isinstance(row_number, int) else "?",
    )


async def alert_otp_tx_shaped(bank: str, received_at: str) -> bool:
    """An OTP-looking notification that also looked like a transaction was dropped; at most one per bank per hour."""
    return await _alert_once_per_bank_hour(
        "otp_tx_shaped", bank, "noti.alert.otp_tx_shaped", time=_time_label(received_at),
    )


async def _alert_once_a_day(kind: str, key: str, budget: str = "", **counts) -> bool:
    """At most one `kind` alert per Vietnam calendar day; `counts` are numbers, `budget` (when given) a name from
    PUSH_BUDGETS, and nothing else goes in the text."""
    try:
        today = _now().date()
        if _last_day.get(kind) == today:
            return False
        values = {name: int(value) for name, value in counts.items()}
        if budget:
            values["budget"] = budget if budget in PUSH_BUDGETS else "?"
        text = t(key, **values)  # nothing attempted if it fails
        _last_day[kind] = today
        return await _deliver(kind, text)
    except Exception as exc:
        print(f"[noti-alert] {kind}: {type(exc).__name__}")
        return False


async def alert_inbox_trimmed(count: int, cap: int) -> bool:
    """The row cap deleted `count` of the oldest inbox rows; at most one alert per Vietnam calendar day."""
    return await _alert_once_a_day("inbox_trimmed", "noti.alert.inbox_trimmed", cap=cap, count=count)


async def alert_credit_cap(cap: int) -> bool:
    """Credit-card expenses past `cap` today were held back, not recorded; at most one alert per Vietnam day."""
    return await _alert_once_a_day("credit_cap", "noti.alert.credit_cap", cap=cap)


async def alert_selfheal_gave_up(count: int) -> bool:
    """`count` notifications are still `error` after the bot's automatic retries; at most one alert per Vietnam day."""
    return await _alert_once_a_day("selfheal", "noti.alert.selfheal_gave_up", count=count)


async def alert_push_deferred(budget: str) -> bool:
    """FT-005: pushes over noti_ingest's `budget` are stored as deferred and recorded later; at most one alert per
    budget per Vietnam day. Many of them can mean a stranger's flood of small transfers, or a leaked token."""
    label = budget if budget in PUSH_BUDGETS else "?"
    return await _alert_once_a_day(f"deferred:{label}", "noti.alert.push_deferred", budget=label)


async def alert_push_refused() -> bool:
    """FT-005: a push was refused (429, nothing stored) because the deferred rows' own ceiling was full; at most one
    alert per Vietnam day. The iOS Shortcut does not send it again, so the owner should check the bank app."""
    return await _alert_once_a_day("push_refused", "noti.alert.push_refused")
