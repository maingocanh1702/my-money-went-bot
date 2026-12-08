"""handlers/noti_parser_lines.py — pieces shared by the line-structured bank pushes (OCB, TPB).

Both banks print one "label: value" fact per line, in a fixed order, with the transfer memo (written by whoever
sends the money) in the middle or at the end. So, as for Techcombank, the parsers read each fact from its own
fixed line and never search the memo; any other shape returns None (transaction-shaped but unparsed: owner alert,
the row stays in Noti Inbox). Nothing here logs notification text.

Unlike Techcombank, these pushes print the bank's own date and time, so the transaction date is the bank's
(to the minute) and the identity of a push does not depend on the phone's clock: the same push forwarded by two
devices, or sent again after a retry, has one key.
"""
import hashlib
import re
from datetime import datetime, timedelta

import pytz

from handlers.noti_payload import fold_text, mask_long_digit_runs
from handlers.parse_utils import POSTED_AT_MAX_AHEAD, parse_posted_at

# config.TIMEZONE, spelled out like handlers/parse_utils.py: importing config needs the bot's env.
VN = pytz.timezone("Asia/Ho_Chi_Minh")
# One thousand billion dong, as in handlers/noti_parser_tcb.py: a larger figure is a typo or a forged push.
MAX_AMOUNT_VND = 10 ** 12
DESCRIPTION_MAX_CHARS = 200
SIGNS = {"+": "in", "-": "out", "−": "out", "–": "out"}  # U+2212 minus, U+2013 en dash
SIGN_CLASS = r"[+\-−–]"
# Thousands groups: [0-9], never \d (\d also matches other scripts' digits, which int() would read).
COMMA_AMOUNT = r"[0-9]{1,3}(?:,[0-9]{3}){0,4}"
DOT_AMOUNT = r"[0-9]{1,3}(?:\.[0-9]{3}){0,4}"
ACCOUNT = re.compile(r"([0-9xX*]*[0-9]{4})")


def unparsed(bank: str, reason: str) -> None:
    print(f"[noti_parser] {bank}: {reason}")
    return None


def lines_of(fields: dict) -> list[str]:
    """The non-empty lines of subtitle then body: the Shortcut may put the first line in either."""
    text = f"{fields.get('subtitle', '')}\n{fields.get('body', '')}"
    return [line.strip() for line in text.splitlines() if line.strip()]


def split_label(line: str) -> tuple[str, str]:
    """("tai khoan", "123456") from "Tài khoản: 123456": the label folded, the value as written."""
    head, sep, value = line.partition(":")
    if not sep:
        return "", ""
    return fold_text(head).strip(), value.strip()


def to_int(digits: str, sep: str) -> int:
    return int(digits.replace(sep, ""))


def normalised(text: str) -> str:
    """Masked the way Noti Inbox stores it, then whitespace collapsed: the live and the stored text agree."""
    return " ".join(mask_long_digit_runs(text).split())


def digest(*parts) -> str:
    return hashlib.md5("|".join(str(p) for p in parts).encode()).hexdigest()


def bank_time(day: int, month: int, hour: int, minute: int, year: int | None,
              posted_at: str, received_at: str):
    """(the bank's printed instant, "posted_at" | "received_at") or None when no time is usable.

    A push without a year takes the year of the device's clock (the server's when that cannot be read),
    one back when that puts it a day into the future (a push of 31/12 read on 1 January). A printed time more
    than POSTED_AT_MAX_AHEAD after the server's receive time is not believed: the server's time is used and
    reported as such, like an unreadable posted_at for Techcombank.
    """
    received = parse_posted_at("", received_at)
    reference = parse_posted_at(posted_at, received_at)
    if reference is None:
        return None
    try:
        if year is None:
            when = VN.localize(datetime(reference.year, month, day, hour, minute))
            if when - reference > timedelta(days=1):
                when = VN.localize(datetime(reference.year - 1, month, day, hour, minute))
        else:
            when = VN.localize(datetime(year, month, day, hour, minute))
    except ValueError:
        return None
    if received is not None and when - received > POSTED_AT_MAX_AHEAD:
        return received, "received_at"
    return when, "posted_at"
