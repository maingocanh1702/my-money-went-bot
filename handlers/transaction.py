"""
handlers/transaction.py — finalize + confirm transaction labeling
"""
from datetime import datetime
import pytz
from config import CHAT_ID, DAILY_BUCKET_ID, MERCHANT_NOISE_WORDS, TIMEZONE
import sheets as sh
from i18n.core import t
import telegram_api as tg
from utils import md_safe
from i18n.core import t as _tr

_LARGE_TX = 100_000  # alert threshold in VND


def _get_cashback_line(row_num: int) -> str:
    """Build a compact cashback line for the budget message (U2+U3).

    Reads the cashback ledger for this tx row and returns:
    - Empty string if no cashback
    - "💳 +3.800đ hoàn tiền (Di chuyển)" if known MCC
    - "💳 +3.800đ hoàn tiền (pending) · Cổng: 2.5M/5M" with gate progress (U3)
    """
    try:
        row = sh.get_transaction_row(row_num)
        account_id = (row[16] if row and len(row) > 16 else "").strip()
        if not account_id:
            return ""
        acc = sh.find_account_by_id(account_id)
        if not acc or acc.get("type") != "credit":
            return ""

        # Read cashback ledger for this specific tx
        ledger = sh.get_cashback_ledger(account_id)
        tx_lines = [
            l for l in ledger
            if l["tx_row_num"] == row_num and l["status"] != "void"
        ]
        if not tx_lines:
            return ""

        cb_total = sum(l["cashback_amount"] for l in tx_lines)
        if cb_total <= 0:
            # Check for reason-based messages
            reasons = {l.get("reason", "") for l in tx_lines}
            if "daily_limit" in reasons:
                return _tr("transaction.get_cashback_line.1")
            if "mcc_cap_full" in reasons:
                return _tr("transaction.get_cashback_line.2")
            return ""

        # Get MCC label
        mcc_code = tx_lines[0].get("mcc_code", "")
        mcc_label = ""
        if mcc_code:
            rules = sh.get_cashback_rules(account_id)
            rule = next((r for r in rules if r["match_value"] == mcc_code), None)
            mcc_label = f" ({rule['rule_name']})" if rule else f" (MCC {mcc_code})"

        # Status
        status = tx_lines[0].get("status", "")
        status_tag = " · pending" if status == "pending" else ""

        line = _tr("transaction.get_cashback_line.3", v=sh.fmt_amount(cb_total), mcc_label=mcc_label, status_tag=status_tag)

        # Gate progress (U3)
        cfg = sh.get_card_config(account_id)
        gate = float((cfg or {}).get("min_eligible_spend") or 0)
        if gate > 0 and cfg:
            cycle = tx_lines[0].get("cycle", "")
            if cycle:
                spent = sh.eligible_spend_in_cycle(account_id, cycle)
                if spent < gate:
                    pct = min(100, round(spent / gate * 100))
                    line += _tr("transaction.get_cashback_line.4", v=sh.fmt_amount(spent), v2=sh.fmt_amount(gate), v3=sh.make_bar(pct, 6), pct=pct)
                else:
                    line += " ✅"

        return line
    except Exception as e:
        print(f"[cashback] _get_cashback_line error row={row_num}: {e}")
        return ""

def _apply_ledger_for_row(row_num: int):
    """Write a single ledger entry for a finalized expense/income row.

    Plan §5.1: idempotent write — checks Transactions col T and skips if
    already applied (also append_ledger_entry is itself idempotent on
    (tx_row_num, account_id, direction)).

    Skips silently if:
      - row has no account_id (col Q empty — typical for unresolved tx)
      - ledger already applied (col T = TRUE)
      - tx is transfer/cc_payment (those are written via dedicated paths)
      - currency mismatch between tx and account
      - the tx was cancelled (/cancel_tx already gave the credit line back;
        this is the single choke point every finalize path funnels through,
        so guarding here keeps a cancelled row from silently re-spending)
    """
    row = sh.get_transaction_row(row_num)
    if len(row) < 18:
        return
    if sh.is_cancelled(row):
        return

    account_id = (row[16] or "").strip()       # col Q
    if not account_id:
        return

    if sh.is_ledger_applied(row_num):
        return

    ledger_tx_type = (row[17] or "expense").strip()  # col R
    # Transfer & cc_payment write 2 legs via append_transfer / append_cc_payment.
    if ledger_tx_type in ("transfer", "cc_payment"):
        return

    acc = sh.find_account_by_id(account_id)
    if not acc:
        print(f"[transaction] ledger skip: account {account_id!r} unknown row={row_num}")
        return

    amount = sh._parse_amount(row[7]) if len(row) > 7 else 0
    if amount <= 0:
        return
    currency = sh.row_currency(row)
    if currency.upper() != acc["currency"].upper():
        print(f"[transaction] ledger skip: currency mismatch row={row_num} "
              f"tx={currency} vs account={acc['currency']}")
        return

    legacy_type = row[6] if len(row) > 6 else "Tiền ra"  # col G
    direction = "+" if legacy_type == "Tiền vào" else "-"

    sh.append_ledger_entry(
        tx_row_num=row_num,
        account_id=account_id,
        direction=direction,
        amount=amount,
        currency=currency,
        tx_type=ledger_tx_type,
    )
    sh.update_account_cache(account_id)
    sh.mark_ledger_applied(row_num)


def _category_locked_text(row: list) -> str | None:
    """Why this row's category must not be (re)picked, or None.

    Shared by /recat and the pickers (FT-012): a picker message stays live
    forever, so an old button can land on a row that has since become a
    transfer leg or been cancelled.
    """
    # Transfers & cc payments have their own 2-leg ledger — filing one as a
    # bucket expense would corrupt account balances and budget totals.
    if (row[17] if len(row) > 17 else "").strip().lower() in ("transfer", "cc_payment"):
        return _tr("transaction.handle_recategorize.2")
    # A cancelled row is out of the books; re-filing it changes nothing real.
    if sh.is_cancelled(row):
        return _tr("transaction.handle_recategorize.3")
    return None


def _own_flow(row_num: int) -> dict | None:
    """The open flow's state when it is this row's, else None.

    A tap can land while another flow is open (an old picker, FT-012): that
    flow's amount, date and parent belong to something else, so they must not
    be applied to this row, and the tap must not end that flow either.
    """
    state = sh.get_state(CHAT_ID) or {}
    state_row = state.get("row_num")
    if state_row is None or int(state_row) != int(row_num):
        return None
    return state


def _pending_count() -> int:
    """How many transactions are still queued, read after the caller's awaits.

    The queue survives clear_state and webhooks may have added to it during
    those awaits, so writing back a copy taken earlier dropped them (FT-017).
    """
    return len((sh.get_state(CHAT_ID) or {}).get("pending_tx_queue") or [])


async def handle_parent_selected(parts: list[str], message_id: int):
    # callback_data: p_{rowNum}_{bucketId}
    row_num   = int(parts[1])
    bucket_id = "_".join(parts[2:])

    # User tapped "🔁 Chuyển tiền giữa các tài khoản" — outgoing leg of a move
    # between their own accounts: not spending, not income. own_transfer
    # checks the row itself.
    if bucket_id == "xfer":
        await handle_transfer_selected(row_num, message_id)
        return

    # FT-012: the buttons never expire — check what the row is now.
    row = sh.get_transaction_row(row_num)
    locked = _category_locked_text(row) if row else _tr(
        "transaction.handle_recategorize.1", row_num=row_num)
    if locked:
        await tg.edit_message(message_id, locked, inline_keyboard=[])
        return

    # Skip categorization (used for income transactions)
    if bucket_id == "skip":
        sh.finalize_transaction(row_num, "", "")
        amount = sh._parse_amount(row[7]) if len(row) > 7 else 0
        currency = sh.row_currency(row)
        if _own_flow(row_num) is not None:
            sh.clear_state(CHAT_ID)        # the pending queue survives (FT-017)
        await tg.edit_message(message_id, _tr("transaction.handle_parent_selected.1", v=sh.fmt_amount(amount, currency)))
        pending = _pending_count()
        if pending:
            await tg.send_text(_tr("transaction.handle_parent_selected.2", v=pending))
        return

    # User tapped "➕ New category" — prompt for name, defer finalize until name is provided
    if bucket_id == "new":
        prev_state = _own_flow(row_num) or {}
        sh.set_state(CHAT_ID, {
            **prev_state,                       # preserve tx_date, tx_direction, amount, description
            "step": "await_inline_new_cat_name",
            "row_num": row_num,
            "message_id": message_id,
        })
        await tg.edit_message(message_id, _tr("transaction.handle_parent_selected.3"))
        return

    sh.finalize_transaction(row_num, bucket_id, "")

    subs = sh.get_sub_categories(bucket_id)
    if not subs:
        await _finalize(row_num, bucket_id, "", message_id)
        return

    buttons    = tg.build_sub_buttons(subs, f"s_{row_num}")
    buttons.append([{"text": _tr("transaction.handle_parent_selected.4"), "callback_data": f"s_{row_num}_other"}])

    # Merge into 1 message (was 2 separate messages)
    resp = await tg.send_with_buttons(
        _tr("transaction.handle_parent_selected.5", v=sh.bucket_label(bucket_id)), buttons)
    sub_msg_id = resp.get("result", {}).get("message_id")

    # Read after the await: a webhook may have queued a transaction meanwhile.
    prev_state = _own_flow(row_num) or {}
    sh.set_state(CHAT_ID, {
        **prev_state,
        "step":            "await_sub",
        "row_num":         row_num,
        "parent_category": bucket_id,
        "message_id":      message_id,
        "sub_msg_id":      sub_msg_id,
    })


def _is_outgoing_row(row: list) -> bool:
    return len(row) > 6 and row[6] == "Tiền ra"


async def handle_transfer_selected(row_num: int, message_id: int):
    """Flag an outgoing row as a move between the user's own accounts.

    Pairs it with the matching incoming row when that already arrived; if it
    has not, the incoming webhook pairs itself later. The reply carries an undo
    button because a wrong flag hides real spending.
    """
    from handlers import own_transfer as ot

    outcome = ot.apply_outgoing_as_transfer(row_num)
    if outcome.status == "invalid":
        await tg.edit_message(message_id, ot.invalid_text(outcome))
        return

    if _own_flow(row_num) is not None:
        sh.clear_state(CHAT_ID)            # the pending queue survives (FT-017)
    await tg.edit_message(
        message_id, ot.outcome_text(outcome),
        inline_keyboard=[[{"text": t("xfer.btn_undo"), "callback_data": f"xu_{row_num}"}]],
    )
    pending = _pending_count()
    if pending:
        await tg.send_text(t("xfer.pending_left", count=pending))


async def handle_transfer_undo(parts: list[str], message_id: int):
    """callback_data: xu_{rowNum} — put a flagged transfer back the way it was."""
    from handlers import own_transfer as ot

    try:
        row_num = int(parts[1])
    except (IndexError, ValueError):
        return
    restored = ot.undo_transfer(row_num)
    if not restored:
        await tg.edit_message(message_id, t("xfer.undo_none"))
        return
    # The outgoing row is unconfirmed again — ask its category the usual way.
    for r in restored:
        if _is_outgoing_row(sh.get_transaction_row(r)):
            await handle_recategorize(["recat", str(r)], message_id)
            return
    await tg.edit_message(message_id, t("xfer.undo_done"))


async def handle_sub_selected(parts: list[str], message_id: int):
    # callback_data: s_{rowNum}_{subKey}
    row_num = int(parts[1])
    sub_key = "_".join(parts[2:])
    # FT-012: the parent comes from the row (the parent pick wrote col K), not
    # from the state, which may belong to another row's flow by now. An empty
    # col K means the pick was undone (/recat, transfer): the picker is stale.
    row     = sh.get_transaction_row(row_num)
    parent  = (row[10] if len(row) > 10 else "").strip()
    locked  = _category_locked_text(row) or (None if parent else t("invalid_state"))
    if locked:
        await tg.edit_message(message_id, locked, inline_keyboard=[])
        return

    if sub_key == "other":
        sh.set_state(CHAT_ID, {**(_own_flow(row_num) or {}), "step": "await_freetext", "row_num": row_num,
                               "message_id": message_id, "parent_category": parent})
        await tg.send_text(_tr("transaction.handle_sub_selected.1"))
        return

    sub_display = sh.get_sub_label(parent, sub_key)
    await _finalize(row_num, parent, sub_display, message_id)


async def handle_freetext_sub(text: str, state: dict):
    row_num = state["row_num"]
    parent  = state.get("parent_category") or sh.get_parent_from_sheet(row_num)
    sh.save_custom_sub(parent, text)
    await _finalize(row_num, parent, f"📦 {text}", state.get("message_id"))


async def handle_inline_new_cat_name(text: str, state: dict):
    """User typed name for a brand-new category triggered via the inline '➕ New category' button.

    Creates the bucket as track-only (allocated=0, daily_cap=None) for the current month,
    then finalizes the pending transaction against it (no sub-category prompt).
    """
    import unicodedata, re
    name = text.strip()
    if not name or len(name) > 40:
        await tg.send_text(_tr("transaction.handle_inline_new_cat_name.1"))
        return

    # Normalize → id (mirrors handlers/manage.py:340-346 + allocation.py)
    nid = unicodedata.normalize("NFD", name.lower())
    nid = re.sub(r"[\u0300-\u036f]", "", nid)   # strip diacritics — escape form, consistent with manage.py + allocation.py
    nid = re.sub(r"[^\w\s]", "", nid)            # strip emoji/symbols
    nid = re.sub(r"\s+", "_", nid.strip())
    nid = re.sub(r"[^a-z0-9_]", "", nid)[:sh.BUCKET_ID_MAX] or "custom"   # FT-028: fits callback_data

    # Reserved sentinels — would collide with callback "p_{row}_new" / "p_{row}_skip"
    if nid in ("new", "skip", "xfer"):
        await tg.send_text(_tr("transaction.handle_inline_new_cat_name.2", name=name))
        return

    tz = pytz.timezone(TIMEZONE)
    month_key = sh.fmt_month(datetime.now(tz))

    # Dedup against existing buckets this month
    existing = sh.get_active_buckets(month_key, force_refresh=True)
    if any(b["id"] == nid for b in existing):
        await tg.send_text(_tr("transaction.handle_inline_new_cat_name.3", name=name))
        return

    # Create as track-only — user can /allocate or /manage later to set a budget
    sh.write_budget_row(month_key, {"id": nid, "name": name, "allocated": 0, "daily_cap": None})
    sh.invalidate_buckets_cache()

    # Finalize the pending transaction against the newly-created category
    row_num = state["row_num"]
    await _finalize(row_num, nid, "", state.get("message_id"))


async def handle_recategorize(parts: list[str], message_id: int):
    """User tapped 'Wrong category?' — reset the row and re-show the bucket picker."""
    row_num = int(parts[1])
    row = sh.get_transaction_row(row_num)
    if not row:
        await tg.edit_message(message_id, _tr("transaction.handle_recategorize.1", row_num=row_num))
        return
    amount = sh._parse_amount(row[7]) if len(row) > 7 else 0
    description = row[5] if len(row) > 5 else ""
    currency = sh.row_currency(row)

    # Transfers / cc payments (own 2-leg ledger) and cancelled rows keep their
    # category; recategorizing would clear Confirmed for nothing.
    locked = _category_locked_text(row)
    if locked:
        await tg.send_text(locked)
        return

    # Capture old category BEFORE reset
    old_cat = (row[10] or "").strip() if len(row) > 10 else ""
    old_cat_name = sh.bucket_label(old_cat) if old_cat else ""

    # Reset finalized columns so the transaction isn't double-counted
    sh.reset_transaction_row(row_num)

    # Cashback: void this tx's lines now so /report doesn't count a tx that's
    # being edited; flag state so _finalize recomputes once a bucket is chosen.
    try:
        sh.void_cashback_for_tx(row_num)
    except Exception as e:
        print(f"[cashback] void on recat failed row={row_num}: {e}")

    tz = pytz.timezone(TIMEZONE)
    # Historical tx keep their own month — cross-month recat must not use "now".
    row_month = row[14] if len(row) > 14 else ""
    month_key = row_month or sh.fmt_month(datetime.now(tz))
    buckets = sh.get_active_buckets(month_key)

    prev_pending = (sh.get_state(CHAT_ID) or {}).get("pending_tx_queue") or []
    sh.set_state(CHAT_ID, {
        "step": "await_parent", "row_num": row_num,
        "amount": amount, "currency": currency, "description": description,
        "month_key": month_key,
        "tx_date": row[1] if len(row) > 1 else "",
        "cashback_recompute_after_finalize": True,
        "pending_tx_queue": prev_pending,
    })

    frequent = sh.get_frequent_categories(3)
    buttons = tg.build_bucket_buttons(buckets, f"p_{row_num}", include_new=True,
                                      frequent_ids=frequent,
                                      include_transfer=_is_outgoing_row(row))
    old_label = _tr("transaction.handle_recategorize.4", old_cat_name=old_cat_name) if old_cat_name else ""
    await tg.edit_message(
        message_id,
        _tr("transaction.handle_recategorize.5", v=sh.fmt_amount(amount, currency), v2=md_safe(description), old_label=old_label)
    )
    await tg.send_with_buttons(_tr("transaction.handle_recategorize.6"), buttons)


async def _finalize(
    row_num: int,
    parent_category: str,
    sub_label: str,
    message_id: int | None,
    tx_info: dict | None = None,
):
    sh.finalize_transaction(row_num, parent_category, sub_label)

    # ── Account ledger write (idempotent) ───────────────────────
    # Only writes if the row has account_id (col Q) AND ledger_applied is FALSE.
    # Currency must match the account's currency — mismatch is logged and skipped
    # so we never corrupt running_balance (plan §5).
    try:
        _apply_ledger_for_row(row_num)
    except Exception as e:
        print(f"[transaction] ledger write error row={row_num}: {e}")

    if tx_info is not None:
        # Auto-categorize path: tx data arrives directly. Leave the stored
        # BOT_STATE untouched — it may hold the user's in-progress flow
        # (typing a keyword, budget amount, ...) and the pending_tx_queue.
        state = tx_info
    else:
        # The amount, date and currency below come from the state. If it
        # belongs to another flow — an old button was tapped (FT-012) — every
        # one of them is wrong and the sheet is the only source that isn't;
        # that flow stays open. Clearing our own keeps the queue (FT-017).
        state = _own_flow(row_num)
        if state is None:
            print(f"[transaction] no flow state for row={row_num}; "
                  "reading the transaction from the sheet")
            state = {}
        else:
            sh.clear_state(CHAT_ID)

    # Cashback recompute only when this finalize follows a recat (flag set in
    # handle_recategorize). A brand-new tx was already computed at the webhook,
    # so we must NOT recompute here by default. MCC comes from the description
    # (unchanged by recat), but recompute also reshuffles daily-limit standing.
    if state.get("cashback_recompute_after_finalize"):
        try:
            sh.recompute_cashback_for_tx(row_num)
        except Exception as e:
            print(f"[cashback] recompute on finalize failed row={row_num}: {e}")

    # Delete sub-category picker message if present
    sub_msg_id = state.get("sub_msg_id")
    if sub_msg_id:
        await tg.delete_message(sub_msg_id)

    tz = pytz.timezone(TIMEZONE)

    amount = state.get("amount") or 0
    currency = state.get("currency") or "VND"
    if not amount:
        row    = sh.get_transaction_row(row_num)
        amount = sh._parse_amount(row[7]) if len(row) > 7 else 0
        currency = sh.row_currency(row) if len(row) > 15 else currency

    tx_direction = state.get("tx_direction", "out")
    tx_date_str  = state.get("tx_date")
    if tx_date_str:
        try:
            tx_date = datetime.fromisoformat(tx_date_str)
            if tx_date.tzinfo is None:
                # Naive ISO strings represent local VN time — localize rather
                # than letting get_daily_status treat them as UTC.
                tx_date = tz.localize(tx_date)
        except ValueError:
            # fromisoformat rejects Vietnamese sheet dates (dd/mm/yyyy);
            # _parse_dt handles them. They represent local VN time.
            parsed = sh._parse_dt(tx_date_str)
            tx_date = tz.localize(parsed.replace(tzinfo=None)) if parsed else datetime.now(tz)
    else:
        tx_date = datetime.now(tz)
    # Historical tx (recat) carry their own month via state — never assume "now".
    month_key    = state.get("month_key") or sh.fmt_month(tx_date)
    is_daily     = parent_category == DAILY_BUCKET_ID
    parent_name  = sh.bucket_label(parent_category)
    sub_disp     = f" · {sub_label}" if sub_label else ""

    # ── INCOMING transaction ──────────────────────────────────
    if tx_direction == "in":
        msg = _tr("transaction.finalize.1", parent_name=parent_name, sub_disp=sub_disp, v=sh.fmt_amount(amount, currency))
        if currency == "VND":
            income = sh.get_income_total(parent_category, month_key)
            msg += _tr("transaction.finalize.2", parent_name=parent_name, v=sh.fmt_amount(income))
        else:
            # Foreign currency — không có tổng aggregate (mỗi currency tự có 1 dòng)
            msg += _tr("transaction.finalize.3")
        recat_button = [[{"text": _tr("transaction.finalize.4"), "callback_data": f"recat_{row_num}"}]]
        await tg.send_with_buttons(msg, recat_button)
        return

    # ── OUTGOING transaction ──────────────────────────────────
    bkt = sh.get_bucket_status(parent_category, month_key)

    # Foreign-currency: skip budget-comparison logic vì không sum vào VND.
    # Chỉ confirm transaction + show monthly-foreign aggregate cho currency này.
    if currency != "VND":
        msg = f"✅ *Logged: {parent_name}{sub_disp}*\n💸 -{sh.fmt_amount(amount, currency)}\n\n"
        cur_total = bkt.get("foreign", {}).get(currency, 0.0)
        msg += _tr("transaction.finalize.5", parent_name=parent_name, currency=currency, v=sh.fmt_amount(cur_total, currency))
        recat_button = [[{"text": _tr("transaction.finalize.6"), "callback_data": f"recat_{row_num}"}]]
        await tg.send_with_buttons(msg, recat_button)
        return

    # Big-spend alert: chỉ fire cho budgeted bucket (không judge tracking-only)
    # và chỉ với non-daily (daily có alert riêng dưới)
    if amount >= _LARGE_TX and not is_daily and bkt["allocated"] > 0:
        await tg.send_text(
            _tr("transaction.finalize.7", v=sh.fmt_amount(amount), parent_name=parent_name, v2=sh.fmt_amount(bkt['remaining']))
        )

    # Confirmation message
    msg = f"✅ *Logged: {parent_name}{sub_disp}*\n💸 -{sh.fmt_amount(amount)}\n\n"

    if is_daily:
        day = sh.get_daily_status(tx_date)
        pct = sh.calc_pct(day["spent"], day["cap"])

        msg += f"{sh.make_bar(pct)} {pct}%\n"
        msg += _tr("transaction.finalize.8", v=sh.fmt_amount(day['spent']), v2=sh.fmt_amount(day['cap']))

        if bkt["allocated"] > 0:
            msg += _tr("transaction.finalize.9", v=sh.fmt_amount(bkt['remaining']))
        else:
            msg += _tr("transaction.finalize.10", v=sh.fmt_amount(bkt['spent']))

        if pct >= 100:
            msg += _tr("transaction.finalize.11")
        elif pct >= 80:
            msg += _tr("transaction.finalize.12", v=sh.fmt_amount(day['cap'] - day['spent']))
        else:
            msg += _tr("transaction.finalize.13", v=sh.fmt_amount(day['cap'] - day['spent']))
    elif bkt["allocated"] > 0:
        # Budgeted: progress bar + remaining
        pct = sh.calc_pct(bkt["spent"], bkt["allocated"])
        msg += f"{sh.make_bar(pct)} {pct}%\n"
        msg += f"{parent_name}: {sh.fmt_amount(bkt['spent'])} / {sh.fmt_amount(bkt['allocated'])}\n"
        msg += _tr("transaction.finalize.14", v=sh.fmt_amount(bkt['remaining']))

        if bkt["remaining"] <= 0:
            msg += _tr("transaction.finalize.15")
        elif pct >= 80:
            msg += _tr("transaction.finalize.16")
    else:
        # Tracking-only: chỉ show tổng tháng, không judge
        msg += _tr("transaction.finalize.17", parent_name=parent_name, v=sh.fmt_amount(bkt['spent']))

    # ── Compact cashback line (U2) ────────────────────────────
    cb_line = _get_cashback_line(row_num)
    if cb_line:
        msg += f"\n\n{cb_line}"

    recat_buttons = [{"text": _tr("transaction.finalize.18"), "callback_data": f"recat_{row_num}"}]
    # Add "Sai CB" button if this tx has cashback (U2)
    if cb_line and "hoàn tiền" in cb_line:
        recat_buttons.append({"text": "❌ Sai CB", "callback_data": f"cb_learn_wrong_{row_num}"})
    await tg.send_with_buttons(msg, [recat_buttons])

    # ── Suggest keyword rule (self-learning) ─────────────────────
    desc = state.get("description", "")
    if desc:
        existing_rule = sh.match_keyword_rule(desc)
        is_recat = bool(state.get("cashback_recompute_after_finalize"))

        if is_recat and existing_rule and existing_rule["bucket_id"] != parent_category:
            # Recat: old rule pointed to wrong category → offer to UPDATE
            old_cat = sh.bucket_label(existing_rule["bucket_id"]) or existing_rule["bucket_id"]
            new_cat = sh.bucket_label(parent_category) or parent_category
            sub_info = f" · {sub_label}" if sub_label else ""
            await tg.send_with_buttons(
                _tr("transaction.finalize.19", v=existing_rule['keyword'], old_cat=old_cat, new_cat=new_cat, sub_info=sub_info),
                [[
                    {"text": _tr("transaction.finalize.20"),
                     "callback_data": f"lr_u_{row_num}_{parent_category}"},
                    {"text": _tr("transaction.finalize.21"),
                     "callback_data": f"lr_n_{row_num}"},
                ]],
            )
        elif not is_recat and not existing_rule:
            # Manual pick with no existing rule → offer to CREATE
            suggested_kw = _extract_keyword(desc)
            if suggested_kw and len(suggested_kw) >= 3:
                cat_name = sh.bucket_label(parent_category) or parent_category
                sub_info = f" · {sub_label}" if sub_label else ""
                await tg.send_with_buttons(
                    _tr("transaction.finalize.22", suggested_kw=suggested_kw, cat_name=cat_name, sub_info=sub_info),
                    [[
                        {"text": _tr("transaction.finalize.23"),
                         "callback_data": f"lr_y_{row_num}_{parent_category}"},
                        {"text": _tr("transaction.finalize.24"),
                         "callback_data": f"lr_n_{row_num}"},
                    ]],
                )

    # ── Remind about transactions queued mid-flow ──
    # The queue survived clear_state; nothing to write back (FT-017, ML-9).
    pending = _pending_count() if tx_info is None else 0
    if pending:
        await tg.send_text(
            _tr("transaction.finalize.25", v=pending)
        )


def _extract_keyword(description: str) -> str:
    """Extract the most useful keyword from a bank description.

    Strategy: pick the longest word that looks like a merchant/brand name
    (not a bank prefix, not a number, not a common noise word).
    """
    import re
    # Bank plumbing and transfer boilerplate, never a merchant. Your OWN name
    # appears in every transfer you send, so add it via MERCHANT_NOISE_WORDS
    # rather than editing this list.
    noise = {
        "ct", "den", "tien", "chuyen", "thanh", "toan", "giao", "dich",
        "nhan", "gui", "tra", "phi", "tai", "khoan", "toi", "cho",
        "bank", "card", "payment", "transfer", "from", "the",
        "vnd", "usd", "hkd", "dong", "mbbank", "tpbank", "tcb",
        "vietcombank", "vcb", "vpbank", "bidv", "agribank",
        "bankapi", "bankapinotify", "notify",
        "noi", "dung", "ibft", "ma", "gd", "so", "auto",
    } | MERCHANT_NOISE_WORDS
    # Normalize and split
    text = sh._normalize_for_match(description)
    words = re.split(r"[\s\-_/\\|:;,.]+", text)
    # Filter: keep only meaningful words
    candidates = [
        w for w in words
        if len(w) >= 3
        and w not in noise
        and not w.isdigit()
        and not re.match(r"^\d+[a-z]?$", w)
    ]
    if not candidates:
        return ""
    # Prefer longer words (more specific = fewer false positives)
    return max(candidates, key=len)


async def handle_learn_rule(parts: list[str], message_id: int):
    """Callback: lr_y_{rowNum}_{bucketId} | lr_u_{rowNum}_{bucketId} | lr_n_{rowNum}"""
    action = parts[1]

    if action == "n":
        await tg.edit_message(message_id, _tr("transaction.handle_learn_rule.1"))
        return

    if action not in ("y", "u") or len(parts) < 4:
        return

    row_num = int(parts[2])
    bucket_id = "_".join(parts[3:])

    # Get description from the transaction row
    row = sh.get_transaction_row(row_num)
    description = row[5] if len(row) > 5 else ""
    sub_label = (row[11] or "").strip() if len(row) > 11 else ""
    cat_name = sh.bucket_label(bucket_id) or bucket_id
    sub_info = f" · {sub_label}" if sub_label else ""

    if action == "u":
        # UPDATE existing rule to point to the new category
        existing = sh.match_keyword_rule(description)
        if not existing or not existing.get("row_num"):
            await tg.edit_message(message_id, _tr("transaction.handle_learn_rule.2"))
            return

        sh.update_keyword_rule(existing["row_num"], bucket_id=bucket_id, sub_label=sub_label)
        await tg.edit_message(
            message_id,
            _tr("transaction.handle_learn_rule.3", v=existing['keyword'], cat_name=cat_name, sub_info=sub_info)
        )
        return

    # action == "y": CREATE new rule
    keyword = _extract_keyword(description)
    if not keyword:
        await tg.edit_message(message_id, _tr("transaction.handle_learn_rule.4"))
        return

    added = sh.add_keyword_rule(keyword, bucket_id, sub_label)

    if added:
        await tg.edit_message(
            message_id,
            _tr("transaction.handle_learn_rule.5", keyword=keyword, cat_name=cat_name, sub_info=sub_info)
        )
    else:
        await tg.edit_message(
            message_id,
            _tr("transaction.handle_learn_rule.6", keyword=keyword, cat_name=cat_name)
        )
