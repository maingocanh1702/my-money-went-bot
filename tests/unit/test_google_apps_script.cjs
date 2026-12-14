"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const scriptPath = path.resolve(__dirname, "../../google_apps_script.js");
const source = fs.readFileSync(scriptPath, "utf8")
  .replace(/const WEBHOOK_URL = "[^"]*";/, 'const WEBHOOK_URL = "https://bot.example/webhook/email";');

// FT-001: the secret is a script property, never a literal in the file.
assert.ok(!/const WEBHOOK_SECRET = "[^"]+"/.test(source), "the webhook secret must not be a literal");
const properties = new Map([["WEBHOOK_SECRET", "test-email-secret"]]);
const label = {};
// Every mock message has getHeader: the payload now carries Authentication-Results (FT-006).
const AUTH = "mx.google.com; dkim=pass header.i=@cake.vn header.s=s1 header.b=abc; dmarc=pass header.from=cake.vn";
const threads = Array.from({length: 31}, (_, index) => {
  const id = `message-${index}`;
  const message = {
    getId: () => id,
    getFrom: () => "notification@cake.vn",
    getSubject: () => index === 0 ? "will retry" : `transaction ${index}`,
    getPlainBody: () => id,
    getDate: () => new Date("2026-09-01T00:00:00Z"),
    getHeader: () => AUTH,
  };
  return {
    getMessages: () => [message],
    addLabel: () => {},
  };
});

const context = {
  console: {log: () => {}, error: () => {}},
  Date,
  JSON,
  Math,
  LockService: {
    getScriptLock: () => ({tryLock: () => true, releaseLock: () => {}}),
  },
  PropertiesService: {
    getScriptProperties: () => ({
      getProperty: key => properties.get(key) || null,
      setProperty: (key, value) => properties.set(key, String(value)),
      deleteProperty: key => properties.delete(key),
    }),
  },
  GmailApp: {
    search: (_query, offset, count) => threads.slice(offset, offset + count),
    getUserLabelByName: () => label,
    createLabel: () => label,
  },
  UrlFetchApp: {
    fetch: (_url, options) => {
      const payload = JSON.parse(options.payload);
      if (payload.body === "message-0") {
        return {getResponseCode: () => 503, getContentText: () => "retry"};
      }
      return {getResponseCode: () => 200, getContentText: () => '{"ok":true}'};
    },
  },
};

vm.createContext(context);
vm.runInContext(source, context, {filename: scriptPath});

context.checkBankEmails();
assert.equal(properties.get("bank_email_scan_offset"), "30");
const failedAfterFirstPage = JSON.parse(properties.get("failed_msg_retries"));
assert.equal(failedAfterFirstPage["message-0"].attempts, 1);

context.checkBankEmails();
assert.equal(properties.get("bank_email_scan_offset"), "0");
const processed = JSON.parse(properties.get("processed_msg_ids"));
assert.ok(processed["message-30"]);
assert.equal(JSON.parse(properties.get("failed_msg_retries"))["message-0"].attempts, 1);

console.log("google_apps_script pagination retry test passed");

// FT-003: a mail over the bot's 256 KiB ceiling is posted cut, never refused forever.
let posted = null;
context.UrlFetchApp.fetch = (_url, options) => {
  posted = JSON.parse(options.payload);
  return {getResponseCode: () => 200, getContentText: () => '{"ok":true}'};
};
context.processMessage({
  getId: () => "huge",
  getFrom: () => "notification@cake.vn",
  getSubject: () => "transaction",
  getPlainBody: () => "Đ".repeat(300000),
  getDate: () => new Date("2026-09-01T00:00:00Z"),
  getHeader: () => AUTH,
});
assert.equal(posted.body.length, 60000);
assert.ok(Buffer.byteLength(JSON.stringify(posted), "utf8") < 256 * 1024);
console.log("google_apps_script body cap test passed");

// A 413 is final: processMessage returns (counted as handled), it does not throw for a retry.
context.UrlFetchApp.fetch = () => ({getResponseCode: () => 413, getContentText: () => "Content Too Large"});
assert.doesNotThrow(() => context.processMessage({
  getId: () => "control-chars",
  getFrom: () => "notification@cake.vn",
  getSubject: () => "transaction",
  getPlainBody: () => "\u0001".repeat(60000),
  getDate: () => new Date("2026-09-01T00:00:00Z"),
  getHeader: () => AUTH,
}));
context.UrlFetchApp.fetch = () => ({getResponseCode: () => 503, getContentText: () => "retry"});
assert.throws(() => context.processMessage({
  getId: () => "transient",
  getFrom: () => "notification@cake.vn",
  getSubject: () => "transaction",
  getPlainBody: () => "x",
  getDate: () => new Date("2026-09-01T00:00:00Z"),
  getHeader: () => AUTH,
}));
console.log("google_apps_script 413-is-final test passed");

// FT-001: without the WEBHOOK_SECRET script property nothing is posted.
{
  let posted = 0;
  const bare = vm.createContext({
    ...context,
    PropertiesService: {getScriptProperties: () => ({getProperty: () => null, setProperty: () => {}, deleteProperty: () => {}})},
    UrlFetchApp: {fetch: () => { posted += 1; return {getResponseCode: () => 200, getContentText: () => '{"ok":true}'}; }},
  });
  vm.runInContext(source, bare, {filename: scriptPath});
  bare.checkBankEmails();          // each message fails its config check and is kept for retry
  assert.equal(posted, 0);
  console.log("google_apps_script secret-from-properties test passed");
}

// ─── FT-006 / FT-016 / FT-035 ───────────────────────────────────────────────

function mail(id, from, {subject = "SECRET-SUBJECT tx", auth = AUTH} = {}) {
  return {
    getId: () => id,
    getFrom: () => from,
    getSubject: () => subject,
    getPlainBody: () => `body of ${id}`,
    getDate: () => new Date("2026-09-01T00:00:00Z"),
    getHeader: name => (name === "Authentication-Results" ? auth : null),
  };
}

// FT-006: a thread is posted message by message, by each message's own sender. A reply or an
// injected message in a bank's thread (or one whose display name carries a bank address) is
// marked handled and never posted.
const logged = [];
context.console.log = (...args) => logged.push(args.join(" "));
const postedIds = [];
context.UrlFetchApp.fetch = (_url, options) => {
  postedIds.push(JSON.parse(options.payload).message_id);
  return {getResponseCode: () => 200, getContentText: () => '{"ok":true}'};
};
properties.clear();
const mixedThread = [
  mail("bank-1", "Cake by VPBank <No-Reply@Cake.vn>"),
  mail("reply-1", "Someone <someone@example.com>"),
  mail("spoof-1", '"<no-reply@cake.vn>" <attacker@evil.example>'),
  mail("spoof-2", "<no-reply@cake.vn> <attacker@evil.example>"),
  mail("spoof-3", "no-reply@cake.vn <attacker@evil.example>"),
  mail("bank-2", "notification@cake.vn"),
];
context.GmailApp.search = (_query, offset) => (offset === 0 ? [{
  getMessages: () => mixedThread,
  addLabel: () => {},
}] : []);
context.checkBankEmails();
assert.deepEqual(postedIds, ["bank-1", "bank-2"]);
const handled = JSON.parse(properties.get("processed_msg_ids"));
for (const id of ["reply-1", "spoof-1", "spoof-2", "spoof-3"]) {
  assert.ok(handled[id], `${id} is handled, so it is not re-examined every minute`);
}
assert.equal(properties.get("failed_msg_retries"), "{}");
context.checkBankEmails();
assert.deepEqual(postedIds, ["bank-1", "bank-2"], "nothing is posted twice");
console.log("google_apps_script per-message sender test passed");

assert.equal(context._addressOf('"<no-reply@cake.vn>" <attacker@evil.example>'), "attacker@evil.example");
assert.equal(context._addressOf("Cake (alerts) <NO-REPLY@cake.vn>"), "no-reply@cake.vn");
assert.equal(context._isBankSender("no-reply@cake.vn"), true);
assert.equal(context._isBankSender("a@x.example, no-reply@cake.vn"), false);
assert.equal(context._isBankSender(""), false);
// FT-019 holds for the new patterns: 20k hostile characters read in well under a second.
for (const hostile of ['"'.repeat(20000), "(".repeat(20000), "<".repeat(20000), "<a".repeat(10000) + ">",
                       '\\"'.repeat(10000), "(a".repeat(10000), " ".repeat(20000) + "x"]) {
  const started = Date.now();
  context._isBankSender(hostile);
  assert.ok(Date.now() - started < 1000, `slow on ${hostile.slice(0, 8)}`);
}

// FT-016 / FT-006: the payload carries Gmail's message id and Authentication-Results (capped).
let payload = null;
context.UrlFetchApp.fetch = (_url, options) => {
  payload = JSON.parse(options.payload);
  return {getResponseCode: () => 200, getContentText: () => '{"ok":true}'};
};
context.processMessage(mail("msg-77", "no-reply@cake.vn", {auth: "x".repeat(5000)}));
assert.equal(payload.message_id, "msg-77");
assert.equal(payload.auth_results.length, 2000);
context.processMessage(mail("msg-78", "no-reply@cake.vn", {auth: null}));
assert.equal(payload.auth_results, "", "no header: an empty string, the bot's 'missing'");
console.log("google_apps_script payload identity/auth test passed");

// FT-035: subjects and senders are not logged, ids are.
assert.ok(logged.length > 0);
assert.ok(logged.every(line => !line.includes("SECRET-SUBJECT") && !line.includes("attacker@")), logged.join("\n"));
assert.ok(logged.some(line => line.includes("bank-1")));
console.log("google_apps_script log hygiene test passed");
