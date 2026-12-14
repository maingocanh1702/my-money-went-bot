"""Is Telegram still delivering this bot's updates here? (FT-011)

A leaked bot token lets anyone repoint the webhook (setWebhook to their own
server) or switch it off (deleteWebhook, then read the updates with
getUpdates). Neither request reaches this bot, so it would never notice.
/trigger/selfcheck asks Telegram once a day and fails the scheduled run when the
answer is wrong; a failed run opens a GitHub issue (cron.yml, FT-008), a channel
the token cannot touch.

Only booleans leave this module: the request URL carries the bot token, and the
webhook URL names the host.
"""
import time
from urllib.parse import urlsplit

from config import BOT_TOKEN
from telegram_api import BASE, _client

RECENT_ERROR_SECONDS = 3600    # a delivery error in the last hour fails the check
MAX_PENDING_UPDATES = 50       # a working webhook drains Telegram's queue
# A leaked token can also keep the URL and change only secret_token: updates
# then arrive with a wrong secret, /webhook drops them with a 200 (so Telegram
# does not retry) and getWebhookInfo shows no error. /webhook notes each such
# rejection; one since the previous daily run fails the check.
# ponytail: in memory, so a restart forgets earlier rejections; a sheet row if that matters.
SECRET_REJECTION_WINDOW = 25 * 3600
_last_secret_rejection = 0.0


def note_secret_rejection() -> None:
    """Called by /webhook when a Telegram update carries the wrong secret."""
    global _last_secret_rejection
    _last_secret_rejection = time.time()


async def _webhook_info() -> dict | None:
    try:
        response = await _client.get(f"{BASE}/getWebhookInfo")
        body = response.json()
    except Exception as exc:
        # The class name only: an httpx message can quote the URL, and the URL holds the token.
        print(f"[selfcheck] getWebhookInfo failed: {type(exc).__name__}")
        return None
    result = body.get("result") if isinstance(body, dict) and body.get("ok") is True else None
    return result if isinstance(result, dict) else None


async def telegram_webhook_checks(expected_host: str) -> dict[str, bool]:
    """getWebhookInfo reduced to named pass/fail booleans. An answer that cannot
    be read fails every check: unknown is not healthy."""
    info = await _webhook_info()
    if info is None:
        return dict.fromkeys(("telegram_reachable", "webhook_host_matches", "webhook_path_matches",
                              "no_custom_certificate", "no_recent_delivery_error",
                              "pending_updates_ok", "no_recent_secret_rejection"), False)
    try:
        url = urlsplit(str(info.get("url") or ""))
        host, path = url.hostname, url.path
    except ValueError:      # e.g. a malformed IPv6 literal
        host, path = None, ""
    last_error = info.get("last_error_date")
    pending = info.get("pending_update_count")
    return {
        "telegram_reachable": True,
        "webhook_host_matches": bool(expected_host) and host == expected_host.lower(),
        "webhook_path_matches": path == "/webhook",          # not /zalo/webhook or /webhook/email
        # Same URL, attacker's server: setWebhook with ip_address plus a self-signed
        # certificate keeps `url` unchanged. This bot uses a public CA certificate.
        "no_custom_certificate": info.get("has_custom_certificate") is False,
        "no_recent_delivery_error": not (isinstance(last_error, int)
                                         and time.time() - last_error < RECENT_ERROR_SECONDS),
        "pending_updates_ok": isinstance(pending, int) and pending < MAX_PENDING_UPDATES,
        "no_recent_secret_rejection": time.time() - _last_secret_rejection > SECRET_REJECTION_WINDOW,
    }
