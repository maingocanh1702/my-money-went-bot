"""Hand-written Vietnamese strings (module-level labels the extractor skips)."""

EXTRA: dict[str, str] = {
    "ctx.refuse.not_found": "⚠️ Không tìm thấy giao dịch này.",
    "ctx.refuse.two_leg": (
        "⚠️ Chuyển khoản / trả thẻ có ledger 2 vế — không huỷ ở đây. "
        "Ghi một giao dịch ngược lại thay vì huỷ."
    ),
    "ctx.refuse.too_old": (
        "⚠️ Giao dịch quá {days} ngày — kỳ sao kê đó "
        "nhiều khả năng đã chốt, huỷ bây giờ sẽ ghi đè kỳ bạn đã đối soát."
    ),
    "ctx.refuse.income": (
        "⚠️ Đây là giao dịch tiền vào — huỷ ở đây sẽ TRỪ tiền chứ không hoàn. "
        "Ghi một giao dịch ngược lại thay vì huỷ."
    ),
    "ctx.refuse.bad_date": "⚠️ Ngày giao dịch không đọc được — sửa cột Date trong sheet trước.",
    "ctx.refuse.not_cancelled": "⚠️ Giao dịch này đang bình thường, không có gì để khôi phục.",
    "report.period.w": "Tuần",
    "report.period.m": "Tháng",
    "report.period.q": "Quý",
    "report.period.y": "Năm",
    "cashback.setup.rate": "💰 Rate hoàn tiền mặc định? (VD: `0.05` = 5%, `0.20` = 20%)",
    "cashback.setup.cap": "📊 Cap mỗi MCC/kỳ? (VD: `200000` = 200kđ)",
    "cashback.setup.gate": "🚧 Cổng kích hoạt (chi tiêu tối thiểu/kỳ để được hoàn)?\nGõ `0` nếu không có.",
    "cashback.setup.period": "📆 Kỳ tính cap:\n`1` = Statement cycle (kỳ sao kê)\n`2` = Calendar month (tháng dương lịch)",
    "cashback.setup.mcc": (
        "➕ Thêm MCC rule. Gõ theo format:\n"
        "`<mcc_code> <tên> [rate] [daily_limit]`\n\n"
        "VD: `5411 Siêu_thị 0.02 1`\n"
        "VD: `5262 TMDT` (rate kế thừa, không giới hạn)\n\n"
        "Gõ `done` khi xong."
    ),
}
