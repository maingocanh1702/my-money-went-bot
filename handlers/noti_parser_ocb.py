"""handlers/noti_parser_ocb.py — OCB OMNI push notifications, written against a real sample (2026-12-08).

    Thông báo biến động số dư          title (not read: the bank is chosen by bank_hint or by detect_bank)
    08/12 15:14                        the bank's date and time, no year
    Tài khoản: 123456                  the account, as the app prints it (6 digits in the sample)
    Số tiền: +2,000 VND                the sign is the direction: + in, - out
    Số dư: 1,234,567 VND
    Nội dung: <memo>                   written by the sender; may run over several lines

The outgoing push (sign "-") carries the same fields on ONE line, separated by spaces (seen 2026-12-08):

    08/12 16:04 Tài khoản: 123456 Số tiền: -2,000 VND  Số dư: 1,232,567 VND  Nội dung: <memo>

A CREDIT CARD push (seen 2026-12-12, one line, the card's own wording) has the same frame with other labels:

    12/12 01:23 Thẻ tín dụng: 52-8637 Số tiền: -1 SGD  Hạn mức khả dụng: 18,748,564  Nội dung: Thực hiện giao dịch tại ORACLE SINGAPORE
    12/12 01:23 Thẻ tín dụng: 52-8637 Số tiền: +1 SGD  Hạn mức khả dụng: 18,776,969 VND  Nội dung: Hủy giao dịch tại ORACLE SINGAPORE

The amount carries its own currency (SGD above). "Thực hiện giao dịch tại <merchant>" is a purchase (sign -), "Hủy giao dịch
tại <merchant>" a cancellation (sign +) that reverses an earlier purchase at the same merchant, so the description is the
merchant alone: the cancellation then pairs with the purchase it reverses (handlers/cancel_tx.py). Any other wording of
the memo (a refund, a statement payment) was not seen and is not read: the push stays unparsed, with an owner alert.

Structure, not search (handlers/noti_parser_lines.py): each fact comes from its own line, the memo is never
searched. The one-line form is cut at the first occurrence of each label IN ORDER (account, amount, balance, memo),
so the memo, which comes last, cannot move an earlier fact. Both layouts rebuild the same lines, hence the same
key. Anything else returns None. The key of a push is built from what it says (account, direction, amount,
balance, the bank's time, memo), so it does not depend on the phone.
"""
import re
import unicodedata

from handlers import noti_parser_lines as L

BANK = "ocb"
DEFAULT_DESCRIPTION = "Giao dịch OCB"
_DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})\s+([0-9]{1,2}):([0-9]{2})")
_AMOUNT = re.compile(rf"({L.SIGN_CLASS})\s*({L.COMMA_AMOUNT})\s*VND", re.IGNORECASE)
_BALANCE = re.compile(rf"{L.SIGN_CLASS}?\s*{L.COMMA_AMOUNT}\s*VND", re.IGNORECASE)
# The whole push on one line. Lazy groups stop at the first following label, and the memo is the last group.
_ONE_LINE = re.compile(
    r"([0-9]{1,2}/[0-9]{1,2}\s+[0-9]{1,2}:[0-9]{2})\s+Tài khoản:\s*(\S+)\s+Số tiền:\s*(.+?)\s+Số dư:\s*(.+?)"
    r"(?:\s+Nội dung:\s*(.*))?",
    re.IGNORECASE | re.DOTALL,
)

# The card push on one line, same method: each lazy group stops at the next label, the memo comes last.
_CARD_ONE_LINE = re.compile(
    r"([0-9]{1,2}/[0-9]{1,2}\s+[0-9]{1,2}:[0-9]{2})\s+Thẻ tín dụng:\s*(\S+)\s+Số tiền:\s*(.+?)\s+Hạn mức khả dụng:\s*(.+?)"
    r"(?:\s+Nội dung:\s*(.*))?",
    re.IGNORECASE | re.DOTALL,
)
_CARD_ID = re.compile(r"[0-9xX*\-]*[0-9]{4}")
_CARD_AMOUNT = re.compile(rf"({L.SIGN_CLASS})\s*({L.COMMA_AMOUNT})\s*([A-Za-z]{{3}})")
_CARD_LIMIT = re.compile(rf"{L.COMMA_AMOUNT}(?:\s*VND)?", re.IGNORECASE)
# "Hủy" is also written "Huỷ" (the hook above the u or the y): both are the same word.
_CARD_MEMO = re.compile(r"(Thực hiện|Hủy|Huỷ)\s+giao dịch\s+tại\s+(\S.*)", re.IGNORECASE | re.DOTALL)
# Currencies read from a card push: the ones the rest of the pipeline knows. Anything else is not guessed.
_CARD_CURRENCIES = frozenset({"VND", "USD", "EUR", "HKD", "SGD", "JPY", "GBP", "AUD", "CNY", "KRW", "THB"})


def _lines_from_one_line(lines: list[str]) -> list[str]:
    """The five-line layout rebuilt from a push whose fields share one line, else the lines unchanged."""
    # The phone sends the Vietnamese letters decomposed (a base letter and its marks as separate characters) and
    # spaces of other widths; the labels above are written in composed form, so compose first. Only here: the
    # multi-line layout folds its labels and its keys (already recorded) are built from the text as it arrives.
    text = unicodedata.normalize("NFC", " ".join(lines))
    card = _CARD_ONE_LINE.fullmatch(text)
    found = card or _ONE_LINE.fullmatch(text)
    if not found:
        return lines
    date, account, amount, balance, memo = found.groups()
    if card:
        rebuilt = [date, f"Thẻ tín dụng: {account}", f"Số tiền: {amount}", f"Hạn mức khả dụng: {balance}"]
        return [*rebuilt, f"Nội dung: {memo}"] if memo is not None and memo.strip() else rebuilt
    rebuilt = [date, f"Tài khoản: {account}", f"Số tiền: {amount}", f"Số dư: {balance}"]
    return [*rebuilt, f"Nội dung: {memo}"] if memo is not None and memo.strip() else rebuilt


def parse_ocb_noti(fields: dict) -> dict | None:
    lines = L.lines_of(fields)
    if len(lines) < 4:
        lines = _lines_from_one_line(lines)
    if len(lines) < 4:
        return L.unparsed(BANK, "too few lines")
    date = _DATE.fullmatch(lines[0])
    if not date:
        return L.unparsed(BANK, "date line not recognised")
    if L.split_label(lines[1])[0] == "the tin dung":
        return _parse_card(fields, lines, date)
    label, value = L.split_label(lines[1])
    account = L.ACCOUNT.fullmatch(value) if label == "tai khoan" else None
    if not account:
        return L.unparsed(BANK, "account line not recognised")
    label, value = L.split_label(lines[2])
    money = _AMOUNT.fullmatch(value) if label == "so tien" else None
    if not money:
        return L.unparsed(BANK, "amount line not recognised")
    label, value = L.split_label(lines[3])
    if label != "so du" or not _BALANCE.fullmatch(value):
        return L.unparsed(BANK, "balance line not recognised")
    memo = ""
    rest = lines[4:]
    if rest:
        label, first = L.split_label(rest[0])
        if label != "noi dung":
            return L.unparsed(BANK, "memo line not recognised")
        memo = " ".join([first, *rest[1:]]).strip()
    amount = float(L.to_int(money.group(2), ","))
    if not 0 < amount <= L.MAX_AMOUNT_VND:
        return L.unparsed(BANK, "amount not plausible")
    day, month, hour, minute = (int(g) for g in date.groups())
    timed = L.bank_time(day, month, hour, minute, None, fields["posted_at"], fields["received_at"])
    if timed is None:
        return L.unparsed(BANK, "no usable time")
    when, date_source = timed

    direction = L.SIGNS[money.group(1)]
    last4 = account.group(1)[-4:]
    description = memo[:L.DESCRIPTION_MAX_CHARS] or DEFAULT_DESCRIPTION
    # The same push from two devices, or retried, is one key: nothing here is the phone's or the server's.
    reference = "ocb:" + L.digest(
        BANK, last4, direction, int(amount), L.normalised(lines[3]), L.normalised(lines[0]), L.normalised(memo),
    )[:16]
    return {
        "transferAmount": amount,
        "transferType": direction,
        "currency": "VND",
        "description": description,
        "content": description,
        "transactionDate": when.isoformat(),
        "referenceCode": reference,
        "_source": "noti_ocb",
        "_account_hint": "****" + last4,
        "_date_source": date_source,
    }


def _parse_card(fields: dict, lines: list[str], date) -> dict | None:
    """The credit-card push (see the module docstring); `lines` has the date line first, `date` is its match."""
    label, value = L.split_label(lines[1])
    card = _CARD_ID.fullmatch(value)
    if not card:
        return L.unparsed(BANK, "card line not recognised")
    label, value = L.split_label(lines[2])
    money = _CARD_AMOUNT.fullmatch(value) if label == "so tien" else None
    if not money:
        return L.unparsed(BANK, "card amount line not recognised")
    currency = money.group(3).upper()
    if currency not in _CARD_CURRENCIES:
        return L.unparsed(BANK, "card currency not recognised")
    label, value = L.split_label(lines[3])
    if label != "han muc kha dung" or not _CARD_LIMIT.fullmatch(value):
        return L.unparsed(BANK, "card limit line not recognised")
    rest = lines[4:]
    if not rest:
        return L.unparsed(BANK, "card memo missing")
    label, first = L.split_label(rest[0])
    if label != "noi dung":
        return L.unparsed(BANK, "card memo line not recognised")
    memo = unicodedata.normalize("NFC", " ".join([first, *rest[1:]]).strip())
    wording = _CARD_MEMO.fullmatch(memo)
    if not wording:
        return L.unparsed(BANK, "card memo wording not recognised")
    cancelled = wording.group(1).lower() != "thực hiện"
    direction = L.SIGNS[money.group(1)]
    # The wording and the sign must agree: a purchase takes money out, its cancellation gives it back. A push
    # where they disagree is not one this parser understands, so nothing is booked from it.
    if direction != ("in" if cancelled else "out"):
        return L.unparsed(BANK, "card sign does not fit the memo")
    amount = float(L.to_int(money.group(2), ","))
    if not 0 < amount <= L.MAX_AMOUNT_VND:
        return L.unparsed(BANK, "amount not plausible")
    day, month, hour, minute = (int(g) for g in date.groups())
    timed = L.bank_time(day, month, hour, minute, None, fields["posted_at"], fields["received_at"])
    if timed is None:
        return L.unparsed(BANK, "no usable time")
    when, date_source = timed

    last4 = card.group(0)[-4:]
    # The merchant alone: the purchase and its cancellation then carry the same description, which is what pairs them.
    merchant = " ".join(wording.group(2).split())[:L.DESCRIPTION_MAX_CHARS]
    reference = "ocb:" + L.digest(
        BANK, "card", last4, direction, int(amount), currency, L.normalised(lines[3]), L.normalised(lines[0]),
        L.normalised(memo),
    )[:16]
    return {
        "transferAmount": amount,
        "transferType": direction,
        "currency": currency,
        "description": merchant,
        "content": merchant,
        "transactionDate": when.isoformat(),
        "referenceCode": reference,
        "_source": "noti_ocb",
        "_account_hint": "****" + last4,
        "_date_source": date_source,
        "_event_kind": "cancellation" if cancelled else "transaction",
    }
