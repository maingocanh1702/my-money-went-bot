# Đọc noti ngân hàng — hướng dẫn cho chủ bot

Tính năng: ngoài SePay và email, bot còn ghi giao dịch từ **noti đẩy (push) của app
ngân hàng ngay trên điện thoại**. Tài liệu này dành cho chủ bot (self-host, một người một bot).

## Trạng thái hiện tại: Phase 1 — noti thành giao dịch (process)

Sau khi PR Phase 1 được merge và Railway deploy xong, endpoint `POST /webhook/notification` chạy ở
chế độ **process** (mặc định). Bot xử lý mỗi noti như sau:

| Process **làm** | Process **không làm** |
| --- | --- |
| Nhận noti từ điện thoại (Shortcut trên iPhone iOS 27, MacroDroid trên Android); kiểm tra token, kích thước, kiểu dữ liệu; loại bỏ ký tự điều khiển | Không đoán: noti trông như giao dịch mà bot không đọc được thì **không** ghi giao dịch nào, dòng ở lại `Noti Inbox` với status `parse_failed` và bạn được báo |
| Bỏ noti có OTP / mã xác thực: không lưu chữ nào, chỉ để lại một dòng ghi giờ, ngân hàng, app (status `dropped_otp`) | Không đọc noti Cake: chưa có mẫu noti Cake, **Cake vẫn đi qua email** |
| Ghi **một dòng** vào tab `Noti Inbox` trước khi làm bất cứ việc gì khác, đã che mọi dãy từ 8 chữ số trở lên (số tài khoản đầy đủ) chỉ còn 4 số cuối | Không ghi nội dung noti vào log, không đụng tới cách chạy của SePay và email (chỉ thêm họ `noti` vào bước chống trùng) |
| Đọc noti Techcombank (`tcb`) rồi ghi thành giao dịch **cùng đường với email và SePay**: cùng sổ, cùng tài khoản, cùng tin nhắn Telegram / Zalo | Không ghi giao dịch khi `NOTI_MODE=capture` (xem bên dưới) |
| Không ghi trùng: noti, email và SePay của **cùng một giao dịch** chỉ cho ra một dòng; bản đến sau được ghi vào tab `Excluded Events` (lý do `cross_source_duplicate`). Bản noti gửi muộn (điện thoại mất mạng) vẫn được ghi | |
| Ghi kết quả vào cột `status` của dòng `Noti Inbox`, và báo bạn khi cần (xem "Cảnh báo bạn sẽ nhận") | |

**Muốn merge mà chưa bật xử lý:** đặt `NOTI_MODE=capture` trên Railway **trước khi merge**. Endpoint
vẫn nhận và lưu noti như Phase 0, bot không ghi giao dịch nào. Muốn bật thì đổi thành `process` (hoặc xoá
biến) rồi để Railway redeploy. Cũng là cách **quay lại** nếu có sự cố (xem "Tuần chạy song song").

### Cột `status` và `note` của `Noti Inbox`

Dòng của một noti mới bắt đầu bằng `captured`, rồi chuyển sang trạng thái cuối khi xử lý xong (noti bị bỏ vì OTP
được ghi thẳng là `dropped_otp`). `note` (cột M) chỉ chứa lý do hoặc tên lớp lỗi, **không bao giờ có chữ của noti**.

| `status` | Nghĩa | `note` | Việc cần làm |
| --- | --- | --- | --- |
| `captured` | Vừa nhận. Chế độ `capture` thì đây là trạng thái cuối. Ở chế độ process, dòng mới là `captured` trong lúc đang xử lý, rồi `status` và `note` cuối ghi đè lên, nên chỉ một lần xử lý **bị ngắt giữa chừng** mới còn `captured` sau hơn 10 phút | Ba kiểu, phân biệt bằng note. `processing`: chế độ process đang xử lý, hoặc lần xử lý đó **bị ngắt giữa chừng**. `capture_mode`: lưu khi server ở chế độ `capture`, cố ý không ghi giao dịch. **Trống**: một mẫu của Phase 0, noti thật của tuần thu mẫu | `processing` còn lại sau hơn 10 phút: chạy `noti_reprocess.py` (xem "Công cụ"). `capture_mode` và note trống: không cần làm gì (`--include-capture` / `--include-unmarked` nếu muốn ghi chúng: đọc kỹ phần "Công cụ" trước) |
| `recorded` | Đã ghi thành giao dịch | `date_from_received_at`: giờ trong `posted_at` không đọc được (nhưng vẫn có ngày và giờ) hoặc không tin được (muộn hơn giờ nhận hơn 10 phút), nên giao dịch được ghi theo giờ server nhận | — |
| `duplicate` | Bản trùng, không ghi thêm dòng | `cross_source`: trùng với bản email / SePay đã ghi (cùng số tiền, chiều, loại tiền, lệch dưới 180 giây), có dòng trong `Excluded Events`. `same_ref`: cùng mã giao dịch đã xử lý rồi (điện thoại gửi lại) | — |
| `excluded` | Hợp lệ nhưng cố ý không ghi, có dòng trong `Excluded Events` | Lý do: `older_than_max_age` (noti tới bot muộn hơn `NOTI_TX_MAX_AGE_MINUTES` kể từ giờ giao dịch: tuổi tính từ lúc bot **nhận** noti, nên chạy lại một dòng cũ không làm nó "quá cũ"), `before_ingestion_start` (trước `INGESTION_START_AT`) | Nếu đó là giao dịch thật bị loại nhầm (ví dụ `INGESTION_START_AT` đặt sai) thì ghi tay: `noti_reprocess.py` không chạy lại dòng đã có trạng thái cuối |
| `cancellation` | Noti huỷ giao dịch thẻ: đã chuyển sang luồng huỷ giao dịch, không thêm dòng giao dịch | — | — |
| `skipped_non_tx` | Không phải giao dịch (khuyến mãi, đăng nhập...) | — | — |
| `parse_failed` | Trông như giao dịch (có số tiền) nhưng bot không ghi: **không ghi gì**. Thường gặp: sai khuôn Techcombank, hoặc `posted_at` để trống / không có giờ (xem "Giờ của noti") | `pipeline_skipped`: bot đọc được nhưng luồng giao dịch từ chối ghi. `credit_daily_cap`: ngày đó đã ghi 30 khoản chi của thẻ tín dụng, từ noti thứ 31 dòng ở lại chờ (chặn một noti giả làm cashback tính lại quá nhiều) | Bạn nhận cảnh báo. Sửa nguyên nhân (gửi mẫu để sửa parser, thêm `posted_at` vào Shortcut / macro) rồi chạy `noti_reprocess.py`. **Dòng nào còn trong `Noti Inbox` (tối đa `NOTI_INBOX_RETENTION_DAYS` = 30 ngày) đều khôi phục được**: tuổi giao dịch tính từ lúc bot nhận noti (`received_at`), không tính từ lúc chạy lại; `INGESTION_START_AT` vẫn áp dụng. `credit_daily_cap`: chạy lại vào ngày hôm sau |
| `error` | Lỗi khi xử lý (thường là Google Sheets vượt hạn mức đọc); bot trả `503` để điện thoại gửi lại (gửi lại an toàn, không ghi trùng) | Tên lớp lỗi (ví dụ `APIError`), hoặc `unknown_outcome` | **Bot tự thử lại** sau 2, 7, 22 và 52 phút (xem "Bot tự thử lại noti lỗi"); Shortcut iPhone không tự gửi lại. Còn `error` sau đó (bạn nhận cảnh báo) thì chạy `noti_reprocess.py`: khôi phục được như dòng `parse_failed` (tuổi giao dịch tính từ lúc nhận noti, không từ lúc chạy lại) |
| `dropped_otp` | Noti nhắc OTP / mã xác thực: nội dung bị bỏ, chỉ giữ giờ, ngân hàng, app | `tx_shaped`: chữ đã bỏ cũng trông như một giao dịch | Thấy `tx_shaped` (bạn cũng nhận cảnh báo): mở app ngân hàng xem có giao dịch thật không. Email vẫn là kênh dự phòng |

**Câu trả lời của endpoint không nói trạng thái thật.** Ở chế độ process, mọi kết quả không lỗi (đã ghi, trùng, bị loại,
không phải giao dịch, không đọc được...) đều trả `200 {"ok": true, "status": "accepted"}`; chế độ `capture` trả `captured`,
noti bị bỏ vì OTP trả `dropped_otp`. Trạng thái thật chỉ nằm ở cột `status` của dòng `Noti Inbox` và trong log Railway,
để người có token không dò được giao dịch nào có thật trong sổ của bạn.

### Techcombank được đọc như thế nào

Noti Techcombank có số tiền ở **title** kèm dấu chỉ chiều: `+ VND 10,000` (tiền vào), `- VND 10,000` (tiền
ra). Body: dòng 1 `Account: <số tài khoản>`, dòng 2 `Balance: VND ...`, phần còn lại là nội dung chuyển khoản.
Noti không có giờ giao dịch trong chữ, nên giờ giao dịch lấy từ `posted_at`, và **`posted_at` là bắt buộc** (xem
"Giờ của noti"). Đúng khuôn này thì ghi, **khác khuôn thì `parse_failed`**: nội dung chuyển khoản do người gửi tiền tự viết
nên bot không bao giờ tìm số tài khoản, số dư hay số tiền trong đó. Tài khoản được nhận ra bằng **4 số cuối** của
số trong noti (tài khoản đã gắn qua email vẫn khớp, không phải gắn lại).

### OCB (`ocb`) và TPBank (`tpb`) được đọc như thế nào

Đặt `bank_hint` = `ocb` hoặc `tpb` trong Shortcut / macro của app ngân hàng tương ứng, hoặc `auto` cho một Shortcut
dùng chung (xem "Một Shortcut cho mọi ngân hàng" bên dưới). **Mỗi tài khoản chỉ nên
có một thiết bị gửi noti** (hai điện thoại cùng gửi sẽ cho hai dòng `Noti Inbox`; cả hai cùng khoá nên bị loại trùng,
nhưng đừng dựa vào đó).

Cả hai đọc **theo dòng cố định**, không tìm kiếm trong nội dung chuyển khoản (do người gửi tự viết). Khác khuôn thì
`parse_failed`, không đoán. Giờ giao dịch lấy từ chữ ngân hàng in, không phụ thuộc đồng hồ điện thoại.

| | OCB | TPBank |
| --- | --- | --- |
| Dòng 1 | `D/M H:MM` (không có năm: năm lấy từ giờ nhận, qua năm mới tự lùi) | `(TPBank): DD/MM/YY;HH:MM` |
| Tài khoản | `Tài khoản: <số>` | `TK: xxxx…<số>` |
| Số tiền | `Số tiền: +2,000 VND` (dấu `+`/`-` quyết định chiều) | `PS:+2.000VND` |
| Số dư | `Số dư: …` | `SD:` và `SD KHA DUNG:` |
| Nội dung | `Nội dung: …` (có thể nhiều dòng) | `ND: …` (có thể nhiều dòng) |
| Mã giao dịch | không có: khoá lấy từ tài khoản + chiều + số tiền + số dư + giờ + nội dung | `SO GD:` ở **dòng cuối**, cộng thêm tài khoản, chiều, số tiền và giờ vào khoá |

- Mẫu thật mới có **tiền vào**; dạng tiền ra (dấu `-`) được giả định giống hệt. Giao dịch tiền ra đầu tiên của mỗi
  ngân hàng nên được xem lại trong sổ.
- Lần đầu mỗi tài khoản gửi noti, bot hỏi gắn tài khoản như thường lệ (`noti_ocb:****<4 số cuối>`,
  `noti_tpb:****<4 số cuối>`). Tài khoản TPBank đã nhận qua SePay dùng khoá `sepay:<số đầy đủ>` nên cần gắn một lần.
- TPBank vừa có SePay vừa có noti: hai nguồn của cùng một giao dịch được loại trùng như TCB (cùng số tiền, chiều,
  trong ±180 giây).

### Một Shortcut cho mọi ngân hàng (`bank_hint` = `auto`)

<img src="../screenshots/noti-ios-shortcut-all-banks.png" width="320" alt="Automation Shortcut iOS 27: trigger là noti từ Techcombank, OCB OMNI hoặc TPBank Mobile, POST JSON với bank_hint auto tới /webhook/notification; URL server và NOTI_SECRET đã được thay bằng chữ giữ chỗ" />

Thay vì mỗi ngân hàng một Shortcut, có thể làm **một** automation có trigger là app của mọi ngân hàng bạn dùng, và đặt
`bank_hint` = `auto` (để trống cũng được). Bot tự nhận ra ngân hàng từ chính noti:

| Ngân hàng | Bot nhận ra nhờ |
| --- | --- |
| Techcombank (`tcb`) | title dạng `+ VND …` / `- VND …` **và** dòng đầu body là `Account: …` |
| OCB (`ocb`) | dòng đầu `D/M H:MM` ngay sau đó là `Tài khoản:` |
| TPBank (`tpb`) | dòng đầu là `(TPBank): …` |

- Nhận ra **không phải** đọc: noti vẫn đi qua đúng parser của ngân hàng đó, khác khuôn thì vẫn `parse_failed`.
- Bot chỉ nhìn title và dòng đầu, những chỗ **ngân hàng** viết, không bao giờ nhìn nội dung chuyển khoản: người gửi tiền
  không thể viết nội dung để noti bị đọc thành ngân hàng khác.
- Không khớp khuôn nào, hoặc khớp hơn một khuôn: bot **không đoán**. Noti có số tiền thành `parse_failed` và bạn nhận cảnh
  báo (cảnh báo ghi tên ngân hàng bot nhận ra, `?` nếu không nhận ra).
- Cùng một noti gửi với `auto` hay với mã ngân hàng gõ tay cho **cùng một khoá**: chuyển từ Shortcut từng ngân hàng sang
  Shortcut gộp không ghi trùng giao dịch nào. Nhưng đừng để cả hai Shortcut cùng chạy cho một app: mỗi noti sẽ gửi hai lần.
- `bank_hint` gõ tay (ví dụ `tcb`) vẫn thắng: Shortcut cũ không đổi gì.
- **Chỉ thêm vào trigger app của ngân hàng có parser** (hiện là Techcombank, OCB, TPBank). App khác (Vietcombank, MB,
  BIDV, VietinBank, VPBank, VIB…) chưa có parser: noti của chúng lên server mà không ghi được gì, chỉ tốn cảnh báo, và
  nội dung noti (kể cả OTP nếu có) đã rời máy.
- Gửi `title`, `subtitle` và `body` **riêng từng khoá** như bước 4b của [hướng dẫn iPhone](capture-ios27-shortcut.md).
  Gộp title và body thành một khối chữ thì không ngân hàng nào đọc được.

Noti Cake chưa có parser: noti Cake có số tiền sẽ thành `parse_failed` (và bạn nhận cảnh báo), nên **đừng bật
Shortcut / macro cho Cake** cho tới khi có mẫu. Cake vẫn đi qua email.

### Giờ của noti (`posted_at`)

- Nên gửi `posted_at` theo **ISO 8601** (`2026-12-04T17:26:00+07:00`); Shortcut iPhone: xem bước "Định dạng
  ngày" trong [hướng dẫn iPhone](capture-ios27-shortcut.md).
- **`posted_at` là BẮT BUỘC ở chế độ process.** Noti Techcombank không in giờ trong chữ, và mã định danh của giao dịch
  cần một giờ từ điện thoại. Để trống, bỏ khoá, hoặc thiếu ngày hoặc thiếu giờ (cần ít nhất 8 chữ số sau khi che **và** một giờ dạng `17:26` hay
  `17h26`; chỉ có `2026-12-04` hay `04/12/2026` là chưa đủ, và múi giờ như `+07:00` không tính là giờ) thì noti thành
  `parse_failed` và bạn nhận cảnh báo. Nếu cho qua, hai noti giống hệt nhau cách nhau một tuần, hoặc cùng một ngày nếu chỉ có ngày (cùng tiêu đề, nội
  dung và số dư sau giao dịch) sẽ dùng chung một mã, và noti thứ hai biến mất không dấu vết. Shortcut và macro **phải
  gửi** `posted_at` (hướng dẫn iPhone và Android đều có bước này).
- Shortcut đã cài từ trước gửi giờ theo kiểu máy (`Dec 4, 2026 at 5:26 PM`, không có múi giờ) **vẫn chạy**: bot
  đọc là giờ Việt Nam, độ chính xác tới phút. ISO 8601 không có múi giờ cũng được đọc là giờ Việt Nam.
- Một `posted_at` mà bot không đọc được nhưng **vẫn có ngày và giờ** (ví dụ máy đặt ngôn ngữ khác tiếng Anh:
  `4 thg 12, 2026 17:26`) vẫn được ghi, nhưng theo giờ server nhận (lệch vài giây), với note `date_from_received_at`.
  Noti đến muộn thì giao dịch có thể không ghép được với bản email / SePay của nó (cửa sổ 180 giây): cách chữa là gửi ISO
  8601. Cũng vậy khi `posted_at` muộn hơn giờ server nhận hơn 10 phút (đồng hồ máy chạy nhanh).
- Như mọi trường khác, `posted_at` bị che mọi dãy từ 8 chữ số liền trở lên khi lưu. Epoch tính bằng mili giây thành dãy
  số bị che nên coi như không có giờ (`parse_failed`); ISO 8601 có quá 7 chữ số thập phân thì phần thập phân bị che, bot
  không đọc được và ghi theo giờ server. App Android phải gửi ISO 8601 với tối đa 7 chữ số thập phân.

## Thiết lập một lần (trên Railway)

Service của bot trên Railway → Variables:

| Biến | Giá trị |
| --- | --- |
| `NOTI_SECRET` | Chuỗi ngẫu nhiên từ 32 ký tự: `openssl rand -hex 32`. **Bắt buộc** để endpoint mở; để trống **hoặc ngắn hơn 32 ký tự** thì endpoint trả `503 noti_disabled` (bot vẫn chạy bình thường, log khởi động có dòng cảnh báo) |
| `NOTI_MODE` | `process` (mặc định): lưu noti rồi ghi thành giao dịch. `capture`: chỉ lưu dòng thô, không bao giờ ghi giao dịch. Giá trị khác được xử lý như `capture` và log khởi động có dòng cảnh báo. `capture` cũng chặn `noti_reprocess.py` chạy thật (xem "Công cụ"). **Muốn merge mà chưa bật: đặt `capture` trước khi merge** |
| `NOTI_TX_MAX_AGE_MINUTES` | Tuỳ chọn, mặc định bằng `EMAIL_TX_MAX_AGE_MINUTES` (7 ngày = `10080`): noti mà lúc bot nhận đã cách giờ giao dịch hơn mức này (điện thoại gửi quá muộn) không được ghi, chỉ có dòng trong `Excluded Events` (lý do `older_than_max_age`). Tuổi tính tới lúc bot **nhận** noti, nên chạy lại một dòng cũ bằng `noti_reprocess.py` không làm nó quá cũ. `INGESTION_START_AT`, nếu bạn đã đặt, vẫn áp dụng như với email |
| `NOTI_INBOX_RETENTION_DAYS` | Tuỳ chọn, mặc định `30`: dòng `Noti Inbox` cũ hơn số ngày này bị xoá mỗi ngày (xem "Quyền riêng tư") |
| `NOTI_INBOX_MAX_ROWS` | Tuỳ chọn, mặc định `20000`: tab vượt số dòng này thì các dòng **cũ nhất** bị xoá cho tới khi còn 90% mức đó, và bạn nhận một cảnh báo |
| `NOTI_MAX_BODY_CHARS` | Tuỳ chọn, mặc định `2000`: cắt phần nội dung dài hơn |
| `NOTI_RATE_LIMIT_PER_MIN` | Tuỳ chọn, mặc định `5`: số request/phút cho mỗi thiết bị. Cả token còn bị chặn cứng trong code, không tăng được bằng biến này: **10 request/phút** ở chế độ capture; ở chế độ process là **6 noti/phút**, trong đó tối đa **3 noti/phút** có thể vào luồng giao dịch (xem "Vì sao giới hạn thấp như vậy") |

`NOTI_SECRET` là mật khẩu của endpoint. Ai có nó đều ghi được dòng giả vào sổ của bạn, và ở chế độ process một
noti đúng khuôn Techcombank là **một giao dịch thật** trong sổ. Đừng chụp màn hình macro / shortcut có token. Nghi
bị lộ thì đổi giá trị trên Railway rồi cập nhật lại điện thoại.

> **Mỗi tài khoản ngân hàng chỉ nên có MỘT thiết bị chuyển tiếp noti** (một điện thoại, một Shortcut hoặc macro).
> Hai thiết bị cùng chuyển tiếp một noti tiền **vào** có thể ghi **hai giao dịch**: giờ `posted_at` của từng máy nằm
> trong mã định danh của giao dịch (iPhone chỉ chính xác tới phút, Android tới mili giây), nên bot không nhận ra đó là
> cùng một noti, và hai bản noti cùng kênh thì chống trùng không ghép với nhau. Một thiết bị gửi lại cùng một noti
> (điện thoại thử lại, hoặc `noti_reprocess.py` chạy lại dòng đã lưu) thì không sao.

## Kiểm tra endpoint trước khi cài lên điện thoại

Từ máy tính, thay `<railway-domain>`. Nhập token bằng `read` để nó **không nằm trên dòng lệnh** (lệnh gõ vào
được shell lưu nguyên văn trong lịch sử, và file lịch sử hay bị sao lưu):

```bash
read -rs NOTI_SECRET && export NOTI_SECRET      # gõ token, không hiện ra màn hình
curl -i -X POST "https://<railway-domain>/webhook/notification" \
  -H "Authorization: Bearer $NOTI_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"platform":"android","bank_hint":"tcb","title":"Thử nghiệm","body":"Thử nghiệm kết nối","device_id":"curl-test"}'
```

Hoặc dùng script mô phỏng có sẵn trong repo:

```bash
read -rs NOTI_SECRET && export NOTI_SECRET      # nếu chưa nhập ở trên
BOT_URL=https://<railway-domain> \
  .venv/bin/python scripts/sim_webhook.py noti-android --bank tcb --body "Thử nghiệm kết nối"
```

**Đừng thử bằng một noti có số tiền.** Ở chế độ process, nếu đúng khuôn Techcombank nó thành giao dịch thật
trong sổ của bạn, còn sai khuôn thì thành `parse_failed` và bạn nhận một cảnh báo. Noti thử ở trên không có số
tiền nên cho kết quả đúng: `200 {"ok":true,"status":"accepted"}` (chế độ `capture` thì `"status":"captured"`) và một
dòng mới trong tab `Noti Inbox` có status `skipped_non_tx`: câu trả lời không nói trạng thái thật, hãy đọc nó ở cột
`status` của dòng đó. Tab tự tạo ở lần ghi đầu tiên. Trọn luồng ghi giao dịch thì thử bằng một noti thật từ điện thoại
(một giao dịch nhỏ).

| Mã | Nghĩa | Việc cần làm |
| --- | --- | --- |
| `200` `accepted` | Chế độ process đã xử lý xong. **Mọi kết quả không lỗi đều trả `accepted`** (đã ghi, trùng, bị loại, không phải giao dịch, không đọc được...); trạng thái thật nằm ở cột `status` của dòng `Noti Inbox` (bảng ở trên) | — |
| `200` `captured` | Chế độ `capture`: chỉ lưu dòng thô, không ghi giao dịch | — |
| `200` `dropped_otp` | Noti nhắc tới OTP / mã xác thực nên **không lưu chữ nào** (đúng thiết kế); chỉ có một dòng ghi giờ, ngân hàng, app | — |
| `401` | Sai hoặc thiếu token, hoặc không dùng `Authorization: Bearer ...` | Kiểm tra token và header |
| `400` | Không phải JSON hợp lệ, hoặc có một khoá xuất hiện hai lần (hay gặp khi nội dung noti có dấu `"` hoặc xuống dòng mà không được escape) | Xem phần lưu ý trong hướng dẫn MacroDroid |
| `413` | Request lớn hơn 16 KB | — |
| `422` | Thiếu `platform` (`android` / `ios`) hoặc `body`, hoặc sai kiểu dữ liệu; kết quả có tên trường lỗi, log Railway cũng ghi `field=<tên trường>` (chỉ tên, không có giá trị). Có Shortcut gửi thêm một request rỗng: dòng log này cho biết thiếu trường nào | Sửa payload |
| `429` | Gửi quá giới hạn mỗi phút của thiết bị hoặc của cả token, hoặc (chế độ process) quá **6 noti/phút** cho cả token, hoặc quá **3 noti/phút** hoặc **100 noti/ngày** có thể vào luồng giao dịch (trông như giao dịch, hoặc bot đã đọc được). Có header `Retry-After: 60` (quá 100/ngày thì `Retry-After: 3600`) và **không lưu gì** | Thường là macro bị lặp: kiểm tra macro. App Android tự gửi lại khi gặp `429`. Shortcut iPhone thử lại tối đa 3 lần trong một phút (bản chính thức ở Phase 2; Shortcut thử dựng tay không thử lại), nên có thể thất bại cả ba lần: noti đó mất và bản email phủ lại |
| `503` `noti_disabled` | Chưa đặt `NOTI_SECRET` trên Railway, hoặc nó ngắn hơn 32 ký tự | Đặt biến (từ 32 ký tự) rồi để Railway redeploy |
| `503` `retryable processing failure` | Ghi Google Sheet lỗi, hoặc xử lý giao dịch lỗi (dòng có status `error`); client nên gửi lại, gửi lại không ghi trùng | Gửi lại sau; nếu kéo dài, xem log Railway |

### Vì sao giới hạn thấp như vậy

Hạn mức Google Sheets API (khoảng 60 lần đọc và 60 lần ghi mỗi phút cho service account của bot) là **chung** với
SePay, email và Telegram. Nếu hết hạn mức, thư viện sheet chờ 1 + 2 + 4 + 8 giây mỗi lần, và trong thời gian đó cả bot
đứng chờ. Một macro bị lặp hoặc token bị lộ không được phép đẩy bot tới đó. Mỗi noti tốn bao nhiêu thì tuỳ chế độ:

- **Chế độ capture**: một lần đọc và một lần ghi. Nên cả token bị chặn ở 10 noti mỗi phút (một phần sáu hạn mức), còn
  mỗi thiết bị mặc định 5.
- **Chế độ process**: một noti không vào luồng giao dịch (không có số tiền, không đọc được, hoặc trùng) tốn cỡ 3 lần đọc
  và 2 lần ghi; một giao dịch mới tốn cỡ **9 lần đọc và 6 lần ghi** với tài khoản ngân hàng đã gắn, nhiều hơn với tài
  khoản chưa gắn hoặc thẻ tín dụng có cashback (cỡ 12 đến 13 lần đọc): đọc các dòng giao dịch để chống trùng, ghi sổ
  nhận mã để không ghi hai lần, ghi dòng giao dịch, đọc và ghi sổ tài khoản, rồi cập nhật `status` của dòng
  `Noti Inbox`. Vì vậy ngoài hai trần trên còn có
  hai trần **thấp hơn** cho cả token: **6 noti mỗi phút** cho mọi noti được lưu, và **3 noti mỗi phút** cho noti có thể vào
  luồng giao dịch. Vượt mức đó thì trả `429` kèm `Retry-After: 60` và **không lưu gì**: app Android gửi lại khi gặp `429`, còn Shortcut iPhone thử lại tối đa 3 lần trong một phút nên có thể
  thất bại cả ba lần; khi đó noti mất và bản email phủ lại. Noti khuyến mãi và các noti không phải giao dịch khác chỉ tốn
  trần 6 noti/phút của token và trần 5 của thiết bị; nhưng sáu noti bất kỳ trong một phút cũng đẩy một giao dịch sang phút
  sau (`429`), vì vậy một đợt khuyến mãi dồn dập có thể làm chậm một giao dịch thật.
- Trần theo phút vẫn để lọt một token bị lộ đẩy 3 giao dịch giả mỗi phút suốt ngày, nên noti có thể vào luồng giao dịch
  còn bị chặn ở **100 noti mỗi ngày** cho cả token (tính theo ngày giờ Việt Nam; quá mức đó thì `429` kèm
  `Retry-After: 3600`, không lưu gì). Riêng **thẻ tín dụng**: mỗi khoản chi vào thẻ làm động cơ cashback tính lại cả kỳ
  sao kê, nên một noti giả nhắm vào thẻ làm tốn ngày càng nhiều; vì vậy mỗi ngày chỉ **30 khoản chi** vào thẻ tín dụng
  được ghi. Khoản thứ 31 trở đi thành `parse_failed` với note `credit_daily_cap` (bạn nhận cảnh báo), dòng ở lại
  `Noti Inbox` và `noti_reprocess.py` ghi nó vào ngày hôm sau.
- Mọi request có đúng token, kể cả request bị từ chối hay bị bỏ vì OTP, cũng bị đếm vào một giới hạn ngoài 60
  request/phút và trả `429` trước khi đọc nội dung, vì mỗi request vẫn tốn CPU để phân tích (request sai token thì không
  bị đếm). Noti bị bỏ vì OTP không tốn hạn mức capture, nhưng dòng ghi giờ / ngân hàng của chúng bị giới hạn **5 dòng mỗi
  phút cho cả token**: vượt mức đó noti vẫn trả `200` và vẫn báo bạn (nếu trông như giao dịch), chỉ không ghi dòng.

Một người nhận vài noti mỗi giờ nên không bao giờ chạm tới các mức này. Việc ghi dòng `Noti Inbox` chạy ở luồng riêng nên
một lần Google báo quá hạn mức không làm treo bot; luồng giao dịch chạy trực tiếp như với email. Giới hạn đếm trong bộ
nhớ của một tiến trình; Railway đang chạy một tiến trình. Nếu sau này chạy nhiều worker, mức thực tế nhân lên theo số
worker.

## Cảnh báo bạn sẽ nhận

Bot nhắn Telegram (và Zalo, nếu bạn đã bật) trong ba trường hợp. Tin **không bao giờ kèm chữ của noti**, và mỗi
loại bị giới hạn để một macro lặp không làm ngập chat của bạn:

| Cảnh báo | Khi nào | Giới hạn |
| --- | --- | --- |
| `parse_failed` | Noti trông như giao dịch nhưng bot không ghi được. Tin có tên ngân hàng và số dòng trong `Noti Inbox` | Tối đa 1 tin mỗi ngân hàng mỗi giờ |
| OTP trông như giao dịch | Noti bị bỏ vì có chữ OTP nhưng cũng có số tiền (ví dụ người chuyển tiền ghi "OTP" vào nội dung chuyển khoản). Tin có tên ngân hàng và giờ: hãy mở app ngân hàng kiểm tra | Tối đa 1 tin mỗi ngân hàng mỗi giờ |
| `Noti Inbox` bị cắt bớt | Tab vượt `NOTI_INBOX_MAX_ROWS` nên các dòng cũ nhất bị xoá. Tin có số dòng đã xoá | Tối đa 1 tin mỗi ngày |

Tên ngân hàng trong tin chỉ hiện khi là ngân hàng bot biết (`tcb`, `ocb`, `tpb`, `cake`); nhãn khác hiện `?`, vì nhãn do thiết bị tự
đặt. Bộ đếm giới hạn nằm trong bộ nhớ: bot khởi động lại thì đếm lại, nên cảnh báo có thể đến sớm hơn một chút.

## Quyền riêng tư

- Tab `Noti Inbox` chứa **nội dung noti** (số tiền, số dư, tên người chuyển, nội dung chuyển khoản...). Coi như
  dữ liệu nhạy cảm; đừng chia sẻ sheet.
- **Số tài khoản bị che trước khi lưu**: mọi dãy từ 8 chữ số trở lên chỉ còn 4 số cuối (`19031234567888` thành
  `**********7888`) trong **mọi trường chữ** của dòng (`bank_hint`, `app_id`, title, subtitle, body, `posted_at`,
  `notif_key`, `device_id`, `client_version`), không riêng title / subtitle / body: một macro map nhầm biến cũng không
  đưa được số tài khoản vào sheet. Chỉ `platform` (chỉ có hai giá trị) không che. Các dòng lưu từ trước Phase 1 vẫn còn
  số đầy đủ: che chúng bằng `noti_mask_inbox.py` (xem "Công cụ"), nó che cả chín cột chữ (C đến K). Quy tắc áp dụng cả với một dãy số tiền viết liền không dấu phân cách
  từ 8 chữ số trở lên (noti Techcombank luôn có dấu phân cách nên không bị).
- Nội dung noti nằm trong tab `Noti Inbox`. Khi noti được ghi thành giao dịch, nội dung chuyển khoản nằm thêm
  trong dòng giao dịch (cột mô tả), như email và SePay đang làm. Server không giữ bản nào khác và không ghi nội
  dung vào log; log chỉ có nền tảng, tên bank / package, độ dài, kết quả, thời gian xử lý.
- **Tự xoá**: dòng `Noti Inbox` cũ hơn `NOTI_INBOX_RETENTION_DAYS` (mặc định 30 ngày) bị xoá mỗi ngày lúc 02:30
  giờ Việt Nam (19:30 UTC). GitHub Actions gọi `POST /trigger/noti-inbox-maintenance` theo lịch trong
  `.github/workflows/cron.yml` (cần `CRON_SECRET` như các trigger khác), và `/trigger/daily-recap` cũng chạy việc
  này. Log chỉ ghi số dòng đã xoá. Muốn xoá ngay thì chạy trigger tay bằng nút "Run workflow" của workflow đó.
- **Giới hạn số dòng**: mỗi dòng chiếm 13 ô, và Google giới hạn 10 triệu ô cho cả file (chung với tab giao
  dịch), file đầy thì mọi lần ghi lỗi, kể cả ghi giao dịch. Nên `Noti Inbox` không bao giờ vượt `NOTI_INBOX_MAX_ROWS`
  (mặc định 20000 dòng): quá mức đó thì dòng cũ nhất bị xoá trước, noti mới vẫn được ghi, và bạn nhận một cảnh báo
  mỗi ngày (chỉ có số dòng).
- OTP bị chặn ở **hai lớp**: nên chặn ngay trên điện thoại (xem hướng dẫn từng nền tảng; danh sách trên
  máy chỉ là một phần), và server từ chối nốt nếu còn lọt qua: server bỏ nội dung noti và không lưu, nhưng noti đó
  đã tới server. Server dựa vào một danh sách cụm từ (OTP, mã xác thực / xác nhận / xác minh / kích hoạt /
  bảo mật / đăng nhập, mật khẩu, nhập mã, verification code, passcode, password, "do not share"...), có
  dấu hay không dấu, cả chữ toàn chiều rộng hay chèn ký tự ẩn. **Danh sách này không bao giờ đầy đủ**.
- **Noti bị bỏ vì OTP không còn biến mất không dấu vết.** Người chuyển tiền tự viết nội dung chuyển khoản, nên một
  nội dung có chữ "OTP" làm mất một giao dịch thật khi noti là kênh duy nhất của ngân hàng. Từ Phase 1, mỗi noti
  bị bỏ để lại **một dòng chỉ có giờ nhận, nền tảng, ngân hàng và app** (không có title, subtitle, body, giờ đăng,
  mã thiết bị) với status `dropped_otp`; `note` là `tx_shaped` khi chữ bị bỏ cũng có số tiền, kèm cảnh báo. Mỗi tuần
  hãy kiểm tra cả hai chiều: có noti OTP nào lọt vào `Noti Inbox` không, và noti giao dịch thật nào bị bỏ nhầm
  (`noti_reconcile.py` đếm `dropped_otp` theo ngày và ngân hàng, tách riêng `tx_shaped`).
- Chỉ để macro / automation nghe **app ngân hàng bạn chọn**. Đừng bật cho mọi ứng dụng.
- Fixture lấy từ noti thật của bạn chỉ commit vào repo **private** của riêng bạn, không đẩy lên repo public: bộ ẩn
  danh chỉ là heuristic nên có thể sót một cái tên hay số dư. Fixture trong repo này là dữ liệu giả.

## Công cụ cho chủ bot (chạy trên máy bạn)

Ba script chạy từ thư mục gốc của repo trên máy bạn, **chạy thử trước khi chạy thật**, và chỉ in **con số, tên ngân
hàng và ngày**: không bao giờ in chữ của noti, nội dung chuyển khoản, số tài khoản hay mã tham chiếu.
`noti_mask_inbox.py` và `noti_reconcile.py` cần `.env` giống bot (cùng Google Sheet). `noti_reprocess.py` **không cần
`.env`**: nó gọi bot, nên chỉ cần `BOT_URL` và `CRON_SECRET`. Chạy `--help` được cả khi chưa có biến nào.

### Bot tự thử lại noti lỗi

Khi một noti kết thúc `error` (và bot trả `503`), bot **tự xử lý lại** nó trong chính tiến trình của mình, bằng đúng
cơ chế của `noti_reprocess.py`, chỉ cho các dòng `error` (và `captured` bị ngắt giữa chừng) nhận trong 12 giờ qua:

- Đợt thử gồm tối đa 4 lượt, cách nhau 2, 5, 15, 30 phút, mỗi lượt tối đa 5 dòng; dừng ngay khi không còn dòng lỗi.
  Một lần khởi động lại bot cũng chạy một lượt sau 90 giây cho các dòng bị cắt dở. Không có lỗi thì **không tốn
  lượt đọc Google Sheets nào**.
- Không ghi trùng: giao dịch đã ghi (ví dụ điện thoại tự gửi lại) trả `duplicate` / `same_ref`. Giao dịch giữ giờ của
  noti nên vẫn ghép cặp được với vế còn lại của một lần chuyển giữa các tài khoản của bạn.
- Hết đợt mà vẫn còn dòng lỗi: bạn nhận **một cảnh báo mỗi ngày** (chỉ có số lượng) và các dòng vẫn là `error` để
  chạy `noti_reprocess.py`. Dòng `parse_failed` không được thử lại tự động: chờ sửa parser.
- Không áp dụng khi `NOTI_MODE=capture`.

### `noti_reprocess.py` — nhờ bot chạy lại các dòng chưa xong

Dùng sau khi sửa parser (các dòng `parse_failed`) hoặc sau một đợt lỗi (`error`, hoặc `captured` có note `processing`: một
lần xử lý bị ngắt giữa chừng).

**Script không tự ghi gì vào sổ: nó gọi bot** (`POST /trigger/noti-reprocess`, cần `CRON_SECRET` như các trigger khác) và
việc xử lý, ghi sổ diễn ra **bên trong tiến trình của bot**. Lý do: luồng giao dịch chọn dòng để ghi và đánh số theo
**từng tiến trình**. Chạy luồng đó thêm một lần trên máy bạn lúc bot đang ghi một giao dịch thì hai lần ghi có thể rơi
vào cùng một dòng và lần sau đè lần trước: một giao dịch mất hẳn. Chạy trong bot thì không thể va chạm với giao dịch
đến cùng lúc, và dùng đúng cấu hình của Railway (`INGESTION_START_AT`, các cửa sổ tuổi), không phải `.env` của máy bạn.

```bash
export BOT_URL=https://<railway-domain>
read -rs CRON_SECRET && export CRON_SECRET     # gõ CRON_SECRET của bot, không hiện ra màn hình

.venv/bin/python scripts/noti_reprocess.py --dry-run     # LUÔN chạy thử trước: đếm từng loại dòng, không chạy gì
.venv/bin/python scripts/noti_reprocess.py               # chạy thật: chỉ parse_failed, error và processing bị ngắt
.venv/bin/python scripts/noti_reprocess.py --since 2026-12-04T09:30     # chỉ các dòng nhận từ giờ đó (tuỳ chọn)
```

Lần chạy thử in số dòng của từng loại, và các dòng nó **không** chạy:

```text
Dry run: 4 row(s) would be reprocessed; nothing was run or written:
  parse_failed        3
  processing          1   a run cut off before its status update
Left alone, not run:
  5 captured row(s) stored in capture mode: --include-capture runs them.
  12 captured row(s) with no note (Phase 0 samples): real transactions that may already exist through their email or SePay copy. --include-unmarked runs them: look at this dry run first, then do it deliberately.
```

- **Chạy không cờ nào chỉ đụng tới ba loại dòng**: `parse_failed`, `error`, và dòng `captured` có note `processing` (một lần
  xử lý bị ngắt giữa chừng) nhận cách đây **hơn 10 phút** (một dòng `captured` mới hơn có thể đang được xử lý nên không bao
  giờ bị đụng). Không bao giờ chọn `recorded`, `duplicate`, `excluded`, `cancellation`, `skipped_non_tx` hay `dropped_otp`.
  `--since` nhận ngày hoặc giờ ISO (không có múi giờ thì là giờ Việt Nam) và chỉ giữ dòng nhận từ lúc đó.
- **Hai loại dòng `captured` khác bị bỏ qua**, và lần chạy thử đếm từng loại (phần `Left alone, not run`):
  - note `capture_mode` (lưu khi server ở chế độ `capture`, không bao giờ định thành giao dịch): chỉ chạy khi có
    `--include-capture`.
  - note **trống** = mẫu Phase 0, noti thật của tuần thu mẫu (ví dụ các noti Techcombank ngày 2026-12-04): chỉ chạy khi có
    `--include-unmarked`. **Chúng là giao dịch thật và có thể đã được ghi qua email hoặc SePay**: noti chỉ được nhận ra là
    trùng khi bản email / SePay nằm trong 180 giây quanh nó, còn không thì giao dịch bị ghi **lần thứ hai**. Vì vậy chạy
    `--dry-run --include-unmarked` trước để xem có bao nhiêu dòng, đối chiếu với tab giao dịch, rồi mới chạy thật có
    `--include-unmarked`, có chủ ý. Một lần chạy không cờ, kể cả có `--since`, **không bao giờ** ghi lại mẫu Phase 0.
- **Dòng nào còn trong `Noti Inbox` đều khôi phục được** (tối đa `NOTI_INBOX_RETENTION_DAYS` = 30 ngày): tuổi của giao dịch
  tính từ `received_at` của dòng, tức lúc bot nhận noti, không tính từ lúc bạn chạy lại, nên một dòng chạy lại sau vài ngày
  (kể cả sau hơn 7 ngày) không còn kết thúc bằng `excluded` / `older_than_max_age` chỉ vì đã lâu. `INGESTION_START_AT` vẫn
  áp dụng (giao dịch trước mốc đó vẫn bị loại). Giới hạn **30 khoản chi thẻ tín dụng mỗi ngày** cũng áp dụng cho lần chạy
  lại: phần dư ở lại `parse_failed` / `credit_daily_cap` cho ngày hôm sau.
- **Tốc độ**: mỗi giao dịch được khôi phục tốn cỡ 9 đến 13 lần đọc và 6 đến 7 lần ghi Google Sheets, từ hạn mức chung với
  bot, và chạy ngay trên vòng lặp của bot. Nên sau mỗi dòng đã vào luồng giao dịch bot **chờ 20 giây** (cỡ **3 giao dịch mỗi
  phút**, đúng mức bot cho phép với noti đến), còn dòng không vào luồng giao dịch (không đọc được, không phải giao dịch)
  chỉ chờ 1 giây. Một lần gọi **dừng sau khoảng 2 phút** (cỡ 5 giao dịch được khôi phục), rồi script gọi tiếp.
- **Con trỏ**: mỗi lần gọi bot trả lời nó đã dừng ở đâu (`next_since` = `received_at` của dòng cuối đã chạy,
  `next_after_row` = số dòng của nó trong sheet); script gửi lại hai giá trị đó và bot chạy tiếp từ **sau** dòng đó (tối đa
  50 lần gọi một lần chạy). Mỗi dòng được duyệt đúng một lần trong một lần chạy, kể cả khi nhiều dòng nhận trong cùng một
  giây. Dòng vẫn `parse_failed` vì parser chưa đọc được thì ở **lần chạy sau** được chọn lại (con trỏ chỉ có tác dụng trong
  một lần chạy). Nếu retention xoá dòng giữa hai lần gọi, số dòng dịch lên và một lần chạy có thể bỏ sót vài dòng, nhưng
  không bao giờ chạy một dòng hai lần; lần chạy sau nhặt phần còn lại.
- `--limit` (mặc định 20, tối đa 100) chỉ giới hạn số dòng mỗi lần gọi; thời gian (cỡ 2 phút) mới là thứ chặn một lần gọi.
- **Chạy thật bị từ chối khi `NOTI_MODE=capture`** (`HTTP 409`, `capture_mode`; script in `NOTI_MODE on the bot is capture;
  set process first or use --dry-run`): `capture` là công tắc "không bao giờ ghi giao dịch", nên không có đường nào khác để
  ghi. `--dry-run` vẫn trả lời. Muốn chạy lại các dòng sau một đợt `capture`: đặt `NOTI_MODE=process` (hoặc xoá biến), để
  Railway redeploy rồi mới chạy.
- Mỗi dòng đi lại qua đúng luồng của một noti mới, với chữ đã lưu trong `Noti Inbox` và giờ nhận ban đầu, rồi cột
  `status` / `note` được ghi lại. Giao dịch được ghi lại sẽ nhắn Telegram / Zalo như bình thường; không có cảnh báo nào
  khác.
- **Chạy hai lần không đổi gì ở lần hai**, và không bao giờ ghi trùng: nếu dòng đó đã được ghi thành giao dịch từ trước,
  luồng giao dịch tìm thấy mã của nó và không ghi nữa (status thành `duplicate`). Dòng đã `recorded` / `duplicate` không
  được chọn lại.
- Kết quả là số dòng theo status. Mã thoát `0`; `1` khi bot trả lỗi hoặc không gọi được; `2` khi thiếu `BOT_URL` /
  `CRON_SECRET`. Script chỉ in mã lỗi và tên lỗi: `403` là sai `CRON_SECRET`, `409` là bot đang chạy một lần reprocess
  khác (đợi một phút) hoặc đang ở chế độ `capture` (xem trên), `503` là bot không đọc được sheet. Bot chỉ chạy một lần
  reprocess mỗi lúc.
- `--timeout` (mặc định **900 giây** cho một lần gọi; một lần gọi chạy cỡ 2 phút, cộng một lần chờ 20 giây và thời gian của
  một dòng). Hết giờ chờ, script in `No answer within N s: the bot may still be finishing the batch`: bot vẫn làm tiếp lô
  đã nhận, nên **không** có nghĩa là chưa chạy gì. Chạy `--dry-run` để xem còn lại bao nhiêu.
- `CRON_SECRET` đi trong header `Authorization`, không bao giờ nằm trong URL, và script không theo lệnh chuyển hướng với
  nó; `BOT_URL` phải là `https://` (hoặc `http://localhost`).

### `noti_mask_inbox.py` — che số tài khoản trong các dòng đã lưu từ trước

```bash
.venv/bin/python scripts/noti_mask_inbox.py            # chạy thử (mặc định): đếm bao nhiêu dòng, bao nhiêu ô sẽ đổi
.venv/bin/python scripts/noti_mask_inbox.py --apply    # ghi
```

- Chạy thử không ghi gì. `--apply` chỉ sửa các ô cần sửa trong cột **C đến K** (`bank_hint`, `app_id`, title,
  subtitle, body, `posted_at`, `notif_key`, `device_id`, `client_version`: mọi trường chữ, cùng quy tắc với lúc bot lưu
  một noti mới), ghi dạng RAW, và chỉ sau khi đọc lại đúng dòng đó và thấy nó vẫn như lúc đọc (giờ nhận, `platform` và
  chín ô chữ). Dòng nào đã đổi hoặc đã dịch chỗ (ví dụ lúc đó retention vừa xoá các dòng phía trên) thì bị **bỏ qua và
  đếm lại**: chạy lại lần nữa. Nên tránh giờ xoá tự động (02:30 giờ Việt Nam). Kết quả đếm số dòng, số ô và số ô theo
  từng cột.
- **Chạy khi không có noti nào đang tới** (tốt nhất lúc ban đêm, tránh 02:30). Script là một tiến trình khác với bot, sửa
  ô của các dòng đã có và chỉ có bước đọc lại để chặn ghi nhầm hàng, không có khoá chung với bot.
- Chạy hai lần không đổi gì ở lần hai (dãy đã che chỉ còn 4 chữ số). Nghỉ 2 giây giữa hai dòng để không ăn hết
  hạn mức Google Sheets mà bot đang dùng chung.

### `noti_reconcile.py` — đối chiếu mỗi ngày (xem "Tuần chạy song song")

```bash
.venv/bin/python scripts/noti_reconcile.py                          # 7 ngày gần nhất (giờ Việt Nam)
.venv/bin/python scripts/noti_reconcile.py --from 2026-12-01 --to 2026-12-07
.venv/bin/python scripts/noti_reconcile.py --bank tcb               # chỉ một ngân hàng
```

Chỉ **đọc** ba tab (giao dịch, `Excluded Events`, `Noti Inbox`), không ghi gì. Mỗi bản sao của một giao dịch đến bot
qua một kênh (noti, email, SePay) gọi là một "bản": một dòng giao dịch, hoặc một dòng `Excluded Events` lý do
`cross_source_duplicate` (bị bỏ vì trùng bản của kênh khác). Hai bản là **cùng một giao dịch** khi cùng số tiền (lệch
dưới 1), cùng chiều, cùng loại tiền, lệch nhau **dưới** `DEDUP_WINDOW_SEC` (180 giây, đúng cửa sổ của bot), khác
kênh, và không mâu thuẫn về ngân hàng hay **4 số cuối tài khoản** (chưa biết thì coi là khớp được). Mỗi kênh chỉ có
một bản trong một giao dịch, bản gần nhất ghép trước: hai bản cùng kênh là hai giao dịch (hai ly cà phê cùng giá).
Kiểm tra tài khoản là cố ý: chống trùng của bot **không xét tài khoản**, nên script không được giấu một bản bị bỏ
nhầm bằng cách ghép nó với giao dịch của tài khoản khác.

Kết quả theo từng ngân hàng, mỗi ngày một dòng, rồi dòng tổng, các dòng nhắc kiểm tay (nếu có) và dòng cuối
`GATE: clean` hoặc `GATE: NOT clean (<n> duplicates, <m> misses)` (thêm `, <k> declined copies with no partner` khi có
bản bị bỏ lẻ loi):

| Cột | Nghĩa | Tính vào gate? |
| --- | --- | --- |
| `matched` | Noti và bản email / SePay là một giao dịch, một bản được ghi, bản kia bị bỏ vì trùng (đúng thiết kế) | — |
| `email_only` | Có email mà **không có noti**: noti bị lỡ. Chỉ tính cho ngân hàng có ít nhất một noti trong khoảng ngày (ngân hàng không có noti nào được liệt kê riêng ở dòng "No notifications for this bank") | **Có**: một "miss" |
| `notification_only` | Có noti mà không có bản email / SePay | Không |
| `both_recorded` | Noti và bản email / SePay **đều được ghi thành dòng giao dịch**: một bản trùng lọt qua bộ chống trùng | **Có**: một "duplicate" |
| `sepay_only` | Chỉ có SePay, không có noti (SePay phủ cả ngân hàng điện thoại không có noti). Nằm dưới nhóm "bank -" vì SePay không ghi tên ngân hàng | Không |
| `declined_unpaired` | Một **bản bị bot bỏ vì trùng** (dòng `Excluded Events`) mà không có dòng giao dịch nào đã ghi đứng cạnh nó: giao dịch đó có thể không nằm trong tab nào. Điển hình: hai khoản chi cùng số tiền cách nhau dưới 3 phút, noti thứ hai bị lỡ; chống trùng của bot không "dùng hết" một cặp nên bỏ **cả hai** email theo noti đầu, và khoản thứ hai không có ở đâu. Dòng này không có tên ngân hàng nên nằm dưới nhóm "bank -", và **vẫn hiện khi dùng `--bank`** (không biến mất). Các dòng cùng nguồn và cùng mã tham chiếu chỉ tính một lần (một noti gửi lại ghi cùng mã mỗi lần) | **Có**: tính vào dòng GATE |
| `possible_duplicate_noti` | Số **cặp** dòng noti đã ghi cùng số tiền, chiều và loại tiền, trong cửa sổ, không mâu thuẫn về tài khoản: có thể là một noti bị ghi hai lần (hai thiết bị cùng chuyển tiếp, hoặc mã đổi). Hai khoản chi thật cùng giá cũng trông vậy, nên đây là số để **kiểm tay**: có một dòng nhắc `Check N possible duplicate notification pairs by hand` ngay trên dòng GATE | Không |

Thêm một bảng `dropped_otp` theo ngân hàng và ngày (cột `tx_shaped` là số noti bị bỏ mà chữ bị bỏ cũng trông như giao
dịch). Dòng giao dịch đã huỷ không tính: nếu bạn tự huỷ một giao dịch mà bản trùng của nó đã bị bỏ, dòng `Excluded Events`
đó hiện là `declined_unpaired` (dấu vết của việc bạn huỷ, không phải mất tiền; bạn biết vì chính bạn huỷ). Mã thoát luôn
là `0` (đây là báo cáo), khác `0` chỉ khi không đọc được sheet.

`--bank X` nghĩa là "X **đang chạy trên noti**": email của X không có noti luôn bị tính là miss, kể cả khi cả khoảng
ngày không có một noti nào. Không dùng `--bank` thì một ngân hàng không có noti nào bị coi là chưa dùng noti, và điện
thoại im cả tuần sẽ cho `GATE: clean` rỗng. Vì vậy **chạy gate hằng ngày với `--bank tcb`** (ngân hàng duy nhất đang
chạy noti), chạy không có `--bank` thỉnh thoảng để xem hết.

## Tuần chạy song song (shadow week)

Mục tiêu: chứng minh noti đáng tin trước khi tin nó với tiền thật. **Email vẫn là kênh chính suốt tuần này.**

1. **Giữ Apps Script email chạy** (đừng tắt, đừng đổi bộ lọc): đây là bản đối chứng của mọi noti.
2. Bật process: để `NOTI_MODE=process` (mặc định) rồi merge PR. Thiết bị gửi noti như đã cài. **Mỗi tài khoản chỉ một
   thiết bị chuyển tiếp noti** (xem "Thiết lập một lần"): với hai thiết bị, `noti_reconcile.py` không bắt được dòng ghi
   thừa (hai bản noti cùng kênh không ghép với nhau, nên nó hiện là một `notification_only`, không làm gate đỏ), mà sổ
   thì có hai giao dịch.
3. **Mỗi ngày** chạy `.venv/bin/python scripts/noti_reconcile.py --bank tcb` và **dán kết quả** (chỉ có con số) vào
   `prompts/noti-ingestion/notes/phase1-shadow.md`, kèm ngày. Thỉnh thoảng chạy thêm bản không có `--bank`.
4. **Cổng qua: bảy ngày liên tiếp không có duplicate nào, không có giao dịch nào bị lỡ và không có bản bị bỏ nào lẻ loi**
   (`both_recorded = 0`, `email_only = 0` và `declined_unpaired = 0`, dòng cuối `GATE: clean`). Một ngày không sạch thì sửa nguyên nhân rồi tính lại bảy ngày kể từ
   hôm đó. Bản chạy ở ngày thứ bảy (7 ngày gần nhất) là bản kết luận.
5. Xử lý từng loại:
   - **`email_only` (noti bị lỡ)**: mở `Noti Inbox` quanh giờ đó. Có dòng `parse_failed` thì gửi mẫu để sửa parser rồi
     chạy `noti_reprocess.py` (xem "Công cụ"). Có dòng `error` hoặc `captured` kẹt (note `processing`) thì cũng chạy `noti_reprocess.py`. Có dòng `dropped_otp`
     (`tx_shaped`) thì nội dung chuyển khoản có chữ giống OTP: ghi lại cụm từ. **Không có dòng nào** thì điện thoại không
     gửi (Shortcut không chạy, mất mạng, tắt thông báo...): xem lịch sử chạy của Shortcut. **Chú ý**: chống trùng của bot
     không xét tài khoản, nên một noti bị lỡ có thể khiến noti của **giao dịch khác (tài khoản khác, cùng số tiền, cách
     nhau dưới 3 phút)** bị bỏ nhầm như bản trùng của email này, và `email_only` chính là dấu hiệu của chuyện đó (hai
     email, chỉ một noti cho cả hai). Mở `Excluded Events` (source `noti`, lý do `cross_source_duplicate`) quanh giờ
     đó và đối chiếu: bản bị bỏ chỉ có dòng ở đó, không có tài khoản, nên script ghép nó với một trong hai email.
     Email của giao dịch kia vẫn được ghi, nên không mất tiền; nếu email đó cũng không tới thì chỉ dòng
     `Excluded Events` còn dấu vết, và script không thấy được.
   - **`declined_unpaired` (bản bị bỏ mà không có dòng đã ghi nào cạnh nó)**: bot coi một bản email / SePay / noti là trùng
     với một dòng đã ghi, nhưng không thấy dòng đó. Giao dịch có thể không nằm trong tab nào (xem ví dụ hai khoản chi cùng
     số tiền ở bảng trên). Mở `Excluded Events` quanh giờ đó (`occurred_at`, `source`, `amount`), đối chiếu app ngân hàng,
     và ghi tay giao dịch còn thiếu. Nếu bạn vừa tự huỷ giao dịch có bản trùng đó thì đây là dấu vết của việc huỷ.
   - **`both_recorded` (duplicate lọt qua)**: huỷ một trong hai dòng theo cách bạn vẫn làm với giao dịch ghi nhầm, và
     tìm vì sao chống trùng bỏ sót (hai request đến gần như cùng lúc, dòng kia nằm ngoài 50 dòng gần nhất, hoặc dòng
     kia không có nguồn ở cột U của tab giao dịch: nguồn trống thì chống trùng cho qua).
   - Một cặp `email_only` và `notification_only` cùng số tiền, lệch nhau vài phút trong cùng ngày: thường là **cùng một
     giao dịch** nằm ngoài cửa sổ 180 giây nên bị ghi hai lần. Xem `noti_timing_report.py` và cân nhắc `DEDUP_WINDOW_SEC`.
   - **`possible_duplicate_noti` (số cặp cần kiểm tay)**: mở các dòng noti cùng số tiền trong ngày đó. Một giao dịch bị ghi
     hai lần thì huỷ một dòng và bỏ bớt thiết bị chuyển tiếp (mỗi tài khoản chỉ một thiết bị); hai khoản chi thật cùng giá
     thì không làm gì. Không làm gate đỏ.
   - **`notification_only`**: email chưa tới (Apps Script trễ hoặc lỗi), ngân hàng không gửi email, hoặc một noti đến
     hai lần (Shortcut chạy hai lần: bản thứ hai là một dòng `Excluded Events` nữa). Không tính vào gate nhưng nên kiểm
     tra Apps Script.
   - **`sepay_only`**: không cần làm gì.
   - **Ngân hàng nằm ở dòng "No notifications for this bank"** mà bạn mong nó chạy noti: điện thoại im cả khoảng ngày,
     **gate chưa qua** dù dòng cuối có ghi `clean`. Chạy lại với `--bank` để thấy các miss.
6. **Quay lại khi có sự cố**: đặt `NOTI_MODE=capture` trên Railway rồi để redeploy. Bot ngừng ghi giao dịch từ noti ngay,
   vẫn lưu noti vào `Noti Inbox` (đánh dấu `capture_mode`), email và SePay chạy như cũ. Giao dịch đã ghi từ noti là các
   dòng thật trong sổ: không tự mất. **`noti_reprocess.py` cũng bị chặn khi `capture`** (chạy thật trả `409`
   `capture_mode`, chạy thử vẫn được), nên công tắc này dừng mọi đường biến noti thành giao dịch. Muốn ghi các dòng đã
   lưu lúc `capture` sau này: đặt lại `NOTI_MODE=process`, để redeploy, rồi `noti_reprocess.py --dry-run --include-capture`
   và chạy thật có `--include-capture`.

## Tuần thu mẫu (Phase 0, khi cần thêm mẫu cho một ngân hàng mới)

Hai hướng dẫn thu mẫu dưới đây viết cho tuần capture. Ở chế độ process, một dòng mới có `status` cuối thay vì
`captured` (xem bảng ở trên), và noti đúng khuôn Techcombank sẽ thành giao dịch thật. Chỉ muốn thu mẫu cho một
ngân hàng mới mà không ghi giao dịch thì đặt `NOTI_MODE=capture` trong lúc thu (các dòng đó mang note `capture_mode`).

1. Cài macro (Android) và / hoặc Shortcut thử (iPhone):
   - [Android: MacroDroid](capture-android-macrodroid.md)
   - [iPhone iOS 27: Shortcut thử](capture-ios27-shortcut.md)
2. Dùng bình thường khoảng một tuần. Mục tiêu: **ít nhất 20 noti giao dịch cho mỗi ngân hàng**
   (Techcombank `tcb`, Cake `cake`): tiền vào, tiền ra, thanh toán thẻ, huỷ giao dịch thẻ nếu có,
   cộng vài noti không phải giao dịch (khuyến mãi, đăng nhập).
3. Điền `prompts/noti-ingestion/notes/phase0-findings.md` (mỗi hướng dẫn có checklist cần quan sát).
4. Xuất fixture (chạy trên máy bạn, cần `.env` giống bot):

   ```bash
   .venv/bin/python scripts/export_noti_fixtures.py --dry-run   # xem số lượng mỗi bank, không ghi gì
   .venv/bin/python scripts/export_noti_fixtures.py             # ghi tests/fixtures/noti/
   ```

   Script ẩn danh hoá: số tài khoản / thẻ / điện thoại chỉ giữ **4 số cuối**, tên người thành
   `NGUYEN VAN A` (cả tên viết hoa không dấu như `MAI KIM LAN`), số dư đổi chữ số thành 9 (giữ định dạng). **Số
   tiền giao dịch, ngày giờ và mã
   tham chiếu của ngân hàng được giữ nguyên** vì test parser cần. Script không bao giờ commit và không
   ghi đè fixture đã có. Noti nào trông giống OTP, hoặc có ô bank / app / giờ chứa thứ không phải bank, app hay giờ (macro map nhầm
   biến), thì không thành fixture và được báo trong kết quả. Ô giờ `posted_at` được chấp nhận ở dạng ISO 8601
   **hoặc** dạng Shortcut iPhone gửi (`Dec 4, 2026 at 5:26 PM`); fixture giữ nguyên chữ đó như trong sheet. Script ghi nhớ noti
   nào đã xuất trong `tests/fixtures/noti/_exported.json` (chỉ có giờ nhận, giờ đăng, tên bank và app của từng noti, không có chữ nào
   của noti), nên
   bạn sửa tay một fixture rồi chạy lại cũng không bị xuất lại bản gốc. Quy tắc ẩn danh là heuristic
   (không bắt họ ít gặp mà không kèm Văn/Thị, tên viết thường, số điện thoại có dấu cách, số dư âm...):
   **tự đọc từng file trước khi commit** vào nhánh `feat/noti-ingestion`.
5. Đo độ lệch giờ giữa noti và email, rồi dán kết quả vào file findings:

   ```bash
   .venv/bin/python scripts/noti_timing_report.py
   ```

   Với mỗi ngân hàng, script in số cặp ghép được và min / median / p95 / max của
   `giờ noti - giờ email` (giây; số âm nghĩa là noti đến trước). Giờ noti đọc từ `posted_at` (ISO 8601 hoặc dạng
   iPhone, chính xác tới phút với dạng iPhone), không có thì dùng giờ nhận. Bot coi hai bản là một giao dịch khi
   chúng lệch dưới 180 giây. Nếu `p95_abs` lớn hơn khoảng 150 giây thì cửa sổ đó quá chặt, ghi vào
   findings để chủ bot quyết định có đổi `DEDUP_WINDOW_SEC` không.
6. Một ngân hàng mà noti **không hiện số tiền** (cột `no_amount` gần bằng `captured`) thì ở lại kênh
   email. Ghi rõ vào findings.

## Bước tiếp theo

Khi tuần chạy song song sạch (bảy ngày, `GATE: clean`): chạy `prompts/noti-ingestion/03-phase2-ios-shortcut.md`
(Shortcut iPhone có link chia sẻ), rồi `prompts/noti-ingestion/04-phase3-android-app.md` (app Android). **Không chạy
song song hai phase này**: cả hai cùng sửa luồng `/dienthoai` trên cùng một nhánh.

- [Ghi log giao dịch Shortcut bị rớt](shortcut-failure-log.md): thêm 2 dòng log vào Shortcut để biết noti nào chưa tới server và gửi lại được.
