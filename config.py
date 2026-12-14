import json
import os
from pathlib import Path
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials

load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.lower() in ("1", "true", "yes")


def _env_int(name: str, default: int, min_value: int | None = None) -> int:
    raw = os.environ.get(name, "")
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if min_value is not None:
        value = max(min_value, value)
    return value

BOT_TOKEN   = os.environ.get("BOT_TOKEN", "")
CHAT_ID     = os.environ.get("CHAT_ID", "")
SHEET_ID    = os.environ.get("SHEET_ID", "")
TIMEZONE    = "Asia/Ho_Chi_Minh"
DAILY_BUCKET_ID = "daily_spending"

# Friendly fail-fast: a clear message beats a KeyError traceback when an env
# var is missing. Skipped in test mode (BOT_TOKEN starts with "test:").
_required = {"BOT_TOKEN": BOT_TOKEN, "CHAT_ID": CHAT_ID, "SHEET_ID": SHEET_ID}
_missing = [k for k, v in _required.items() if not v]
if _missing and not BOT_TOKEN.startswith("test:"):
    raise SystemExit(
        f"[config] FATAL: Missing required env vars: {', '.join(_missing)}. "
        f"Set them in .env (see .env.example) or your host's dashboard (Railway, Dokploy, ...)."
    )

# Google credentials — two ways to provide (cloud host: dùng GOOGLE_CREDS_JSON)
# Option A (cloud host: Railway, Dokploy, ...): set GOOGLE_CREDS_JSON = nội dung file credentials.json
# Option B (local): set GOOGLE_CREDS = đường dẫn tới file credentials.json
GOOGLE_CREDS_JSON = os.environ.get("GOOGLE_CREDS_JSON", "").strip()  # JSON string
GOOGLE_CREDS_PATH = os.environ.get("GOOGLE_CREDS", "").strip()
CREDS_FILE        = GOOGLE_CREDS_PATH or "credentials.json"  # local file fallback


def _validate_google_credentials() -> None:
    """Fail startup before financial webhooks accept data with bad Google auth.

    This only parses service-account credentials locally; it does not make a
    network request.  A non-empty but unreadable file or malformed JSON is not
    a usable production configuration.
    """
    try:
        if GOOGLE_CREDS_JSON:
            info = json.loads(GOOGLE_CREDS_JSON)
            Credentials.from_service_account_info(info)
            return
        credential_path = Path(GOOGLE_CREDS_PATH)
        if not credential_path.is_file():
            raise FileNotFoundError(f"credential file not found: {credential_path}")
        Credentials.from_service_account_file(str(credential_path))
    except (OSError, TypeError, ValueError) as exc:
        raise RuntimeError(
            "Invalid Google credentials: set GOOGLE_CREDS_JSON to a valid "
            "service-account JSON document or GOOGLE_CREDS to a readable "
            "service-account JSON file."
        ) from exc

# Required in production: SePay webhook secret. The bot rejects requests that
# do not match this token.
# Điền giá trị này vào SePay dashboard → Webhook → API Key
SEPAY_SECRET = os.environ.get("SEPAY_SECRET", "")

# Required in production: Telegram webhook secret. /webhook rejects updates
# that do not include the matching header.
# header X-Telegram-Bot-Api-Secret-Token khớp. Kích hoạt bằng cách đăng ký lại
# webhook với cùng giá trị:
#   curl -X POST "https://api.telegram.org/bot<TOKEN>/setWebhook" \
#     -d "url=https://<domain>/webhook" -d "secret_token=<value>"
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")

# Required in production: cron trigger secret. The /trigger/* endpoints
# require "Authorization: Bearer <value>" (xem crontab.txt); never the URL.
CRON_SECRET = os.environ.get("CRON_SECRET", "")

# Email webhook secret — Google Apps Script gửi kèm để xác thực
# Tự đặt 1 chuỗi random, điền vào cả đây và trong Google Apps Script
EMAIL_SECRET = os.environ.get("EMAIL_SECRET", "")

# FT-006: the only senders whose "Forwarded message" block is believed, each for
# one bank: comma separated "address:bank", bank = the parser (tcb, cake or
# hangseng), e.g. forwarder@gmail.com:hangseng. A forwarded mail is parsed only
# by its forwarder's bank; any other forwarded bank mail is parked in "Email
# Unparsed" with an alert. An entry without ":bank" is ignored, with a warning
# at startup. Empty (the default) = no forwarded routing. A forwarded
# cancellation is never applied, whoever forwards it.
def _parse_email_forwarders(raw: str) -> dict[str, str]:
    forwarders = {}
    for entry in raw.split(","):
        if not entry.strip():
            continue
        address, _, bank = (part.strip() for part in entry.lower().partition(":"))
        if not (address and bank):
            # Not the entry itself: it holds someone's address, and this goes to the logs.
            print("[config] an EMAIL_FORWARDERS entry has no ':bank' (address:bank) — ignored")
            continue
        if bank not in ("tcb", "cake", "hangseng"):
            print(f"[config] EMAIL_FORWARDERS bank {bank!r} is not tcb, cake or hangseng — entry ignored")
            continue
        if address in forwarders:
            print("[config] an EMAIL_FORWARDERS address appears twice — the last entry wins")
        forwarders[address] = bank
    return forwarders


EMAIL_FORWARDERS = _parse_email_forwarders(os.environ.get("EMAIL_FORWARDERS", ""))
# FT-006: Gmail's Authentication-Results for each mail (sent by the Apps Script).
# log (default) = the verdict is logged and the mail accepted. enforce = a mail
# without dmarc=pass, or an aligned dkim=pass, for its From domain is
# acknowledged and only written to Excluded Events (email_auth_failed). Any
# other value enforces, with a warning at startup.
EMAIL_AUTH_MODE = os.environ.get("EMAIL_AUTH_MODE", "log").strip().lower() or "log"
if EMAIL_AUTH_MODE not in ("log", "enforce"):
    print(f"[config] EMAIL_AUTH_MODE={EMAIL_AUTH_MODE!r} is neither log nor enforce — enforcing")
    EMAIL_AUTH_MODE = "enforce"

# Phone-notification ingest (POST /webhook/notification): bank-app push
# notifications forwarded by an Android app or an iOS Shortcut, authenticated
# with "Authorization: Bearer <NOTI_SECRET>". Unset = the endpoint answers 503
# (fail closed). Deliberately NOT in the production-required list below: a
# deploy that lands before the variable exists must not stop the bot booting.
NOTI_SECRET = os.environ.get("NOTI_SECRET", "").strip()
# process (default) = store the notification in the "Noti Inbox" tab, then parse
# it and record it as a transaction through the same pipeline as email and SePay.
# capture = store the raw row only and never record anything. Any other value
# behaves as capture (handlers/noti_ingest.py) and is warned about at startup.
NOTI_MODE = os.environ.get("NOTI_MODE", "process").strip().lower() or "process"
NOTI_MAX_BODY_CHARS = _env_int("NOTI_MAX_BODY_CHARS", 2000, min_value=100)
# Per device. The token as a whole also has a fixed ceiling (handlers/noti_ingest.py):
# every capture spends Google Sheets API quota that SePay, email and Telegram share.
NOTI_RATE_LIMIT_PER_MIN = _env_int("NOTI_RATE_LIMIT_PER_MIN", 5, min_value=1)
# "Noti Inbox" holds raw notification text (memos, names), so rows older than this
# are deleted; it must not pile up in the sheet forever.
NOTI_INBOX_RETENTION_DAYS = _env_int("NOTI_INBOX_RETENTION_DAYS", 30, min_value=1)
# Hard cap on inbox rows. The 10M-cell limit is per workbook and shared with the
# Transactions tab: a full workbook fails every append, the money path included.
NOTI_INBOX_MAX_ROWS = _env_int("NOTI_INBOX_MAX_ROWS", 20000, min_value=100)

# Words to ignore when guessing a merchant name from a transfer description.
# Vietnamese transfers embed the sender's own name, so add yours here (comma
# separated, no accents) to stop the bot learning it as a merchant:
#   MERCHANT_NOISE_WORDS=nguyen,van,an
MERCHANT_NOISE_WORDS = {
    w.strip().lower()
    for w in os.environ.get("MERCHANT_NOISE_WORDS", "").split(",")
    if w.strip()
}

# The point in time this installation starts owning transactions, as an ISO
# date or timestamp ("2026-09-01" / "2026-09-01T00:00:00"). It exists because a
# provider replays history the first time a webhook is registered, and that
# history is not yours to record.
#
# Age is NOT replay protection — the identity in the claim ledger is. So when
# this is set, an event is judged only by whether it happened before the
# boundary; a transaction delayed by an outage, a Gmail polling gap or a
# provider retry days later is still recorded rather than thrown away. Leave it
# unset to keep the older age windows below as the bootstrap guard.
INGESTION_START_AT = os.environ.get("INGESTION_START_AT", "").strip()

# Transitional, and over: before SePay's own transaction id became the identity,
# a transaction was keyed by its bank reference (or, failing that, a content
# hash). A SePay retry that spans the upgrade arrives with the new identity for
# a row that was written under the old one, so both keys were checked. That
# retry window passed long ago, and the lookup has no time bound: a delivery
# whose bank reference equals ANY row's reference ever written was dropped
# (FT-029). Off by default; SEPAY_LEGACY_REF_LOOKUP=true turns it back on.
SEPAY_LEGACY_REF_LOOKUP = _env_bool("SEPAY_LEGACY_REF_LOOKUP", False)

# Stale-transaction guard windows (minutes) — the bootstrap guard used only
# while INGESTION_START_AT is unset. Webhook tx older than this are skipped:
# chặn SePay replay lịch sử cũ khi mới setup webhook. Tăng lên nếu bot có thể
# down lâu hơn (SePay retry đến muộn sẽ bị loại ngoài cửa sổ này — có ghi lại
# vào tab Excluded Events).
TX_MAX_AGE_MINUTES = _env_int("TX_MAX_AGE_MINUTES", 10, min_value=1)
EMAIL_TX_MAX_AGE_MINUTES = _env_int("EMAIL_TX_MAX_AGE_MINUTES", 7 * 24 * 60, min_value=1)
# A phone holds a notification it could not send (no network, bot down) and sends
# it later; the Android outbox keeps them 7 days, so the default is email's window.
NOTI_TX_MAX_AGE_MINUTES = _env_int("NOTI_TX_MAX_AGE_MINUTES", EMAIL_TX_MAX_AGE_MINUTES, min_value=1)

# Zalo Bot Platform — enable to receive transaction notifications on Zalo
# Tạo bot tại: mở Zalo → tìm "Zalo Bot Manager" → Tạo bot
# Docs: https://bot.zapps.me/docs/create-bot/
ZALO_ENABLED = _env_bool("ZALO_ENABLED")
ZALO_BOT_TOKEN = os.environ.get("ZALO_BOT_TOKEN", "")  # Bot token from Zalo Bot Manager
ZALO_SECRET_TOKEN = os.environ.get("ZALO_SECRET_TOKEN", "")  # Webhook secret for X-Bot-Api-Secret-Token header
# An unsigned Zalo webhook is useful only for isolated test processes. Never
# let a production environment flag re-open this public endpoint.
ZALO_ALLOW_UNVERIFIED_WEBHOOK = BOT_TOKEN.startswith("test:") and _env_bool("ZALO_ALLOW_UNVERIFIED_WEBHOOK")
ZALO_CHAT_ID = os.environ.get("ZALO_CHAT_ID", "")  # chat.id of the Zalo user
ZALO_TEXT_LIMIT = _env_int("ZALO_TEXT_LIMIT", 2000, min_value=100)
# Zalo callbacks must not enter Telegram's state and transport handlers. Keep
# the numbered text flow until a separate, channel-safe callback core exists.
ZALO_INLINE_KEYBOARD = False

# Telegram protect_content on every bot message (FT-011): a leaked BOT_TOKEN can
# then not forward the owner's history out, but official clients also hide
# Forward/Save/Copy for the owner. Off unless the owner opts in.
TELEGRAM_PROTECT_CONTENT = _env_bool("TELEGRAM_PROTECT_CONTENT")

# Production has public financial webhooks, so every authentication secret is
# mandatory. Test mode uses the dummy token supplied by tests/conftest.py.
if not BOT_TOKEN.startswith("test:"):
    _required = {
        "BOT_TOKEN": BOT_TOKEN,
        "CHAT_ID": CHAT_ID,
        "SHEET_ID": SHEET_ID,
        "SEPAY_SECRET": SEPAY_SECRET,
        "TELEGRAM_WEBHOOK_SECRET": TELEGRAM_WEBHOOK_SECRET,
        "EMAIL_SECRET": EMAIL_SECRET,
        "CRON_SECRET": CRON_SECRET,
    }
    if ZALO_ENABLED:
        _required["ZALO_SECRET_TOKEN"] = ZALO_SECRET_TOKEN
    _missing = [name for name, value in _required.items() if not value]
    if not GOOGLE_CREDS_JSON and not GOOGLE_CREDS_PATH:
        _missing.append("GOOGLE_CREDS_JSON or GOOGLE_CREDS")
    if _missing:
        raise RuntimeError("Missing required production environment variables: " + ", ".join(_missing))
    # FT-037: only presence was checked, so a 1-character secret booted. A
    # warning, not a refusal: the live values' lengths are unknown and a refusal
    # would stop the deploy. Names only, never a value.
    _short = [name for name, value in _required.items()
              if name.endswith(("_SECRET", "_SECRET_TOKEN")) and len(value) < 24]
    if _short:
        print("[config] WARNING: shorter than 24 characters: " + ", ".join(_short)
              + ". Replace them with long random values (e.g. `openssl rand -hex 32`).")
    if "ZALO_ALLOW_UNVERIFIED_WEBHOOK" in os.environ:
        print("[config] WARNING: ZALO_ALLOW_UNVERIFIED_WEBHOOK is ignored in production; remove it.")
    _validate_google_credentials()

# Sheet tab names
class SHEETS:
    TRANSACTIONS    = "Đầu ra"
    BUDGET_CONFIG   = "Budget Config"
    SUBCATEGORY     = "Sub-category Config"
    MONTHLY_REPORTS = "Monthly Reports"
    BOT_STATE       = "Bot State"
    ARCHIVE         = "Archive"
    KEYWORD_RULES   = "Keyword Rules"
    ACCOUNTS        = "Accounts"
    LEDGER          = "Account Ledger"
    PENDING_ACCOUNTS = "Pending Accounts"
    # Cashback tracking (BRD §6) — 5 additive tabs, no DB.
    CASHBACK_RULES   = "Cashback Rules"
    CASHBACK_TIERS   = "Cashback Tx Tiers"
    CASHBACK_CONFIG  = "Cashback Card Config"
    CASHBACK_LEDGER  = "Cashback Ledger"
    MCC_MAP          = "MCC Map"
    PROCESSED_REFS   = "Processed Refs"
    EXCLUDED_EVENTS  = "Excluded Events"
    NOTI_INBOX       = "Noti Inbox"
    EMAIL_UNPARSED   = "Email Unparsed"
