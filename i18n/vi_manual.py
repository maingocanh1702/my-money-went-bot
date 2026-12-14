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
    "xfer.picker_retired": "🔁 {label} (tự nhận diện): {amount}. Không cần chọn mục.",
    "xfer.auto_paired": "🔁 *{label}* (tự nhận diện)\n{amount}: {from_name} → {to_name}\n_Không tính vào thu nhập hay chi tiêu. Sai? Bấm Hoàn tác._",
    "email.alert.unparsed": "⚠️ Có email ngân hàng ({bank}) trông giống giao dịch nhưng bot chưa đọc được định dạng. Bot đã ngừng thử lại và lưu vào tab \"{tab}\" (dòng {row}). Email gốc vẫn còn trong Gmail. Cần thêm parser cho định dạng này.",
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
    'main.tg_cmd_pending.dropped': '⚠️ Tối đa {n} giao dịch cũ hơn không còn nằm trong /pending. Chúng vẫn chưa được phân loại (Confirmed = FALSE) trong tab Transactions: lọc cột đó trong sheet, hoặc dùng /recat <số dòng>.\n\n',
    # Overspend recap without the reply invitation: sent where a flow is open,
    # so the reply would not reach the excuse handler (FT-017, MSG-8).
    'reports.daily_recap.over': '🌙 *Kết thúc ngày — {v}*\n\nDaily spending: *{v2}* ({pct}% of limit)\nVượt *{v3}* so với cap ngày.',
    'reports.daily_recap.over_zalo': 'Kết thúc ngày — {v}\n\nDaily spending: {v2} ({pct}% of limit)\nVượt {v3} so với cap ngày.',
}
