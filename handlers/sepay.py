"""
handlers/sepay.py — SePay webhook handler
Triggered when a bank transaction arrives.
"""
import hashlib
import math
from datetime import datetime
from typing import NamedTuple
import pytz

from config import INGESTION_START_AT, SEPAY_LEGACY_REF_LOOKUP, CHAT_ID, TIMEZONE, SEPAY_SECRET
from config import TX_MAX_AGE_MINUTES, EMAIL_TX_MAX_AGE_MINUTES, NOTI_TX_MAX_AGE_MINUTES
from config import ZALO_ENABLED, ZALO_CHAT_ID
from utils import md_safe
import messenger
import sheets as sh
import telegram_api as tg
from handlers.account_resolver import resolve_account
from handlers.accounts import prompt_new_account, prompt_zalo_new_account
from handlers.zalo_render import render_zalo_logged_summary
from handlers import zalo_queue as zq
from handlers import cancel_tx as ctx
from i18n.core import t as _tr


async def _ensure_buckets(month_key: str) -> tuple[list[dict], int]:
    """Get categories cho month, auto-clone previous month nếu chưa có.

    Race-safe: dùng shared lock + re-check pattern. Trả về (buckets, created)
    — `created > 0` chỉ khi default bootstrap vừa chạy và caller nên fire
    welcome msg.
    """
    buckets = sh.get_active_buckets(month_key)
    if buckets:
        return buckets, 0

    async with sh.bootstrap_lock:
        # Re-check inside lock — worker thứ 2 sẽ thấy đã có và skip bootstrap
        buckets = sh.get_active_buckets(month_key, force_refresh=True)
        if buckets:
            return buckets, 0

        cloned = sh.bootstrap_buckets_from_previous_month(month_key)
        if cloned > 0:
            buckets = sh.get_active_buckets(month_key, force_refresh=True)
            return buckets, 0

        created = sh.bootstrap_default_categories(month_key)
        buckets = sh.get_active_buckets(month_key, force_refresh=True)
        return buckets, created


def _parse_ingestion_start(tz):
    """INGESTION_START_AT as a timezone-aware instant, or None when unusable.

    A misconfigured boundary must not quietly become "exclude everything", so an
    unparseable value is reported and ignored, leaving the age windows in place.
    """
    raw = INGESTION_START_AT
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        print(f"[sepay] INGESTION_START_AT={raw!r} is not an ISO date/timestamp — ignoring it")
        return None
    return tz.localize(parsed) if parsed.tzinfo is None else parsed.astimezone(tz)


class ExcludedEventNotRecorded(RuntimeError):
    """The ledger write for a declined event failed, so the event is unrecorded."""


class TxOutcome(NamedTuple):
    """What _handle_transaction did with one payload.

    status: "recorded", "cancellation", "duplicate" (note "cross_source" for the
    fuzzy pair with another family, "same_ref" when the reference was already
    written), "excluded" (note = the reason written to Excluded Events) or
    "skipped" (note = why the payload was not usable). A failure raises instead,
    so the sender retries. Returned rather than read back from the sheets: that
    would cost extra reads on the quota the money path shares, and race.
    """
    status: str
    note: str = ""


def _require_recorded(**fields) -> None:
    """Record a declined event, or refuse to acknowledge the webhook.

    Recording is best-effort at the sheet layer — a bookkeeping failure must
    not become an outage mid-write. But the caller cannot then return normally:
    every entry point answers 200 on a clean return, the provider stops
    retrying, and Apps Script marks the mail permanently processed. The event
    would exist nowhere at all, which is the exact outcome the ledger was added
    to prevent.

    Raising instead turns the whole request into a 503, so the provider retries
    and the next attempt gets another chance to write it down.
    """
    if not sh.record_excluded_event(**fields):
        raise ExcludedEventNotRecorded(
            f"could not record excluded event ({fields.get('reason')}) "
            f"for ref={fields.get('ref_code')!r}"
        )


# The Excluded Events ref of a same_ref drop (FT-029), not the bare reference:
# _handle_cancellation reads ANY line carrying a notice's ref as "already
# applied", and a Cake cancellation mailed in the same minute as its purchase
# hashes to that purchase's ref.
DUPLICATE_REF_PREFIX = "dup:"


def _trace_same_ref_drop(ref_code: str, declined: dict) -> None:
    """Write a same_ref drop to Excluded Events. Best-effort: record_excluded_event
    logs a failure, and the delivery is still acknowledged (its row exists)."""
    sh.record_excluded_event(ref_code=f"{DUPLICATE_REF_PREFIX}{ref_code}",
                             reason="duplicate_same_ref", **declined)


def resolved_account_id_for_cancel(data: dict) -> str:
    """The account a cancellation belongs to, or "" when it cannot be resolved.

    Resolution must not create or prompt for an account here: a cancellation
    for a card the bot does not know about has nothing to reverse either way.
    """
    try:
        return resolve_account(data).account_id or ""
    except Exception as e:
        print(f"[cancel] account resolution failed: {e}")
        return ""


async def _handle_cancellation(*, ref_code: str, source_family: str, amount: float,
                               currency: str, description: str, tx_date_aware,
                               resolved_account_id: str) -> None:
    """Apply a bank's cancellation notice to the transaction it reverses.

    The bank tells us a charge was reversed; it does not tell us which row that
    was, and it sends no signed amount. Writing an income row instead would
    leave the purchase in its bucket total and its cashback intact, and put a
    payment the user never received on the books. Cancelling the original gives
    back the credit line AND the cashback, and rebuilds the cycle cap — which is
    what actually happened at the bank.

    Idempotent through the Excluded Events tab rather than the claim cache: no
    transaction row is written here, so the claim's own "is it in the sheet
    yet?" confirmation has nothing to find after a restart, and a redelivered
    notice would go looking for a match a second time.
    """
    occurred_at = tx_date_aware.strftime("%Y-%m-%d %H:%M:%S")
    common = dict(ref_code=ref_code, source=source_family, occurred_at=occurred_at,
                  amount=amount, currency=currency, tx_type="Huỷ giao dịch",
                  description=description)

    if sh.excluded_event_exists(ref_code):
        print(f"[cancel] notice already applied, ref={ref_code!r}")
        return

    row_num = ctx.find_original_for_cancellation(
        amount=amount, description=description, currency=currency,
        account_id=resolved_account_id, before=tx_date_aware,
    )

    if row_num is None:
        # Most often a card payment the bank declined outright: the notice
        # arrives with no purchase behind it, and nothing moved. Recorded
        # either way — an authenticated financial event that leaves no trace is
        # the one thing this ledger exists to prevent.
        print(f"[cancel] no matching transaction for ref={ref_code!r}")
        _require_recorded(reason="cancellation_no_match", **common)
        await _notify_cancellation_unmatched(amount, currency, description)
        return

    result = ctx.cancel(row_num)
    if not result.get("ok"):
        reason = result.get("reason") or "unknown"
        if reason == "already":
            print(f"[cancel] row {row_num} was already cancelled")
            _require_recorded(reason="cancellation_already_applied", **common)
            return
        print(f"[cancel] refused row {row_num}: {reason}")
        _require_recorded(reason=f"cancellation_refused_{reason}", **common)
        await _notify_cancellation_unmatched(amount, currency, description)
        return

    _require_recorded(reason="cancellation_applied", **common)
    await _notify_cancellation_applied(row_num, result, amount, currency, description)


async def _notify_cancellation_applied(row_num, result, amount, currency, description) -> None:
    reclaimed = result.get("cashback_reclaimed") or 0
    tail = ""
    if reclaimed:
        tail = _tr("sepay.notify_cancellation_applied.1", v=sh.fmt_amount(reclaimed, currency))
    if (result.get("cashback_recomputed") is False or result.get("ledger_reapplied") is False
            or result.get("notice_unrecorded")):
        tail += _tr("sepay.notify_cancellation_applied.2")
    text = (
        _tr("sepay.notify_cancellation_applied.3", v=md_safe(description), v2=sh.fmt_amount(amount, currency), row_num=row_num, tail=tail)
    )
    await _send_tg(text)
    await _notify_zalo(
        _tr("sepay.notify_cancellation_applied.4", description=description, v=sh.fmt_amount(amount, currency), row_num=row_num)
        + (_tr("sepay.notify_cancellation_applied.5", v=sh.fmt_amount(reclaimed, currency)) if reclaimed else "")
    )


async def _cancel_on_arrival(row_num: int, *, amount: float, currency: str,
                             description: str, tx_date_aware, source_family: str) -> bool:
    """Cancel a purchase the moment it is written, if its reversal came first.

    The bank's notices can arrive out of order: the cancellation was already
    filed as unmatched when this purchase turned up. Left alone, the purchase
    would sit in the books as money spent. True when it was cancelled; False
    (the purchase is then handled as normal) when there is no waiting notice or
    the cancel did not go through.

    A notice is used once (FT-032). It is consumed in memory as soon as the
    cancel went through, with no await in between, and written down in the
    Excluded Events tab after that. Before, a failed write answered 503 with the
    notice still live in the index; the retry was a same_ref duplicate, and the
    next purchase of the same merchant and price was cancelled by the same
    notice. A failed write now only alerts the owner (a restart re-reads the
    tab, where the notice still looks unused). A cancel that raises leaves the
    notice live, so the retry (_resume_stranded_expense) finishes the job,
    unless the row already reads as cancelled: its write committed and then
    timed out, so the notice was used.
    """
    try:
        orphan = sh.find_orphan_cancellation(
            amount=amount, currency=currency, description=description,
            tx_dt=tx_date_aware,
        )
    except Exception as e:
        print(f"[cancel] orphan lookup failed row={row_num}: {e}")
        return False
    if orphan is None:
        return False

    try:
        result = ctx.cancel(row_num)
    except Exception:
        if sh.is_cancelled(sh.get_transaction_row(row_num)):
            with sh._orphan_lock:
                sh._orphan_cache["notices"].pop(orphan["ref_code"], None)
        raise
    if not result.get("ok"):
        print(f"[cancel] late cancel refused row={row_num}: {result.get('reason')}")
        return False
    with sh._orphan_lock:
        sh._orphan_cache["notices"].pop(orphan["ref_code"], None)

    if not sh.record_excluded_event(
        ref_code=f"{sh.LATE_CANCEL_REF_PREFIX}{orphan['ref_code']}",
        source=orphan["source"] or source_family,
        occurred_at=orphan["occurred_at"],
        amount=amount, currency=currency, tx_type="Huỷ giao dịch",
        reason="cancellation_applied_late", description=description,
    ):
        # The cancel stands, so a 503 would only turn the retry into a same_ref
        # duplicate. The notice below carries the "did not fully finish" line.
        result["notice_unrecorded"] = True
    print(f"[cancel] purchase row={row_num} cancelled on arrival "
          f"(notice {orphan['ref_code']!r} came first)")
    await _notify_cancellation_applied(row_num, result, amount, currency, description)
    return True


async def _notify_cancellation_unmatched(amount, currency, description) -> None:
    text = (
        _tr("sepay.notify_cancellation_unmatched.1", v=md_safe(description), v2=sh.fmt_amount(amount, currency))
    )
    await _send_tg(text)
    await _notify_zalo(
        _tr("sepay.notify_cancellation_unmatched.2", description=description, v=sh.fmt_amount(amount, currency))
    )


async def _send_tg(text: str) -> None:
    """A Telegram notice sent after the row is committed. Never raises (FT-014).

    Like noti_alerts._deliver. A transport error here used to abort every step
    after it (the picker, the categorisation and its ledger entry, the
    onboarding prompt) and answer 503; the sender's retry was then a same_ref
    duplicate, so none of it ever ran. The notice is lost either way.
    """
    try:
        await tg.send_text(text)
    except Exception as e:
        print(f"[sepay] telegram notice failed: {type(e).__name__}")


async def _notify_zalo(text: str) -> None:
    if not (ZALO_ENABLED and ZALO_CHAT_ID):
        return
    try:
        await messenger.send_text(text, channel="zalo", recipient_id=ZALO_CHAT_ID)
    except Exception as e:
        print(f"[cancel] zalo notify failed: {e}")


async def _prompt_onboarding(resolved, row_num: int) -> None:
    """Ask the owner to set up an account the bot has not seen; never raises (FT-014).

    Always the last step, after the row is committed: a failure here only loses
    this prompt, and the next transaction from that account asks again.
    """
    if resolved.status != "new_identifier":
        return
    try:
        await prompt_new_account(resolved.source_key, resolved.identifier, row_num)
        await prompt_zalo_new_account(resolved.source_key, resolved.identifier, row_num)
    except Exception as e:
        print(f"[sepay] onboarding prompt failed row={row_num}: {type(e).__name__}")


async def _append_claimed_transaction(ref_code: str, *args, **kwargs) -> int:
    """Write one transaction and settle its durable claim state.

    A timeout after Google Sheets commits is ambiguous. Re-read the exact
    reference before releasing the claim so a delivery retry cannot append a
    duplicate row during the transaction-cache TTL.
    """
    try:
        row_num = sh.append_transaction(*args, **kwargs)
    except Exception:
        committed_row = sh.find_transaction_row_by_ref(ref_code, force_refresh=True)
        if committed_row is not None:
            sh.mark_ref_committed(ref_code)
            return committed_row
        sh.mark_ref_failed(ref_code)
        raise
    sh.mark_ref_committed(ref_code)
    return row_num


async def handle_trusted_email_transaction(payload: dict):
    """Process an EMAIL_SECRET-authenticated payload without SePay credentials."""
    await _handle_transaction(payload, trusted_email=True)


async def handle_trusted_noti_transaction(payload: dict, *, as_of: datetime | None = None) -> TxOutcome:
    """Process a parsed phone notification; NOTI_SECRET was verified at the HTTP boundary.

    Like email, the payload carries no SePay credential, so it must never reach
    the SePay body-secret check: that would drop every notification as an
    unauthenticated delivery. The flag is still called `trusted_email` because it
    means "authenticated by a non-SePay secret upstream"; renaming it would
    rewrite the email and SePay call sites, which this change leaves untouched.
    Unlike the other entry points this returns the outcome, for the inbox status.

    `as_of` is when the notification was received (its Noti Inbox received_at):
    the age window is measured from it, so a reprocess days later judges the
    notification as it arrived. None means now.
    """
    return await _handle_transaction(payload, trusted_email=True, as_of=as_of)


async def handle_sepay_webhook(payload: dict, *, authenticated: bool = False):
    await _handle_transaction(payload, trusted_email=False, authenticated=authenticated)


def _api_key_from_authorization(header: str | None) -> str:
    """Extract the key from ``Authorization: Apikey <key>`` (SePay's scheme).

    SePay sends webhook credentials only in headers — never in the JSON body.
    The scheme is matched case-insensitively; any other scheme yields "".
    """
    if not header:
        return ""
    scheme, _, key = header.strip().partition(" ")
    if scheme.lower() != "apikey":
        return ""
    return key.strip()


def has_valid_sepay_secret(
    payload: dict,
    *,
    authorization: str | None = None,
    allow_unconfigured: bool = True,
) -> bool:
    """Validate a SePay delivery without logging or processing its bank data.

    The documented path is the ``Authorization: Apikey <key>`` header. A key in
    the body is still accepted so local tools (scripts/sim_webhook.py) and tests
    can post without forging headers; it is the same shared secret either way.
    """
    # secret_matches, not compare_digest on str: a non-ASCII key raised TypeError,
    # an unhandled 500 (FT-040).
    from utils import secret_matches

    if not isinstance(payload, dict):
        return False
    if not SEPAY_SECRET:
        return allow_unconfigured
    header_key = _api_key_from_authorization(authorization)
    if header_key and secret_matches(header_key, SEPAY_SECRET):
        return True
    nested_data = payload.get("data")
    nested_data = nested_data if isinstance(nested_data, dict) else {}
    incoming_secret = (
        payload.get("apikey")
        or payload.get("token")
        or payload.get("secret")
        or nested_data.get("apikey")
    )
    return secret_matches(str(incoming_secret or ""), SEPAY_SECRET)


# FT-007: the Vietnam calendar day a future_dated alert last went out. In memory,
# like the notification alerts: a restart only loosens the limit.
_future_dated_alerted_on = None


async def _alert_future_dated(source_label: str, when: datetime, today) -> None:
    """Tell the owner a dated-ahead email or notification was not recorded; at most once a day.

    Bank code and time only: the description is a payer's or a merchant's text.
    Never raises — the event is already written to Excluded Events.
    """
    global _future_dated_alerted_on
    if _future_dated_alerted_on == today:
        return
    _future_dated_alerted_on = today
    try:
        from handlers import noti_alerts       # Telegram, then Zalo when enabled
        text = _tr("tx.alert.future_dated", bank=md_safe(source_label.partition("_")[2] or "?"),
                   time=when.strftime("%H:%M %d/%m/%Y"), tab=sh.S.EXCLUDED_EVENTS)
        await noti_alerts._deliver("future_dated", text)
    except Exception as exc:
        print(f"[sepay] future_dated alert: {type(exc).__name__}")


async def _handle_transaction(payload: dict, *, trusted_email: bool,
                              authenticated: bool = False,
                              as_of: datetime | None = None) -> TxOutcome:
    # ``authenticated`` means the HTTP boundary already verified the SePay
    # credential (from the header). Re-checking the body here would reject
    # every header-authenticated delivery, since SePay puts nothing in the body.
    if not trusted_email and not authenticated and not has_valid_sepay_secret(payload):
        print("[sepay] rejected: invalid secret")
        return TxOutcome("skipped", "invalid_secret")

    data = payload.get("data") if "data" in payload else payload

    # Log only safe fields for debugging (never log full payload — contains bank data)
    print(f"[sepay] incoming: transferType={data.get('transferType')!r} "
          f"ref={data.get('referenceCode')!r}")

    # Try all known SePay field names for amount (use explicit None check to handle 0)
    raw_amount = next(
        (data[k] for k in ("transferAmount", "transfer_amount", "amount") if data.get(k) is not None),
        None
    )
    if raw_amount is None:
        print("[sepay] skipping: no amount field found")
        return TxOutcome("skipped", "no_amount")
    try:
        raw_amount_number = float(raw_amount)
    except (TypeError, ValueError):
        print(f"[sepay] skipping invalid amount={raw_amount!r}")
        return TxOutcome("skipped", "invalid_amount")
    if not math.isfinite(raw_amount_number):
        print(f"[sepay] skipping non-finite amount={raw_amount!r}")
        return TxOutcome("skipped", "non_finite_amount")
    amount = abs(raw_amount_number)

    tx_type_raw = str(data.get("transferType") or data.get("transfer_type") or data.get("type") or "").lower()

    # Determine direction: outgoing (debit) vs incoming (credit)
    is_outgoing = "out" in tx_type_raw or "debit" in tx_type_raw or raw_amount_number < 0
    is_incoming = "in" in tx_type_raw or "credit" in tx_type_raw or (not is_outgoing and raw_amount_number > 0)

    if not is_outgoing and not is_incoming:
        print(f"[sepay] skipping unknown tx type={tx_type_raw!r}")
        return TxOutcome("skipped", "unknown_type")

    # str(): every neighbouring field is coerced, and a payload with a numeric
    # description would otherwise raise on .strip() — after the webhook was
    # authenticated, so the sender retries the same bytes forever.
    description = str(data.get("description") or data.get("content") or "Không có mô tả").strip()

    # Currency: VND default cho mọi nguồn cũ (SePay luôn là VND).
    # Email parsers tự set currency đọc được (Cake: "VND"); parser ngoại tệ set của nó.
    currency = str(data.get("currency") or "VND").upper().strip() or "VND"

    raw_date = data.get("transactionDate") or data.get("transaction_date") or ""
    # The prefixes the resolver picks its extractor by, mapped by the helper the
    # dedup reads column U with, so the three cannot disagree about a payload.
    # Anything else is SePay, exactly as before.
    source_label = str(data.get("_source") or "")
    source_family = (sh.source_family(source_label)
                     if source_label.startswith(("email_", "noti_")) else "sepay")

    # Identity, strongest available first.
    #
    # SePay stamps every webhook with its own transaction id, stable across its
    # retries, and its integration guide names that field as the one to
    # deduplicate on. A bank `referenceCode` is an external value with no
    # uniqueness guarantee, and the content hash below cannot tell two
    # genuinely alike transactions apart: two coffees of the same price, on the
    # same card, in the same minute hash identically, so the second one used to
    # be swallowed as a duplicate. That was lost money, not a saved duplicate.
    legacy_ref = (
        data.get("referenceCode")
        or data.get("reference_number")
        or hashlib.md5(f"{raw_amount}|{description}|{raw_date}".encode()).hexdigest()[:16]
    )
    sepay_id = str(data.get("id") or "").strip()
    if source_family == "sepay" and sepay_id:
        ref_code = f"sepay:{sepay_id}"
    else:
        ref_code = legacy_ref
        if source_family == "sepay":
            print("[sepay] no provider id on this payload — falling back to a weak "
                  f"reference identity ({'referenceCode' if data.get('referenceCode') else 'content hash'})")

    tz = pytz.timezone(TIMEZONE)
    if raw_date:
        try:
            tx_date = datetime.fromisoformat(str(raw_date))
        except Exception:
            tx_date = datetime.now(tz)
    else:
        tx_date = datetime.now(tz)

    tx_type_label = "Tiền vào" if is_incoming else "Tiền ra"

    # A provider replays history when its webhook is first registered, and that
    # history is not this installation's to record. INGESTION_START_AT states
    # where ownership begins; without it, the older age windows stand in as the
    # bootstrap guard.
    #
    # Either way the boundary is not replay protection — the claim ledger is —
    # and whatever is declined is written down. An acknowledged financial event
    # that leaves nothing behind is money that vanished without a trace.
    now = datetime.now(tz)
    if tx_date.tzinfo is None:
        tx_date_aware = tz.localize(tx_date)
    else:
        tx_date_aware = tx_date.astimezone(tz)

    # When the event was received: `as_of` for a notification (its Noti Inbox
    # received_at), so a reprocess of a stored notification days later judges it
    # as it arrived; else now. Naive is Vietnam time; never later than now.
    reference = now
    if as_of is not None:
        reference = min(tz.localize(as_of) if as_of.tzinfo is None else as_of.astimezone(tz), now)

    excluded_reason = ""
    if INGESTION_START_AT:
        start_at = _parse_ingestion_start(tz)
        if start_at is not None and tx_date_aware < start_at:
            excluded_reason = "before_ingestion_start"
    else:
        # A phone sends a notification late when it was offline, so noti has its
        # own window rather than SePay's minutes.
        if source_family == "email":
            max_age_minutes = EMAIL_TX_MAX_AGE_MINUTES
        elif source_family == "noti":
            max_age_minutes = NOTI_TX_MAX_AGE_MINUTES
        else:
            max_age_minutes = TX_MAX_AGE_MINUTES
        age_minutes = (reference - tx_date_aware).total_seconds() / 60
        if age_minutes > max_age_minutes:
            excluded_reason = "older_than_max_age"

    # FT-007: an email or a notification takes its date from text, and nothing
    # bounded it from above. A cancellation dated ahead waited as an orphan and
    # cancelled the next real purchase it matched; a mail dated next month was
    # booked there. Past the push path's clock tolerance it is written down and
    # goes no further. SePay's date is the provider's own.
    from handlers.parse_utils import POSTED_AT_MAX_AHEAD
    if (not excluded_reason and source_family in ("email", "noti")
            and tx_date_aware - reference > POSTED_AT_MAX_AHEAD):
        excluded_reason = "future_dated"
    # FT-006: main._process_email marks a mail Gmail did not authenticate for
    # its From domain (EMAIL_AUTH_MODE=enforce): written down, never recorded or
    # applied, a forged cancellation included.
    if source_family == "email" and data.get("_auth_rejected"):
        excluded_reason = "email_auth_failed"

    if excluded_reason:
        print(f"[sepay] excluding tx: {excluded_reason} ref={ref_code!r}")
        _require_recorded(
            ref_code=ref_code, source=source_family,
            occurred_at=tx_date_aware.strftime("%Y-%m-%d %H:%M:%S"),
            amount=amount, currency=currency, tx_type=tx_type_label,
            reason=excluded_reason, description=description,
        )
        if excluded_reason == "future_dated":
            await _alert_future_dated(source_label, tx_date_aware, now.date())
        return TxOutcome("excluded", excluded_reason)

    # ─── A cancellation reverses a row; it does not add one ──────
    if str(data.get("_event_kind") or "").strip() == "cancellation":
        await _handle_cancellation(
            ref_code=ref_code, source_family=source_family,
            amount=amount, currency=currency, description=description,
            tx_date_aware=tx_date_aware, resolved_account_id=resolved_account_id_for_cancel(data),
        )
        return TxOutcome("cancellation")

    month_key = sh.fmt_month(tx_date)

    # ─── Account resolution ──────────────────────────────────
    # Returns matched | new_identifier | no_identifier (plan §4.2). The
    # Transactions row is always written; only the ping-for-onboarding
    # behavior differs. Resolved BEFORE the dedup, which needs the account to
    # tell two cards' purchases apart (FT-015). Sync and cached: no await.
    resolved = resolve_account(data)
    resolved_account_id = resolved.account_id or ""
    # What every decline below writes to Excluded Events beside its ref and reason.
    declined = dict(source=source_family, occurred_at=tx_date_aware.strftime("%Y-%m-%d %H:%M:%S"),
                    amount=amount, currency=currency, tx_type=tx_type_label,
                    description=description)
    after_append = dict(amount=amount, currency=currency, description=description,
                        tx_date=tx_date, tx_date_aware=tx_date_aware,
                        source_family=source_family, month_key=month_key, resolved=resolved)

    # ─── Fuzzy dedup: pair one spend that arrived from two sources ──
    if sh.find_recent_duplicate(amount, tx_type_label, raw_date, currency=currency,
                                source=source_family, account_id=resolved_account_id):
        print(f"[dedup] skipped cross-source duplicate: {currency} "
              f"{tx_type_label} ref={ref_code!r}")
        _require_recorded(ref_code=ref_code, reason="cross_source_duplicate", **declined)
        return TxOutcome("duplicate", "cross_source")

    # Claim immediately before a financial write. Every authenticated source
    # must retry if this state cannot be made durable; acknowledging a SePay
    # failure here would lose a real transaction just as surely as email would.
    # A retry that spans the identity upgrade carries the new key for a row
    # written under the old one. Check the old key too, or the same transaction
    # is written twice. SEPAY_LEGACY_REF_LOOKUP: off by default now (FT-029).
    #
    # A same_ref drop is written down too (FT-029): an event that merely shares
    # the reference (a bank ref found in a memo, two identical Cake mails in one
    # minute) left no trace at all. Best-effort: the row exists, so a trace that
    # cannot be written must not turn a plain retry into a 503.
    if (SEPAY_LEGACY_REF_LOOKUP and legacy_ref != ref_code
            and sh.find_transaction_row_by_ref(legacy_ref) is not None):
        print(f"DEBUG: already written under its pre-upgrade reference {legacy_ref!r}, "
              f"now {ref_code!r} — ignoring")
        _trace_same_ref_drop(ref_code, declined)
        return TxOutcome("duplicate", "same_ref")

    if sh.tx_exists(ref_code):
        print(f"DEBUG: duplicate webhook ignored, ref_code={ref_code!r}")
        if not is_incoming:
            await _resume_stranded_expense(ref_code, **after_append)
        _trace_same_ref_drop(ref_code, declined)
        return TxOutcome("duplicate", "same_ref")

    # ─── INCOMING (Tiền vào) ──────────────────────────────────
    if is_incoming:
        row_num = await _append_claimed_transaction(
            ref_code,
            tx_date, description, amount, ref_code, month_key,
            tx_type="Tiền vào",
            currency=currency,
            account_id=resolved_account_id,
            ledger_tx_type="income",
            account_source_key=resolved.source_key or "",
        )

        # FT-014: nothing below may raise. The row is committed, and an income
        # row stays unconfirmed by design, so a retry cannot tell it was never
        # announced and does not re-run this. The buckets serve only the
        # welcome here; the next expense bootstraps the month if this fails.
        try:
            buckets, created = await _ensure_buckets(month_key)
        except Exception as e:
            print(f"[sepay] month buckets not ready (welcome skipped): {type(e).__name__}")
            created = 0

        if created > 0:
            await _send_tg(
                _tr("sepay.handle_transaction.1", created=created)
            )
            if ZALO_ENABLED and ZALO_CHAT_ID:
                try:
                    await messenger.send_text(
                        _tr("sepay.handle_transaction.2", created=created),
                        channel="zalo", recipient_id=ZALO_CHAT_ID,
                    )
                except Exception as e:
                    print(f"[zalo] welcome error: {e}")

        # Income notification: NO category picker. Project goal is tracking
        # expenses per account/card — income just needs to land in the
        # Transactions sheet and surface in /report's per-account Vào/Net
        # line. Forcing the user to tap 'Bỏ qua' on every salary/refund tx
        # was noise; income categorization (Salary/Refund/Gift breakdown)
        # is out of scope for the tracking goal.
        await _send_tg(
            _tr("sepay.handle_transaction.3", v=sh.fmt_amount(amount, currency), v2=_account_line_tg(resolved_account_id), v3=md_safe(description))
        )

        # If the user already flagged the matching outgoing leg as a move between
        # their own accounts, pair this incoming leg with it. Failing that, the strict
        # auto-detection (own_transfer.auto_pair) may pair it with a still-uncategorized
        # outgoing row; it asks for an Undo button because a wrong guess hides income.
        try:
            from handlers import own_transfer as ot
            paired = ot.pair_incoming_if_flagged(row_num)
            if paired:
                await tg.send_text(ot.incoming_paired_text(paired))
            else:
                await _notify_auto_transfer(ot.auto_pair(row_num))
        except Exception as e:
            print(f"[own_transfer] incoming pairing error row={row_num}: {e}")

        # Parallel Zalo notification (income = info only, no category picker)
        if ZALO_ENABLED and ZALO_CHAT_ID:
            try:
                await messenger.send_text(
                    _tr("sepay.handle_transaction.4", v=sh.fmt_amount(amount, currency), v2=_account_line_plain(resolved_account_id), description=description),
                    channel="zalo",
                    recipient_id=ZALO_CHAT_ID,
                )
            except Exception as e:
                print(f"[zalo] income notification error: {e}")

        # Account onboarding prompt comes AFTER the tx notification so the
        # user sees the tx first, then the setup ask.
        await _prompt_onboarding(resolved, row_num)
        return TxOutcome("recorded")

    # ─── OUTGOING (Tiền ra) ───────────────────────────────────
    row_num = await _append_claimed_transaction(
        ref_code,
        tx_date, description, amount, ref_code, month_key,
        currency=currency,
        account_id=resolved_account_id,
        ledger_tx_type="expense",
        account_source_key=resolved.source_key or "",
    )
    return await _follow_up(ref_code, row_num, **after_append)


# FT-014: what this process knows about each expense's follow-up (_after_expense_append), by
# ref. In memory only: after a restart a retry costs one Transactions read to find out.
_followups: dict = {}             # ref -> resumes started, or _FOLLOWUP_DONE once it returned
_followups_running: set = set()   # refs whose follow-up is awaiting something right now
_FOLLOWUP_DONE = -1
_RESUME_LIMIT = 3
_FOLLOWUPS_KEPT = 1000            # beyond this the oldest entries are forgotten


def _note_followup(ref_code: str, value: int) -> None:
    _followups.pop(ref_code, None)            # re-inserted last, so the first key is the oldest
    _followups[ref_code] = value
    if len(_followups) > _FOLLOWUPS_KEPT:
        del _followups[next(iter(_followups))]


async def _follow_up(ref_code: str, row_num: int, **after_append) -> TxOutcome:
    """_after_expense_append, tracked by ref: running while it awaits, done once it returned."""
    _followups_running.add(ref_code)
    try:
        outcome = await _after_expense_append(row_num, **after_append)
    finally:
        _followups_running.discard(ref_code)
    _note_followup(ref_code, _FOLLOWUP_DONE)
    return outcome


async def _resume_stranded_expense(ref_code: str, **after_append) -> None:
    """Finish the follow-up of an expense row an earlier attempt wrote but never showed (FT-014).

    The claim commits right after the append, so a failure later in
    _after_expense_append (a Sheets read for the picker, the state write, the
    categorisation, a refused picker) answers 503 and the sender's retry arrives
    here as a same_ref duplicate. It used to return at once: no picker, never
    confirmed, never in the Account Ledger. Decided in this order:

    1. its follow-up is still running here (a slow picker send the sender
       timed out on): TransactionClaimInProgressError, so a 503 and a later
       retry; a 200 would be final if that first attempt then failed;
    2. the row is confirmed, cancelled, a transfer, a card payment or income
       (read from the row), or the live picker or in the queue: handled, 200;
    3. a resume that fails before its last try: re-raised, so a 503 and a retry;
    4. a resume that fails on its last try (_RESUME_LIMIT): 200, and the owner
       is told once; a failure that repeats must not re-run every step and
       spend quota for as long as the sender retries (Apps Script: a week);
    5. a resume that succeeds: 200.

    Done or given up here: 200 with no Sheets call. Only the resume itself
    spends a try or alerts; a failure before it (the state read) just raises.
    Only the same expense is resumed (direction, amount, currency, and the
    account when both sides have one), with the row's own memo and date: an
    event that merely shares the reference must not run its keyword rules here.
    """
    tries = _followups.get(ref_code, 0)
    if tries == _FOLLOWUP_DONE or tries >= _RESUME_LIMIT:
        return
    if ref_code in _followups_running:                                                # 1
        raise sh.TransactionClaimInProgressError("its follow-up is still running")
    row_num = sh.find_transaction_row_by_ref(ref_code)   # cached rows: usually no Sheets call
    if row_num is None:
        return
    row = sh._get_tx_rows()[row_num - 2]
    row_account = str(row[16] if len(row) > 16 else "").strip()
    new_account = after_append["resolved"].account_id or ""
    try:
        same_expense = (len(row) > 7 and row[6] == "Tiền ra"
                        and abs(sh._parse_amount(row[7]) - after_append["amount"]) < 1
                        and sh.row_currency(row) == after_append["currency"]
                        and (not row_account or not new_account or row_account == new_account))
    except (ValueError, TypeError):
        same_expense = False
    if not same_expense:
        return
    if (sh.is_confirmed(row) or sh.is_cancelled(row)                                  # 2, from the row
            or str(row[17] if len(row) > 17 else "").strip() in ("transfer", "cc_payment", "income")):
        _note_followup(ref_code, _FOLLOWUP_DONE)
        return
    state = sh.get_state(CHAT_ID) or {}
    queued = {state.get("row_num")}
    queued.update(q.get("row_num") for q in state.get("pending_tx_queue") or [] if isinstance(q, dict))
    if row_num in queued:                                                             # 2, shown already
        _note_followup(ref_code, _FOLLOWUP_DONE)
        return
    row_dt = sh._parse_local_datetime(row[1]) or after_append["tx_date_aware"]
    print(f"[sepay] row={row_num} was written but never put in front of the owner: resuming")
    try:                                                                              # 5: _follow_up marks it done
        await _follow_up(ref_code, row_num, **{**after_append, "description": row[5], "tx_date": row_dt,
                                               "tx_date_aware": row_dt, "month_key": sh.fmt_month(row_dt)})
    except Exception as e:
        print(f"[sepay] resume {tries + 1}/{_RESUME_LIMIT} failed row={row_num}: {type(e).__name__}")
        if tries + 1 < _RESUME_LIMIT:                                                 # 3
            _note_followup(ref_code, tries + 1)
            raise
        _note_followup(ref_code, _RESUME_LIMIT)                                       # 4
        await _alert_followup_failed(row_num, row)


async def _alert_followup_failed(row_num: int, row: list) -> None:
    """Tell the owner, once per ref, that a recorded expense never reached them (FT-014).

    The row's own memo and amount: the delivery that gave up may be another
    event that only shares the reference.
    """
    try:
        text = _tr("sepay.followup_failed", row=row_num, description=md_safe(row[5]),
                   amount=sh.fmt_amount(sh._parse_amount(row[7]), sh.row_currency(row)))
    except Exception as e:
        print(f"[sepay] follow-up alert not built row={row_num}: {type(e).__name__}")
        return
    await _send_tg(text)


async def _after_expense_append(row_num: int, *, amount: float, currency: str, description: str,
                                tx_date, tx_date_aware, source_family: str, month_key: str,
                                resolved) -> TxOutcome:
    """Everything a new expense row goes through once it is written.

    Also re-run by _resume_stranded_expense, so each step must be safe to
    repeat (FT-014): a failure raises (503), and the retry finishes the job.
    Notices go through _send_tg and never raise; the picker send does, and so
    does a picker Telegram refused, because until the picker is out and its
    state saved the row is not in front of the owner.
    """
    resolved_account_id = resolved.account_id or ""

    # ── Its reversal may already have arrived ─────────────────
    # Before the transfer pairing, cashback and the category picker: a purchase
    # the bank already gave back is not spending, so none of those apply.
    if await _cancel_on_arrival(
            row_num, amount=amount, currency=currency, description=description,
            tx_date_aware=tx_date_aware, source_family=source_family):
        await _prompt_onboarding(resolved, row_num)
        return TxOutcome("cancellation", "cancelled_on_arrival")

    # ── Own-account transfer, detected automatically ──────────
    # The incoming half may already be here (it arrived first). Done BEFORE
    # cashback and the category picker: a transfer is neither a purchase nor
    # something to categorize. Strict rules live in own_transfer.auto_pair.
    try:
        from handlers import own_transfer as ot
        auto = ot.auto_pair(row_num)
    except Exception as e:
        print(f"[own_transfer] outgoing auto pairing error row={row_num}: {e}")
        auto = None
    if auto:
        await _notify_auto_transfer(auto)
        await _prompt_onboarding(resolved, row_num)
        return TxOutcome("recorded")

    # ── Cashback (credit cards only) ──────────────────────────
    # Computed here — right after the outgoing append + account resolve, BEFORE
    # the auto-categorize branch returns early — so it runs exactly once for
    # every credit expense regardless of the picker/auto-cat path. MCC-only, no
    # budget-category dependency. compute_and_record_cashback self-guards
    # (credit + active config + VND + amount>0); a non-credit/unconfigured
    # account yields no note. Never let a cashback error block the tx write.
    await _maybe_notify_cashback(resolved_account_id, row_num)

    buckets, created = await _ensure_buckets(month_key)

    if created > 0:
        await _send_tg(
            _tr("sepay.handle_transaction.5", created=created)
        )
        if ZALO_ENABLED and ZALO_CHAT_ID:
            try:
                await messenger.send_text(
                    _tr("sepay.handle_transaction.6", created=created),
                    channel="zalo", recipient_id=ZALO_CHAT_ID,
                )
            except Exception as e:
                print(f"[zalo] welcome error: {e}")

    # ── Auto-categorize via keyword rule (if any rule matches) ──
    matched = sh.match_keyword_rule(description)
    if matched:
        bucket_exists = any(b["id"] == matched["bucket_id"] for b in buckets)
        if bucket_exists:
            await _auto_categorize(
                row_num=row_num,
                bucket_id=matched["bucket_id"],
                sub_label=matched["sub_label"],
                matched_keyword=matched["keyword"],
                amount=amount,
                description=description,
                tx_date=tx_date,
                tx_direction="out",
                currency=currency,
                account_id=resolved_account_id,
            )
            await _prompt_onboarding(resolved, row_num)
            return TxOutcome("recorded")
        else:
            # Keyword matched but category was deleted — notify user
            old_name = sh.bucket_label(matched["bucket_id"]) or matched["bucket_id"]
            await _send_tg(
                _tr("sepay.handle_transaction.7", v=matched['keyword'], old_name=old_name)
            )
            if ZALO_ENABLED and ZALO_CHAT_ID:
                try:
                    await messenger.send_text(
                        _tr("sepay.handle_transaction.8", v=matched['keyword'], old_name=old_name),
                        channel="zalo", recipient_id=ZALO_CHAT_ID,
                    )
                except Exception as e:
                    print(f"[zalo] keyword-deleted warning error: {e}")

    # ── Don't clobber a flow the user is mid-typing ───────────
    # Multi-step text inputs would lose the user's work if this webhook
    # overwrote the state. Queue the tx instead; /pending drains the queue.
    existing_state = sh.get_state(CHAT_ID) or {}
    existing_step = existing_state.get("step", "")
    # Only the transaction picker itself may be interrupted, and even then the
    # new transaction is queued rather than shown — see below. Everything else
    # is a step the user is part-way through, so it is protected.
    #
    # This deliberately lists what may be REPLACED rather than what must be
    # protected. The allow-list this replaces had already rotted: it was
    # written before /manage grew an editable daily cap, and
    # "await_manage_daily_cap" was never added to it, so a webhook arriving
    # while the user typed a cap silently threw the flow away. A deny-list
    # cannot rot that way — a new step is protected the day it is added. The
    # Zalo side has always worked this way.
    _REPLACEABLE_STEPS = ("await_parent", "await_sub")
    # Built before the branch below: the Zalo picker needs the same bucket
    # choices whether or not the Telegram side is mid-flow. Previously this was
    # only bound in the else-branch, so a mid-flow Telegram user silently lost
    # the Zalo picker (UnboundLocalError swallowed by the except below).
    frequent = sh.get_frequent_categories(3)
    buttons = tg.build_bucket_buttons(buckets, f"p_{row_num}", include_new=True,
                                      frequent_ids=frequent, include_transfer=True)

    queue_item = {
        "row_num": row_num,
        "amount": amount,
        "currency": currency,
        "description": description,
        "tx_direction": "out",
        "tx_date": tx_date.isoformat() if hasattr(tx_date, "isoformat") else str(tx_date),
    }

    if existing_step:
        # Mid-flow, including mid-picker. Replacing the state under a live
        # picker left the buttons on screen pointing at a row whose amount,
        # date and currency had just been overwritten by this transaction, and
        # _finalize reads those from the state — so tapping the old picker
        # logged the right category against the wrong amount, and destroyed
        # this transaction's own flow on the way out.
        # A copy: get_state hands out the cached dict, and appending to its
        # list in place made a failed set_state look queued to the retry
        # (_resume_stranded_expense, FT-014) while the sheet never got it.
        pending = list(existing_state.get("pending_tx_queue") or [])
        already = {existing_state.get("row_num")}
        already.update(q.get("row_num") for q in pending if isinstance(q, dict))
        if row_num not in already:
            pending.append(queue_item)
        sh.set_state(CHAT_ID, {**existing_state, "pending_tx_queue": pending})
        hint = (_tr("sepay.handle_transaction.9")
                if existing_step in _REPLACEABLE_STEPS
                else _tr("sepay.handle_transaction.10"))
        await _send_tg(
            _tr("sepay.handle_transaction.11", v=sh.fmt_amount(amount, currency), v2=_account_line_tg(resolved_account_id), v3=md_safe(description), hint=hint)
        )
    else:
        picker_state = {
            "step": "await_parent",
            "row_num": row_num,
            "amount": amount,
            "currency": currency,
            "description": description,
            "tx_direction": "out",
            "tx_date": tx_date.isoformat() if hasattr(tx_date, "isoformat") else str(tx_date),
            "pending_tx_queue": existing_state.get("pending_tx_queue") or [],
        }
        sent = await tg.send_with_buttons(
            _tr("sepay.handle_transaction.12", v=sh.fmt_amount(amount, currency), v2=_account_line_tg(resolved_account_id), v3=md_safe(description)),
            buttons,
        )
        # telegram_api answers a refusal (429, a bad button) instead of raising.
        # Saving the state then left a picker the owner never saw as the live one,
        # and the retry skipped the row as already shown (FT-014): fail instead.
        if isinstance(sent, dict) and not sent.get("ok"):
            raise RuntimeError("Telegram refused the category picker")
        # Kept so the picker can be retired if this turns out to be the first half
        # of a transfer between the user's own accounts (_retire_stale_picker).
        # Written in the same single state write as before: no extra Sheets call.
        try:
            picker_id = sent["result"]["message_id"]
            if isinstance(picker_id, int):
                picker_state["picker_msg_id"] = picker_id
        except Exception:
            pass
        sh.set_state(CHAT_ID, picker_state)

    # Parallel Zalo: send numbered category picker + set state for reply
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            zalo_state_key = f"zalo:{ZALO_CHAT_ID}"
            # Build bucket map for Zalo numbered selection
            bucket_map = messenger.buttons_to_bucket_map(buttons)
            item = {
                "row_num": row_num,
                "amount": amount,
                "currency": currency,
                "description": description,
                "tx_direction": "out",
                "tx_date": tx_date.isoformat() if hasattr(tx_date, "isoformat") else str(tx_date),
                "buckets": bucket_map,
            }
            existing = sh.get_state(zalo_state_key) or {}
            existing_step = str(existing.get("step") or "")
            if existing_step == "await_zalo_parent" and existing.get("row_num"):
                queue = existing.get("queue") if isinstance(existing.get("queue"), list) else []
                pending_rows = {existing.get("row_num")}
                pending_rows.update(q.get("row_num") for q in queue if isinstance(q, dict))
                if row_num not in pending_rows:
                    queue.append(item)
                    sh.set_state(zalo_state_key, {**existing, "queue": queue})
                await messenger.send_text(
                    _tr("sepay.handle_transaction.13", v=sh.fmt_amount(amount, currency), v2=_account_line_plain(resolved_account_id), description=description),
                    channel="zalo",
                    recipient_id=ZALO_CHAT_ID,
                )
            elif existing_step:
                # User is mid-flow (manage/allocate/keywords/... — every Zalo
                # flow is a text state machine, so overwriting it here would
                # destroy their in-progress work, exactly the clobber the
                # Telegram side fixed with pending_tx_queue). Park the tx in
                # the durable Zalo queue instead; /pending drains it.
                zq.park(ZALO_CHAT_ID, item)
                await messenger.send_text(
                    _tr("sepay.handle_transaction.14", v=sh.fmt_amount(amount, currency), v2=_account_line_plain(resolved_account_id), description=description),
                    channel="zalo",
                    recipient_id=ZALO_CHAT_ID,
                )
            else:
                await messenger.send_with_buttons(
                    _tr("sepay.handle_transaction.15", v=sh.fmt_amount(amount, currency), v2=_account_line_plain(resolved_account_id), description=description),
                    buttons,
                    channel="zalo",
                    recipient_id=ZALO_CHAT_ID,
                )
                sh.set_state(zalo_state_key, {
                    "step": "await_zalo_parent",
                    **item,
                    "queue": [],
                })
        except Exception as e:
            print(f"[zalo] category picker error: {e!r}")
            import traceback; traceback.print_exc()

    # Account onboarding prompt AFTER the tx notification — see incoming
    # branch for rationale.
    await _prompt_onboarding(resolved, row_num)
    return TxOutcome("recorded")


async def _maybe_notify_cashback(account_id: str, row_num: int):
    """Compute + record cashback for a credit-card expense. Best-effort:
    any failure is logged and swallowed so the transaction itself is never affected.

    Known MCC: cashback is computed silently — the compact line will be
    appended to the budget feedback message by transaction._finalize.
    Unknown MCC: asks user to pick via inline keyboard (learn flow).
    Gate activation: sends a standalone celebration message.
    """
    if not account_id:
        return
    acc = sh.find_account_by_id(account_id)
    if not acc or acc.get("type") != "credit":
        return
    try:
        result = sh.recompute_cashback_for_tx(row_num)
    except Exception:
        import logging
        logging.exception("[cashback] compute failed for row %s", row_num)
        return

    lines = result.get("lines", [])

    # Check if ALL lines are unknown/not-eligible (no real cashback computed)
    only_unknown = all(
        l.get("reason") in ("mcc_unknown", "mcc_not_eligible")
        for l in lines
    ) if lines else False

    if only_unknown:
        # Ask user instead of silently skipping
        await _ask_cashback_learn(account_id, row_num)
        return

    # Gate activation: standalone celebration (only fires once per cycle)
    if result.get("gate_just_opened"):
        gate_msg = _tr("sepay.maybe_notify_cashback.1")
        await _send_tg(gate_msg)
        if ZALO_ENABLED and ZALO_CHAT_ID:
            try:
                await messenger.send_text(gate_msg, channel="zalo", recipient_id=ZALO_CHAT_ID)
            except Exception as e:
                print(f"[zalo] gate note error: {e}")

    # Known MCC: cashback data is in the ledger. The compact line will be
    # appended to the budget message by _finalize → _get_cashback_line().
    # No separate message needed.


async def _ask_cashback_learn(account_id: str, row_num: int):
    """Ask user to classify an unknown-MCC transaction directly with MCC picker.

    Builds MCC buttons DYNAMICALLY from cashback rules for the card (U4),
    so adding a new rule auto-appears here.
    Shows buttons + 'Không hoàn' in ONE set (1 tap).
    Checks exclusion list first to avoid re-asking patterns already declined.
    """
    try:
        tx_row = sh.get_transaction_row(row_num)
        description = tx_row[5] if len(tx_row) > 5 else ""
        amount = sh._parse_amount(tx_row[7]) if len(tx_row) > 7 else 0

        if not description:
            return

        # Check exclusion list — user previously said "no" for this pattern
        if sh.is_mcc_excluded(description):
            # The description is the raw bank memo — merchant, and sometimes
            # the counterparty name. The row number is enough to trace this.
            print(f"[cashback] excluded pattern match for row {row_num}")
            return

        # Also check if MCC map already covers this (race condition guard)
        if sh.match_mcc(description):
            return

        acc = sh.find_account_by_id(account_id)
        card_name = acc.get("name", account_id) if acc else account_id
        desc_short = description[:35] + ("…" if len(description) > 35 else "")

        # The template puts the merchant in a code span (FT-027): outside one, a
        # descriptor such as WWW.SHOP-X.COM rendered as a live link.
        msg = (
            _tr("sepay.ask_cashback_learn.1", v=md_safe(card_name), v2=md_safe(desc_short), v3=sh.fmt_amount(amount))
        )

        # Build MCC buttons dynamically from this card's cashback rules
        from handlers.cashback import _get_mcc_choices
        choices = _get_mcc_choices(account_id)
        if not choices:
            # No rules configured yet — nothing to show
            return
        # Build 2 buttons per row + "Không hoàn" at the end
        buttons = []
        row_buf = []
        for mcc, label in choices:
            row_buf.append({
                "text": label,
                "callback_data": f"cb_learn_mcc_{row_num}_{mcc}",
            })
            if len(row_buf) == 2:
                buttons.append(row_buf)
                row_buf = []
        if row_buf:
            buttons.append(row_buf)
        buttons.append([{"text": _tr("sepay.ask_cashback_learn.2"), "callback_data": f"cb_learn_no_{row_num}"}])

        await tg.send_with_buttons(msg, buttons)

        # ── Zalo: numbered MCC learn picker ──
        # Skipped when the Zalo user is mid-flow — setting the learn state
        # would clobber whatever they're typing. The Telegram picker (inline
        # buttons, stateless) still asks, and the MCC stays learnable later.
        if ZALO_ENABLED and ZALO_CHAT_ID:
            try:
                zalo_state_key = f"zalo:{ZALO_CHAT_ID}"
                if (sh.get_state(zalo_state_key) or {}).get("step"):
                    print("[zalo] cashback learn picker skipped (user mid-flow)")
                else:
                    zalo_lines = [
                        f"{card_name} · {desc_short}",
                        _tr("sepay.ask_cashback_learn.3", v=sh.fmt_amount(amount)),
                        "",
                        _tr("sepay.ask_cashback_learn.4"),
                    ]
                    # ``choices`` is [(mcc, "emoji name"), ...] — the same list the
                    # Telegram buttons were built from. This block used to iterate
                    # an undefined ``rules`` with an unimported emoji map, so it
                    # raised NameError on every call and the except below hid it.
                    rule_list = []
                    for i, (mcc, label) in enumerate(choices, 1):
                        zalo_lines.append(f"{i}. {label}")
                        rule_list.append({"mcc": mcc, "name": label})
                    zalo_lines.append(_tr("sepay.ask_cashback_learn.5"))
                    zalo_lines.append(_tr("sepay.ask_cashback_learn.6"))

                    await messenger.send_text(
                        "\n".join(zalo_lines),
                        channel="zalo", recipient_id=ZALO_CHAT_ID,
                    )
                    sh.set_state(zalo_state_key, {
                        "step": "await_zalo_cb_learn_mcc",
                        "row_num": row_num,
                        "account_id": account_id,
                        "rules": rule_list,
                    })
            except Exception as e:
                print(f"[zalo] cashback learn picker error: {e!r}")
                import traceback; traceback.print_exc()
    except Exception as e:
        print(f"[cashback] ask_learn error row={row_num}: {e}")



async def _notify_auto_transfer(outcome) -> None:
    """Tell the user a transfer between their own accounts was detected.

    Telegram gets an Undo button (it points at the outgoing leg); Zalo gets the
    plain text. A failed send never breaks the webhook.
    """
    if not outcome:
        return
    from handlers import own_transfer as ot
    # The incoming half just arrived and found its outgoing half: that half may
    # still be showing a category picker, which is now pointless.
    if outcome.out_row and outcome.out_row != outcome.row_num:
        await _retire_stale_picker(outcome)
    try:
        await tg.send_with_buttons(ot.auto_paired_text(outcome), ot.undo_keyboard(outcome))
    except Exception as e:
        print(f"[own_transfer] auto-pair telegram notice error: {e}")
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(
                ot.auto_paired_text(outcome), channel="zalo", recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[zalo] auto-pair notice error: {e}")


async def _retire_stale_picker(outcome) -> None:
    """The outgoing leg was paired AFTER its category picker went out: take it down.

    The outgoing half of a transfer always arrives first in some orders, and the
    bot cannot know a matching incoming half is coming, so it asks "which
    category?". Once the other half arrives and the pair is made, that question
    is moot: no category is needed, and tapping the old buttons would relabel a
    transfer as spending. So the picker is edited into a one-line note with no
    buttons and its flow state is cleared (queued transactions are kept).
    Best-effort: any failure only leaves the old picker where it was.
    """
    from i18n.core import t
    out_row = outcome.out_row
    try:
        state = sh.get_state(CHAT_ID) or {}
        queue = state.get("pending_tx_queue") or []
        kept = [q for q in queue if not (isinstance(q, dict) and q.get("row_num") == out_row)]
        if state.get("step") == "await_parent" and state.get("row_num") == out_row:
            picker_id = state.get("picker_msg_id")
            # The explicit key replaces the queue: clear_state would carry the old
            # one, out_row included (FT-017), and an empty `kept` was never written.
            sh.set_state(CHAT_ID, {"pending_tx_queue": kept})
            if isinstance(picker_id, int):
                await tg.edit_message(
                    picker_id,
                    t("xfer.picker_retired", label=t("xfer.label"),
                      amount=sh.fmt_amount(outcome.amount, outcome.currency)),
                    inline_keyboard=[],
                )
            if kept:
                await tg.send_text(t("xfer.pending_left", count=len(kept)))
        elif len(kept) != len(queue):
            sh.set_state(CHAT_ID, {**state, "pending_tx_queue": kept})
    except Exception as e:
        print(f"[own_transfer] could not retire picker row={out_row}: {e}")


def _account_name(account_id: str) -> str:
    """Display name of the account a transaction belongs to; a stable fallback
    when it is not known yet (the onboarding prompt that follows asks for it)."""
    acc = sh.find_account_by_id(account_id) if account_id else None
    from i18n.core import t
    return (acc or {}).get("name") or t("acct.unknown")


def _account_line_tg(account_id: str) -> str:
    return f"🏦 {md_safe(_account_name(account_id))}\n"


def _account_line_plain(account_id: str) -> str:
    return f"🏦 {_account_name(account_id)}\n"


async def _auto_categorize(
    *,
    row_num: int,
    bucket_id: str,
    sub_label: str,
    matched_keyword: str,
    amount: float,
    description: str,
    tx_date,
    tx_direction: str,
    currency: str = "VND",
    account_id: str = "",
):
    """Finalize a transaction automatically when a keyword rule matched.

    Delegates to transaction._finalize (the category, the Account Ledger entry,
    the budget feedback + 'Sai mục?' button), then sends a brief
    'Auto-categorized' notice so the user knows which keyword fired and can
    verify the bot picked the right bucket.
    """
    # Local import to avoid any circular-import risk between sepay <-> transaction
    from handlers.transaction import _apply_ledger_for_row, _finalize

    sign = "+" if tx_direction == "in" else "-"
    bucket_name = sh.bucket_label(bucket_id)
    sub_disp = f" · {sub_label}" if sub_label else ""

    notice = (
        f"🤖 {sign}{sh.fmt_amount(amount, currency)} → "
        f"*{bucket_name}*{sub_disp} (`{matched_keyword}`)\n"
        f"{_account_line_tg(account_id).rstrip()}"
    )

    # Pass tx data directly — do NOT write it into BOT_STATE. Overwriting
    # state here used to clobber whatever the user was mid-typing (keyword,
    # rename, budget amount, ...) AND drop the pending_tx_queue whenever an
    # auto-categorized tx arrived at the wrong moment.
    tx_info = {
        "amount": amount,
        "currency": currency,
        "description": description,
        "tx_direction": tx_direction,
        "tx_date": tx_date.isoformat() if hasattr(tx_date, "isoformat") else str(tx_date),
    }
    # FT-014: finalized BEFORE the notice. A Telegram timeout on the notice used
    # to raise after the row was committed; the retry was a same_ref duplicate,
    # so the row was never categorised and never reached the Account Ledger.
    try:
        await _finalize(row_num, bucket_id, sub_label, message_id=None, tx_info=tx_info)
    except Exception as e:
        # _finalize confirms the row first; what fails after that (its budget
        # feedback is a Telegram send) must not answer 503: the retry would find
        # the row confirmed and do nothing, so the notice and prompt were lost.
        if not sh.is_confirmed(sh.get_transaction_row(row_num)):
            raise
        print(f"[sepay] row={row_num} categorised; its feedback failed: {type(e).__name__}")
        # A confirm that committed and then timed out raised before the ledger
        # write. Column T makes this a no-op when the ledger is already applied.
        try:
            _apply_ledger_for_row(row_num)
        except Exception as ledger_error:
            print(f"[sepay] ledger write error row={row_num}: {type(ledger_error).__name__}")

    await _send_tg(notice)

    # Parallel Zalo notification (auto-cat = info only, no picker needed)
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(
                f"🤖 {sign}{sh.fmt_amount(amount, currency)} → {bucket_name}{sub_disp} ({matched_keyword})\n"
                f"{_account_line_plain(account_id).rstrip()}",
                channel="zalo",
                recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[zalo] auto-cat notification error: {e}")

    # Telegram gets the final "Logged + monthly total" summary from
    # transaction._finalize. Zalo needs the same follow-up explicitly because
    # it does not share Telegram's inline-button response path.
    if ZALO_ENABLED and ZALO_CHAT_ID:
        try:
            await messenger.send_text(
                render_zalo_logged_summary(
                    row_num=row_num,
                    bucket_id=bucket_id,
                    sub_label=sub_label,
                    amount=amount,
                    tx_date=tx_date,
                    tx_direction=tx_direction,
                    currency=currency,
                ),
                channel="zalo",
                recipient_id=ZALO_CHAT_ID,
            )
        except Exception as e:
            print(f"[zalo] auto-cat summary error: {e}")
