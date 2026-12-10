# Troubleshooting

Start with the symptom you see.

## Railway deploy failed

Likely causes:

- Missing required variable.
- Invalid `GOOGLE_CREDS_JSON`.
- Bad JSON formatting.

What to check:

- All required Railway variables exist: `BOT_TOKEN`, `CHAT_ID`, `SHEET_ID`, `GOOGLE_CREDS_JSON`, `SEPAY_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `EMAIL_SECRET`, `CRON_SECRET`.
- `GOOGLE_CREDS_JSON` is the full service-account JSON.
- The JSON is one line.
- If Zalo is on, its variables are set too (`ZALO_*` — see [Zalo Setup](Zalo-Setup)). Telegram is required either way.

## Railway URL does not show `status: ok`

Likely causes:

- App crashed during startup.
- Required security secret is missing.
- Google credentials cannot be parsed.

What to do:

1. Open Railway logs.
2. Search for `FATAL` or missing env var names.
3. Fix variables and redeploy.

## Bot does not reply to `/today`

Likely causes:

- Telegram webhook was not set.
- Wrong Railway URL was used.
- `TELEGRAM_WEBHOOK_SECRET` in Railway does not match the `setWebhook` secret.
- Wrong `CHAT_ID`.
- (Zalo) `ZALO_ENABLED` not set, the `/zalo/webhook` URL not registered, or `ZALO_SECRET_TOKEN` / `ZALO_CHAT_ID` mismatch — see [Zalo Setup](Zalo-Setup).

What to do:

```bash
curl "https://api.telegram.org/bot<BOT_TOKEN>/getWebhookInfo"
```

Check that `url` ends with:

```text
/webhook
```

Then run `setWebhook` again if needed.

## Transaction arrives but Google Sheet is empty

Likely causes:

- Google Sheet was not shared with the service-account email.
- Wrong `SHEET_ID`.
- Google Sheets API or Drive API is not enabled.

What to do:

1. Open `credentials.json`.
2. Copy `client_email`.
3. Share the Google Sheet with that email as Editor.
4. Confirm `SHEET_ID` matches the Sheet URL.

## Transactions are duplicated

Likely cause:

- SePay native Google Sheets integration is still enabled.

What to do:

- Disable SePay's native Google Sheets integration.
- Let this bot be the only writer to the Sheet.
- Push path: make sure only one device forwards each bank account's notifications, and that old per-bank Shortcuts are off once you use the shared one (`bank_hint` = `auto`). Otherwise each notification is sent twice.

## SePay says webhook was sent but bot gets nothing

Likely causes:

- Wrong webhook URL.
- SePay API Key does not match `SEPAY_SECRET`.
- Railway app is down.

What to check:

- URL is `https://your-app.up.railway.app/webhook`.
- SePay API Key equals Railway `SEPAY_SECRET`.
- Railway health endpoint works.

## Bank notification on the phone, nothing in the bot (push path)

Check the `Noti Inbox` tab first.

**No new row** means the notification never reached the bot. Likely causes:

- `NOTI_SECRET` is not set on Railway, or shorter than 32 characters (the endpoint answers 503).
- The Shortcut's `Authorization` header is not `Bearer <NOTI_SECRET>` with the same value (401).
- The Shortcut's URL does not end with `/webhook/notification`, or its trigger does not include that bank's app.
- The bank app's notifications are turned off in iOS Settings.

The response codes and what to do for each are in [the push-notification guide](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/README.md). To find out which notification was dropped on the phone, add the log lines from [Shortcut failure log](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/shortcut-failure-log.md).

**A row with status `captured`** means `NOTI_MODE` is `capture`: notifications are only stored. Remove the variable (or set it to `process`) when you are ready to record transactions.

**A row with status `parse_failed`** (you also get an alert) means the bot did not recognise the notification. Only Techcombank, OCB and TPBank have parsers today; with `bank_hint` = `auto`, a notification that fits no bank, or more than one, is never guessed. Cake notifications are not read yet; Cake stays on email.

## A bank email is never recorded

An email that looks like a transaction but matches no parser is retried 5 times or for 30 minutes, then saved to the `Email Unparsed` tab and you get one alert. The original stays in Gmail. The row tells you which sender and subject need a parser; once one exists, the email can be sent again.

## Bot works but only for some commands

Likely causes:

- `CHAT_ID` is wrong.
- Telegram updates are coming from another user or group.

What to do:

- Re-check your `CHAT_ID` using userinfobot.
- Use the bot in a direct chat first.

