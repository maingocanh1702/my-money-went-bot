"""
handlers/noti_process.py — process mode: one stored notification -> one transaction outcome.

POST /webhook/notification (handlers/noti_ingest.py) has already authenticated the request, screened it for
OTPs and written its raw row to Noti Inbox before this runs; scripts/noti_reprocess.py calls the same function
on rows read back from the inbox. The answer is the row's final status and the HTTP status the phone gets.

Runs inline on the event loop, like /webhook/email: the pipeline shares sheets.bootstrap_lock (an asyncio
lock) and module-level caches with every other entry point, so it must not move to a worker thread.
"""
from dataclasses import dataclass
from datetime import datetime

import pytz

import sheets as sh
from config import TIMEZONE
from handlers import sepay
from handlers.account_resolver import resolve_account
from handlers.noti_parser import is_non_transaction_notice, is_transaction_shaped_notification, parse_notification

# What a TxOutcome status becomes in the inbox when the pipeline returned normally. "skipped" is mapped on its own.
_PASSED_THROUGH = ("recorded", "cancellation", "duplicate", "excluded")

# Every expense booked on a credit card rebuilds the cashback of its whole statement cycle (sheets.
# recompute_cashback_for_tx): it re-reads the Transactions tab and the Cashback Ledger, and appends a ledger line
# for every expense of the cycle, so each one costs more than the last. A card's last four digits are printed on
# receipts, so a leaked token can aim forged debits at a card onboarded through email. Until the rebuild works in
# place (its own slice, in the cashback engine), a notification books at most this many credit-card expenses a
# Vietnam calendar day; more is left in the inbox as parse_failed (alerted) for a reprocess the next day. In memory,
# in the one process the deploy runs: a restart only loosens it. A person rarely pays more than a dozen times a day.
CREDIT_EXPENSES_PER_DAY = 30
_VN = pytz.timezone(TIMEZONE)
_credit_expenses: dict = {}  # {Vietnam date: credit-card expenses sent on to the pipeline that day}; today only


@dataclass
class NotiResult:
    status: str        # the Noti Inbox status (column L)
    note: str          # column M: a reason, a duplicate kind or an exception class name, never notification text
    http_status: int   # 503 asks the phone to send the notification again


def _today():
    """Indirection so tests can move the calendar day."""
    return datetime.now(_VN).date()


def reset_credit_budget() -> None:
    _credit_expenses.clear()


def _received(received_at: str) -> datetime | None:
    """The delivery time the pipeline measures the notification's age from; None (= now) when it does not parse."""
    try:
        return datetime.fromisoformat(str(received_at))
    except ValueError:
        return None


def _books_on_a_credit_card(parsed: dict) -> bool:
    """Whether the pipeline will book this expense on a credit account, resolved as the pipeline resolves it (the
    accounts are cached). A failure answers False: a lookup error must not turn into a transaction left unrecorded."""
    try:
        resolved = resolve_account(parsed)
        if resolved.status != "matched":
            return False
        account = sh.find_account_by_id(resolved.account_id)
        return bool(account) and account.get("type") == "credit"
    except Exception as exc:
        print(f"[noti-process] account check skipped: {type(exc).__name__}")
        return False


def _credit_ceiling_reached() -> bool:
    """Count one credit-card expense for today; True, and nothing counted, once today's ceiling is reached."""
    today = _today()
    spent = _credit_expenses.get(today, 0)
    if spent >= CREDIT_EXPENSES_PER_DAY:
        return True
    _credit_expenses.clear()
    _credit_expenses[today] = spent + 1
    return False


async def process_notification(fields: dict, received_at: str) -> NotiResult:
    """Parse one notification and record it through the transaction pipeline. Never raises an Exception.

    `fields` are the validated, truncated fields as they arrived: live text, or the masked text stored in the inbox
    (the parser masks long digit runs itself before it builds an identity, so both give the same reference).
    `received_at` is the server's ISO timestamp of the delivery: the parser falls back to it for the date, and the
    pipeline measures the notification's age from it (as_of), so a reprocess days later judges the notification as
    it arrived rather than as of today.

    A text the parser does not read answers 200 either way: a retry would send the same text and fail the same
    way. So does a credit-card expense over CREDIT_EXPENSES_PER_DAY (parse_failed, credit_daily_cap: not recorded,
    alerted, kept for a reprocess). An exception answers 503 so the phone retries; the claim ledger turns a retry
    of something that was written into a same_ref duplicate. BaseException is not caught: a cancelled request
    stays cancelled and its row stays "captured" for noti_reprocess.
    """
    payload = {**fields, "received_at": received_at}
    try:
        parsed = parse_notification(payload)
        if parsed is None:
            if is_transaction_shaped_notification(payload) and not is_non_transaction_notice(payload):
                return NotiResult("parse_failed", "", 200)
            # Not money moving: no alert. A bank announcement that merely quotes an amount (a fee change, a promo)
            # lands here too, recognised by its title only (handlers/noti_parser.py).
            return NotiResult("skipped_non_tx", "", 200)
        if parsed.get("transferType") == "out" and _books_on_a_credit_card(parsed) and _credit_ceiling_reached():
            print("[noti-process] credit card expense ceiling reached for today: not recorded")
            return NotiResult("parse_failed", "credit_daily_cap", 200)
        outcome = await sepay.handle_trusted_noti_transaction(parsed, as_of=_received(received_at))
        status, note = outcome.status, outcome.note
    except Exception as exc:
        # Class name only: an exception message can quote the notification or a cell that was being written.
        print(f"[noti-process] {type(exc).__name__}")
        return NotiResult("error", type(exc).__name__, 503)

    if status == "skipped":
        # A parsed notification the pipeline refused: nothing was recorded, so it is shown and alerted like a
        # notification the parser could not read.
        return NotiResult("parse_failed", "pipeline_skipped", 200)
    if status not in _PASSED_THROUGH:
        # Fail closed: an outcome this module does not know may be a transaction that was not recorded. The retry
        # is safe (claim ledger) and the row stays visible as "error".
        print("[noti-process] unknown pipeline outcome")
        return NotiResult("error", "unknown_outcome", 503)
    if status == "recorded" and parsed.get("_date_source") == "received_at":
        # The phone's posted_at could not be believed, so the row is dated by the server's clock: say so.
        note = "date_from_received_at"
    return NotiResult(status, note, 200)
