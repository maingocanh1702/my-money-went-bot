# Security and Privacy

This project handles bank transaction notifications, so setup should be stricter than a simple demo bot.

## Where your data lives

Your transaction data is written to your Google Sheet. The bot does not use a separate database.

The app may temporarily process incoming webhook payloads while running, but your long-term data store is the Sheet you own.

## What the bot does not need

The bot does not need:

- Your bank login password.
- Your bank card PIN.
- Your full online banking credentials.

It receives transaction notifications from SePay, your bank's notification emails (forwarded by your own Google Apps Script), or your bank app's push notifications (forwarded by a Shortcut or macro on your own phone).

## What happens to a push notification

- A notification that carries an OTP or a verification code is dropped before anything is stored; only a metadata row remains.
- Every run of 8 or more digits (an account number, for example) is cut to its last 4 in every stored field.
- The raw text lands in the `Noti Inbox` tab, and rows older than `NOTI_INBOX_RETENTION_DAYS` (30 by default) are deleted every day.
- The notification only leaves your phone for the bank apps you picked in the Shortcut's trigger. Never pick "any app".

## Who can read the Sheet

Anyone with access to your Google Sheet can read the transaction data.

Keep the Sheet private and only share it with:

- Your own Google account.
- The Google service-account `client_email` used by the bot.

## Why secrets are required

| Secret | Protects against |
|---|---|
| `SEPAY_SECRET` | Fake SePay transaction webhooks |
| `EMAIL_SECRET` | Fake forwarded bank e-mails on `/webhook/email` |
| `TELEGRAM_WEBHOOK_SECRET` | Fake Telegram webhook updates |
| `CRON_SECRET` | Unauthorized calls to `/trigger/*` endpoints |
| `NOTI_SECRET` (optional) | Fake push notifications on `/webhook/notification`. At least 32 characters; unset or shorter, that endpoint stays off |

Without these secrets, a public webhook URL is easier to abuse.

## Files to protect

Never publish:

- `.env`
- `credentials.json`
- Telegram bot token
- Google service-account JSON
- Railway variables

If any secret is leaked, rotate it.

The iOS Shortcut and the Android macro contain your server URL and `NOTI_SECRET`. Never share them, export them with the real secret, or post a screenshot of them.

## If a secret leaks

1. Regenerate the leaked value.
2. Update Railway variables.
3. Update the matching external service, such as Telegram, SePay, the Apps Script, or the Shortcut on your phone.
4. Redeploy if Railway does not restart automatically.
5. For Google credentials, create a new service-account key and delete the old key.

