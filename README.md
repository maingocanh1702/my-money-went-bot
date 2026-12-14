# 💰 My Money Went Bot

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)

[🇻🇳 Tiếng Việt](README.vi.md)

![My Money Went Bot — automatic transaction tracking for any bank account and card, credit and debit, written to a Google Sheet you own and categorized from Telegram or Zalo; new: a free iOS Shortcut forwards bank-app notifications, no SePay fee](docs/screenshots/banner.png)

**Automatic transaction tracking for any bank account and any card — credit and debit alike.** Every transaction lands in a Google Sheet you own and gets categorized from **Telegram** — or from **Zalo**, if that is where you live. No manual entry, no bank login, no third-party data store.

📱 **New — no SePay subscription needed.** On an iPhone with iOS 27, a free Shortcut forwards your bank app's own push notifications straight to the bot: no SePay, no ApiPay, nothing to pay per transaction. It is built for any bank, in any country, whose app sends push notifications: Techcombank, OCB and TPBank are supported today, one Shortcut can cover all of them, and adding your bank is one small parser. Vietnamese bank accounts can also go through SePay. [How it works →](#any-bank-app--via-push-notifications)

> 🙏 **Credits:** built on top of patterns from [`maddyle8124/spend-less-bot`](https://github.com/maddyle8124/spend-less-bot). Big thanks to Maddy — without that seed this wouldn't exist.

---

## 🤖 Setting it up with an AI assistant

You do not have to be a developer to run this. Setup is mostly collecting a handful of
values from Telegram, Google and SePay, and pasting them into one dashboard — which is
exactly the kind of thing an AI assistant is good at walking you through, one step at a
time, without you touching a line of code.

Open **Claude**, **ChatGPT**, **Gemini**, **Copilot** or **Cursor**, and paste this:

```text
Help me set up this repo:
https://github.com/maingocanh1702/my-money-went-bot

I am not technical. Please guide me step by step using the simplest Railway path.
Do not ask me to edit source code. Ask me for one thing at a time and wait for
my answer before moving on.

Help me collect the required settings:
BOT_TOKEN, CHAT_ID, SHEET_ID, GOOGLE_CREDS_JSON, SEPAY_SECRET,
TELEGRAM_WEBHOOK_SECRET, EMAIL_SECRET, and CRON_SECRET.
All of them are mandatory — the bot refuses to start if any is missing.

Then help me set the Telegram webhook, set the SePay webhook, add the Google
Apps Script that forwards my card notification emails, and test the bot.

If I do not want SePay, set up the free iOS 27 Shortcut path instead
(docs/noti/capture-ios27-shortcut.md, with NOTI_SECRET). SEPAY_SECRET still
has to be set, to any long random string, because the bot checks it at boot.

I also use Zalo. After Telegram works, walk me through adding Zalo as a second
channel: creating the bot in Zalo Bot Manager, finding my ZALO_CHAT_ID with
scripts/zalo_get_updates.py, and setting ZALO_ENABLED, ZALO_BOT_TOKEN,
ZALO_CHAT_ID and ZALO_SECRET_TOKEN, then registering the Zalo webhook.
(Skip this if I say I do not use Zalo.)

Important: do not ask me to paste real secrets into a public chat.
```

<details>
<summary>🇻🇳 Prompt tiếng Việt</summary>

```text
Hãy giúp tôi setup repo này:
https://github.com/maingocanh1702/my-money-went-bot

Tôi không rành kỹ thuật. Hãy hướng dẫn từng bước đơn giản nhất bằng Railway.
Đừng yêu cầu tôi sửa code. Hỏi tôi từng thứ một và chờ tôi trả lời rồi mới đi tiếp.

Hãy giúp tôi lấy đủ các biến cấu hình:
BOT_TOKEN, CHAT_ID, SHEET_ID, GOOGLE_CREDS_JSON, SEPAY_SECRET,
TELEGRAM_WEBHOOK_SECRET, EMAIL_SECRET, và CRON_SECRET.
Tất cả đều bắt buộc — thiếu một biến là bot không khởi động.

Sau đó hướng dẫn tôi set Telegram webhook, set SePay webhook, thêm Google Apps
Script để chuyển email thông báo thẻ, và test bot.

Nếu tôi không muốn dùng SePay, hướng dẫn tôi đường Shortcut iOS 27 miễn phí
(docs/noti/capture-ios27-shortcut.md, với NOTI_SECRET). Vẫn phải đặt
SEPAY_SECRET (chuỗi ngẫu nhiên dài bất kỳ) vì bot kiểm tra biến này khi khởi động.

Tôi có dùng Zalo. Khi Telegram chạy được rồi, hướng dẫn tôi thêm Zalo làm kênh
thứ hai: tạo bot trong Zalo Bot Manager, lấy ZALO_CHAT_ID bằng
scripts/zalo_get_updates.py, set ZALO_ENABLED, ZALO_BOT_TOKEN, ZALO_CHAT_ID và
ZALO_SECRET_TOKEN, rồi đăng ký webhook Zalo.
(Bỏ qua phần này nếu tôi nói tôi không dùng Zalo.)

Lưu ý: đừng yêu cầu tôi paste secret thật vào chat công khai.
```

</details>

**One rule, whichever assistant you use: never paste a real secret into a chat.**
Your bot token, your Google credentials JSON and your `*_SECRET` values go straight
from where you generate them into your Railway dashboard, and nowhere else. An
assistant only ever needs to know *where* to click, not what your values are.

[Full AI setup guide →](docs/AI_SETUP.md) · [Setup for non-technical users →](https://github.com/maingocanh1702/my-money-went-bot/wiki/Setup-for-Non-Technical-Users)

---

## What it does

![How it works — a bank account transaction arrives by SePay webhook and a card swipe, credit or debit, arrives as a notification email via Gmail and Apps Script, and a bank-app push notification arrives free from an iOS 27 Shortcut; the bot deduplicates, resolves the account and categorizes it; the row lands in your Google Sheet and comes back to you on Telegram or Zalo](docs/screenshots/how-it-works.png)

**My Money Went Bot is a personal expense tracker that lives in your Telegram — or Zalo — chat.** It catches your transactions the moment they happen, from three sources at once — use any one of them, or all:

- **Vietnamese bank accounts** — link them to [SePay](https://sepay.vn) and every transfer, card payment or salary arrives as a webhook within seconds. SePay's free plan covers 50 transactions a month; see [What SePay costs](#what-sepay-costs).
- **Cards — credit and debit** — your bank emails you for every swipe, and a small Google Apps Script forwards those emails to the bot. Both card types travel the identical path; a debit card needs no code of its own, only an alert email. This also covers any bank SePay hasn't signed. Costs nothing.
- **Your bank app's push notifications — new, free** — an iOS 27 Shortcut (or an Android notification listener) forwards each notification from your bank app to the bot. No SePay or ApiPay account and no per-transaction fee; the phone does the work. Techcombank, OCB and TPBank today, all from one Shortcut; see [Any bank app — via push notifications](#any-bank-app--via-push-notifications).

Either way the transaction is written to a Google Sheet *you own*, tagged with the account it came from, and categorized with one tap — or with no tap at all, once you've taught the bot a keyword rule. `/report` then slices everything by account, by category, and by week / month / quarter / year.

On top of that tracking sit the things you'd otherwise do by hand: monthly budgets per category, credit-card balances and payments, and **cashback tracking** that tells you what each swipe earned before the statement closes. (A debit card spends money you already have, so it skips the statement-cycle machinery and is simply tracked — which is all most people want from one.)

<details>
<summary>📐 Detailed flow — the two sources, categorizing, and the cashback branch</summary>

```mermaid
flowchart TD
    A[🏦 Bank account<br/>money in / out] -->|SePay webhook| B[🤖 Bot<br/>dedup → resolve account]
    A2[💳 Card — credit or debit<br/>notification email] -->|Gmail → Apps Script| B
    B -.->|source not mapped yet| I[📝 Onboard wizard<br/>name → bank/debit/credit/cash → done]
    I -.->|later tx auto-route| B
    B --> C[📊 Row in your<br/>Google Sheet]
    C --> D{Keyword rule<br/>matches?}
    D -->|✅ yes| E[🎯 Auto-categorized]
    D -->|❌ no| F[💬 You tap a category]
    E --> H[📈 /report<br/>account × category × period]
    F --> H
    C --> K{Credit card?<br/>debit stops here}
    K -->|yes| L[💰 Cashback engine<br/>MCC → rate → per-tx tier<br/>→ cycle cap → daily limit → gate]
    L --> M[🧾 Cashback Ledger<br/>one line per swipe]
    M --> N[💳 /cashback<br/>this statement cycle]

    classDef bank fill:#fef3c7,stroke:#d97706,color:#92400e
    classDef bot fill:#dbeafe,stroke:#2563eb,color:#1e40af
    classDef store fill:#dcfce7,stroke:#16a34a,color:#15803d
    classDef user fill:#fce7f3,stroke:#db2777,color:#9d174d
    classDef out fill:#f3e8ff,stroke:#9333ea,color:#6b21a8
    class A,A2 bank
    class B,E,I,L bot
    class C,M store
    class F user
    class H,N out
```

</details>

**No database. No third-party data store. Single-tenant — one bot per person.** Your Google Sheet IS the entire backend. Your data, your sheet, your rules.

---

## Why this exists

Most personal finance apps (Money Lover, Misa, MoneyKeeper, ...) want your bank credentials, run on their cloud, and gatekeep your data behind a freemium wall. This bot does the opposite:

- **You own the data.** It lives in your Google Sheet. Export, fork, archive, pivot — your call.
- **You see every line of code.** ~16k lines of Python, 440+ tests, no obfuscation and no service in the middle. Audit it, change it, run it.
- **You categorize once.** Auto-categorization via `/keywords` means recurring tx (Spotify, Grab, ...) skip the picker.
- **Reports match your real model** — per-account *and* per-category, across week/month/quarter/year. Not just "monthly category bar chart".
- **Nothing is entered by hand.** Both a bank transfer and a card swipe reach the sheet on their own, so the record is complete rather than whatever you remembered to type in.
- **No paid middleman required.** Bank notifications forwarded by your own phone feed the bot directly, so SePay is an option, not a requirement.

---

## Features

![Feature overview — how transactions are caught from three sources (SePay, notification email, and the free bank-app push path), categorizing and reporting, cashback tracking, the system architecture, supported banks, and the command list](docs/screenshots/features-architecture.png)

The full feature breakdown.

### Catching every transaction

🏦 **Bank accounts, via SePay** — every transfer, card payment or salary that touches a linked account arrives as a webhook within seconds and is tagged with the account it came from. Enable *Tiền ra* only for spending, or both directions to see income too.

📧 **Cards and other banks, via notification email** — `google_apps_script.js` polls Gmail every minute, forwards each notification email exactly once (deduplicated by message id, not by thread) to `/webhook/email`, and `handlers/email_parser.py` turns it into the same transaction payload SePay would have sent. Everything downstream — accounts, categories, reports, cashback — is identical whichever way a transaction arrived. A credit card and a debit card are the same path with a different account type; nothing in the parser or the pipeline distinguishes them.

📱 **Any bank app, via its push notifications** — an iOS 27 Shortcut (or an Android notification listener) forwards the bank app's push notification to `/webhook/notification`. The bot stores it in a `Noti Inbox` tab, masks long account numbers, drops OTP messages, and records the transaction through the same pipeline as SePay and email. It is free and works for banks SePay has not signed, but it depends on your phone being on and online. Setup: [`docs/noti/`](docs/noti/README.md).

🔍 **No duplicates, no gaps** — a transaction that arrives more than once (from SePay, by email, or as a push notification) is dropped by a fuzzy cross-source check, and a webhook retried by SePay is caught by a durable reference ledger.

🤖 **Smart account onboarding** — the first time a transaction arrives from an unmapped source, the bot asks. Three-step wizard: name → type (bank / debit / credit / cash) → done (a credit card also asks for limit, statement day and due day; a debit card doesn't need any of them). Later transactions from that source route themselves.

🏦 **Every notice names its account** — the income notice, the category picker and the keyword auto-categorize notice carry a "🏦 <account name>" line on Telegram and Zalo. `/accounts rename <slug> <new name>` changes that display name; the slug and its history stay the same.

🔁 **Historical backfill** — `/accounts assign <slug>` retroactively links unmapped past transactions to a newly-onboarded account, so nothing is lost between "first webhook" and "wizard complete".

### Making sense of it

⚡ **Auto-categorize** — `/keywords` lets you define patterns ("GRAB" → Daily Spending, "Spotify" → Subscription). Matching transactions skip the prompt entirely.

📊 **Unified `/report` with 2 lenses × 4 periods** — week/month/quarter/year via inline buttons. Toggle account ↔ category lens in-place. No re-typing the command.

🎯 **Smart budget allocation** — `/allocate` sets monthly caps per category. After setup, it returns in *edit mode* — tap one bucket to change its limit, no re-walking the full wizard.

🧾 **Balances and transfers** — outstanding balance per credit card, `/cc pay` to record a payment, `/transfer` for moves between your own accounts, all on an append-only ledger.

🔁 **Moves between your own accounts, detected** — when money leaves one tracked account and the same amount arrives on another within 10 minutes, the bot pairs the two legs, keeps them out of spending and income, and shows an Undo button. It pairs only when exactly one candidate fits on both sides and never relabels a transaction you already categorized. When it cannot be sure, the category picker has a **🔁 Chuyển tiền giữa các tài khoản** button that flags the outgoing leg and pairs it with the incoming one within 30 minutes.

### Credit-card cashback

💳 **Cashback tracking** — because the bot already sees every swipe, it can also work out what each one earned. It classifies the merchant into an MCC using a self-learning keyword → MCC map (when it can't tell, it asks once with the card's categories as buttons and remembers your answer), then applies the card's rate, per-transaction tier caps, the per-category cap for the cycle, daily transaction limits and the activation gate (e.g. "spend 5,000,000đ this cycle to unlock"). Cashback shows as *pending* until the gate is met, and every 0đ line carries a reason (`mcc_unknown`, `mcc_not_eligible`, `daily_limit`, `mcc_cap_full`) so the ledger is auditable. Wrong? Tap **Sai CB** to void it.

🗓 **Statement-cycle aware** — caps and gates reset on the card's statement day, not on the 1st (`cap_period: statement_cycle` or `calendar_month`, per card). `/cashback` shows the live cycle: per-category progress bars, cycle total, spend vs gate, and "need X more to activate".

📇 **Card templates in YAML** — `card_templates/cake_freedom.yaml` for a real card, `card_templates/example_visa.yaml` for the fields it doesn't use. `/cashback seed cake_freedom` applies one in seconds; `/cashback setup` walks you through a card no template covers; `/cashback export` turns a tuned config back into a template you can share. Adding a card nobody has covered is a pull request, not a code change.

### Everywhere

💬 **Two channels — Telegram first, Zalo alongside it.** Every flow exists on both: the category picker, `/report`, `/manage`, `/allocate`, `/keywords`, `/cashback`, `/recat`, `/pending`. But they do not feel the same, and the reason is the platforms, not the bot.

| | Telegram | Zalo Bot Platform |
|---|---|---|
| Pick a category | tap an inline button | reply with a number (`1`, `2`, `0`) |
| Message updates | edited in place as you go | a new message each time |
| Formatting | bold, italic, `code` | stripped to plain text |
| Command menu | the `/` list, published to the client | type the command from memory |
| Long reports | sent whole | chunked at `ZALO_TEXT_LIMIT` (2000 chars) |

Zalo Bot's API sends plain text and nothing else — no inline keyboards, no message editing, no callback answers — so the bot renders every button set as a numbered list and asks you to reply with the number. It works, and people use it daily. It is just more typing.

**So Telegram is the channel that gets the best of this bot, and the one to pick if you have no strong preference.** It is also required either way: `BOT_TOKEN`, `CHAT_ID` and `TELEGRAM_WEBHOOK_SECRET` are mandatory and the bot will not start without them, so Zalo is something you turn on *in addition*, not instead. Anything richer than text that comes later — a spending chart, an image, a document export — can only land on Telegram until Zalo's API grows the ability to carry it.

🌐 **Bilingual UI** — `/lang` switches the whole bot between Vietnamese and English, and the choice survives restarts and deploys. Sheet values, the `đ` suffix and the words the bot reads in your input stay Vietnamese.

🌍 **Any bank, VND-first** — works with anything SePay supports, any bank app that sends push notifications, plus any bank you add an email parser for. A foreign-currency account (HKD, USD, ...) is tracked per-account without polluting VND totals or the daily cap.

---

## Screenshots

**Tracking and reporting.** A transaction auto-categorized from a keyword rule, and the same month reported by category and by account:

<table>
  <tr>
    <td><img src="docs/screenshots/auto-categorize.png" alt="A transaction auto-categorized from a keyword rule, with the budget bar updating" /></td>
    <td><img src="docs/screenshots/report-monthly.png" alt="Monthly report with budget bars and tracking buckets" /></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/report-monthly-category-telegram.png" alt="Category-lens monthly report" /></td>
    <td><img src="docs/screenshots/report-monthly-account-telegram.png" alt="Account-lens monthly report — the same month sliced per bank account" /></td>
  </tr>
</table>

**Cashback.** A Grab ride on a Cake Freedom card: the transaction is logged, the cashback line shows what it earned and that it is still pending, and the gate bar shows how far the cycle is from activation. `/cashback` gives the whole statement cycle at a glance:

<table>
  <tr>
    <td><img src="docs/screenshots/cashback-transaction-telegram.png" alt="A credit-card transaction logged with its cashback line, category cap and activation-gate progress, followed by the keyword-rule prompt" /></td>
    <td><img src="docs/screenshots/cashback-overview-telegram.png" alt="/cashback overview for one statement cycle: rate, gate, billing days, per-category caps with progress bars, cycle total and the amount still needed to activate" /></td>
  </tr>
</table>

The same flows on Zalo — keyword rules and an auto-categorized transaction:

<img src="docs/screenshots/zalo-bot.PNG" width="48%" alt="Keyword rules and an auto-categorized transaction on Zalo" />

**Bank-app push notifications.** The iOS 27 Shortcut, first for Techcombank alone, then one Shortcut for Techcombank, OCB and TPBank together (`bank_hint` = `auto`); the transaction a Techcombank push became on Telegram (a new account onboarded from the notification, then an outgoing transfer asking for its category); and the same alert on Zalo. Names, account numbers and balances are blacked out, and the server URL and secret are replaced by placeholders:

<table>
  <tr>
    <td><img src="docs/screenshots/noti-ios-shortcut.png" alt="iOS 27 Shortcut automation: when a Techcombank notification arrives, POST it as JSON to /webhook/notification" /></td>
    <td><img src="docs/screenshots/noti-ios-shortcut-all-banks.png" alt="One iOS 27 Shortcut automation triggered by notifications from Techcombank, OCB OMNI or TPBank Mobile, posting JSON with bank_hint auto to /webhook/notification; the server URL and NOTI_SECRET are replaced by placeholders" /></td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/noti-telegram.png" alt="Telegram: incoming transfer recorded from a push notification, new account set up from source noti_tcb, outgoing transfer asking for a category" /></td>
    <td valign="top"><img src="docs/screenshots/noti-iphone-push.png" alt="The Techcombank push notification on the lock screen and the bot's Zalo alert for the same transaction" /></td>
  </tr>
</table>

![Demo preview](docs/media/my-money-went-bot-demo-preview.gif)

[Watch the 54-second demo with audio](https://raw.githubusercontent.com/maingocanh1702/my-money-went-bot/main/docs/media/my-money-went-bot-demo.mp4) — one transaction flowing through Telegram, categorization and reporting.

---

## Supported banks and cards

### Bank accounts — via SePay

Whatever [SePay supports](https://sepay.vn/ngan-hang.html), this bot tracks. SePay directly connects to **10 Vietnamese banks** (as of 2026):

| Bank | Code |
|---|---|
| VPBank | VPB |
| ACB | ACB |
| Sacombank | STB |
| VietinBank | ICB |
| MBBank | MBB |
| BIDV | BIDV |
| MSB | MSB |
| TPBank | TPB |
| KienLongBank | KLB |
| OCB | OCB |

A subset (BIDV, MB, VietinBank, ACB, OCB, KienLongBank, MSB) use **direct API integration** for instant webhooks; the rest go through **SMS Banking** which has a slight delay. Either way the bot handles the payload identically.

#### What SePay costs

SePay's **Free** plan is 0đ/month and includes **50 transactions/month**. Going over is allowed — the extra transactions are billed afterwards (pay-as-you-go) — or you can move to a paid plan: **Startup** from 120,000đ/month with a much larger quota, or **Shop** at 70,000đ per store/month with unlimited transactions. SePay's FAQ counts *incoming* transactions toward the quota. For a one-person bot the free plan is usually enough — the quota counts *incoming* transactions only, and this bot mostly records money going out. See [What it costs to run](#what-it-costs-to-run) for the whole picture; check the [pricing page](https://sepay.vn/bang-gia.html) and [FAQ](https://sepay.vn/faq.html) for current terms, they change.

### Cards and other banks — via notification email

| Bank / card | Arrives as | Cashback template |
|---|---|---|
| Cake by VPBank — Freedom card (credit) | notification email | [`card_templates/cake_freedom.yaml`](card_templates/cake_freedom.yaml) |
| Any debit card that emails you per transaction | notification email | — (debit cards are tracked, not scored) |

Cake ships as the worked example. **Any card — credit or debit — and any bank that emails you a per-transaction notification can be added**, and it is deliberately small: one sender in `google_apps_script.js`, one `_parse_<bank>` in `handlers/email_parser.py` returning the same dict `_parse_cake` does, and — for a credit card you also want cashback on — a YAML template ([`example_visa.yaml`](card_templates/example_visa.yaml) shows the fields Cake's template doesn't use). A debit card stops one step earlier: onboard it as type `debit` and it is tracked from then on, no template involved. Nothing else changes: account resolution, dedup, categories, reports and the cashback engine are shared. The email path also costs nothing — Gmail and Google Apps Script are free — so it is the cheapest way to cover a bank SePay has not signed.

### Any bank app — via push notifications

| Bank | Arrives as | Status |
|---|---|---|
| Techcombank | push notification (iOS 27 Shortcut) | parsed and recorded |
| OCB | push notification (iOS 27 Shortcut) | parsed and recorded |
| TPBank | push notification (iOS 27 Shortcut) | parsed and recorded (incoming seen; outgoing assumed to mirror it) |
| Cake by VPBank | push notification | stored only; Cake still uses email until there are samples |

The phone forwards each notification from the bank app you pick; the bot parses it into the same payload as SePay and email, so accounts, categories, reports and dedup are shared. `NOTI_MODE=capture` stores notifications without recording anything, which is the safe way to try it first. Limits worth knowing: the phone must be on and online, and a notification you swipe away before the Shortcut runs is never seen. Adding a bank means a few real notification samples (export and anonymise them with `scripts/export_noti_fixtures.py`) and one parser module like `handlers/noti_parser_tcb.py`, registered in `handlers/noti_parser.py` with a fingerprint in `detect_bank` (what the bank always prints at a fixed place) so the one-for-all Shortcut recognises it. Full guide: [`docs/noti/README.md`](docs/noti/README.md).

---

## What you'll need

| Requirement | Where to get it |
|---|---|
| Telegram account | You probably have one |
| [SePay](https://sepay.vn) account *(optional)* | Connects to your Vietnamese bank accounts (free plan: 50 tx/month). Skip it if you use the push-notification path |
| iPhone with iOS 27 *(optional)* | For the free push-notification path: a Shortcut forwards your bank app's notifications. Android works too |
| Google account | For Google Sheets + Google Cloud — and Gmail + Apps Script if you use the email path |
| Server with public HTTPS | [Railway](https://railway.app) is simplest. Or an Ubuntu VPS + [ngrok](https://ngrok.com) for testing. |
| Python 3.11+ | On your server / Railway |

---

## What it costs to run

Hosting is the only bill. Everything else the bot touches has a free tier that a
personal user does not come close to exhausting.

| Where you host it | Per month | Per year |
|---|---|---|
| **Railway Hobby** | **~$5** (~131,000đ) | ~$60 |
| Vietnamese VPS (cheapest) + `.id.vn` domain | ~68,000đ | ~813,000đ |
| Vietnamese VPS (mainstream) + domain | ~108,000đ | ~1,293,000đ |
| Hetzner CX22 + domain | ~$5.5 (~140,000đ) | ~$66 |
| Oracle Cloud Always Free + domain | ~8,750đ *(domain only)* | ~105,000đ |

Railway needs no domain — you get an HTTPS `*.up.railway.app` subdomain free. Every
VPS route does need one, because SePay, Telegram and Apps Script all refuse plain
HTTP and Let's Encrypt needs a domain to issue against; `.id.vn` is about
105,000đ/year.

**Railway's own free plan cannot run this.** It grants $1 of credit a month and
the bot's RAM alone costs about $2.20, so an always-on service needs Hobby. On
Hobby the $5 covers the usage: measured against Railway's published rates
($10.01/GB-month RAM, $20.01/vCPU-month), this bot sits at roughly **$2.20–$4.50
a month** — one uvicorn process, no database, idle between webhooks. You pay the
$5 minimum, not more.

Oracle's Always Free tier is genuinely 0đ, but Oracle quietly halved the ARM
allocation in 2026 and does not grandfather existing instances. For something
holding your real spending history, weigh that against the ~130,000đ/month it saves.

### Everything else: free, with room to spare

| Service | Free tier | What 150 transactions/month uses |
|---|---|---|
| **iOS Shortcut** (push notifications) | free, no quota | nothing: your phone forwards each notification |
| **SePay** *(optional)* | 50 transactions/month | Counts **incoming only** — see below |
| **Telegram Bot API** | unlimited | — |
| **Zalo Bot Platform** | 3,000 messages/month ([check current terms](https://bot.zapps.me/docs/)) | ~300–440 (10–15%) |
| **Google Sheets API** | ample quotas | far below them |
| **Google Apps Script** | 90 min triggers/day, 20,000 URL fetches/day | ~40–50% of the runtime, ~0% of the fetches |
| **GitHub Actions** (the cron) | unlimited for public repos | a handful of runs a month |

**The SePay number is the one worth reading twice.** Its FAQ defines the quota as
*"tổng số lượng giao dịch tiền vào"* — **incoming transactions only**. This bot
mostly tracks money going *out*, and card transactions arrive by e-mail without
touching SePay at all. A personal user receiving a salary and a few refunds is
looking at 5–15 counted transactions a month against a limit of 50. SePay does not
publish its per-transaction overage rate, so if you expect to be near the line, ask
them before you rely on it.

<details>
<summary>📐 Work out your own numbers</summary>

**Zalo messages per transaction** (Telegram has no such limit):

| Situation | Messages |
|---|---|
| A keyword rule matches → auto-categorized | 1 |
| No rule matches | 2 (numbered picker + confirmation after you reply) |
| Money in | 1 |
| Credit-card swipe with an unmapped MCC | +1 |

So `messages ≈ transactions × (2 − auto_rate) + commands_you_send`. At 0%
auto-categorization you would need **~1,450 transactions a month** — about 48 a day —
to reach 3,000. Every `/keywords` rule you add moves a transaction from 2 messages
to 1, so the channel gets cheaper the longer you use it.

**Apps Script** is the one quota that does *not* scale with your transactions: the
every-minute Gmail trigger burns 1,440 executions a day whether you spend or not.
At ~1.5 s per quiet run that is ~36 min/day of the 90 min/day allowance. If triggers
ever stop silently, drop to every 5 minutes — that costs at most 5 minutes of delay
on card transactions, and nothing at all on SePay ones, which are pushed rather than
polled.

**Google Sheets** grows with transactions but stays trivial: a few thousand API
calls a month against per-minute limits.

</details>

*Prices checked September 2026, converted at ~26,250đ/$: [Railway](https://railway.com/pricing) ·
[SePay](https://sepay.vn/bang-gia.html) · [Vietnamese VPS survey](https://azdigi.com/blog/kien-thuc-vps/bang-gia-thue-vps-viet-nam) ·
[Apps Script quotas](https://developers.google.com/apps-script/guides/services/quotas).
They change — treat this as a starting estimate, not a quote.*

---

## Documentation

- [Quick intro](docs/QUICK_INTRO.md) — what the bot is, in five minutes.
- [Bank-app push notifications](docs/noti/README.md) — forward bank notifications from your phone (iOS 27 Shortcut or Android).
- [AI assistant setup guide](docs/AI_SETUP.md) — paste one prompt into Claude, ChatGPT or Cursor and be walked through the whole setup.
- Not technical? Start with [Setup for non-technical users](https://github.com/maingocanh1702/my-money-went-bot/wiki/Setup-for-Non-Technical-Users).
- Full [wiki](https://github.com/maingocanh1702/my-money-went-bot/wiki): [Google Sheets](https://github.com/maingocanh1702/my-money-went-bot/wiki/Google-Sheets-Setup) · [SePay](https://github.com/maingocanh1702/my-money-went-bot/wiki/SePay-Setup) · [Railway deployment](https://github.com/maingocanh1702/my-money-went-bot/wiki/Railway-Deployment) · [Zalo](https://github.com/maingocanh1702/my-money-went-bot/wiki/Zalo-Setup) · [First transaction test](https://github.com/maingocanh1702/my-money-went-bot/wiki/First-Transaction-Test) · [Command reference](https://github.com/maingocanh1702/my-money-went-bot/wiki/Command-Reference) · [Troubleshooting](https://github.com/maingocanh1702/my-money-went-bot/wiki/Troubleshooting) · [Security and privacy](https://github.com/maingocanh1702/my-money-went-bot/wiki/Security-and-Privacy) · [Developer guide](https://github.com/maingocanh1702/my-money-went-bot/wiki/Developer-Guide)

The wiki pages are versioned in this repo under `docs/wiki/` — edit them there and send a pull request.

---

## Quick start

### Step 1 — Create your Telegram bot

1. Message [@BotFather](https://t.me/BotFather) → `/newbot` → save the token.
2. Message [@userinfobot](https://t.me/userinfobot) → save your chat ID.

### Step 2 — Set up Google Sheets

1. Go to [console.cloud.google.com](https://console.cloud.google.com) → new project.
2. Enable **Google Sheets API** + **Google Drive API**.
3. **IAM & Admin → Service Accounts → Create** → **Keys → Add Key → JSON** → download as `credentials.json`.
4. Create a new Google Sheet. Copy the **SHEET_ID** from the URL.
5. Share the sheet with the service account email (Editor access).

**Sheet tabs auto-create on first webhook** — no manual schema setup. Tabs:

| Tab | Purpose |
|---|---|
| `Đầu ra` | All transactions (one row per tx) |
| `Accounts` | Onboarded accounts (name, type, source_keys) |
| `Account Ledger` | Append-only ledger — source of truth for balances |
| `Pending Accounts` | Onboarding queue (24h TTL) |
| `Budget Config` | Per-month bucket allocations |
| `Sub-category Config` | Optional sub-labels per bucket |
| `Keyword Rules` | Auto-categorize patterns |
| `Bot State` | Wizard / picker state per chat |
| `Monthly Reports` | Archived monthly summaries |
| `Cashback Rules` | MCC-based cashback rules per card |
| `Cashback Tx Tiers` | Per-transaction cap tiers |
| `Cashback Card Config` | Card cashback settings (rate, gate, period) |
| `Cashback Ledger` | Per-MCC cashback earned per cycle |
| `MCC Map` | Keyword → MCC code mapping |
| `Processed Refs` | Durable idempotency claims — one row per transaction identity |
| `Archive` | Rows moved out of the working sheet |
| `Noti Inbox` | Bank-app push notifications as received (long digit runs cut to the last 4, OTPs dropped), with their status; rows older than `NOTI_INBOX_RETENTION_DAYS` are deleted daily |
| `Email Unparsed` | Bank emails that look like a transaction but match no parser, saved after 5 attempts or 30 minutes so they stop being retried |
| `Excluded Events` | Every event the bot declined, with the reason why |

### Step 3 — Set up SePay

1. Sign up at [sepay.vn](https://sepay.vn), connect your bank account(s). The Free plan (50 transactions/month) is enough to start — see [What SePay costs](#what-sepay-costs).
2. **Webhook settings** → URL = `https://<your-domain>/webhook`, authentication = **API Key** with the value of your `SEPAY_SECRET`. Pick which directions to track:
   - **Only spending** → enable **Tiền ra** only.
   - **Spending + income** → enable both **Tiền ra** and **Tiền vào**.

   (Income tx are logged but skip the category picker — see [Why this exists](#why-this-exists).)
3. ⚠️ **Disable SePay's native Google Sheets integration** — this bot writes its own rows; doubling = duplicate transactions.

Cards — credit and debit — and banks SePay doesn't cover come in through email instead: see [Step 6](#step-6--track-your-cards-too-credit-and-debit-optional).

### Step 4 — Deploy

```bash
git clone https://github.com/maingocanh1702/my-money-went-bot.git
cd my-money-went-bot
cp .env.example .env
# Fill the required values in .env: BOT_TOKEN, CHAT_ID, SHEET_ID,
# GOOGLE_CREDS_JSON (or GOOGLE_CREDS=credentials.json), SEPAY_SECRET,
# TELEGRAM_WEBHOOK_SECRET, CRON_SECRET, EMAIL_SECRET
# (plus ZALO_SECRET_TOKEN when ZALO_ENABLED=true)
```

Those are the ones the bot refuses to start without. Everything else has a
working default — `.env.example` documents each one in full, and these are the
ones most people eventually touch:

| Optional | Default | Set it when |
|---|---|---|
| `INGESTION_START_AT` | unset | You want a clean start date. Transactions before it are declined (and logged); after it, a late arrival is recorded rather than dropped. Recommended on a fresh install. |
| `MERCHANT_NOISE_WORDS` | empty | Vietnamese transfers carry the sender's name — add yours so the bot does not learn it as a merchant. |
| `TX_MAX_AGE_MINUTES` | `10` | Only while `INGESTION_START_AT` is unset. Raise it if your bot can be down longer than 10 minutes. |
| `EMAIL_TX_MAX_AGE_MINUTES` | `10080` | Same, for the e-mail path, where Gmail polling adds delay. |
| `SEPAY_LEGACY_REF_LOOKUP` | `true` | Leave on. Turn off once SePay's retry window has passed since the identity upgrade deployed. |
| `ZALO_TEXT_LIMIT` | `2000` | Zalo truncates long messages differently than documented. |
| `NOTI_SECRET` | unset | You use the push-notification path. At least 32 characters (`openssl rand -hex 32`); unset or shorter, `/webhook/notification` answers 503 and the rest of the bot runs normally. |
| `NOTI_MODE` | `process` | Set `capture` for the first days of the push path: notifications are only stored in `Noti Inbox`, nothing is recorded. |
| `NOTI_INBOX_RETENTION_DAYS` | `30` | How long raw notification text stays in `Noti Inbox`. |


**Railway** (recommended):

1. Push your fork to GitHub.
2. [railway.app](https://railway.app) → New Project → Deploy from GitHub repo.
3. Add every required env var in the Railway dashboard. For `GOOGLE_CREDS_JSON`, paste the full JSON as one line; generate a distinct long random value for each `*_SECRET` variable. If Zalo is enabled, set `ZALO_SECRET_TOKEN` too.
4. Railway gives you a `*.up.railway.app` URL — use that as your SePay webhook URL.
5. Register the Telegram webhook:
   ```bash
   curl -X POST "https://api.telegram.org/bot<BOT_TOKEN>/setWebhook" \
     -d "url=https://<your-app>.up.railway.app/webhook" \
     -d "secret_token=<TELEGRAM_WEBHOOK_SECRET>"
   ```

**VPS** (Ubuntu 22.04). The webhooks must be reachable over **HTTPS** — SePay,
Telegram and Apps Script all refuse plain HTTP — so `setup.sh` does the whole
thing: virtualenv, a `mmwbot` systemd unit that reads your `.env`, an nginx
reverse proxy, and a Let's Encrypt certificate.

```bash
# on your machine
scp -r ./my-money-went-bot ubuntu@<vps-ip>:~/

# on the VPS, with .env and credentials.json already in place
cd ~/my-money-went-bot
sudo bash setup.sh your-domain.com

systemctl status mmwbot
journalctl -u mmwbot -f          # watch logs
curl https://your-domain.com/healthz
```

Point your DNS A record at the VPS before running it — certbot verifies the
domain over HTTP and fails without it.

### Step 5 — First run

1. Open a chat with your bot on Telegram, send `/today` — bot should reply.
2. Make a small test transaction through your bank — within a few seconds the bot pings: *"Account chưa map"* + *"Khoản này thuộc mục nào?"*.
3. Tap **✅ Setup** → onboard the account (name → type).
4. Tap a category for the transaction.
5. Type `/report` → see your spending breakdown.

Future tx from the same account auto-route. Set up `/keywords` rules to auto-categorize recurring tx.

### Step 5b — Turn on the scheduled reports (two minutes, easy to forget)

The weekly recap, the monthly report and the month-start allocation prompt are
fired by GitHub Actions, not by the bot itself. A fresh fork has the schedule
but not the address, so **nothing fires until you do this**:

1. Edit `.github/workflows/cron.yml` and replace `BOT_URL: https://YOUR-APP.up.railway.app` with your own deployment URL.
2. In your repo: **Settings → Secrets and variables → Actions → New repository secret** → name `CRON_SECRET`, value the same as your `CRON_SECRET` env var.
3. Commit. Fire one by hand to check: **Actions → Scheduled triggers → Run workflow → `weekly`**.

GitHub pauses scheduled workflows after ~60 days without repository activity; any push re-enables them.

### Step 6 — Track your cards too, credit and debit (optional)

SePay covers bank accounts. Cards — and any bank SePay hasn't signed — reach the bot through their notification emails instead, forwarded by a Google Apps Script. A debit card works exactly like a credit card here: if your bank emails you when you spend, that email is all the bot needs. The only difference comes at onboarding, where you pick the account type — a credit card then also gets cashback tracking, a debit card is simply tracked.

1. Generate `EMAIL_SECRET` (`openssl rand -hex 16`) and set it on Railway.
2. Go to [script.google.com](https://script.google.com) → New project → paste [`google_apps_script.js`](google_apps_script.js).
3. Replace the placeholder at the top: `WEBHOOK_URL` = `https://<your-domain>/webhook/email`. The secret is not written in the file: open **Project Settings → Script properties** and add `WEBHOOK_SECRET` = your `EMAIL_SECRET`.
4. Run `checkBankEmails` once to grant Gmail access, then run `bootstrapProcessed` once so the bot does not replay your whole inbox.
5. **Triggers → Add trigger** → `checkBankEmails` → time-driven → every minute.
6. Make one small purchase with the card. The bot pings; onboard the source as **🧾 Credit** (it asks for limit, statement day and due day).

Every swipe is now tracked like any other transaction. To add cashback on top, run `/cashback templates` → `/cashback seed cake_freedom <card-slug>` (or `/cashback setup <card-slug>` for a card no template covers); from then on each swipe replies with what it earned and `/cashback` shows the current statement cycle.

### Step 7 — Add Zalo alongside Telegram (optional)

If Zalo is where you actually read messages, the bot can run there too — **as well as** Telegram, not instead of it. Telegram stays required (`BOT_TOKEN`, `CHAT_ID`, `TELEGRAM_WEBHOOK_SECRET`); this adds a second place the same bot talks to you. Read [what Zalo can and cannot do](#everywhere) first — the short version is numbered replies instead of buttons.

1. **Create the bot.** Open Zalo → find the **Zalo Bot Manager** OA → create a bot. The name must start with `Bot` (e.g. `Bot ChiTieu`). Zalo messages you the **bot token**; copy it.
2. **Find your chat id.** Send your new bot any message ("hi" is fine), then run:

   ```bash
   ZALO_BOT_TOKEN=<your-token> python3 scripts/zalo_get_updates.py
   ```

   It checks the token, then prints the id of whoever messaged the bot. That id is `ZALO_CHAT_ID` — and it is also the *only* sender the bot will accept; everyone else is ignored.
3. **Generate a webhook secret:** `openssl rand -hex 32` → this is `ZALO_SECRET_TOKEN`.
4. **Set four variables on Railway** and redeploy:

   | Variable | Value |
   |---|---|
   | `ZALO_ENABLED` | `true` |
   | `ZALO_BOT_TOKEN` | from step 1 |
   | `ZALO_CHAT_ID` | from step 2 |
   | `ZALO_SECRET_TOKEN` | from step 3 |

   `ZALO_SECRET_TOKEN` is **mandatory** once `ZALO_ENABLED=true` — the bot refuses to start without it, because `/zalo/webhook` is a public endpoint.
5. **Register the webhook** so Zalo can reach the bot:

   ```bash
   curl -X POST "https://bot-api.zaloplatforms.com/bot<ZALO_BOT_TOKEN>/setWebhook" \
     -H "Content-Type: application/json" \
     -d '{"url":"https://<your-domain>/zalo/webhook","secret_token":"<ZALO_SECRET_TOKEN>"}'
   ```

6. **Test it.** Send `/today` on Zalo — it should reply. Then make one small transaction: it lands on Telegram *and* Zalo, and if no keyword rule matches, Zalo shows a numbered category list you answer with a number.

Turning it off is one variable: `ZALO_ENABLED=false` and redeploy. If the Zalo API fails at any point the transaction is still written to your Sheet and Telegram still gets its message — the Zalo send is best-effort and never blocks anything.

Full details, including troubleshooting: [Zalo setup](docs/ZALO_BOT_SETUP.md) · [wiki page](https://github.com/maingocanh1702/my-money-went-bot/wiki/Zalo-Setup).

---

### Step 8 — Read bank-app notifications from your phone (optional, free)

For a bank SePay does not cover, or to drop the SePay fee altogether, your iPhone can forward the bank app's own push notifications to the bot. You build the Shortcut yourself on your phone. There is no link to import, because a shared Shortcut would carry your secret (see the warning below).

**You need:** the bot already deployed, an iPhone on iOS 27 or later, notifications switched on for your bank app, and a phone that is on and online. Android: [`docs/noti/capture-android-macrodroid.md`](docs/noti/capture-android-macrodroid.md).

**A. On the server**

1. Generate a secret: `openssl rand -hex 32`. It must be at least 32 characters, or the endpoint answers `503 noti_disabled`.
2. Set it on Railway as `NOTI_SECRET`. For the first days also set `NOTI_MODE=capture`: notifications are stored in a `Noti Inbox` tab and nothing is recorded. Remove it (or set `NOTI_MODE=process`) when you are happy with what arrives.
3. Check the endpoint with a notification that has no amount. Expect `200`:

   ```bash
   curl -i -X POST "https://<your-domain>/webhook/notification" \
     -H "Authorization: Bearer $NOTI_SECRET" \
     -H "Content-Type: application/json" \
     -d '{"platform":"ios","bank_hint":"tcb","title":"Test","body":"Connection test","device_id":"curl-test"}'
   ```

   Do not test with a made-up amount: in `process` mode a Techcombank-shaped notification becomes a real transaction.

**B. On the iPhone** (menu names can differ slightly between iOS 27 builds)

1. **Shortcuts → Automation → +**, pick the **Notification** trigger ("When I receive a notification from an app") and choose **your bank apps only**: one, or every supported bank you use (Techcombank, OCB, TPBank) in the same trigger. Do not add apps of banks without a parser (their notifications would leave the phone for nothing) and no other apps. Leave the title/body filters empty: the server does the filtering. Set it to **run immediately**, not "ask before running".
2. Add **Format Date**. Input: the notification's date. Format: **ISO 8601, with the time** (for example `2026-12-04T17:26:09+07:00`). Do not skip this: a notification with a missing or date-only `posted_at` cannot be recorded.
3. Add **Get Contents of URL**: URL `https://<your-domain>/webhook/notification`, method `POST`, header `Authorization` = `Bearer <NOTI_SECRET>`, request body **JSON**. Add these fields (all text) right inside the action, no separate Dictionary needed:

   | Key | Value |
   |---|---|
   | `platform` | `ios` |
   | `bank_hint` | `auto`: the bot recognises the bank from the notification. Or type the bank in (`tcb`, `ocb`, `tpb`) for a Shortcut that listens to one bank only |
   | `title` | the notification's title |
   | `subtitle` | the notification's subtitle (skip if there is none) |
   | `body` | the notification's body |
   | `posted_at` | the result of **Format Date** |
   | `device_id` | any name, e.g. `iphone-1` |
   | `client_version` | any text, e.g. `ios-shortcut-1` |

   Send `title`, `subtitle` and `body` as separate keys, exactly as above. A Shortcut that joins title and body into one text block cannot be read for any bank.

   **One Shortcut for every bank.** With `bank_hint` = `auto` the bot looks only at what the bank prints at a fixed place (Techcombank: a `+ VND …` / `- VND …` title and an `Account:` first line; OCB: a `D/M H:MM` date followed by `Tài khoản:`; TPBank: a `(TPBank):` first line), never at the transfer memo, which the sender writes. That only picks the parser, which still checks every line. A notification that fits no bank, or more than one, is never guessed: if it carries an amount it ends `parse_failed` and you get an alert. Switching from one Shortcut per bank to one for all records nothing twice, but turn the old per-bank Shortcuts off, or each notification is sent twice. A shared Shortcut for all three banks is shown under [Screenshots](#screenshots).

4. Recommended: before that action, add an **If** that stops the Shortcut when the title or body contains `OTP`, `mã xác thực` or `mật khẩu`. The server drops OTP messages anyway, but this keeps them from leaving the phone at all.
5. The first time it runs, iOS asks whether the Shortcut may connect to your domain. Choose **Always Allow**, or later runs silently fail to send.

**Option B (experimental): import a ready-made template.** Instead of building steps 2 to 5 by hand, the Shortcut can be shared as a template that asks you only for your server address and your secret when you import it. This is not published yet: how it is built and what still has to be tested on a real phone is in [`docs/noti/shortcut-template.md`](docs/noti/shortcut-template.md).

**C. Test it.** Make a small transfer. A few seconds later a row appears in `Noti Inbox` with `platform = ios`; its `status` is `recorded` in `process` mode (`captured` in `capture` mode), and the bot pings you as usual. No row? Run the **Get Contents of URL** action by hand and read the reply: `401` wrong token, `503 noti_disabled` secret missing or too short, `422` a missing field (the Railway log names it). More in [`docs/noti/README.md`](docs/noti/README.md).

> ⚠️ **Do not share your Shortcut, and never post a screenshot of it.** The server URL and `NOTI_SECRET` live inside it. Anyone holding the secret can post fake transactions into your Sheet. If you want to show someone how, share these steps, or a copy with `YOUR_SECRET` as a placeholder. If a Shortcut with your real secret was ever shared, change `NOTI_SECRET` on Railway and update your phone.

**Limits worth knowing:** the phone must be on and online; a notification you swipe away before the Shortcut runs is never seen; a Shortcut has no retry queue; and one bank account should be forwarded from **one** device only, or a transfer can be recorded twice. After a few days, run `scripts/noti_reconcile.py --bank <bank>` to check nothing is missed or doubled.

## Bot commands

| Command | What it does |
|---|---|
| `/today` | Today's spending vs daily cap (Daily Spending bucket). |
| `/report [period]` | Full spending report. Inline buttons for week/month/quarter/year × account/category lens. |
| `/accounts` | List configured accounts. `/accounts add` opens the wizard. `/accounts assign <slug>` bulk-tags historical txs. `/accounts rename <slug> <new name>` changes the display name. |
| `/manage` | Add / rename / delete categories. Per-bucket edit-amount. |
| `/keywords` | Manage auto-categorize rules. |
| `/allocate` | Edit budget. Wizard on first run, per-bucket edit-mode after. |
| `/cashback` | Credit-card cashback: rules, MCC map, billing cycle, overview. |
| `/cashback templates` | List available YAML card templates. |
| `/cashback seed <template> [cc]` | Apply a template — `cake_freedom`, or your own. |
| `/cashback setup [cc]` | Wizard to create custom cashback rules from scratch. |
| `/cashback export [cc]` | Export card config as YAML template. |
| `/cashback savetemplate [cc]` | Save current config as a reusable template. |
| `/transfer <amount> <from> <to>` | Record an internal transfer between tracked accounts. Usually not needed: a move between two tracked accounts is paired automatically, or with the 🔁 button in the category picker. |
| `/cc pay <amount> [bank] <cc>` | Record a credit-card payment. |
| `/recat [row]` | Re-categorize a past transaction. No argument → pick from the 8 most recent; `/recat <row>` targets a sheet row directly. |
| `/cancel_tx [row]` | Cancel a past transaction: gives the credit limit back and claws the cashback back. No argument → pick from the 3 most recent, page back up to 30 days. Reversible. |
| `/pending` | Categorize transactions queued while you were mid-flow. |
| `/lang` | Switch bot language (vi/en). The choice is kept across restarts. |
| `/cancel` | Abort the current multi-step flow. |
| `/help` | Command list. |

💡 Wherever the bot asks for an amount, Vietnamese shorthand works: `500k`, `3tr`, `3tr5`, `1m2`, `2 triệu` — all parsed as VND. Every command also works on Zalo; where Telegram shows buttons, Zalo shows a numbered list you reply to.

---

## Architecture

Three inputs, one pipeline, one spreadsheet. The diagram shows the two longest-standing ones; the third, bank-app push notifications from your phone, enters at `POST /webhook/notification` and joins the same pipeline (`handlers/noti_parser.py` instead of `email_parser`).

```
 bank accounts                          cards (credit + debit) / other banks
┌──────────────┐                        ┌──────────────┐   ┌─────────────────┐
│ VN bank      │  money in / out        │ Bank e-mail  │   │ Google Apps     │
│ (via SePay)  │ ──── webhook ───┐      │ notification │──►│ Script (Gmail,  │
└──────────────┘  POST /webhook  │      │              │   │ every minute)   │
                                 │      └──────────────┘   └────────┬────────┘
                                 ▼                                  │ POST /webhook/email
                    ┌────────────────────────────┐◄─────────────────┘
                    │  FastAPI bot (Railway/VPS) │
                    │  ├ email_parser  → same payload shape as SePay
                    │  ├ account_resolver → which account / card
                    │  ├ dedup (ref + fuzzy cross-source)
                    │  ├ transaction row + category (rule or tap)
                    │  └ cashback_engine → MCC · rate · tiers · caps · gate
                    └──────────────┬─────────────┘
                                   │ rows                 ┌────────────────┐
                                   ▼                      │ You            │
                    ┌────────────────────────────┐        │ Telegram / Zalo│
                    │ Google Sheet (yours)       │◄──────►│ tap category,  │
                    │ Đầu ra · Accounts · Ledger │ Bot API│ /report,       │
                    │ Cashback Ledger · MCC Map  │        │ /cashback      │
                    └────────────────────────────┘        └────────────────┘
```

**Source of truth = ledger tables.** `running_balance` is a cache recomputed from the `Account Ledger` on every write, and cashback is one `Cashback Ledger` line per transaction — `/cashback` is a read over that ledger for the current statement cycle, never a separately stored total. See [`handlers/account_resolver.py`](handlers/account_resolver.py), [`handlers/cashback_engine.py`](handlers/cashback_engine.py) and [`sheets.py`](sheets.py).

**The cashback pipeline, per transaction:** `email_parser` (or SePay) → `account_resolver` picks the card → the row is written → `cashback_engine` classifies the merchant via `MCC Map` (asking you once if it can't) → finds the card's rule for that MCC → applies the rule's rate (or the card's default) → caps it by the per-transaction tier → caps it by what's left of that MCC's cycle cap → checks the daily transaction limit → marks it *pending* until the cycle's spend passes the activation gate. The result is appended to `Cashback Ledger` and summarized in the reply. The engine is pure (no I/O) so all of that is unit-tested against an in-memory sheet.

### Project layout

```
.
├── main.py                       # FastAPI entry — routes all webhooks (TG + Zalo + email)
├── config.py                     # Reads env vars, sheet tab names
├── sheets.py                     # All Google Sheets read/write logic
├── telegram_api.py               # Telegram Bot API wrapper
├── messenger.py                  # Multi-channel send layer (Telegram + Zalo)
├── i18n/                         # UI strings — vi.py / en.py, /lang switches
├── handlers/
│   ├── sepay.py                  # Incoming SePay webhook handler
│   ├── email_parser.py           # Bank notification emails → SePay-shaped payload
│   ├── account_resolver.py       # Maps payload → account_id
│   ├── accounts.py               # /accounts wizard + onboarding + backfill
│   ├── transaction.py            # Category picker + confirmation flow
│   ├── allocation.py             # /allocate budget wizard + edit mode
│   ├── manage.py                 # /manage categories (+ daily cap)
│   ├── keywords.py               # /keywords auto-categorize rules
│   ├── cashback.py               # /cashback command (rules, MCC, cycles)
│   ├── cashback_engine.py        # Pure cashback computation (no I/O)
│   ├── report.py                 # Unified /report (account + category lenses)
│   ├── reports.py                # /today snapshot + daily recap
│   ├── zalo_queue.py             # Durable Zalo pending-tx queue (/pending)
│   └── zalo_render.py            # Zalo plain-text summaries
├── card_templates/               # YAML cashback card templates
│   ├── __init__.py               # Loader, validator, exporter, cache
│   ├── schema.py                 # CardTemplate, CardConfig, RuleConfig dataclasses
│   ├── validate.py               # Standalone CLI validator
│   ├── cake_freedom.yaml         # Cake by VPBank Freedom — a real card
│   └── example_visa.yaml         # Sample template: per-rule rates, calendar month
├── scripts/
│   ├── sim_webhook.py            # POST fake SePay / Cake payloads to a local bot
│   ├── zalo_get_updates.py       # Print the Zalo sender ids that messaged your bot
│   ├── cashback_reconcile.py     # End of cycle: ledger estimate vs what the bank actually paid
│   ├── check_no_personal_data.py # CI guard: no real account ids / secrets in the tree
│   └── check_parity.sh           # Diff this repo against a private fork
├── tests/unit/                   # Unit tests, in-memory FakeSpreadsheet
├── google_apps_script.js         # Gmail → /webhook/email forwarder (the email path)
├── .env.example                  # Template — copy to .env and fill in
├── crontab.txt                   # Example cron jobs (VPS reference; prod = GitHub Actions)
├── setup.sh                      # VPS bootstrap script
├── railway.toml                  # Railway deploy config
├── requirements.txt        # runtime dependencies
└── requirements-dev.txt    # runtime + test dependencies
```

---

## Security ⚠️

A few things to be careful about — this handles bank notification data:

**1. Protect your `.env` and `credentials.json`.** These are the keys to your bot. Anyone with them reads your spending data.

```bash
chmod 600 .env credentials.json
```

Never commit either to GitHub — `.gitignore` already blocks them.

**2. Webhook authentication is mandatory in production.** The app refuses to start until every secret below is configured. This prevents an accidentally public financial webhook.

| Env var | Protects | Without it |
|---|---|---|
| `SEPAY_SECRET` | `/webhook` (SePay payloads) | App will not start |
| `TELEGRAM_WEBHOOK_SECRET` | `/webhook` (Telegram updates) | App will not start |
| `CRON_SECRET` | `/trigger/*` | App will not start |
| `EMAIL_SECRET` | `/webhook/email` | App will not start |

`NOTI_SECRET` protects `/webhook/notification`, the push-notification path. It is optional and fails closed instead: unset or shorter than 32 characters, that endpoint answers 503 and everything else keeps running.

For `TELEGRAM_WEBHOOK_SECRET`, re-register the webhook with the same value (`setWebhook` + `secret_token` — see `.env.example`). For `CRON_SECRET`, send it as an `Authorization: Bearer <value>` header, as `crontab.txt` and `.github/workflows/cron.yml` do (`?secret=<value>` still works, but a query string ends up in access logs). Keep a WAF such as Cloudflare in front of your Railway app as an additional network layer.

**3. Use SSH keys, not passwords.** If you VPS-deploy, password SSH is brute-forceable:

```bash
ssh-keygen -t ed25519
ssh-copy-id root@your-server
# Then in /etc/ssh/sshd_config:
#   PasswordAuthentication no
```

**4. Bot only talks to your `CHAT_ID`.** Hardcoded check — no one else can interact even if they find the bot name.

**5. No banking credentials touch this code.** The bot receives transaction *notifications* (amount + description) from SePay. Your bank login, card numbers, etc. never pass through.

**6. PII in descriptions.** SePay's payload includes raw transfer descriptions which may contain partner names, account numbers, references. These get written to the `Description` column. Anyone with read access to your Sheet sees this — keep the Sheet private.

---

## Troubleshooting

| Problem | Check |
|---|---|
| No message when transaction happens | Service running? `systemctl status mmwbot` or Railway logs |
| Bot crashed | `journalctl -u mmwbot -n 50` |
| Wrong amounts in sheet | Check logs for `DEBUG append_transaction:` |
| Duplicate rows in sheet | Make sure SePay's native Sheets integration is disabled |
| Daily recap at wrong time | Server in UTC? Shift cron hours by -7 from ICT |
| `/allocate` not saving | Check logs for `[allocate]` messages |
| Bot doesn't auto-route tx from known account | Check that `source_keys` cell in `Accounts` tab has the right SePay account number |

---

## Updating the bot

```bash
# On your server
cd /path/to/my-money-went-bot
git pull
systemctl restart mmwbot
journalctl -u mmwbot -f   # watch logs
```

On Railway: just push to your fork, Railway auto-deploys.

---

## Roadmap (deferred)

Intentionally out of scope for now:

- 💬 **Facebook Messenger bot** — same UX as Telegram, another front-end.
- 🎮 **Discord bot** — for users who live in Discord, not Telegram.

Shipped from the original roadmap: credit cards + cashback, manual `/transfer`
and automatic pairing of moves between your own accounts, email ingestion for
banks outside SePay, bank-app push notifications (iOS 27 Shortcut, one for every
bank), multi-currency accounts, a full English UI, and a Zalo channel.

---

## Development

```bash
pip install -r requirements-dev.txt   # runtime + test dependencies
pytest tests/unit/ -v
```

440+ unit tests use an in-memory `FakeSpreadsheet` — zero Google API calls during tests. The cashback engine is pure, so its money math is tested line by line (caps, tiers, daily limits, gate, cycle boundaries). Tests with `@freeze_time` need `freezegun` for deterministic period assertions. CI also runs `scripts/check_no_personal_data.py`, which fails the build if a real account identifier or secret ever lands in the tree.

To poke a local bot without a bank: `python scripts/sim_webhook.py sepay --amount 50000 --type out --desc "highland"` or `... email-cake --amount 50000 --type out --desc "PAYOO BHX"`.

---

## Contributing

See **[CONTRIBUTING.md](CONTRIBUTING.md)** for setup and pull-request expectations, and **[SECURITY.md](SECURITY.md)** for how to report a vulnerability and how to keep your own deployment's secrets safe.

The most useful contribution needs no Python: cashback cards are YAML in `card_templates/`, so adding one for a bank nobody has covered is a pull request, not a code change.

Contributions welcome — issue / PR / fork. Be opinionated about scope: this bot is intentionally minimal. Features outside the [Roadmap](#roadmap-deferred) are unlikely to be merged but happy to discuss.

When opening a PR:
- Include tests for new behavior.
- Match existing code style (functional helpers, docstrings, no over-engineering).
- For UX changes, attach a Telegram screenshot.

---

## Acknowledgments

This project started as a fork-and-rewrite of [`maddyle8124/spend-less-bot`](https://github.com/maddyle8124/spend-less-bot). The core idea — Telegram bot + SePay webhook + Google Sheet — comes from there. My Money Went Bot adds the credit-card cashback engine and YAML card templates, the email ingestion path for cards and banks outside SePay, per-account tracking with an append-only ledger, unified multi-period reports, the account onboarding wizard, a Zalo channel, and a number of UX refinements.

---

## License

[MIT](LICENSE) — fork it, ship it, sell it.

If you build something cool on top, a backlink or shoutout is appreciated but not required.
