"""handlers/reports.py — /today snapshot + scheduled daily recap.

Pre-Phase-2 this file also hosted /status (monthly category report),
/weekly (week summary), and /report (full monthly). Those were consolidated
into the unified /report (handlers/report.py, singular) with period
buttons and lens toggle. Only the today-snapshot + recap paths remain here.
"""
from datetime import datetime, date
import pytz

from config import CHAT_ID, TIMEZONE, DAILY_BUCKET_ID, ZALO_ENABLED, ZALO_CHAT_ID
import sheets as sh
import telegram_api as tg
import messenger
from i18n.core import t as _tr


async def send_daily_recap():
    """End-of-day check-in. Called by cron at ~11 PM.
    Skip nếu daily bucket không có daily_cap (tracking-only no limit).
    """
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    month_key = sh.fmt_month(now)

    # Check daily_cap có thực sự được set không
    buckets = sh.get_active_buckets(month_key)
    daily_bkt = next((b for b in buckets if b["id"] == DAILY_BUCKET_ID), None)
    if not daily_bkt or not daily_bkt.get("daily_cap"):
        # Tracking mode không có cap → skip recap (tránh làm phiền user)
        return

    day = sh.get_daily_status(now)
    overspent = day["spent"] - day["cap"] if day["spent"] > day["cap"] else 0
    # Decided and written before any send: a webhook landing during one of the
    # awaits below must not be overwritten by a later state write.
    tg_ch = (CHAT_ID, "await_daily_excuse")
    zalo_ch = (f"zalo:{ZALO_CHAT_ID}", "await_zalo_daily_excuse")
    tg_asks = _arm_excuse(*tg_ch, now, overspent)
    zalo_asks = bool(ZALO_ENABLED and ZALO_CHAT_ID) and _arm_excuse(*zalo_ch, now, overspent)

    if day["spent"] == 0:
        msg = (
            _tr("reports.send_daily_recap.1", v=now.strftime('%d/%m'))
        )
        await _deliver(msg, *tg_ch, tg_asks)
        await _deliver(msg, *zalo_ch, zalo_asks)
        return

    pct = sh.calc_pct(day["spent"], day["cap"])

    if overspent:
        fmt = dict(v=now.strftime('%d/%m'), v2=sh.fmt_amount(day['spent']), pct=pct, v3=sh.fmt_amount(overspent))
        # The "reply with the reason" line goes only where that reply is armed.
        await _deliver(_tr("reports.send_daily_recap.2", **fmt) if tg_asks
                       else _tr("reports.daily_recap.over", **fmt), *tg_ch, tg_asks)
        await _deliver(_tr("reports.send_daily_recap.3", **fmt) if zalo_asks
                       else _tr("reports.daily_recap.over_zalo", **fmt), *zalo_ch, zalo_asks)
    else:
        remaining = day["cap"] - day["spent"]
        msg = (
            _tr("reports.send_daily_recap.4", v=now.strftime('%d/%m'), v2=sh.fmt_amount(day['spent']), pct=pct, v3=sh.fmt_amount(remaining))
        )
        await _deliver(msg, *tg_ch, tg_asks)
        await _deliver(msg, *zalo_ch, zalo_asks)


def _arm_excuse(key: str, step: str, now, overspent) -> bool:
    """Arm the reply to tonight's overspend note on one channel; True if armed.

    FT-017 (MSG-8): only where no flow is open, or where the open step is an
    earlier recap's unanswered question (replaced, so the reply is
    acknowledged with tonight's amount). Any other open flow is left alone and
    the recap does not invite a reply, which would land in that flow: a custom
    sub name, a rename, /help, "invalid number" on a Zalo picker. On a night
    with nothing to explain, an earlier unanswered question is closed.
    """
    open_step = (sh.get_state(key) or {}).get("step")
    if open_step and open_step != step:
        return False
    if overspent:
        sh.set_state(key, {"step": step, "date": now.strftime("%Y-%m-%d"), "overspent": overspent})
        return True
    if open_step:
        sh.clear_state(key)
    return False


async def handle_daily_excuse(text: str, state: dict):
    """User replied to the end-of-day recap message."""
    overspent = state.get("overspent", 0)
    sh.clear_state(CHAT_ID)
    await tg.send_text(
        _tr("reports.handle_daily_excuse.1", v=sh.fmt_amount(overspent))
    )


async def send_today_status():
    tz  = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    month_key = sh.fmt_month(now)

    # Check daily_cap có được set không
    buckets = sh.get_active_buckets(month_key)
    daily_bkt = next((b for b in buckets if b["id"] == DAILY_BUCKET_ID), None)

    # Clarifier: 'Daily Spending' is ONE bucket (café vặt, taxi vặt, ...),
    # not the day's grand total. Common confusion — surface the distinction
    # here so users don't think /today double-counts their other categories.
    scope_hint = (
        _tr("reports.send_today_status.1")
    )

    if not daily_bkt or not daily_bkt.get("daily_cap"):
        # Tracking mode không có cap — show tổng tiêu hôm nay
        day = sh.get_daily_status(now)
        msg  = _tr("reports.send_today_status.2", v=now.strftime('%d/%m'))
        msg += _tr("reports.send_today_status.3", v=sh.fmt_amount(day['spent']))
        msg += _tr("reports.send_today_status.4")
        msg += scope_hint
        await tg.send_text(msg)
        return

    day = sh.get_daily_status(now)
    pct = sh.calc_pct(day["spent"], day["cap"])

    msg  = _tr("reports.send_today_status.5", v=now.strftime('%d/%m'))
    msg += f"{sh.make_bar(pct)} {pct}%\n"
    msg += _tr("reports.send_today_status.6", v=sh.fmt_amount(day['spent']), v2=sh.fmt_amount(day['cap']))
    msg += _tr("reports.send_today_status.7", v=sh.fmt_amount(day['remaining']))

    if pct >= 100:
        msg += _tr("reports.send_today_status.8")
    elif pct >= 80:
        msg += _tr("reports.send_today_status.9", v=sh.fmt_amount(day['remaining']))
    elif day['spent'] == 0:
        msg += _tr("reports.send_today_status.10")
    else:
        msg += _tr("reports.send_today_status.11", v=sh.fmt_amount(day['remaining']))

    msg += scope_hint

    await tg.send_text(msg)


async def _deliver(text: str, key: str, step: str, armed: bool):
    """Send one channel's recap. Never raises: it runs as a background task.

    The reply was armed before the send (FT-017). If the recap never arrived,
    take that step back while it is still ours: otherwise the owner's next
    text gets "Noted…" for a question never seen, and new transactions queue
    behind it.
    """
    zalo = key.startswith("zalo:")
    if zalo and not (ZALO_ENABLED and ZALO_CHAT_ID):
        return
    try:
        if zalo:
            await messenger.send_text(text, channel="zalo", recipient_id=ZALO_CHAT_ID)
        else:
            sent = await tg.send_text(text)
            if isinstance(sent, dict) and sent.get("ok") is False:
                raise RuntimeError(f"Telegram refused it: {sent.get('description')}")
        return
    except Exception as e:
        print(f"[reports] daily recap ({'zalo' if zalo else 'telegram'}) not delivered: {e!r}")
    if armed and (sh.get_state(key) or {}).get("step") == step:
        sh.clear_state(key)

