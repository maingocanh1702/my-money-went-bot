# Setup for Non-Technical Users

Use this path if you do not usually deploy servers. It uses Railway so you do not need to manage Linux, nginx, systemd, or SSL certificates.

> **Telegram or Zalo?** Telegram is required — the bot will not start without its three variables. Zalo is an extra channel you can add **alongside** Telegram, not instead of it. This guide walks through Telegram; add Zalo afterwards with [Zalo Setup](Zalo-Setup).

## Before you start

You need:

- A Telegram **or** Zalo account (this guide shows Telegram; for Zalo see [Zalo Setup](Zalo-Setup))
- A Google account
- A way for transactions to reach the bot — one or more of:
  - a SePay account connected to your bank (Vietnamese banks; free plan: 50 transactions a month);
  - an iPhone with iOS 27 and your bank's app (Techcombank, OCB or TPBank today) for the free push-notification path, no SePay needed;
  - your bank's per-transaction emails in Gmail, for cards.
- A Railway account
- About 30 to 45 minutes

## Terms in plain English

| Term | Meaning |
|---|---|
| Env vars | Settings fields in Railway. You paste values there instead of editing code. |
| Webhook | A URL where Telegram, SePay or your phone's Shortcut sends events to your bot. |
| Service account | A Google robot email that lets the bot write to your Sheet. |
| Secret | A random password-like string used to block unknown requests. |

## The full setup flow

1. Create your Telegram bot with BotFather and save `BOT_TOKEN`.
2. Get your Telegram `CHAT_ID` from userinfobot.
3. Create a new Google Sheet and copy `SHEET_ID`.
4. Create a Google service account, download `credentials.json`, and share the Sheet with the service-account email as Editor.
5. Deploy the repo on Railway.
6. Add all eight Railway variables (see the table below — a missing one stops the app from starting).
7. Set SePay webhook URL to the Railway `/webhook` URL. Without SePay: add `NOTI_SECRET` (at least 32 characters) on Railway and set up the iOS 27 Shortcut ([guide](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/capture-ios27-shortcut.md)); one Shortcut covers every supported bank with `bank_hint` = `auto`.
8. Set Telegram webhook with `TELEGRAM_WEBHOOK_SECRET`.
9. Send `/today` to the bot.
10. Trigger one small transaction and categorize it.

## Values to copy and paste

| Value | Where to get it | Where to paste it |
|---|---|---|
| `BOT_TOKEN` | Telegram BotFather | Railway variable `BOT_TOKEN` |
| `CHAT_ID` | Telegram userinfobot | Railway variable `CHAT_ID` |
| `SHEET_ID` | Google Sheet URL | Railway variable `SHEET_ID` |
| `GOOGLE_CREDS_JSON` | Contents of `credentials.json` | Railway variable `GOOGLE_CREDS_JSON` |
| `SEPAY_SECRET` | A long random string | Railway variable `SEPAY_SECRET` and SePay API Key |
| `TELEGRAM_WEBHOOK_SECRET` | A different long random string | Railway variable `TELEGRAM_WEBHOOK_SECRET` and Telegram `setWebhook` |
| `EMAIL_SECRET` | Another long random string | Railway variable `EMAIL_SECRET` and the `WEBHOOK_SECRET` in `google_apps_script.js` |
| `CRON_SECRET` | Another long random string | Railway variable `CRON_SECRET` |
| `NOTI_SECRET` (optional) | Another random string, at least 32 characters (`openssl rand -hex 32`) | Railway variable `NOTI_SECRET` and the `Authorization` header of the iOS Shortcut |

## Why there are several variables

The bot has three groups of settings:

| Group | Variables | Why they exist |
|---|---|---|
| Identity | `BOT_TOKEN`, `CHAT_ID`, `SHEET_ID` | Tell the app which bot, user, and Sheet to use. |
| Google access | `GOOGLE_CREDS_JSON` | Lets the app write to your Google Sheet on Railway. |
| Security | `SEPAY_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `EMAIL_SECRET`, `CRON_SECRET` | Blocks fake bank webhooks, fake Telegram updates, fake bank emails, and unauthorized cron triggers. |

**All eight are mandatory.** The bot handles money over public webhooks, so it refuses to start if any one is missing rather than running with an unauthenticated endpoint. Set `EMAIL_SECRET` even if you never use the email pipeline, and `SEPAY_SECRET` even if you never use SePay. `NOTI_SECRET` is the exception: it is optional, and without it only the push-notification endpoint is off.

Zalo is an optional **extra** channel on top of Telegram, not a replacement — see [Zalo Setup](Zalo-Setup) for the `ZALO_*` variables.

## Pre-deploy checklist

- [ ] Telegram bot created.
- [ ] `BOT_TOKEN` saved.
- [ ] `CHAT_ID` saved.
- [ ] Google Sheet created.
- [ ] `SHEET_ID` copied.
- [ ] Google Sheets API enabled.
- [ ] Google Drive API enabled.
- [ ] Service account created.
- [ ] `credentials.json` downloaded.
- [ ] Google Sheet shared with the service-account `client_email` as Editor.
- [ ] Railway project created.
- [ ] All eight required Railway variables added: `BOT_TOKEN`, `CHAT_ID`, `SHEET_ID`, `GOOGLE_CREDS_JSON`, `SEPAY_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `EMAIL_SECRET`, `CRON_SECRET`.
- [ ] SePay native Google Sheets integration disabled.

## Success checklist

- [ ] Railway domain opens and shows `{"status":"ok","bot":"Financial Tracking Bot"}`.
- [ ] Telegram bot replies to `/today`.
- [ ] SePay webhook URL ends with `/webhook` (if you use SePay).
- [ ] Push path (if you use it): a bank notification adds a row to the `Noti Inbox` tab with status `recorded`.
- [ ] First small transaction appears in Telegram.
- [ ] Google Sheet tabs are created automatically.
- [ ] The transaction appears in the Sheet.

Next: [Railway Deployment](Railway-Deployment), [Google Sheets Setup](Google-Sheets-Setup), [SePay Setup](SePay-Setup), and the [iOS 27 Shortcut guide](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/capture-ios27-shortcut.md).

