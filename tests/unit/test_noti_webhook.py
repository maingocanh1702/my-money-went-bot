"""POST /webhook/notification in process mode (noti-ingestion Phase 1).

The real endpoint, the real TCB parser and the real transaction pipeline over the fake spreadsheet; only
Telegram is replaced (by a recorder). What is pinned: a notification is recorded once whatever arrives twice
(a retry, a reprocess of its stored row, its email copy), the stored row never keeps a full account number,
every outcome is visible in the inbox (the phone gets the same "accepted" for all of them), a token holder
cannot push more than a few transactions a minute through, and nothing from the text reaches the log.
"""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import gspread
import pytest
import pytz
from httpx import ASGITransport, AsyncClient

import handlers.sepay as sepay
import sheets as sh
from config import SHEETS as S
from handlers import noti_process
from handlers.noti_payload import mask_long_digit_runs
from handlers.sepay import TxOutcome

from tests.unit.test_phase1_sepay_flow import (  # noqa: F401  (fixture import)
    fake_world,
    _seed_account,
)

SECRET = "test-noti-secret-0123456789abcdef"
EMAIL_SECRET = "test-email-secret"
URL = "/webhook/notification"
TZ = pytz.timezone("Asia/Ho_Chi_Minh")
WEEK = 7 * 24 * 60
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "noti" / "tcb"
FULL_ACCOUNT = "19031234561111"    # what a real TCB push prints; the fixtures carry it masked
MASKED_ACCOUNT = "**********1111"
STORED_FIELDS = sh.NOTI_INBOX_HEADER[1:11]   # platform .. client_version: what noti_reprocess hands back
ISO_SECONDS = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+07:00"
# A transaction-shaped push that also reads as an OTP prompt: dropped, never stored, alerted.
OTP_TX = {"title": "+ VND 50,000", "body": "Ma OTP 482913 de xac nhan giao dich MEMOSECRET"}
OTP_PLAIN = {"title": "Techcombank", "body": "Ma OTP cua ban la 482913"}
# Shaped like a transaction (a signed amount in the title) but not TCB's structure (no Balance line).
UNREADABLE = {"title": "+ VND 10,000", "body": "Account: ******1111\nSo tien: 10,000 VND\nMEMOSECRET"}
PROMO = {"title": "Techcombank", "body": "Khuyen mai cuoi tuan cho chu the"}   # no amount: never the pipeline
# Process mode answers this for every outcome that is not a retry: the outcome is in the inbox row only.
ACCEPTED = {"ok": True, "status": "accepted"}


class Telegram:
    """Stands in for telegram_api.send_text: records each message and accepts it."""

    def __init__(self):
        self.sent: list[str] = []

    async def send_text(self, text, chat_id=None):
        self.sent.append(text)
        return {"ok": True, "result": {"message_id": len(self.sent)}}


@pytest.fixture
def bot(fake_world, monkeypatch):
    """Process mode over fake sheets, the age windows pinned, Zalo off, limiters clean. Yields the Telegram recorder."""
    import i18n.core
    import telegram_api
    from handlers import noti_alerts, noti_ingest

    telegram = Telegram()
    monkeypatch.setattr(telegram_api, "send_text", telegram.send_text)
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", False)
    monkeypatch.setattr(sepay, "ZALO_ENABLED", False)
    monkeypatch.setattr(i18n.core, "_lang_cache", "vi")
    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", SECRET)
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "process")
    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 10)
    monkeypatch.setattr(sepay, "INGESTION_START_AT", "")
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", WEEK)
    monkeypatch.setattr(sepay, "EMAIL_TX_MAX_AGE_MINUTES", WEEK)
    noti_ingest.reset_rate_limits()
    noti_alerts.reset_alert_limits()
    noti_process.reset_credit_budget()
    yield telegram
    noti_ingest.reset_rate_limits()
    noti_alerts.reset_alert_limits()
    noti_process.reset_credit_budget()


@pytest.fixture
def alert_clock(monkeypatch):
    """The alerts' wall clock (Vietnam time), movable."""
    from handlers import noti_alerts

    now = [TZ.localize(datetime(2026, 12, 4, 9, 0))]
    monkeypatch.setattr(noti_alerts, "_now", lambda: now[0])
    return now


@pytest.fixture
def limiter_clock(monkeypatch):
    """The endpoint's monotonic clock (rate limits), movable."""
    from handlers import noti_ingest

    now = [1000.0]
    monkeypatch.setattr(noti_ingest, "_now", lambda: now[0])
    return now


async def post(payload=None, *, raw=None, token=SECRET, path=URL):
    import main

    kwargs = {"content": raw} if raw is not None else {"json": payload}
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        return await client.post(path, headers={"Authorization": f"Bearer {token}"}, **kwargs)


def now_vn():
    return datetime.now(TZ).replace(microsecond=0)


def push(number=1, *, posted_at=None, **changes):
    """Fixture tcb/00<number> as the phone sends it, posted now: the fixtures' own date would age out."""
    payload = json.loads((FIXTURES / f"{number:03d}.json").read_text(encoding="utf-8"))["payload"]
    payload["posted_at"] = posted_at if posted_at is not None else now_vn().isoformat()
    payload.update(changes)
    return payload


def live(number=1, **changes):
    """The push as TCB really prints it: the full account number, not the fixture's stars."""
    payload = push(number, **changes)
    payload["body"] = re.sub(r"\*+(\d{4})", lambda m: "1903123456" + m.group(1), payload["body"], count=1)
    return payload


def incoming(n: int) -> dict:
    """The n-th of several different incoming transfers: its own amount, balance and memo, as real pushes have."""
    return push(1, title=f"+ VND {n + 1},000",
                body=f"Account: ******1111\nBalance: VND {n + 1},999,999\nNGUYEN VAN A chuyen tien lan {n}")


def inbox() -> list[dict]:
    return sh.read_noti_inbox()


def statuses() -> list[tuple[str, str]]:
    return [(row["status"], row["note"]) for row in inbox()]


def transactions() -> list[list[str]]:
    return sh._sheet(S.TRANSACTIONS).get_all_values()[1:]


def excluded() -> list[tuple[str, str]]:
    """Excluded Events as (source family, reason)."""
    try:
        return [(r[2], r[7]) for r in sh._sheet(S.EXCLUDED_EVENTS).get_all_values()[1:]]
    except gspread.WorksheetNotFound:
        return []


def seed_tcb(*last4):
    """TCB accounts onboarded through email, as in production: the noti side reaches them by alias."""
    for digits in last4:
        _seed_account(account_id=f"tcb_{digits}", source=f"email_tcb:****{digits}")


async def reprocess(row: dict) -> noti_process.NotiResult:
    """What scripts/noti_reprocess.py does with a stored row: the MASKED text and the stored received_at."""
    return await noti_process.process_notification({n: row[n] for n in STORED_FIELDS}, row["received_at"])


# ─── Recorded once, stored masked ───────────────────────────────────────────

async def test_a_tcb_push_is_recorded_and_its_stored_row_keeps_no_full_account_number(bot):
    seed_tcb("1111")
    payload = live(1)
    assert FULL_ACCOUNT in payload["body"]

    response = await post(payload)

    assert response.status_code == 200
    assert response.json() == ACCEPTED
    (tx,) = transactions()
    assert (tx[5], tx[6], float(tx[7]), tx[15]) == ("NGUYEN VAN A chuyen tien", "Tiền vào", 10000.0, "VND")
    assert (tx[16], tx[20]) == ("tcb_1111", "noti_tcb:****1111")    # email alias found it; column U keeps noti
    (row,) = inbox()
    assert (row["status"], row["note"]) == ("recorded", "")
    assert row["body"] == payload["body"].replace(FULL_ACCOUNT, MASKED_ACCOUNT)
    assert FULL_ACCOUNT not in json.dumps(sh._sheet(S.NOTI_INBOX).get_all_values())


async def test_the_pipeline_gets_the_text_as_sent_and_only_the_stored_row_is_masked(bot):
    """Masking is for the inbox, which keeps text for weeks; the transaction keeps the memo as the payer wrote it,
    as the email path does."""
    seed_tcb("1111")
    payload = live(1)
    payload["body"] = payload["body"].replace("chuyen tien", "hoa don 12345678901")

    assert (await post(payload)).json() == ACCEPTED

    assert statuses() == [("recorded", "")]
    (tx,) = transactions()
    assert tx[5] == "NGUYEN VAN A hoa don 12345678901"
    (row,) = inbox()
    assert row["body"].endswith("hoa don *******8901")


@pytest.mark.parametrize("field, value, status", [
    # Masked to its last 4 digits it carries no time, and a time-free posted_at cannot key the transaction (Slice A
    # guard): kept and alerted, never recorded under a key that two different pushes could share.
    ("posted_at", FULL_ACCOUNT, "parse_failed"),
    # A value only the masking decides: it holds a date and a clock time either way, so it is recorded, keyed by its
    # MASKED text. The live parse must read it masked (noti_ingest `masked`), or the reprocess of the stored row would
    # hash the other text and record the transaction a second time (the reprocess assertion below).
    ("posted_at", f"17:26 04/12 {FULL_ACCOUNT}", "recorded"),
    ("device_id", FULL_ACCOUNT, "recorded"),
    ("notif_key", f"0|vn.com.techcombank.bb.app|{FULL_ACCOUNT}", "recorded"),
    ("client_version", f"ios-{FULL_ACCOUNT}", "recorded"),
    ("app_id", FULL_ACCOUNT, "recorded"),               # bank_hint still routes it
    ("bank_hint", FULL_ACCOUNT, "parse_failed"),        # no bank to route to: kept and alerted, as before
])
async def test_an_account_number_in_any_field_is_masked_in_every_stored_cell(bot, field, value, status):
    """A macro that maps the text to the wrong key must not put a full account number in the sheet. The live parse
    reads those fields as stored, so a reprocess of the row still lands on the same reference."""
    seed_tcb("1111")

    assert (await post(push(1, **{field: value}))).json() == ACCEPTED

    (row,) = inbox()
    assert row["status"] == status
    assert row[field] == value.replace(FULL_ACCOUNT, MASKED_ACCOUNT)
    assert not any(FULL_ACCOUNT in cell for cells in sh._sheet(S.NOTI_INBOX).get_all_values() for cell in cells)
    if status == "recorded":
        assert len(transactions()) == 1
        result = await reprocess(row)
        assert (result.status, result.note) == ("duplicate", "same_ref")
        assert len(transactions()) == 1
    else:
        (alert,) = bot.sent
        assert "1903" not in alert
        assert ("*?*" if field == "bank_hint" else "*tcb*") in alert     # a mangled bank_hint names no bank


async def test_an_iso_posted_at_with_a_long_fraction_is_dated_by_the_server_and_reprocesses_to_the_same_key(bot):
    """Nine fraction digits are a run of 8+ digits, so they are masked in the stored row and the string no longer parses
    (round 4). It still holds a date and a clock time: recorded, dated by the server clock, with the key of its MASKED
    text: a reprocess of the stored row finds that reference and records nothing."""
    seed_tcb("1111")
    posted = now_vn().replace(microsecond=0).isoformat().replace("+07:00", ".123456789+07:00")
    assert (await post(push(1, posted_at=posted))).json() == ACCEPTED

    (row,) = inbox()
    assert (row["status"], row["note"]) == ("recorded", "date_from_received_at")
    assert row["posted_at"].count("*") == 5 and "123456789" not in row["posted_at"]
    assert len(transactions()) == 1
    result = await reprocess(row)
    assert (result.status, result.note) == ("duplicate", "same_ref")
    assert len(transactions()) == 1


async def test_the_per_device_limit_keys_on_the_device_id_as_sent_not_as_stored(bot, monkeypatch, limiter_clock):
    """Two phones whose ids differ only before their last 4 digits are stored alike, but are two devices."""
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 2)
    first, second = "19031234561111", "29031234561111"
    assert [(await post(push(1, **PROMO, device_id=first))).status_code for _ in range(3)] == [200, 200, 429]
    assert (await post(push(1, **PROMO, device_id=second))).status_code == 200
    assert {row["device_id"] for row in inbox()} == {MASKED_ACCOUNT}


@pytest.mark.parametrize("number, direction", [(1, "Tiền vào"), (3, "Tiền ra")])
async def test_a_replay_and_a_reprocess_of_the_stored_row_never_record_twice(bot, number, direction):
    """Incoming pushes are keyed by a body hash, outgoing ones by the bank's reference: both must survive masking."""
    seed_tcb("1111")
    payload = live(number)
    assert (await post(payload)).json() == ACCEPTED

    again = await post(payload)

    assert again.status_code == 200 and again.json() == ACCEPTED
    assert statuses() == [("recorded", ""), ("duplicate", "same_ref")]
    stored = inbox()[0]
    assert MASKED_ACCOUNT in stored["body"] and FULL_ACCOUNT not in stored["body"]
    result = await reprocess(stored)
    assert (result.status, result.note, result.http_status) == ("duplicate", "same_ref", 200)
    (tx,) = transactions()
    assert tx[6] == direction
    if number == 3:
        assert re.fullmatch(r"tcb:123456:[0-9a-f]{8}", tx[8])     # the bank's reference, folded into the key


async def test_a_digit_run_cut_by_the_truncation_is_masked_as_the_reprocess_will_read_it(bot, monkeypatch):
    """Truncate first, then mask: masked first, the cut run would be stored as stars only, the reprocess would hash
    another body and the same transfer would be recorded a second time."""
    from handlers import noti_ingest

    seed_tcb("1111")
    cut = 300
    monkeypatch.setattr(noti_ingest, "NOTI_MAX_BODY_CHARS", cut)
    head = push(1)["body"] + " "
    body = head + "x" * (cut - len(head) - 10) + "12345678901234"     # 14 digits, the cut keeps the first 10
    assert len(body) == cut + 4

    assert (await post(push(1, body=body))).json() == ACCEPTED

    (row,) = inbox()
    assert row["status"] == "recorded"
    assert row["body"] == mask_long_digit_runs(body[:cut])
    assert row["body"].endswith("x******7890")
    assert (await reprocess(row)).status == "duplicate"
    assert len(transactions()) == 1


async def test_the_phone_gets_the_same_answer_whatever_the_outcome(bot, monkeypatch):
    """"recorded" against "duplicate" would tell a token holder whether a real debit of that amount just arrived.
    The outcome is in the inbox row and in the log line, never in the answer."""
    from handlers import noti_ingest

    # Not a budget test: four of these five outcomes reach the pipeline, all in one minute.
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_MIN", noti_ingest.PROCESS_TOKEN_LIMIT_PER_MIN)
    monkeypatch.setattr(noti_ingest, "INCOMING_LIMIT_PER_MIN", noti_ingest.PROCESS_TOKEN_LIMIT_PER_MIN)
    seed_tcb("1111")
    answers = [
        await post(live(1)),                                                    # recorded
        await post(live(1)),                                                    # duplicate
        await post(push(1, title="+ VND 9,000", posted_at=(now_vn() - timedelta(days=8)).isoformat())),
        await post(push(1, **UNREADABLE)),                                      # parse_failed
        await post(push(1, **PROMO)),                                           # skipped_non_tx
    ]

    assert [row["status"] for row in inbox()] == ["recorded", "duplicate", "excluded", "parse_failed",
                                                  "skipped_non_tx"]
    assert {(answer.status_code, answer.content) for answer in answers} == {(200, answers[0].content)}
    assert answers[0].json() == ACCEPTED


# ─── The process-mode ceilings ──────────────────────────────────────────────
# PROCESS_LIMIT_PER_MIN transactions (INCOMING_LIMIT_PER_MIN of them incoming) and PROCESS_TOKEN_LIMIT_PER_MIN stored
# notifications of any kind a minute. The bot fixture raises the per-device limit, so these are the ceilings that
# bind. FT-005: a push that can become a transaction is stored as deferred over them, never refused.

async def test_in_process_mode_a_transaction_over_its_ceiling_is_stored_deferred_not_run(bot, limiter_clock):
    from handlers import noti_ingest

    seed_tcb("1111")
    ceiling = noti_ingest.INCOMING_LIMIT_PER_MIN
    for n in range(ceiling):
        assert (await post(incoming(n))).json() == ACCEPTED

    deferred = await post(incoming(ceiling))

    assert deferred.status_code == 200 and deferred.json() == ACCEPTED
    assert statuses()[-1] == ("captured", "deferred:incoming")              # stored, for the bot's own retry
    assert len(transactions()) == ceiling                                   # but not run
    limiter_clock[0] += 61                                                  # the window slides
    assert (await post(incoming(ceiling + 1))).json() == ACCEPTED
    assert statuses()[-1] == ("recorded", "")


async def test_in_process_mode_the_token_ceiling_counts_every_stored_notification(bot, limiter_clock):
    """Transactions and pushes with no amount together, and below the capture ceiling. A deferred push spends none
    of these ceilings: after it, the promos still fill the token ceiling exactly."""
    from handlers import noti_ingest

    seed_tcb("1111")
    token, ceiling = noti_ingest.PROCESS_TOKEN_LIMIT_PER_MIN, noti_ingest.INCOMING_LIMIT_PER_MIN
    assert token < noti_ingest.TOKEN_LIMIT_PER_MIN
    for n in range(ceiling):
        assert (await post(incoming(n))).json() == ACCEPTED
    assert (await post(incoming(ceiling))).json() == ACCEPTED               # over the transaction ceiling: deferred
    for _ in range(token - ceiling):
        assert (await post(push(1, **PROMO))).json() == ACCEPTED

    over = await post(push(1, **PROMO))                                     # one more stored notification of any kind

    assert over.status_code == 429
    assert len(inbox()) == token + 1                                        # the promos and transactions, the deferred row


async def test_promos_spend_only_the_token_ceiling(bot, monkeypatch, limiter_clock):
    """Once pushes with no amount have spent the token ceiling, transactions are deferred too, by that ceiling alone:
    lift it, and exactly INCOMING_LIMIT_PER_MIN incoming transactions get through, so neither the promos nor the
    deferred attempts spent the transaction ceiling."""
    from handlers import noti_ingest

    seed_tcb("1111")
    token, ceiling = noti_ingest.PROCESS_TOKEN_LIMIT_PER_MIN, noti_ingest.INCOMING_LIMIT_PER_MIN
    for _ in range(token):
        assert (await post(push(1, **PROMO))).json() == ACCEPTED
    assert (await post(push(1, **PROMO))).status_code == 429
    for n in range(ceiling):
        assert (await post(incoming(n))).json() == ACCEPTED                 # the token ceiling is spent: deferred

    monkeypatch.setattr(noti_ingest, "PROCESS_TOKEN_LIMIT_PER_MIN", 100)
    for n in range(ceiling):
        assert (await post(incoming(n))).json() == ACCEPTED
    assert (await post(incoming(ceiling))).json() == ACCEPTED               # now the transaction ceiling binds
    assert statuses() == ([("skipped_non_tx", "")] * token + [("captured", "deferred:token")] * ceiling
                          + [("recorded", "")] * ceiling + [("captured", "deferred:incoming")])


async def test_a_transaction_shaped_push_the_parser_cannot_read_spends_the_transaction_ceiling(bot, limiter_clock):
    """It costs an alert and its inbox writes, and a token holder could send it in a loop. Its direction is unknown,
    so it spends the incoming ceiling, the one a stranger's transfers reach (FT-005)."""
    from handlers import noti_ingest

    ceiling = noti_ingest.INCOMING_LIMIT_PER_MIN
    for _ in range(ceiling):
        assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED          # over it: stored, not run
    assert statuses() == [("parse_failed", "")] * ceiling + [("captured", "deferred:incoming")]


async def test_a_push_that_parses_spends_the_transaction_ceiling_even_without_the_shape(bot, monkeypatch,
                                                                                        limiter_clock):
    """Either test is enough: a later parser may read a push that the shape test does not recognise."""
    from handlers import noti_ingest

    seed_tcb("1111")
    monkeypatch.setattr(noti_ingest, "is_transaction_shaped_notification", lambda _payload: False)
    ceiling = noti_ingest.INCOMING_LIMIT_PER_MIN
    for n in range(ceiling):
        assert (await post(incoming(n))).json() == ACCEPTED
    assert (await post(incoming(ceiling))).json() == ACCEPTED
    assert statuses()[-1] == ("captured", "deferred:incoming")


async def test_capture_mode_keeps_exactly_the_phase_0_token_ceiling(bot, monkeypatch, limiter_clock):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 100)        # so the token ceiling is what binds
    ceiling = noti_ingest.TOKEN_LIMIT_PER_MIN
    codes = [(await post(incoming(n))).status_code for n in range(ceiling + 1)]
    assert codes == [200] * ceiling + [429]
    assert len(inbox()) == ceiling
# What these ceilings cost in Sheets calls is measured, not typed in: test_noti_process.py.


# ─── Three copies of one transaction ────────────────────────────────────────

def tcb_email(when):
    """The TCB statement email of the incoming fixture-001 transfer, as Apps Script posts it."""
    return {
        "secret": EMAIL_SECRET,
        "from": "Techcombank <thongbao@techcombank.com.vn>",
        "subject": "Thông báo biến động số dư",
        "body": ("Tài khoản: ****1111\nGiao dịch: Tiền vào\nSố tiền GD: +10,000 VND\nSố dư TK: 9,999,999 VND\n"
                 f"Nội dung: NGUYEN VAN A chuyen tien\nThời gian: {when:%d/%m/%Y %H:%M:%S}\n"),
        "date": when.isoformat(),
    }


@pytest.mark.skip(reason="needs the Techcombank email parser, which only the private deployment ships; "
                         "the cross-source rule itself is covered in test_noti_pipeline.py")
@pytest.mark.parametrize("first", ["email", "noti"])
async def test_the_email_and_the_push_of_one_transfer_are_one_row_in_either_order(bot, monkeypatch, first):
    import main

    monkeypatch.setattr(main, "EMAIL_SECRET", EMAIL_SECRET)
    seed_tcb("1111")
    when = now_vn() - timedelta(seconds=40)

    async def send_email():
        response = await post(tcb_email(when), path="/webhook/email")
        assert response.status_code == 200 and response.json() == {"ok": True}

    async def send_push():
        response = await post(push(1, posted_at=(when + timedelta(seconds=30)).isoformat()))
        assert response.json() == ACCEPTED

    if first == "email":
        await send_email()
        await send_push()
        assert statuses() == [("duplicate", "cross_source")]
    else:
        await send_push()
        assert statuses() == [("recorded", "")]
        await send_email()
    (tx,) = transactions()
    assert tx[20] == ("email_tcb:****1111" if first == "email" else "noti_tcb:****1111")
    second = "noti" if first == "email" else "email"
    assert excluded() == [(second, "cross_source_duplicate")]


async def test_a_transfer_between_two_own_tcb_accounts_records_both_legs(bot):
    seed_tcb("1111", "2222")
    when = now_vn()
    out = await post(push(3, title="- VND 1,000,000", posted_at=when.isoformat()))
    into = await post(push(2, title="+ VND 1,000,000", posted_at=(when + timedelta(seconds=5)).isoformat()))

    assert out.json() == into.json() == ACCEPTED
    assert statuses() == [("recorded", ""), ("recorded", "")]
    assert [(r[6], float(r[7]), r[16], r[20]) for r in transactions()] == [
        ("Tiền ra", 1_000_000.0, "tcb_1111", "noti_tcb:****1111"),
        ("Tiền vào", 1_000_000.0, "tcb_2222", "noti_tcb:****2222"),
    ]
    assert excluded() == []


# ─── Not recorded, and visible ──────────────────────────────────────────────

async def test_a_push_that_is_not_a_transaction_is_skipped_without_an_alert(bot):
    response = await post(push(1, title="Techcombank", body="Cap nhat ung dung de dung tinh nang moi"))

    assert response.status_code == 200 and response.json() == ACCEPTED
    assert statuses() == [("skipped_non_tx", "")]
    assert transactions() == [] and bot.sent == []


async def test_an_unreadable_transaction_stays_in_the_inbox_and_alerts_once_per_bank_and_hour(bot, alert_clock,
                                                                                               limiter_clock):
    from i18n.core import t

    first = await post(push(1, **UNREADABLE))

    assert first.status_code == 200 and first.json() == ACCEPTED
    assert transactions() == []
    (row,) = inbox()
    assert (row["status"], row["note"]) == ("parse_failed", "")
    (alert,) = bot.sent
    assert alert == t("noti.alert.parse_failed", bank="tcb", row=row["_row"])
    assert not any(text in alert for text in ("MEMOSECRET", "10,000", "So tien", "1111"))

    await post(push(1, **UNREADABLE))                       # same bank, same hour: kept, not alerted again
    assert len(bot.sent) == 1 and statuses()[-1] == ("parse_failed", "")
    limiter_clock[0] += 61                                  # a third in that minute would be deferred (FT-005)
    await post(push(1, bank_hint="cake", **UNREADABLE))     # another bank has its own hour (cake is a stub: unread)
    assert len(bot.sent) == 2 and "*cake*" in bot.sent[-1]
    alert_clock[0] += timedelta(hours=1)
    limiter_clock[0] += 3600                                # an hour later the rate limits are clear as well
    await post(push(1, **UNREADABLE))
    assert len(bot.sent) == 3 and "*tcb*" in bot.sent[-1]


async def test_an_alert_names_a_known_bank_or_a_question_mark_and_nothing_else(bot, monkeypatch):
    from handlers import noti_ingest

    # Not a budget test: three incoming-shaped pushes in one minute (FT-005 would defer the third).
    monkeypatch.setattr(noti_ingest, "INCOMING_LIMIT_PER_MIN", noti_ingest.PROCESS_LIMIT_PER_MIN)
    await post(push(1, bank_hint="TCB", **UNREADABLE))                # a known bank, in capitals
    await post(push(1, bank_hint="TK 19031234561111 MEMOSECRET", **UNREADABLE))
    await post(push(1, bank_hint="vietcombank", **UNREADABLE))        # plain, but unknown: the same "?" slot

    first, second = bot.sent
    assert "*tcb*" in first
    assert "*?*" in second and "MEMOSECRET" not in second and "1903" not in second
    assert statuses() == [("parse_failed", "")] * 3                    # every one of them stays in the inbox


async def test_a_parsed_push_the_pipeline_refuses_is_a_visible_alerted_parse_failure(bot, monkeypatch):
    async def refuses(_parsed, **_kwargs):
        return TxOutcome("skipped", "no_amount")

    monkeypatch.setattr(sepay, "handle_trusted_noti_transaction", refuses)
    response = await post(push(1))

    assert response.json() == ACCEPTED
    assert statuses() == [("parse_failed", "pipeline_skipped")]
    assert len(bot.sent) == 1


@pytest.mark.parametrize("outcome, expected", [
    (TxOutcome("recorded"), ("recorded", "", 200)),
    (TxOutcome("cancellation"), ("cancellation", "", 200)),
    (TxOutcome("duplicate", "cross_source"), ("duplicate", "cross_source", 200)),
    (TxOutcome("duplicate", "same_ref"), ("duplicate", "same_ref", 200)),
    (TxOutcome("excluded", "before_ingestion_start"), ("excluded", "before_ingestion_start", 200)),
    (TxOutcome("skipped", "unknown_type"), ("parse_failed", "pipeline_skipped", 200)),
    (TxOutcome("queued"), ("error", "unknown_outcome", 503)),   # an outcome nobody mapped: retry, never 200
    (None, ("error", "AttributeError", 503)),
])
async def test_every_pipeline_outcome_maps_to_an_inbox_status_and_an_http_status(fake_world, monkeypatch,
                                                                                  outcome, expected):
    async def pipeline(_parsed, **_kwargs):
        return outcome

    monkeypatch.setattr(sepay, "handle_trusted_noti_transaction", pipeline)
    result = await noti_process.process_notification(push(1), now_vn().isoformat())
    assert (result.status, result.note, result.http_status) == expected


async def test_a_cancelled_request_stays_cancelled(fake_world, monkeypatch):
    """Not turned into an "error" row: the request is gone, its row stays "captured" for noti_reprocess."""
    import asyncio

    async def cancelled(_parsed, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(sepay, "handle_trusted_noti_transaction", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await noti_process.process_notification(push(1), now_vn().isoformat())


# ─── Failures ───────────────────────────────────────────────────────────────

async def test_a_pipeline_failure_is_a_503_and_the_retry_records_exactly_one_row(bot, monkeypatch, capsys):
    seed_tcb("1111")
    real_append = sh.append_transaction
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("quota exceeded writing MEMOSECRET 19031234561111")
        return real_append(*args, **kwargs)

    monkeypatch.setattr(sh, "append_transaction", flaky)
    payload = live(1)

    failed = await post(payload)
    assert failed.status_code == 503
    assert failed.json() == {"ok": False, "error": "retryable processing failure"}
    assert transactions() == []

    retried = await post(payload)
    assert retried.json() == ACCEPTED
    assert len(transactions()) == 1
    assert statuses() == [("error", "RuntimeError"), ("recorded", "")]
    out = capsys.readouterr().out
    assert "[noti-process] RuntimeError" in out and "MEMOSECRET" not in out


@pytest.mark.parametrize("failure", ["raises", "row_not_found"])
async def test_a_status_update_that_fails_does_not_change_the_answer(bot, monkeypatch, failure):
    seed_tcb("1111")

    def broken(*_args, **_kwargs):
        if failure == "raises":
            raise RuntimeError("Sheets down")
        return False

    monkeypatch.setattr(sh, "update_noti_inbox_status", broken)
    response = await post(push(1))

    assert response.status_code == 200 and response.json() == ACCEPTED
    assert len(transactions()) == 1
    # Left as appended in process mode: the note "processing" marks a run that was cut off before its status landed
    # (a capture-mode row says "capture_mode", a Phase 0 sample has an empty note), so noti_reprocess picks it up
    # later (and finds a same_ref duplicate).
    assert statuses() == [("captured", "processing")]


@pytest.mark.parametrize("age, status, note, recorded", [
    (timedelta(days=8), "excluded", "older_than_max_age", 0),
    (timedelta(hours=12), "recorded", "", 1),
])
async def test_a_late_push_is_recorded_inside_its_window_and_written_down_past_it(bot, age, status, note,
                                                                                 recorded):
    seed_tcb("1111")
    response = await post(push(1, posted_at=(now_vn() - age).isoformat()))

    assert response.json() == ACCEPTED
    assert statuses() == [(status, note)]
    assert len(transactions()) == recorded
    assert excluded() == ([] if recorded else [("noti", "older_than_max_age")])


async def test_a_posted_at_the_server_cannot_read_is_recorded_and_flagged_as_server_dated(bot):
    seed_tcb("1111")
    response = await post(push(1, posted_at="4 thg 12, 2026 lúc 17:26"))   # a Vietnamese-locale Shortcut

    assert response.json() == ACCEPTED
    (row,) = inbox()
    assert (row["status"], row["note"]) == ("recorded", "date_from_received_at")
    (tx,) = transactions()
    assert tx[1] == row["received_at"]


# ─── Dropped OTPs ───────────────────────────────────────────────────────────

async def test_a_dropped_otp_keeps_only_metadata_and_marks_a_transaction_shape(bot):
    response = await post(push(1, app_id="vn.com.techcombank.bb.app", **OTP_TX))

    assert response.status_code == 200 and response.json() == {"ok": True, "status": "dropped_otp"}
    received_at, *cells = sh._sheet(S.NOTI_INBOX).get_all_values()[1]
    assert re.fullmatch(ISO_SECONDS, received_at)
    assert cells == ["ios", "tcb", "vn.com.techcombank.bb.app", "", "", "", "", "", "", "", "dropped_otp", "tx_shaped"]
    assert transactions() == []


@pytest.mark.parametrize("label, stored", [
    ("", ""), ("tcb", "tcb"), ("vn.com.vib.myvib2", "vn.com.vib.myvib2"),
    ("a48b29c13", "?"),                    # a code split into short digit groups passes looks_like_label
    ("smartotp", "?"), ("Ma OTP 482913", "?"),
])
async def test_a_dropped_otp_keeps_a_label_only_when_it_is_plainly_a_name(bot, label, stored):
    await post(push(1, bank_hint=label, app_id=label, **OTP_PLAIN))
    row = sh._sheet(S.NOTI_INBOX).get_all_values()[1]
    assert (row[2], row[3]) == (stored, stored)


async def test_a_drop_that_does_not_look_like_a_transaction_has_no_note_and_no_alert(bot):
    await post(push(1, **OTP_PLAIN))
    assert statuses() == [("dropped_otp", "")] and bot.sent == []


async def test_the_transaction_shape_of_a_drop_is_judged_on_the_whole_text(bot):
    """The amount can sit past the point where a stored body would be cut: the drop must still say tx_shaped."""
    body = "Ma OTP 482913 " + "x" * 3000 + " so tien 50,000 VND"
    await post(push(1, title="Techcombank", body=body))
    assert statuses() == [("dropped_otp", "tx_shaped")] and len(bot.sent) == 1


async def test_a_transaction_shaped_drop_alerts_once_per_bank_and_hour_with_label_and_time(bot, alert_clock):
    from i18n.core import t

    await post(push(1, **OTP_TX))

    (alert,) = bot.sent
    received = datetime.fromisoformat(inbox()[0]["received_at"])
    assert alert == t("noti.alert.otp_tx_shaped", bank="tcb", time=received.strftime("%H:%M %d/%m"))
    assert not any(text in alert for text in ("482913", "50,000", "MEMOSECRET", "xac nhan"))
    await post(push(1, **OTP_TX))
    assert len(bot.sent) == 1
    await post(push(1, bank_hint="cake", **OTP_TX))
    assert len(bot.sent) == 2
    alert_clock[0] += timedelta(hours=1)
    await post(push(1, **OTP_TX))
    assert len(bot.sent) == 3


async def test_drops_write_at_most_their_own_budget_of_rows_and_still_alert_past_it(bot, limiter_clock):
    from handlers import noti_ingest

    for _ in range(noti_ingest.DROP_ROWS_PER_MIN):
        assert (await post(push(1, **OTP_PLAIN))).json() == {"ok": True, "status": "dropped_otp"}
    over = await post(push(1, **OTP_TX))                          # the 6th in the minute

    assert over.status_code == 200 and over.json() == {"ok": True, "status": "dropped_otp"}
    assert statuses() == [("dropped_otp", "")] * noti_ingest.DROP_ROWS_PER_MIN    # no row for it...
    assert len(bot.sent) == 1                                                       # ...but the owner hears of it
    assert (await post(push(1))).json() == ACCEPTED       # drops never spent the capture or the process budget
    assert statuses()[-1] == ("recorded", "")
    limiter_clock[0] += 61
    await post(push(1, **OTP_PLAIN))
    assert statuses()[-1] == ("dropped_otp", "")


async def test_a_drop_whose_row_cannot_be_written_still_answers_200_and_alerts(bot, monkeypatch, capsys):
    def down(_values):
        raise RuntimeError("Sheets down while writing MEMOSECRET")

    monkeypatch.setattr(sh, "append_noti_inbox_row", down)
    response = await post(push(1, **OTP_TX))

    assert response.status_code == 200 and response.json() == {"ok": True, "status": "dropped_otp"}
    assert len(bot.sent) == 1
    out = capsys.readouterr().out
    assert "RuntimeError" in out and "MEMOSECRET" not in out


# ─── Modes ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["capture", "proces", ""])
async def test_capture_and_any_unknown_mode_store_the_masked_row_and_never_record(bot, monkeypatch, mode):
    from handlers import noti_ingest

    async def must_not_run(*_args, **_kwargs):
        raise AssertionError("a notification was processed outside process mode")

    monkeypatch.setattr(noti_ingest, "NOTI_MODE", mode)
    monkeypatch.setattr(noti_process, "process_notification", must_not_run)
    monkeypatch.setattr(sepay, "handle_trusted_noti_transaction", must_not_run)
    payload = live(1, title=f"TK {FULL_ACCOUNT} +10,000", subtitle=f"TK {FULL_ACCOUNT}")

    response = await post(payload)

    assert response.status_code == 200 and response.json() == {"ok": True, "status": "captured"}
    (row,) = inbox()
    assert (row["status"], row["body"]) == ("captured", payload["body"].replace(FULL_ACCOUNT, MASKED_ACCOUNT))
    assert row["note"] == "capture_mode"      # not a processing run cut off half way: noti_reprocess skips it
    assert (row["title"], row["subtitle"]) == (f"TK {MASKED_ACCOUNT} +10,000", f"TK {MASKED_ACCOUNT}")
    assert transactions() == []
    warnings = noti_ingest.startup_warnings()
    assert warnings == [] if mode == "capture" else ("NOTI_MODE" in warnings[0] and "capture" in warnings[0])


# ─── The log ────────────────────────────────────────────────────────────────

async def test_every_outcome_logs_one_line_and_nothing_from_the_notification(bot, monkeypatch, capsys):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "PROCESS_TOKEN_LIMIT_PER_MIN", 50)    # process mode's own token ceiling
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_MIN", 50)
    monkeypatch.setattr(noti_ingest, "INCOMING_LIMIT_PER_MIN", 50)
    seed_tcb("1111")
    memo = "NGUYEN VAN MEMOSECRET"
    secret = live(1, title="+ VND 73,519", body=live(1)["body"].replace("NGUYEN VAN A chuyen tien", memo))
    real_append = sh.append_transaction
    fail_next = []

    def append(*args, **kwargs):
        if fail_next:
            fail_next.clear()
            raise RuntimeError(f"error quoting {memo} {FULL_ACCOUNT} 73,519")
        return real_append(*args, **kwargs)

    monkeypatch.setattr(sh, "append_transaction", append)
    expected = []

    async def send(payload, outcome):
        response = await post(payload)
        expected.append(outcome)
        return response

    await send(secret, "recorded")
    await send(secret, "duplicate")
    await send(push(1, title="+ VND 73,519", body=f"Account: {FULL_ACCOUNT}\n{memo}"), "parse_failed")
    await send(push(1, title="+ VND 73,519", body=f"Ma OTP 482913 {memo} {FULL_ACCOUNT}"), "dropped_otp")
    await send(push(1, title="Techcombank", body=f"Chao {memo}"), "skipped_non_tx")
    fail_next.append(1)
    await send(live(2, title="+ VND 73,519", body=live(2)["body"] + " " + memo), "error")
    await send({"platform": "ios", "body": "", "title": memo}, "invalid_payload")
    with monkeypatch.context() as patched:
        patched.setattr(sh, "append_noti_inbox_row", lambda _v: (_ for _ in ()).throw(RuntimeError(memo)))
        await send(secret, "sheet_error")
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_MIN", 0)      # over the process budget: stored, deferred
    await send(secret, "deferred")
    monkeypatch.setattr(noti_ingest, "DEFERRED_ROWS_PER_MIN", 0)      # over the deferred rows' own: turned away
    await send(secret, "rate_limited")

    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.startswith("[noti]")]
    assert [re.search(r"outcome=(\S+)", line).group(1) for line in lines] == expected
    logged = captured.out + captured.err
    for text in (memo, "MEMOSECRET", "NGUYEN", FULL_ACCOUNT, "73,519", "482913"):
        assert text not in logged, text
    assert re.search(r"(?<![0-9a-f])73519(?![0-9a-f])", logged) is None     # nor the amount as a number


@pytest.mark.parametrize("payload, field", [
    ({}, "platform"),                                              # the empty request seen in the Phase 0 captures
    ({"platform": "ios", "body": ""}, "body"),
    ({"platform": "palm", "body": "x"}, "platform"),
    ({"platform": "ios", "body": "x", "title": 482913}, "title"),
    ({"platform": "ios", "body": "x", "device_id": ["MEMOSECRET"]}, "device_id"),
])
async def test_a_422_logs_the_field_name_and_never_its_value(bot, capsys, payload, field):
    response = await post(payload)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "error": "invalid payload", "field": field}
    (line,) = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[noti]")]
    assert f"outcome=invalid_payload field={field} http=422" in line
    assert not any(value in line for value in ("482913", "MEMOSECRET", "palm"))


# ─── One Shortcut for every bank (bank_hint "auto") ──────────────

async def test_an_auto_push_is_recorded_once_and_its_hinted_twin_is_the_same_transaction(bot):
    """Switching from one Shortcut per bank to one for all must not book anything twice: same reference."""
    seed_tcb("1111")

    assert (await post(push(1, bank_hint="auto"))).json() == ACCEPTED
    assert (await post(push(1, posted_at=inbox()[0]["posted_at"]))).json() == ACCEPTED

    assert statuses() == [("recorded", ""), ("duplicate", "same_ref")]
    assert len(transactions()) == 1
    assert inbox()[0]["bank_hint"] == "auto"                   # stored as sent: a reprocess routes it the same way


async def test_an_unreadable_auto_push_alerts_under_the_bank_it_was_recognised_as(bot, alert_clock, limiter_clock):
    from i18n.core import t

    await post(push(1, bank_hint="auto", **UNREADABLE))

    (row,) = inbox()
    assert (row["status"], row["note"]) == ("parse_failed", "")
    (alert,) = bot.sent
    assert alert == t("noti.alert.parse_failed", bank="tcb", row=row["_row"])
