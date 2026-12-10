"""handlers/noti_parser_ocb.py — OCB OMNI push notifications, written against a real sample (2026-12-08).

    Thông báo biến động số dư          title (not read: the bank is chosen by bank_hint or by detect_bank)
    08/12 15:14                        the bank's date and time, no year
    Tài khoản: 123456                  the account, as the app prints it (6 digits in the sample)
    Số tiền: +2,000 VND                the sign is the direction: + in, - out
    Số dư: 1,234,567 VND
    Nội dung: <memo>                   written by the sender; may run over several lines

Structure, not search (handlers/noti_parser_lines.py): each fact comes from its own line, the memo is never
searched. Anything else returns None. The key of a push is built from what it says (account, direction, amount,
balance, the bank's time, memo), so it does not depend on the phone. The outgoing shape (sign "-") is the mirror
of the incoming one and has not been seen yet: it is read only if every line has exactly this shape.
"""
import re

from handlers import noti_parser_lines as L

BANK = "ocb"
DEFAULT_DESCRIPTION = "Giao dịch OCB"
_DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})\s+([0-9]{1,2}):([0-9]{2})")
_AMOUNT = re.compile(rf"({L.SIGN_CLASS})\s*({L.COMMA_AMOUNT})\s*VND", re.IGNORECASE)
_BALANCE = re.compile(rf"{L.SIGN_CLASS}?\s*{L.COMMA_AMOUNT}\s*VND", re.IGNORECASE)


def parse_ocb_noti(fields: dict) -> dict | None:
    lines = L.lines_of(fields)
    if len(lines) < 4:
        return L.unparsed(BANK, "too few lines")
    date = _DATE.fullmatch(lines[0])
    if not date:
        return L.unparsed(BANK, "date line not recognised")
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
