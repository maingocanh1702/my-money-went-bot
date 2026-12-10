# iPhone (iOS 27 trở lên): thu mẫu noti bằng Shortcut thử

Mục đích: trong tuần thu mẫu, một automation của app Phím tắt (Shortcuts) chạy mỗi khi app ngân hàng
bạn chọn có noti, và gửi noti đó về `POST /webhook/notification` để thành một dòng thô trong tab
`Noti Inbox`. Đây là Shortcut **dựng tay để thử**; bản có link chia sẻ cho từng ngân hàng là việc của
Phase 2. Chỉ có tác dụng từ iOS 27, máy cũ hơn tiếp tục dùng email. Hướng dẫn không giả định đời iPhone
nào; chỗ nào mình chưa kiểm chứng được sẽ ghi **"cần kiểm tra trên máy"**.

Từ Phase 1, cùng Shortcut này cũng là đường ghi giao dịch: khi server ở chế độ `process`, noti đúng khuôn
Techcombank thành một giao dịch thật trong sổ (xem [README](README.md)). Phần dựng Shortcut dưới đây không đổi, chỉ có
**bước định dạng ngày (4a) giờ là bước nên làm**.

Những gì đã có nguồn (bài review iOS 27 của MacStories): trigger mới **Thông báo (Notification)**
chạy shortcut "khi bạn nhận được thông báo từ một app cụ thể"; bộ lọc theo tiêu đề, phụ đề hoặc nội
dung là tuỳ chọn; có biến Notification riêng để dùng nội dung (body), tính chất khẩn thời gian và ngày
giờ của noti; shortcut chia sẻ kèm automation thì người nhận phải bật công tắc chính ở đầu shortcut
mới chạy. Bài đó **không** nói: cách chọn app, danh sách đầy đủ thuộc tính của biến Notification,
việc có chạy khi máy khoá không, việc có hỏi xác nhận trước khi chạy không, Import Question. Đó là
phần bạn quan sát bên dưới.

Cần có trước: endpoint đã deploy và `NOTI_SECRET` đã đặt trên Railway (xem [README](README.md)), đã thử
bằng `curl` thấy `200` (`accepted` ở chế độ `process`, `captured` ở chế độ `capture`: câu trả lời không nói trạng thái
thật, xem README).

## 1. Chuẩn bị

- iPhone chạy iOS 27 trở lên, có app Phím tắt.
- **Thông báo của app ngân hàng phải đang bật** trong Cài đặt. Nếu tắt, nhiều khả năng trigger không
  chạy; thử cả trường hợp này và ghi vào findings.
- Có sẵn URL `https://<railway-domain>/webhook/notification` và token `NOTI_SECRET`.
- Làm một shortcut cho mỗi ngân hàng, **hoặc** một shortcut có trigger là app của mọi ngân hàng đã có parser (Techcombank,
  OCB, TPBank) với `bank_hint` = `auto`: bot tự nhận ra ngân hàng từ noti (xem "Một Shortcut cho mọi ngân hàng" trong
  [README](README.md)). Ví dụ một shortcut dùng chung (URL server và token đã được thay bằng chữ giữ chỗ):

  <img src="../screenshots/noti-ios-shortcut-all-banks.png" width="320" alt="Automation Shortcut iOS 27: trigger là noti từ Techcombank, OCB OMNI hoặc TPBank Mobile, POST JSON với bank_hint auto tới /webhook/notification" />
- **Mỗi tài khoản ngân hàng chỉ một thiết bị chuyển tiếp noti.** Nếu cùng tài khoản đó bạn cũng cài macro Android (hoặc
  một iPhone khác), tắt một trong hai: hai thiết bị cùng chuyển tiếp một noti tiền vào có thể ghi hai giao dịch (xem
  [README](README.md)).

## 2. Dựng automation

1. Phím tắt → **Tự động hoá** → `+` → mục **Ứng dụng** → **Thông báo** (vị trí và tên có thể khác:
   cần kiểm tra trên máy).
2. Chọn **app ngân hàng** của shortcut này. **Không đặt bộ lọc** tiêu đề / phụ đề / nội dung: bản beta
   đầu của iOS 27 từng lỗi bộ lọc, và server đã lọc giao dịch. Chỉ chọn app ngân hàng, đừng chọn app
   khác: chỉ noti ngân hàng bạn chọn được phép rời khỏi máy.
3. Chọn chạy **ngay, không hỏi** (tuỳ chọn kiểu "Chạy ngay"; tên và việc có tuỳ chọn này trong iOS 27
   cần kiểm tra trên máy). Nếu chỉ có chế độ hỏi trước khi chạy, ghi vào findings vì nó chặn cách làm.
4. Thêm các action, theo thứ tự:

   **a. Định dạng ngày (Format Date): định dạng ngày giờ của noti theo ISO 8601. Đừng bỏ bước này: `posted_at` là BẮT
   BUỘC ở chế độ process.** Noti Techcombank không in giờ trong chữ, và mã định danh của giao dịch cần một giờ từ điện
   thoại: noti có `posted_at` để trống, bỏ khoá, hoặc **thiếu ngày hoặc thiếu giờ** (ví dụ chỉ có `2026-12-04`) thành
   `parse_failed` (bot không ghi gì và báo bạn). Nếu action Định dạng ngày có tuỳ chọn kiểu "bao gồm giờ" / "Include
   Time" cho kiểu ISO 8601, **phải bật nó**: tắt đi thì kết quả chỉ có ngày (tên tuỳ chọn **cần kiểm tra trên máy**).

   Lấy **ngày giờ** của biến **Notification** (tên thuộc tính cần kiểm tra trên máy) làm đầu vào của action
   **Định dạng ngày (Format Date)**, rồi chọn kiểu ngày:

   - **ISO 8601** (bật phần giờ nếu có tuỳ chọn đó), nếu action có kiểu này; hoặc
   - **Tuỳ chỉnh (Custom)** với định dạng `yyyy-MM-dd'T'HH:mm:ssZZZZZ`, hoặc cách gần nhất mà action Định dạng ngày
     cho phép (tên các tuỳ chọn và ký tự định dạng **cần kiểm tra trên máy**).

   Kết quả đúng có dạng `2026-12-04T17:26:09+07:00` (có giây, có múi giờ; cần kiểm tra trên máy rằng kết quả có múi
   giờ). Không có múi giờ (`2026-12-04T17:26:09`) cũng được: server coi là giờ Việt Nam. Ở bước b, dùng **kết quả của
   action này** (ngày đã định dạng) cho khoá `posted_at`, đừng dùng thẳng ngày của Notification: khi đó Shortcut gửi
   ngày theo kiểu của máy.

   > **Shortcut đã cài từ trước vẫn chạy.** Nếu Shortcut của bạn đang gửi `posted_at` theo kiểu của máy (ví dụ
   > `Dec 4, 2026 at 5:26 PM`, không có múi giờ, chỉ tới phút), server vẫn đọc được: coi là giờ Việt Nam, chính xác tới
   > phút. Không cần cài lại ngay, nhưng nên thêm bước này: có giây và có múi giờ thì giờ giao dịch và việc ghép với
   > email chính xác hơn. Nếu máy đặt ngôn ngữ khác tiếng Anh nên ngày giờ không đọc được nhưng vẫn có ngày và giờ
   > (ví dụ `4 thg 12, 2026 17:26`), server vẫn ghi giao dịch, theo giờ nó nhận noti (lệch vài giây, note
   > `date_from_received_at`). Còn **bỏ khoá `posted_at` hoặc để trống thì noti thành `parse_failed`**.

   **b. Từ điển (Dictionary)** với các khoá sau (kiểu văn bản):

   | Khoá | Giá trị |
   | --- | --- |
   | `platform` | `ios` |
   | `bank_hint` | `tcb`, `ocb`, `tpb` (gõ cố định theo app của shortcut), hoặc `auto` nếu một shortcut cho nhiều ngân hàng |
   | `title` | Tiêu đề của biến **Notification** |
   | `subtitle` | Phụ đề của biến **Notification** (bỏ qua nếu không có) |
   | `body` | Nội dung (body / message) của biến **Notification** |
   | `posted_at` | **Bắt buộc.** Kết quả của bước a: ngày giờ của noti, đã định dạng ISO 8601 |
   | `device_id` | Tên cố định tuỳ ý, ví dụ `iphone-1` |
   | `client_version` | `shortcut-test` |

   Tên thuộc tính của biến Notification (tiêu đề, phụ đề, nội dung, ngày giờ, app) **cần kiểm tra
   trên máy**: bấm vào biến để xem danh sách. Ghi lại danh sách đó vào findings.

   **c. Lấy nội dung của URL (Get Contents of URL)**:
   - URL: `https://<railway-domain>/webhook/notification`
   - Phương thức: `POST`
   - Header: `Authorization` = `Bearer <NOTI_SECRET>`
   - Nội dung yêu cầu: **JSON**, dùng các khoá của từ điển ở bước b (cách điền cụ thể cần kiểm tra
     trên máy: có thể thêm từng khoá hoặc truyền cả từ điển).

   Token nằm ngay trong shortcut: ai có file shortcut là có token. Đừng chia sẻ shortcut thử này và đừng
   chụp màn hình có token.

5. (Khuyến nghị) **Chặn OTP ngay trên máy**: trước action gửi, thêm điều kiện **Nếu** **tiêu đề hoặc
   nội dung** **chứa** một trong các cụm, có dấu và không dấu: `OTP`, `mã xác thực`, `ma xac thuc`, `mã xác nhận`, `mã xác minh`, `mã kích hoạt`, `mã bảo mật`, `mã đăng nhập`, `mật khẩu`, `mật mã`, `nhập mã`, `verification`, `passcode`, `password` thì **dừng shortcut**. Tên action và
   điều kiện cần kiểm tra trên máy. **Danh sách này chỉ là một phần**: bộ lọc đầy đủ là bộ lọc
   trên **server**, nó bỏ nội dung noti và không lưu chữ nào (chỉ để lại một dòng giờ / ngân hàng, status
   `dropped_otp`), nhưng noti đó **đã rời máy**. Nếu một app ngân hàng gửi OTP qua
   noti và bạn muốn OTP không bao giờ rời máy, đừng bật automation cho app đó.
6. Lần chạy đầu iOS sẽ hỏi có cho phép kết nối tới domain Railway của bạn không: chọn **Luôn cho phép**.
   Nếu không, các lần sau automation sẽ tự chạy mà không gửi được.

## 3. Chạy thử

1. Chờ một noti thật từ app ngân hàng (hoặc làm một giao dịch nhỏ).
2. Vài giây sau, tab `Noti Inbox` có dòng mới với `platform = ios` và đúng `bank_hint`. Cột `status` là trạng thái
   cuối khi server ở chế độ `process` (noti Techcombank thật: `recorded`, kèm một giao dịch trong sổ; không phải giao
   dịch: `skipped_non_tx`; xem bảng trong [README](README.md)), hoặc `captured` khi server ở chế độ `capture`. Cột
   `posted_at` giữ nguyên chữ Shortcut gửi: dạng `2026-12-04T17:26:09+07:00` là đúng; dạng `Dec 4, 2026 at 5:26 PM` nghĩa
   là Shortcut chưa định dạng ngày theo bước 4a.
3. Không thấy dòng? Mở shortcut, chạy tay action "Lấy nội dung của URL" để xem phản hồi, và đối chiếu bảng
   mã trong [README](README.md). Mã `401` là sai token, `503 noti_disabled` là chưa đặt `NOTI_SECRET` hoặc nó ngắn hơn 32 ký tự.

Giới hạn đã biết của Shortcuts: **không có hàng đợi**. Mất mạng đúng lúc noti đến thì noti đó mất (bản
chính thức ở Phase 2 sẽ thử lại tối đa 3 lần). Vì vậy kênh email vẫn bật song song.

## 4. Checklist cần quan sát → ghi vào `prompts/noti-ingestion/notes/phase0-findings.md`

Ba câu hỏi quyết định thiết kế Phase 2 (cần trả lời cho từng câu):

- [ ] **Automation có chạy khi máy đang khoá không?** Cách thử: khoá máy, đợi một noti ngân hàng
      (hoặc làm giao dịch nhỏ), rồi kiểm tra `Noti Inbox`. Thử thêm lúc máy ở **Chế độ tập trung** và lúc
      máy mất mạng rồi có lại.
- [ ] **Import Question có còn dùng được khi chia sẻ shortcut kèm automation không?** Cách thử: trong
      cài đặt của shortcut thêm Import Question cho chỗ điền token (tên và vị trí cần kiểm tra trên
      máy), chia sẻ bằng link iCloud, rồi nhập lại link đó trên một máy hoặc tài khoản khác (hoặc xoá
      shortcut và nhập lại). Ghi: có hỏi token không, token dán vào có xuất hiện trong header không,
      automation có tự bật hay phải bật công tắc chính. Nếu không dùng được, phương án dự phòng là lần
      chạy đầu hỏi token rồi lưu lại.
      **Đừng chia sẻ bản có token thật.** Link iCloud ai có cũng mở được, và bản chia sẻ mang theo token
      (trong ô header, hoặc làm câu trả lời mặc định của Import Question). Trước khi chia sẻ, thay token
      bằng một chuỗi giả như `dummy-token` (bản giả vẫn đủ để xem Import Question có hỏi lại không);
      thử xong thì xoá link chia sẻ. Nếu đã lỡ chia sẻ bản có token thật, đổi `NOTI_SECRET` trên
      Railway rồi cập nhật lại điện thoại.
- [x] **Một shortcut có nhiều trigger app thì có biết app nào vừa bắn noti không?** Không cần biết nữa:
      một trigger Thông báo nhận được nhiều app (Techcombank, OCB OMNI, TPBank Mobile trong ảnh ở mục 1),
      shortcut gửi `bank_hint` = `auto` và bot tự nhận ra ngân hàng từ chính nội dung noti.

Các mục còn lại (giống phần Android):

- [ ] **Số mẫu mỗi ngân hàng**, theo loại: tiền vào, tiền ra, thanh toán thẻ, huỷ giao dịch thẻ,
      không phải giao dịch (mục tiêu: 20 noti giao dịch mỗi bank).
- [ ] **Push của từng bank có hiện số tiền không**, theo từng loại giao dịch. Bank nào không hiện thì
      ở lại kênh email.
- [ ] Danh sách **thuộc tính của biến Notification** bạn thấy được.
- [ ] Tắt thông báo của app ngân hàng thì automation có còn chạy không.
- [ ] Một noti có làm automation chạy **hai lần** không (dòng trùng trong `Noti Inbox`).
- [ ] **Độ trễ** từ lúc noti hiện tới lúc có dòng trong sheet.
- [ ] Phiên bản iOS bạn dùng (hành vi của tính năng này còn thay đổi theo bản iOS).
- [ ] **Số lần `outcome=dropped_otp` trong log Railway** so với số giao dịch thật. Server bỏ mọi noti nhắc tới
      OTP / mã xác thực / mã xác nhận; nếu push thường ngày của một bank cũng có những từ đó (ví dụ "mã xác
      nhận" in cả trên noti giao dịch), bank đó sẽ không có mẫu nào dù mọi request đều trả `200`. Thấy vậy
      thì ghi cụm từ vào findings.
- [ ] Có noti OTP nào **lọt lên server** không (không được có dòng nào chứa OTP).
