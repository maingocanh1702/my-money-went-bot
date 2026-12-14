import httpx
from config import BOT_TOKEN, CHAT_ID, TELEGRAM_PROTECT_CONTENT
from i18n.core import t as _tr

BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"

_client = httpx.AsyncClient(timeout=10)

# FT-011: protect_content stops the bot's messages being forwarded out of the
# chat, so a leaked BOT_TOKEN cannot forward the owner's history to itself;
# previews stay off so a link in a memo or merchant name never fetches a card
# from that site. editMessageText has no protect_content: an edited message
# keeps the protection it was sent with.
_NO_PREVIEW = {"link_preview_options": {"is_disabled": True}}
_SEND_OPTIONS = {**({"protect_content": True} if TELEGRAM_PROTECT_CONTENT else {}), **_NO_PREVIEW}


async def _post_with_md_fallback(endpoint: str, payload: dict, label: str):
    """POST `payload` with Markdown parse_mode; if Telegram rejects with a
    parse error (400 'can't parse entities'), retry the SAME payload as plain
    text so the user still sees the message. Loud-prints failure either way.

    Markdown failures are the most common silent-drop mode for this bot:
    a slug containing `_` inside an italic-wrapped backtick segment, an
    unbalanced asterisk, etc. Retrying as plain text guarantees delivery
    even when formatting is malformed.
    """
    r = await _client.post(f"{BASE}/{endpoint}", json=payload)
    data = r.json()
    if data.get("ok"):
        return data

    desc = (data.get("description") or "").lower()
    is_parse_err = ("can't parse" in desc) or ("entities" in desc and "parse" in desc)
    if is_parse_err and payload.get("parse_mode"):
        # Retry as plain text — drop parse_mode entirely.
        retry_payload = {k: v for k, v in payload.items() if k != "parse_mode"}
        r2 = await _client.post(f"{BASE}/{endpoint}", json=retry_payload)
        data2 = r2.json()
        if data2.get("ok"):
            print(f"{label} recovered via plaintext fallback. Original error: {desc!r}")
            return data2
        print(f"{label} fallback ALSO failed:", data2)
        return data2

    print(f"{label} error:", data)
    return data


async def send_text(text: str, chat_id: str = None):
    chat_id = chat_id or CHAT_ID
    payload = {
        "chat_id":    chat_id,
        "text":       text,
        "parse_mode": "Markdown",
        **_SEND_OPTIONS,
    }
    return await _post_with_md_fallback("sendMessage", payload, "sendText")


async def send_with_buttons(text: str, inline_keyboard: list, chat_id: str = None):
    chat_id = chat_id or CHAT_ID
    payload = {
        "chat_id":      chat_id,
        "text":         text,
        "parse_mode":   "Markdown",
        # One over-long button makes Telegram refuse the whole message (FT-028).
        "reply_markup": {"inline_keyboard": fit_callback_data(inline_keyboard)},
        **_SEND_OPTIONS,
    }
    return await _post_with_md_fallback("sendMessage", payload, "sendWithButtons")


async def edit_message(
    message_id: int,
    text: str,
    chat_id: str = None,
    inline_keyboard: list | None = None,
):
    """Edit an existing message in place. Optionally replace its inline
    keyboard at the same time — passing inline_keyboard=[] clears the buttons.
    """
    chat_id = chat_id or CHAT_ID
    payload = {
        "chat_id":    chat_id,
        "message_id": message_id,
        "text":       text,
        "parse_mode": "Markdown",
        **_NO_PREVIEW,
    }
    if inline_keyboard is not None:
        payload["reply_markup"] = {"inline_keyboard": fit_callback_data(inline_keyboard)}
    return await _post_with_md_fallback("editMessageText", payload, "editMessage")


async def delete_message(message_id: int, chat_id: str = None):
    chat_id = chat_id or CHAT_ID
    await _client.post(f"{BASE}/deleteMessage", json={
        "chat_id":    chat_id,
        "message_id": message_id,
    })


async def answer_callback(callback_id: str):
    await _client.post(f"{BASE}/answerCallbackQuery", json={
        "callback_query_id": callback_id,
    })


async def set_my_commands():
    commands = [
        {"command": "report",   "description": _tr("telegram_api.set_my_commands.1")},
        {"command": "today",    "description": _tr("telegram_api.set_my_commands.2")},
        {"command": "accounts", "description": _tr("telegram_api.set_my_commands.3")},
        {"command": "manage",   "description": _tr("telegram_api.set_my_commands.4")},
        {"command": "keywords", "description": _tr("telegram_api.set_my_commands.5")},
        {"command": "allocate", "description": _tr("telegram_api.set_my_commands.6")},
        {"command": "cashback", "description": _tr("telegram_api.set_my_commands.7")},
        {"command": "recat",    "description": _tr("telegram_api.set_my_commands.8")},
        {"command": "cancel_tx", "description": _tr("telegram_api.set_my_commands.9")},
        {"command": "pending",  "description": _tr("telegram_api.set_my_commands.10")},
        {"command": "transfer", "description": _tr("telegram_api.set_my_commands.11")},
        {"command": "cc",       "description": _tr("telegram_api.set_my_commands.12")},
        {"command": "lang",     "description": _tr("telegram_api.set_my_commands.13")},
        {"command": "cancel",   "description": _tr("telegram_api.set_my_commands.14")},
        {"command": "help",     "description": _tr("telegram_api.set_my_commands.15")},
    ]
    await _client.post(f"{BASE}/setMyCommands", json={"commands": commands})


def transfer_button_text() -> str:
    """Label of the own-account transfer button, in the chosen language."""
    from i18n.core import t
    return "🔁 " + t("xfer.label")


def build_bucket_buttons(buckets: list[dict], prefix: str, include_new: bool = False,
                         frequent_ids: list[str] | None = None,
                         include_transfer: bool = False) -> list[list]:
    """2-column grid of bucket buttons with optional frequent-first row.

    If `frequent_ids` is provided, those buckets are shown first as a
    highlighted '⚡' row, then the remaining buckets follow in 2-column grid.
    If `include_new=True`, append a full-width '➕ New category' button.
    If `include_transfer=True` (outgoing money only), append a full-width
    '🔁 Chuyển tiền giữa các tài khoản' button — callback `{prefix}_xfer`.
    """
    freq_set = set(frequent_ids or [])
    freq_buckets = []
    rest_buckets = []
    for b in buckets:
        if b["id"] in freq_set:
            freq_buckets.append(b)
        else:
            rest_buckets.append(b)
    # Sort frequent buckets by the order in frequent_ids
    if frequent_ids:
        freq_order = {fid: i for i, fid in enumerate(frequent_ids)}
        freq_buckets.sort(key=lambda b: freq_order.get(b["id"], 99))

    rows = []
    # Frequent row (up to 3 in one row)
    if freq_buckets:
        rows.append([
            {"text": f"⚡ {b['name']}", "callback_data": f"{prefix}_{b['id']}"}
            for b in freq_buckets
        ])
    # Remaining in 2-column grid
    rest_buttons = [
        {"text": b["name"], "callback_data": f"{prefix}_{b['id']}"}
        for b in rest_buckets
    ]
    rows += [rest_buttons[i:i+2] for i in range(0, len(rest_buttons), 2)]
    if include_transfer:
        rows.append([{"text": transfer_button_text(), "callback_data": f"{prefix}_xfer"}])
    if include_new:
        rows.append([{"text": "➕ New category", "callback_data": f"{prefix}_new"}])
    return fit_callback_data(rows)


def build_sub_buttons(subs: list[dict], prefix: str) -> list[list]:
    buttons = [
        {"text": s["label"], "callback_data": f"{prefix}_{s['key']}"}
        for s in subs
    ]
    return fit_callback_data([buttons[i:i+2] for i in range(0, len(buttons), 2)])


CALLBACK_DATA_MAX_BYTES = 64


def fit_callback_data(rows: list[list]) -> list[list]:
    """Drop buttons whose callback_data is over Telegram's 64-byte limit.

    Telegram refuses the WHOLE message for one such button, so a long
    owner-typed sub key used to take the entire picker with it (FT-028).
    Under pytest this raises instead: a builder that can overflow must fail
    loudly in tests, while production still sends the other buttons.
    """
    import os
    kept = []
    for row in rows:
        ok = [b for b in row if len(str(b.get("callback_data", "")).encode()) <= CALLBACK_DATA_MAX_BYTES]
        if len(ok) < len(row):
            too_long = [b["callback_data"] for b in row if b not in ok]
            if "PYTEST_CURRENT_TEST" in os.environ:   # set by pytest, never by deploys
                raise ValueError(f"callback_data over {CALLBACK_DATA_MAX_BYTES} bytes: {too_long}")
            print(f"[telegram] button dropped, callback_data over {CALLBACK_DATA_MAX_BYTES} bytes: {too_long}")
        if ok:
            kept.append(ok)
    return kept
