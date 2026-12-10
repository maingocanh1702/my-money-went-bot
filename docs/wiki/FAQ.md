# FAQ

## Do I need to know programming to use this?

Not necessarily. Use the Railway setup path. You still need to copy tokens and secrets carefully, but you do not need to edit the Python code.

## Why does the bot need so many variables?

They fall into three groups:

- Identity: which chat channel (Telegram and/or Zalo), which user, and which Google Sheet to use.
- Google access: permission to write to your Sheet.
- Security: random secrets that block fake webhooks and unauthorized triggers.

## Does the bot store my bank password?

No. It receives transaction notifications from SePay, from your bank's notification emails, or from your bank app's push notifications forwarded by a Shortcut on your own phone. It does not need your bank login password or card PIN. A push notification that carries an OTP is dropped before anything is stored, and long account numbers are cut to their last 4 digits.

## Do I have to pay for SePay?

No. SePay is one of three ways in. On an iPhone with iOS 27, a free Shortcut forwards your bank app's push notifications instead (Techcombank, OCB and TPBank today, one Shortcut for all of them): see [Bank-app push notifications](https://github.com/maingocanh1702/my-money-went-bot/blob/main/docs/noti/README.md). Cards can come in through their notification emails, which also costs nothing. `SEPAY_SECRET` still has to be set to a long random string, because the bot checks it at startup.

## Does my bank work?

Through SePay: any bank SePay supports. Through email: any bank that emails you per transaction, once it has a parser (Cake ships as the example). Through push notifications: Techcombank, OCB and TPBank today; another bank, in any country, needs one small parser written from real samples of its notifications.

## Why is my Google Sheet empty?

Most likely the Sheet was not shared with the Google service-account email. Open `credentials.json`, copy `client_email`, and share the Sheet with that email as Editor.

## Why are transactions duplicated?

SePay's native Google Sheets integration may still be enabled. Disable it so only this bot writes rows.

On the push-notification path, check that only one device forwards each bank account's notifications, and that an old per-bank Shortcut is off once you use the shared one (`bank_hint` = `auto`): two forwarders can record an incoming transfer twice.

## Can I track income too?

Yes, if you enable incoming transactions in SePay (push notifications and emails carry both directions already). Income transactions are logged but do not need expense category picking.

## Money I move between my own accounts shows up as spending and income

It should not, as long as both accounts are tracked. When the same amount leaves one account and arrives on another within 10 minutes, the bot pairs the two and shows an Undo button. If it could not be sure (for example two candidates with the same amount), pick **🔁 Chuyển tiền giữa các tài khoản** in the category picker of the outgoing transaction.

## Can I use a VPS instead of Railway?

Yes. Use the README's VPS section or `setup.sh`, but Railway is easier for non-technical users.

## Can multiple people use one bot?

The project is designed as single-tenant: one bot for one person. It checks `CHAT_ID` so the bot only talks to the configured user.

