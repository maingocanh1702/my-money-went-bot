# Shortcut mẫu có Import Question (thử nghiệm)

**Trạng thái: chưa công bố.** Tài liệu này mô tả cách dựng một Shortcut mẫu để người khác nhập bằng link và chỉ phải
trả lời hai câu hỏi (địa chỉ server, secret), thay vì tự dựng từng action như Bước 8 trong [README](../../README.md).
Chưa có link nào. Ba điểm bên dưới chưa kiểm chứng trên điện thoại thật; chỗ nào chưa kiểm chứng đều ghi
**"cần kiểm tra trên máy"**.

## Mẫu gồm gì

Một Shortcut duy nhất, giống Shortcut đang chạy thật:

- Trigger **Khi tôi nhận được thông báo từ** các app ngân hàng đã có parser (Techcombank, OCB, TPBank), `bank_hint = auto`:
  bot tự nhận ra ngân hàng từ noti, nên một mẫu dùng được cho mọi ngân hàng đã hỗ trợ. Người nhập bỏ khỏi trigger
  những app họ không dùng (cần kiểm tra trên máy: trigger nhiều app có đi kèm khi nhập không).
- (Nên có) bước **Định dạng ngày** ISO 8601 có giờ cho `posted_at`, và bước dừng khi tiêu đề/nội dung chứa OTP.
- **Lấy nội dung của URL**: `POST` tới `https://<domain>/webhook/notification`, header `Authorization = Bearer <secret>`,
  JSON gồm `platform` (`ios`), `bank_hint`, `device_id`, `client_version` (`ios-shortcut-1`), `title`, `subtitle`,
  `body`, `posted_at`.

Chỉ **hai giá trị** do người nhập tự điền: URL và giá trị header Authorization. Mọi thứ khác là cố định trong mẫu.

## Cách dựng (làm trên iPhone của người duy trì repo)

1. Bắt đầu từ Shortcut đang chạy tốt theo Bước 8.
2. Thay giá trị thật bằng giá trị giả: URL `https://your-app.up.railway.app/webhook/notification`, header
   `Bearer YOUR_SECRET`. **Không bao giờ để secret thật trong bản mẫu.**
3. Mở cài đặt của Shortcut (nút ⓘ) → **Câu hỏi khi nhập (Import Questions)** → thêm câu hỏi cho:
   - ô URL của action "Lấy nội dung của URL";
   - ô giá trị của header `Authorization`.

   Câu hỏi nên ghi ví dụ định dạng, vì **Import Question thay cả ô**, không thay một đoạn trong ô. Ví dụ:
   "Địa chỉ webhook của bot, dạng `https://your-app.up.railway.app/webhook/notification`" và "Gõ `Bearer ` rồi
   tới `NOTI_SECRET` của bạn". (Việc nó thay cả ô hay chỉ một phần: **cần kiểm tra trên máy**.)
4. Chia sẻ bằng link iCloud, rồi chạy bảng kiểm tra bên dưới. **Xoá link chia sẻ** sau khi thử xong.
5. Chỉ khi bảng kiểm tra đạt mới đưa link mẫu cuối cùng vào README.

## Bảng kiểm tra trên máy (nhập bằng một iPhone hoặc tài khoản khác)

- [ ] Khi nhập, iOS có hỏi đủ hai câu hỏi không, và giá trị người nhập gõ có vào đúng ô không?
- [ ] Trigger "khi nhận thông báo từ Techcombank" có đi kèm khi nhập không? Theo bài review iOS 27 của MacStories,
      Shortcut chia sẻ kèm trigger thì người nhận phải **bật công tắc chính** ở đầu Shortcut mới chạy: kiểm tra
      điều đó và ghi lại người nhập phải làm gì.
- [ ] Automation có chạy khi máy khoá không? (Cùng câu hỏi với bước thử Shortcut tự dựng.)
- [ ] Sau khi nhập và bật, một noti thật có tạo dòng trong `Noti Inbox` với `platform = ios` không?
- [ ] Bản đã nhập có còn chứa secret của người nhập (đúng, vì nó nằm trong header). Xác nhận không có chỗ nào khác
      trong Shortcut giữ secret của **người duy trì**.

Nếu một mục không đạt, ghi lại vào đây và chọn phương án dự phòng: chia sẻ Shortcut mẫu **không có** trigger và để
người dùng tự tạo Automation gọi nó. Khi đó phải kiểm tra thêm Shortcut mẫu có nhận được nội dung noti từ
Automation không (cần kiểm tra trên máy).

## Giới hạn

- Một mẫu `bank_hint = auto` dùng chung cho mọi ngân hàng, nhưng mỗi ngân hàng vẫn phải có parser và dấu nhận diện
  trong `handlers/noti_parser.py` (hiện có Techcombank, OCB, TPBank). Thêm ngân hàng mới vào trigger mà chưa có parser
  thì noti của nó lên server mà không được ghi.
- Ai nhập mẫu thì secret của họ nằm trong Shortcut của họ. Nhắc họ đừng chia sẻ tiếp (xem cảnh báo ở Bước 8).
