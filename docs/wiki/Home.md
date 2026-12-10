# My Money Went Bot Wiki

This wiki is the longer, task-based manual for My Money Went Bot. The README is the front page; the wiki is where setup details, troubleshooting, privacy notes, and developer references live.

## Start here

- New user: [Setup for Non-Technical Users](Setup-for-Non-Technical-Users)
- Vietnamese user: [Setup cho nguoi khong ranh ky thuat](Setup-cho-nguoi-khong-ranh-ky-thuat)
- Using Zalo instead of (or alongside) Telegram: [Zalo Setup](Zalo-Setup)
- Skipping SePay with a free iPhone Shortcut: [Bank-app push notifications](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/README.md)
- Deploying on Railway: [Railway Deployment](Railway-Deployment)
- Stuck during setup: [Troubleshooting](Troubleshooting)
- Want to understand privacy/security: [Security and Privacy](Security-and-Privacy)
- Want command examples: [Command Reference](Command-Reference)
- Want to develop locally: [Developer Guide](Developer-Guide)

## What the bot does

My Money Went Bot tracks your transactions automatically, into a Google Sheet you own, driven from **Telegram** — the channel this bot is best on — with **Zalo** available as a second channel alongside it. It works for any bank account and any card, credit and debit alike. Transactions reach it from three sources:

- **Your bank app's push notifications — free.** On an iPhone with iOS 27, one Shortcut forwards your bank apps' own push notifications to the bot: no SePay, no ApiPay, no per-transaction fee. Techcombank, OCB and TPBank are supported today, and one Shortcut covers all of them (`bank_hint` = `auto`); any other bank, in any country, needs one small parser. It depends on your phone being on and online. See [the setup guide](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/README.md).
- **Vietnamese bank accounts, via SePay.** SePay turns each bank notification into a webhook; the bot writes the row, tags the account, and asks for a category (or applies a keyword rule). SePay's free plan covers 50 transactions a month — see [SePay Setup](SePay-Setup).
- **Cards — credit and debit.** The bank's own notification emails reach the bot through a Google Apps Script. Both card types use the identical path; a debit card needs nothing but an alert email. This also covers any bank SePay hasn't signed.

Every notice names the account it belongs to, and a move between two of your own tracked accounts is paired automatically so it counts as neither spending nor income. Reports slice by account, category, and week/month/quarter/year. The whole bot speaks Vietnamese or English (`/lang`). On top of the tracking sit monthly budgets, credit-card balances, and cashback tracking — for every swipe the bot works out what it earned (MCC, the card's rate, per-transaction tiers, per-category caps, daily limits, activation gate), and `/cashback` shows the whole statement cycle. Cards are YAML templates in `card_templates/`.

## Recommended setup path

Telegram is the primary channel: `BOT_TOKEN`, `CHAT_ID` and `TELEGRAM_WEBHOOK_SECRET` are required and the bot will not start without them. Zalo is an additional channel you can turn on alongside it — see [Zalo Setup](Zalo-Setup). For most users, use Railway:

1. Create a Telegram bot (or set up Zalo — see [Zalo Setup](Zalo-Setup)).
2. Create a Google Sheet.
3. Create Google service-account credentials.
4. Deploy this repo on Railway.
5. Connect SePay to the Railway webhook URL, or, without SePay, set `NOTI_SECRET` and install the iOS 27 Shortcut ([guide](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/capture-ios27-shortcut.md)).
6. Set the Telegram webhook.
7. Test `/today` and one small transaction.
8. Optional — track your cards too, credit or debit: set up the Gmail → Apps Script forwarder (`google_apps_script.js`) and onboard the card. A credit card can then have cashback added with `/cashback seed <template>`; a debit card is simply tracked. Steps are in the README under *Step 6*.

Detailed guide: [Setup for Non-Technical Users](Setup-for-Non-Technical-Users)

## Wiki pages

- [Setup for Non-Technical Users](Setup-for-Non-Technical-Users)
- [Setup cho nguoi khong ranh ky thuat](Setup-cho-nguoi-khong-ranh-ky-thuat)
- [Railway Deployment](Railway-Deployment)
- [Zalo Setup](Zalo-Setup)
- [Google Sheets Setup](Google-Sheets-Setup)
- [SePay Setup](SePay-Setup)
- [First Transaction Test](First-Transaction-Test)
- [Troubleshooting](Troubleshooting)
- [Security and Privacy](Security-and-Privacy)
- [Command Reference](Command-Reference)
- [Developer Guide](Developer-Guide)
- [FAQ](FAQ)
