"""Security round 1, phone-push ingest: FT-005 (ML-1) and FT-034 (PI-10, PI-11).

FT-005: a stranger who knows an account number sends many 1,000d transfers; each bank push spent the pipeline
budget, and every later push was refused (429) before it was stored, so a push-only purchase was lost (the iOS
Shortcut does not send again). Pinned: credits cannot use up the room of the owner's debits; a push over a budget
is stored as deferred and recorded once by the bot's own retry; the owner hears of it once a day per budget; the
deferred rows have hard ceilings of their own. FT-034: OTP wordings the screen let through, and account / card /
phone numbers written in groups that the inbox kept unmasked. The real parsers and pipeline, over the fake sheets.
"""
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from handlers import noti_alerts, noti_ingest, noti_reprocess, noti_selfheal
from handlers.noti_parser import parse_notification
from handlers.noti_payload import looks_like_otp, mask_long_digit_runs
from i18n.core import t

from tests.unit.test_noti_process import day, outgoing  # noqa: F401  (fixture import)
from tests.unit.test_noti_selfheal import runs, selfheal  # noqa: F401  (fixture import)
from tests.unit.test_noti_webhook import (  # noqa: F401  (fixture import)
    ACCEPTED, PROMO, UNREADABLE, bot, fake_world, inbox, incoming, limiter_clock, live, now_vn, post, push,
    reprocess, seed_tcb, statuses, transactions,
)

NOTI_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "noti"
PUSH_FIXTURES = sorted(NOTI_FIXTURES.glob("*/*.json"))          # one real push each, as the phone sent it


def _recorded() -> int:
    return len(transactions())


@pytest.fixture
def rows_seen_later(monkeypatch):
    """The bot's retry runs its round minutes after a deferral: the reprocess sees the rows 11 minutes older, past
    the 10 minutes it leaves a captured row alone (it may still be in flight)."""
    real = noti_reprocess.run_reprocess

    async def later(**kwargs):
        return await real(now=datetime.now(timezone.utc) + timedelta(minutes=11), **kwargs)
    monkeypatch.setattr(noti_reprocess, "run_reprocess", later)


# ─── FT-005: credits cannot crowd out the owner's debits ─────────────────────

async def test_100_credit_pushes_then_a_real_debit_push_is_recorded_at_once(bot, day, limiter_clock):
    seed_tcb("1111")
    for n in range(noti_ingest.PROCESS_LIMIT_PER_DAY):              # a stranger's transfers, 2 a minute all day
        limiter_clock[0] += 31
        assert (await post(incoming(n))).json() == ACCEPTED
    assert _recorded() == noti_ingest.PROCESS_LIMIT_PER_DAY
    limiter_clock[0] += 31
    assert (await post(incoming(500))).json() == ACCEPTED             # the 101st credit: stored, recorded later
    assert statuses()[-1] == ("captured", "deferred:day_in")

    real = await post(outgoing(7))                                    # the owner's purchase, later that day

    assert real.status_code == 200 and real.json() == ACCEPTED
    assert statuses()[-1] == ("recorded", "") and _recorded() == noti_ingest.PROCESS_LIMIT_PER_DAY + 1


async def test_credits_in_the_minute_the_owner_pays_leave_room_for_the_debit(bot, limiter_clock):
    """The minute variant of ML-1: three transfers in the minute of the purchase. The pipeline ceiling still holds
    both directions together (a leaked token gets no more transactions a minute than before)."""
    seed_tcb("1111")
    for n in range(3):
        assert (await post(incoming(n))).json() == ACCEPTED

    real = await post(outgoing(7))
    second = await post(outgoing(8))

    assert real.json() == second.json() == ACCEPTED
    assert statuses() == [("recorded", ""), ("recorded", ""), ("captured", "deferred:incoming"),
                          ("recorded", ""), ("captured", "deferred:pipeline")]


def test_the_direction_is_read_from_the_parse_before_any_budget_is_spent():
    received = now_vn().isoformat()
    assert noti_ingest._pipeline_lane(outgoing(1), received) == "out"
    assert noti_ingest._pipeline_lane(incoming(1), received) == "in"
    assert noti_ingest._pipeline_lane(push(1, **UNREADABLE), received) == "in"   # direction unknown: a stranger's lane
    assert noti_ingest._pipeline_lane(push(1, **PROMO), received) is None


# ─── FT-005: stored as deferred, recorded once by the bot's own retry ─────────

async def _defer_one_credit() -> None:
    seed_tcb("1111")
    for n in range(noti_ingest.INCOMING_LIMIT_PER_MIN):
        assert (await post(incoming(n))).json() == ACCEPTED
    response = await post(incoming(9))                                # over the minute's incoming ceiling
    assert response.status_code == 200 and response.json() == ACCEPTED
    assert statuses()[-1] == ("captured", "deferred:incoming")
    assert _recorded() == noti_ingest.INCOMING_LIMIT_PER_MIN           # stored, not run


async def test_a_deferred_push_is_recorded_by_the_retry_exactly_once(bot, selfheal, limiter_clock, rows_seen_later):
    await _defer_one_credit()
    task = noti_selfheal._task
    assert task is not None and not task.done()                       # the deferral scheduled the retry by itself

    await task

    assert selfheal[0] == noti_selfheal.DEFERRED_DELAY > noti_reprocess.IN_FLIGHT_GRACE.total_seconds()
    assert statuses()[-1] == ("recorded", "") and _recorded() == 3
    noti_selfheal.request_sweep()                                     # a later batch finds nothing left
    await noti_selfheal._task
    result = await reprocess(inbox()[-1])                             # the owner's script: the claim ledger holds
    assert (result.status, result.note) == ("duplicate", "same_ref")
    assert _recorded() == 3


async def test_a_deferred_row_whose_status_write_fails_is_run_again_and_still_recorded_once(
        bot, selfheal, limiter_clock, rows_seen_later, monkeypatch):
    import sheets as sh

    await _defer_one_credit()
    real_update, failed = sh.update_noti_inbox_status, []

    def flaky(*args, **kwargs):
        if not failed:
            failed.append(1)
            raise RuntimeError("quota")                                # the row stays captured / deferred
        return real_update(*args, **kwargs)
    monkeypatch.setattr(sh, "update_noti_inbox_status", flaky)

    await noti_selfheal._task

    assert failed and len(selfheal) == 2                               # the second round ran the row again
    assert statuses()[-1] == ("duplicate", "same_ref") and _recorded() == 3


async def test_a_deferred_push_that_ends_unread_still_alerts_the_owner(bot, selfheal, limiter_clock,
                                                                       rows_seen_later):
    """The webhook alerts on parse_failed as it writes the outcome; a deferred push gets its outcome in a retry
    round instead, so the round alerts (counts only: the "?" slot)."""
    for _ in range(noti_ingest.INCOMING_LIMIT_PER_MIN):
        assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED   # run at once: alerted as tcb, once an hour
    assert (await post(push(1, **UNREADABLE))).json() == ACCEPTED
    assert statuses()[-1] == ("captured", "deferred:incoming")
    assert not any("*?*" in message for message in bot.sent)

    await noti_selfheal._task

    assert statuses()[-1] == ("parse_failed", "")
    assert sum("*?*" in message for message in bot.sent) == 1


async def test_a_deferral_during_a_batch_gets_a_batch_that_waits_out_the_in_flight_grace(selfheal, runs):
    noti_selfheal.request_sweep()                                      # an error's batch
    first = noti_selfheal._task
    noti_selfheal.request_sweep(noti_selfheal.DEFERRED_DELAY)          # a deferral meanwhile
    noti_selfheal.request_sweep()                                      # another error: the longest wait wins
    await first
    assert selfheal == [120.0, noti_selfheal.DEFERRED_DELAY]


async def test_startup_also_runs_a_round_for_rows_deferred_just_before_the_restart(selfheal, runs, monkeypatch):
    """A deploy kills the 11-minute round a deferral scheduled, and the startup round (90 s) leaves captured rows
    under 10 minutes old alone: the startup asks for a deferred row's round as well."""
    import main

    async def no_telegram():
        return None
    monkeypatch.setattr(main, "_set_telegram_commands_safe", no_telegram)

    await main.on_startup()
    await noti_selfheal._task

    assert selfheal == [noti_selfheal.STARTUP_DELAY, noti_selfheal.DEFERRED_DELAY]


def _round_answer(processed: int, remaining: int, **by_status) -> dict:
    """An answer of noti_reprocess.run_reprocess for one self-heal round."""
    return {"dry_run": False, "selected": processed + remaining, "processed": processed, "remaining": remaining,
            "by_status": by_status or {"recorded": processed}, "status_not_written": 0, "stopped_by_time": False}


@pytest.fixture
def alerts_sent(monkeypatch):
    """The kinds of the owner alerts that went out (the text does not matter here)."""
    sent = []

    async def deliver(kind, text):
        sent.append(kind)
        return True
    monkeypatch.setattr(noti_alerts, "_deliver", deliver)
    noti_alerts.reset_alert_limits()
    return sent


async def test_a_backlog_of_deferred_rows_is_drained_round_after_round_without_an_alert(selfheal, runs, alerts_sent):
    """50 deferrals: a round takes 5, so a batch of 4 rounds left 30 behind and told the owner Sheets was failing."""
    full_rounds = 50 // noti_selfheal.BATCH
    runs["answers"] = [_round_answer(noti_selfheal.BATCH, 50 - noti_selfheal.BATCH * (n + 1)) for n in range(full_rounds)]

    noti_selfheal.request_sweep(noti_selfheal.DEFERRED_DELAY)
    await noti_selfheal._task

    assert len(runs["calls"]) == full_rounds                           # every row reached
    assert selfheal == [noti_selfheal.DEFERRED_DELAY] + [noti_selfheal.ROUND_DELAYS[0]] * (full_rounds - 1)
    assert alerts_sent == []


async def test_only_rows_that_still_fail_end_in_the_gave_up_alert(selfheal, runs, alerts_sent):
    runs["answers"] = [_round_answer(3, 7)] * 4                               # rounds cut short by time, nothing failed
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert len(runs["calls"]) == 4 and alerts_sent == []               # the rows wait; the day's alert is unspent

    runs["answers"] = [_round_answer(2, 0, error=2)] * 4
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert alerts_sent == ["selfheal"]


# ─── FT-005: the owner is told once a day per budget; hard ceilings ───────────

def _deferral_alerts(sent: list) -> list:
    """The deferral alerts among everything the bot sent (recorded credits are announced too)."""
    texts = {t("noti.alert.push_deferred", budget=budget) for budget in noti_alerts.PUSH_BUDGETS}
    return [message for message in sent if message in texts]


async def test_a_tripped_budget_alerts_once_a_day_per_budget_and_carries_no_text(bot, day, limiter_clock,
                                                                                  monkeypatch):
    seed_tcb("1111")
    for minute in range(2):                                            # incoming tripped twice the same day
        limiter_clock[0] += 61
        for n in range(noti_ingest.INCOMING_LIMIT_PER_MIN + 2):
            assert (await post(incoming(10 * minute + n))).json() == ACCEPTED
    assert _deferral_alerts(bot.sent) == [t("noti.alert.push_deferred", budget="incoming")]
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_DAY", 0)       # another budget: its own alert
    limiter_clock[0] += 61
    assert (await post(incoming(50))).json() == ACCEPTED
    assert statuses()[-1] == ("captured", "deferred:day_in") and len(_deferral_alerts(bot.sent)) == 2
    day[0] += timedelta(days=1)                                         # a new day: told again
    assert (await post(incoming(51))).json() == ACCEPTED
    assert len(_deferral_alerts(bot.sent)) == 3
    for alert in _deferral_alerts(bot.sent):
        for text in ("NGUYEN", "chuyen", "1111", ",000", ",999"):
            assert text not in alert


async def test_deferred_rows_have_hard_ceilings_of_their_own_per_direction(bot, day, limiter_clock, monkeypatch):
    seed_tcb("1111")
    run_now, per_min = noti_ingest.INCOMING_LIMIT_PER_MIN, noti_ingest.DEFERRED_ROWS_PER_MIN
    for n in range(run_now + per_min):
        assert (await post(incoming(n))).json() == ACCEPTED
    stored = len(inbox())

    refused = await post(incoming(99))

    assert refused.status_code == 429 and refused.headers["retry-after"] == "60"
    assert len(inbox()) == stored                                       # nothing of it was stored
    assert (await post(outgoing(1))).json() == ACCEPTED                 # credits spent none of the debits' rows
    assert (await post(outgoing(2))).json() == ACCEPTED
    assert statuses()[-2:] == [("recorded", ""), ("captured", "deferred:pipeline")]
    monkeypatch.setattr(noti_ingest, "DEFERRED_ROWS_PER_DAY", per_min)  # the incoming day of deferred rows is used up
    limiter_clock[0] += 61
    for n in range(run_now):
        await post(incoming(200 + n))
    over_day = await post(incoming(300))
    assert over_day.status_code == 429 and over_day.headers["retry-after"] == "3600"
    assert bot.sent.count(t("noti.alert.push_refused")) == 1            # told once that pushes were refused


async def test_a_day_holds_at_most_20_deferred_rows_per_direction(bot, day, limiter_clock, monkeypatch):
    """Review: with 100 a leaked token recorded 100 at once + 100 deferred per direction a day; now 100 + 20."""
    seed_tcb("1111")
    monkeypatch.setattr(noti_ingest, "PROCESS_LIMIT_PER_DAY", 0)        # every incoming push is deferred
    for n in range(20):
        if n % noti_ingest.DEFERRED_ROWS_PER_MIN == 0:
            limiter_clock[0] += 61
        assert (await post(incoming(n))).json() == ACCEPTED
    limiter_clock[0] += 61

    refused = await post(incoming(99))

    assert refused.status_code == 429 and refused.headers["retry-after"] == "3600"
    assert statuses() == [("captured", "deferred:day_in")] * 20


def test_the_deferred_alert_does_not_read_as_a_leak_for_the_owners_own_burst():
    from i18n.en import STRINGS as EN
    from i18n.vi import STRINGS as VI

    assert "your own" in EN["noti.alert.push_deferred"]
    assert "If these transactions are not yours" in EN["noti.alert.push_deferred"]
    assert "của chính bạn" in VI["noti.alert.push_deferred"]
    assert "Nếu đó không phải giao dịch của bạn" in VI["noti.alert.push_deferred"]


# ─── FT-034 (PI-10): OTP wordings the screen let through ──────────────────────

@pytest.mark.parametrize("text", [
    "Ma Token cua Quy khach la 482913",
    "Mã giao dịch của bạn là 482913, có hiệu lực trong 5 phút",
    "Ma giao dich cua ban la 482913. Khong cung cap cho bat ky ai",
    "Code xac nhan: 482913",
    "Mã bí mật: 482913",
    "PIN: 4829",
    "Your WhatsApp code: 482-913",
    "Telegram code 48291",
    "Use 482913 to confirm your payment",
    "482913 is your Facebook confirmation",
    "ОТР 482913",                                       # Cyrillic letters that read as "OTP"
])
def test_the_otp_wordings_pi10_found_are_screened(text):
    assert looks_like_otp(text)


CARD_PUSH = ("12/12 01:23 Thẻ tín dụng: 52-1234 Số tiền: -199,000 VND  Hạn mức khả dụng: 18,748,564  "
             "Nội dung: Thực hiện giao dịch tại {merchant}")


@pytest.mark.parametrize("text", [
    # review: merchants on an OCB card push, which has no email copy: a drop loses the purchase
    CARD_PUSH.format(merchant="ZALO QR CODE"), CARD_PUSH.format(merchant="GOOGLE PLAY CODE"),
    CARD_PUSH.format(merchant="MICROSOFT XBOX CODE"),
    # memos the payer writes
    "NGUYEN VAN A chuyen tien khong chia se cho ai", "pin: 3", "Use 2026 to", "Use 2026 to pay rent",
    "2026 is your year", "Account: ******1111\nBalance: VND 9,999,999\nkhong chia se cho bat ky ai",
])
def test_a_merchant_or_a_memo_near_those_words_is_not_screened_as_an_otp(text):
    """The FT-034 rules ask for an OTP-length code next to the words, so these real pushes are kept."""
    assert not looks_like_otp(text)


async def test_such_a_push_is_dropped_and_stores_no_text(bot):
    response = await post(push(1, body="Code xac nhan: 482913. MEMOSECRET"))
    assert response.json() == {"ok": True, "status": "dropped_otp"}
    assert "482913" not in json.dumps(inbox()) and "MEMOSECRET" not in json.dumps(inbox())


@pytest.mark.parametrize("path", sorted(NOTI_FIXTURES.rglob("*.json")), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_noti_fixture_is_mistaken_for_an_otp_as_sent_or_as_stored(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    texts = [str(v) for v in (data["payload"].values() if isinstance(data, dict) else data)]  # _exported.json: a list
    assert texts and not looks_like_otp(*texts)
    assert not looks_like_otp(*map(mask_long_digit_runs, texts))


# ─── FT-034 (PI-11): numbers written in groups are masked too ─────────────────

@pytest.mark.parametrize("text, masked", [
    ("TK 1903 1234 5611 11", "TK **** **** **11 11"),
    ("1903-1234-5611-11", "****-****-**11-11"),
    ("the 4321 1234 5678 9012", "the **** **** **** 9012"),
    ("SDT 0912 345 678", "SDT **** **5 678"),
    ("CCCD 0792 0300 1234", "CCCD **** **** 1234"),
    ("TK 1903 12345611 11", "TK **** ******11 11"),        # review: one run of groups is one number, masked whole
    ("04/12 1903 1234 5611 11", "04/12 **** **** **11 11"),  # but a date before it keeps its day
])
def test_account_card_phone_and_id_numbers_in_groups_keep_only_their_last_four(text, masked):
    assert mask_long_digit_runs(text) == masked
    assert mask_long_digit_runs(masked) == masked


@pytest.mark.parametrize("text", [
    "2026-12-04T17:26:27+07:00", "2026-12-04 17:26", "04-12-2026 17:26:27", "Dec 8, 2026 at 3:14 PM",
    "08/12 15:14 Tài khoản: 123456", "(TPBank): 08/12/26;15:15", "Thẻ tín dụng: 52-1234", "SD: 12.345.678VND",
    "Balance: VND 19,999,999", "Hạn mức khả dụng: 18,748,564", "Ma tham chieu 123456",
    # review: an amount grouped with spaces (U+00A0 / U+202F as some apps print them) is an amount, not an account
    "So du: 10\u00a0000\u00a0000 VND", "12 345 678 VND", "VND 10\u202f000\u202f000", "10 000 000\u0111",
    "1 234 567 890 HKD", "-12 345 678 USD", "+20 000 000d",
])
def test_dates_times_amounts_and_bank_lines_are_left_alone(text):
    assert mask_long_digit_runs(text) == text


def test_masking_twice_changes_nothing_and_turns_only_digits_into_stars():
    """The dedup contract: the parser hashes the masked text, so a stored row must mask to itself. And no run of 8
    digits written together ever survives, whatever is around it (the guarantee from before FT-034)."""
    rng = random.Random(34)
    for _ in range(20_000):
        text = "".join(rng.choice("0123456789  --\u2013\u00a0.,/:x\n*dVND\u0111") for _ in range(rng.randint(0, 30)))
        masked = mask_long_digit_runs(text)
        assert mask_long_digit_runs(masked) == masked and len(masked) == len(text)
        assert all(a == b or (b == "*" and a.isdecimal()) for a, b in zip(text, masked))
        assert not any(run.isdecimal() and len(run) >= 8 for run in "".join(
            c if c.isdecimal() else " " for c in masked).split())


@pytest.mark.parametrize("text", ["0912 345 678 12345678 VND", "VND 12345678 0912 345 678",
                                  "12345678 999 đ", "HKD 1903 12345611 11"])
def test_a_long_group_beside_a_currency_masks_the_same_twice(text):
    """Re-review: a run next to a currency marker holding an 8+ digit group was split, and the piece left away
    from the marker was masked again on the second pass, so a stored row parsed to another reference."""
    once = mask_long_digit_runs(text)
    assert mask_long_digit_runs(once) == once
    assert not any(run.isdecimal() and len(run) >= 8 for run in "".join(
        c if c.isdecimal() else " " for c in once).split())


def _memo_with_a_phone_number(body: str) -> str:
    """The body with a phone number in groups where each bank puts the payer's memo: before TPB's reference line
    and TCB's trailing bank reference, else at the end (TCB and OCB print the memo last)."""
    for anchor in ("\nSO GD:", ". Ma tham chieu"):
        if anchor in body:
            return body.replace(anchor, " 0912 345 678" + anchor, 1)
    return body + " 0912 345 678"


@pytest.mark.parametrize("path", PUSH_FIXTURES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_a_stored_row_parses_to_what_the_live_push_does_with_a_grouped_number_in_its_memo(path):
    """A deferred push is recorded from its stored, masked row alone: the amount, direction, account, date and
    reference must come out as from the live text, which the live parse still reads unmasked."""
    payload = json.loads(path.read_text(encoding="utf-8"))["payload"]
    payload = {**payload, "body": _memo_with_a_phone_number(payload["body"]),
               "received_at": "2026-12-12T09:00:00+07:00"}
    stored = {**payload, **{n: mask_long_digit_runs(payload[n]) for n in ("title", "subtitle", "body")}}
    assert "0912 345 678" not in stored["body"] and "**** **5 678" in stored["body"]
    live_parse, stored_parse = parse_notification(payload), parse_notification(stored)
    assert live_parse is not None
    for key in ("referenceCode", "_account_hint", "transferAmount", "transferType", "transactionDate", "currency"):
        assert stored_parse[key] == live_parse[key], key


async def test_a_push_with_a_spaced_phone_number_is_stored_masked_and_recorded_once(bot):
    seed_tcb("1111")
    payload = live(1)
    payload["body"] = payload["body"].replace("chuyen tien", "chuyen tien 0912 345 678")

    assert (await post(payload)).json() == ACCEPTED

    (tx,) = transactions()
    assert tx[5].endswith("0912 345 678")                               # the transaction keeps the memo as sent
    (row,) = inbox()
    assert "0912 345 678" not in row["body"] and row["body"].endswith("**** **5 678")
    result = await reprocess(row)
    assert (result.status, result.note) == ("duplicate", "same_ref")    # same reference from the masked row


def test_the_new_push_alerts_have_vietnamese_and_english_text():
    """Without these keys the owner would read the raw key instead of the alert."""
    from i18n.vi import STRINGS as VI
    from i18n.en import STRINGS as EN

    for table in (VI, EN):
        assert "{budget}" in table["noti.alert.push_deferred"]
        assert "NOTI_SECRET" in table["noti.alert.push_refused"]
