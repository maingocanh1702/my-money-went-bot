"""
main.py — FastAPI entry point
Receives SePay webhooks, Telegram updates, and Zalo Bot events.
"""
import hmac as hmac_mod
import re

from fastapi import FastAPI, Request, BackgroundTasks, Query, Header
from fastapi.responses import JSONResponse
import asyncio

from config import (
    CHAT_ID,
    CRON_SECRET,
    EMAIL_SECRET,
    TELEGRAM_WEBHOOK_SECRET,
    ZALO_ALLOW_UNVERIFIED_WEBHOOK,
    ZALO_CHAT_ID,
    ZALO_ENABLED,
    ZALO_SECRET_TOKEN,
    TIMEZONE,
)
from utils import parse_money, parse_budget_amount, md_safe
import messenger
import sheets as sh
import telegram_api as tg
from handlers.sepay        import handle_sepay_webhook, handle_trusted_email_transaction, has_valid_sepay_secret
from handlers.email_parser import is_transaction_shaped_bank_email, parse_email
from handlers.transaction import handle_parent_selected, handle_sub_selected, handle_freetext_sub, handle_recategorize, handle_inline_new_cat_name, handle_learn_rule, handle_transfer_undo
import handlers.cancel_tx as ctx
from handlers.allocation  import (
    start_monthly_allocation, handle_alloc_callback,
    handle_alloc_amount_input, handle_new_bucket_name, handle_new_bucket_amount,
    handle_edit_bucket_amount,
)
from handlers.reports     import send_today_status, send_daily_recap, handle_daily_excuse
from handlers.manage      import (
    start_manage, handle_manage_callback,
    handle_manage_amount, handle_manage_daily_cap,
    handle_manage_rename, handle_sub_rename,
    handle_add_cat_name, handle_add_cat_amount,
)
from handlers.keywords    import (
    start_keywords, handle_keywords_callback,
    handle_keyword_input, handle_edit_keyword_input,
)
from handlers.cashback    import (
    start_cashback, handle_cashback_callback,
    handle_cashback_config_input, handle_cashback_mcc_input, handle_cashback_add_input,
    handle_cashback_cycle_input, handle_cashback_rule_edit_input,
    handle_cashback_setup_input,
    zalo_start_cashback, zalo_handle_pick as zalo_cashback_pick,
    zalo_handle_menu as zalo_cashback_menu,
    zalo_handle_rule_pick as zalo_cashback_rule_pick,
    zalo_handle_rule_menu as zalo_cashback_rule_menu,
    zalo_handle_rule_edit as zalo_cashback_rule_edit,
    zalo_handle_rule_delconfirm as zalo_cashback_rule_delconfirm,
)
from handlers.accounts    import (
    handle_accounts_callback, handle_assign_callback,
    handle_new_account_name, handle_new_account_balance,
    handle_credit_limit, handle_credit_outstanding,
    handle_credit_statement, handle_credit_due,
    parse_billing_day, _credit_statement_prompt, _credit_due_prompt,
    cmd_accounts,
)
from handlers.report      import cmd_report, handle_report_callback
from handlers.lang        import cmd_lang, handle_lang_callback
from handlers.zalo_render import render_zalo_logged_summary
from handlers import zalo_queue as zq
from handlers import noti_ingest, noti_reprocess
from handlers.noti_inbox_maintenance import run_noti_inbox_maintenance

# The interactive docs enumerate every webhook and trigger route, and spell
# out how /trigger/* authenticates. A bot moving real money has no use for
# them in production; a stranger who finds the host has every use.
app = FastAPI(
    title="Financial Tracking Bot",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


async def _set_telegram_commands_safe():
    try:
        await tg.set_my_commands()
    except Exception as e:
        print(f"[startup] set_my_commands failed (no internet?): {e}")


@app.on_event("startup")
async def on_startup():
    import os
    print(f"[startup] running on port {os.environ.get('PORT', 8000)}")
    for note in noti_ingest.startup_warnings():
        print(f"[startup] {note}")
    asyncio.create_task(_set_telegram_commands_safe())


# ─── Webhook endpoint ─────────────────────────────────────────
@app.post("/webhook")
async def webhook(request: Request, bg: BackgroundTasks):
    """
    Single endpoint handling both SePay and Telegram payloads.
    Telegram updates return 200 immediately and process in the background.
    SePay events authenticate and finish their financial write before the
    response, so a transient error receives a retry rather than losing money
    data to an early acknowledgement.

    Security:
      - Telegram updates ("update_id" in body): the
        X-Telegram-Bot-Api-Secret-Token header must match.
      - SePay payloads: the body credential must match SEPAY_SECRET before
        processing.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)

    if "update_id" in body:
        tg_secret = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not hmac_mod.compare_digest(tg_secret, TELEGRAM_WEBHOOK_SECRET):
            print("[webhook] rejected: invalid Telegram webhook secret")
            return JSONResponse({"ok": True})  # 200 to avoid Telegram retries
        bg.add_task(_process, body)
        return JSONResponse({"ok": True})

    # SePay authenticates with "Authorization: Apikey <key>" — a header, never a
    # body field. Checking only the body rejected every real delivery.
    if not has_valid_sepay_secret(
        body,
        authorization=request.headers.get("authorization"),
        allow_unconfigured=False,
    ):
        print("[webhook] rejected: invalid SePay webhook secret")
        return JSONResponse({"success": False, "ok": False, "error": "unauthorized"}, status_code=401)
    if "data" in body and not isinstance(body["data"], dict):
        return JSONResponse({"success": False, "ok": False, "error": "invalid SePay payload"}, status_code=400)
    try:
        await handle_sepay_webhook(body, authenticated=True)
    except Exception:
        import traceback
        print("ERROR [sepay webhook]:", traceback.format_exc())
        return JSONResponse(
            {"success": False, "ok": False, "error": "retryable processing failure"},
            status_code=503,
        )
    # SePay treats anything other than 200/201 with {"success": true} as a failed
    # delivery and retries it. {"ok": true} alone was being retried forever.
    return JSONResponse({"success": True, "ok": True})


# ─── Email webhook (Google Apps Script → bot) ────────────────
@app.post("/webhook/email")
async def webhook_email(request: Request):
    """
    Nhận email payload từ Google Apps Script.
    Payload: { secret, from, subject, body, date }
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)

    # Validate secret
    if not hmac_mod.compare_digest(str(body.get("secret") or ""), EMAIL_SECRET):
        print(f"[email webhook] rejected: invalid secret")
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)

    if not await _process_email(body):
        return JSONResponse({"ok": False, "error": "retryable processing failure"}, status_code=503)
    return JSONResponse({"ok": True})


async def _process_email(payload: dict):
    try:
        parsed = parse_email(
            from_addr=payload.get("from", ""),
            subject=payload.get("subject", ""),
            body=payload.get("body", ""),
            date=payload.get("date", ""),
        )
        if parsed is None:
            if not is_transaction_shaped_bank_email(
                payload.get("from", ""), payload.get("subject", ""), payload.get("body", "")
            ):
                print("[email] ignored: non-transaction or unsupported sender")
                return True
            print("[email] retrying — transaction-shaped email had an unknown format")
            return False
        print(f"[email] parsed: {parsed.get('_source')} type={parsed.get('transferType')}")
        # The EMAIL_SECRET was verified at the HTTP boundary. The payload must
        # never be treated as an untrusted SePay delivery just because it lacks
        # SEPAY_SECRET.
        await handle_trusted_email_transaction(parsed)
        return True
    except Exception:
        import traceback
        print("ERROR [email]:", traceback.format_exc())
        return False


# ─── Phone notification ingest (Android app / iOS Shortcut → bot) ─
@app.post("/webhook/notification")
async def webhook_notification(request: Request):
    """Bank push notification from a phone: raw row to "Noti Inbox", then (NOTI_MODE=process, the
    default) parsed and recorded like an email or SePay transaction.

    Auth is "Authorization: Bearer <NOTI_SECRET>"; everything else (limits, validation, OTP
    screening, the sheet write, processing) lives in handlers/noti_ingest.py.
    """
    return await noti_ingest.handle_notification_request(request)


# ─── Zalo Bot Platform webhook ────────────────────────────────
def _verify_zalo_webhook(headers: dict) -> bool:
    """Verify Zalo Bot webhook via X-Bot-Api-Secret-Token header.

    In production, ZALO_SECRET_TOKEN must be set. Local/dev tests can explicitly
    opt into unsigned webhooks with ZALO_ALLOW_UNVERIFIED_WEBHOOK=true.
    """
    if not ZALO_SECRET_TOKEN:
        return ZALO_ALLOW_UNVERIFIED_WEBHOOK
    header_token = headers.get("x-bot-api-secret-token", "")
    return hmac_mod.compare_digest(header_token, ZALO_SECRET_TOKEN)


@app.post("/zalo/webhook")
async def webhook_zalo(request: Request, bg: BackgroundTasks):
    """Receive Zalo Bot Platform webhook updates.

    Docs: https://bot.zapps.me/docs/webhook/
    Body format mirrors Telegram: {message: {from, chat, text, ...}}
    """
    if not ZALO_ENABLED:
        return JSONResponse({"ok": True})
    headers = {k.lower(): v for k, v in request.headers.items()}
    if not _verify_zalo_webhook(headers):
        print("[zalo] webhook rejected: invalid secret token")
        return JSONResponse({"ok": False}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": True})
    update = _extract_zalo_update(body)

    # ── callback_query (inline keyboard button tap) ──
    cb = update.get("callback_query")
    if isinstance(cb, dict) and cb.get("data"):
        bg.add_task(_handle_zalo_callback, cb)
        return JSONResponse({"ok": True})

    # ── text message ──
    message = update.get("message")
    if (
        update.get("event_name") == "message.text.received"
        and isinstance(message, dict)
        and message.get("text")
    ):
        bg.add_task(_handle_zalo_text, update)
    return JSONResponse({"ok": True})


async def _handle_zalo_text(body: dict):
    """Handle incoming text messages from Zalo Bot Platform.

    Supports: /start, /keywords, numeric category reply, and help fallback.
    State is stored in Google Sheets with 'zalo:<chat_id>' key.

    Normalized body format:
        {"event_name": "message.text.received", "message": {"chat": {"id": 123}, "text": "..."}}
    """
    message = body.get("message", {})
    chat_id = str(message.get("chat", {}).get("id") or "")
    text = str(message.get("text") or "").strip()
    if not chat_id or not text:
        return

    zalo_state_key = f"zalo:{chat_id}"

    # ── Admin-only access ──
    # Only the configured admin (ZALO_CHAT_ID) can interact with this bot.
    # Other users get a polite message. If ZALO_CHAT_ID is not set,
    # log the sender's chat_id so the admin can configure it.
    if not ZALO_CHAT_ID:
        print(f"[zalo] ZALO_CHAT_ID not set. Sender chat_id: {chat_id}")
        await messenger.send_text(
            "Bot chưa được cấu hình. Vui lòng liên hệ admin.",
            channel="zalo",
            recipient_id=chat_id,
        )
        return
    if chat_id != ZALO_CHAT_ID:
        print(f"[zalo] rejected non-admin: {chat_id}")
        await messenger.send_text(
            "Bot này chỉ dành cho admin. Bạn không có quyền truy cập.",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    try:
        # /start + /help — command list
        if text.lower() in ("/start", "/help"):
            # Park an abandoned picker before wiping state so its tx aren't lost.
            prev = sh.get_state(zalo_state_key) or {}
            zq.park_active_picker(chat_id, prev)
            sh.clear_state(zalo_state_key)
            # One help text for both channels. This block used to be a second,
            # hand-maintained copy of the command list — hardcoded in Vietnamese,
            # so /lang did nothing here, and every command added since had to be
            # remembered in two places. messenger strips the markdown for Zalo.
            from i18n.core import t as _t
            msg = _t("help") + "\n\n" + _t("help.zalo_note")
            parked = zq.parked_count(chat_id)
            if parked:
                msg += f"\n\nCòn {parked} giao dịch chờ phân loại — gửi /pending."
            await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)
            return

        cmd = text.lower().split()[0] if text.startswith("/") else ""

        # Clear pending state when user starts a new slash command (mirrors
        # Telegram fix). Plain "setup"/"skip" onboarding replies are not slash
        # commands, so they remain continuations of the onboarding prompt.
        # An abandoned category picker is PARKED first (Zalo pickers die with
        # their state — numbers stop working once state changes), so the tx
        # stay reachable via /pending instead of silently dropping out of flow.
        if cmd and cmd not in ("/cancel",):
            state = sh.get_state(zalo_state_key) or {}
            step = state.get("step", "")
            # Don't clear if it's a non-command (cmd="") or cancel (has its own clear)
            if step:
                zq.park_active_picker(chat_id, state)
                sh.clear_state(zalo_state_key)

        # Zalo text equivalents for Telegram account onboarding callbacks.
        # Prompt format comes from handlers.accounts.prompt_zalo_new_account.
        onboarding_parts = text.strip().split()
        onboarding_action = onboarding_parts[0].lower().lstrip("/") if onboarding_parts else ""
        if onboarding_action in ("setup", "skip") and len(onboarding_parts) >= 2:
            await _zalo_handle_account_setup_action(
                chat_id,
                onboarding_action,
                onboarding_parts[1].strip(),
                zalo_state_key,
            )
            return

        # /today command
        if cmd == "/today":
            await _zalo_cmd_today(chat_id)
            return

        # /report command
        if cmd == "/report":
            await _zalo_cmd_report(chat_id, text, zalo_state_key)
            return

        # /accounts command
        if cmd == "/accounts":
            await _zalo_cmd_accounts(chat_id, text, zalo_state_key)
            return

        # /transfer command
        if cmd == "/transfer":
            await _cmd_transfer(text, channel="zalo", chat_id=chat_id)
            return

        # /cc pay command
        if cmd == "/cc":
            await _cmd_cc_pay(text, channel="zalo", chat_id=chat_id)
            return

        # /recat command
        if cmd == "/recat":
            await _zalo_cmd_recat(chat_id, text, zalo_state_key)
            return

        # /cancel_tx command — huỷ giao dịch cũ (hoàn hạn mức + cashback)
        if cmd == "/cancel_tx":
            await _zalo_cmd_cancel_tx(chat_id, text, zalo_state_key)
            return

        # /pending command — drain transactions parked while user was mid-flow
        if cmd == "/pending":
            await _zalo_cmd_pending(chat_id, zalo_state_key)
            return

        # /manage command
        if cmd == "/manage":
            await _zalo_cmd_manage(chat_id, zalo_state_key)
            return

        # /allocate command
        if cmd == "/allocate":
            await _zalo_cmd_allocate(chat_id, zalo_state_key)
            return

        # /keywords command
        if cmd == "/keywords":
            await _zalo_kw_show_list(chat_id, zalo_state_key)
            return

        # /cashback command
        if cmd == "/cashback":
            await zalo_start_cashback(chat_id, text, zalo_state_key)
            return

        # /lang command
        if cmd == "/lang":
            await _zalo_cmd_lang(chat_id, text)
            return

        # /cancel — reset any pending state (an active picker is parked so
        # its transactions stay reachable via /pending)
        if cmd == "/cancel":
            state = sh.get_state(zalo_state_key) or {}
            zq.park_active_picker(chat_id, state)
            sh.clear_state(zalo_state_key)
            msg = "Đã hủy. Gửi /help để xem danh sách lệnh."
            parked = zq.parked_count(chat_id)
            if parked:
                msg += f"\n\nCòn {parked} giao dịch chờ phân loại — gửi /pending."
            await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)
            return

        # Check current state for multi-step flows
        state = sh.get_state(zalo_state_key)
        step = state.get("step") if state else None

        # ── Manage states ──
        if step == "zalo_manage":
            await _zalo_manage_handle_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_bucket_menu":
            await _zalo_manage_handle_bucket_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_edit_amount":
            await _zalo_manage_handle_edit_amount(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_edit_daily_cap":
            await _zalo_manage_handle_edit_daily_cap(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_rename":
            await _zalo_manage_handle_rename(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_confirm_delete":
            await _zalo_manage_handle_confirm_delete(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_add_name":
            await _zalo_manage_handle_add_name(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_add_amount":
            await _zalo_manage_handle_add_amount(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_subs":
            await _zalo_manage_handle_subs(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_sub_menu":
            await _zalo_manage_handle_sub_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_manage_sub_rename":
            await _zalo_manage_handle_sub_rename(chat_id, text, state, zalo_state_key)
            return

        # ── Allocate states ──
        if step == "zalo_allocate_menu":
            await _zalo_allocate_handle_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_allocate_edit_amount":
            await _zalo_allocate_handle_edit_amount(chat_id, text, state, zalo_state_key)
            return

        # ── Accounts states ──
        if step == "zalo_accounts_name":
            await _zalo_accounts_handle_name(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_accounts_type":
            await _zalo_accounts_handle_type(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_accounts_credit_limit":
            await _zalo_accounts_handle_credit_limit(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_accounts_credit_outstanding":
            await _zalo_accounts_handle_credit_outstanding(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_accounts_credit_statement":
            await _zalo_accounts_handle_credit_statement(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_accounts_credit_due":
            await _zalo_accounts_handle_credit_due(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_accounts_assign_confirm":
            await _zalo_accounts_handle_assign_confirm(chat_id, text, state, zalo_state_key)
            return

        # ── Report states ──
        if step == "zalo_report_menu":
            await _zalo_report_handle_menu(chat_id, text, state, zalo_state_key)
            return

        # ── Recat picker (no-arg /recat) ──
        if step == "zalo_recat_pick":
            await _zalo_recat_handle_pick(chat_id, text, state, zalo_state_key)
            return

        # ── Cancel-transaction picker + confirm (/cancel_tx) ──
        if step == "zalo_cancel_tx_pick":
            await _zalo_cancel_tx_handle_pick(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cancel_tx_confirm":
            await _zalo_cancel_tx_handle_confirm(chat_id, text, state, zalo_state_key)
            return

        # ── Keyword management states ──
        if step == "zalo_keywords":
            await _zalo_kw_handle_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_kw_add_keyword":
            await _zalo_kw_handle_add_keyword(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_kw_add_pick_cat":
            await _zalo_kw_handle_add_pick_cat(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_kw_edit_menu":
            await _zalo_kw_handle_edit_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_kw_edit_keyword":
            await _zalo_kw_handle_edit_keyword(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_kw_edit_cat":
            await _zalo_kw_handle_edit_cat(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_kw_confirm_delete":
            await _zalo_kw_handle_confirm_delete(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cashback_pick":
            await zalo_cashback_pick(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cashback_menu":
            await zalo_cashback_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cashback_rule_pick":
            await zalo_cashback_rule_pick(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cashback_rule_menu":
            await zalo_cashback_rule_menu(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cashback_rule_edit":
            await zalo_cashback_rule_edit(chat_id, text, state, zalo_state_key)
            return
        if step == "zalo_cashback_rule_delconfirm":
            await zalo_cashback_rule_delconfirm(chat_id, text, state, zalo_state_key)
            return

        # ── Cashback MCC learn (from SePay unknown-MCC prompt) ──
        if step == "await_zalo_cb_learn_mcc":
            await _zalo_handle_cb_learn_mcc(chat_id, text, state, zalo_state_key)
            return

        # ── Keyword learn suggestion (from manual category pick) ──
        if step == "await_zalo_kw_learn":
            await _zalo_handle_kw_learn(chat_id, text, state, zalo_state_key)
            return

        # ── Daily excuse (end-of-day recap overspend note) ──
        if step == "await_zalo_daily_excuse":
            overspent = state.get("overspent", 0)
            sh.clear_state(zalo_state_key)
            await _zalo_send(
                chat_id,
                f"Đã ghi nhận. Vượt {sh.fmt_amount(overspent)} hôm nay.\n"
                "Mai là một ngày mới."
            )
            return

        # ── Transaction category selection ──
        if step == "await_zalo_parent":
            if text.isdigit():
                await _handle_zalo_category_reply(
                    chat_id, int(text), state, zalo_state_key
                )
                return
            else:
                await messenger.send_text(
                    "Số không hợp lệ. Vui lòng reply bằng số tương ứng với category.",
                    channel="zalo",
                    recipient_id=chat_id,
                )
                return
        if step == "await_zalo_sub":
            await _handle_zalo_sub_reply(chat_id, text, state, zalo_state_key)
            return
        if step == "await_zalo_freetext_sub":
            await _handle_zalo_freetext_sub(chat_id, text, state, zalo_state_key)
            return
        if step == "await_zalo_new_cat_name":
            await _handle_zalo_new_cat_name(chat_id, text, state, zalo_state_key)
            return

        # Default help
        await messenger.send_text(
            "Gửi /help để xem danh sách lệnh.",
            channel="zalo",
            recipient_id=chat_id,
        )
    except Exception as e:
        import traceback
        print(f"ERROR [zalo text]: {traceback.format_exc()}")


async def _handle_zalo_callback(cb: dict):
    """Fail closed until Zalo gets its own callback state and transport flow."""
    chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
    if ZALO_CHAT_ID and chat_id != ZALO_CHAT_ID:
        print(f"[zalo] callback rejected non-admin: {chat_id}")
        return
    print("[zalo] inline callback ignored: channel-safe callback routing is not implemented")


def _extract_zalo_update(body: dict) -> dict:
    """Normalize Zalo Bot webhook payloads to {event_name, message}.

    Current Bot Platform webhooks wrap event data under result, but accepting a
    top-level fallback keeps local fixture tests easy and harmless.
    """
    if not isinstance(body, dict):
        return {}
    result = body.get("result")
    if isinstance(result, dict):
        return result
    return body


async def _zalo_send(chat_id: str, text: str):
    await messenger.send_text(text, channel="zalo", recipient_id=chat_id)


def _now_for_tx() -> tuple[str, str, str]:
    import time
    from datetime import datetime
    import pytz

    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    return now.isoformat(timespec="seconds"), sh.fmt_month(now), str(int(time.time()))


def _zalo_slugify_label(name: str) -> str:
    import unicodedata

    nid = unicodedata.normalize("NFD", name.lower())
    nid = re.sub(r"[\u0300-\u036f]", "", nid)
    nid = re.sub(r"[^\w\s]", "", nid)
    nid = re.sub(r"\s+", "_", nid.strip())
    return re.sub(r"[^a-z0-9_]", "", nid) or "custom"


async def _handle_zalo_category_reply(
    sender_id: str, number: int, state: dict, state_key: str
):
    """Process numbered category reply from Zalo user."""
    buckets = state.get("buckets", [])
    row_num = state.get("row_num")
    amount = state.get("amount", 0)
    currency = state.get("currency", "VND")

    if not row_num or not buckets:
        sh.clear_state(state_key)
        await messenger.send_text(
            "Không có giao dịch nào cần phân loại.",
            channel="zalo",
            recipient_id=sender_id,
        )
        return

    try:
        row_num = int(row_num)
    except (TypeError, ValueError):
        sh.clear_state(state_key)
        await messenger.send_text(
            "Không đọc được giao dịch cần phân loại. Mình đã reset lựa chọn Zalo.",
            channel="zalo",
            recipient_id=sender_id,
        )
        return

    row = sh.get_transaction_row(row_num)
    if sh.is_confirmed(row):
        parent = row[10] if len(row) > 10 else ""
        parent_label = sh.bucket_label(parent) if parent else "đã có category"
        promoted = await _promote_next_zalo_queue_item(
            sender_id,
            state,
            state_key,
            prefix=(
                f"Giao dịch này đã được phân loại rồi: {parent_label}.\n"
                "Mình chuyển sang giao dịch tiếp theo."
            ),
        )
        if not promoted:
            sh.clear_state(state_key)
            await messenger.send_text(
                f"Giao dịch này đã được phân loại rồi: {parent_label}.\n"
                "Mình đã bỏ lựa chọn cũ trên Zalo.",
                channel="zalo",
                recipient_id=sender_id,
            )
        return

    # 0 = create new category
    if number == 0:
        sh.set_state(state_key, {**state, "step": "await_zalo_new_cat_name"})
        await _zalo_send(sender_id, "Tên category mới? (VD: Gaming, Travel)")
        return

    if number < 1 or number > len(buckets):
        await messenger.send_text(
            f"Số không hợp lệ (1-{len(buckets)} hoặc 0 = tạo mới). Chọn lại:\n\n"
            f"{_format_zalo_bucket_options(buckets)}",
            channel="zalo",
            recipient_id=sender_id,
        )
        return

    selected = buckets[number - 1]
    bucket_id = selected["id"]

    # "🔁 Chuyển tiền giữa các tài khoản": outgoing leg of a move between the
    # user's own accounts — not spending, not income.
    if bucket_id == "xfer":
        await _zalo_finalize_transfer(sender_id, row_num, state, state_key)
        return

    # Backwards compat: stale state from previous version may still have
    # {"id": "new"} in the buckets list. Route to new-category flow.
    if bucket_id == "new":
        sh.set_state(state_key, {**state, "step": "await_zalo_new_cat_name"})
        await _zalo_send(sender_id, "Tên category mới? (VD: Gaming, Travel)")
        return

    subs = sh.get_sub_categories(bucket_id)
    if subs:
        sub_options = [{"key": s["key"], "label": s["label"]} for s in subs]
        sub_options.append({"key": "other", "label": "Other"})
        sh.set_state(state_key, {
            **state,
            "step": "await_zalo_sub",
            "parent_category": bucket_id,
            "sub_options": sub_options,
        })
        lines = [f"{selected['name']} — chọn sub-category:"]
        for i, sub in enumerate(sub_options, 1):
            lines.append(f"{i}. {sub['label']}")
        await _zalo_send(sender_id, "\n".join(lines))
        return

    await _zalo_finalize_transaction(
        sender_id,
        row_num,
        bucket_id,
        "",
        state,
        state_key,
    )


async def _handle_zalo_sub_reply(
    sender_id: str, text: str, state: dict, state_key: str
):
    sub_options = state.get("sub_options") if isinstance(state.get("sub_options"), list) else []
    if not text.isdigit():
        await _zalo_send(sender_id, f"Reply bằng số (1-{len(sub_options)}).")
        return
    idx = int(text) - 1
    if idx < 0 or idx >= len(sub_options):
        await _zalo_send(sender_id, f"Số không hợp lệ (1-{len(sub_options)}).")
        return

    selected = sub_options[idx]
    if selected["key"] == "other":
        sh.set_state(state_key, {**state, "step": "await_zalo_freetext_sub"})
        await _zalo_send(sender_id, "Sub-category này là gì? Gõ tên ngắn gọn.")
        return

    row_num = int(state["row_num"])
    parent = state.get("parent_category") or sh.get_parent_from_sheet(row_num)
    parent_label = sh.bucket_label(parent)
    await _zalo_finalize_transaction(
        sender_id,
        row_num,
        parent,
        selected["label"],
        state,
        state_key,
    )


async def _handle_zalo_freetext_sub(
    sender_id: str, text: str, state: dict, state_key: str
):
    label = text.strip()
    if not label:
        await _zalo_send(sender_id, "Tên sub-category không được trống.")
        return
    row_num = int(state["row_num"])
    parent = state.get("parent_category") or sh.get_parent_from_sheet(row_num)
    sh.save_custom_sub(parent, label)
    parent_label = sh.bucket_label(parent)
    await _zalo_finalize_transaction(
        sender_id,
        row_num,
        parent,
        f"📦 {label}",
        state,
        state_key,
    )


async def _handle_zalo_new_cat_name(
    sender_id: str, text: str, state: dict, state_key: str
):
    name = text.strip()
    if not name or len(name) > 40:
        await _zalo_send(sender_id, "Tên category không hợp lệ (1-40 ký tự).")
        return
    bucket_id = _zalo_slugify_label(name)
    if bucket_id in ("new", "skip", "xfer"):
        await _zalo_send(sender_id, "Tên này trùng từ khóa hệ thống. Nhập tên khác.")
        return

    from datetime import datetime
    import pytz

    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))
    existing = sh.get_active_buckets(month_key, force_refresh=True)
    if any(b["id"] == bucket_id for b in existing):
        await _zalo_send(sender_id, f"{name} đã tồn tại. Nhập tên khác.")
        return

    sh.write_budget_row(month_key, {"id": bucket_id, "name": name, "allocated": 0, "daily_cap": None})
    sh.invalidate_buckets_cache()
    await _zalo_finalize_transaction(
        sender_id,
        int(state["row_num"]),
        bucket_id,
        "",
        state,
        state_key,
    )


async def _zalo_finalize_transaction(
    sender_id: str,
    row_num: int,
    parent_category: str,
    sub_label: str,
    state: dict,
    state_key: str,
):
    amount = state.get("amount", 0)
    currency = state.get("currency", "VND")
    sh.finalize_transaction(row_num, parent_category, sub_label)

    # Apply ledger if applicable (same pattern as handlers/transaction.py)
    try:
        from handlers.transaction import _apply_ledger_for_row
        _apply_ledger_for_row(row_num)
    except Exception as e:
        print(f"[zalo] ledger error: {e}")

    # Cashback recompute only when this finalize follows a recat (flag set in
    # the zalo /recat path) — mirrors transaction._finalize.
    if state.get("cashback_recompute_after_finalize"):
        try:
            sh.recompute_cashback_for_tx(row_num)
        except Exception as e:
            print(f"[zalo] cashback recompute error row={row_num}: {e}")

    tx_direction = state.get("tx_direction", "out")
    summary = render_zalo_logged_summary(
        row_num=row_num,
        bucket_id=parent_category,
        sub_label=sub_label,
        amount=amount,
        tx_date=state.get("tx_date"),
        tx_direction=tx_direction,
        currency=currency,
    )

    queue = state.get("queue") if isinstance(state.get("queue"), list) else []
    if queue:
        promoted = await _promote_next_zalo_queue_item(
            sender_id,
            state,
            state_key,
            prefix=summary,
        )
        if promoted:
            return

    sh.clear_state(state_key)
    # Remind about transactions parked while the user was mid-flow (they are
    # stored under a separate state key, so they survived this whole flow).
    parked = zq.parked_count(sender_id)
    if parked:
        summary += f"\n\n📌 Còn {parked} giao dịch chờ phân loại — gửi /pending."
    await _zalo_send(sender_id, summary)

    # ── Keyword learn suggestion (mirrors Telegram transaction._finalize) ──
    # Only for manual category picks (not recat, not auto-cat).
    description = state.get("description", "")
    is_recat = bool(state.get("cashback_recompute_after_finalize"))
    if description and tx_direction == "out":
        try:
            from handlers.transaction import _extract_keyword
            existing_rule = sh.match_keyword_rule(description)

            if is_recat and existing_rule and existing_rule["bucket_id"] != parent_category:
                # Recat: old rule → wrong category → offer UPDATE
                old_cat = sh.bucket_label(existing_rule["bucket_id"]) or existing_rule["bucket_id"]
                new_cat = sh.bucket_label(parent_category) or parent_category
                sub_info = f" · {sub_label}" if sub_label else ""
                await _zalo_send(
                    sender_id,
                    f"Rule '{existing_rule['keyword']}' hiện trỏ → {old_cat}.\n"
                    f"Đổi thành → {new_cat}{sub_info}?\n"
                    "Reply Y để đổi, bất kỳ để giữ."
                )
                sh.set_state(state_key, {
                    "step": "await_zalo_kw_learn",
                    "row_num": row_num,
                    "keyword": existing_rule["keyword"],
                    "bucket_id": parent_category,
                    "sub_label": sub_label,
                    "action": "update",
                })
            elif not is_recat and not existing_rule:
                # Manual pick, no existing rule → offer CREATE
                suggested_kw = _extract_keyword(description)
                if suggested_kw and len(suggested_kw) >= 3:
                    cat_name = sh.bucket_label(parent_category) or parent_category
                    sub_info = f" · {sub_label}" if sub_label else ""
                    await _zalo_send(
                        sender_id,
                        f"Tạo rule '{suggested_kw}' → {cat_name}{sub_info} cho lần sau?\n"
                        "Reply Y để tạo, bất kỳ để bỏ qua."
                    )
                    sh.set_state(state_key, {
                        "step": "await_zalo_kw_learn",
                        "row_num": row_num,
                        "keyword": suggested_kw,
                        "bucket_id": parent_category,
                        "sub_label": sub_label,
                        "action": "create",
                    })
        except Exception as e:
            print(f"[zalo] keyword learn suggestion error: {e}")


async def _zalo_finalize_transfer(
    sender_id: str, row_num: int, state: dict, state_key: str,
):
    """Zalo twin of handlers.transaction.handle_transfer_selected."""
    from handlers import own_transfer as ot

    outcome = ot.apply_outgoing_as_transfer(row_num)
    if outcome.status == "invalid":
        await _zalo_send(sender_id, ot.invalid_text(outcome))
        return
    summary = ot.outcome_text(outcome)

    queue = state.get("queue") if isinstance(state.get("queue"), list) else []
    if queue:
        if await _promote_next_zalo_queue_item(sender_id, state, state_key, prefix=summary):
            return

    sh.clear_state(state_key)
    parked = zq.parked_count(sender_id)
    if parked:
        summary += f"\n\n📌 Còn {parked} giao dịch chờ phân loại — gửi /pending."
    await _zalo_send(sender_id, summary)


async def _promote_next_zalo_queue_item(
    sender_id: str,
    state: dict,
    state_key: str,
    prefix: str,
) -> bool:
    queue = state.get("queue") if isinstance(state.get("queue"), list) else []

    while queue:
        next_item = queue.pop(0)
        row_num = next_item.get("row_num") if isinstance(next_item, dict) else None
        buckets = next_item.get("buckets") if isinstance(next_item, dict) else None
        if not row_num or not buckets:
            continue
        try:
            next_row = sh.get_transaction_row(int(row_num))
        except Exception as e:
            print(f"[zalo] queued row read error row={row_num}: {e}")
            continue
        if sh.is_confirmed(next_row) or sh.is_cancelled(next_row):
            continue

        sh.set_state(state_key, {
            "step": "await_zalo_parent",
            **next_item,
            "queue": queue,
        })
        next_amount = next_item.get("amount", 0)
        next_currency = next_item.get("currency", "VND")
        next_description = next_item.get("description", "")
        next_buckets = next_item.get("buckets", [])
        await messenger.send_text(
            f"{prefix}\n\n"
            f"Giao dịch tiếp theo:\n"
            f"💸 -{sh.fmt_amount(next_amount, next_currency)}\n"
            f"{next_description}\n\n"
            f"Khoản này thuộc mục nào?\n\n"
            f"{_format_zalo_bucket_options(next_buckets)}",
            channel="zalo",
            recipient_id=sender_id,
        )
        return True

    return False


def _format_zalo_bucket_options(buckets: list[dict]) -> str:
    lines = [f"{i + 1}. {b['name']}" for i, b in enumerate(buckets)]
    lines.append("0. Tạo mục mới")
    return "\n".join(lines)

# ─── Zalo: cashback MCC learn ────────────────────────────────


async def _zalo_handle_cb_learn_mcc(chat_id: str, text: str, state: dict, state_key: str):
    """Handle numbered reply for unknown-MCC cashback classification.

    State contains: row_num, account_id, rules (list of {mcc, name}).
    User replies: 0 = exclude (no cashback), 1..N = pick MCC.
    """
    row_num = state.get("row_num")
    rules = state.get("rules") or []

    if not text.isdigit():
        await _zalo_send(chat_id, "Reply bằng số (0 = không hoàn, 1-N = chọn nhóm).")
        return

    choice = int(text)

    # 0 = exclude
    if choice == 0:
        sh.clear_state(state_key)
        try:
            tx_row = sh.get_transaction_row(row_num)
            description = tx_row[5] if len(tx_row) > 5 else ""
            keyword = sh.extract_keyword_from_description(description)
            if keyword:
                sh.add_mcc_exclusion(keyword, notes=f"declined from tx row {row_num}")
                await _zalo_send(chat_id, f"OK, '{keyword}' sẽ không hỏi lại.")
            else:
                await _zalo_send(chat_id, "OK, đã bỏ qua.")
        except Exception as e:
            print(f"[zalo] cb learn exclude error: {e}")
            await _zalo_send(chat_id, "OK, đã bỏ qua.")
        return

    # 1..N = pick MCC
    if choice < 1 or choice > len(rules):
        await _zalo_send(chat_id, f"Số không hợp lệ. Chọn 0-{len(rules)}.")
        return

    picked = rules[choice - 1]
    mcc_code = picked["mcc"]
    mcc_name = picked["name"]
    sh.clear_state(state_key)

    try:
        tx_row = sh.get_transaction_row(row_num)
        description = tx_row[5] if len(tx_row) > 5 else ""
        keyword = sh.extract_keyword_from_description(description)
        if not keyword:
            await _zalo_send(chat_id, "Không tìm được keyword để lưu. Đã bỏ qua.")
            return

        added = sh.add_mcc_map(
            pattern=keyword, mcc_code=mcc_code,
            mcc_label=mcc_name, notes=f"learned from tx row {row_num}",
        )

        try:
            result = sh.recompute_cashback_for_tx(row_num)
            cb_lines = [l for l in result.get("lines", []) if l.get("cashback_amount", 0) > 0]
            cb_total = sum(l.get("cashback_amount", 0) for l in cb_lines)
        except Exception:
            cb_total = 0

        status = "Đã có" if not added else "Đã lưu"
        msg = f"{status} '{keyword}' → {mcc_name} ({mcc_code})"
        if cb_total > 0:
            msg += f"\n+{sh.fmt_amount(cb_total)} hoàn tiền"
        else:
            msg += "\nLần sau tự nhận diện."
        await _zalo_send(chat_id, msg)
    except Exception as e:
        print(f"[zalo] cb learn apply error: {e}")
        await _zalo_send(chat_id, f"Lỗi: {e}")


# ─── Zalo: keyword learn suggestion ──────────────────────────


async def _zalo_handle_kw_learn(chat_id: str, text: str, state: dict, state_key: str):
    """Handle Y/N reply for keyword rule creation suggestion.

    State contains: row_num, keyword, bucket_id, sub_label, action (create/update).
    """
    answer = text.strip().lower()
    row_num = state.get("row_num")
    keyword = state.get("keyword", "")
    bucket_id = state.get("bucket_id", "")
    sub_label = state.get("sub_label", "")
    action = state.get("action", "create")

    sh.clear_state(state_key)

    if answer not in ("y", "yes", "1", "có", "ok"):
        await _zalo_send(chat_id, "OK, giữ nguyên.")
        return

    try:
        cat_name = sh.bucket_label(bucket_id) or bucket_id
        sub_info = f" · {sub_label}" if sub_label else ""

        if action == "update":
            existing = sh.match_keyword_rule(
                sh.get_transaction_row(row_num)[5] if sh.get_transaction_row(row_num) and len(sh.get_transaction_row(row_num)) > 5 else ""
            )
            if existing and existing.get("row_num"):
                sh.update_keyword_rule(existing["row_num"], bucket_id=bucket_id, sub_label=sub_label)
                await _zalo_send(chat_id, f"Rule '{existing['keyword']}' đã đổi → {cat_name}{sub_info}")
            else:
                await _zalo_send(chat_id, "Không tìm thấy rule cũ.")
        else:
            added = sh.add_keyword_rule(keyword, bucket_id, sub_label)
            if added:
                await _zalo_send(chat_id, f"Rule mới: '{keyword}' → {cat_name}{sub_info}")
            else:
                await _zalo_send(chat_id, f"Rule '{keyword}' → {cat_name} đã tồn tại.")
    except Exception as e:
        print(f"[zalo] kw learn error: {e}")
        await _zalo_send(chat_id, f"Lỗi: {e}")


# ─── Zalo: /lang ──────────────────────────────────────────────


async def _zalo_cmd_lang(chat_id: str, text: str):
    """Switch bot language via Zalo: /lang vi | /lang en."""
    from i18n.core import get_lang, set_lang

    parts = text.strip().split()
    lang_names = {"vi": "Tiếng Việt", "en": "English"}

    if len(parts) >= 2 and parts[1].lower() in ("vi", "en"):
        lang = parts[1].lower()
        set_lang(lang)
        await _zalo_send(chat_id, f"Đã chuyển sang {lang_names[lang]}.")
    else:
        current = get_lang()
        await _zalo_send(
            chat_id,
            f"Ngôn ngữ hiện tại: {lang_names.get(current, current)}\n\n"
            "Đổi: /lang vi hoặc /lang en"
        )


# ─── Zalo: /today ─────────────────────────────────────────────


async def _zalo_cmd_today(chat_id: str):
    """Send today's spending status via Zalo (plain text)."""
    from datetime import datetime
    import pytz
    from config import TIMEZONE, DAILY_BUCKET_ID

    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    month_key = sh.fmt_month(now)

    buckets = sh.get_active_buckets(month_key)
    daily_bkt = next((b for b in buckets if b["id"] == DAILY_BUCKET_ID), None)

    day = sh.get_daily_status(now)

    if not daily_bkt or not daily_bkt.get("daily_cap"):
        msg = (
            f"Daily spending — {now.strftime('%b %d')}\n\n"
            f"Đã tiêu: {sh.fmt_amount(day['spent'])}\n\n"
            "Chưa set daily limit. Bật: /manage → Daily Spending → 5 (Daily cap)."
        )
    else:
        pct = sh.calc_pct(day["spent"], day["cap"])
        msg = (
            f"Daily spending — {now.strftime('%b %d')}\n\n"
            f"{sh.make_bar(pct)} {pct}%\n"
            f"Đã tiêu: {sh.fmt_amount(day['spent'])} / {sh.fmt_amount(day['cap'])}\n"
            f"Còn lại: {sh.fmt_amount(day['remaining'])}\n"
        )
        if pct >= 100:
            msg += "\nVượt giới hạn ngày."
        elif pct >= 80:
            msg += f"\nCòn {sh.fmt_amount(day['remaining'])} hôm nay."
        elif day["spent"] == 0:
            msg += "\nHôm nay chưa tiêu gì."

    await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)


# ─── Zalo: /report ────────────────────────────────────────────


async def _zalo_cmd_report(chat_id: str, text: str, state_key: str):
    """Send spending report via Zalo with period selection menu."""
    from handlers.report import (
        _scan_period, _render_account_lens, _render_category_lens,
        _PERIOD_ALIASES, render_cashback_section,
    )

    parts = text.strip().split()
    period_code = "m"
    if len(parts) >= 2:
        period_code = _PERIOD_ALIASES.get(parts[1].lower(), "m")

    data = _scan_period(period_code)
    # Default: category lens + global cashback section (both-channel parity)
    msg = messenger._strip_markdown(_render_category_lens(data))
    msg += messenger._strip_markdown(render_cashback_section(period_code))

    msg += (
        "\n\nĐổi kỳ: reply số\n"
        "1. Tuần\n"
        "2. Tháng\n"
        "3. Quý\n"
        "4. Năm\n"
        "5. Xem theo Account\n"
        "- /cancel để thoát"
    )

    sh.set_state(state_key, {"step": "zalo_report_menu", "period": period_code, "lens": "c"})
    await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)


async def _zalo_report_handle_menu(chat_id: str, text: str, state: dict, state_key: str):
    """Handle report period/lens switching."""
    from handlers.report import (
        _scan_period, _render_account_lens, _render_category_lens,
        render_cashback_section,
    )

    period_map = {"1": "w", "2": "m", "3": "q", "4": "y"}
    current_period = state.get("period", "m")
    current_lens = state.get("lens", "c")

    if text in period_map:
        current_period = period_map[text]
    elif text == "5":
        # Toggle lens
        current_lens = "a" if current_lens == "c" else "c"
    else:
        await messenger.send_text("Reply 1-5 hoặc /cancel.", channel="zalo", recipient_id=chat_id)
        return

    data = _scan_period(current_period)
    if current_lens == "a":
        msg = messenger._strip_markdown(_render_account_lens(data))
    else:
        msg = messenger._strip_markdown(_render_category_lens(data))
    msg += messenger._strip_markdown(render_cashback_section(current_period))  # both lenses

    lens_label = "Account" if current_lens == "a" else "Category"
    toggle_label = "Category" if current_lens == "a" else "Account"
    msg += (
        "\n\nĐổi kỳ: reply số\n"
        "1. Tuần\n"
        "2. Tháng\n"
        "3. Quý\n"
        "4. Năm\n"
        f"5. Xem theo {toggle_label}\n"
        "- /cancel để thoát"
    )

    sh.set_state(state_key, {"step": "zalo_report_menu", "period": current_period, "lens": current_lens})
    await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)


# ─── Zalo: /accounts ──────────────────────────────────────────


async def _zalo_handle_account_setup_action(
    chat_id: str,
    action: str,
    setup_key: str,
    state_key: str,
):
    if not setup_key:
        await _zalo_send(chat_id, "Thiếu setup key. Reply dạng: setup <key> hoặc skip <key>.")
        return

    entry = sh.get_pending_by_setup_key(setup_key)
    if not entry:
        await _zalo_send(chat_id, "Phiên setup đã hết hạn hoặc đã hoàn tất. Đợi tx mới hoặc dùng /accounts add.")
        return

    if action == "skip":
        sh.mark_pending_skipped(setup_key)
        sh.clear_state(state_key)
        await _zalo_send(chat_id, "Đã skip. Giao dịch vẫn được ghi nhưng không gắn account/card.")
        return

    sh.set_state(state_key, {
        "step": "zalo_accounts_name",
        "pending_setup_key": setup_key,
        "pending_source_key": entry["source_key"],
        "pending_identifier": entry["identifier"],
        "new_acct_row_num": entry["tx_row_num"] or 0,
        "pending_account": {},
    })
    await _zalo_send(
        chat_id,
        f"Setup account/card mới — {entry['identifier']}\n\n"
        "Nhập tên hiển thị:\n"
        "(VD: Ngân hàng chính, Cake Visa 8421)",
    )


async def _zalo_cmd_accounts(chat_id: str, text: str, state_key: str):
    """List accounts or start add wizard.

    Subcommands:
      /accounts       → list (default)
      /accounts add   → start manual add wizard
    """
    from handlers.accounts import _account_list_lines

    parts = text.strip().split()
    sub = parts[1].lower() if len(parts) >= 2 else ""

    if sub in ("add", "new", "create"):
        sh.set_state(state_key, {
            "step": "zalo_accounts_name",
            "pending_source_key": "",
            "pending_setup_key": "",
            "pending_identifier": "",
            "new_acct_row_num": 0,
            "pending_account": {},
        })
        await messenger.send_text(
            "Setup account mới\n\n"
            "Nhập tên hiển thị:\n"
            "(VD: Ngân hàng chính, Cake Visa 8421)",
            channel="zalo", recipient_id=chat_id,
        )
        return

    if sub == "assign":
        slug = parts[2].strip() if len(parts) >= 3 else ""
        await _zalo_cmd_accounts_assign(chat_id, slug, state_key)
        return

    # Default: list
    lines = _account_list_lines()
    msg = "Accounts đã setup\n\n" + "\n\n".join(lines)
    msg = messenger._strip_markdown(msg)
    msg += "\n\nDùng /accounts add để thêm account mới."
    msg += "\nDùng /accounts assign <slug> để gán tx lịch sử chưa map."
    await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)


async def _zalo_accounts_handle_name(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Step 1: receive account name, ask for type."""
    from handlers.accounts import _slugify

    name = text.strip()
    if not (1 <= len(name) <= 60):
        await messenger.send_text(
            "Tên 1-60 ký tự. Thử lại.",
            channel="zalo", recipient_id=chat_id,
        )
        return

    slug = _slugify(name)

    # Check slug collision
    existing = sh.find_account_by_id(slug)
    if existing and not state.get("pending_source_key"):
        await messenger.send_text(
            f"Account {slug} đã tồn tại! Thử tên khác.",
            channel="zalo", recipient_id=chat_id,
        )
        return

    sh.set_state(state_key, {
        **state,
        "step": "zalo_accounts_type",
        "acc_name": name,
        "acc_slug": slug,
        "pending_account": {"name": name, "id": slug},
    })
    await messenger.send_text(
        f"Tên: {name} (slug: {slug})\n\n"
        "Chọn loại tài khoản:\n"
        "1. Bank\n"
        "2. Debit\n"
        "3. Cash\n"
        "4. Credit card",
        channel="zalo", recipient_id=chat_id,
    )


async def _zalo_accounts_handle_type(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Step 2: receive type, commit account."""
    type_map = {"1": "bank", "2": "debit", "3": "cash", "4": "credit"}
    acc_type = type_map.get(text.strip())
    if not acc_type:
        await messenger.send_text(
            "Reply 1, 2, 3 hoặc 4.",
            channel="zalo", recipient_id=chat_id,
        )
        return

    pending = dict(state.get("pending_account") or {})
    pending.update({
        "name": state.get("acc_name", ""),
        "id": state.get("acc_slug", ""),
        "type": acc_type,
        "currency": "VND",
    })

    if acc_type == "credit":
        sh.set_state(state_key, {
            **state,
            "step": "zalo_accounts_credit_limit",
            "pending_account": pending,
        })
        await _zalo_send(
            chat_id,
            "Hạn mức thẻ tín dụng (VND)?\n"
            "Vd: 30000000",
        )
        return

    pending["starting_balance"] = 0
    pending["credit_limit"] = 0
    pending["starting_outstanding"] = 0
    await _zalo_commit_account_setup(chat_id, {**state, "pending_account": pending}, state_key)


async def _zalo_accounts_handle_credit_limit(
    chat_id: str, text: str, state: dict, state_key: str
):
    val = parse_money(text)
    if val is None or val <= 0:
        await _zalo_send(chat_id, "Hạn mức phải là số dương. Thử lại.")
        return
    pending = dict(state.get("pending_account") or {})
    pending["credit_limit"] = val
    sh.set_state(state_key, {
        **state,
        "step": "zalo_accounts_credit_outstanding",
        "pending_account": pending,
    })
    await _zalo_send(
        chat_id,
        "Dư nợ hiện tại trên thẻ (VND)?\n"
        "Nhập 0 nếu chưa dùng hoặc đã trả hết.",
    )


async def _zalo_accounts_handle_credit_outstanding(
    chat_id: str, text: str, state: dict, state_key: str
):
    val = parse_money(text)
    if val is None or val < 0:
        await _zalo_send(chat_id, "Dư nợ phải >= 0. Thử lại.")
        return
    pending = dict(state.get("pending_account") or {})
    limit = float(pending.get("credit_limit") or 0)
    if val > limit:
        await _zalo_send(
            chat_id,
            f"Dư nợ {sh.fmt_amount(val)} lớn hơn hạn mức {sh.fmt_amount(limit)}. Kiểm tra lại.",
        )
        return
    pending["starting_outstanding"] = val
    pending["starting_balance"] = 0
    sh.set_state(state_key, {
        **state,
        "step": "zalo_accounts_credit_statement",
        "pending_account": pending,
    })
    await _zalo_send(chat_id, _credit_statement_prompt())


async def _zalo_accounts_handle_credit_statement(
    chat_id: str, text: str, state: dict, state_key: str
):
    day, ok, err = parse_billing_day(text)
    if not ok:
        await _zalo_send(chat_id, err)
        return
    pending = dict(state.get("pending_account") or {})
    pending["statement_day"] = day
    sh.set_state(state_key, {
        **state,
        "step": "zalo_accounts_credit_due",
        "pending_account": pending,
    })
    await _zalo_send(chat_id, _credit_due_prompt())


async def _zalo_accounts_handle_credit_due(
    chat_id: str, text: str, state: dict, state_key: str
):
    day, ok, err = parse_billing_day(text)
    if not ok:
        await _zalo_send(chat_id, err)
        return
    pending = dict(state.get("pending_account") or {})
    pending["due_day"] = day
    await _zalo_commit_account_setup(chat_id, {**state, "pending_account": pending}, state_key)


async def _zalo_commit_account_setup(chat_id: str, state: dict, state_key: str):
    pending = state.get("pending_account") or {}
    source_key = (state.get("pending_source_key") or "").strip().lower()
    trigger_row = state.get("new_acct_row_num")

    if not pending.get("id") or not pending.get("type") or not pending.get("currency"):
        sh.clear_state(state_key)
        await _zalo_send(chat_id, "Thiếu dữ liệu setup. Gửi /accounts add để thử lại.")
        return

    bind_message: str | None = None
    account_id = pending["id"]
    async with sh.account_lock:
        existing_by_source = sh.find_account_by_source_key(source_key) if source_key else None
        if existing_by_source:
            account_id = existing_by_source["id"]
            bind_message = f"Account {account_id} đã có sẵn theo source này — dùng account cũ."
        else:
            ok = sh.add_account(
                account_id=pending["id"],
                name=pending["name"],
                acc_type=pending["type"],
                currency=pending["currency"],
                source_keys=[source_key] if source_key else [],
                starting_balance=float(pending.get("starting_balance") or 0),
                credit_limit=float(pending.get("credit_limit") or 0),
                starting_outstanding=float(pending.get("starting_outstanding") or 0),
                statement_day=pending.get("statement_day"),
                due_day=pending.get("due_day"),
            )
            if ok:
                account_id = pending["id"]
            else:
                slug_match = sh.find_account_by_id(pending["id"])
                if slug_match and source_key:
                    sh.add_source_key_to_account(slug_match["id"], source_key)
                    account_id = slug_match["id"]
                    bind_message = f"Đã link source {source_key} vào account có sẵn {account_id}."
                else:
                    sh.clear_state(state_key)
                    await _zalo_send(
                        chat_id,
                        f"Slug {pending['id']} đã tồn tại. Hủy setup, thử lại với tên khác.",
                    )
                    return

    backfilled = _zalo_backfill_account(account_id, source_key, trigger_row)
    setup_key = state.get("pending_setup_key") or ""
    if setup_key:
        sh.mark_pending_completed(setup_key)

    sh.clear_state(state_key)
    if bind_message:
        msg = bind_message
    else:
        msg = (
            f"Account {pending['name']} đã setup\n"
            f"slug: {account_id}\n"
            f"type: {pending['type']} · {pending['currency']}"
        )
        if source_key:
            msg += f"\nsource: {source_key}"
    if backfilled:
        msg += f"\nĐã backfill {backfilled} tx gần đây."
    await _zalo_send(chat_id, msg)


def _zalo_backfill_account(account_id: str, source_key: str, trigger_row: int | None) -> int:
    count = 0
    if trigger_row:
        try:
            row_num = int(trigger_row)
            sh.set_tx_account(row_num, account_id)
            row = sh.get_transaction_row(row_num)
            confirmed = sh.is_confirmed(row) and not sh.is_cancelled(row)
            if confirmed and not sh.is_ledger_applied(row_num):
                from handlers.transaction import _apply_ledger_for_row
                _apply_ledger_for_row(row_num)
            count += 1
        except Exception as e:
            print(f"[zalo accounts] backfill trigger error row={trigger_row}: {e}")
    try:
        count += sh.backfill_account_id_by_source_key(account_id, source_key)
    except Exception as e:
        print(f"[zalo accounts] source-key backfill error source={source_key!r}: {e}")
    return count


async def _zalo_cmd_accounts_assign(chat_id: str, slug: str, state_key: str):
    if not slug:
        await _zalo_send(
            chat_id,
            "Usage: /accounts assign <slug>\n"
            "Vd: /accounts assign bank_3456\n\n"
            "Gán tất cả tx cùng currency chưa map account vào account này.",
        )
        return

    acc = sh.find_account_by_id(slug)
    if not acc:
        await _zalo_send(chat_id, f"Account {slug} không tồn tại. Gửi /accounts để xem list.")
        return

    ws = sh._sheet(sh.S.TRANSACTIONS)
    rows = ws.get_all_values()[1:]
    candidate_rows: list[int] = []
    total_out = total_in = 0.0
    out_count = in_count = 0
    for i, row in enumerate(rows):
        if len(row) < 8:
            continue
        if sh.is_cancelled(row):
            continue   # a cancelled row is not money this account holds
        if (row[16] if len(row) > 16 else "").strip():
            continue
        if sh.row_currency(row) != acc["currency"]:
            continue
        tx_type = row[6] if len(row) > 6 else ""
        if tx_type not in ("Tiền ra", "Tiền vào"):
            continue
        amount = sh._parse_amount(row[7]) or 0.0
        if amount <= 0:
            continue
        candidate_rows.append(i + 2)
        if tx_type == "Tiền ra":
            total_out += amount
            out_count += 1
        else:
            total_in += amount
            in_count += 1

    if not candidate_rows:
        await _zalo_send(chat_id, f"Không có tx {acc['currency']} nào chưa map account cho {slug}.")
        return

    sh.set_state(state_key, {
        "step": "zalo_accounts_assign_confirm",
        "assign_slug": slug,
        "assign_rows": candidate_rows,
    })
    await _zalo_send(
        chat_id,
        f"Bulk assign — {slug} ({acc['currency']}, {acc['type']})\n\n"
        f"Tx chưa map:\n"
        f"Vào: +{sh.fmt_amount(total_in, acc['currency'])} ({in_count} tx)\n"
        f"Ra: -{sh.fmt_amount(total_out, acc['currency'])} ({out_count} tx)\n\n"
        f"Tổng: {len(candidate_rows)} tx → gán hết vào {slug}?\n"
        'Reply "yes" để xác nhận, hoặc bất kỳ để hủy.',
    )


async def _zalo_accounts_handle_assign_confirm(
    chat_id: str, text: str, state: dict, state_key: str
):
    if text.lower() not in ("yes", "y", "co", "có"):
        sh.clear_state(state_key)
        await _zalo_send(chat_id, "Đã hủy bulk assign.")
        return

    rows: list[int] = state.get("assign_rows") or []
    slug = state.get("assign_slug") or ""
    if not rows or not slug:
        sh.clear_state(state_key)
        await _zalo_send(chat_id, "State đã hết hạn. Chạy /accounts assign <slug> lại.")
        return

    ws = sh._sheet(sh.S.TRANSACTIONS)
    ws.batch_update([{"range": f"Q{rn}:Q{rn}", "values": [[slug]]} for rn in rows])
    sh.clear_state(state_key)
    await _zalo_send(chat_id, f"Đã assign {len(rows)} tx → {slug}. Gửi /report để kiểm tra.")


async def _zalo_cmd_recat(chat_id: str, text: str, state_key: str):
    """Zalo /recat — mirror the Telegram command:

    /recat            → numbered picker of the 8 most recent outgoing tx
    /recat <row_num>  → target a sheet row directly (power-user mode)
    """
    parts = text.strip().split()
    if len(parts) >= 2 and parts[1].isdigit():
        await _zalo_recat_row(chat_id, int(parts[1]), state_key)
        return

    recent = sh.get_recent_transactions(limit=8)
    if not recent:
        await _zalo_send(chat_id, "Không có giao dịch nào trong tháng này.")
        return

    lines = ["Re-categorize — chọn giao dịch muốn sửa (reply số):", ""]
    rows: list[int] = []
    for i, tx in enumerate(recent, 1):
        desc = tx["description"][:30] + "…" if len(tx["description"]) > 30 else tx["description"]
        status = f"→ {tx['bucket_name']}" if tx["bucket_name"] else "(chưa phân loại)"
        lines.append(f"{i}. -{sh.fmt_amount(tx['amount'], tx['currency'])} {desc} {status}")
        rows.append(tx["row_num"])
    lines.append("")
    lines.append("- /cancel để thoát")

    sh.set_state(state_key, {"step": "zalo_recat_pick", "recat_rows": rows})
    await _zalo_send(chat_id, "\n".join(lines))


async def _zalo_recat_handle_pick(chat_id: str, text: str, state: dict, state_key: str):
    rows = state.get("recat_rows") or []
    if not text.isdigit():
        await _zalo_send(chat_id, f"Reply bằng số (1-{len(rows)}) hoặc /cancel.")
        return
    idx = int(text) - 1
    if idx < 0 or idx >= len(rows):
        await _zalo_send(chat_id, f"Số không hợp lệ (1-{len(rows)}).")
        return
    await _zalo_recat_row(chat_id, int(rows[idx]), state_key)


async def _zalo_cmd_cancel_tx(chat_id: str, text: str, state_key: str):
    """Zalo /cancel_tx — same core as Telegram, numbered instead of tapped.

    /cancel_tx            → 3 giao dịch gần nhất, reply số để chọn
    /cancel_tx <row_num>  → nhảy thẳng tới màn xác nhận
    """
    parts = text.strip().split()
    if len(parts) >= 2 and parts[1].isdigit():
        await _zalo_cancel_tx_show(chat_id, int(parts[1]), state_key)
        return
    await _zalo_cancel_tx_page(chat_id, 0, state_key)


async def _zalo_cancel_tx_page(chat_id: str, offset: int, state_key: str):
    """One numbered page of the picker; '0' pulls the next, older page."""
    size = ctx.PAGE_SIZE if offset == 0 else ctx.MORE_PAGE_SIZE
    txs = ctx.page(offset=offset, limit=size)
    if not txs:
        await _zalo_send(chat_id, f"Không có giao dịch nào trong {ctx.MAX_AGE_DAYS} ngày qua.")
        sh.clear_state(state_key)
        return

    lines = ["Huỷ giao dịch — chọn giao dịch (reply số):", ""]
    rows: list[int] = []
    for i, tx in enumerate(txs, 1):
        lines.append(f"{i}. {_ctx_line(tx)}")
        rows.append(tx["row_num"])
    lines.append("")
    more = ctx.has_more(offset + len(txs))
    if more:
        lines.append(f"0. Xem {ctx.MORE_PAGE_SIZE} giao dịch cũ hơn")
    lines.append("- /cancel để thoát")

    sh.set_state(state_key, {
        "step": "zalo_cancel_tx_pick",
        "cancel_rows": rows,
        "cancel_offset": offset,
        "cancel_more": more,
    })
    await _zalo_send(chat_id, "\n".join(lines))


async def _zalo_cancel_tx_handle_pick(chat_id: str, text: str, state: dict, state_key: str):
    rows = state.get("cancel_rows") or []
    choice = text.strip()
    if not choice.isdigit():
        await _zalo_send(chat_id, f"Reply bằng số (1-{len(rows)}) hoặc /cancel.")
        return
    idx = int(choice)
    if idx == 0:
        if not state.get("cancel_more"):
            await _zalo_send(chat_id, "Hết giao dịch trong 30 ngày.")
            return
        await _zalo_cancel_tx_page(
            chat_id, int(state.get("cancel_offset") or 0) + len(rows), state_key)
        return
    if idx < 1 or idx > len(rows):
        await _zalo_send(chat_id, f"Số không hợp lệ (1-{len(rows)}).")
        return
    await _zalo_cancel_tx_show(chat_id, int(rows[idx - 1]), state_key)


async def _zalo_cancel_tx_show(chat_id: str, row_num: int, state_key: str):
    """Confirmation screen: what cancelling gives back, or an offer to restore."""
    row, reason = ctx.check(row_num)

    if reason == "already":
        info = ctx.describe(row)
        head = (f"Giao dịch này đã huỷ:\n"
                f"{_ctx_when(info['date'])} · -{sh.fmt_amount(info['amount'], info['currency'])}\n"
                f"{info['description']}\n\n")
        blocked = ctx._blocking_reason(row)
        if blocked:   # restore would only refuse — say so instead of asking
            sh.clear_state(state_key)
            await _zalo_send(chat_id, head + _CTX_REFUSALS.get(
                blocked, "Không khôi phục được."))
            return
        sh.set_state(state_key, {"step": "zalo_cancel_tx_confirm",
                                 "row_num": row_num, "mode": "restore"})
        await _zalo_send(
            chat_id, head + "Khôi phục lại? Reply 'co' để khôi phục, gì khác để thôi.")
        return

    if reason:
        sh.clear_state(state_key)
        await _zalo_send(chat_id, _CTX_REFUSALS.get(reason, f"Không huỷ được ({reason})."))
        return

    info = ctx.describe(row)
    cb_amount = sh.cashback_total_for_tx(row_num)
    msg = (f"Huỷ giao dịch này?\n"
           f"{_ctx_when(info['date'])} · -{sh.fmt_amount(info['amount'], info['currency'])}\n"
           f"{info['description']}\n\nSẽ hoàn lại:\n"
           f"- Hạn mức {sh.fmt_amount(info['amount'], info['currency'])}")
    if info["account_id"]:
        msg += f" cho {info['account_id']}"
    if cb_amount > 0:
        msg += (f"\n- Thu hồi {sh.fmt_amount(cb_amount)} cashback "
                f"→ trả cap lại cho các giao dịch sau")
    msg += "\n\nReply 'co' để huỷ, gì khác để thôi."

    sh.set_state(state_key, {"step": "zalo_cancel_tx_confirm",
                             "row_num": row_num, "mode": "cancel"})
    await _zalo_send(chat_id, msg)


async def _zalo_cancel_tx_handle_confirm(chat_id: str, text: str, state: dict, state_key: str):
    row_num = int(state.get("row_num") or 0)
    mode = state.get("mode") or "cancel"
    sh.clear_state(state_key)

    # Mirrors the /cashback delete confirm: accept the accented and bare forms.
    if text.strip().lower() not in ("co", "có", "y", "yes", "ok"):
        await _zalo_send(chat_id, "Đã thôi, không thay đổi gì.")
        return

    if mode == "restore":
        result = ctx.restore(row_num)
        if not result.get("ok"):
            await _zalo_send(chat_id, _CTX_REFUSALS.get(result.get("reason"),
                                                        "Không khôi phục được."))
            return
        msg = (f"Đã khôi phục: -{sh.fmt_amount(result['amount'], result['currency'])} · "
               f"{result['description']}")
        if result.get("cashback_reclaimed", 0) > 0:
            msg += f"\nCashback tính lại: {sh.fmt_amount(result['cashback_reclaimed'])}."
        msg += _ctx_cashback_warning(result)
        await _zalo_send(chat_id, msg)
        return

    result = ctx.cancel(row_num)
    if not result.get("ok"):
        await _zalo_send(chat_id, _CTX_REFUSALS.get(result.get("reason"), "Không huỷ được."))
        return
    msg = (f"Đã huỷ: -{sh.fmt_amount(result['amount'], result['currency'])} · "
           f"{result['description']}\nĐã hoàn hạn mức.")
    if result.get("cashback_reclaimed", 0) > 0:
        msg += f" Thu hồi {sh.fmt_amount(result['cashback_reclaimed'])} cashback"
        msg += ("." if result.get("cashback_recomputed") is False
                else " và tính lại cả kỳ.")
    msg += _ctx_cashback_warning(result)
    msg += "\n\nGõ /cancel_tx rồi chọn lại giao dịch này nếu muốn khôi phục."
    await _zalo_send(chat_id, msg)


async def _zalo_recat_row(chat_id: str, row_num: int, state_key: str):
    """Re-categorize one sheet row via the Zalo numbered picker."""
    if row_num < 2:
        await _zalo_send(chat_id, f"Không tìm thấy transaction row {row_num}.")
        return
    row = sh.get_transaction_row(row_num)
    if not row:
        await _zalo_send(chat_id, f"Không tìm thấy transaction row {row_num}.")
        return

    amount = sh._parse_amount(row[7]) if len(row) > 7 else 0
    description = row[5] if len(row) > 5 else ""
    currency = sh.row_currency(row)
    tx_direction = "in" if (row[6] if len(row) > 6 else "") == "Tiền vào" else "out"
    if tx_direction == "in":
        await _zalo_send(chat_id, "Income hiện không cần category. Không recat.")
        return

    # Transfers & cc payments have their own 2-leg ledger — recategorizing
    # one as a bucket expense would corrupt account balances (mirrors the
    # Telegram guard).
    ledger_type = (row[17] if len(row) > 17 else "").strip().lower()
    if ledger_type in ("transfer", "cc_payment"):
        await _zalo_send(chat_id, "Giao dịch chuyển khoản / trả thẻ có ledger riêng — không recat.")
        return

    # A cancelled row is out of the books; recategorizing it would clear
    # Confirmed and walk the user through a flow that changes nothing.
    if sh.is_cancelled(row):
        await _zalo_send(chat_id, "Giao dịch này đã huỷ — gõ /cancel_tx để khôi phục trước khi sửa phân loại.")
        return

    from datetime import datetime
    import pytz

    tz = pytz.timezone(TIMEZONE)
    # Historical tx keep their own month — cross-month recat must not use
    # "now" (mirrors the Telegram fix): summaries + bucket lists follow the
    # month the tx belongs to.
    row_month = row[14] if len(row) > 14 else ""
    month_key = row_month or sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key, force_refresh=True)
    if not buckets:
        await _zalo_send(chat_id, f"Không có category active cho tháng {month_key}. Dùng /manage trước.")
        return

    sh.reset_transaction_row(row_num)
    # Mirror handle_recategorize: void cashback now, recompute after finalize.
    try:
        sh.void_cashback_for_tx(row_num)
    except Exception as e:
        print(f"[cashback] void on zalo /recat failed row={row_num}: {e}")

    bucket_map = [{"id": b["id"], "name": b["name"]} for b in buckets]
    if tx_direction == "out":
        bucket_map.append({"id": "xfer", "name": tg.TRANSFER_BUTTON_TEXT})
    sh.set_state(state_key, {
        "step": "await_zalo_parent",
        "row_num": row_num,
        "amount": amount,
        "currency": currency,
        "description": description,
        "tx_direction": tx_direction,
        "tx_date": row[1] if len(row) > 1 else "",
        "buckets": bucket_map,
        "queue": [],
        "cashback_recompute_after_finalize": True,
    })
    await _zalo_send(
        chat_id,
        f"Re-categorize: -{sh.fmt_amount(amount, currency)}\n"
        f"{description}\n\n"
        f"Khoản này thuộc mục nào?\n\n"
        f"{_format_zalo_bucket_options(bucket_map)}",
    )


async def _zalo_cmd_pending(chat_id: str, state_key: str):
    """Zalo /pending — categorize transactions parked while the user was
    mid-flow (mirrors the Telegram /pending command)."""
    from datetime import datetime
    import pytz

    item = zq.pop_next_unconfirmed(chat_id)
    if not item:
        await _zalo_send(chat_id, "Không có giao dịch nào chờ phân loại.")
        return

    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key, force_refresh=True)
    if not buckets:
        # Put the item back so it isn't lost, then point at /manage.
        zq.park(chat_id, item)
        await _zalo_send(chat_id, "Chưa có category nào. Dùng /manage trước.")
        return

    bucket_map = [{"id": b["id"], "name": b["name"]} for b in buckets]
    if item.get("tx_direction", "out") == "out":
        bucket_map.append({"id": "xfer", "name": tg.TRANSFER_BUTTON_TEXT})
    remaining = zq.parked_count(chat_id)
    remaining_note = f"\n📌 Còn {remaining} giao dịch chờ sau giao dịch này.\n" if remaining else ""

    sh.set_state(state_key, {
        "step": "await_zalo_parent",
        "row_num": item["row_num"],
        "amount": item.get("amount", 0),
        "currency": item.get("currency", "VND"),
        "description": item.get("description", ""),
        "tx_direction": item.get("tx_direction", "out"),
        "tx_date": item.get("tx_date", ""),
        "buckets": bucket_map,
        "queue": [],
    })
    await _zalo_send(
        chat_id,
        f"💸 -{sh.fmt_amount(item.get('amount', 0), item.get('currency', 'VND'))}\n"
        f"{item.get('description', '')}\n{remaining_note}\n"
        f"Khoản này thuộc mục nào?\n\n"
        f"{_format_zalo_bucket_options(bucket_map)}",
    )


# ─── Zalo: /manage ────────────────────────────────────────────


async def _zalo_cmd_manage(chat_id: str, state_key: str):
    """Show category list with numbered menu for manage actions."""
    from datetime import datetime
    import pytz
    from config import TIMEZONE

    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key, force_refresh=True)

    if not buckets:
        async with sh.bootstrap_lock:
            buckets = sh.get_active_buckets(month_key, force_refresh=True)
            if not buckets:
                sh.bootstrap_buckets_from_previous_month(month_key)
                buckets = sh.get_active_buckets(month_key, force_refresh=True)
            if not buckets:
                sh.bootstrap_default_categories(month_key)
                buckets = sh.get_active_buckets(month_key, force_refresh=True)

    lines = [f"Manage Categories — {month_key}\n"]
    total = 0
    for i, b in enumerate(buckets, 1):
        alloc = b.get("allocated", 0)
        if alloc > 0:
            lines.append(f"{i}. {b['name']}   {sh.fmt_amount(alloc)}")
            total += alloc
        else:
            lines.append(f"{i}. {b['name']}   tracking")
    lines.append(f"─────────────────────\nTotal: {sh.fmt_amount(total)}")
    lines.append("\nReply:")
    lines.append('- Số (VD: "3") để sửa category đó')
    lines.append('- "add" để thêm category mới')
    lines.append("- /cancel để thoát")

    sh.set_state(state_key, {"step": "zalo_manage", "month_key": month_key})
    await messenger.send_text("\n".join(lines), channel="zalo", recipient_id=chat_id)


async def _zalo_manage_handle_menu(chat_id: str, text: str, state: dict, state_key: str):
    """Handle manage menu: pick category by number or add."""
    month_key = state.get("month_key", "")

    if text.lower() == "add":
        sh.set_state(state_key, {**state, "step": "zalo_manage_add_name"})
        await messenger.send_text(
            "Nhập tên category mới:\n(VD: Gaming, Travel, Food)",
            channel="zalo", recipient_id=chat_id,
        )
        return

    if text.isdigit():
        buckets = sh.get_active_buckets(month_key, force_refresh=True)
        idx = int(text) - 1
        if 0 <= idx < len(buckets):
            bucket = buckets[idx]
            bkt_status = sh.get_bucket_status(bucket["id"], month_key)
            name = bucket["name"]

            if bkt_status["allocated"] > 0:
                pct = sh.calc_pct(bkt_status["spent"], bkt_status["allocated"])
                info = (
                    f"{name}\n"
                    f"Mode: Budgeted\n"
                    f"Allocated: {sh.fmt_amount(bkt_status['allocated'])}\n"
                    f"Spent: {sh.fmt_amount(bkt_status['spent'])} ({pct}%)"
                )
            else:
                info = (
                    f"{name}\n"
                    f"Mode: Tracking-only\n"
                    f"Spent: {sh.fmt_amount(bkt_status['spent'])} tháng này"
                )

            from config import DAILY_BUCKET_ID
            is_daily = bucket["id"] == DAILY_BUCKET_ID
            if is_daily:
                cap = bucket.get("daily_cap")
                info += f"\nDaily cap: {sh.fmt_amount(cap) + '/ngày' if cap else 'chưa đặt'}"

            sh.set_state(state_key, {
                **state,
                "step": "zalo_manage_bucket_menu",
                "edit_bucket_id": bucket["id"],
                "edit_bucket_name": name,
            })
            menu = (
                f"{info}\n\nReply:\n"
                "1. Sửa budget amount\n"
                "2. Đổi tên\n"
                "3. Sub-categories\n"
                "4. Xóa category\n"
            )
            if is_daily:
                menu += "5. Daily cap (giới hạn mỗi ngày cho /today)\n"
            menu += "- /cancel để thoát"
            await messenger.send_text(menu, channel="zalo", recipient_id=chat_id)
            return
        else:
            await messenger.send_text(
                f"Số không hợp lệ (1-{len(buckets)}).",
                channel="zalo", recipient_id=chat_id,
            )
            return

    await messenger.send_text(
        'Reply "add" hoặc số thứ tự category.',
        channel="zalo", recipient_id=chat_id,
    )


async def _zalo_manage_handle_bucket_menu(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle per-bucket action menu."""
    bucket_id = state.get("edit_bucket_id", "")
    month_key = state.get("month_key", "")

    if text == "1":  # Edit amount
        bkt_status = sh.get_bucket_status(bucket_id, month_key)
        current = sh.fmt_amount(bkt_status["allocated"]) if bkt_status["allocated"] > 0 else "tracking"
        sh.set_state(state_key, {**state, "step": "zalo_manage_edit_amount"})
        await messenger.send_text(
            f"{state.get('edit_bucket_name', '?')} — hiện tại: {current}\n"
            "Nhập số tiền mới (0 = tracking-only):",
            channel="zalo", recipient_id=chat_id,
        )
    elif text == "2":  # Rename
        sh.set_state(state_key, {**state, "step": "zalo_manage_rename"})
        await messenger.send_text(
            f"Tên hiện tại: {state.get('edit_bucket_name', '?')}\nNhập tên mới:",
            channel="zalo", recipient_id=chat_id,
        )
    elif text == "3":  # Sub-categories
        await _zalo_manage_show_subs(chat_id, state, state_key)
    elif text == "4":  # Delete
        name = state.get("edit_bucket_name", "?")
        tx_count = sh.count_bucket_transactions(bucket_id, month_key)
        sh.set_state(state_key, {**state, "step": "zalo_manage_confirm_delete"})
        await messenger.send_text(
            f"Xóa {name}?\n"
            f"Bucket này có {tx_count} transactions.\n"
            f'Reply "yes" để xác nhận, hoặc bất kỳ để hủy.',
            channel="zalo", recipient_id=chat_id,
        )
    elif text == "5":  # Daily cap (daily_spending bucket only)
        from config import DAILY_BUCKET_ID
        if bucket_id != DAILY_BUCKET_ID:
            await messenger.send_text("Reply 1, 2, 3 hoặc 4.", channel="zalo", recipient_id=chat_id)
            return
        buckets = sh.get_active_buckets(month_key, force_refresh=True)
        bucket = next((b for b in buckets if b["id"] == bucket_id), None)
        cap = (bucket or {}).get("daily_cap")
        current = f"{sh.fmt_amount(cap)}/ngày" if cap else "chưa đặt"
        sh.set_state(state_key, {**state, "step": "zalo_manage_edit_daily_cap"})
        await messenger.send_text(
            f"{state.get('edit_bucket_name', '?')} — daily cap hiện tại: {current}\n"
            "Nhập cap mới cho MỖI NGÀY (vd 100k, 150000 — 0 để tắt):",
            channel="zalo", recipient_id=chat_id,
        )
    else:
        await messenger.send_text("Reply 1, 2, 3, 4 hoặc 5.", channel="zalo", recipient_id=chat_id)


async def _zalo_manage_show_subs(chat_id: str, state: dict, state_key: str):
    bucket_id = state.get("edit_bucket_id", "")
    name = state.get("edit_bucket_name") or sh.bucket_label(bucket_id)
    subs = sh.get_sub_categories(bucket_id)
    sh.set_state(state_key, {
        **state,
        "step": "zalo_manage_subs",
        "sub_options": [{"key": s["key"], "label": s["label"]} for s in subs],
    })
    if not subs:
        await _zalo_send(
            chat_id,
            f"{name} chưa có sub-category.\n"
            "Sub-category sẽ được tạo khi phân loại transaction với lựa chọn Other.\n\n"
            'Reply "back" để quay lại.',
        )
        return
    lines = [f"Sub-categories of {name}\n"]
    for i, sub in enumerate(subs, 1):
        lines.append(f"{i}. {sub['label']}")
    lines.append('\nReply số để sửa/xóa, hoặc "back" để quay lại.')
    await _zalo_send(chat_id, "\n".join(lines))


async def _zalo_manage_handle_subs(chat_id: str, text: str, state: dict, state_key: str):
    if text.lower() == "back":
        sh.set_state(state_key, {**state, "step": "zalo_manage_bucket_menu"})
        await _zalo_send(
            chat_id,
            f"{state.get('edit_bucket_name', '?')}\n\n"
            "Reply:\n"
            "1. Sửa budget amount\n"
            "2. Đổi tên\n"
            "3. Sub-categories\n"
            "4. Xóa category\n"
            "- /cancel để thoát",
        )
        return

    subs = state.get("sub_options") if isinstance(state.get("sub_options"), list) else []
    if not text.isdigit():
        await _zalo_send(chat_id, 'Reply số sub-category hoặc "back".')
        return
    idx = int(text) - 1
    if idx < 0 or idx >= len(subs):
        await _zalo_send(chat_id, f"Số không hợp lệ (1-{len(subs)}).")
        return
    sub = subs[idx]
    sh.set_state(state_key, {
        **state,
        "step": "zalo_manage_sub_menu",
        "edit_sub_key": sub["key"],
        "edit_sub_label": sub["label"],
    })
    await _zalo_send(
        chat_id,
        f"{sub['label']}\n"
        f"(sub of {state.get('edit_bucket_name', '?')})\n\n"
        "Reply:\n"
        "1. Đổi tên\n"
        "2. Xóa\n"
        '3. Back',
    )


async def _zalo_manage_handle_sub_menu(chat_id: str, text: str, state: dict, state_key: str):
    if text == "1":
        sh.set_state(state_key, {**state, "step": "zalo_manage_sub_rename"})
        await _zalo_send(chat_id, f"Tên hiện tại: {state.get('edit_sub_label', '?')}\nNhập tên mới:")
        return
    if text == "2":
        bucket_id = state.get("edit_bucket_id", "")
        sub_key = state.get("edit_sub_key", "")
        old_label = state.get("edit_sub_label", sub_key)
        if sh.soft_delete_sub_category(bucket_id, sub_key):
            await _zalo_send(chat_id, f"Đã xóa sub-category: {old_label}")
        else:
            await _zalo_send(chat_id, "Sub-category không tồn tại.")
        await _zalo_manage_show_subs(chat_id, state, state_key)
        return
    if text == "3":
        await _zalo_manage_show_subs(chat_id, state, state_key)
        return
    await _zalo_send(chat_id, "Reply 1, 2 hoặc 3.")


async def _zalo_manage_handle_sub_rename(chat_id: str, text: str, state: dict, state_key: str):
    new_label = text.strip()
    if not new_label:
        await _zalo_send(chat_id, "Tên sub-category không được trống.")
        return
    bucket_id = state.get("edit_bucket_id", "")
    sub_key = state.get("edit_sub_key", "")
    old_label = state.get("edit_sub_label", sub_key)
    if sh.update_sub_category(bucket_id, sub_key, new_label):
        await _zalo_send(chat_id, f"Đã đổi tên: {old_label} → {new_label}")
    else:
        await _zalo_send(chat_id, "Sub-category không tồn tại.")
    await _zalo_manage_show_subs(chat_id, state, state_key)


async def _zalo_manage_handle_edit_amount(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle budget amount edit."""
    amount = parse_budget_amount(text)
    if amount is None:
        await messenger.send_text("Số không hợp lệ. Thử lại (vd 3000000, 3tr, 500k hoặc 0).", channel="zalo", recipient_id=chat_id)
        return

    month_key = state.get("month_key", "")
    bucket_id = state.get("edit_bucket_id", "")
    name = state.get("edit_bucket_name", "?")

    sh.update_bucket(month_key, bucket_id, {"allocated": amount})
    label = sh.fmt_amount(amount) if amount > 0 else "tracking-only"
    await messenger.send_text(
        f"Đã update: {name} → {label}",
        channel="zalo", recipient_id=chat_id,
    )
    await _zalo_cmd_manage(chat_id, state_key)


async def _zalo_manage_handle_edit_daily_cap(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle daily-cap edit for the Daily Spending bucket (Zalo).

    0 = turn the cap off (/today switches to tracking mode, recap stops)."""
    amount = parse_budget_amount(text)
    if amount is None:
        await messenger.send_text(
            "Số không hợp lệ. Thử lại (vd 100k, 150000 hoặc 0 để tắt).",
            channel="zalo", recipient_id=chat_id,
        )
        return

    month_key = state.get("month_key", "")
    bucket_id = state.get("edit_bucket_id", "")
    name = state.get("edit_bucket_name", "?")

    sh.update_bucket(month_key, bucket_id, {"daily_cap": amount or None})
    if amount > 0:
        msg = f"Daily cap: {name} → {sh.fmt_amount(amount)}/ngày.\n/today sẽ so với cap này."
    else:
        msg = f"Đã tắt daily cap cho {name}. /today chỉ hiển thị tổng đã tiêu."
    await messenger.send_text(msg, channel="zalo", recipient_id=chat_id)
    await _zalo_cmd_manage(chat_id, state_key)


async def _zalo_manage_handle_rename(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle category rename."""
    new_name = text.strip()
    if not new_name:
        await messenger.send_text("Tên không được trống.", channel="zalo", recipient_id=chat_id)
        return

    month_key = state.get("month_key", "")
    bucket_id = state.get("edit_bucket_id", "")
    old_name = state.get("edit_bucket_name", "?")

    sh.update_bucket(month_key, bucket_id, {"name": new_name})
    await messenger.send_text(
        f"Đã đổi tên: {old_name} → {new_name}",
        channel="zalo", recipient_id=chat_id,
    )
    await _zalo_cmd_manage(chat_id, state_key)


async def _zalo_manage_handle_confirm_delete(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle delete confirmation."""
    if text.lower() in ("yes", "y", "có", "co"):
        month_key = state.get("month_key", "")
        bucket_id = state.get("edit_bucket_id", "")
        name = state.get("edit_bucket_name", "?")
        sh.soft_delete_bucket(month_key, bucket_id)
        await messenger.send_text(f"Đã xóa: {name}", channel="zalo", recipient_id=chat_id)
        await _zalo_cmd_manage(chat_id, state_key)
    else:
        await messenger.send_text("Đã hủy.", channel="zalo", recipient_id=chat_id)
        await _zalo_cmd_manage(chat_id, state_key)


async def _zalo_manage_handle_add_name(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle new category name input."""
    import unicodedata
    name = text.strip()
    if not name:
        await messenger.send_text("Tên không được trống.", channel="zalo", recipient_id=chat_id)
        return

    nid = unicodedata.normalize("NFD", name.lower())
    nid = re.sub(r"[\u0300-\u036f]", "", nid)
    nid = re.sub(r"[^\w\s]", "", nid)
    nid = re.sub(r"\s+", "_", nid.strip())
    nid = re.sub(r"[^a-z0-9_]", "", nid)
    if not nid:
        nid = "custom"

    month_key = state.get("month_key", "")
    existing = sh.get_active_buckets(month_key, force_refresh=True)
    if any(b["id"] == nid for b in existing):
        await messenger.send_text(
            f"Category {name} đã tồn tại! Nhập tên khác.",
            channel="zalo", recipient_id=chat_id,
        )
        return

    sh.set_state(state_key, {
        **state,
        "step": "zalo_manage_add_amount",
        "new_cat_name": name,
        "new_cat_id": nid,
    })
    await messenger.send_text(
        f"{name} — Nhập budget (số tiền):\n"
        "(0 = tracking-only, không đặt budget)",
        channel="zalo", recipient_id=chat_id,
    )


async def _zalo_manage_handle_add_amount(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle new category amount input. Invalid input is rejected —
    previously garbage silently became 0 (tracking-only)."""
    amount = parse_budget_amount(text)
    if amount is None:
        await messenger.send_text("Số không hợp lệ. Thử lại (vd 2000000, 2tr, 500k hoặc 0).", channel="zalo", recipient_id=chat_id)
        return

    month_key = state.get("month_key", "")
    name = state.get("new_cat_name", "")
    nid = state.get("new_cat_id", "")

    new_bucket = {"id": nid, "name": name, "allocated": amount, "daily_cap": None}
    sh.write_budget_row(month_key, new_bucket)
    sh.invalidate_buckets_cache()

    label = sh.fmt_amount(amount) if amount > 0 else "tracking-only"
    await messenger.send_text(
        f"Đã thêm: {name} — {label}",
        channel="zalo", recipient_id=chat_id,
    )
    await _zalo_cmd_manage(chat_id, state_key)


# ─── Zalo: /allocate ──────────────────────────────────────────


async def _zalo_cmd_allocate(chat_id: str, state_key: str):
    """Show budget summary with per-bucket edit options."""
    from datetime import datetime
    import pytz
    from config import TIMEZONE

    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key, force_refresh=True)

    if not buckets:
        async with sh.bootstrap_lock:
            buckets = sh.get_active_buckets(month_key, force_refresh=True)
            if not buckets:
                sh.bootstrap_buckets_from_previous_month(month_key)
                buckets = sh.get_active_buckets(month_key, force_refresh=True)
            if not buckets:
                sh.bootstrap_default_categories(month_key)
                buckets = sh.get_active_buckets(month_key, force_refresh=True)

    lines = [f"Budget — {month_key}\n"]
    total = 0
    for i, b in enumerate(buckets, 1):
        alloc = b.get("allocated", 0)
        if alloc > 0:
            lines.append(f"{i}. {b['name']}   {sh.fmt_amount(alloc)}")
            total += alloc
        else:
            lines.append(f"{i}. {b['name']}   tracking")
    lines.append(f"─────────────────────\nTotal: {sh.fmt_amount(total)}")
    lines.append("\nReply số để sửa budget category đó:")
    lines.append("- /cancel để thoát")

    sh.set_state(state_key, {"step": "zalo_allocate_menu", "month_key": month_key})
    await messenger.send_text("\n".join(lines), channel="zalo", recipient_id=chat_id)


async def _zalo_allocate_handle_menu(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle allocate menu: pick bucket by number to edit."""
    month_key = state.get("month_key", "")

    if not text.isdigit():
        await messenger.send_text("Reply số thứ tự category.", channel="zalo", recipient_id=chat_id)
        return

    buckets = sh.get_active_buckets(month_key, force_refresh=True)
    idx = int(text) - 1
    if idx < 0 or idx >= len(buckets):
        await messenger.send_text(
            f"Số không hợp lệ (1-{len(buckets)}).",
            channel="zalo", recipient_id=chat_id,
        )
        return

    bucket = buckets[idx]
    current = sh.fmt_amount(bucket.get("allocated", 0)) if bucket.get("allocated", 0) > 0 else "tracking"
    sh.set_state(state_key, {
        **state,
        "step": "zalo_allocate_edit_amount",
        "edit_bucket_id": bucket["id"],
        "edit_bucket_name": bucket["name"],
    })
    await messenger.send_text(
        f"{bucket['name']} — hiện tại: {current}\n"
        f"Nhập limit mới cho {month_key}:\n"
        "(0 = tracking-only)",
        channel="zalo", recipient_id=chat_id,
    )


async def _zalo_allocate_handle_edit_amount(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle budget amount edit from allocate flow."""
    amount = parse_budget_amount(text)
    if amount is None:
        await messenger.send_text("Số không hợp lệ. Thử lại (vd 3000000, 3tr, 500k hoặc 0).", channel="zalo", recipient_id=chat_id)
        return

    month_key = state.get("month_key", "")
    bucket_id = state.get("edit_bucket_id", "")
    name = state.get("edit_bucket_name", "?")

    # Find bucket and update
    buckets = sh.get_active_buckets(month_key)
    bucket = next((b for b in buckets if b["id"] == bucket_id), None)
    if not bucket:
        await messenger.send_text("Bucket không tồn tại.", channel="zalo", recipient_id=chat_id)
        sh.clear_state(state_key)
        return

    bucket["allocated"] = amount
    sh.write_budget_row(month_key, bucket)
    sh.invalidate_buckets_cache()

    label = sh.fmt_amount(amount) if amount > 0 else "tracking-only"
    await messenger.send_text(
        f"Đã update: {name} → {label}",
        channel="zalo", recipient_id=chat_id,
    )
    await _zalo_cmd_allocate(chat_id, state_key)


# ─── Zalo keyword management ─────────────────────────────────


async def _zalo_kw_show_list(chat_id: str, state_key: str):
    """Show keyword rules list with numbered menu options."""
    rules = sh.get_keyword_rules(force_refresh=True)

    if not rules:
        sh.set_state(state_key, {"step": "zalo_keywords"})
        await messenger.send_text(
            "🔑 Keyword Rules\n\n"
            "Chưa có rule nào.\n\n"
            "Khi giao dịch có description chứa keyword, "
            "bot sẽ tự động phân loại.\n\n"
            "VD: highland → Coffee, winmart → Food\n\n"
            "Reply:\n"
            "- \"add\" để thêm rule mới\n"
            "- /cancel để thoát",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    lines = ["🔑 Keyword Rules\n"]
    for i, r in enumerate(rules, 1):
        bucket_name = sh.bucket_label(r["bucket_id"])
        sub = f" · {r['sub_label']}" if r.get("sub_label") else ""
        lines.append(f"{i}. {r['keyword']} → {bucket_name}{sub}")

    lines.append("\nReply:")
    lines.append('- "add" để thêm rule mới')
    lines.append('- Số (VD: "3") để sửa/xóa rule đó')
    lines.append("- /cancel để thoát")

    sh.set_state(state_key, {"step": "zalo_keywords"})
    await messenger.send_text(
        "\n".join(lines),
        channel="zalo",
        recipient_id=chat_id,
    )


async def _zalo_kw_handle_menu(chat_id: str, text: str, state: dict, state_key: str):
    """Handle input from the keyword list menu."""
    if text.lower() == "add":
        sh.set_state(state_key, {**state, "step": "zalo_kw_add_keyword"})
        await messenger.send_text(
            "Nhập keyword (hoặc nhiều keyword cách nhau dấu phẩy):\n\n"
            "VD: highland\n"
            "VD: grab, gojek, baemin",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    if text.isdigit():
        rules = sh.get_keyword_rules(force_refresh=True)
        idx = int(text) - 1
        if 0 <= idx < len(rules):
            rule = rules[idx]
            bucket_name = sh.bucket_label(rule["bucket_id"])
            sh.set_state(state_key, {
                **state,
                "step": "zalo_kw_edit_menu",
                "editing_row": rule["row_num"],
                "editing_keyword": rule["keyword"],
                "editing_bucket": rule["bucket_id"],
            })
            await messenger.send_text(
                f"🔑 Rule: {rule['keyword']} → {bucket_name}\n\n"
                "Reply:\n"
                '1. Đổi keyword\n'
                '2. Đổi category\n'
                '3. Xóa rule\n'
                "- /cancel để thoát",
                channel="zalo",
                recipient_id=chat_id,
            )
            return
        else:
            await messenger.send_text(
                f"Số không hợp lệ (1-{len(rules)}).",
                channel="zalo",
                recipient_id=chat_id,
            )
            return

    await messenger.send_text(
        'Reply "add" hoặc số thứ tự rule.',
        channel="zalo",
        recipient_id=chat_id,
    )


async def _zalo_kw_handle_add_keyword(
    chat_id: str, text: str, state: dict, state_key: str
):
    """User typed keyword(s) for a new rule. Parse and ask for category."""
    tokens = [t.strip() for t in re.split(r"[,;]+", text)]
    keywords: list[str] = []
    for t in tokens:
        if not t:
            continue
        if len(t) > 60:
            await messenger.send_text(
                f"Keyword quá dài (>60 ký tự): {t}\nThử lại.",
                channel="zalo",
                recipient_id=chat_id,
            )
            return
        norm = sh._normalize_for_match(t)
        if norm and norm not in keywords:
            keywords.append(norm)

    if not keywords:
        await messenger.send_text(
            "Keyword không hợp lệ. Thử lại.",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    from datetime import datetime
    import pytz
    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key)

    if not buckets:
        await messenger.send_text(
            "Chưa có category nào. Tạo category bằng /manage trước.",
            channel="zalo",
            recipient_id=chat_id,
        )
        sh.set_state(state_key, {"step": "zalo_keywords"})
        return

    sh.set_state(state_key, {
        "step": "zalo_kw_add_pick_cat",
        "pending_keywords": keywords,
        "buckets": [{"id": b["id"], "name": b["name"]} for b in buckets],
    })

    preview = ", ".join(keywords)
    lines = [f"Keyword: {preview}\n\nChọn category:"]
    for i, b in enumerate(buckets, 1):
        lines.append(f"{i}. {b['name']}")

    await messenger.send_text(
        "\n".join(lines),
        channel="zalo",
        recipient_id=chat_id,
    )


async def _zalo_kw_handle_add_pick_cat(
    chat_id: str, text: str, state: dict, state_key: str
):
    """User picked a category number for the new keyword(s)."""
    buckets = state.get("buckets", [])
    keywords = state.get("pending_keywords", [])

    if not text.isdigit():
        await messenger.send_text(
            f"Reply bằng số (1-{len(buckets)}).",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    idx = int(text) - 1
    if idx < 0 or idx >= len(buckets):
        await messenger.send_text(
            f"Số không hợp lệ (1-{len(buckets)}).",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    bucket = buckets[idx]
    added, skipped = [], []
    for kw in keywords:
        if sh.add_keyword_rule(kw, bucket["id"], sub_label=""):
            added.append(kw)
        else:
            skipped.append(kw)

    parts = []
    if added:
        parts.append(f"✅ Đã thêm {len(added)} rule → {bucket['name']}:")
        for k in added:
            parts.append(f"  • {k}")
    if skipped:
        parts.append(f"⚠️ {len(skipped)} rule đã tồn tại:")
        for k in skipped:
            parts.append(f"  • {k}")

    await messenger.send_text(
        "\n".join(parts),
        channel="zalo",
        recipient_id=chat_id,
    )
    await _zalo_kw_show_list(chat_id, state_key)


async def _zalo_kw_handle_edit_menu(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle the per-rule edit menu (1=rename, 2=change cat, 3=delete)."""
    row_num = state.get("editing_row")

    if text == "1":  # Đổi keyword
        sh.set_state(state_key, {**state, "step": "zalo_kw_edit_keyword"})
        await messenger.send_text(
            f"Keyword hiện tại: {state.get('editing_keyword', '?')}\n\n"
            "Nhập keyword mới (1 keyword duy nhất):",
            channel="zalo",
            recipient_id=chat_id,
        )
    elif text == "2":  # Đổi category
        from datetime import datetime
        import pytz
        tz = pytz.timezone(TIMEZONE)
        month_key = sh.fmt_month(datetime.now(tz))
        buckets = sh.get_active_buckets(month_key)
        if not buckets:
            await messenger.send_text(
                "Chưa có category.",
                channel="zalo",
                recipient_id=chat_id,
            )
            return
        sh.set_state(state_key, {
            **state,
            "step": "zalo_kw_edit_cat",
            "buckets": [{"id": b["id"], "name": b["name"]} for b in buckets],
        })
        current = sh.bucket_label(state.get("editing_bucket", ""))
        lines = [f"Keyword: {state.get('editing_keyword', '?')}"]
        lines.append(f"Hiện tại: {current}\n")
        lines.append("Chọn category mới:")
        for i, b in enumerate(buckets, 1):
            lines.append(f"{i}. {b['name']}")
        await messenger.send_text(
            "\n".join(lines),
            channel="zalo",
            recipient_id=chat_id,
        )
    elif text == "3":  # Xóa
        sh.set_state(state_key, {**state, "step": "zalo_kw_confirm_delete"})
        keyword = state.get("editing_keyword", "?")
        bucket_name = sh.bucket_label(state.get("editing_bucket", ""))
        await messenger.send_text(
            f"⚠️ Xóa rule: {keyword} → {bucket_name}?\n\n"
            'Reply "yes" để xác nhận, hoặc bất kỳ để hủy.',
            channel="zalo",
            recipient_id=chat_id,
        )
    else:
        await messenger.send_text(
            "Reply 1, 2 hoặc 3.",
            channel="zalo",
            recipient_id=chat_id,
        )


async def _zalo_kw_handle_edit_keyword(
    chat_id: str, text: str, state: dict, state_key: str
):
    """User typed a new keyword for an existing rule."""
    row_num = state.get("editing_row")
    if not row_num:
        await messenger.send_text("Hết phiên. Gửi /keywords.", channel="zalo", recipient_id=chat_id)
        sh.clear_state(state_key)
        return

    if re.search(r"[,;]", text):
        await messenger.send_text(
            "Chỉ nhận 1 keyword khi sửa. Muốn thêm nhiều → xóa rule này rồi add mới.",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    if len(text) > 60:
        await messenger.send_text("Keyword quá dài (>60 ký tự).", channel="zalo", recipient_id=chat_id)
        return

    new_norm = sh._normalize_for_match(text)
    if not new_norm:
        await messenger.send_text("Keyword không hợp lệ.", channel="zalo", recipient_id=chat_id)
        return

    old_keyword = state.get("editing_keyword", "")
    if new_norm == old_keyword:
        await messenger.send_text("Keyword không đổi.", channel="zalo", recipient_id=chat_id)
        await _zalo_kw_show_list(chat_id, state_key)
        return

    ok = sh.update_keyword_rule(row_num, keyword=new_norm)
    if ok:
        bucket_name = sh.bucket_label(state.get("editing_bucket", ""))
        await messenger.send_text(
            f"✅ Đã đổi: {old_keyword} → {new_norm} (category: {bucket_name})",
            channel="zalo",
            recipient_id=chat_id,
        )
    else:
        await messenger.send_text("Lỗi khi cập nhật.", channel="zalo", recipient_id=chat_id)
    await _zalo_kw_show_list(chat_id, state_key)


async def _zalo_kw_handle_edit_cat(
    chat_id: str, text: str, state: dict, state_key: str
):
    """User picked a new category number for an existing rule."""
    buckets = state.get("buckets", [])
    row_num = state.get("editing_row")

    if not text.isdigit():
        await messenger.send_text(
            f"Reply bằng số (1-{len(buckets)}).",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    idx = int(text) - 1
    if idx < 0 or idx >= len(buckets):
        await messenger.send_text(
            f"Số không hợp lệ (1-{len(buckets)}).",
            channel="zalo",
            recipient_id=chat_id,
        )
        return

    new_bucket = buckets[idx]
    old_bucket_id = state.get("editing_bucket", "")
    keyword = state.get("editing_keyword", "?")

    if new_bucket["id"] == old_bucket_id:
        await messenger.send_text("Category không đổi.", channel="zalo", recipient_id=chat_id)
        await _zalo_kw_show_list(chat_id, state_key)
        return

    ok = sh.update_keyword_rule(row_num, bucket_id=new_bucket["id"])
    if ok:
        old_name = sh.bucket_label(old_bucket_id)
        await messenger.send_text(
            f"✅ Đã đổi category cho {keyword}:\n{old_name} → {new_bucket['name']}",
            channel="zalo",
            recipient_id=chat_id,
        )
    else:
        await messenger.send_text("Lỗi khi cập nhật.", channel="zalo", recipient_id=chat_id)
    await _zalo_kw_show_list(chat_id, state_key)


async def _zalo_kw_handle_confirm_delete(
    chat_id: str, text: str, state: dict, state_key: str
):
    """Handle delete confirmation (yes/no)."""
    row_num = state.get("editing_row")
    keyword = state.get("editing_keyword", "?")

    if text.lower() in ("yes", "y", "có", "co"):
        sh.soft_delete_keyword_rule(row_num)
        bucket_name = sh.bucket_label(state.get("editing_bucket", ""))
        await messenger.send_text(
            f"🗑️ Đã xóa: {keyword} → {bucket_name}",
            channel="zalo",
            recipient_id=chat_id,
        )
        await _zalo_kw_show_list(chat_id, state_key)
    else:
        await messenger.send_text("Đã hủy.", channel="zalo", recipient_id=chat_id)
        await _zalo_kw_show_list(chat_id, state_key)


# ─── Scheduled triggers (call via cron on VPS) ───────────────


async def run_weekly_summary():
    """Cron: Sunday 8 PM — send weekly spending summary to both channels."""
    from handlers.report import _scan_period, _render_category_lens
    data = _scan_period("w")
    msg = _render_category_lens(data)
    await tg.send_text(f"📅 *Weekly Summary*\n\n{msg}")
    # Zalo fan-out (best-effort)
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(
                f"📅 Weekly Summary\n\n{msg}",
                channel="zalo",
                recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[cron] Zalo weekly summary failed (non-fatal): {e}")


async def run_monthly_report():
    """Cron: last day of month — send monthly spending report to both channels."""
    from datetime import datetime
    import pytz
    import calendar

    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    # Only run on the actual last day of the month
    last_day = calendar.monthrange(now.year, now.month)[1]
    if now.day != last_day:
        return

    from handlers.report import _scan_period, _render_category_lens
    data = _scan_period("m")
    msg = _render_category_lens(data)
    await tg.send_text(f"📊 *Monthly Report*\n\n{msg}")
    # Zalo fan-out (best-effort)
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(
                f"📊 Monthly Report\n\n{msg}",
                channel="zalo",
                recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[cron] Zalo monthly report failed (non-fatal): {e}")


async def _monthly_allocation_with_zalo():
    """Cron wrapper: triggers Telegram allocation wizard + Zalo notification."""
    await start_monthly_allocation(from_cron=True)
    # Zalo: read-only heads-up (full wizard is Telegram-only)
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            from datetime import datetime
            import pytz
            tz = pytz.timezone(TIMEZONE)
            month_key = sh.fmt_month(datetime.now(tz))
            await messenger.send_text(
                f"💰 Tháng mới ({month_key}) — đã đến lúc set budget!\n\n"
                "Dùng /allocate trên Zalo để xem và chỉnh budget.\n"
                "⏰ Không set trong 1h → tự động giữ budget tháng trước.",
                channel="zalo",
                recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[cron] Zalo allocation prompt failed (non-fatal): {e}")


def _cron_authorized(secret: str, authorization: str | None = None) -> bool:
    """When CRON_SECRET is set, /trigger/* callers must present it.

    Prefer ``Authorization: Bearer <secret>``. A query string is copied into
    every access log and proxy the request passes through, and a cron secret
    is long-lived, so a URL is the wrong place to carry one. ``?secret=`` is
    still accepted so an existing crontab keeps working unchanged.

    Unset → legacy open behavior (warned at startup).
    """
    if not CRON_SECRET:
        return True
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() in ("bearer", "apikey"):
            value = value.strip()
            if value and hmac_mod.compare_digest(value, CRON_SECRET):
                return True
    return hmac_mod.compare_digest(secret or "", CRON_SECRET)


@app.post("/trigger/weekly")
async def trigger_weekly(secret: str = Query(default=""), authorization: str | None = Header(default=None)):
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    asyncio.create_task(run_weekly_summary())
    return {"ok": True}


@app.post("/trigger/monthly-report")
async def trigger_monthly_report(secret: str = Query(default=""), authorization: str | None = Header(default=None)):
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    asyncio.create_task(run_monthly_report())
    return {"ok": True}


@app.post("/trigger/monthly-allocation")
async def trigger_monthly_allocation(secret: str = Query(default=""), authorization: str | None = Header(default=None)):
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    asyncio.create_task(_monthly_allocation_with_zalo())
    return {"ok": True}


@app.post("/trigger/auto-alloc-fallback")
async def trigger_auto_alloc_fallback(secret: str = Query(default=""), authorization: str | None = Header(default=None)):
    """Cron fires this 1h after monthly-allocation prompt.
    If the current month still has no buckets, auto-copy previous month's budget."""
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    asyncio.create_task(_auto_alloc_fallback())
    return {"ok": True}


async def _auto_alloc_fallback():
    from datetime import datetime
    import pytz
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    month_key = sh.fmt_month(now)

    # Already set — nothing to do
    current = sh.get_active_buckets(month_key, force_refresh=True)
    if current:
        return

    prev_month = datetime(now.year if now.month > 1 else now.year - 1,
                          now.month - 1 if now.month > 1 else 12, 1, tzinfo=tz)
    prev_key = sh.fmt_month(prev_month)
    prev_buckets = sh.get_active_buckets(prev_key)

    zalo_msg = ""
    if not prev_buckets:
        # No previous budget — bootstrap defaults in tracking mode
        async with sh.bootstrap_lock:
            sh.bootstrap_default_categories(month_key)
        await tg.send_text(
            f"⏰ Hết 1h chờ set budget {month_key} — "
            f"không có budget tháng trước để copy nên đã tạo categories ở tracking mode.\n"
            f"Dùng /allocate để đặt budget bất cứ lúc nào."
        )
        zalo_msg = (
            f"⏰ Hết 1h chờ set budget {month_key} — "
            f"không có budget tháng trước nên đã tạo categories ở tracking mode.\n"
            f"Dùng /allocate để chỉnh."
        )
    else:
        for b in prev_buckets:
            sh.write_budget_row(month_key, b)
        sh.invalidate_buckets_cache()

        total = sum(b.get("allocated", 0) or 0 for b in prev_buckets)
        await tg.send_text(
            f"⏰ *Auto budget — {month_key}*\n\n"
            f"Hết 1h chờ phản hồi — đã tự động giữ nguyên budget tháng {prev_key} "
            f"(*{sh.fmt_amount(total)}*).\n\n"
            f"Muốn chỉnh? Dùng /allocate."
        )
        zalo_msg = (
            f"⏰ Tự động giữ budget tháng {prev_key} cho {month_key}.\n"
            f"Dùng /allocate để chỉnh."
        )

    # Also notify Zalo
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(
                zalo_msg,
                channel="zalo",
                recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[cron] Zalo auto-alloc fallback failed (non-fatal): {e}")

    sh.clear_state(CHAT_ID)


@app.post("/trigger/daily-recap")
async def trigger_daily_recap(secret: str = Query(default=""), authorization: str | None = Header(default=None)):
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    asyncio.create_task(send_daily_recap())
    asyncio.create_task(run_noti_inbox_maintenance())
    return {"ok": True}


@app.post("/trigger/noti-inbox-maintenance")
async def trigger_noti_inbox_maintenance(secret: str = Query(default=""), authorization: str | None = Header(default=None)):
    """Daily: delete Noti Inbox rows older than NOTI_INBOX_RETENTION_DAYS (they hold notification text).
    Scheduled on its own because /trigger/daily-recap is not scheduled anywhere (phase1.md, decision 5)."""
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    asyncio.create_task(run_noti_inbox_maintenance())
    return {"ok": True}


@app.post("/trigger/noti-reprocess")
async def trigger_noti_reprocess(
    secret: str = Query(default=""), authorization: str | None = Header(default=None),
    since: str = Query(default=""), dry_run: str = Query(default="1"), limit: str = Query(default=""),
    include_capture: str = Query(default="0"), include_unmarked: str = Query(default="0"),
    after_row: str = Query(default=""),
):
    """Run Noti Inbox rows through the pipeline again, INSIDE this process (scripts/noti_reprocess.py calls this).

    The pipeline's write ordering is per process, so it must not run in a second one next to the live bot.
    DRY RUN BY DEFAULT: only dry_run=0 or dry_run=false processes, and a real run is refused (409 capture_mode) while
    NOTI_MODE is not process. limit is clamped to 1..100 (default 20); since is an ISO date or datetime (Vietnam
    time when naive); (since, after_row) is the cursor a call answers with (next_since, next_after_row): a row is
    selected only strictly after it. include_capture / include_unmarked (only 1 or true) add the captured rows stored
    in capture mode / the Phase 0 samples with no note. Answers counts only: 200 with them, 409 when a run is already
    going or the bot is not in process mode, 503 with the exception class name when the inbox cannot be read, 422
    for a bad since / limit / after_row (checked after the secret, so a caller without it learns nothing about the
    route).
    """
    if not _cron_authorized(secret, authorization):
        return JSONResponse({"error": True, "message": "invalid cron secret"}, status_code=403)
    try:
        since_at = noti_reprocess.parse_since(since)
    except ValueError:
        return JSONResponse({"error": "invalid since"}, status_code=422)
    try:
        batch_size = int(limit) if limit.strip() else noti_reprocess.DEFAULT_LIMIT
    except ValueError:
        return JSONResponse({"error": "invalid limit"}, status_code=422)
    try:
        cursor_row = int(after_row) if after_row.strip() else 0
    except ValueError:
        return JSONResponse({"error": "invalid after_row"}, status_code=422)
    result = await noti_reprocess.run_reprocess(
        since=since_at,
        dry_run=dry_run.strip().lower() not in ("0", "false"),
        limit=max(1, min(batch_size, noti_reprocess.MAX_LIMIT)),
        include_capture=include_capture.strip().lower() in ("1", "true"),
        include_unmarked=include_unmarked.strip().lower() in ("1", "true"),
        after_row=max(0, cursor_row),
    )
    if result.get("busy"):
        return JSONResponse({"error": "busy"}, status_code=409)
    if result.get("refused"):
        return JSONResponse({"error": result["refused"]}, status_code=409)
    if "error" in result:
        return JSONResponse({"error": result["error"]}, status_code=503)
    return result



# ─── Health check ─────────────────────────────────────────────
@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/")
async def health():
    return {"status": "ok", "bot": "Financial Tracking Bot"}


# ─── Main dispatcher ──────────────────────────────────────────
async def _process(body: dict):
    try:
        # --- Telegram update ---
        if "update_id" in body:
            if "callback_query" in body:
                await _handle_callback(body["callback_query"])
            elif "message" in body:
                await _handle_message(body["message"])
        # --- SePay webhook ---
        else:
            await handle_sepay_webhook(body)
    except Exception as e:
        import traceback
        print("ERROR:", traceback.format_exc())
        # The exception text carries spreadsheet ids, endpoints and response
        # bodies, and its backticks break the Markdown parse. The log has it.
        await tg.send_text("⚠️ Bot gặp lỗi khi xử lý cập nhật này — chi tiết đã ghi vào log.")


# Valid Telegram callback prefixes & their minimum part counts. Anything
# else (malformed / forged callback_data) is dropped before dispatch.
_CALLBACK_MIN_PARTS = {
    "p": 2, "s": 2, "al": 2, "recat": 2, "mg": 2, "kw": 2,
    "cb": 2, "acc": 2, "asg": 2, "rpt": 2, "lang": 2, "lr": 2,
    "xu": 2,    # xu_<row> — undo "Chuyển tiền giữa các tài khoản"
    "ctx": 3,   # ctx_<action>_<row|offset>
}


def _validate_callback(cb: dict) -> tuple[str, list[str], int] | None:
    """Validate callback_query shape → (prefix, parts, message_id) or None."""
    data = cb.get("data") or ""
    message = cb.get("message")
    if not data or not isinstance(message, dict) or "message_id" not in message:
        return None
    parts = data.split("_")
    prefix = parts[0]
    if prefix not in _CALLBACK_MIN_PARTS or len(parts) < _CALLBACK_MIN_PARTS[prefix]:
        return None
    return prefix, parts, message["message_id"]


async def _handle_callback(cb: dict):
    callback_id = cb.get("id")
    if not callback_id:
        print("[callback] rejected: missing callback id")
        return
    # Only the configured owner may drive the bot — /webhook has no Telegram
    # auth unless TELEGRAM_WEBHOOK_SECRET is set, so this check is the last
    # line. It runs before the ack so a forged callback costs no outbound call.
    cb_chat = cb.get("message", {}).get("chat", {}).get("id")
    if str(cb_chat) != str(CHAT_ID):
        print(f"[callback] rejected: chat_id={cb_chat} != CHAT_ID")
        return

    await tg.answer_callback(callback_id)

    validated = _validate_callback(cb)
    if validated is None:
        print(f"[callback] rejected: invalid shape, data={cb.get('data')!r}")
        return
    prefix, parts, message_id = validated

    if prefix == "p":
        await handle_parent_selected(parts, message_id)
    elif prefix == "s":
        await handle_sub_selected(parts, message_id)
    elif prefix == "al":
        await handle_alloc_callback(parts, message_id)
    elif prefix == "recat":
        await handle_recategorize(parts, message_id)
    elif prefix == "mg":
        await handle_manage_callback(parts, message_id)
    elif prefix == "kw":
        await handle_keywords_callback(parts, message_id)
    elif prefix == "cb":
        await handle_cashback_callback(parts, message_id)
    elif prefix == "acc":
        await handle_accounts_callback(parts, message_id)
    elif prefix == "asg":
        await handle_assign_callback(parts, message_id)
    elif prefix == "rpt":
        await handle_report_callback(parts, message_id)
    elif prefix == "lang":
        await handle_lang_callback(parts, message_id)
    elif prefix == "lr":
        await handle_learn_rule(parts, message_id)
    elif prefix == "ctx":
        await handle_cancel_tx_callback(parts, message_id)
    elif prefix == "xu":
        await handle_transfer_undo(parts, message_id)


async def _handle_message(message: dict):
    # Only the configured owner may drive the bot (see _handle_callback note).
    msg_chat = message.get("chat", {}).get("id")
    if str(msg_chat) != str(CHAT_ID):
        print(f"[message] rejected: chat_id={msg_chat} != CHAT_ID")
        return

    if message.get("from", {}).get("is_bot"):
        return                                  # ignore bot echoes

    text  = (message.get("text") or "").strip()
    state = sh.get_state(CHAT_ID) or {}

    # Commands take priority — clear any pending multi-step state so the user
    # doesn't get stuck (e.g. typing /report while in await_manage_amount).
    # The pending_tx_queue survives the clear so queued transactions aren't lost.
    if text.startswith("/"):
        pending = state.get("pending_tx_queue") or []
        sh.clear_state(CHAT_ID)
        if pending:
            preserved = sh.get_state(CHAT_ID) or {}
            sh.set_state(CHAT_ID, {**preserved, "pending_tx_queue": pending})
        await _handle_command(text)
        return

    # Multi-step state machine
    step = state.get("step")
    if step == "await_freetext":
        await handle_freetext_sub(text, state)
    elif step == "await_alloc_amount":
        await handle_alloc_amount_input(text, state)
    elif step == "await_edit_bucket_amount":
        await handle_edit_bucket_amount(text, state)
    elif step == "await_new_bucket_name":
        await handle_new_bucket_name(text, state)
    elif step == "await_new_bucket_amount":
        await handle_new_bucket_amount(text, state)
    elif step == "await_daily_excuse":
        await handle_daily_excuse(text, state)
    elif step == "await_manage_amount":
        await handle_manage_amount(text, state)
    elif step == "await_manage_daily_cap":
        await handle_manage_daily_cap(text, state)
    elif step == "await_manage_rename":
        await handle_manage_rename(text, state)
    elif step == "await_sub_rename":
        await handle_sub_rename(text, state)
    elif step == "await_add_cat_name":
        await handle_add_cat_name(text, state)
    elif step == "await_add_cat_amount":
        await handle_add_cat_amount(text, state)
    elif step == "await_inline_new_cat_name":
        await handle_inline_new_cat_name(text, state)
    elif step == "await_keyword_input":
        await handle_keyword_input(text, state)
    elif step == "await_edit_keyword":
        await handle_edit_keyword_input(text, state)
    elif step == "cb_cfg":
        await handle_cashback_config_input(text, state)
    elif step == "cb_mcc":
        await handle_cashback_mcc_input(text, state)
    elif step == "cb_addr":
        await handle_cashback_add_input(text, state)
    elif step == "cb_cycle":
        await handle_cashback_cycle_input(text, state)
    elif step == "cb_redit":
        await handle_cashback_rule_edit_input(text, state)
    elif step and step.startswith("cb_setup_"):
        await handle_cashback_setup_input(text, state)
    elif step == "await_new_account_name":
        await handle_new_account_name(text, state)
    elif step == "await_new_account_balance":
        # Legacy: kept so wizards started before the simplification can finish.
        await handle_new_account_balance(text, state)
    elif step == "await_credit_limit":
        await handle_credit_limit(text, state)
    elif step == "await_credit_outstanding":
        await handle_credit_outstanding(text, state)
    elif step == "await_credit_statement":
        await handle_credit_statement(text, state)
    elif step == "await_credit_due":
        await handle_credit_due(text, state)
    else:
        await _tg_cmd_help()


# ─── Commands shared by Telegram and Zalo ─────────────────────
# One implementation per command; the channel only decides where the reply
# goes. Markdown is written once — messenger.send_text renders it on Telegram
# and strips it for Zalo.


async def _cmd_transfer(text: str, *, channel: str = "telegram",
                        chat_id: str | None = None):
    """/transfer <amount> <from> <to>"""
    async def reply(msg: str) -> None:
        await messenger.send_text(msg, channel=channel, recipient_id=chat_id)

    parts = text.strip().split()
    if len(parts) < 4:
        await reply("Usage: `/transfer <amount> <from> <to>`\n"
                    "Vd: `/transfer 1000000 bank_main cake_main`")
        return
    amount = parse_money(parts[1])
    if amount is None or amount <= 0:
        await reply("⚠️ Số tiền không hợp lệ.")
        return
    from_id, to_id = parts[2].strip(), parts[3].strip()
    if from_id == to_id:
        await reply("⚠️ from và to phải khác account.")
        return

    from_acc = sh.find_account_by_id(from_id)
    to_acc = sh.find_account_by_id(to_id)
    if not from_acc:
        await reply(f"⚠️ Account `{from_id}` không tồn tại. Gửi /accounts để xem list.")
        return
    if not to_acc:
        await reply(f"⚠️ Account `{to_id}` không tồn tại.")
        return
    if from_acc["currency"] != to_acc["currency"]:
        await reply(f"⚠️ Currency mismatch: {from_acc['currency']} → {to_acc['currency']}.")
        return

    iso, month_key, ts = _now_for_tx()
    _, status = sh.append_transfer(
        from_account_id=from_id, to_account_id=to_id,
        amount=amount, currency=from_acc["currency"],
        description=f"transfer {from_id} → {to_id}",
        tx_date=iso, ref_code=f"TRANSFER_{from_id}_{to_id}_{ts}",
        month_key=month_key,
    )
    if status != "ok":
        await reply(f"⚠️ {status}")
        return

    sh.invalidate_accounts_cache()
    from_after = sh.find_account_by_id(from_id)
    to_after = sh.find_account_by_id(to_id)
    cur = from_acc["currency"]
    await reply(
        f"✅ *Transfer ghi nhận*\n"
        f"{from_acc['name']} → {to_acc['name']}\n"
        f"Số tiền: *{sh.fmt_amount(amount, cur)}*\n\n"
        f"Số dư mới:\n"
        f"{from_acc['name']}: {sh.fmt_amount(from_after['running_balance'], cur)}\n"
        f"{to_acc['name']}: {sh.fmt_amount(to_after['running_balance'], cur)}"
    )


async def _cmd_cc_pay(text: str, *, channel: str = "telegram",
                      chat_id: str | None = None):
    """/cc pay <amount> <cc_id> — or /cc pay <amount> <bank_id> <cc_id>"""
    async def reply(msg: str) -> None:
        await messenger.send_text(msg, channel=channel, recipient_id=chat_id)

    parts = text.strip().split()
    if len(parts) not in (4, 5) or parts[1].lower() != "pay":
        await reply(
            "Usage:\n"
            "`/cc pay <amount> <cc_id>` — trả từ nguồn ngoài\n"
            "`/cc pay <amount> <bank_id> <cc_id>` — trả từ bank account đã onboard"
        )
        return
    amount = parse_money(parts[2])
    if amount is None or amount <= 0:
        await reply("⚠️ Số tiền không hợp lệ.")
        return

    iso, month_key, ts = _now_for_tx()
    if len(parts) == 4:
        cc_id = parts[3].strip()
        cc_acc = sh.find_account_by_id(cc_id)
        if not cc_acc:
            await reply(f"⚠️ CC `{cc_id}` không tồn tại.")
            return
        if cc_acc["type"] != "credit":
            await reply(f"⚠️ `{cc_id}` không phải credit card (type={cc_acc['type']}).")
            return

        _, status = sh.append_cc_payment_external(
            cc_account_id=cc_id, amount=amount, currency=cc_acc["currency"],
            description=f"cc payment external → {cc_id}",
            tx_date=iso, ref_code=f"CCPAYEXT_{cc_id}_{ts}",
            month_key=month_key,
        )
        if status != "ok":
            await reply(f"⚠️ {status}")
            return
        sh.invalidate_accounts_cache()
        cc_after = sh.find_account_by_id(cc_id)
        cur = cc_acc["currency"]
        await reply(
            f"✅ *CC payment ghi nhận (external)*\n"
            f"→ {cc_acc['name']}\n"
            f"Số tiền: *{sh.fmt_amount(amount, cur)}*\n\n"
            f"{cc_acc['name']} dư nợ: {sh.fmt_amount(cc_after['outstanding_balance'], cur)}"
        )
        return

    bank_id, cc_id = parts[3].strip(), parts[4].strip()
    bank_acc = sh.find_account_by_id(bank_id)
    cc_acc = sh.find_account_by_id(cc_id)
    if not bank_acc:
        await reply(f"⚠️ Bank `{bank_id}` không tồn tại.")
        return
    if not cc_acc:
        await reply(f"⚠️ CC `{cc_id}` không tồn tại.")
        return
    if cc_acc["type"] != "credit":
        await reply(f"⚠️ `{cc_id}` không phải credit card (type={cc_acc['type']}).")
        return

    _, status = sh.append_cc_payment(
        bank_account_id=bank_id, cc_account_id=cc_id,
        amount=amount, currency=bank_acc["currency"],
        description=f"cc payment {bank_id} → {cc_id}",
        tx_date=iso, ref_code=f"CCPAY_{bank_id}_{cc_id}_{ts}",
        month_key=month_key,
    )
    if status != "ok":
        await reply(f"⚠️ {status}")
        return

    sh.invalidate_accounts_cache()
    bank_after = sh.find_account_by_id(bank_id)
    cc_after = sh.find_account_by_id(cc_id)
    cur = bank_acc["currency"]
    await reply(
        f"✅ *CC payment ghi nhận*\n"
        f"{bank_acc['name']} → {cc_acc['name']}\n"
        f"Số tiền: *{sh.fmt_amount(amount, cur)}*\n\n"
        f"{bank_acc['name']}: {sh.fmt_amount(bank_after['running_balance'], cur)}\n"
        f"{cc_acc['name']} dư nợ: {sh.fmt_amount(cc_after['outstanding_balance'], cur)}"
    )


async def _tg_cmd_recat(text: str):
    """Telegram /recat — re-categorize a transaction.

    /recat            → show the 8 most recent outgoing tx as tap-to-fix buttons
    /recat <row_num>  → target a sheet row directly (power-user mode)
    """
    parts = text.strip().split()

    if len(parts) >= 2 and parts[1].isdigit():
        await _tg_recat_by_row(int(parts[1]))
        return

    # No args: show recent transactions for picking
    recent = sh.get_recent_transactions(limit=8)
    if not recent:
        await tg.send_text("📭 Không có giao dịch nào trong tháng này.")
        return

    msg = "↩️ *Re-categorize*\n\nChọn giao dịch muốn sửa phân loại:\n\n"
    buttons = []
    for tx in recent:
        desc = tx["description"][:25] + "…" if len(tx["description"]) > 25 else tx["description"]
        amount_str = sh.fmt_amount(tx["amount"], tx["currency"])
        status = f"→ {tx['bucket_name']}" if tx["bucket_name"] else "⚠️ chưa phân loại"
        msg += f"  -{amount_str} `{md_safe(desc)}` {status}\n"

        btn_label = f"↩️ -{amount_str} {desc}"
        if len(btn_label) > 55:
            btn_label = btn_label[:52] + "…"
        buttons.append([{"text": btn_label, "callback_data": f"recat_{tx['row_num']}"}])

    await tg.send_with_buttons(msg, buttons)


async def _tg_recat_by_row(row_num: int):
    """Re-categorize a specific transaction by sheet row number."""
    from datetime import datetime
    import pytz

    if row_num < 2:
        await tg.send_text(f"⚠️ Không tìm thấy transaction row {row_num}.")
        return
    row = sh.get_transaction_row(row_num)
    if not row:
        await tg.send_text(f"⚠️ Không tìm thấy transaction row {row_num}.")
        return

    tx_direction = "in" if (row[6] if len(row) > 6 else "") == "Tiền vào" else "out"
    if tx_direction == "in":
        await tg.send_text("ℹ️ Income hiện không cần category. Không recat.")
        return

    # Transfers & cc payments have their own 2-leg ledger — recategorizing
    # one as a bucket expense would corrupt account balances.
    ledger_type = (row[17] if len(row) > 17 else "").strip().lower()
    if ledger_type in ("transfer", "cc_payment"):
        await tg.send_text("ℹ️ Giao dịch chuyển khoản / trả thẻ có ledger riêng — không recat.")
        return

    # A cancelled row is out of the books; recategorizing it would clear
    # Confirmed and walk the user through a flow that changes nothing.
    if sh.is_cancelled(row):
        await tg.send_text("ℹ️ Giao dịch này đã huỷ — gõ `/cancel_tx` để khôi phục trước khi sửa phân loại.")
        return

    amount = sh._parse_amount(row[7]) if len(row) > 7 else 0
    description = row[5] if len(row) > 5 else ""
    currency = sh.row_currency(row)

    row_month = row[14] if len(row) > 14 else ""
    tz = pytz.timezone(TIMEZONE)
    month_key = row_month or sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key)
    if not buckets:
        await tg.send_text(f"⚠️ Không có category active cho tháng {month_key}. Dùng /manage trước.")
        return

    sh.reset_transaction_row(row_num)
    # Mirror handle_recategorize: void cashback now, recompute after finalize.
    try:
        sh.void_cashback_for_tx(row_num)
    except Exception as e:
        print(f"[cashback] void on /recat failed row={row_num}: {e}")

    prev_pending = (sh.get_state(CHAT_ID) or {}).get("pending_tx_queue") or []
    sh.set_state(CHAT_ID, {
        "step": "await_parent", "row_num": row_num,
        "amount": amount, "currency": currency, "description": description,
        # Historical tx keep their own month: summaries + bucket status must
        # use the tx's month, not "now" (cross-month recat fix).
        "month_key": month_key,
        "tx_date": row[1] if len(row) > 1 else "",
        "cashback_recompute_after_finalize": True,
        "pending_tx_queue": prev_pending,
    })

    buttons = tg.build_bucket_buttons(buckets, f"p_{row_num}", include_new=True,
                                      include_transfer=True)
    await tg.send_with_buttons(
        f"↩️ *Re-categorize: -{sh.fmt_amount(amount, currency)}*\n"
        f"`{md_safe(description)}`\n\nKhoản này thuộc mục nào?",
        buttons,
    )


# ── /cancel_tx — cancel a past transaction ────────────────────────────────
# Grab reverses a fare, a merchant double-charges, a booking falls through:
# the bank only ever emails ADDITIONS, so without this the books can only grow
# and the card's per-MCC cashback cap fills with money that was never spent.


def _ctx_when(raw: str) -> str:
    """Sheet timestamp → short 'dd/mm HH:MM' for a picker line."""
    dt = sh._parse_local_datetime(raw)
    return dt.strftime("%d/%m %H:%M") if dt else "—"


def _ctx_line(tx: dict) -> str:
    desc = tx["description"][:28] + "…" if len(tx["description"]) > 28 else tx["description"]
    amount = sh.fmt_amount(tx["amount"], tx["currency"])
    mark = "🚫 " if tx.get("is_cancelled") else ""
    return f"{mark}{_ctx_when(tx['date'])} · -{amount} · {desc}"


async def _tg_cancel_tx_page(offset: int = 0, message_id: int | None = None):
    """Render one page of the picker (edit in place when paging)."""
    size = ctx.PAGE_SIZE if offset == 0 else ctx.MORE_PAGE_SIZE
    txs = ctx.page(offset=offset, limit=size)
    if not txs:
        msg = (f"📭 Không có giao dịch nào trong {ctx.MAX_AGE_DAYS} ngày qua."
               if offset == 0 else "📭 Hết giao dịch trong 30 ngày.")
        if message_id:
            await tg.edit_message(message_id, msg, inline_keyboard=[])
        else:
            await tg.send_text(msg)
        return

    msg = ("🚫 *Huỷ giao dịch*\n\n"
           "Chọn giao dịch cần huỷ — hạn mức và cashback sẽ được hoàn lại:\n\n")
    buttons = []
    for tx in txs:
        line = _ctx_line(tx)
        msg += f"  {md_safe(line)}\n"
        label = line if len(line) <= 55 else line[:52] + "…"
        buttons.append([{"text": label, "callback_data": f"ctx_pick_{tx['row_num']}"}])

    nav = []
    if offset > 0:
        prev = max(0, offset - ctx.MORE_PAGE_SIZE)
        nav.append({"text": "⬆️ Mới hơn", "callback_data": f"ctx_more_{prev}"})
    if ctx.has_more(offset + len(txs)):
        nav.append({"text": f"⬇️ {ctx.MORE_PAGE_SIZE} giao dịch cũ hơn",
                    "callback_data": f"ctx_more_{offset + len(txs)}"})
    if nav:
        buttons.append(nav)

    if message_id:
        await tg.edit_message(message_id, msg, inline_keyboard=buttons)
    else:
        await tg.send_with_buttons(msg, buttons)


def _ctx_cashback_warning(result: dict) -> str:
    """Say so when the cashback rebuild did not commit.

    The credit line is already back at that point, so the operation is not
    rolled back — but the old cashback lines are still holding the per-MCC cap
    down, which is the very thing cancelling was meant to release. Silence here
    would leave the user believing it was fixed.
    """
    warns = []
    if result.get("ledger_reapplied") is False:
        warns.append("⚠️ Hạn mức CHƯA ghi lại được (Sheets lỗi) — số dư thẻ đang "
                     "thiếu khoản này. Chạy /recat rồi phân loại lại để ghi lại.")
    if result.get("cashback_recomputed") is False:
        warns.append("⚠️ Cashback CHƯA tính lại được (Sheets lỗi). Chạy "
                     "/cashback recompute để trả cap cho các giao dịch sau.")
    return ("\n\n" + "\n".join(warns)) if warns else ""


_CTX_REFUSALS = {
    "not_found":     "⚠️ Không tìm thấy giao dịch này.",
    "two_leg":       "⚠️ Chuyển khoản / trả thẻ có ledger 2 vế — không huỷ ở đây. "
                     "Ghi một giao dịch ngược lại thay vì huỷ.",
    "too_old":       f"⚠️ Giao dịch quá {ctx.MAX_AGE_DAYS} ngày — kỳ sao kê đó "
                     "nhiều khả năng đã chốt, huỷ bây giờ sẽ ghi đè kỳ bạn đã đối soát.",
    "income":        "⚠️ Đây là giao dịch tiền vào — huỷ ở đây sẽ TRỪ tiền chứ không hoàn. "
                     "Ghi một giao dịch ngược lại thay vì huỷ.",
    "bad_date":      "⚠️ Ngày giao dịch không đọc được — sửa cột Date trong sheet trước.",
    "not_cancelled": "⚠️ Giao dịch này đang bình thường, không có gì để khôi phục.",
}


async def _tg_cancel_tx_confirm(row_num: int, message_id: int | None = None):
    """Show what cancelling this row will give back, then ask."""
    row, reason = ctx.check(row_num)

    if reason == "already":
        info = ctx.describe(row)
        msg = (f"🚫 *Giao dịch đã huỷ*\n\n"
               f"{_ctx_when(info['date'])} · -{sh.fmt_amount(info['amount'], info['currency'])}\n"
               f"`{md_safe(info['description'])}`\n\n")
        # restore() enforces the same guards as cancel, so don't offer a button
        # that can only ever answer with a refusal (a row cancelled on day 29
        # and looked at on day 31 is past the window).
        blocked = ctx._blocking_reason(row)
        if blocked:
            msg += _CTX_REFUSALS.get(blocked, "Không khôi phục được.")
            buttons = [[{"text": "← Quay lại", "callback_data": "ctx_more_0"}]]
        else:
            msg += "Khôi phục lại giao dịch này?"
            buttons = [[{"text": "♻️ Khôi phục", "callback_data": f"ctx_undo_{row_num}"},
                        {"text": "← Quay lại",   "callback_data": "ctx_more_0"}]]
    elif reason:
        msg, buttons = _CTX_REFUSALS.get(reason, f"⚠️ Không huỷ được ({reason})."), []
    else:
        info = ctx.describe(row)
        cb_amount = sh.cashback_total_for_tx(row_num)
        msg = (f"🚫 *Huỷ giao dịch?*\n\n"
               f"{_ctx_when(info['date'])} · *-{sh.fmt_amount(info['amount'], info['currency'])}*\n"
               f"`{md_safe(info['description'])}`\n\n"
               f"Sẽ hoàn lại:\n"
               f"  • Hạn mức {sh.fmt_amount(info['amount'], info['currency'])}")
        if info["account_id"]:
            msg += f" cho `{md_safe(info['account_id'])}`"
        msg += "\n"
        if cb_amount > 0:
            msg += (f"  • Thu hồi {sh.fmt_amount(cb_amount)} cashback "
                    f"→ trả cap lại cho các giao dịch sau\n")
        buttons = [[{"text": "🚫 Huỷ giao dịch", "callback_data": f"ctx_do_{row_num}"},
                    {"text": "← Thôi",          "callback_data": "ctx_more_0"}]]

    if message_id:
        await tg.edit_message(message_id, msg, inline_keyboard=buttons)
    elif buttons:
        await tg.send_with_buttons(msg, buttons)
    else:
        await tg.send_text(msg)


async def _tg_cmd_cancel_tx(text: str):
    """/cancel_tx → picker of the 3 most recent; /cancel_tx <row> → straight to confirm."""
    parts = text.strip().split()
    if len(parts) >= 2 and parts[1].isdigit():
        await _tg_cancel_tx_confirm(int(parts[1]))
        return
    await _tg_cancel_tx_page(0)


async def handle_cancel_tx_callback(parts: list, message_id: int):
    """ctx_pick_<row> | ctx_more_<offset> | ctx_do_<row> | ctx_undo_<row>"""
    action, arg = parts[1], parts[2]
    if not arg.isdigit():
        return
    n = int(arg)

    if action == "more":
        await _tg_cancel_tx_page(n, message_id)
    elif action == "pick":
        await _tg_cancel_tx_confirm(n, message_id)
    elif action == "do":
        result = ctx.cancel(n)
        if not result.get("ok"):
            await tg.edit_message(
                message_id,
                _CTX_REFUSALS.get(result.get("reason"), "⚠️ Không huỷ được."),
                inline_keyboard=[])
            return
        msg = (f"✅ *Đã huỷ giao dịch*\n\n"
               f"-{sh.fmt_amount(result['amount'], result['currency'])} · "
               f"`{md_safe(result['description'])}`\n\n"
               f"Đã hoàn hạn mức.")
        if result.get("cashback_reclaimed", 0) > 0:
            msg += f" Thu hồi {sh.fmt_amount(result['cashback_reclaimed'])} cashback"
            msg += ("." if result.get("cashback_recomputed") is False
                    else " và tính lại cả kỳ.")
        msg += _ctx_cashback_warning(result)
        msg += "\n\n_Gõ_ `/cancel_tx` _rồi chọn lại giao dịch này nếu muốn khôi phục._"
        await tg.edit_message(message_id, msg, inline_keyboard=[])
    elif action == "undo":
        result = ctx.restore(n)
        if not result.get("ok"):
            await tg.edit_message(
                message_id,
                _CTX_REFUSALS.get(result.get("reason"), "⚠️ Không khôi phục được."),
                inline_keyboard=[])
            return
        msg = (f"♻️ *Đã khôi phục*\n\n"
               f"-{sh.fmt_amount(result['amount'], result['currency'])} · "
               f"`{md_safe(result['description'])}`")
        if result.get("cashback_reclaimed", 0) > 0:
            msg += f"\n\nCashback tính lại: {sh.fmt_amount(result['cashback_reclaimed'])}."
        msg += _ctx_cashback_warning(result)
        await tg.edit_message(message_id, msg, inline_keyboard=[])


async def _handle_command(text: str):
    cmd = text.split()[0].lower()
    if   cmd == "/cancel":    await _tg_cmd_cancel()
    elif cmd == "/today":     await send_today_status()
    elif cmd == "/report":    await cmd_report(text)
    elif cmd == "/accounts":  await cmd_accounts(text)
    elif cmd == "/manage":    await start_manage()
    elif cmd == "/keywords":  await start_keywords()
    elif cmd == "/cashback":  await start_cashback(text)
    elif cmd == "/allocate":  await start_monthly_allocation()
    elif cmd == "/transfer":  await _cmd_transfer(text)
    elif cmd == "/cc":        await _cmd_cc_pay(text)
    elif cmd == "/recat":     await _tg_cmd_recat(text)
    elif cmd == "/cancel_tx": await _tg_cmd_cancel_tx(text)
    elif cmd == "/pending":   await _tg_cmd_pending()
    elif cmd == "/lang":      await cmd_lang()
    elif cmd in ("/help", "/start"):
        await _tg_cmd_help()
    else:
        from i18n.core import t
        await tg.send_text(t("unknown_command"))


async def _tg_cmd_cancel():
    """/cancel — state was already cleared by _handle_message (queue preserved).
    Just tell the user, and remind them about queued transactions if any."""
    state = sh.get_state(CHAT_ID) or {}
    pending = state.get("pending_tx_queue") or []
    if pending:
        await tg.send_text(
            f"✅ Đã hủy thao tác hiện tại.\n\n"
            f"📌 Còn *{len(pending)} giao dịch* chờ phân loại — dùng /pending để xử lý."
        )
    else:
        await tg.send_text("✅ Đã hủy. Gửi /help để xem danh sách lệnh.")


async def _tg_cmd_pending():
    """/pending — categorize transactions queued while the user was mid-flow."""
    from datetime import datetime
    import pytz

    state = sh.get_state(CHAT_ID) or {}
    pending = state.get("pending_tx_queue") or []
    if not pending:
        await tg.send_text("✅ Không có giao dịch nào chờ phân loại.")
        return

    # Drop anything categorized meanwhile (e.g. on Zalo) — the same guard
    # zalo_queue.pop_next_unconfirmed() applies to the parked Zalo queue.
    item = None
    while pending:
        candidate = pending.pop(0)
        try:
            row = sh.get_transaction_row(int(candidate.get("row_num") or 0))
        except Exception:
            row = []
        if sh.is_confirmed(row) or sh.is_cancelled(row):
            continue
        item = candidate
        break
    if item is None:
        sh.set_state(CHAT_ID, {**state, "pending_tx_queue": []})
        await tg.send_text("✅ Không có giao dịch nào chờ phân loại.")
        return

    row_num = item["row_num"]
    amount = item.get("amount", 0)
    currency = item.get("currency", "VND")
    description = item.get("description", "")

    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key)
    if not buckets:
        await tg.send_text("⚠️ Chưa có category nào. Dùng /manage trước.")
        return

    remaining_note = ""
    if pending:
        remaining_note = f"\n📌 _Còn {len(pending)} giao dịch chờ sau giao dịch này._"

    sh.set_state(CHAT_ID, {
        "step": "await_parent",
        "row_num": row_num,
        "amount": amount,
        "currency": currency,
        "description": description,
        "tx_direction": item.get("tx_direction", "out"),
        "tx_date": item.get("tx_date", ""),
        "pending_tx_queue": pending,  # preserve the remaining queue
    })

    frequent = sh.get_frequent_categories(3)
    buttons = tg.build_bucket_buttons(buckets, f"p_{row_num}", include_new=True,
                                      frequent_ids=frequent,
                                      include_transfer=item.get("tx_direction", "out") == "out")
    await tg.send_with_buttons(
        f"💸 *-{sh.fmt_amount(amount, currency)}*\n"
        f"`{md_safe(description)}`\n\n"
        f"Khoản này thuộc mục nào? 🤔{remaining_note}",
        buttons,
    )


async def _tg_cmd_help():
    """/help, /start — full command list (follows /lang via i18n)."""
    from i18n.core import t
    await tg.send_text(t("help"))
