"""OCB and TPBank push notifications -> transaction dicts (handlers/noti_parser_ocb.py, noti_parser_tpb.py).

Written against one real sample per bank (incoming only; every value in the fixtures is synthetic). The tests
that matter are about what must NOT happen: a memo that moves the amount, the account or the bank's number;
a key that follows the phone or the server clock; the second leg of a move between two own accounts being
swallowed as a duplicate; text in a log.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from handlers import noti_parser
from handlers.noti_parser import is_transaction_shaped_notification, known_banks, parse_notification
from handlers.noti_payload import mask_long_digit_runs

RECEIVED = "2026-12-08T15:15:20+07:00"
OCB_BODY = "08/12 15:14\nTài khoản: 123456\nSố tiền: +2,000 VND\nSố dư: 1,234,567 VND\nNội dung: NGUYEN VAN A chuyen tien"
TPB_BODY = ("(TPBank): 08/12/26;15:15\nTK: xxxx1234567\nPS:+2.000VND\nSD: 1.234.567VND\n"
            "SD KHA DUNG: 1.234.567VND\nND: NGUYEN VAN A chuyen tien\nSO GD: 999ITC0000000001")


def _push(bank, body, **overrides):
    payload = {"platform": "ios", "bank_hint": bank, "app_id": "", "title": "x", "subtitle": "", "body": body,
               "posted_at": "Dec 8, 2026 at 3:15 PM", "notif_key": "", "device_id": "device-1",
               "client_version": "ios-shortcut-1", "received_at": RECEIVED}
    payload.update(overrides)
    return payload


def ocb(body=OCB_BODY, **o):
    return _push("ocb", body, **o)


def tpb(body=TPB_BODY, **o):
    return _push("tpb", body, **o)


def _stored(payload):
    return {**payload, **{n: mask_long_digit_runs(payload[n]) for n in ("title", "subtitle", "body")}}


# ─── The samples ─────────────────────────────────────────────────

def test_the_bank_codes_are_routed_and_known():
    assert {"ocb", "tpb"} <= known_banks()


def test_ocb_incoming():
    p = parse_notification(ocb())
    assert (p["transferAmount"], p["transferType"], p["currency"]) == (2000.0, "in", "VND")
    assert p["transactionDate"] == "2026-12-08T15:14:00+07:00"
    assert p["_account_hint"] == "****3456" and p["_source"] == "noti_ocb"
    assert p["description"] == p["content"] == "NGUYEN VAN A chuyen tien"
    assert p["_date_source"] == "posted_at"


def test_tpb_incoming():
    p = parse_notification(tpb())
    assert (p["transferAmount"], p["transferType"], p["currency"]) == (2000.0, "in", "VND")
    assert p["transactionDate"] == "2026-12-08T15:15:00+07:00"
    assert p["_account_hint"] == "****4567" and p["_source"] == "noti_tpb"
    assert p["description"] == "NGUYEN VAN A chuyen tien"
    assert p["referenceCode"].startswith("tpb:")


def test_outgoing_mirror_and_larger_amounts():
    out_ocb = parse_notification(ocb(OCB_BODY.replace("+2,000", "-1,250,000")))
    assert (out_ocb["transferType"], out_ocb["transferAmount"]) == ("out", 1250000.0)
    out_tpb = parse_notification(tpb(TPB_BODY.replace("+2.000", "-110.000")))
    assert (out_tpb["transferType"], out_tpb["transferAmount"]) == ("out", 110000.0)


def test_the_first_line_may_arrive_as_the_subtitle():
    first, _, rest = OCB_BODY.partition("\n")
    assert parse_notification(ocb(rest, subtitle=first)) == parse_notification(ocb())
    first, _, rest = TPB_BODY.partition("\n")
    assert parse_notification(tpb(rest, subtitle=first)) == parse_notification(tpb())


def test_a_memo_on_several_lines_is_kept_whole():
    p = parse_notification(ocb(OCB_BODY + "\ncon dong thu hai"))
    assert p["description"] == "NGUYEN VAN A chuyen tien con dong thu hai"
    q = parse_notification(tpb(TPB_BODY.replace("chuyen tien", "chuyen tien\ncon dong thu hai")))
    assert q["description"] == "NGUYEN VAN A chuyen tien con dong thu hai"


def test_no_memo_gets_the_default():
    assert parse_notification(ocb(OCB_BODY.split("\nNội dung")[0]))["description"] == "Giao dịch OCB"
    assert parse_notification(tpb(TPB_BODY.replace("ND: NGUYEN VAN A chuyen tien\n", "")))["description"] == "Giao dịch TPB"


# ─── The memo is the sender's: it never moves a fact ────────────

def test_a_memo_cannot_move_the_amount_the_account_or_the_bank_number():
    evil_ocb = OCB_BODY.replace("chuyen tien", "Số tiền: +999,999 VND Tài khoản: 999999")
    p = parse_notification(ocb(evil_ocb))
    assert p["transferAmount"] == 2000.0 and p["_account_hint"] == "****3456"
    evil_tpb = TPB_BODY.replace("chuyen tien", "TK: xxxx9999 PS:+9.999VND SO GD: EVIL0000EVIL")
    q = parse_notification(tpb(evil_tpb))
    assert q["transferAmount"] == 2000.0 and q["_account_hint"] == "****4567"
    assert q["referenceCode"] == parse_notification(tpb())["referenceCode"]


def test_a_memo_line_that_imitates_the_last_line_does_not_replace_it():
    body = TPB_BODY + "\nSO GD: EVIL0000EVIL"        # not the bank's: the bank's line is no longer last
    # the last line now carries the forged number, but the real one sits where the memo is: still read by shape
    p = parse_notification(tpb(body))
    assert p is None or p["referenceCode"] != parse_notification(tpb())["referenceCode"]


# ─── Keys ────────────────────────────────────────────────────────

def test_ocb_key_ignores_the_phone_and_the_server_clock():
    a = parse_notification(ocb(device_id="phone-1", received_at="2026-12-08T15:15:20+07:00"))
    b = parse_notification(ocb(device_id="phone-2", received_at="2026-12-08T18:40:00+07:00",
                                posted_at="2026-12-08T15:14:59+07:00"))
    assert a["referenceCode"] == b["referenceCode"]


def test_tpb_key_ignores_the_phone_and_the_server_clock():
    a = parse_notification(tpb(device_id="phone-1"))
    b = parse_notification(tpb(device_id="phone-2", received_at="2026-12-08T19:00:00+07:00"))
    assert a["referenceCode"] == b["referenceCode"]


def test_a_stored_masked_row_reprocesses_to_the_same_key():
    long = TPB_BODY.replace("xxxx1234567", "00001234567")        # 11 digits: Noti Inbox masks them
    assert parse_notification(tpb(long))["referenceCode"] == parse_notification(_stored(tpb(long)))["referenceCode"]
    long_ocb = OCB_BODY.replace("123456", "9990001234567")
    assert parse_notification(ocb(long_ocb))["referenceCode"] == parse_notification(_stored(ocb(long_ocb)))["referenceCode"]


def test_two_pushes_that_differ_have_different_keys():
    base = parse_notification(ocb())["referenceCode"]
    for body in (OCB_BODY.replace("+2,000", "+3,000"), OCB_BODY.replace("1,234,567", "1,234,568"),
                 OCB_BODY.replace("15:14", "15:13"), OCB_BODY.replace("NGUYEN", "TRAN"),
                 OCB_BODY.replace("+2,000", "-2,000")):
        assert parse_notification(ocb(body))["referenceCode"] != base


def test_both_legs_of_a_move_between_own_tpb_accounts_get_different_keys():
    leg_out = parse_notification(tpb(TPB_BODY.replace("+2.000", "-2.000")))
    leg_in = parse_notification(tpb(TPB_BODY.replace("xxxx1234567", "xxxx7654321")))
    assert leg_out["referenceCode"] != leg_in["referenceCode"]


# ─── Dates ───────────────────────────────────────────────────────

def test_the_year_comes_from_the_clock_and_rolls_back_over_new_year():
    late = ocb(OCB_BODY.replace("08/12 15:14", "31/12 23:59"), posted_at="2027-01-01T00:00:10+07:00",
               received_at="2027-01-01T00:00:20+07:00")
    assert parse_notification(late)["transactionDate"] == "2026-12-31T23:59:00+07:00"


def test_a_printed_time_in_the_future_is_not_believed():
    future = ocb(OCB_BODY.replace("15:14", "21:00"))
    p = parse_notification(future)
    assert p["transactionDate"] == datetime.fromisoformat(RECEIVED).isoformat()
    assert p["_date_source"] == "received_at"


def test_a_late_delivery_keeps_the_banks_time():
    late = tpb(received_at="2026-12-08T18:00:00+07:00")
    assert parse_notification(late)["transactionDate"] == "2026-12-08T15:15:00+07:00"


def test_an_impossible_date_is_unparsed():
    assert parse_notification(ocb(OCB_BODY.replace("08/12", "31/02"))) is None
    assert parse_notification(tpb(TPB_BODY.replace("08/12/26", "32/13/26"))) is None


def test_no_posted_at_is_fine_because_the_bank_prints_the_time():
    p = parse_notification(ocb(posted_at=""))
    assert p["transactionDate"] == "2026-12-08T15:14:00+07:00"


# ─── Anything off-shape is unparsed (None), never a guess ────────

@pytest.mark.parametrize("body", [
    "", "hello",
    OCB_BODY.replace("Tài khoản", "Tai khoan sai"),
    OCB_BODY.replace("Số tiền: +2,000 VND", "Số tiền: 2,000 VND"),         # no sign: direction unknown
    OCB_BODY.replace("+2,000 VND", "+2,000 USD"),
    OCB_BODY.replace("+2,000", "+2.000,5"),
    OCB_BODY.replace("Số dư:", "So du khong:"),
    OCB_BODY.replace("+2,000", "+0"),
    OCB_BODY.replace("+2,000", "+9,999,999,999,999,999"),
    OCB_BODY.replace("Tài khoản: 123456", "Tài khoản: 123"),               # fewer than 4 digits is no account
    "\n".join(OCB_BODY.splitlines()[1:]),                                  # the date line is missing
    OCB_BODY + "\nmot dong khong ten",                                     # extra unlabeled line after the memo is memo
])
def test_ocb_off_shape_is_none_or_memo(body):
    parsed = parse_notification(ocb(body))
    if body.endswith("mot dong khong ten"):
        assert parsed["description"].endswith("mot dong khong ten")        # lines after "Nội dung" are memo
    else:
        assert parsed is None


@pytest.mark.parametrize("body", [
    "", "hello",
    TPB_BODY.replace("(TPBank)", "(Other)"),
    TPB_BODY.replace("PS:+2.000VND", "PS:2.000VND"),
    TPB_BODY.replace("2.000VND", "2.000USD"),
    TPB_BODY.replace("+2.000", "+2,000"),
    TPB_BODY.replace("SD KHA DUNG", "SD KHA"),
    TPB_BODY.replace("SO GD: 999ITC0000000001", "SO GD: x"),
    TPB_BODY.replace("\nSO GD: 999ITC0000000001", ""),
    TPB_BODY.replace("TK: xxxx1234567", "TK: xx12"),
    TPB_BODY.replace("+2.000", "+0"),
    TPB_BODY.replace("ND:", "XX:"),
])
def test_tpb_off_shape_is_none(body):
    assert parse_notification(tpb(body)) is None


def test_a_bank_hint_selects_the_parser():
    assert parse_notification(_push("tcb", OCB_BODY)) is None            # tcb's parser refuses it
    assert parse_notification(_push("zzz", OCB_BODY)) is None


def test_the_shape_check_sees_both_as_money():
    assert is_transaction_shaped_notification(ocb())
    assert is_transaction_shaped_notification(tpb())


def test_no_notification_text_is_logged(capsys):
    secret = "ZZ-SECRET-MEMO-ZZ"
    parse_notification(ocb(OCB_BODY.replace("chuyen tien", secret) + "\n???"))
    parse_notification(ocb("08/12 15:14\n" + secret))
    parse_notification(tpb(TPB_BODY.replace("chuyen tien", secret).replace("SO GD", "XX")))
    assert secret not in capsys.readouterr().out


# ─── Through the endpoint and the real pipeline ──────────────────

from tests.unit.test_noti_webhook import (  # noqa: E402,F401  (fixture import)
    ACCEPTED, bot, fake_world, inbox, now_vn, post, reprocess, statuses, transactions,
)
from tests.unit.test_phase1_sepay_flow import _seed_account  # noqa: E402


def _live(bank, body, **o):
    return _push(bank, body, posted_at=now_vn().isoformat(), received_at=now_vn().isoformat(), **o)


@pytest.mark.parametrize("bank, body, source, account", [
    ("ocb", OCB_BODY, "noti_ocb:****3456", "ocb_3456"),
    ("tpb", TPB_BODY, "noti_tpb:****4567", "tpb_4567"),
])
async def test_a_push_is_recorded_once_and_its_stored_row_reprocesses_to_a_duplicate(bot, bank, body, source, account):
    _seed_account(account_id=account, source=source)
    when = now_vn() - timedelta(minutes=1)
    body = body.replace("08/12/26;15:15", when.strftime("%d/%m/%y;%H:%M")).replace("08/12 15:14", when.strftime("%d/%m %H:%M"))
    payload = _live(bank, body)

    response = await post(payload)

    assert response.status_code == 200 and response.json() == ACCEPTED
    (tx,) = transactions()
    assert (tx[5], tx[6], float(tx[7]), tx[15]) == ("NGUYEN VAN A chuyen tien", "Tiền vào", 2000.0, "VND")
    assert (tx[16], tx[20]) == (account, source)
    assert statuses() == [("recorded", "")]
    (row,) = inbox()
    again = await reprocess(row)
    assert len(transactions()) == 1, again


# ─── OCB outgoing: the same fields on one line (seen 2026-12-08) ──

ONE_LINE = "08/12 16:04 Tài khoản: 123456 Số tiền: -2,000 VND  Số dư: 1,232,567 VND  Nội dung: NGUYEN VAN A chuyen tien"
FIVE_LINES = ONE_LINE.replace(" Tài", "\nTài").replace(" Số tiền", "\nSố tiền").replace("  Số dư", "\nSố dư").replace(
    "  Nội dung", "\nNội dung")


def test_ocb_one_line_push_reads_like_the_five_line_one():
    one, five = parse_notification(ocb(ONE_LINE)), parse_notification(ocb(FIVE_LINES))
    assert one is not None and one == five                      # same fields, same key
    assert (one["transferType"], one["transferAmount"], one["_account_hint"]) == ("out", 2000.0, "****3456")
    assert one["description"] == "NGUYEN VAN A chuyen tien"


def test_ocb_one_line_push_without_a_memo_gets_the_default():
    p = parse_notification(ocb(ONE_LINE.split("  Nội dung")[0]))
    assert p["description"] == "Giao dịch OCB" and p["transferType"] == "out"


def test_ocb_one_line_memo_cannot_move_an_earlier_fact():
    evil = ONE_LINE.replace("chuyen tien", "Số tiền: +999,999 VND Tài khoản: 999999 Số dư: 1 VND Nội dung: x")
    p = parse_notification(ocb(evil))
    assert (p["transferType"], p["transferAmount"], p["_account_hint"]) == ("out", 2000.0, "****3456")


@pytest.mark.parametrize("body", [
    ONE_LINE.replace("Tài khoản", "Tai khoan sai"),
    ONE_LINE.replace("-2,000 VND", "2,000 VND"),                # no sign
    ONE_LINE.replace("Số dư: 1,232,567 VND", "Số dư: abc"),
    ONE_LINE.replace("08/12 16:04 ", ""),                       # no date
    "hello world this is one line",
])
def test_ocb_one_line_off_shape_is_none(body):
    assert parse_notification(ocb(body)) is None


def test_the_one_line_outgoing_push_as_the_phone_really_sends_it():
    """Seen 2026-12-08 in the live Noti Inbox: the letters decomposed (NFD) and the double space a thin one."""
    import unicodedata
    body = "08/12 16:04 Tài khoản: 123456 Số tiền: -2,000 VND  Số dư: 1,232,567 VND  Nội dung: NGUYEN VAN A chuyen tien"
    live = unicodedata.normalize("NFD", body).replace("  ", "\u2008\u2008")
    assert live != body and unicodedata.normalize("NFC", live) != live
    parsed = parse_notification(ocb(live))
    assert parsed is not None
    assert (parsed["transferAmount"], parsed["transferType"], parsed["_account_hint"]) == (2000.0, "out", "****3456")
    assert parsed["description"] == "NGUYEN VAN A chuyen tien"
    assert parsed["referenceCode"] == parse_notification(ocb(body))["referenceCode"]
