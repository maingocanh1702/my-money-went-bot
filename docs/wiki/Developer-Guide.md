# Developer Guide

This page is for people who want to run, test, or modify the code locally.

## Local setup

```bash
git clone https://github.com/maingocanh1702/my-money-went-bot.git
cd my-money-went-bot
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Fill `.env` with your own values.

For local Google credentials, you can use:

```env
GOOGLE_CREDS=credentials.json
```

## Run tests

```bash
pytest tests/unit/ -v
```

There are about 1,300 unit tests. They use an in-memory fake spreadsheet and never call Google APIs or the network, so the whole suite runs in seconds.

CI also runs `python3 scripts/check_no_personal_data.py`, which fails the build if a real account identifier, secret, or home-directory path lands in the tree. Run it before opening a pull request.

## Main files

| File or folder | Purpose |
|---|---|
| `main.py` | FastAPI entrypoint and webhook routes |
| `config.py` | Environment variables and sheet tab names |
| `sheets.py` | Google Sheets read/write logic |
| `telegram_api.py` | Telegram Bot API wrapper |
| `messenger.py` | Dual-channel send (Telegram + Zalo); strips markup for Zalo |
| `utils.py` | Money parsing, and `md_safe` for text that came from outside |
| `handlers/sepay.py` | The transaction pipeline shared by SePay, e-mail and push notifications: dedup, exclusion ledger, account, cashback, categorize |
| `handlers/email_parser.py` | Bank notification e-mail → transaction |
| `handlers/email_unparsed.py` | Bounded retry for an e-mail no parser reads, then the `Email Unparsed` tab |
| `handlers/noti_ingest.py`, `handlers/noti_process.py` | `POST /webhook/notification`: auth, OTP screen, masked row in `Noti Inbox`, then the pipeline |
| `handlers/noti_parser.py`, `handlers/noti_parser_<bank>.py` | Push notification → transaction; routes by `bank_hint` or recognises the bank (`auto`). Techcombank, OCB, TPBank |
| `handlers/own_transfer.py` | Moves between your own accounts: automatic pairing, the 🔁 button, undo |
| `handlers/account_resolver.py` | Which account a transaction belongs to |
| `handlers/transaction.py` | Transaction categorization flow |
| `handlers/accounts.py` | Account onboarding and assignment |
| `handlers/cashback.py`, `handlers/cashback_engine.py` | Cashback rules and the pure money math |
| `handlers/allocation.py`, `handlers/manage.py`, `handlers/keywords.py` | Budgets, category management, auto-categorize rules |
| `handlers/report.py`, `handlers/reports.py` | `/report` and the scheduled summaries |
| `handlers/zalo_render.py`, `handlers/zalo_queue.py` | Zalo rendering and picker state |
| `card_templates/` | YAML card definitions, their schema and validator |
| `i18n/` | Vietnamese and English strings, used through `t("key")` |
| `scripts/` | Operational helpers — privacy guard, parity check, webhook simulator (`sim_webhook.py noti-android …` for the push path), Noti Inbox reprocess and anonymisation |
| `tests/unit/` | Unit tests |

## Production notes

Production requires `BOT_TOKEN`, `CHAT_ID`, `SHEET_ID`, Google credentials, `SEPAY_SECRET`, `TELEGRAM_WEBHOOK_SECRET`, `EMAIL_SECRET` and `CRON_SECRET` (`config.py`). Telegram is always required; Zalo is a second channel on top, and `ZALO_ENABLED=true` adds `ZALO_SECRET_TOKEN` to the required list. The app refuses to start when one is missing (validation is skipped in test mode, i.e. when `BOT_TOKEN` starts with `test:`).

`NOTI_SECRET` is deliberately not required: without it, or with fewer than 32 characters, only `/webhook/notification` is off (503).

## Contributing

For behavior changes:

- Add or update tests.
- Keep changes scoped.
- Match existing code style.
- Include screenshots for Telegram UX changes when useful.
