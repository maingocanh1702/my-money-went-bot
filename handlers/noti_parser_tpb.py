"""handlers/noti_parser_tpb.py — TPBank Mobile push notifications, written against a real sample (2026-12-08).

    TPBank Mobile                      title (not read: the bank is chosen by bank_hint or by detect_bank)
    (TPBank): 08/12/26;15:15           the bank's date and time, two-digit year
    TK: xxxx1234567                    the account, masked; at least 4 trailing digits
    PS:+2.000VND                       "phat sinh": the sign is the direction (+ in, - out); dot thousands
    SD: 1.234.567VND                   balance
    SD KHA DUNG: 1.234.567VND          available balance
    ND: <memo>                         written by the sender; may run over several lines
    SO GD: 999ITC0000000001            the bank's transaction number: always the LAST line

Structure, not search (handlers/noti_parser_lines.py). "SO GD" is read from the last line only, so a memo that
contains one is never taken for the bank's. The key folds the account, the direction, the amount and the bank's
minute into the bank's number: a move between two accounts of the same owner can carry one number on both legs,
and a bare number would make the second leg look like a duplicate of the first. The outgoing shape (sign "-") is the mirror of the incoming
one and has not been seen yet: it is read only if every line has exactly this shape.
"""
import re

from handlers import noti_parser_lines as L

BANK = "tpb"
DEFAULT_DESCRIPTION = "Giao dịch TPB"
_STAMP = re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{2});([0-9]{2}):([0-9]{2})")
_AMOUNT = re.compile(rf"({L.SIGN_CLASS})\s*({L.DOT_AMOUNT})\s*VND", re.IGNORECASE)
_BALANCE = re.compile(rf"{L.SIGN_CLASS}?\s*{L.DOT_AMOUNT}\s*VND", re.IGNORECASE)
# "*" too: Noti Inbox keeps the text with every run of 8 or more digits masked, and a reprocess parses that.
_TXN_NO = re.compile(r"[A-Za-z0-9*]{8,32}")


def parse_tpb_noti(fields: dict) -> dict | None:
    lines = L.lines_of(fields)
    if len(lines) < 6:
        return L.unparsed(BANK, "too few lines")
    label, value = L.split_label(lines[0])
    stamp = _STAMP.fullmatch(value) if label == "(tpbank)" else None
    if not stamp:
        return L.unparsed(BANK, "date line not recognised")
    label, value = L.split_label(lines[1])
    account = L.ACCOUNT.fullmatch(value) if label == "tk" else None
    if not account:
        return L.unparsed(BANK, "account line not recognised")
    label, value = L.split_label(lines[2])
    money = _AMOUNT.fullmatch(value) if label == "ps" else None
    if not money:
        return L.unparsed(BANK, "amount line not recognised")
    label, value = L.split_label(lines[3])
    if label != "sd" or not _BALANCE.fullmatch(value):
        return L.unparsed(BANK, "balance line not recognised")
    label, value = L.split_label(lines[4])
    if label != "sd kha dung" or not _BALANCE.fullmatch(value):
        return L.unparsed(BANK, "available balance line not recognised")
    label, txn_no = L.split_label(lines[-1])
    if label != "so gd" or not _TXN_NO.fullmatch(txn_no):
        return L.unparsed(BANK, "transaction number line not recognised")
    memo = ""
    middle = lines[5:-1]
    if middle:
        label, first = L.split_label(middle[0])
        if label != "nd":
            return L.unparsed(BANK, "memo line not recognised")
        memo = " ".join([first, *middle[1:]]).strip()
    amount = float(L.to_int(money.group(2), "."))
    if not 0 < amount <= L.MAX_AMOUNT_VND:
        return L.unparsed(BANK, "amount not plausible")
    day, month, year2, hour, minute = (int(g) for g in stamp.groups())
    timed = L.bank_time(day, month, hour, minute, 2000 + year2, fields["posted_at"], fields["received_at"])
    if timed is None:
        return L.unparsed(BANK, "no usable time")
    when, date_source = timed

    direction = L.SIGNS[money.group(1)]
    last4 = account.group(1)[-4:]
    description = memo[:L.DESCRIPTION_MAX_CHARS] or DEFAULT_DESCRIPTION
    # The number is keyed as Noti Inbox stores it (its long digit runs masked), so a reprocess of a stored row
    # reproduces the key of the live push. Masking keeps only 4 digits of each run, so the key also holds the
    # account, the direction, the amount and the bank's printed minute: two different transactions would need
    # all of those equal as well.
    reference = "tpb:" + L.digest(
        BANK, L.normalised(txn_no).upper(), last4, direction, int(amount), L.normalised(lines[0]),
    )[:16]
    return {
        "transferAmount": amount,
        "transferType": direction,
        "currency": "VND",
        "description": description,
        "content": description,
        "transactionDate": when.isoformat(),
        "referenceCode": reference,
        "_source": "noti_tpb",
        "_account_hint": "****" + last4,
        "_date_source": date_source,
    }
