"""
handlers/noti_parser.py — bank push notifications -> the transaction dict parse_email() returns.

parse_notification() routes by bank_hint (lower-cased), else by BANK_APPS[app_id], to one parser per bank;
a bank without a parser gives None. The dict has parse_email()'s keys with _source = "noti_<bank>", so it
goes through the same pipeline as email and SePay (handlers/sepay.py), plus _date_source ("posted_at", or
"received_at" when the date had to come from the server clock), which the pipeline ignores. referenceCode
never depends on the server clock or on the delivery (handlers/noti_parser_tcb.py says why).

None means "not recorded from this notification". is_transaction_shaped_notification() then tells the
caller whether that was a non-transaction push (skipped) or a transaction the parser could not read
(owner alert, the row stays in Noti Inbox). Notification text is attacker-controlled: nothing here logs it.
"""
import re

from handlers.noti_parser_ocb import parse_ocb_noti as _parse_ocb_noti
from handlers.noti_parser_tcb import parse_tcb_noti as _parse_tcb_noti
from handlers.noti_parser_tpb import parse_tpb_noti as _parse_tpb_noti
from handlers.noti_payload import fold_text

# Android package name -> bank code. Empty on purpose: tests/fixtures/noti/_apps.json does not exist, and it
# would only hold {app_id: count}, the names SEEN, which says nothing about which bank they are.
# TODO(phase3): fill with the bank apps' package names once the Android companion app reports them.
BANK_APPS: dict[str, str] = {}

_FIELDS = ("bank_hint", "app_id", "title", "subtitle", "body", "posted_at", "received_at")


def _parse_cake_noti(fields: dict) -> dict | None:
    """Stub: Cake stays on email until real Cake push samples exist (owner decision 12, 2026-12-04).

    TODO: write against tests/fixtures/noti/cake/ once there are samples. Never against a guessed format:
    a wrong guess records money that did not move, or drops money that did.
    """
    return None


_PARSERS = {"tcb": _parse_tcb_noti, "ocb": _parse_ocb_noti, "tpb": _parse_tpb_noti, "cake": _parse_cake_noti}


def known_banks() -> frozenset[str]:
    """Every bank code a notification can be routed to: the parsers' keys and BANK_APPS' values.

    An owner alert names a bank only when it is one of these (handlers/noti_alerts.py): every other label is
    client-chosen text and is shown as "?".
    """
    return frozenset(_PARSERS) | frozenset(BANK_APPS.values())


def _text(value) -> str:
    return "" if value is None else str(value)


def parse_notification(payload: dict) -> dict | None:
    """A notification payload (+ the server's received_at) -> transaction dict, or None. Never raises."""
    fields = {name: _text(payload.get(name)) for name in _FIELDS}
    bank = fields["bank_hint"].strip().lower() or BANK_APPS.get(fields["app_id"].strip(), "")
    parser = _PARSERS.get(bank)
    if parser is None:
        print("[noti_parser] no parser for this bank")
        return None
    try:
        return parser(fields)
    except Exception as exc:
        # A parser bug fails the same way on every retry, so it is "unparsed" (alert, row kept for a
        # reprocess after the fix), not a 503. Class name only: a message can quote the text.
        print(f"[noti_parser] {bank}: {type(exc).__name__}")
        return None


# ─── Does it look like money? ────────────────────────────────────

# Matched on fold_text()ed text: lower case, no diacritics, đ -> d, fullwidth -> ASCII, zero-width dropped.
_CURRENCY = r"(?:vnd|dong|usd|eur|hkd|sgd|jpy|gbp|aud|cny|krw|thb|\u20ab)"  # U+20AB is the dong sign
_GAP = r"[^0-9a-z]{0,3}"  # "VND 10", "VND: 10", "10 (VND)"; bounded, so the scan stays linear
_MONEY = re.compile(
    rf"{_CURRENCY}{_GAP}[0-9]"
    # After a number a bare "d" counts too ("50.000d", folded from "50.000đ"); a letter right after the
    # marker ("10 days", "15 dec", "USDT") means it was a word, not a currency.
    rf"|[0-9]{_GAP}(?:{_CURRENCY}|d)(?![a-z])"
)
# "+10,000", "- 50.000" in a title. Not after a digit, so a date (2026-12-04) is not a signed amount.
_SIGNED = re.compile(r"(?<![0-9])[+\-\u2212\u2013]\s{0,3}[0-9]")


def _shape_text(value) -> str:
    """The text as the shape check reads it: folded, with every "*" read as a digit.

    Noti Inbox stores a long digit run masked ("12345678" -> "****5678", noti_payload.mask_long_digit_runs, the
    same length) and a reprocess judges the STORED text. A star therefore stands for a digit: otherwise
    "VND ****5678" and "+****0000" would stop looking like money, and a parse_failed row that the parser still
    cannot read would be rewritten as skipped_non_tx, which nothing selects again, so the only trace of a
    transaction that was never recorded would disappear. Masking only turns digits into stars and keeps their
    positions, so the live text and its masked copy give the same answer. A star that was never a digit can only
    add a match, and a false positive is the cheaper mistake here.
    """
    return fold_text(_text(value)).replace("*", "0")


def is_transaction_shaped_notification(payload: dict) -> bool:
    """True when the title, subtitle or body carries a money amount; any bank.

    Sensitive on purpose: a false positive costs one rate-limited owner alert, a false negative is a
    transaction skipped without a word. So a promo ("Giam 50.000d") counts as shaped, and that is accepted.
    The answer is the same for the live text and for the masked text Noti Inbox keeps (see _shape_text).
    """
    title = _shape_text(payload.get("title"))
    texts = "\n".join((title, _shape_text(payload.get("subtitle")), _shape_text(payload.get("body"))))
    return bool(_MONEY.search(texts) or _SIGNED.search(title))
