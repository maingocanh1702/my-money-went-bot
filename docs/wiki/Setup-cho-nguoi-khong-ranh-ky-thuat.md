# Setup cho người không rành kỹ thuật

Trang này là bản tiếng Việt của flow setup khuyến nghị. Nếu bạn không quen server Linux, hãy dùng Railway để khỏi phải tự cài nginx, systemd, hay SSL.

> **Telegram hay Zalo?** Telegram là bắt buộc — thiếu ba biến của nó thì bot không khởi động được. Zalo là kênh **thêm vào bên cạnh** Telegram, không thay thế được. Trang này hướng dẫn Telegram; xong rồi thì thêm Zalo theo [Zalo Setup](Zalo-Setup).

## Bạn cần chuẩn bị

- Tài khoản Telegram **hoặc** Zalo (trang này hướng dẫn Telegram; Zalo xem [Zalo Setup](Zalo-Setup))
- Tài khoản Google
- Một đường để giao dịch về bot, dùng một hoặc nhiều đường:
  - tài khoản SePay đã kết nối ngân hàng (ngân hàng Việt Nam; gói Free 50 giao dịch/tháng);
  - iPhone iOS 27 có app ngân hàng (hiện hỗ trợ Techcombank, OCB, TPBank) cho đường noti đẩy miễn phí, không cần SePay;
  - email báo giao dịch của ngân hàng trong Gmail, cho thẻ.
- Tài khoản Railway
- Khoảng 30 đến 45 phút

## Hiểu nhanh các từ kỹ thuật

| Từ | Hiểu đơn giản là |
|---|---|
| Env vars | Các ô cấu hình trong Railway. Bạn dán giá trị vào đó, không cần sửa code. |
| Webhook | Một đường link để Telegram, SePay hoặc Shortcut trên điện thoại gửi thông báo vào bot. |
| Service account | Một email robot của Google để bot ghi vào Sheet của bạn. |
| Secret | Chuỗi ngẫu nhiên giống mật khẩu, dùng để chặn request lạ. |

## Flow setup

1. Tạo bot Telegram bằng BotFather và lưu `BOT_TOKEN`.
2. Lấy `CHAT_ID` của bạn bằng userinfobot.
3. Tạo Google Sheet mới và copy `SHEET_ID`.
4. Tạo Google service account, tải `credentials.json`, rồi share Sheet cho email robot trong file đó với quyền Editor.
5. Deploy repo lên Railway.
6. Thêm đủ các biến Railway.
7. Đặt SePay webhook URL thành Railway URL kết thúc bằng `/webhook`. Không dùng SePay: thêm `NOTI_SECRET` (tối thiểu 32 ký tự) trên Railway và cài Shortcut iOS 27 ([hướng dẫn](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/capture-ios27-shortcut.md)); một Shortcut dùng chung cho mọi ngân hàng đã hỗ trợ với `bank_hint` = `auto`.
8. Đặt Telegram webhook bằng `TELEGRAM_WEBHOOK_SECRET`.
9. Gửi `/today` cho bot.
10. Thử một giao dịch nhỏ và phân loại giao dịch đầu tiên.

## Copy gì, dán vào đâu

| Giá trị | Lấy ở đâu | Dán vào đâu |
|---|---|---|
| `BOT_TOKEN` | Telegram BotFather | Railway variable `BOT_TOKEN` |
| `CHAT_ID` | Telegram userinfobot | Railway variable `CHAT_ID` |
| `SHEET_ID` | URL Google Sheet | Railway variable `SHEET_ID` |
| `GOOGLE_CREDS_JSON` | Nội dung file `credentials.json` | Railway variable `GOOGLE_CREDS_JSON` |
| `SEPAY_SECRET` | Một chuỗi ngẫu nhiên dài | Railway variable `SEPAY_SECRET` và SePay API Key |
| `TELEGRAM_WEBHOOK_SECRET` | Một chuỗi ngẫu nhiên dài khác | Railway variable `TELEGRAM_WEBHOOK_SECRET` và Telegram `setWebhook` |
| `EMAIL_SECRET` | Một chuỗi ngẫu nhiên dài khác | Railway variable `EMAIL_SECRET` và script property `WEBHOOK_SECRET` của Apps Script (Project Settings → Script properties) |
| `CRON_SECRET` | Một chuỗi ngẫu nhiên dài khác | Railway variable `CRON_SECRET` |
| `NOTI_SECRET` (không bắt buộc) | Một chuỗi ngẫu nhiên khác, tối thiểu 32 ký tự (`openssl rand -hex 32`) | Railway variable `NOTI_SECRET` và header `Authorization` trong Shortcut iOS |

## Vì sao cần nhiều biến

Bot có 3 nhóm cấu hình:

| Nhóm | Biến | Lý do |
|---|---|---|
| Định danh | `BOT_TOKEN`, `CHAT_ID`, `SHEET_ID` | Cho app biết dùng bot nào, nói chuyện với ai, ghi vào Sheet nào. |
| Quyền Google | `GOOGLE_CREDS_JSON` | Cho app quyền ghi vào Google Sheet trên Railway. |
| Bảo mật | `SEPAY_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `EMAIL_SECRET`, `CRON_SECRET` | Chặn webhook ngân hàng giả, Telegram update giả, email ngân hàng giả, và trigger cron trái phép. |

**Cả 8 biến đều bắt buộc.** Bot xử lý tiền qua webhook công khai, nên thiếu một biến là nó không khởi động, thay vì chạy với endpoint không xác thực. Cứ set `EMAIL_SECRET` kể cả khi bạn không dùng luồng email, và `SEPAY_SECRET` kể cả khi không dùng SePay. Riêng `NOTI_SECRET` không bắt buộc: thiếu nó thì chỉ endpoint noti đẩy bị tắt.

Zalo là kênh **bổ sung** bên cạnh Telegram, không phải thay thế — xem [Zalo Setup](Zalo-Setup) để lấy các biến `ZALO_*`.

## Đặt Telegram webhook không cần terminal

Sau khi Railway có domain dạng:

```text
https://your-app.up.railway.app
```

Bạn có thể mở URL này trong browser, sau khi thay placeholder:

```text
https://api.telegram.org/bot<BOT_TOKEN>/setWebhook?url=https://your-app.up.railway.app/webhook&secret_token=<TELEGRAM_WEBHOOK_SECRET>&drop_pending_updates=true
```

Nếu thành công, Telegram sẽ trả về JSON có `"ok": true`.

## Checklist trước khi deploy

- [ ] Đã tạo Telegram bot.
- [ ] Đã lưu `BOT_TOKEN`.
- [ ] Đã lấy `CHAT_ID`.
- [ ] Đã tạo Google Sheet.
- [ ] Đã copy `SHEET_ID`.
- [ ] Đã bật Google Sheets API.
- [ ] Đã bật Google Drive API.
- [ ] Đã tạo service account.
- [ ] Đã tải `credentials.json`.
- [ ] Đã share Google Sheet cho `client_email` trong `credentials.json` với quyền Editor.
- [ ] Đã tạo Railway project.
- [ ] Đã thêm đủ 8 biến Railway: `BOT_TOKEN`, `CHAT_ID`, `SHEET_ID`, `GOOGLE_CREDS_JSON`, `SEPAY_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `EMAIL_SECRET`, `CRON_SECRET`.
- [ ] Đã tắt SePay native Google Sheets integration.

## Checklist thành công

- [ ] Railway domain mở được và hiện `{"status":"ok","bot":"Financial Tracking Bot"}`.
- [ ] Bot Telegram trả lời `/today`.
- [ ] SePay webhook URL kết thúc bằng `/webhook` (nếu dùng SePay).
- [ ] Đường noti đẩy (nếu dùng): một noti ngân hàng tạo dòng mới trong tab `Noti Inbox` với status `recorded`.
- [ ] Giao dịch nhỏ đầu tiên hiện trong Telegram.
- [ ] Google Sheet tự tạo các tab.
- [ ] Giao dịch xuất hiện trong Sheet.

Nếu bị kẹt, xem [Troubleshooting](Troubleshooting). Hướng dẫn Shortcut iOS 27: [docs/noti/capture-ios27-shortcut.md](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/capture-ios27-shortcut.md).
