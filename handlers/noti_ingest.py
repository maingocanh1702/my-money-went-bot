"""
handlers/noti_ingest.py — POST /webhook/notification.

A bank-app push notification forwarded from the owner's phone (an Android app,
an iOS Shortcut, or MacroDroid while samples are being collected) lands here.
The request is authenticated, rate limited, validated, screened for OTPs and
written as ONE row to the "Noti Inbox" tab BEFORE anything else: a phone cannot
re-read an old notification, so that row is the only copy. Long digit runs
(account numbers) are masked in every stored field.

NOTI_MODE=process (the default) then parses the notification and records it
through the transaction pipeline (handlers/noti_process.py) and writes the
outcome into the row's status. The phone gets the same 200 "accepted" for every
outcome, or 503 to send it again; the outcome itself is only in the row and in
the log line. A new row starts as "captured" with the note "processing" (it stays like that only when the run is
cut off before the status update). A push that could become a transaction but arrives over a budget is stored
"captured" with the note "deferred:<budget>" and recorded later by noti_selfheal (FT-005). Any other mode,
"capture" included, stops at the stored row (note "capture_mode"): nothing is parsed and the pipeline is never
called.
"""
import hmac
import json
import time
from collections import deque
from datetime import datetime

import pytz
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

import sheets as sh
from config import (
    NOTI_MAX_BODY_CHARS,
    NOTI_MODE,
    NOTI_RATE_LIMIT_PER_MIN,
    NOTI_SECRET,
    TIMEZONE,
)
from handlers import noti_alerts, noti_process, noti_selfheal
from handlers.noti_inbox_maintenance import enforce_inbox_row_cap
from handlers.noti_parser import is_transaction_shaped_notification, parse_notification, route_bank
from handlers.noti_payload import (
    PayloadError,
    looks_like_label,
    looks_like_otp,
    mask_long_digit_runs,
    truncate_fields,
    validate_payload,
)

MAX_REQUEST_BYTES = 16 * 1024
MIN_SECRET_CHARS = 32  # a shorter NOTI_SECRET could be guessed online: the endpoint stays off
RATE_WINDOW_SEC = 60.0
# The bot's one service account gets about 60 Sheets reads and 60 writes a minute, shared with SePay, email and
# Telegram, and a quota error makes the shared client sleep on the event loop. What one stored notification costs,
# measured on the test fake with warm caches (one read per tab lookup, as gspread does; test_noti_process.py
# measures it): 1 read + 1 write in capture mode. In process mode, mostly on the event loop: 3 + 2 for a push with
# no amount, an unreadable one or a duplicate; a new transaction 9 + 6 on a known bank account, 12 + 7-9 on an
# account nobody onboarded yet (it also queues an onboarding prompt), 13 + 7 on a credit card with cashback on (and
# its Cashback Ledger grows with every expense of the cycle: handlers/noti_process.py caps those a day); more on a
# cold start. So the token as a whole, whatever device_id the client picks (NOTI_RATE_LIMIT_PER_MIN limits one
# device), has fixed ceilings a minute, spent together or not at all:
# - capture mode: TOKEN_LIMIT_PER_MIN stored notifications, as in Phase 0;
# - process mode: PROCESS_TOKEN_LIMIT_PER_MIN stored notifications, of which at most PROCESS_LIMIT_PER_MIN can
#   reach the pipeline (they parse or are shaped like a transaction), and of those at most INCOMING_LIMIT_PER_MIN
#   incoming ones, all checked before anything is stored.
# At those ceilings a leaked token spends, a minute, 36 reads + 24 writes with known bank accounts (3 transactions
# and 3 other pushes; 60 and 40 percent), but 45 reads with accounts nobody onboarded and 48 with a credit card (75
# and 80 percent), plus DROP_ROWS_PER_MIN dropped-OTP rows and 2 x DEFERRED_ROWS_PER_MIN deferred rows, each at
# 1 + 1 on its own budget. A bounded cost, not a free one; the day ceilings below and in noti_process bound how long
# it lasts. Legitimate use is a few pushes an hour, and more than 3 transactions in one minute is rare. Pushes with
# no amount never spend the transaction ceiling, but they do share the token ceiling; over it they get 429.
#
# FT-005: a push that can reach the pipeline is never refused for these ceilings. Anyone who knows an account number
# can make the bank push "money in" to the owner's phone with 1,000d transfers, and the iOS Shortcut does not send a
# refused push again, so a refusal would let a stranger silence the owner's real purchases (OCB card pushes have no
# email copy). Over a ceiling such a push is STORED instead, as "captured" with the note "deferred:<budget>", gets the
# answer every outcome gets, and noti_selfheal records it later at its own pace (the claim ledger makes that run
# record it once). A stranger can only cause incoming pushes, so those may take at most INCOMING_LIMIT_PER_MIN of the
# pipeline's minute and have their own day ceiling: outgoing ones (the owner's purchases) always keep room.
TOKEN_LIMIT_PER_MIN = 10
PROCESS_TOKEN_LIMIT_PER_MIN = 6
PROCESS_LIMIT_PER_MIN = 3
INCOMING_LIMIT_PER_MIN = 2
# The minute ceilings alone would still let a leaked token push 3 x 1440 = 4320 fake transactions a day into the
# Transactions tab, each fake debit also joining the pending_tx_queue held in one Bot State cell. Legitimate use is
# a few dozen pushes a day at most, so what reaches the pipeline at once is also held to this many a Vietnam calendar
# day, token-wide but for each direction on its own (FT-005: a stranger's credits must not use up the day of the
# owner's debits), checked with the minute ceilings (all spent or none). Over it a push is deferred like above.
# In memory like the others: a restart only loosens it.
PROCESS_LIMIT_PER_DAY = 100
# Deferred rows have their own ceilings for each direction, a minute and a Vietnam day: the hard limit on what a
# leaked token can make the bot store now and record later. With the day ceiling above, one day's pushes become at
# most 120 transactions per direction (100 at once, 20 deferred that noti_selfheal records at its own pace, each
# costing what a live transaction does, at most 3 a minute while a round runs), against 100 in all before FT-005.
# Legitimate traffic is deferred only in a burst (a third incoming push, or a fourth
# transaction, in one minute), a few rows at most, so these sit well above it; a stranger's transfers reach only the
# incoming ones. Over them the push is refused after all: 429 with Retry-After 60, or 3600 over the day, nothing
# stored, and the owner is alerted once a day.
DEFERRED_ROWS_PER_MIN = 3
DEFERRED_ROWS_PER_DAY = 20
DAY_LIMIT_RETRY_AFTER_SEC = 3600
# Every request that carries the right token, accepted or not, also spends this outer budget BEFORE
# its body is read: a rejected or OTP-dropped request still costs a JSON parse, a fold and a regex over
# up to 16 KB on the event loop, and a leaked token could loop them. Requests without the token never
# reach it, so they cannot spend it.
AUTHENTICATED_LIMIT_PER_MIN = 60
# A dropped OTP leaves a text-free row so a real transaction whose memo merely mentioned "OTP" is not silently
# lost. Drops spend neither the capture nor the process budget (a flood of them must not starve real
# notifications), so the rows they write have their own, token-wide: a leaked token looping OTP-shaped posts
# costs at most this many Sheets writes a minute. Over it the drop still answers 200 and still alerts, it just
# writes no row.
DROP_ROWS_PER_MIN = 5
_MAX_TRACKED_KEYS = 512

_hits: dict[str, deque] = {}
_now = time.monotonic  # indirection so tests can move the clock
_per_day: dict = {}  # {(day budget, Vietnam date): notifications it let in that day}; today's only


def _vn_today():
    """Indirection so tests can move the calendar day."""
    return datetime.now(pytz.timezone(TIMEZONE)).date()


def startup_warnings() -> list[str]:
    """Lines main.on_startup prints about this endpoint's configuration."""
    if not NOTI_SECRET:
        return ["NOTI_SECRET not set: POST /webhook/notification is disabled (503)"]
    if not _secret_usable():
        return [f"NOTI_SECRET is shorter than {MIN_SECRET_CHARS} characters: "
                "POST /webhook/notification is disabled (503)"]
    if NOTI_MODE not in ("process", "capture"):
        return [f"NOTI_MODE={NOTI_MODE!r} is not a known mode (process, capture): "
                "behaving as capture, notifications are stored but never recorded"]
    return []


def _secret_usable() -> bool:
    return len(NOTI_SECRET) >= MIN_SECRET_CHARS


def reset_rate_limits() -> None:
    _hits.clear()
    _per_day.clear()


def _over_budget(budget: dict) -> str:
    """Count one request in every window of `budget` ({key: limit}); "" when all had room, else the first full key,
    and then nothing is counted.

    Sliding one-minute windows kept in memory, in one process (the deploy starts a single uvicorn).
    A restart empties them, which only ever loosens a limit.
    """
    now = _now()
    for key, limit in budget.items():
        window = _hits.get(key)
        if window is None:
            continue
        while window and now - window[0] >= RATE_WINDOW_SEC:
            window.popleft()
        if len(window) >= limit:
            return key
    for key in budget:
        _hits.setdefault(key, deque()).append(now)
    if len(_hits) > _MAX_TRACKED_KEYS:  # device ids are client-chosen: bound the memory
        for key in [k for k, w in _hits.items() if not w or now - w[-1] >= RATE_WINDOW_SEC]:
            del _hits[key]
    return ""


def _minute_budget(device_id: str, processing: bool) -> dict:
    """The minute budgets every stored notification spends: NOTI_RATE_LIMIT_PER_MIN for this device (requests
    without a device_id share one anonymous bucket), and for the token as a whole TOKEN_LIMIT_PER_MIN in capture mode
    or PROCESS_TOKEN_LIMIT_PER_MIN in process mode."""
    return {
        f"device:{device_id or '-'}": NOTI_RATE_LIMIT_PER_MIN,
        "token": PROCESS_TOKEN_LIMIT_PER_MIN if processing else TOKEN_LIMIT_PER_MIN,
    }


def _rate_limited(device_id: str, processing: bool = False) -> bool:
    """Spend the minute budgets of a notification that cannot reach the pipeline, all or none; True when one is full."""
    return bool(_over_budget(_minute_budget(device_id, processing)))


def _day_full(name: str, limit: int) -> bool:
    return _per_day.get((name, _vn_today()), 0) >= limit


def _count_day(name: str) -> None:
    today = _vn_today()
    for stale in [key for key in _per_day if key[1] != today]:
        del _per_day[stale]
    _per_day[(name, today)] = _per_day.get((name, today), 0) + 1


def _pipeline_budget_full(device_id: str, lane: str) -> str:
    """For a push that can reach the pipeline: spend what running it NOW costs, all or none. "" when spent; else the
    budget that is full (nothing spent): "day_in" / "day_out", "device", "token", "pipeline" or "incoming".

    The day ceiling of its direction is read first and counted last, after the minute windows have counted, so it is
    spent only together with them. FT-005: incoming pushes also spend INCOMING_LIMIT_PER_MIN, so at least
    PROCESS_LIMIT_PER_MIN - INCOMING_LIMIT_PER_MIN pipeline slots a minute stay for outgoing ones."""
    day = f"day_{lane}"
    if _day_full(day, PROCESS_LIMIT_PER_DAY):
        return day
    budget = {**_minute_budget(device_id, True), "pipeline": PROCESS_LIMIT_PER_MIN}
    if lane == "in":
        budget["incoming"] = INCOMING_LIMIT_PER_MIN
    full = _over_budget(budget)
    if full:
        return "device" if full.startswith("device:") else full
    _count_day(day)
    return ""


def _deferred_retry_after(lane: str) -> int:
    """Spend one deferred row of this direction: 0 when it had room; else the seconds the phone should wait (its day
    ceiling first, then its minute one), and nothing is spent."""
    name = f"deferred_{lane}"  # its minute window and its day count
    if _day_full(name, DEFERRED_ROWS_PER_DAY):
        return DAY_LIMIT_RETRY_AFTER_SEC
    if _over_budget({name: DEFERRED_ROWS_PER_MIN}):
        return int(RATE_WINDOW_SEC)
    _count_day(name)
    return 0


def _has_valid_token(authorization: str) -> bool:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return False
    # Bytes, not str: compare_digest raises TypeError on a non-ASCII str, and a
    # header any client can send must not be able to turn into a 500.
    return hmac.compare_digest(
        token.strip().encode("utf-8", "replace"), NOTI_SECRET.encode("utf-8")
    )


async def _read_capped_body(request: Request) -> bytes | None:
    """The raw body, or None when it exceeds MAX_REQUEST_BYTES.

    Counts the bytes actually received rather than trusting Content-Length (a
    chunked upload declares none, and a declared one can lie), so an oversized
    body is never buffered beyond the cap.
    """
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_REQUEST_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _no_duplicate_keys(pairs: list) -> dict:
    """json.loads keeps the LAST of a repeated key. A macro that pastes a transfer
    memo into a JSON string unescaped lets the memo close the string and add its
    own "body":..., so a repeated key is refused instead of silently overriding."""
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _reply(status_code: int, headers: dict | None = None, **content) -> JSONResponse:
    content.setdefault("ok", status_code < 300)
    return JSONResponse(content, status_code=status_code, headers=headers)


def _log_label(value: str) -> str:
    """bank_hint / app_id for the log line: only a value that looks like a bank or package name, else "?".

    A character filter alone is not enough: it stops a forged log line but leaves "Ma?OTP?cua?ban?la?482913"
    readable. See looks_like_label.
    """
    if not value:
        return "-"
    return value if looks_like_label(value) else "?"


def _received_at() -> str:
    return datetime.now(pytz.timezone(TIMEZONE)).isoformat(timespec="seconds")


def _inbox_values(fields: dict, received_at: str, deferred_over: str = "") -> dict:
    # Every new row starts as "captured", and its note says why it may still be that way later: "processing" is a
    # run that was cut off half way (the status update never landed), "capture_mode" was stored on purpose and was
    # never meant to become a transaction. An EMPTY note on a captured row therefore only means a Phase 0 sample.
    # noti_reprocess tells the three apart: it re-runs the first, and leaves the other two alone unless asked.
    # "deferred:<budget>" (FT-005) was stored over a budget without running: noti_reprocess counts any note but
    # capture_mode and "" as a cut-off run, so the bot's own retry (noti_selfheal) and the owner's script record it.
    if deferred_over:
        note = f"deferred:{deferred_over}"
    else:
        note = "processing" if NOTI_MODE == "process" else "capture_mode"
    return {**fields, "received_at": received_at, "status": "captured", "note": note}


_TEXT_FIELDS = ("title", "subtitle", "body")


def _masked(stored: dict) -> dict:
    """The fields as stored: every run of 8+ digits (an account number), written together or in groups (FT-034), cut
    to its last 4, in every field but platform (an enum). A macro that maps the text to the wrong key must not put
    an account number in the sheet.

    Applied to the TRUNCATED fields, never before the cut: a run that the cut splits must be masked the same way
    here as when noti_reprocess re-reads the row, or the reprocess would hash another reference and record the
    same transaction twice.
    """
    return {name: value if name == "platform" else mask_long_digit_runs(value) for name, value in stored.items()}


def _pipeline_lane(parse_input: dict, received_at: str) -> str | None:
    """Which direction's budgets this notification spends in process mode, known before anything is stored or spent
    (FT-005): "out" when it parses as an outgoing transaction; "in" when it parses as an incoming one, or does not
    parse but is shaped like a transaction (its direction is unknown, and a stranger's transfer can produce it);
    None when it cannot reach the pipeline. Pure; a parse that fails logs its reason (again when
    process_notification parses for real)."""
    payload = {**parse_input, "received_at": received_at}
    parsed = parse_notification(payload)
    if parsed is not None:
        return "out" if parsed.get("transferType") == "out" else "in"
    return "in" if is_transaction_shaped_notification(payload) else None


def _drop_label(value: str) -> str:
    """bank_hint / app_id for a dropped OTP's row: "" when absent, the value when it is plainly a bank or package
    name, else "?". Stricter than the log label: the text around it was a code, so no OTP wording and at most 3
    digits in total (a code split into short digit groups passes looks_like_label)."""
    if not value:
        return ""
    plain = looks_like_label(value) and not looks_like_otp(value) and sum(c.isdigit() for c in value) <= 3
    return value if plain else "?"


async def _record_otp_drop(fields: dict) -> None:
    """A dropped OTP leaves one metadata row (no title, subtitle, body, posted_at, notif_key, device_id or
    client_version) and, when the text also looked like a transaction, an owner alert. Never raises: the answer
    is 200 whatever happens here, since a retry would only send the code again."""
    received_at = _received_at()
    bank, app = _drop_label(fields["bank_hint"]), _drop_label(fields["app_id"])
    tx_shaped = is_transaction_shaped_notification(fields)  # unmasked, untruncated: what the payer wrote
    if not _over_budget({"dropped_otp": DROP_ROWS_PER_MIN}):
        values = {"received_at": received_at, "platform": fields["platform"], "bank_hint": bank, "app_id": app,
                  "status": "dropped_otp", "note": "tx_shaped" if tx_shaped else ""}
        try:
            row_number = await run_in_threadpool(sh.append_noti_inbox_row, values)
        except Exception as exc:
            print(f"[noti-ingest] dropped_otp row not written: {type(exc).__name__}")
        else:
            await enforce_inbox_row_cap(row_number)
    if tx_shaped:
        await noti_alerts.alert_otp_tx_shaped(bank or app, received_at)


async def _record_outcome(row_number: int | None, values: dict, result: noti_process.NotiResult,
                          label: str) -> None:
    """Write the processing outcome into the row that was appended, alert on parse_failed. Never raises: the money
    was recorded or not by now, and a row left "captured" is picked up by noti_reprocess (ends as a duplicate)."""
    try:
        # The exact dict that was appended (masked): the store finds the row by those cells when it moved.
        written = await run_in_threadpool(
            sh.update_noti_inbox_status, row_number, values, result.status, result.note)
        if not written:
            print("[noti-ingest] status not written")
    except Exception as exc:
        print(f"[noti-ingest] status not written: {type(exc).__name__}")
    if result.status == "parse_failed":
        if result.note == "credit_daily_cap":
            # Held back by noti_process's credit ceiling, not unreadable: the owner is told it may be a forged
            # flood, once a day, instead of "could not read" per bank and hour.
            await noti_alerts.alert_credit_cap(noti_process.CREDIT_EXPENSES_PER_DAY)
        else:
            await noti_alerts.alert_parse_failed(label, row_number)


async def _ingest(request: Request, seen: dict) -> tuple[str, JSONResponse]:
    """Run one request to its outcome. `seen` collects what is safe to log."""
    if not _secret_usable():
        return "noti_disabled", _reply(503, error="noti_disabled")
    if not _has_valid_token(request.headers.get("authorization", "")):
        return "unauthorized", _reply(401, error="unauthorized")
    if _over_budget({"authenticated": AUTHENTICATED_LIMIT_PER_MIN}):  # before any body byte is read
        return "rate_limited", _reply(429, headers={"Retry-After": "60"}, error="rate limited")

    try:
        raw = await _read_capped_body(request)
    except ClientDisconnect:
        return "client_disconnected", _reply(400, error="client disconnected")
    if raw is None:
        return "payload_too_large", _reply(413, error="payload too large")
    try:
        # strict=False admits a raw newline or tab inside a string, which is what a macro that pastes
        # the notification text unescaped produces; clean_text decides what survives. A stray quote
        # or backslash still fails.
        body = json.loads(raw, strict=False, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError):  # bad JSON, bad UTF-8, repeated key, absurd nesting
        return "invalid_json", _reply(400, error="invalid JSON")
    if not isinstance(body, dict):
        return "json_object_required", _reply(400, error="JSON object required")
    try:
        fields = validate_payload(body)
    except PayloadError as exc:
        # The NAME of the field (a constant in noti_payload), so the owner can fix the Shortcut; never its value.
        seen["field"] = _log_label(exc.field)
        return "invalid_payload", _reply(422, error="invalid payload", field=exc.field)

    seen.update(platform=fields["platform"], chars=len(fields["body"]))
    # Before truncation and before anything is stored: an OTP never reaches the sheet. Every text
    # field is screened, so a macro variable mapped to the wrong key cannot carry a code past it.
    if looks_like_otp(*fields.values()):
        await _record_otp_drop(fields)
        return "dropped_otp", _reply(200, status="dropped_otp")
    # Only after the OTP screen: nothing the filter has just recognised is ever logged, not even as a label.
    label = fields["bank_hint"] or fields["app_id"]
    seen["src"] = _log_label(label)
    stored = truncate_fields(fields, NOTI_MAX_BODY_CHARS)
    received_at = _received_at()
    masked = _masked(stored)
    # What the live parse reads: title, subtitle and body as sent (the memo becomes the description; the parser
    # masks before it builds an identity) and every other field as stored, so a reprocess of the stored row reads
    # the same posted_at and bank_hint and lands on the same reference.
    parse_input = {**masked, **{name: stored[name] for name in _TEXT_FIELDS}}
    processing = NOTI_MODE == "process"  # capture, or a value nobody defined: never record from an unknown mode
    lane = _pipeline_lane(parse_input, received_at) if processing else None
    # Keyed on the stored (capped, unmasked) device_id: the raw one can be 16 KB of client-chosen text.
    device_id = stored["device_id"]
    deferred_over = ""  # FT-005: the full budget a push that can reach the pipeline is stored over, without running
    if lane is None:
        if _rate_limited(device_id, processing):
            return "rate_limited", _reply(429, headers={"Retry-After": "60"}, error="rate limited")
    else:
        deferred_over = _pipeline_budget_full(device_id, lane)
        retry_after = _deferred_retry_after(lane) if deferred_over else 0
        if retry_after:
            await noti_alerts.alert_push_refused()
            return "rate_limited", _reply(429, headers={"Retry-After": str(retry_after)}, error="rate limited")

    values = _inbox_values(masked, received_at, deferred_over)
    try:
        # Off the event loop: on a Sheets 429 the shared client sleeps up to 3 s,
        # and a frozen loop would stall SePay, email and Telegram with it.
        row_number = await run_in_threadpool(sh.append_noti_inbox_row, values)
    except Exception as exc:
        # Type only: an API error message can quote what was being written.
        print(f"[noti-ingest] inbox write failed: {type(exc).__name__}")
        return "sheet_error", _reply(503, error="retryable processing failure")

    if not processing:
        await enforce_inbox_row_cap(row_number)
        return "captured", _reply(200, status="captured")
    if deferred_over:
        # Stored, not run: the bot records it by itself later (it waits out the 10 minutes noti_reprocess leaves a
        # captured row alone), so the phone gets the answer every outcome gets and has nothing to send again.
        await enforce_inbox_row_cap(row_number)
        noti_selfheal.request_sweep(noti_selfheal.DEFERRED_DELAY)
        await noti_alerts.alert_push_deferred(deferred_over)
        return "deferred", _reply(200, status="accepted")

    result = await noti_process.process_notification(parse_input, received_at)
    # The alert names the bank the push was read as: a Shortcut for every bank sends bank_hint "auto".
    await _record_outcome(row_number, values, result, route_bank(parse_input) or label)
    await enforce_inbox_row_cap(row_number)
    if result.http_status != 200:
        noti_selfheal.request_sweep()   # the phone may never send it again: the bot retries it by itself later
        return result.status, _reply(result.http_status, error="retryable processing failure")
    # One answer for every outcome: "recorded" against "duplicate" would tell a token holder whether a real debit of
    # that amount arrived in the last minutes. The outcome is in the inbox row (L:M) and in the log line.
    return result.status, _reply(200, status="accepted")


async def handle_notification_request(request: Request) -> JSONResponse:
    """The /webhook/notification handler. Logs ids and sizes, never text: exactly one "[noti]" line a request."""
    started = time.monotonic()
    seen = {"platform": "-", "src": "-", "chars": 0}
    outcome, response = await _ingest(request, seen)
    field = f" field={seen['field']}" if "field" in seen else ""
    print(
        f"[noti] platform={seen['platform']} src={seen['src']} chars={seen['chars']} "
        f"outcome={outcome}{field} http={response.status_code} "
        f"ms={int((time.monotonic() - started) * 1000)}"
    )
    return response
