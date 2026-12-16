"""Bank announcements and promos are skipped without an alert; money movements are not.

The fee-change push of 2026-12-15 ("Cập nhật mức phí SMS ...: 15.000 đồng/tháng") carries amounts, so the sensitive
shape check called it a transaction the parser could not read and alerted the owner. A notice is recognised by the
bank-written title only, never the body or memo, so nothing a payer writes can hide a transfer.
"""
import pytest

from handlers import noti_process
from handlers.email_parser import is_transaction_shaped_bank_email
from handlers.noti_parser import is_non_transaction_notice, is_transaction_shaped_notification

FEE_NOTICE = {
    "bank_hint": "auto", "title": "📢 Thông báo điều chỉnh phí SMS biến động số dư", "subtitle": "",
    "body": "Cập nhật mức phí SMS biến động số dư Tài khoản thanh toán: 15.000 đồng/tháng cho 20 SMS đầu tiên "
            "và 700 đồng/SMS từ tin thứ 21.",
}


def test_the_fee_notice_is_shaped_like_money_but_is_a_notice():
    assert is_transaction_shaped_notification(FEE_NOTICE)
    assert is_non_transaction_notice(FEE_NOTICE)


@pytest.mark.parametrize("title", [
    "Ưu đãi hoàn tiền 50.000đ cho bạn", "Khuyến mãi tháng 12", "Điều chỉnh biểu phí từ 01/01",
    "Bảo trì hệ thống đêm nay", "Cập nhật điều khoản sử dụng",
])
def test_other_announcements_are_notices(title):
    assert is_non_transaction_notice({"bank_hint": "auto", "title": title, "body": "Giảm 50.000đ"})


@pytest.mark.parametrize("payload", [
    # A movement's title opens with a signed amount, whatever else it says.
    {"bank_hint": "auto", "title": "+ VND 10,000 khuyến mãi", "body": "Account: 1903...1111"},
    {"bank_hint": "auto", "title": "Techcombank", "body": "Số dư tài khoản đã thay đổi: -50.000 VND"},
    # The memo is the payer's: a notice phrase there never hides a transfer.
    {"bank_hint": "auto", "title": "OCB", "subtitle": "08/12 15:14 Tài khoản: 1234",
     "body": "Số tiền: +50.000 VND. Nội dung: khuyến mãi ưu đãi điều chỉnh phí"},
    {"bank_hint": "auto", "title": "", "body": "+50.000 VND"},
])
def test_movements_are_not_notices(payload):
    assert not is_non_transaction_notice(payload)


def test_a_bank_shaped_push_is_never_a_notice_even_with_a_notice_title():
    # TCB's fingerprint (title "+ VND ..." and "Account:" first) wins: the title phrase cannot demote it.
    payload = {"bank_hint": "auto", "title": "+ VND 10,000 ưu đãi", "body": "Account: 1903...1111\nVND 10,000"}
    assert not is_non_transaction_notice(payload)


@pytest.mark.asyncio
async def test_process_notification_skips_the_notice_without_an_alert():
    result = await noti_process.process_notification(dict(FEE_NOTICE), "2026-12-15T17:23:05+07:00")
    assert (result.status, result.http_status) == ("skipped_non_tx", 200)


@pytest.mark.asyncio
async def test_an_unreadable_money_push_still_alerts():
    payload = {"bank_hint": "auto", "title": "OCB", "subtitle": "", "body": "Biến động +50.000 VND lúc 10:00"}
    result = await noti_process.process_notification(payload, "2026-12-15T17:23:05+07:00")
    assert result.status == "parse_failed"


@pytest.mark.parametrize("sender,subject,expected", [
    ("no-reply@cake.vn", "[CAKE] Thông báo điều chỉnh phí SMS biến động số dư", False),
    ("no-reply@cake.vn", "[CAKE] Ưu đãi tháng 12 dành riêng cho bạn", False),
    ("no-reply@cake.vn", "[CAKE] Thông báo sao kê thẻ tín dụng", False),
    # Transaction mail stays retryable.
    ("no-reply@cake.vn", "[CAKE] Thông báo giao dịch qua thẻ Cake thành công", True),
    ("no-reply@cake.vn", "[CAKE] Thông báo thanh toán dư nợ Thẻ tín dụng Cake", True),
])
def test_email_notices_are_acknowledged_and_transactions_stay_retryable(sender, subject, expected):
    assert is_transaction_shaped_bank_email(sender, subject, "Số tiền: 50.000 VND") is expected


def test_a_memo_in_the_body_cannot_turn_a_transaction_mail_into_a_notice():
    body = "Giao dịch: Thanh toán thẻ\nNội dung: ưu đãi khuyến mãi điều chỉnh phí"
    assert is_transaction_shaped_bank_email("no-reply@cake.vn", "[CAKE] Thông báo giao dịch qua thẻ", body)

@pytest.mark.parametrize("hint", ["tcb", "ocb", "tpb", "auto", "", "some_future_bank"])
@pytest.mark.asyncio
async def test_a_notice_is_skipped_whatever_the_bank_hint(hint):
    payload = {**FEE_NOTICE, "bank_hint": hint}
    result = await noti_process.process_notification(payload, "2026-12-15T17:23:05+07:00")
    assert (result.status, result.http_status) == ("skipped_non_tx", 200)


@pytest.mark.parametrize("hint", ["tcb", "ocb", "tpb", "auto", "some_future_bank"])
@pytest.mark.parametrize("title", ["+ VND 10,000 khuyến mãi", "- 50.000đ ưu đãi", "+10.000 VND bảo trì"])
def test_a_signed_title_is_never_a_notice_for_any_bank(hint, title):
    assert not is_non_transaction_notice({"bank_hint": hint, "title": title, "body": "Giảm 50.000đ"})
