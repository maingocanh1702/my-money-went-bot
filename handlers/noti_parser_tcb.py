"""
handlers/noti_parser_tcb.py — Techcombank push notifications, written against the real samples (2026-12-04).

    title   + VND 10,000              the sign is the direction: + in, - out
    body    Account: 19031234561111   full, or masked with stars; at least 4 trailing digits
            Balance: VND 1,500,954
            <memo>                    outgoing memos end with ". Ma tham chieu <6 digits>"

Structure, not search. The memo is written by whoever sends the money, so the account, the balance and the
amount are read from their fixed places only and the memo is never searched for them. Anything that does
not have exactly this shape returns None: the caller treats it as "transaction-shaped but unparsed" (owner
alert, the row stays in Noti Inbox), never as a guess. Nothing here logs notification text.

The push carries no time, so two different readings of posted_at are made. transactionDate (the DATE) is
posted_at when it is believable, else the server's received_at. referenceCode (the IDENTITY) never sees
received_at: a retry of the same push arrives at another server time, and a key that moved with the server
clock would let the claim ledger record the same transaction twice.

So the key needs a time from the phone. A posted_at that does not parse is keyed by its own text, and unless that
text holds a DATE and a CLOCK TIME (8 or more digits and an hh:mm / hh h mm that is not a UTC offset) it carries no
usable time: blank, left out, masked down to its last 4 digits, or a date alone ("2026-12-04"). The same title,
memo and resulting balance next week, or later the same day for a date alone (money spent back to the same figure
in between), would get the same key, and the ledger lookup spans every row, so that second push would be answered
"duplicate" and vanish without a trace. Such a push returns None instead (parse_failed: owner alert, row kept).
Still accepted, and documented as a gap: a fixed text that holds 8 digits and an hh:mm without being a time.

The key is computed on the text exactly as it is stored: the body after the server's NOTI_MAX_BODY_CHARS
cut. Do not lower that limit once notifications are stored: a reprocess or a retry of a body longer than
the new limit would hash a shorter text, get a new key, and record the transaction again. (The real
samples are under 100 characters; the default limit is 2000.)
"""
import hashlib
import math
import re

from handlers.noti_payload import mask_long_digit_runs
from handlers.parse_utils import parse_amount_str, parse_posted_at

DEFAULT_DESCRIPTION = "Giao dịch TCB"  # the email parser's default for a TCB row without a memo
DESCRIPTION_MAX_CHARS = 200            # the email parser's cap

# TCB groups thousands with commas. [0-9], never \d: \d also matches fullwidth and other scripts' digits,
# which float() would happily read.
_AMOUNT = r"[0-9]{1,3}(?:,[0-9]{3}){0,4}(?:\.[0-9]{1,2})?"
# One thousand billion dong. No personal account moves that, so a larger figure is a typo or a forged push, and
# booking it would swamp every total and budget of the month (and the card's cashback cycle) until someone found
# the row: it ends parse_failed with an alert instead. The shape above already stops at 15 digits.
MAX_AMOUNT_VND = 10 ** 12
# A clock time as it can sit in an unreadable posted_at: "17:26", "17h26". One that follows a digit, "+" or "-" is a UTC
# offset ("2026-12-04+07:00", "GMT-05:00"), and a date with an offset still has no time (a template whose time
# variables were not expanded sends exactly that).
_CLOCK_TIME = re.compile(r"(?<![0-9+\-\u2212])[0-9]{1,2}\s*[:hH]\s*[0-9]{2}")
_SIGNS = {"+": "in", "-": "out", "\u2212": "out", "\u2013": "out"}  # U+2212 minus, U+2013 en dash
_TITLE = re.compile(rf"([+\-\u2212\u2013])\s*VND\s*({_AMOUNT})", re.IGNORECASE)
_ACCOUNT = re.compile(r"Account\s*:\s*([0-9*]*[0-9]{4})", re.IGNORECASE)
_BALANCE = re.compile(rf"Balance\s*:\s*VND\s*{_AMOUNT}", re.IGNORECASE)
# The bank's reference, only as the LAST thing in the memo. \b keeps "XMa tham chieu" out; the [aã]/[eế]
# classes take the diacritic spelling, IGNORECASE the upper-case one.
_BANK_REF = re.compile(r"\bM[aã]\s+tham\s+chi[eế]u\s+([0-9]{6})\Z", re.IGNORECASE)


def _unparsed(reason: str) -> None:
    print(f"[noti_parser] tcb: {reason}")
    return None


def _canonical_amount(amount: float) -> str:
    """10000.0 -> "10000", 10000.5 -> "10000.5": one spelling per amount, so the digest is stable."""
    return str(int(amount)) if amount.is_integer() else repr(amount)


def _identity_time(raw_posted_at: str):
    """(the device's posted instant or None, the time text that goes into the key).

    Read with NO received_at: no fallback and no future guard, which decide the date, not the identity.
    Every delivery of one push carries the same posted_at, so the key stays put even when the date had to
    come from the server clock. A parsed instant is keyed canonically (Vietnam time, isoformat): the same
    moment sent as ISO or as the iOS locale form is one key. An unreadable posted_at is keyed by its own
    text, whitespace collapsed ("" when there was none).
    """
    posted = parse_posted_at(raw_posted_at)
    return posted, posted.isoformat() if posted is not None else " ".join(raw_posted_at.split())


def _normalised(text: str) -> str:
    """Masked the way Noti Inbox stores it, then whitespace collapsed: the live and the stored text agree."""
    return " ".join(mask_long_digit_runs(text).split())


def _content_key(title: str, body: str, key_date: str) -> str:
    """The key of a push without a usable bank reference: the bank, title, body and the device's time.

    The title holds the amount and the sign, so two pushes with the same body and time but another amount
    or direction are two transactions. Title and body are normalised like the stored row, so a reprocess
    of a stored row reproduces the live key.
    """
    return hashlib.md5(f"tcb|{_normalised(title)}|{_normalised(body)}|{key_date}".encode()).hexdigest()[:16]


def _reference(direction: str, memo: str, last4: str, amount: float, posted, content_key: str):
    """(referenceCode, memo without the bank's reference when the key carries it).

    An outgoing push ends with the bank's 6-digit reference. A 6-digit number repeats, and the claim ledger
    looks a key up in the WHOLE Transactions column, so the bare number would one day call a new payment a
    duplicate; the digest folds in the account, the amount and the device's day (phase1.md, decision 1).
    Without a readable posted_at there is no trustworthy day, so no composite: the content key, whose body
    still holds the reference and the balance. An incoming memo is the payer's text, so a "Ma tham chieu"
    there is not the bank's and is never used.

    Never received_at, notif_key or device_id: they describe a delivery, not the transaction, and a retry
    of the same push must land on the same key.
    """
    found = _BANK_REF.search(memo) if direction == "out" else None
    if found and posted is not None:
        ref6 = found.group(1)
        ymd = f"{posted.year:04d}{posted.month:02d}{posted.day:02d}"
        digest = hashlib.md5(f"{ref6}|{last4}|{_canonical_amount(amount)}|{ymd}".encode()).hexdigest()[:8]
        return f"tcb:{ref6}:{digest}", memo[:found.start()].rstrip().removesuffix(".").rstrip()
    # The reference stays in the description when it is not in the key: the bank's number is never lost.
    return content_key, memo


def parse_tcb_noti(fields: dict) -> dict | None:
    """Cleaned notification fields (str values, received_at included) -> parse_email()-shaped dict, or None."""
    title = _TITLE.fullmatch(fields["title"].strip())
    if not title:
        return _unparsed("title shape not recognised")
    lines = [line.strip() for line in fields["body"].splitlines() if line.strip()]
    account = _ACCOUNT.fullmatch(lines[0]) if lines else None
    if not account:
        return _unparsed("account line not recognised")
    if len(lines) < 2 or not _BALANCE.fullmatch(lines[1]):
        return _unparsed("balance line not recognised")
    amount = parse_amount_str(title.group(2))
    if not (math.isfinite(amount) and 0 < amount <= MAX_AMOUNT_VND):
        return _unparsed("amount not readable or not plausible")
    when = parse_posted_at(fields["posted_at"], fields["received_at"])  # the date: guarded, falls back
    if when is None:
        return _unparsed("no usable time")
    posted, key_date = _identity_time(fields["posted_at"])               # the identity: the device's time
    # An unreadable posted_at keys the push by its own text, so that text must hold a DATE and a CLOCK TIME: at
    # least 8 digits (a masked epoch keeps 4) and an "hh:mm" / "hh h mm". A date alone ("2026-12-04", "04/12/2026",
    # what a Format Date step without its time option sends) would key the push to the day, and two pushes of one
    # day with the same title, memo and resulting balance would share a reference: the second one would be
    # answered "duplicate" with no row, no Excluded Events line and no alert.
    if posted is None and (sum(ch.isdigit() for ch in key_date) < 8 or not _CLOCK_TIME.search(key_date)):
        return _unparsed("posted_at carries no time")                    # a time-free key collides (docstring)
    content = _content_key(fields["title"], fields["body"], key_date)

    direction = _SIGNS[title.group(1)]
    last4 = account.group(1)[-4:]
    ref, memo = _reference(direction, "\n".join(lines[2:]), last4, amount, posted, content)
    description = memo.strip()[:DESCRIPTION_MAX_CHARS] or DEFAULT_DESCRIPTION
    return {
        "transferAmount": amount,
        "transferType": direction,
        "currency": "VND",
        "description": description,
        "content": description,
        "transactionDate": when.isoformat(),
        "referenceCode": ref,
        "_source": "noti_tcb",
        "_account_hint": "****" + last4,
        # "received_at" when the date is the server's (posted_at unreadable, missing or too far ahead), so
        # the process layer can flag a recorded row whose date is not the device's.
        "_date_source": "posted_at" if posted is not None and when == posted else "received_at",
    }
