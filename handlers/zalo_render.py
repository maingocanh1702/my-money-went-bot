"""Shared Zalo message renderers.

Zalo uses plain text menus instead of Telegram inline callback responses, so
finalization summaries need to be rendered explicitly for both webhook
auto-categorization and Zalo manual category replies.
"""
from datetime import datetime

import pytz

from config import DAILY_BUCKET_ID, TIMEZONE
import sheets as sh
from i18n.core import t as _tr


def render_zalo_logged_summary(
    *,
    row_num: int,
    bucket_id: str,
    sub_label: str,
    amount: float,
    tx_date,
    tx_direction: str,
    currency: str,
) -> str:
    tz = pytz.timezone(TIMEZONE)
    if isinstance(tx_date, str):
        try:
            tx_dt = datetime.fromisoformat(tx_date)
        except Exception:
            tx_dt = datetime.now(tz)
    elif tx_date is not None:
        tx_dt = tx_date
    else:
        tx_dt = datetime.now(tz)
    # Naive datetimes here are local VN time. Localize them — otherwise
    # get_daily_status treats them as UTC and shifts +7h, putting an evening
    # tx (after 17:00) on the WRONG day in the daily summary.
    if getattr(tx_dt, "tzinfo", None) is None:
        try:
            tx_dt = tz.localize(tx_dt)
        except Exception:
            pass

    month_key = sh.fmt_month(tx_dt)
    parent_name = sh.bucket_label(bucket_id)
    sub_disp = f" · {sub_label}" if sub_label else ""

    if tx_direction == "in":
        msg = f"Logged: {parent_name}{sub_disp}\n+{sh.fmt_amount(amount, currency)}\n\n"
        if currency == "VND":
            income = sh.get_income_total(bucket_id, month_key)
            msg += _tr("zalo_render.render_zalo_logged_summary.1", parent_name=parent_name, v=sh.fmt_amount(income))
        else:
            msg += _tr("zalo_render.render_zalo_logged_summary.2")
        return _tr("zalo_render.render_zalo_logged_summary.3", msg=msg, row_num=row_num)

    _LARGE_TX = 100_000

    bkt = sh.get_bucket_status(bucket_id, month_key)
    is_daily = bucket_id == DAILY_BUCKET_ID

    # Big-spend alert (budgeted non-daily only)
    if amount >= _LARGE_TX and not is_daily and bkt["allocated"] > 0:
        msg = _tr("zalo_render.render_zalo_logged_summary.4", v=sh.fmt_amount(amount), parent_name=parent_name, v2=sh.fmt_amount(bkt['remaining']))
    else:
        msg = ""

    msg += f"Logged: {parent_name}{sub_disp}\n-{sh.fmt_amount(amount, currency)}\n\n"

    if currency != "VND":
        cur_total = bkt.get("foreign", {}).get(currency, 0.0)
        msg += _tr("zalo_render.render_zalo_logged_summary.5", parent_name=parent_name, currency=currency, v=sh.fmt_amount(cur_total, currency))
    elif is_daily:
        day = sh.get_daily_status(tx_dt)
        pct = sh.calc_pct(day["spent"], day["cap"])
        msg += f"{sh.make_bar(pct)} {pct}%\n"
        msg += _tr("zalo_render.render_zalo_logged_summary.6", v=sh.fmt_amount(day['spent']), v2=sh.fmt_amount(day['cap']))
        if bkt["allocated"] > 0:
            msg += _tr("zalo_render.render_zalo_logged_summary.7", v=sh.fmt_amount(bkt['remaining']))
        else:
            msg += _tr("zalo_render.render_zalo_logged_summary.8", v=sh.fmt_amount(bkt['spent']))
        if pct >= 100:
            msg += _tr("zalo_render.render_zalo_logged_summary.9")
        elif pct >= 80:
            msg += _tr("zalo_render.render_zalo_logged_summary.10", v=sh.fmt_amount(day['cap'] - day['spent']))
        else:
            msg += _tr("zalo_render.render_zalo_logged_summary.11", v=sh.fmt_amount(day['cap'] - day['spent']))
    elif bkt["allocated"] > 0:
        pct = sh.calc_pct(bkt["spent"], bkt["allocated"])
        msg += f"{sh.make_bar(pct)} {pct}%\n"
        msg += f"{parent_name}: {sh.fmt_amount(bkt['spent'])} / {sh.fmt_amount(bkt['allocated'])}\n"
        msg += _tr("zalo_render.render_zalo_logged_summary.12", v=sh.fmt_amount(bkt['remaining']))
        if bkt["remaining"] <= 0:
            msg += _tr("zalo_render.render_zalo_logged_summary.13")
        elif pct >= 80:
            msg += _tr("zalo_render.render_zalo_logged_summary.14")
    else:
        msg += _tr("zalo_render.render_zalo_logged_summary.15", parent_name=parent_name, v=sh.fmt_amount(bkt['spent']))

    # ── Cashback line (mirrors Telegram's _get_cashback_line) ──
    if tx_direction == "out":
        try:
            from handlers.transaction import _get_cashback_line
            cb_line = _get_cashback_line(row_num)
            if cb_line:
                # Strip emoji-heavy Markdown — Zalo is plain text
                plain_cb = cb_line.replace("*", "")
                msg += f"\n\n{plain_cb}"
        except Exception as e:
            print(f"[zalo] cashback line render error row={row_num}: {e}")

    return _tr("zalo_render.render_zalo_logged_summary.16", msg=msg, row_num=row_num)
