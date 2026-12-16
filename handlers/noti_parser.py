"""
handlers/noti_parser.py — bank push notifications -> the transaction dict parse_email() returns.

parse_notification() routes by bank_hint (lower-cased), else by BANK_APPS[app_id], else (bank_hint "auto" or
blank) by the bank the push is recognised as (detect_bank), to one parser per bank; a bank without a parser
gives None. The dict has parse_email()'s keys with _source = "noti_<bank>", so it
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


# ─── Which bank, when the phone does not say ─────────────────────
#
# One iPhone Shortcut can listen to every bank app at once, but it cannot type a fixed bank_hint for each of them
# (and iOS has not been shown to tell the Shortcut which app fired). Such a Shortcut sends bank_hint "auto" (or
# leaves it blank), and the bank is recognised from the push itself.
#
# Recognising is NOT parsing. A fingerprint only picks which parser reads the push; that parser still checks every
# line and fails closed. A fingerprint reads only what the BANK writes at a fixed place (the title, the first line),
# never the memo, which whoever sends the money writes: a memo cannot pass one bank's push off as another's.
# Exactly one fingerprint must match. None, or more than one, gives "" (no parser): a transaction-shaped push then
# ends parse_failed with an owner alert, like any push no parser reads. A guess could book money that did not move.

AUTO_HINTS = frozenset({"", "auto"})

_TCB_TITLE = re.compile(r"[+\-\u2212\u2013]\s*vnd\s*[0-9]")                          # "+ VND 10,000"
_TCB_FIRST = re.compile(r"account\s*:")                                       # "Account: 1903...1111"
_OCB_HEAD = re.compile(r"[0-9]{1,2}/[0-9]{1,2}\s+[0-9]{1,2}:[0-9]{2}\s+tai\s+khoan\s*:")  # "08/12 15:14 Tài khoản:"
# The credit-card push of OCB: "12/12 01:23 Thẻ tín dụng: 52-8637 Số tiền: ...", a card where the account push has "Tài khoản".
_OCB_CARD_HEAD = re.compile(r"[0-9]{1,2}/[0-9]{1,2}\s+[0-9]{1,2}:[0-9]{2}\s+the\s+tin\s+dung\s*:")
_TPB_FIRST = re.compile(r"\(tpbank\)\s*:")                                    # "(TPBank): 08/12/26;15:15"


def _folded_lines(text: str) -> list[str]:
    return [line.strip() for line in fold_text(text).splitlines() if line.strip()]


def _looks_tcb(fields: dict) -> bool:
    body = _folded_lines(fields["body"])
    return bool(_TCB_TITLE.match(fold_text(fields["title"]).strip()) and body and _TCB_FIRST.match(body[0]))


def _looks_ocb(fields: dict) -> bool:
    # The date line and the account line, on two lines or (the one-line layout) on one: joined, they read the same.
    lines = _folded_lines(f"{fields['subtitle']}\n{fields['body']}")
    head = " ".join(lines[:2])
    return bool(_OCB_HEAD.match(head) or _OCB_CARD_HEAD.match(head))


def _looks_tpb(fields: dict) -> bool:
    lines = _folded_lines(f"{fields['subtitle']}\n{fields['body']}")
    return bool(lines and _TPB_FIRST.match(lines[0]))


_FINGERPRINTS = (("tcb", _looks_tcb), ("ocb", _looks_ocb), ("tpb", _looks_tpb))


def detect_bank(payload: dict) -> str:
    """The bank code whose push this is shaped like, or "" when none or more than one fits. Never raises."""
    fields = {name: _text(payload.get(name)) for name in _FIELDS}
    try:
        found = [bank for bank, looks in _FINGERPRINTS if looks(fields)]
    except Exception as exc:
        print(f"[noti_parser] detect: {type(exc).__name__}")
        return ""
    return found[0] if len(found) == 1 else ""


def route_bank(payload: dict) -> str:
    """The bank code a notification is read as: bank_hint when the phone names one, else BANK_APPS[app_id], else
    the bank recognised from the push (detect_bank). "" when none. A reprocess of the stored row (same hint, same
    masked text: masking keeps every fingerprint) routes it to the same bank, hence the same reference."""
    hint = _text(payload.get("bank_hint")).strip().lower()
    if hint not in AUTO_HINTS:
        return hint
    return BANK_APPS.get(_text(payload.get("app_id")).strip(), "") or detect_bank(payload)


def parse_notification(payload: dict) -> dict | None:
    """A notification payload (+ the server's received_at) -> transaction dict, or None. Never raises."""
    fields = {name: _text(payload.get(name)) for name in _FIELDS}
    bank = route_bank(payload)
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


# ─── Is it a bank notice that is not about money moving? ─────────
#
# The check above is sensitive on purpose, so a fee-change notice ("Cập nhật mức phí SMS: 15.000 đồng/tháng") or a
# promo ("Giảm 50.000đ") is "shaped" and costs the owner an alert. This tells such a notice apart, and only on the
# strength of what the BANK writes at a fixed place: the title. The body and the memo are never read, since whoever
# sends money writes the memo, and a memo must not be able to hide a transfer. Three things must all hold:
#   - the title names an announcement (a fee change, an offer, a campaign, terms, maintenance), never a movement;
#   - the title does not open with a signed amount ("+ VND 10,000"), which is how a movement is titled;
#   - no bank fingerprint recognises the push (detect_bank), so a push shaped like a transaction of a known bank is
#     still read by that bank's parser and alerted when it cannot be.
# A false negative here only costs the old behaviour (one rate-limited alert). A false positive hides a transaction,
# so the list is short and every entry is a phrase that does not occur in a movement's title.

_NOTICE_TITLE = re.compile(
    r"dieu chinh (?:muc )?phi|thay doi (?:muc )?phi|bieu phi|phi dich vu .{0,20}(?:dieu chinh|thay doi|ap dung tu)"
    r"|khuyen mai|uu dai|dieu khoan|dieu kien (?:chung|su dung)|chinh sach"
    r"|bao tri|nang cap|cap nhat (?:ung dung|phien ban|dieu khoan|chinh sach)|huong dan|khao sat|chuc mung"
    r"|gioi thieu ban|moi ban|tich diem|diem thuong"
)


# A title that opens with a sign, then an optional currency, then a digit: "+ VND 10,000", "-50.000d". Any bank's
# movement can be titled so (_SIGNED above only covers a sign right before the digits), and it is never an
# announcement, whatever words follow, and whether or not a bank fingerprint recognises the rest of the push.
_OPENS_SIGNED = re.compile(r"^\s{0,3}[+\-\u2212\u2013]\s{0,3}(?:" + _CURRENCY + _GAP + r")?[0-9]")


def is_non_transaction_notice(payload: dict) -> bool:
    """True for a bank announcement or promo that is not about money moving; see the block above. Never raises."""
    try:
        title = fold_text(_text(payload.get("title")))
        if not _NOTICE_TITLE.search(title) or _SIGNED.search(title) or _OPENS_SIGNED.search(title):
            return False
        return detect_bank(payload) == ""
    except Exception as exc:
        print(f"[noti_parser] notice: {type(exc).__name__}")
        return False
