# Android: thu mẫu noti bằng MacroDroid

Mục đích: trong tuần thu mẫu, đẩy noti của **app ngân hàng bạn chọn** về `POST /webhook/notification`
để mỗi noti thành một dòng thô trong tab `Noti Inbox`. Chưa cần app riêng: MacroDroid là app tự động
hoá có sẵn trên Google Play, đủ để làm việc này. Hướng dẫn không giả định hãng hay đời máy; tên menu
của Android và của từng hãng có thể khác, chỗ nào mình chưa kiểm chứng được sẽ ghi
**"cần kiểm tra trên máy"**.

Cần có trước: endpoint đã deploy và `NOTI_SECRET` đã đặt trên Railway (xem [README](README.md)), đã thử
bằng `curl` thấy `200` (`accepted` ở chế độ `process`, `captured` ở chế độ `capture`: câu trả lời không nói trạng thái
thật, xem README).

## 1. Chuẩn bị

1. Cài MacroDroid, mở lần đầu và cấp các quyền nó xin.
2. **Quyền truy cập thông báo** (Notification access) cho MacroDroid: đây là quyền cho phép app đọc
   noti của app khác. Mở trong Cài đặt hệ thống, thường ở mục thông báo hoặc quyền đặc biệt; vị trí
   chính xác tuỳ máy (cần kiểm tra trên máy). Nếu app báo không bật được vì app cài ngoài CH Play,
   vào thông tin ứng dụng của MacroDroid và bật "Cho phép cài đặt bị hạn chế" nếu có (cần kiểm tra trên máy).
3. **Chống bị hệ thống tắt ngầm**: tắt tối ưu pin cho MacroDroid và bật tự khởi chạy nếu máy có tuỳ
   chọn đó. Tên và vị trí tuỳ hãng (cần kiểm tra trên máy). Macro im lặng sau vài giờ là lỗi hay gặp
   nhất; nếu gặp, ghi vào findings.
4. **Mỗi tài khoản ngân hàng chỉ một thiết bị chuyển tiếp noti.** Nếu cùng tài khoản đó bạn cũng cài Shortcut iPhone
   (hoặc một điện thoại Android khác), tắt một trong hai: hai thiết bị cùng chuyển tiếp một noti tiền vào có thể ghi hai
   giao dịch (xem [README](README.md)).
5. Lấy **package name** của app ngân hàng (ví dụ app Techcombank, OCB OMNI, TPBank Mobile):
   - Mở trang app trên Google Play bằng trình duyệt; phần sau `id=` trong URL là package name
     (dạng `vn.com.xxx.yyy`).
   - Hoặc dùng cách khác tuỳ máy (cần kiểm tra trên máy). Package name cũng cần ghi vào findings.

## 2. Tạo macro: một macro cho mọi ngân hàng, hoặc mỗi ngân hàng một macro

Bot đã đọc được noti của **Techcombank (`tcb`), OCB (`ocb`) và TPBank (`tpb`)**. Có hai cách:

- **Một macro cho mọi ngân hàng** (giống Shortcut iPhone dùng chung): trigger chọn app của cả ba ngân hàng,
  `bank_hint` = `auto`, và bot tự nhận ra ngân hàng từ chính nội dung noti (xem "Một Shortcut cho mọi ngân
  hàng" trong [README](README.md)). Vì một macro phục vụ nhiều app, đừng gõ cố định `app_id` thành package
  của một app; để `"app_id":""` (trường này không bắt buộc).
- **Mỗi ngân hàng một macro**, `bank_hint` gõ cố định (`tcb`, `ocb` hoặc `tpb`) và `app_id` là package name
  của app đó. Cách này cho fixture tự phân theo ngân hàng và `_apps.json` (danh sách package name đã thấy, để
  bạn kiểm tra tay khi lập whitelist Android: ai có token cũng gửi được `app_id` bất kỳ, nên đừng dùng nó làm
  whitelist) tự có.

Dùng một cách thôi: bật cả macro dùng chung lẫn macro riêng cho cùng một app thì mỗi noti bị gửi hai lần.

**Chưa trỏ macro nào vào app Cake.** Parser noti của Cake chưa đọc gì cho tới khi có mẫu thật, nên noti Cake
có số tiền sẽ thành `parse_failed`; giao dịch Cake vẫn đi đường email.

### Trigger: nhận thông báo

- Loại trigger: **Thông báo → Nhận thông báo** (Notification Received).
- Chọn ứng dụng: **chỉ các app ngân hàng** của macro này (một app, hoặc cả ba app nếu dùng macro chung). Không
  chọn "tất cả ứng dụng": chỉ noti ngân hàng bạn chọn được phép rời khỏi điện thoại.
- Không đặt bộ lọc nội dung để bắt đủ mọi loại noti của app (cả không phải giao dịch, để biết bank
  đó gửi những gì).
- Nếu trigger có ô **loại trừ văn bản** (kiểu "Text Excludes", tên cần kiểm tra trên máy), thêm các
  cụm, có dấu và không dấu: `OTP`, `mã xác thực`, `ma xac thuc`, `mã xác nhận`, `mã xác minh`, `mã kích hoạt`, `mã bảo mật`, `mã đăng nhập`, `mật khẩu`, `mật mã`, `nhập mã`, `verification`, `passcode`, `password`. Kiểm tra bộ lọc đó xét cả **tiêu đề** lẫn nội dung (cần kiểm tra
  trên máy). **Danh sách này chỉ là một phần**: ở Phase 0 bộ lọc đầy đủ là bộ lọc trên **server**
  (`handlers/noti_payload.py`), nó bỏ noti và không lưu, nhưng noti đó **đã rời máy** tới server. Nếu một
  app ngân hàng gửi OTP qua noti và bạn muốn OTP không bao giờ rời máy, đừng bật macro cho app đó.
- Bỏ qua noti đang chạy liên tục (ongoing) nếu trigger có tuỳ chọn đó (cần kiểm tra trên máy).

### Action: HTTP Request

- Loại action: **HTTP Request** (mục Web / Kết nối, cần kiểm tra trên máy). Token nằm trong action này:
  **đừng xuất, chia sẻ hay chụp màn hình macro**.
- URL: `https://<railway-domain>/webhook/notification`
- Phương thức: `POST`
- Loại nội dung (content type): `application/json`
- Header (cặp khoá / giá trị): `Authorization` = `Bearer <NOTI_SECRET>`
- Nội dung (content body), ví dụ cho macro dùng chung (với macro riêng của một ngân hàng, đổi `auto` thành
  `tcb` / `ocb` / `tpb` và điền package name vào `app_id`):

```json
{"platform":"android","bank_hint":"auto","app_id":"","title":"{not_title}","subtitle":"","body":"{notification}","posted_at":"<NĂM>-<THÁNG>-<NGÀY>T<GIỜ>:<PHÚT>:<GIÂY>+07:00","notif_key":"{not_id}","device_id":"macrodroid-1","client_version":"macrodroid"}
```

- Nếu action có tuỳ chọn chặn các action tiếp theo cho tới khi request xong, chỉ cần bật khi bạn muốn
  dùng kết quả. Để xem mã trả về, lưu mã phản hồi vào một biến số nguyên rồi ghi ra nhật ký (cả hai
  tuỳ chọn đều cần kiểm tra trên máy).

### Biến (magic text) của MacroDroid

MacroDroid viết biến trong dấu ngoặc nhọn và cho chèn bằng nút chọn biến (nút `...` hoặc `+` cạnh ô
nhập). Danh sách biến hiện ra **tuỳ loại trigger**, nên với trigger "Nhận thông báo" hãy mở nút đó
trong chính ô nội dung để thấy tên đúng trên bản MacroDroid của bạn.

Các tên dưới đây lấy từ trang "Magic text" của wiki MacroDroid qua kết quả tìm kiếm (mình không mở
được trang gốc khi viết nên **chưa kiểm chứng tên và nội dung từng biến: cần kiểm tra trên máy**):

| Biến | Ý nghĩa theo wiki | Dùng cho trường |
| --- | --- | --- |
| `{not_title}` | Tiêu đề noti | `title` |
| `{notification}` | Nội dung chính của noti | `body` |
| `{not_text_big}` | Nội dung mở rộng ("big text") | thử thay cho `body` nếu `{notification}` bị cụt |
| `{not_text_lines}` | Các dòng nội dung (noti dạng danh sách) | thử nếu `body` thiếu dòng |
| `{not_ticker}` | Dòng ticker cũ, không phải app nào cũng có | không dùng |
| `{not_id}` | ID của noti | `notif_key` (chỉ để quan sát: một giao dịch có sinh nhiều noti với ID khác nhau không?) |

Chưa xác nhận được biến cho package name của app. Vì vậy `app_id` được **gõ cố định** trong macro.

**`posted_at` là BẮT BUỘC khi server ở chế độ process.** Noti Techcombank không in giờ trong chữ, và mã định danh của
giao dịch cần một giờ từ điện thoại: noti có `posted_at` để trống (`"posted_at":""`), bỏ khoá, hoặc thiếu ngày hoặc thiếu giờ
(cần ít nhất 8 chữ số và một giờ dạng `14:05` hay `14h05`) thành `parse_failed` (bot không ghi gì và báo bạn). Trong mẫu trên, `<NĂM>`, `<THÁNG>`, `<NGÀY>`, `<GIỜ>`,
`<PHÚT>`, `<GIÂY>` là các biến ngày giờ của MacroDroid (giờ lúc macro chạy, lệch vài giây so với lúc noti hiện): ghép
chúng thành chuỗi ISO 8601 như `2026-11-03T14:05:09+07:00` (không có múi giờ thì server coi là giờ Việt Nam). Tên các
biến ngày giờ và việc chúng có số 0 đứng đầu hay không **cần kiểm tra trên máy**; mỗi phần phải đủ hai chữ số
(`09`, không phải `9`), nếu không server không đọc được. Server vẫn ghi một `posted_at` có ngày và giờ mà nó không đọc
được, nhưng theo giờ server nhận (note `date_from_received_at`). Nếu bạn không tạo được chuỗi ngày giờ nào có ít nhất 8
chữ số và một giờ dạng `hh:mm` thì macro này chỉ dùng được ở chế độ `capture` (thu mẫu): ở chế độ capture để trống vẫn được, và
`noti_timing_report.py` dùng `received_at` khi `posted_at` trống. Dãy từ 8 chữ số liền trở lên (ví dụ epoch tính bằng mili
giây) bị che khi lưu như mọi trường, nên đừng gửi epoch.

**Cảnh báo: `posted_at` của mẫu này là giờ macro CHẠY, không phải giờ noti được đăng.** Nếu app ngân hàng đăng lại hoặc cập
nhật cùng một noti thì trigger bắn thêm một lần, macro gửi lại với một `posted_at` khác, và bot không nhận ra đó là cùng một
noti: **một noti tiền vào có thể bị ghi hai lần** (noti tiền ra có mã tham chiếu của ngân hàng thì không bị). Vì vậy: mỗi
tài khoản chỉ **một** thiết bị chuyển tiếp, và tránh trigger bắn lại khi noti được cập nhật (bật tuỳ chọn bỏ qua noti đang
chạy liên tục ở phần Trigger nếu có, cần kiểm tra trên máy). App Android của Phase 3 gửi giờ đăng của chính noti
(`postTime`), nên không gặp chuyện này; macro MacroDroid chỉ nên dùng để thu mẫu và thử.

### Cẩn thận: dấu `"`, `\` và xuống dòng trong nội dung noti

Biến được chèn nguyên văn vào chuỗi JSON. Server chấp nhận xuống dòng và tab nằm thẳng trong chuỗi
(không cần escape), nhưng noti có chứa `"` sẽ làm JSON hỏng và server trả `400 invalid JSON`: noti đó
**không vào** `Noti Inbox` (thiết bị không đọc lại được noti cũ). Dấu `\` thì hoặc làm JSON hỏng (`400`),
hoặc **âm thầm đổi nội dung lưu**: `\n` thành xuống dòng, `\u0022` thành dấu `"`, nên một nội dung như
`C:\new` được lưu khác với noti thật. Người chuyển tiền tự viết nội dung chuyển khoản, nên một nội dung có dạng `","body":"..."` có thể
đóng chuỗi sớm và chèn khoá của riêng nó. Server từ chối khi một khoá xuất hiện **hai lần** (trả `400`),
mà mẫu ở trên đã liệt kê **đủ mọi khoá mà server biết** (kể cả `subtitle` để trống), nên
một khoá của server bị chèn thêm cũng thành khoá trùng và bị từ chối bằng `400`. Khi sửa mẫu, **giữ đủ các
khoá**. Chỉ khoá của server mới được bảo vệ như vậy: một khoá lạ (ví dụ `"zz":"..."`) thì server nhận và bỏ
qua, và **phần nội dung đứng sau nó bị cắt khỏi bản lưu** mà vẫn trả `200`. Thấy một dòng có nội dung cụt
hơn noti thật (mất số dư, mất nội dung chuyển khoản) thì đó là dấu hiệu này. Các dòng do
MacroDroid ghi **chỉ để thu mẫu**: không dùng làm đầu vào cho parser mà chưa đọc lại, và luôn đọc tay từng fixture. Mình chưa kiểm chứng được MacroDroid có sẵn cách escape trong action HTTP Request hay không
(cần kiểm tra trên máy; có thể dùng action xử lý chuỗi để thay `"` và xuống dòng trước khi gửi).
Với việc thu mẫu thì chấp nhận được một số noti rơi rụng, nhưng hãy ghi lại **bao nhiêu lần gặp 400**
(mã phản hồi có trong nhật ký macro) vào findings.

## 3. Chạy thử

1. Bật macro. Chờ một noti thật từ app ngân hàng, hoặc làm một giao dịch nhỏ.
2. Trong vòng vài giây, tab `Noti Inbox` có dòng mới với `platform = android`, đúng `bank_hint` (`auto` với
   macro dùng chung) và `app_id`. Cột `status` là `captured` khi server ở chế độ `capture` (kèm note `capture_mode`), hoặc trạng thái cuối khi
   server ở chế độ `process` (noti thật của Techcombank, OCB hoặc TPBank: `recorded`, kèm một giao dịch trong sổ; xem bảng trong
   [README](README.md)).
3. Không thấy dòng? Mở nhật ký của MacroDroid xem macro có chạy không, mã phản hồi bao nhiêu
   (`401` sai token, `400` JSON hỏng, `503` chưa đặt `NOTI_SECRET` hoặc nó ngắn hơn 32 ký tự), rồi đối
   chiếu bảng mã trong [README](README.md).

## 4. Checklist cần quan sát → ghi vào `prompts/noti-ingestion/notes/phase0-findings.md`

- [ ] **Số mẫu mỗi ngân hàng**, theo loại: tiền vào, tiền ra, thanh toán thẻ, huỷ giao dịch thẻ,
      không phải giao dịch (mục tiêu: 20 noti giao dịch mỗi bank).
- [ ] **Push của từng bank có hiện số tiền không**, theo từng loại giao dịch. Bank nào không hiện thì
      ở lại kênh email.
- [ ] **Package name** của từng app ngân hàng.
- [ ] Biến nào chứa **đủ nội dung** nhất: `{notification}`, `{not_text_big}` hay `{not_text_lines}`.
- [ ] Một giao dịch có sinh **nhiều noti** hoặc noti bị cập nhật (nhiều dòng trùng) không.
- [ ] **`notif_key` (`{not_id}`)**: cùng một giao dịch có sinh nhiều noti với ID khác nhau không, hay một
      noti được cập nhật nhiều lần với cùng ID? (Phase 1 cần biết để thiết kế chống ghi trùng.)
- [ ] **Độ trễ**: từ lúc noti hiện tới lúc có dòng trong sheet.
- [ ] Macro có **bị hệ thống tắt ngầm** không (im lặng sau bao lâu), và bạn đã bật cài đặt chống tắt nào.
- [ ] Số lần gặp lỗi `400` (JSON hỏng), `429`, `503`.
- [ ] **Số lần `outcome=dropped_otp` trong log Railway** so với số giao dịch thật. Server bỏ mọi noti nhắc tới
      OTP / mã xác thực / mã xác nhận; nếu push thường ngày của một bank cũng có những từ đó (ví dụ "mã xác
      nhận" in cả trên noti giao dịch), bank đó sẽ không có mẫu nào dù mọi request đều trả `200`. Thấy vậy
      thì ghi cụm từ vào findings.
- [ ] Có noti OTP nào **lọt lên server** không (kiểm tra tab: không được có dòng nào chứa OTP). Nếu
      có, ghi lại cụm từ để bổ sung bộ lọc.
- [ ] Máy / phiên bản Android bạn dùng (để Phase 3 biết thử trên máy nào).
