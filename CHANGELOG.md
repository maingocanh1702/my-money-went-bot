# Changelog

All notable changes to MyMoneyWent will be documented in this file.

## Cake card mails without colons are read again; bank announcements are skipped without an alert

- **Cake:** the plain text of a Cake card mail has no colons after its labels ("Tại Grab* A-… 00 VN"), but the label
  reader demanded one, so the merchant fell through to the footer ("từ hệ thống của Cake" became the description
  "hệ"), nothing auto-categorized and the payment was booked to the bank account instead of the card. The colon is now
  optional (the label must still start its line, which keeps a payer's memo out) and the "Từ" field is anchored the
  same way. Rows booked while this was broken need a one-time correction.
- **Announcements:** a push whose title names a fee change, offer, terms or maintenance, and a Cake mail whose
  subject does, no longer raise the "could not read this transaction" alert. Only the bank-written title or subject is
  read, never the body or memo, and a push that a bank fingerprint recognises is still read as a transaction.

## Security round 1: e-mail ingest, state and operations hardening

Brought over from the production bot after an internal audit. **Action needed for the Apps Script:** the webhook
secret is no longer a literal in `google_apps_script.js`. Paste the new file, then add the script property
`WEBHOOK_SECRET` (Project Settings → Script properties) equal to your `EMAIL_SECRET`.

- **E-mail:** a mail is judged by its own From address (exact match; display names and lookalike domains no longer
  count), a forwarded bank mail is accepted only from a configured `EMAIL_FORWARDERS` address and never cancels a
  purchase, and Gmail's `Authentication-Results` is checked (`EMAIL_AUTH_MODE=log|enforce`; start with `log`).
  Identical purchases in one minute are now two rows (Gmail message id in the identity). Card fields are read from the
  bank's own label lines, never from a payer's memo.
- **Limits and logs:** event dates ahead of their receipt are refused, amounts above the push ceiling are parked, and
  subjects, senders and account numbers are no longer written to logs. Regexes that could run quadratically on hostile
  input are linear.
- **Operations:** a failed scheduled trigger opens (or comments on) a GitHub issue, CI runs with a read-only token and
  also runs the Apps Script test, and a daily `selfcheck` trigger confirms Telegram still delivers.

## OCB credit-card pushes are read, and the OCB outgoing push too

The OCB push for a **credit card** ("Thẻ tín dụng: 52-8637 Số tiền: -1 SGD Hạn mức khả dụng: ... Nội dung: Thực hiện
giao dịch tại ORACLE SINGAPORE") used to end `parse_failed` with a "?" bank in the owner alert: the bank was not
recognised and neither the currency nor the wording was read. It now is: the card gives the account hint, the
amount keeps its own currency (SGD, USD, ...), and "Hủy giao dịch tại <merchant>" is a **cancellation** that
reverses the purchase at the same merchant. The description is the merchant alone, so the two pair up. A memo with
any other wording, a currency the pipeline does not know, or a decimal amount (never seen) stays unparsed with an
owner alert. Written against two real pushes (a 1 SGD authorisation and its reversal, 2026-12-12).

The same change brings over the OCB **one-line** outgoing push (account pushes with a "-" sign, letters sent
decomposed), which the private repo already read and this one did not.

## A cancellation that arrives before its purchase no longer counts as spending

Bank mails are not delivered in order. When a cancellation reached the bot
before the purchase it reverses, it found nothing to cancel and was filed as
`cancellation_no_match`; the purchase then arrived and was booked as money
spent although the bank had refunded it. A new expense is now checked against
those waiting notices (same merchant, currency and amount, notice time between
the purchase and two days after it, notice not yet used). On a match the
purchase is cancelled the moment it is written, before cashback and the
category picker, and the notice is marked used (`cancellation_applied_late` in
Excluded Events). The waiting notices are kept in memory after one read of the
tab, so the check costs no Sheets quota. A declined payment still cannot cancel
a later purchase: that purchase is dated after the notice.

## Noti ingestion: one Shortcut for every bank (unreleased)

A notification sent with `bank_hint` = `auto` (or blank) is routed to the bank it
is recognised as (`noti_parser.detect_bank`), so one iPhone Shortcut can listen
to every bank app instead of one Shortcut per bank. A fingerprint reads only
what the bank writes at a fixed place (Techcombank: the signed `VND` title and an
`Account:` first line; OCB: the `D/M H:MM` date followed by `Tài khoản:`; TPBank:
a `(TPBank):` first line), never the memo, and only picks the parser: that parser
still checks every line and fails closed. No fingerprint, or more than one, routes
nowhere (a transaction-shaped push ends `parse_failed` with an alert, never a
guess). A typed `bank_hint` and then `BANK_APPS[app_id]` still win. An `auto`
push reads exactly as the same push with its bank typed in (same reference), and
the stored masked row is recognised the same way, so a reprocess lands on the
same key. The `parse_failed` alert now names the recognised bank instead of the
client's label ("auto" showed as `?`). Behaviour change: a blank `bank_hint`
used to route nowhere and is now recognised.

## Noti ingestion, phase 1: notifications become transactions (unreleased)

A bank-app push notification sent to `POST /webhook/notification` is now
**recorded as a transaction**, through the same pipeline as email and SePay:
the same ledger and account resolution, the same Telegram and Zalo messages.
Phase 0 only stored it. Techcombank (`tcb`) is read from real samples. **Cake
stays on email**: there are no Cake samples, so its notification parser is a
stub that reads nothing (a Cake push that carries an amount ends as
`parse_failed`, so point no Shortcut at Cake yet). `NOTI_MODE` now defaults to
`process`; `capture` still gives exactly the Phase 0 behaviour, so a deploy can
be held off by setting `NOTI_MODE=capture` on Railway before merging.

What a notification does: the request is authenticated, validated and
OTP-screened as before; its row is written to `Noti Inbox` BEFORE anything is
parsed (the phone cannot re-read an old notification, so that row is the only
copy), with every run of 8 or more digits cut to its last 4 in every stored field but
`platform`, not only the title, subtitle and body (a Techcombank push prints the
whole account number, and a macro that maps the text to the wrong key puts it in
any of them); then it is
parsed and recorded, and the row's `status` ends as `recorded`, `duplicate`,
`excluded`, `cancellation`, `skipped_non_tx`, `parse_failed` or `error`, with a
`note` that holds a reason or an exception class name and never text. A Sheets
failure answers 503 and the phone retries; the processed-refs ledger makes the
retry record nothing twice. A notification that mentions an OTP is still
dropped unread, but it now leaves a metadata-only row (time, bank, app: never
text; status `dropped_otp`, note `tx_shaped` when the dropped text also carried
an amount), because the payer writes the memo and a memo that says "OTP" must
not make a real transaction vanish. In process mode the endpoint answers
`200 {"ok": true, "status": "accepted"}` for every outcome that is not an error:
the real status is only in the inbox row and the log, so a token holder cannot
probe which transactions exist (capture mode still answers `captured`, a dropped
OTP `dropped_otp`). In process mode the token as a whole is held to 6 stored notifications a
minute (capture mode keeps 10), and a notification that can reach the pipeline
(transaction-shaped or parsed) also spends a second ceiling of 3 a minute: over
either, 429 with `Retry-After: 60` and nothing stored, because a new transaction
costs about 9 reads and 6 writes against a capture's 1 and 1 on the Sheets quota
the money path shares. At most 100 notifications a Vietnam day can reach the
pipeline (429 with `Retry-After: 3600` beyond that), so a leaked token cannot
push thousands of forged debits a day through the minute ceilings. Promos and
other non-transaction pushes only spend the 6 a minute of the token and the 5 of
a device.

Dedup: `noti` is a third source family beside `email` and `sepay`. The
cross-source check (same amount, direction and currency inside the unchanged
180 s window) pairs rows of different families, so a notification and its email
or SePay copy leave ONE row and ONE `cross_source_duplicate` line in
`Excluded Events`, in either arrival order, while two notifications of one
family never cancel each other (two coffees of the same price are two
transactions). A notification the phone sends late is still recorded
(`NOTI_TX_MAX_AGE_MINUTES`, default the email window of 7 days). The account
resolver tries `noti_<bank>:<id>` and then `email_<bank>:<id>`, so an account
onboarded through email matches without a second onboarding; the key written to
the row stays in the `noti_` form, or a later email copy of the same
transaction would not be seen as a duplicate.

Safety properties: the Techcombank parser FAILS CLOSED. It reads fixed places
only (a signed amount in the title, the `Account:` line, the `Balance:` line)
and never searches the memo, which whoever sends the money writes; anything
else is "transaction-shaped but unparsed": an owner alert, and the row stays in
`Noti Inbox`, never a guess. A reference never depends on the server clock, so a
retry from one device and a reprocess of the stored, masked row reach the same
reference (an outgoing push's bank reference is
wrapped as `tcb:<ref6>:<digest>`, so a repeating 6-digit number cannot make a real
payment look like a duplicate). Two devices forwarding the same push are NOT
recognised as one: each device's own `posted_at` is part of the key of an incoming
push (an iPhone's to the minute, an Android's to the millisecond), so an incoming
transaction forwarded by two devices can be recorded twice. Forward each account
from ONE device. `posted_at` is read as ISO 8601 or as the locale form an
iPhone Shortcut really sends (`Dec 4, 2026 at 5:26 PM`, no time zone, read as
Vietnam time), and a time more than 10 minutes after the server received the push
is not believed. It is also REQUIRED in process mode: a Techcombank push carries
no time in its text, so a blank `posted_at`, or one that does not hold both a date and a clock time (8 or
more digits once masked and an `hh:mm`), makes the push `parse_failed` with an
alert; otherwise two identical pushes a week or a day apart would share one key
and the second would vanish without a trace. An amount above one thousand billion
dong is refused the same way (a forged push must not book an expense that swamps
the month). A reprocess does not rewrite a status that would not change, and waits
3 s after one that did. A `posted_at` the server cannot read but that still shows a date
and a time (a Vietnamese-locale string, say) is still recorded, dated by the
server clock, with the status note `date_from_received_at`. At most 30 outgoing
notifications a day that resolve to a credit account are recorded (a card's
cashback is rebuilt over its whole cycle with every expense, which a forged push
could drive up): the 31st ends `parse_failed` with the note `credit_daily_cap`,
alerted, and a reprocess the next day records it. The inbox no longer grows without bound: rows older than
`NOTI_INBOX_RETENTION_DAYS` (30) are deleted daily, and `NOTI_INBOX_MAX_ROWS`
(20000) trims the oldest rows first, because the workbook's cell limit is
shared with the transactions tab. The owner is alerted (Telegram, and Zalo when
enabled; a bank label that is only ever a known bank (`tcb`, `cake`), else `?`, a
row number or a count, never text; each rate limited)
when a transaction-shaped notification cannot be recorded, when a dropped OTP
also looked like a transaction, and when the inbox is trimmed.

New settings: `NOTI_TX_MAX_AGE_MINUTES`, `NOTI_INBOX_RETENTION_DAYS`,
`NOTI_INBOX_MAX_ROWS`. New endpoints: `POST /trigger/noti-inbox-maintenance`
(`CRON_SECRET`), scheduled daily at 19:30 UTC (02:30 ICT) in
`.github/workflows/cron.yml` and also run by `/trigger/daily-recap`; and
`POST /trigger/noti-reprocess` (`CRON_SECRET`, owner-run: see the tools below).

Tools for the owner, all dry-run first and all printing counts only, never
notification text: `scripts/noti_reprocess.py` asks the bot to re-run rows after a
parser fix or an outage (`--dry-run`, `--since`, `--include-capture`,
`--include-unmarked`; it never records a row twice). The re-run happens INSIDE the
bot, through `POST /trigger/noti-reprocess` (a dry run unless `dry_run=0`, one run
at a time), never in a second process: the pipeline's write ordering is per
process, so a laptop running it next to the live bot could put two writes on one
row and lose a transaction. With no flag it runs only `parse_failed` rows, `error`
rows and `captured` rows with the note `processing` (a new row starts like that and
keeps it only when its run was cut off before the status update), more than 10
minutes old. Two kinds of `captured` row are counted and left alone: rows stored in
capture mode (note `capture_mode`; `--include-capture` runs them) and the Phase 0
samples, real bank notifications of the capture week that carry an empty note and
may already exist as transactions through their email or SePay copy
(`--include-unmarked` runs them, deliberately, after a dry run: the dry run says how
many rows of each kind exist). A real run is refused (409 `capture_mode`) while
`NOTI_MODE` is not `process`, so the `capture` switch really stops every way a
notification becomes a transaction; a dry run is still answered. Each call starts
strictly after a `(received_at, sheet row)` cursor that the previous answer gave
(`next_since`, `next_after_row`), so a client loop visits every row once however
many of them share a second; a row that is still `parse_failed` is picked up again
by a LATER run. A recovered transaction costs about a dozen Sheets calls of a quota
the live bot shares, so the bot waits 20 s after each row that reached the pipeline
(3 a minute, the webhook's own ceiling; 3 s after a row whose status was rewritten, 1 s after one that
needed no write) and stops a call
after about 2 minutes (`stopped_by_time`), after which the client carries on from
the cursor. A reprocessed row is judged as it arrived: its age is measured from its
stored `received_at`, not from now, so anything still in `Noti Inbox` (up to
`NOTI_INBOX_RETENTION_DAYS` = 30 days) can be recovered instead of ending
`excluded` / `older_than_max_age` after 7 days; `INGESTION_START_AT` still applies.
The client waits 900 s for a call by default and, when that runs out, says the bot
may still be finishing the batch rather than implying nothing ran.
`scripts/noti_mask_inbox.py` masks the account numbers that rows stored before this
phase still hold, in every text column (C to K, the rule the server applies to a
new row; a dry run unless `--apply`, with a re-read check before each write), and
`scripts/noti_reconcile.py` is the shadow-week report: per bank and day, matched /
email-only (a notification missed) / notification-only / both-recorded (a
duplicate that slipped through) / declined-unpaired (a copy the bot declined as a
duplicate with no recorded copy beside it: the second of two same-amount
purchases whose push was missed leaves its email declined and nowhere else; it
counts against the gate, and stays visible under `--bank`), plus a hand-check count
of possible duplicate notification pairs (two recorded notification rows that could
be one push seen twice), the OTP-dropped counts, and a `GATE` line. `scripts/export_noti_fixtures.py` and
`scripts/noti_timing_report.py` now read the iPhone's locale-format `posted_at`
(the exporter used to drop those rows), `scripts/noti_anonymise.py` keeps the
last 4 digits (the owner's two Techcombank accounts share their last 3) and
masks capitalised names, and `scripts/sim_webhook.py noti-ios --fixture`
replays a fixture. The owner guides in `docs/noti/` (Vietnamese) carry the
shadow-week checklist and the rollback.

## Noti ingestion, phase 0: capture only (unreleased)

Bank-app push notifications forwarded from a phone become a third intake next
to SePay and email. This first phase only **captures** them.

`POST /webhook/notification` authenticates with `Authorization: Bearer
<NOTI_SECRET>` (503 `noti_disabled` while the variable is unset or shorter than
32 characters, so deploying this before setting it is safe), refuses bodies over
16 KB before parsing and a JSON key that appears twice (a raw newline or tab
inside a string is fine: a macro that pastes the text unescaped sends one),
validates and truncates the payload, drops anything that mentions an OTP without storing it, and
appends one raw row to a new `Noti Inbox` tab before it answers. The cell is
written as RAW so a notification that starts with `=` cannot become a formula;
logs carry sizes and ids, never text.

Every capture costs one Sheets read and one write on the quota the money path
shares, so the endpoint is held to a small slice of it: 5 requests a minute per
device (`NOTI_RATE_LIMIT_PER_MIN`) and a fixed 10 a minute for the whole token,
and the sheet write runs off the event loop so a quota backoff cannot freeze
SePay, email or Telegram. Every request that carries the right token, rejected
or not, also counts against an outer 60 a minute and is answered 429 before its
body is read, so a leaked token cannot spend the event loop's CPU on 16 KB
bodies. Nothing is parsed and nothing reaches
`handlers/sepay.py`, so SePay and email behave exactly as before.

Tools for the capture week: `scripts/sim_webhook.py noti-android|noti-ios`,
`scripts/export_noti_fixtures.py` (anonymised test fixtures, never overwrites)
and `scripts/noti_timing_report.py` (notification-vs-email arrival gap per
bank, the figure that decides whether the 180 s dedup window is enough).
Owner guides are in `docs/noti/` (Vietnamese). New settings: `NOTI_SECRET`,
`NOTI_MODE`, `NOTI_MAX_BODY_CHARS`, `NOTI_RATE_LIMIT_PER_MIN`.


## Unreleased

### Added
- **Moves between your own accounts are detected automatically.** When money
  leaves one tracked account and the same amount arrives on another within 10
  minutes (either order), the bot pairs the two, keeps them out of income and
  spending and shows an Undo button. It only pairs when exactly one candidate
  fits on both sides and never relabels a transaction you already categorized.
  If the outgoing half asked for a category first, that picker is turned into a
  one-line note once the pair forms.
- **Unreadable bank emails stop being retried forever.** An email that looks like
  a transaction but matches no parser used to be answered 503, so the sender
  retried it every minute for days. It is now retried a few times (5 attempts or
  30 minutes), then saved (long digit runs cut to the last 4) to a new
  `Email Unparsed` tab, the owner gets one alert per bank per hour, and the
  email is acknowledged. If the save fails it keeps being retried.
- **Rename an account.** `/accounts rename <slug> <new name>` changes the display
  name shown on notices and reports (the slug and its history stay the same).
- **`/lang en` now covers (almost) everything.** About 570 user-facing texts that
  were hard-coded in Vietnamese (daily transaction flow, category pickers, Zalo
  flows, `/manage`, `/cashback`, `/report`, cancel/restore, transfer and account
  texts) now come from the i18n tables with English translations. Sheet data
  values, the `đ` currency suffix and input parsing words stay as they are. A new
  test fails if an English string contains Vietnamese or a key is missing.
- **Which account, on every transaction notice.** The income notice, the category
  picker (including its queued and parked variants) and the keyword auto-categorize
  notice now carry a "🏦 <account name>" line on Telegram and Zalo. An account the
  bot does not know yet shows "chưa xác định".
- **Transfers between your own accounts.** Outgoing transactions get a
  "🔁 Chuyển tiền giữa các tài khoản" button in the category picker (Telegram
  and Zalo). Choosing it flags the row as a transfer and pairs it with the
  matching incoming row: same amount and currency, a different tracked account,
  within 30 minutes, exactly one candidate. It works in either arrival order; an
  incoming row only pairs with an outgoing row you already flagged, never the
  reverse guess. Neither leg counts as spending or income, `/report` counts the
  move once, and balances do not change. Telegram has an undo button.
- `/cancel_tx [row]` — cancel a transaction that already happened. It gives the
  credit limit back, claws the cashback back, and recomputes the whole billing
  cycle, so a later transaction that was refused as `mcc_cap_full` can become
  eligible again. Cancelling is a soft delete: both ledgers key on the row
  number, so the row stays and is marked cancelled, which is also what makes
  restore possible. Income rows and anything older than 30 days are refused in
  both directions. Shipped 2026-09-08 and, for a day, documented nowhere — the
  entry below about the MCC commands says this had already happened once.

### Fixed
- `/lang en` no longer falls back to Vietnamese after a restart or deploy. The
  language lives in the same Bot State row as the flow state, and many flows
  rewrote that row without it; `set_state` now carries it over.
- The interactive API docs were public. `/docs` and `/openapi.json` enumerated
  every webhook and trigger route on a live financial bot, and spelled out that
  `/trigger/*` authenticated by query parameter — the hint you need before going
  looking in logs for one. They are off, and the trigger routes read an
  `Authorization` header now; `?secret=` still works so an existing crontab does
  not break.
- The logs carried the owner's bank account number and a timestamped spend
  history. `append_transaction` logged the raw source key, which IS the account
  number, beside the amount; the ledger, dedup and excluded-event lines logged
  amounts; and the SePay handler logged the raw bank memo, directly under a
  comment telling it never to log bank data.
- The `/recat` picker rendered the bank memo unescaped inside a Markdown code
  span while every sibling call site escaped it. A memo is chosen by whoever
  sends you money, and a leading backtick closes the span and turns the rest
  into a live link inside a message you trust as coming from your own bot.
- Cashback rates were read by the money parser, which treats three digits after
  a separator as thousands grouping. A rate of `0.015` came back as `15.0`, so
  an ordinary 1.5% card would have paid fifteen million đồng on a one-million
  đồng purchase and filled its cycle cap on the spot. Rates have their own
  parser now, which also accepts `1,5%` and refuses anything outside 0–1.
- Money shorthand threw its unit away whenever the number carried a thousands
  group: `1.500k` parsed as 1.500đ, not 1.500.000đ. That number goes straight
  into a ledger leg through `/transfer` and `/cc pay`, and into the opening
  balance through the account wizard.
- Cross-source dedup treated a transaction with no known source as a duplicate
  candidate, contradicting the docstring one screen above it. Since
  `/transfer` and both credit-card payment writers never record a source, a
  transfer followed a minute later by a genuine card spend of the same amount
  ate the card spend.
- A bank notification arriving mid-flow could throw the flow away. The guard
  listing which steps to protect had not been updated when `/manage` grew an
  editable daily cap, so typing a cap was unprotected. It lists what may be
  interrupted now instead, which cannot go stale the same way.
- A notification arriving while a category picker was open replaced it, so
  tapping the picker logged the right category against the *new* transaction's
  amount, drew the wrong day's bar, and destroyed the arriving transaction's
  own flow. It queues behind now, as it already did on Zalo.
- `/accounts assign` counted cancelled transactions into the totals it asks you
  to confirm, on both channels.
- The email amount parser stripped dots but never commas, so an amount with
  decimal places returned 0.0 — writing a 0đ row that the ledger skips, every
  report skips, and nobody is told about.

### Changed
- **The docs and the wiki caught up with the push-notification path and the
  features since.** ARCHITECTURE (EN/VI), SECURITY, QUICK_INTRO, AI_SETUP, the
  docs index, the MacroDroid guide and every wiki page now cover the free iOS
  Shortcut path (one Shortcut for Techcombank, OCB and TPBank, `NOTI_SECRET`,
  `Noti Inbox`), the `Email Unparsed` tab, automatic own-account transfers and
  the 🔁 button, `/accounts rename`, the account line on every notice and the
  full English UI. They no longer present SePay as required or the bot as
  Vietnamese-banks-only. The MacroDroid guide stops telling you to point a
  macro at Cake, whose notification parser reads nothing yet. The README and
  the Shortcut guides show a shared Shortcut for all three banks, with the
  server URL and the secret replaced by placeholders.
- CI pins Python through `.python-version` rather than repeating `3.11` in the
  workflow, and the GitHub Actions are pinned to commit SHAs — which
  `dependabot.yml` had claimed for a while without it being true. `ruff` is in
  `requirements-dev.txt`, so the lint gate is reproducible from
  CONTRIBUTING's instructions instead of only inside CI.
- The privacy guard no longer labels its digests. A bank account number is ten
  digits and a project id is pattern-constrained, so an unsalted SHA-256 of
  either is recoverable by enumeration, and the labels said which digest was
  worth the trouble. Service-account addresses and deployment hostnames are
  matched by shape now, which does not leak at all.
- The scheduled cron workflow skips itself while `BOT_URL` is still the
  template placeholder, instead of failing red about seven times a month on
  this repository. Fork it and set `BOT_URL` and the schedule starts working.

- The MCC map can be corrected, not just extended. `<pattern> <mcc> [label]` now
  re-points a pattern that already exists instead of refusing it as a duplicate,
  `ren <old> <new>` fixes the keyword itself while keeping its MCC and label, and
  `del <pattern>` turns one off. `skip <pattern>` / `unskip <pattern>` manage the
  no-cashback list, which until now could only be added to by tapping a button on
  a live transaction — so a merchant could not be excluded until it charged you
  again, and once excluded there was no way to see it or undo it. The list is now
  shown at the bottom of the MCC screen. Both were only possible by opening the Google
  Sheet by hand — which the bot then ignored, because the MCC cache has no TTL and
  a manual sheet edit invalidates nothing.
- Debit cards are documented as a first-class thing the bot tracks, alongside
  credit cards. No code changed — the account type, the e-mail path and the
  onboarding wizard already supported it; nothing in the docs said so, which is
  the same as not supporting it. A debit card needs an alert e-mail from its
  bank and nothing else: no parser of its own, no YAML template. It skips the
  statement-cycle and cashback machinery, which is what a debit card should do.
- The two channels are described honestly: Telegram is the one this bot is best
  on, Zalo runs alongside it. Zalo's Bot API sends plain text and nothing else,
  so a category picker becomes a numbered list you reply to, messages are never
  edited in place, and formatting is stripped — a platform limit, not missing
  work here. Both READMEs and the Zalo wiki page now carry the comparison, and
  say that anything richer than text lands on Telegram first.
- A "What it costs to run" section in both READMEs, with the free-tier limits of
  every service the bot touches and the arithmetic to work out your own volume.
  Hosting is the only bill (~$5/month on Railway, from ~68,000đ/month self-hosted);
  the quota worth reading twice is SePay's, which counts *incoming* transactions
  only, while this bot mostly records money going out.
- Setting up the Zalo channel is now part of the guide rather than a page you had
  to already know existed: a numbered *Step 7* in both READMEs, and the AI setup
  prompt asks about Zalo once Telegram is working.
- The AI-assisted setup now sits at the top of both READMEs with the prompt
  inline, instead of a link two-thirds of the way down. Setup is mostly
  collecting values and pasting them into one dashboard, which an assistant
  walks a non-technical person through well — so the shortest path to a running
  bot is the first thing the page offers.

### Fixed
- The MCC code is validated as four digits. It was not, and the failure was
  silent: one extra word — `TIKTOK SHOP 5611 Thoi trang` — filed the pattern
  under an MCC of `SHOP`. No card has a rule for `SHOP`, and an inferred MCC with
  no matching rule earns nothing — `compute_cashback` returns a 0đ audit line
  with reason `mcc_not_eligible`. So those swipes earned **nothing** where they
  should have earned the fashion rate, without a prompt and without an error,
  and the entry looked perfectly normal in the list.
- `docs/ZALO_BOT_SETUP.md` described a bot that no longer exists: it said Zalo was
  notification-only, that categorizing had to happen on Telegram, and that
  `ZALO_SECRET_TOKEN` was an optional extra for a "beta". All three were wrong —
  every command works on Zalo through numbered replies, and the secret is
  mandatory whenever the channel is on, because `/zalo/webhook` is public. The
  wiki page also still claimed a Zalo-only deployment was possible; `config.py`
  has never allowed one.
- Money read out of a sheet cell is now read the way the cell is *displayed*.
  Google returns the formatted value, so a Vietnamese-locale sheet shows 50000
  as `50.000` — which `float()` read as fifty. Amounts with repeated separators
  (`1.234.567`) raised instead. Both readers, the cell reader and the typed-input
  parser, now share one rule for what `.` and `,` mean, and agree on every form.
  A typed `1,234,567.89` no longer becomes 123,456,789.
- Nothing is discarded without a record. Every declined event — before the
  ingestion boundary, past the age window, or a cross-source duplicate — is
  appended to an `Excluded Events` tab with its reason. Set `INGESTION_START_AT`
  to the date this installation starts owning transactions and late-arriving
  transactions stop being thrown away; leave it unset and nothing changes.
- Transactions are identified by SePay's own `id` rather than `referenceCode`,
  which is not guaranteed unique. The cross-source duplicate check no longer
  collapses two genuinely distinct spends that share an amount, type and second.

### Removed
- Email parsers for Techcombank and Hang Seng, and the `techcombank_visa`
  cashback template. They were written against one maintainer's mailbox and
  card terms, and nobody else could verify either. The email path itself is
  unchanged — Cake by VPBank remains as the worked example, and adding a bank
  is still one sender in `google_apps_script.js` plus one `_parse_<bank>`.
- The maintainer's own name from the merchant-keyword stop list. Vietnamese
  transfers carry the sender's name, so that list needed one — it is now
  yours to set via `MERCHANT_NOISE_WORDS` in `.env`.

### Changed
- `account_resolver` treats every `email_<bank>` source the same, so a new
  parser needs no change there.
- `card_templates/example_visa.yaml` replaces the Techcombank template as the
  second worked example: per-rule rates, calendar-month caps, no gate.
- `/help` documents the MCC-editing commands, and Zalo finally shows the same
  help as Telegram. The Zalo branch carried its own hand-written copy of the
  command list — hardcoded in Vietnamese, so `/lang` did nothing there, and it
  had drifted: `/recat`, `/pending` and the cashback commands were listed, the
  MCC ones were not, and every future command would have had to be remembered
  in two places. Both channels now render one string, with a short Zalo-only
  note that choices there are made by replying with a number.

## v1.0.0 — 2026-09-01 (Open-Source Release)

Architecture migration from private mono repo. All SaaS/multi-tenant code removed.

### Features

#### 💰 Transaction Tracking
- Record income/expenses via Telegram & Zalo messages
- Auto-detect bank transactions via SePay webhook
- Email parsing for Techcombank, Cake, Hang Seng bank notifications
- Smart categorization with keyword rules
- Sub-category support with budget allocation

#### 💳 Cashback Tracking (NEW)
- Multi-card cashback engine with MCC-based rules
- YAML template system for card configurations
- Built-in templates: Cake Freedom, Techcombank Visa
- `/cashback setup` — wizard to create custom card configs
- `/cashback export` — export config as YAML
- `/cashback savetemplate` — save config as reusable template
- `/cashback seed <template>` — apply template to any card
- `/cashback templates` — list all available templates
- Per-MCC cap tracking with alert notifications
- Per-transaction cap tiers

#### 📊 Reports & Analytics
- Daily spending summary with budget progress
- Weekly recap with category breakdown
- Monthly report with trends analysis
- Cashback overview with per-MCC breakdown

#### 🏦 Account Management
- Multi-account support (bank, cash, credit card)
- Account transfers and credit card payments
- Pending transaction queue for mid-flow webhooks
- Balance tracking across accounts

#### 🔤 Smart Keyword Engine
- Self-learning keyword rules from manual categorization
- Automatic category suggestion after manual picks
- Rule management via `/keywords` command

#### 📧 Email Integration
- Google Apps Script for Gmail → webhook pipeline
- Support for Techcombank, Cake, Hang Seng email formats
- Auto-forward detection for multi-account setups

#### 🌐 Multi-Channel
- Telegram (full feature parity)
- Zalo Bot Platform (full feature parity)
- Channel-aware message rendering

#### 🌍 i18n
- Vietnamese (default) and English
- `/lang` command to switch languages
- 210+ translated keys

#### ⏰ Scheduled Triggers
- Monthly budget allocation prompt
- Weekly spending recap
- Monthly report generation
- Auto-allocation fallback
- Optional daily recap

#### 🔐 Security
- SePay webhook signature verification
- Telegram webhook secret token
- Cron trigger authentication
- Email webhook secret
- Stale transaction guard (configurable age window)
