# Shortcut: ghi log để biết giao dịch nào bị rớt

Shortcut không có try/catch. Khi action **Get Contents of URL** lỗi (ví dụ "The network connection was
lost"), cả Shortcut dừng và nội dung noti mất theo. Cách đơn giản nhất để không mất dấu: **ghi một dòng
`pending` vào file trước khi gửi, và một dòng `ok` sau khi gửi xong**. Dòng `pending` không có `ok` đi
kèm chính là giao dịch bị rớt, kèm nội dung gốc để gửi lại.

## 1. Thêm vào Shortcut hiện có

Giữ nguyên các action cũ. Chỉ thêm 2 action **Append to File** (Shortcuts → "Add to File"/"Append to
File"), cùng một file, ví dụ `Shortcuts/noti-log.csv` trong iCloud Drive (bật *Create if it doesn't exist*).

1. **Trước** action Get Contents of URL, ngay sau action **Format Date** (ISO 8601):
   `pending|<posted_at đã format>|<bank_hint>|<title>|<body>`
   Dùng đúng biến `posted_at` đã gửi lên server. Server dùng nó để nhận ra một noti đã ghi rồi, nên gửi lại
   không tạo giao dịch trùng.
2. **Sau** action Get Contents of URL (chỉ chạy được khi gửi không lỗi):
   `ok|<posted_at đã format>`

Mỗi dòng cuối kết thúc bằng xuống dòng. Dấu `|` trong nội dung noti hiếm gặp; nếu có, dòng đó vẫn đọc
được bằng mắt.

> Lưu ý quyền riêng tư: file chứa nội dung noti ngân hàng (số tiền, số dư, tên người). Để trong iCloud Drive
> cá nhân, không chia sẻ, và đừng dán file vào chat hay repo.

## 2. Tìm giao dịch bị rớt

Mở `noti-log.csv`. Với mỗi dòng `pending`, tìm dòng `ok` có cùng `posted_at`. Dòng không có `ok` là bị rớt.

## 3. Gửi lại

- **Thủ công:** chạy lại Shortcut với nội dung dòng đó, hoặc gửi bằng curl theo Bước C của README
  (cùng `posted_at`, `bank_hint`, `title`, `body`).
- **Dedup:** nếu noti đó thực ra đã tới server (chỉ phản hồi bị mất), server nhận ra bằng `posted_at` và
  nội dung nên không ghi trùng. Thử một lần với `NOTI_MODE=capture` hoặc một khoản nhỏ trước khi gửi lại hàng loạt.
- Sau khi gửi lại, chạy `python scripts/noti_reconcile.py --bank tcb` để đối chiếu với sao kê.

## 4. Giới hạn

- Chỉ ghi được những lần Shortcut **đã chạy**. Nếu automation không kích hoạt (điện thoại tắt, Shortcut bị
  tắt) thì không có dòng nào. Trường hợp đó cần heartbeat phía server (chưa làm) hoặc đối chiếu sao kê.
- File chỉ lớn dần. Mỗi tháng đổi tên hoặc xoá các dòng đã có `ok`.
