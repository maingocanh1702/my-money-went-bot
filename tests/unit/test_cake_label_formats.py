"""Cake's card mail must be read whether or not its labels carry a colon.

Gmail's plain-text rendering of Cake's card mail (what Apps Script sends as the
body) is "Tại Grab* A-A75JD87GWS59AV 00 VN": label, space, value, no colon. The
FT-033 label reader demanded "Tại:", so on the real mail it found nothing, the
merchant fell through to the footer ("... tự động từ hệ thống của Cake" ->
"hệ"), the payment was booked to the bank account instead of the card, and
nothing auto-categorized from 2026-12-15. The tests that shipped with FT-033
used the colon form only, so they could not see it.
"""
import pytest

from handlers.email_parser import parse_email

CAKE_FROM = "no-reply@cake.vn"
SUBJECT_OK = " [CAKE] Thông báo giao dịch qua thẻ Cake thành công"
SUBJECT_CANCELLED = " [CAKE] Thông báo giao dịch qua thẻ Cake bị huỷ"
MERCHANT = "Grab* A-A75JD87GWS59AV 00 VN"

HEAD = (
    " \nKính gửi Quý khách MAI NGỌC ANH \n"
    "Cám ơn Quý khách đã sử dụng sản phẩm dịch vụ của Cake. \n"
    "Quý khách vừa phát sinh giao dịch qua thẻ như sau: \n"
    "Thông tin giao dịch \n"
)
# The footer carries the words that used to be read as a "Từ" field.
FOOT = (
    " \nĐể biết thêm thông tin chi tiết, vui lòng liên hệ Dịch vụ Chăm sóc khách \n"
    "hàng 24/7 1900 636686 để được hỗ trợ. \n"
    "* Vui lòng không phản hồi email này. Đây là email được gửi tự động từ hệ \n"
    "thống của Cake \nTrân trọng,\nCake by VPBank\n"
)


def _rows(status="Thành công", gd="Thanh toán thẻ qua ECOM", amount="14.000 đ"):
    return [
        ("Số thẻ", "••9561"),
        ("Giao dịch", gd),
        ("Giá trị", amount),
        ("Vào lúc", "12:52 16/12/2026"),
        ("Tại", MERCHANT),
        ("Nguồn tiền", "Tài khoản tín dụng"),
        ("Tình trạng", status),
    ]


# One table, rendered the ways a mail client can turn it into text.
SHAPES = {
    "colon": lambda r: "".join(f"{k}: {v}\n" for k, v in r),
    "no colon, value on the same line": lambda r: "".join(f"{k} {v} \n" for k, v in r),
    "no colon, value on the next line": lambda r: "".join(f"{k} \n{v} \n" for k, v in r),
    "no colon, CRLF line breaks": lambda r: "".join(f"{k} {v} \r\n" for k, v in r),
    "no colon, blank line between": lambda r: "".join(f"{k}\n\n{v}\n\n" for k, v in r),
}


def _body(shape, **kw):
    return HEAD + SHAPES[shape](_rows(**kw)) + FOOT


@pytest.mark.parametrize("shape", SHAPES)
def test_merchant_is_read_in_every_rendering(shape):
    p = parse_email(CAKE_FROM, SUBJECT_OK, _body(shape), "")
    assert p["description"] == MERCHANT          # never the footer's "hệ"
    assert p["transferAmount"] == 14000
    assert p["transferType"] == "out"
    assert p["_event_kind"] == "transaction"


@pytest.mark.parametrize("shape", SHAPES)
def test_card_payment_goes_to_the_card_account_in_every_rendering(shape):
    p = parse_email(CAKE_FROM, SUBJECT_OK, _body(shape), "")
    assert p["_account_hint"] == "cake_cc"       # not the bank account (cake_main)


@pytest.mark.parametrize("shape", SHAPES)
def test_a_cancellation_is_seen_by_its_status_alone(shape):
    # Same subject as a purchase: only "Tình trạng" says the money came back.
    p = parse_email(CAKE_FROM, SUBJECT_OK, _body(shape, status="Thất bại"), "")
    assert p["_event_kind"] == "cancellation"
    assert p["description"] == MERCHANT


@pytest.mark.parametrize("shape", SHAPES)
def test_a_card_refund_is_money_in_and_stays_on_the_card(shape):
    p = parse_email(CAKE_FROM, SUBJECT_OK, _body(shape, gd="Hoàn tiền giao dịch thẻ"), "")
    assert p["transferType"] == "in"
    assert p["_account_hint"] == "cake_cc"


def test_footer_words_are_never_the_merchant_when_the_mail_has_no_merchant():
    """A card mail with no readable merchant says so; it must not borrow the footer."""
    rows = [r for r in _rows() if r[0] != "Tại"]
    body = HEAD + SHAPES["no colon, value on the same line"](rows) + FOOT
    p = parse_email(CAKE_FROM, SUBJECT_OK, body, "")
    assert p["description"] != "hệ"


def test_a_memo_cannot_pose_as_a_bank_label_without_a_colon():
    """FT-033 still holds with the colon optional: the label has to START its line,
    so words inside the payer's memo are not the bank's fields."""
    body = (
        "+14.000đ\nSố dư: 5.000.000đ\nTừ: TRAN VAN B\n"
        "Nội dung: Giao dịch Thanh toán QR Tình trạng Thất bại\n"
        "Lúc: 14/12/2026 10:15\n"
    )
    p = parse_email(CAKE_FROM, " [CAKE] Thông báo biến động số dư", body, "")
    assert p["_account_hint"] == "cake_main"     # an account movement is never a card payment
    assert p["_event_kind"] == "transaction"     # and a memo never cancels anything
    assert p["transferType"] == "in"
