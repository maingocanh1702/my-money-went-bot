/**
 * Google Apps Script — Bank Email → Bot Webhook
 *
 * Setup:
 *   1. Vào script.google.com → New Project
 *   2. Paste toàn bộ file này vào
 *   3. Sửa WEBHOOK_URL bên dưới. Secret KHÔNG nằm trong code: Project Settings →
 *      Script properties → thêm WEBHOOK_SECRET = EMAIL_SECRET của bot của bạn
 *   4. Chạy thử hàm checkBankEmails() một lần để cấp quyền Gmail
 *   5. (Khuyến nghị) Chạy bootstrapProcessed() MỘT LẦN để đánh dấu toàn bộ
 *      email bank hiện có là "đã xử lý" → bot không re-process lịch sử.
 *   6. Triggers → Add Trigger → checkBankEmails → Time-driven → Every minute
 *
 * Script sẽ tự động:
 *   - Tìm email từ các ngân hàng trong BANK_SENDERS (và forwarder của bạn)
 *   - Parse và gửi đến bot
 *   - Dedup theo MESSAGE ID (PropertiesService), KHÔNG theo thread
 *
 * ─── Vì sao dedup theo message, không theo thread ──────────────────────────
 * Gmail gộp các email cùng tiêu đề vào CHUNG một conversation thread. Hai
 * giao dịch khác nhau (vd 2 lần quẹt Grab liên tiếp) từ Cake có cùng subject
 * → nằm chung 1 thread. Cách cũ gắn Gmail label ở cấp THREAD và loại thread
 * đã-label khỏi query (`-label:bot-processed`). Hệ quả: khi giao dịch #2 về
 * và rơi vào thread đã được label, cả thread bị query loại bỏ → message #2
 * KHÔNG BAO GIỜ được gửi tới bot → bỏ sót giao dịch.
 *
 * Cách mới: dedup theo từng message ID. Mỗi message là 1 giao dịch độc lập,
 * dù nằm chung thread vẫn được xét riêng. Chỉ message đã gửi webhook THÀNH
 * CÔNG mới được ghi vào tập processed; lần sau gặp lại thì skip.
 */

// ─── Config — SỬA 2 DÒNG NÀY ────────────────────────────────────────────────
// Replace with the /webhook/email URL of YOUR bot before enabling.
const WEBHOOK_URL = "SET_YOUR_RAILWAY_WEBHOOK_EMAIL_URL";
// The secret is the script property WEBHOOK_SECRET (Project Settings → Script
// properties), equal to the EMAIL_SECRET of your bot. It is never written in this
// file, so the code can be pasted over, shared or committed as is (FT-001).
const WEBHOOK_SECRET = PropertiesService.getScriptProperties().getProperty("WEBHOOK_SECRET") || "";
// ─────────────────────────────────────────────────────────────────────────────

// Danh sách sender email ngân hàng cần theo dõi.
// Forwarders: nếu email được auto-forward (vd another-account → your-main-account),
// header `From:` của email forward thường là forwarder, không phải sender gốc
// → phải thêm địa chỉ forwarder vào đây.
// Python parser sẽ scan body để detect bank gốc từ "Forwarded message" block —
// only for a forwarder also listed in the bot's EMAIL_FORWARDERS (FT-006).
// FT-006: a message is posted only when ITS OWN From address is in this list
// (exact, case-insensitive). The Gmail query returns whole threads, and any
// message in a bank's thread used to be posted, whoever wrote it.
const BANK_SENDERS = [
  "no-reply@cake.vn",
  "notification@cake.vn",
  "noreply@cake.vn",
  // Forwarders — Gmail accounts that auto-forward bank email into this account:
  // "your-forwarder@gmail.com",
];

// Key lưu tập message ID đã xử lý trong Script Properties.
// Cấu trúc: { "<gmailMessageId>": <epochMillisKhiXuLy>, ... }
// Tự prune entry cũ hơn LOOKBACK_DAYS để không phình vô hạn.
const PROCESSED_PROP_KEY = "processed_msg_ids";
const FAILED_PROP_KEY = "failed_msg_retries";
const SCAN_OFFSET_PROP_KEY = "bank_email_scan_offset";
// The bot refuses bodies over 256 KiB (413), and a refused mail would be re-sent
// every run for the whole lookback. Bank notices are a few KiB: post the head.
const MAX_BODY_CHARS = 60000;

// Số ngày giữ lại message ID trong tập processed (đủ rộng để cover bot down).
const LOOKBACK_DAYS = 7;

// Chỉ xét email mới — tránh quét cả lịch sử Gmail mỗi lần chạy.
const LOOKBACK = `newer_than:${LOOKBACK_DAYS}d`;

// (Tùy chọn) Vẫn gắn 1 Gmail label cho dễ nhìn trong inbox. KHÔNG dùng cho
// dedup nữa — chỉ là cờ trực quan. Đặt null để tắt hẳn.
const VISUAL_LABEL = "bot-processed";

/**
 * Hàm chính — chạy mỗi 1 phút theo trigger.
 *
 * Dùng LockService để 2 lần chạy trùng nhau không cùng ghi processed map.
 */
function checkBankEmails() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) {
    console.log(`[checkBankEmails] could not acquire lock — skip this run`);
    return;
  }

  try {
    const query = buildGmailQuery();
    console.log(`[checkBankEmails] query: ${query}`);

    const props = PropertiesService.getScriptProperties();
    const offset = Math.max(0, Number(props.getProperty(SCAN_OFFSET_PROP_KEY) || "0"));
    const threads = GmailApp.search(query, offset, 30);
    if (threads.length === 0) {
      props.setProperty(SCAN_OFFSET_PROP_KEY, "0");
      console.log(`[checkBankEmails] 0 threads matched query`);
      return;
    }
    console.log(`[checkBankEmails] found ${threads.length} thread(s) at offset=${offset}`);

    const processed = _loadProcessed();
    const failed = _loadFailed();
    const label = VISUAL_LABEL ? _getOrCreateLabel(VISUAL_LABEL) : null;

    let processedCount = 0;
    let skippedCount = 0;
    let errorCount = 0;

    threads.forEach(thread => {
      let threadHadSuccess = false;

      // Duyệt TỪNG message trong thread — mỗi message là 1 giao dịch riêng.
      thread.getMessages().forEach(msg => {
        const msgId = msg.getId();

        // Dedup theo message ID, KHÔNG theo thread.
        if (processed[msgId]) {
          delete failed[msgId];
          skippedCount++;
          return;
        }

        // FT-035: the id finds the mail in Gmail; From and Subject stay out of the logs.
        console.log(`[msg] id=${msgId}`);

        try {
          processMessage(msg);
          // Chỉ đánh dấu processed SAU KHI webhook trả 200.
          processed[msgId] = Date.now();
          delete failed[msgId];
          processedCount++;
          threadHadSuccess = true;
        } catch (err) {
          console.error(`[checkBankEmails] error processing msg ${msgId}: ${err}`);
          errorCount++;
          // Keep retry history, but never let one poison message pin the
          // cursor on this page and starve older backlog messages.
          const prior = failed[msgId] || {};
          failed[msgId] = {
            attempts: Number(prior.attempts || 0) + 1,
            lastFailedAt: Date.now(),
          };
        }
      });

      // Gắn label trực quan nếu có ít nhất 1 message trong thread đã gửi OK.
      if (label && threadHadSuccess) {
        try {
          thread.addLabel(label);
        } catch (err) {
          console.error(`[checkBankEmails] failed to apply visual label: ${err}`);
        }
      }
    });

    // Lưu lại tập processed (kèm prune entry cũ).
    _saveProcessed(processed);
    _saveFailed(failed);
    // Advance over a full page so an outage/backlog cannot strand older
    // unprocessed messages behind the newest 30 threads. Failed messages are
    // retried after the scan wraps; they never pin the cursor on one page.
    props.setProperty(
      SCAN_OFFSET_PROP_KEY,
      threads.length === 30 ? String(offset + threads.length) : "0"
    );

    console.log(`[checkBankEmails] done — processed=${processedCount} ` +
                `skipped=${skippedCount} errors=${errorCount}`);
  } finally {
    lock.releaseLock();
  }
}

/**
 * Xử lý 1 email — extract data và gọi bot webhook.
 * Throw nếu bot không trả exact JSON acknowledgment → caller sẽ KHÔNG đánh
 * dấu processed (để retry). A generic 200 page is never durable success.
 */
function processMessage(msg) {
  _requireWebhookConfig();
  if (!_isBankSender(msg.getFrom())) {
    // Handled, never posted: a reply or an injected message in a bank's thread.
    console.log(`[processMessage] id=${msg.getId()} skipped: sender not in BANK_SENDERS`);
    return;
  }
  console.log(`[processMessage] id=${msg.getId()}`);
  const payload = _payloadFor(msg);

  const options = {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,  // không throw exception khi bot trả lỗi
    followRedirects: true,
  };

  const response = UrlFetchApp.fetch(WEBHOOK_URL, options);
  const code = response.getResponseCode();
  const respBody = response.getContentText();

  console.log(`[processMessage] bot response: ${code} ${respBody}`);

  if (code === 413) {
    // The bot refuses bodies over its ceiling; re-sending cannot change that, and
    // a retry would repeat every run for the whole lookback. Count it as handled.
    console.error(`[processMessage] bot refused an oversized mail (413), not retried`);
    return;
  }
  if (code !== 200) {
    // Throw để caller không đánh dấu processed → retry lần sau.
    throw new Error(`non-200 from bot: ${code} ${respBody}`);
  }
  let acknowledgment;
  try {
    acknowledgment = JSON.parse(respBody);
  } catch (err) {
    throw new Error(`invalid JSON acknowledgment from bot: ${respBody}`);
  }
  if (!acknowledgment || acknowledgment.ok !== true) {
    throw new Error(`negative acknowledgment from bot: ${respBody}`);
  }
}

function _requireWebhookConfig() {
  if (!WEBHOOK_URL.startsWith("https://") || WEBHOOK_URL.includes("SET_YOUR_")) {
    throw new Error("Set WEBHOOK_URL to your own bot's /webhook/email URL before enabling this trigger.");
  }
  if (!WEBHOOK_SECRET || WEBHOOK_SECRET.startsWith("SET_")) {
    throw new Error("Add the script property WEBHOOK_SECRET (Project Settings → Script properties) = the EMAIL_SECRET of your bot.");
  }
}

/** What the bot receives for one message. */
function _payloadFor(msg) {
  return {
    secret: WEBHOOK_SECRET,
    from: msg.getFrom(),
    subject: msg.getSubject(),
    body: msg.getPlainBody().slice(0, MAX_BODY_CHARS),
    date: msg.getDate().toISOString(),
    // FT-016: keeps two identical bank mails apart; a retry of one mail keeps it.
    message_id: msg.getId(),
    // FT-006: Gmail's own SPF/DKIM/DMARC verdict, which the bot checks against the From domain.
    auth_results: (msg.getHeader("Authentication-Results") || "").slice(0, 2000),
  };
}

/** FT-006: whether a From header's own address is in BANK_SENDERS (exact, case-insensitive). */
function _isBankSender(fromHeader) {
  const address = _addressOf(fromHeader);
  return BANK_SENDERS.some(sender => sender.toLowerCase() === address);
}

/**
 * The address a From header names, read like the bot's email.utils.parseaddr: quoted display
 * names and (comments) are dropped first, then the trailing <addr-spec> wins. So
 * `"<no-reply@cake.vn>" <x@evil.example>` is x@evil.example, not the first <…> on the line.
 * A header naming two addresses (`x@evil.example, Cake <no-reply@cake.vn>`) is posted when its last
 * one is listed; the bot reads such a header as no sender, never parses it and parks it for the owner.
 */
function _addressOf(fromHeader) {
  const bare = String(fromHeader || "")
    .replace(/"(?:[^"\\]|\\.)*"/g, " ")
    .replace(/\([^()]*\)/g, " ")
    .trim();
  const angle = bare.match(/<([^<>]*)>$/);
  return (angle ? angle[1] : bare).trim().toLowerCase();
}

/**
 * Build Gmail search query.
 * - from:(senders) → match bank/forwarder
 * - newer_than:Nd  → giới hạn quét lịch sử
 *
 * LƯU Ý: KHÔNG còn dùng `-label:bot-processed`. Dedup giờ làm ở cấp message
 * trong code (xem checkBankEmails) nên không bị bug "thread đã label che mất
 * giao dịch mới trong cùng thread".
 */
function buildGmailQuery() {
  const senderQuery = BANK_SENDERS.join(" OR ");
  return `from:(${senderQuery}) ${LOOKBACK}`;
}

// ─── Processed-IDs store (PropertiesService) ────────────────────────────────

/**
 * Đọc tập message ID đã xử lý từ Script Properties.
 * @return {Object<string, number>} map msgId → epochMillis
 */
function _loadProcessed() {
  const raw = PropertiesService.getScriptProperties().getProperty(PROCESSED_PROP_KEY);
  if (!raw) return {};
  try {
    const obj = JSON.parse(raw);
    return (obj && typeof obj === "object") ? obj : {};
  } catch (e) {
    console.error(`[_loadProcessed] corrupt JSON, resetting: ${e}`);
    return {};
  }
}

/**
 * Lưu tập processed, prune entry cũ hơn LOOKBACK_DAYS để tránh phình.
 * Script Properties giới hạn ~9KB/value, ~500KB tổng → prune là bắt buộc.
 * @param {Object<string, number>} map
 */
function _saveProcessed(map) {
  const cutoff = Date.now() - LOOKBACK_DAYS * 86400 * 1000;
  for (const id in map) {
    if (map[id] < cutoff) delete map[id];
  }
  PropertiesService.getScriptProperties()
    .setProperty(PROCESSED_PROP_KEY, JSON.stringify(map));
}

/**
 * Read retry metadata for messages that have not yet received a durable bot
 * acknowledgment. It remains separate from `processed`: a failure must stay
 * eligible for retry while the cursor continues scanning older messages.
 */
function _loadFailed() {
  const raw = PropertiesService.getScriptProperties().getProperty(FAILED_PROP_KEY);
  if (!raw) return {};
  try {
    const obj = JSON.parse(raw);
    return (obj && typeof obj === "object") ? obj : {};
  } catch (e) {
    console.error(`[_loadFailed] corrupt JSON, resetting: ${e}`);
    return {};
  }
}

/** Prune retry metadata on the same retention boundary as processed IDs. */
function _saveFailed(map) {
  const cutoff = Date.now() - LOOKBACK_DAYS * 86400 * 1000;
  for (const id in map) {
    const retry = map[id];
    if (!retry || Number(retry.lastFailedAt || 0) < cutoff) delete map[id];
  }
  PropertiesService.getScriptProperties()
    .setProperty(FAILED_PROP_KEY, JSON.stringify(map));
}

/**
 * Lấy hoặc tạo Gmail label (chỉ dùng cho hiển thị trực quan).
 */
function _getOrCreateLabel(name) {
  let label = GmailApp.getUserLabelByName(name);
  if (!label) {
    label = GmailApp.createLabel(name);
    console.log(`[setup] created Gmail label: ${name}`);
  }
  return label;
}

// ─── Hàm tiện ích chạy thủ công ─────────────────────────────────────────────

/**
 * Hàm test — gửi email gần nhất cho bot mà KHÔNG đánh dấu processed
 * → chạy lại nhiều lần để debug parser.
 */
function testWithRecentEmails() {
  const senderQuery = BANK_SENDERS.join(" OR ");
  const query = `from:(${senderQuery}) newer_than:1d`;
  const threads = GmailApp.search(query, 0, 5);

  console.log(`[test] found ${threads.length} thread(s) in last 24h`);

  threads.forEach(thread => {
    thread.getMessages().slice(0, 1).forEach(msg => {
      // FT-035: the id only — no From, Subject or body preview (balances, accounts) in the logs.
      if (!_isBankSender(msg.getFrom())) {
        console.log(`[test] id=${msg.getId()} skipped: sender not in BANK_SENDERS`);
        return;
      }
      const options = {
        method: "post",
        contentType: "application/json",
        payload: JSON.stringify(_payloadFor(msg)),
        muteHttpExceptions: true,
      };

      const response = UrlFetchApp.fetch(WEBHOOK_URL, options);
      console.log(`[test] id=${msg.getId()} bot response: ${response.getResponseCode()} ${response.getContentText()}`);
    });
  });
}

/**
 * Hàm bootstrap — đánh dấu TẤT CẢ message bank hiện có là "đã xử lý"
 * mà KHÔNG gửi webhook. Chạy 1 lần ngay sau khi chuyển sang dedup theo
 * message để tránh bot re-process lịch sử và ghi trùng giao dịch.
 *
 * Sau khi chạy, chỉ message bank ARRIVE SAU thời điểm này mới được xử lý.
 */
function bootstrapProcessed() {
  const processed = _loadProcessed();
  const senderQuery = BANK_SENDERS.join(" OR ");
  const query = `from:(${senderQuery}) ${LOOKBACK}`;
  console.log(`[bootstrapProcessed] query: ${query}`);

  let total = 0;
  let start = 0;
  const PAGE = 50;
  const now = Date.now();

  while (true) {
    const threads = GmailApp.search(query, start, PAGE);
    if (threads.length === 0) break;

    threads.forEach(thread => {
      thread.getMessages().forEach(msg => {
        if (!processed[msg.getId()]) {
          processed[msg.getId()] = now;
          total++;
        }
      });
    });

    console.log(`[bootstrapProcessed] scanned ${threads.length} thread(s) at offset=${start}`);
    if (threads.length < PAGE) break;
    start += PAGE;
  }

  _saveProcessed(processed);
  console.log(`[bootstrapProcessed] DONE — marked ${total} message(s) as processed. ` +
              `Bot từ giờ chỉ xử lý message mới đến SAU thời điểm này.`);
}

/**
 * Hàm cleanup — xóa toàn bộ tập processed.
 * Chạy thủ công nếu muốn re-process lịch sử (cẩn thận: bot sẽ nhận lại các
 * email cũ; idempotency cuối cùng dựa vào ref_code phía Python xử lý).
 */
function resetProcessed() {
  PropertiesService.getScriptProperties().deleteProperty(PROCESSED_PROP_KEY);
  PropertiesService.getScriptProperties().deleteProperty(FAILED_PROP_KEY);
  PropertiesService.getScriptProperties().deleteProperty(SCAN_OFFSET_PROP_KEY);
  console.log(`[resetProcessed] cleared processed message-id store`);
}
