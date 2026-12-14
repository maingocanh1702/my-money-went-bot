"""
handlers/parse_utils.py — amount, reference and date helpers shared by the email and notification parsers.

Pure: stdlib, pytz and utils only. No config and no sheets: the offline scripts (fixture export, timing
report, reprocess) import this module on a machine that has no bot credentials.
"""
import re
from datetime import datetime, timedelta

import pytz

from utils import resolve_separators

# config.TIMEZONE, spelled out here because importing config needs the bot's env (see the module docstring).
_VN = pytz.timezone("Asia/Ho_Chi_Minh")


# ─── Amount and reference (moved from email_parser, which re-exports them) ───

def parse_amount_str(s: str) -> float:
    """'500,000 VND' hoặc '-50.000đ' → float. 0.0 when unreadable.

    Separator resolution is `utils.resolve_separators`, the same rules the
    sheet reader and the typed-amount parser use. The hand-rolled version this
    replaces stripped dots but never commas, so "1.234.567,89" raised inside
    float() and returned 0.0 — and a 0đ transaction is written, skipped by the
    ledger, skipped by every report, and never flagged to anyone.
    """
    cleaned = re.sub(r'[^\d,.]', '', s.strip())
    resolved = resolve_separators(cleaned)
    if resolved is None:
        return 0.0
    return abs(float(resolved))


# Tried in this order; the first label found wins.
_REF_LABELS = ("Mã GD", "Reference", "Transaction ID", "Số tham chiếu")


def find_ref_code(body: str) -> str | None:
    """Tìm mã tham chiếu / transaction ID trong body.

    Only a line that starts with one of the bank's labels counts (FT-029). Searched anywhere, the payer's
    memo ("Nội dung: ... Reference FT…") outranked the bank's own reference, and an email row keyed by it
    could shadow a later SePay delivery of that reference. The value may sit on the next line, as before.
    [^\S\n] (whitespace but the line break) lets a line led by a no-break space count.
    """
    for label in _REF_LABELS:
        m = re.search(rf'^[^\S\n]*+{label}[:\s]++([A-Z0-9]{{8,20}})', body, re.IGNORECASE | re.MULTILINE)
        if m:
            return m.group(1).strip()
    return None


# ─── posted_at: when the phone says the notification was posted ──

# A device clock is not trusted for the future: a skewed one would file the transaction in a later month.
POSTED_AT_MAX_AHEAD = timedelta(minutes=10)

# The longest accepted form is about 35 characters. Anything longer is not a date, and is refused before any
# work is done on it: posted_at is client-supplied text.
_MAX_DATE_CHARS = 64

# fromisoformat() alone also takes a bare date, an hour without minutes, week dates and the basic format. A
# bare date would become midnight, a time nobody wrote, so a date AND an hh:mm are required.
_ISO_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}")

# The iOS Shortcut sends the device's locale format: "Dec 4, 2026 at 5:26 PM" (U+202F before PM), or
# "Dec 4, 2026, 5:26 PM". Whitespace is collapsed to one space before matching. Numeric day/month forms are
# not accepted on purpose: 04/12 is 4 December in Vietnam and 12 April in the US.
_IOS_FORM = re.compile(
    r"([A-Za-z]{3,9}) ([0-9]{1,2}), ([0-9]{4})(?: at|,) ([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))? ?([AaPp][Mm])?"
)
# Month names by hand, not strptime's %b/%p: those follow the process locale (LC_TIME), a server setting
# this module must not depend on.
_MONTHS = {
    name: number
    for number, names in enumerate((
        ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
        ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
        ("oct", "october"), ("nov", "november"), ("dec", "december"),
    ), start=1)
    for name in names
}


def _parse_iso(text: str) -> datetime | None:
    if not _ISO_SHAPE.match(text):
        return None
    parsed = datetime.fromisoformat(text)
    return _VN.localize(parsed) if parsed.tzinfo is None else parsed.astimezone(_VN)


def _parse_ios_form(text: str) -> datetime | None:
    m = _IOS_FORM.fullmatch(text)
    if not m:
        return None
    month_name, day, year, hour, minute, second, meridiem = m.groups()
    month = _MONTHS.get(month_name.lower())
    if month is None:
        return None
    hour = int(hour)
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
    # datetime() refuses a day, hour or minute out of range ("Feb 30", "25:00").
    return _VN.localize(datetime(int(year), month, int(day), hour, int(minute), int(second or 0)))


def _parse_when(value, *, locale_form: bool) -> datetime | None:
    if not isinstance(value, str) or len(value) > _MAX_DATE_CHARS:
        return None
    text = " ".join(value.split())  # U+202F / U+00A0 / runs of spaces -> one plain space
    if not text:
        return None
    try:
        return _parse_iso(text) or (_parse_ios_form(text) if locale_form else None)
    except (ValueError, OverflowError):  # out-of-range fields; an offset that leaves datetime's range
        return None


def parse_posted_at(raw, received_at="") -> datetime | None:
    """posted_at -> an aware datetime in Asia/Ho_Chi_Minh, or None.

    `raw` may be ISO 8601 (an offset, "Z", or naive = Vietnam time) or the iOS locale form above.
    `received_at` is the server's ISO timestamp. When `raw` cannot be read, `received_at` is used; when
    neither can, None. A `raw` more than POSTED_AT_MAX_AHEAD after `received_at` is not believed either:
    `received_at` is used instead. Never raises.
    """
    posted = _parse_when(raw, locale_form=True)
    received = _parse_when(received_at, locale_form=False)  # written by the server, always ISO
    if posted is None:
        return received
    if received is not None and posted - received > POSTED_AT_MAX_AHEAD:
        return received
    return posted
