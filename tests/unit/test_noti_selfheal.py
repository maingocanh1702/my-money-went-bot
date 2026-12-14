"""handlers/noti_selfheal.py: the bot retries by itself a notification it could not record.

Pinned: when a round is scheduled (a 503 outcome and startup, nothing else), what a round runs (the owner's reprocess,
over `error` and `processing` rows only), when a batch stops, the alert when it gives up, and the case this exists
for: a notification refused while Sheets was over quota is recorded by the next round, once.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import handlers.sepay as sepay
import sheets as sh
from handlers import noti_alerts, noti_reprocess, noti_selfheal
from i18n.core import t

from tests.unit.test_noti_webhook import (  # noqa: F401  (fixture import)
    ACCEPTED, bot, fake_world, inbox, limiter_clock, post, push, seed_tcb, statuses, transactions,
)


@pytest.fixture
def selfheal(monkeypatch):
    """The module switched on, its waits recorded instead of slept."""
    monkeypatch.setattr(noti_selfheal, "ENABLED", True)
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        await asyncio.sleep(0)
    monkeypatch.setattr(noti_selfheal, "_sleep", sleep)
    noti_selfheal.reset()
    yield waits
    noti_selfheal.reset()


def _result(**over):
    base = {"dry_run": False, "selected": 1, "processed": 1, "remaining": 0, "by_status": {"recorded": 1},
            "status_not_written": 0, "stopped_by_time": False}
    base.update(over)
    return base


@pytest.fixture
def runs(monkeypatch):
    """noti_reprocess.run_reprocess replaced: the answers it gives in turn, and the calls it got."""
    state = {"answers": [], "calls": []}

    async def fake(**kwargs):
        state["calls"].append(kwargs)
        return state["answers"].pop(0) if state["answers"] else _result(selected=0, processed=0, by_status={})
    monkeypatch.setattr(noti_reprocess, "run_reprocess", fake)
    return state


# ─── When a round is scheduled ───────────────────────────────────

async def test_disabled_schedules_nothing(monkeypatch):
    monkeypatch.setattr(noti_selfheal, "ENABLED", False)
    noti_selfheal.request_sweep()
    assert noti_selfheal._task is None


async def test_a_batch_waits_the_first_delay_then_the_rounds_run_only_while_something_still_fails(selfheal, runs):
    runs["answers"] = [_result(by_status={"error": 1}), _result(by_status={"recorded": 1})]
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert selfheal == [120.0, 300.0]                         # the second round found nothing failing: the batch stopped
    assert len(runs["calls"]) == 2


async def test_the_startup_round_uses_its_own_first_delay(selfheal, runs):
    noti_selfheal.request_sweep(first_delay=noti_selfheal.STARTUP_DELAY)
    await noti_selfheal._task
    assert selfheal == [noti_selfheal.STARTUP_DELAY]          # nothing was selected: one round, no more


async def test_a_round_asks_only_for_error_and_processing_rows_of_the_last_hours(selfheal, runs):
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    (call,) = runs["calls"]
    assert call["kinds"] == frozenset({"error", "processing"}) and call["dry_run"] is False
    assert call["limit"] == noti_selfheal.BATCH
    age = datetime.now(timezone.utc) - call["since"]
    assert timedelta(hours=11) < age < timedelta(hours=13)


async def test_a_second_request_while_a_batch_runs_starts_one_more_batch_after_it(selfheal, runs):
    runs["answers"] = [_result(by_status={"recorded": 1})]
    noti_selfheal.request_sweep()
    first = noti_selfheal._task
    noti_selfheal.request_sweep()                              # a failure arrived meanwhile
    assert noti_selfheal._task is first                        # still one task
    await first
    assert selfheal == [120.0, 120.0]                          # the first batch, then the one the request asked for


# ─── When it stops, and when it gives up ─────────────────────────

async def test_a_batch_that_never_clears_alerts_once_with_the_count_and_keeps_the_rows(selfheal, runs, monkeypatch):
    sent = []

    async def deliver(kind, text):
        sent.append(text)
        return True
    monkeypatch.setattr(noti_alerts, "_deliver", deliver)
    noti_alerts.reset_alert_limits()
    runs["answers"] = [_result(by_status={"error": 2}, selected=2, processed=2)] * 4
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert selfheal == [120.0, 300.0, 900.0, 1800.0]
    assert sent == [t("noti.alert.selfheal_gave_up", count=2)]

    runs["answers"] = [_result(by_status={"error": 2}, selected=2, processed=2)] * 4
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert len(sent) == 1                                      # once a day


async def test_capture_mode_stops_the_batch_without_an_alert(selfheal, runs, monkeypatch):
    sent = []
    monkeypatch.setattr(noti_alerts, "_deliver", lambda kind, text: sent.append(text))
    runs["answers"] = [{"refused": "capture_mode"}]
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert selfheal == [120.0] and sent == []


async def test_a_busy_or_unreadable_inbox_is_tried_again_later(selfheal, runs):
    runs["answers"] = [{"busy": True}, {"error": "APIError"}, _result(by_status={"recorded": 1})]
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert selfheal == [120.0, 300.0, 900.0]                   # busy, unreadable, then recorded: nothing left, stop
    assert len(runs["calls"]) == 3


async def test_a_round_that_raises_does_not_kill_the_task(selfheal, monkeypatch):
    async def boom(**kwargs):
        raise RuntimeError("quota")
    monkeypatch.setattr(noti_reprocess, "run_reprocess", boom)
    noti_selfheal.request_sweep()
    await noti_selfheal._task                                  # no exception out of the task
    assert len(selfheal) == 4                                  # it kept its schedule


async def test_rows_beyond_the_batch_count_as_still_to_do(selfheal, runs):
    runs["answers"] = [_result(selected=9, processed=5, remaining=4, by_status={"recorded": 5})]
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert len(runs["calls"]) >= 2                             # more rows remained: another round followed


# ─── The case it exists for ──────────────────────────────────────

async def test_a_notification_refused_for_quota_is_recorded_by_the_next_round_once(bot, selfheal, monkeypatch):
    seed_tcb("1111")
    real = sepay.handle_trusted_noti_transaction
    fails = {"left": 1}

    async def flaky(parsed, **kwargs):
        if fails["left"]:
            fails["left"] -= 1
            raise RuntimeError("Quota exceeded")               # what the Sheets read quota looks like to the pipeline
        return await real(parsed, **kwargs)
    monkeypatch.setattr(sepay, "handle_trusted_noti_transaction", flaky)

    response = await post(push(1))
    assert response.status_code == 503
    assert [s for s, _ in statuses()] == ["error"] and transactions() == []
    task = noti_selfheal._task
    assert task is not None and not task.done()                # the failure scheduled the retry by itself

    await task
    assert selfheal[0] == 120.0
    assert [s for s, _ in statuses()] == ["recorded"]
    assert len(transactions()) == 1                            # recorded, once

    noti_selfheal.request_sweep()                              # a later batch finds nothing left to do
    await noti_selfheal._task
    assert len(transactions()) == 1


async def test_a_parse_failed_row_is_left_alone(bot, selfheal):
    seed_tcb("1111")
    bad = push(1, body="Account: ******1111\nSo tien: 10,000 VND\nMEMOSECRET", title="+ VND 10,000")
    assert (await post(bad)).json() == ACCEPTED
    assert [s for s, _ in statuses()] == ["parse_failed"]
    noti_selfheal.request_sweep()
    await noti_selfheal._task
    assert [s for s, _ in statuses()] == ["parse_failed"] and transactions() == []
