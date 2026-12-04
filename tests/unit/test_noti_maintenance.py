"""Noti Inbox housekeeping (noti-ingestion Phase 1): retention by age, the cron routes that run it, and the
row cap the endpoint enforces after every append.

The tab holds notification text for weeks, and the 10M-cell limit is per workbook: a full workbook fails every
append, the money path included. So rows age out daily and the tab never grows past its cap, and neither job
may ever fail a capture, a cron call, or print what the rows hold.
"""
import asyncio
from datetime import datetime, timedelta

import pytest
import pytz
from httpx import ASGITransport, AsyncClient

import sheets as sh
from handlers import noti_inbox_maintenance as maintenance
from handlers.noti_inbox_maintenance import run_noti_inbox_maintenance
from i18n.core import t

from tests.unit.test_noti_webhook import (  # noqa: F401  (fixture import)
    alert_clock,
    bot,
    fake_world,
    inbox,
    post,
    push,
    statuses,
)

TZ = pytz.timezone("Asia/Ho_Chi_Minh")
NOW = TZ.localize(datetime(2026, 12, 4, 2, 30))
CRON = "test-cron-secret-0123456789abcdef"


def stored(received_at: str, body: str) -> dict:
    return {"received_at": received_at, "platform": "ios", "bank_hint": "tcb", "title": "+ VND 10,000",
            "body": body, "status": "recorded", "note": ""}


def bodies(fake_ss) -> list[str]:
    return [row[6] for row in fake_ss._sheets["Noti Inbox"].get_all_values()[1:]]


# ─── Retention ──────────────────────────────────────────────────────────────

async def test_retention_deletes_only_the_rows_older_than_the_window(fake_ss, monkeypatch, capsys):
    monkeypatch.setattr(maintenance, "NOTI_INBOX_RETENTION_DAYS", 30)
    for body, age in (("MEMO-45d", timedelta(days=45)), ("MEMO-30d1m", timedelta(days=30, minutes=1)),
                      ("MEMO-30d", timedelta(days=30)), ("MEMO-1d", timedelta(days=1))):
        sh.append_noti_inbox_row(stored((NOW - age).isoformat(timespec="seconds"), body))
    sh.append_noti_inbox_row(stored("not a date", "MEMO-undated"))       # what cannot be dated is kept

    assert await run_noti_inbox_maintenance(now=NOW) == 2

    rows = fake_ss._sheets["Noti Inbox"].get_all_values()
    assert rows[0] == sh.NOTI_INBOX_HEADER
    assert bodies(fake_ss) == ["MEMO-30d", "MEMO-1d", "MEMO-undated"]
    out = capsys.readouterr().out
    assert "[noti-maint] retention deleted 2 rows" in out
    assert "MEMO" not in out and "10,000" not in out


async def test_retention_follows_the_configured_number_of_days(fake_ss, monkeypatch):
    monkeypatch.setattr(maintenance, "NOTI_INBOX_RETENTION_DAYS", 7)
    for body, days in (("old", 8), ("young", 6)):
        sh.append_noti_inbox_row(stored((NOW - timedelta(days=days)).isoformat(), body))
    assert await run_noti_inbox_maintenance(now=NOW) == 1
    assert bodies(fake_ss) == ["young"]


async def test_retention_without_an_explicit_time_uses_now(fake_ss, monkeypatch):
    monkeypatch.setattr(maintenance, "NOTI_INBOX_RETENTION_DAYS", 30)
    real_now = datetime.now(TZ)
    for body, days in (("old", 31), ("fresh", 0)):
        sh.append_noti_inbox_row(stored((real_now - timedelta(days=days)).isoformat(), body))
    assert await run_noti_inbox_maintenance() == 1
    assert bodies(fake_ss) == ["fresh"]


async def test_retention_without_a_tab_does_nothing_and_creates_nothing(fake_ss):
    assert await run_noti_inbox_maintenance(now=NOW) == 0
    assert "Noti Inbox" not in fake_ss._sheets


async def test_retention_never_raises_and_logs_the_class_name_only(fake_ss, monkeypatch, capsys):
    def down(_cutoff):
        raise RuntimeError("Sheets down while deleting MEMO-SECRET")

    monkeypatch.setattr(sh, "delete_noti_inbox_rows_older_than", down)
    assert await run_noti_inbox_maintenance(now=NOW) == 0
    out = capsys.readouterr().out
    assert "[noti-maint] retention failed: RuntimeError" in out and "MEMO-SECRET" not in out


# ─── The cron routes ────────────────────────────────────────────────────────

@pytest.fixture
def cron(monkeypatch):
    """main with a cron secret, and spies where the maintenance and the recap would start. Yields what started."""
    import main

    started = []

    async def maintenance_task():
        started.append("maintenance")

    async def recap_task():
        started.append("recap")

    monkeypatch.setattr(main, "CRON_SECRET", CRON)
    monkeypatch.setattr(main, "run_noti_inbox_maintenance", maintenance_task)
    monkeypatch.setattr(main, "send_daily_recap", recap_task)
    return started


async def trigger(path, *, secret=None, bearer=None):
    import main

    headers = {"Authorization": f"Bearer {bearer}"} if bearer is not None else {}
    params = {"secret": secret} if secret is not None else {}
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        response = await client.post(path, params=params, headers=headers)
    for _ in range(3):
        await asyncio.sleep(0)       # let the tasks the route created run
    return response


@pytest.mark.parametrize("path", ["/trigger/noti-inbox-maintenance", "/trigger/daily-recap"])
async def test_a_cron_call_without_the_secret_is_refused_and_starts_nothing(cron, path):
    for credentials in ({}, {"secret": "wrong"}, {"bearer": "wrong"}, {"bearer": CRON + "x"}):
        response = await trigger(path, **credentials)
        assert response.status_code == 403, credentials
        assert response.json() == {"error": True, "message": "invalid cron secret"}
    assert cron == []


@pytest.mark.parametrize("credentials", [{"bearer": CRON}, {"secret": CRON}])
@pytest.mark.parametrize("path, started", [
    ("/trigger/noti-inbox-maintenance", ["maintenance"]),
    ("/trigger/daily-recap", ["maintenance", "recap"]),     # decision 5: the recap route runs retention too
])
async def test_the_cron_routes_start_the_inbox_maintenance(cron, credentials, path, started):
    response = await trigger(path, **credentials)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert sorted(cron) == started


# ─── The row cap, enforced by the endpoint ──────────────────────────────────

@pytest.fixture
def small_cap(bot, monkeypatch):
    """A cap of 10 rows, and limits high enough to fill it in one test (in either mode: capture and process have
    their own token ceilings)."""
    from handlers import noti_ingest

    monkeypatch.setattr(maintenance, "NOTI_INBOX_MAX_ROWS", 10)
    monkeypatch.setattr(noti_ingest, "TOKEN_LIMIT_PER_MIN", 100)
    monkeypatch.setattr(noti_ingest, "PROCESS_TOKEN_LIMIT_PER_MIN", 100)
    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 100)
    return bot


async def fill(count, start=0):
    for n in range(start, start + count):
        response = await post(push(1, title="Techcombank", body=f"memo {n}"))
        assert response.status_code == 200, n


async def test_the_capture_that_crosses_the_cap_succeeds_and_only_the_oldest_rows_go(small_cap, monkeypatch,
                                                                                    alert_clock):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    real_trim, trims = sh.trim_noti_inbox_to_cap, []
    monkeypatch.setattr(sh, "trim_noti_inbox_to_cap", lambda cap: trims.append(cap) or real_trim(cap))
    await fill(10)
    assert len(inbox()) == 10 and small_cap.sent == []             # at the cap is not over it...
    assert trims == []                                             # ...and costs no Sheets read for a trim

    crossing = await post(push(1, title="Techcombank", body="memo 10"))

    assert crossing.status_code == 200 and crossing.json() == {"ok": True, "status": "captured"}
    assert [row["body"] for row in inbox()] == [f"memo {n}" for n in range(2, 11)]   # down to 90 percent
    assert small_cap.sent == [t("noti.alert.inbox_trimmed", cap=10, count=2)]

    await fill(2, start=11)                                        # crosses again the same day: trimmed, quiet
    assert [row["body"] for row in inbox()] == [f"memo {n}" for n in range(4, 13)]
    assert len(small_cap.sent) == 1
    alert_clock[0] += timedelta(days=1)
    await fill(2, start=13)                                        # the next day it alerts again
    assert len(small_cap.sent) == 2


async def test_in_process_mode_the_crossing_row_keeps_its_status_and_the_answer(small_cap, alert_clock):
    await fill(10)
    crossing = await post(push(1, title="Techcombank", body="memo 10"))

    assert crossing.json() == {"ok": True, "status": "accepted"}            # the outcome is in the row
    assert len(inbox()) == 9 and inbox()[-1]["body"] == "memo 10"
    assert statuses()[-1] == ("skipped_non_tx", "")
    assert small_cap.sent == [t("noti.alert.inbox_trimmed", cap=10, count=2)]


async def test_a_dropped_otp_row_can_cross_the_cap_too(small_cap, alert_clock):
    await fill(10)
    response = await post(push(1, title="Techcombank", body="Ma OTP cua ban la 482913"))

    assert response.json() == {"ok": True, "status": "dropped_otp"}
    assert len(inbox()) == 9 and statuses()[-1] == ("dropped_otp", "")
    assert len(small_cap.sent) == 1


async def test_a_trim_that_fails_never_changes_the_answer(small_cap, monkeypatch, capsys):
    def down(_cap):
        raise RuntimeError("Sheets down")

    monkeypatch.setattr(sh, "trim_noti_inbox_to_cap", down)
    await fill(10)
    crossing = await post(push(1, title="Techcombank", body="memo 10"))

    assert crossing.status_code == 200 and crossing.json() == {"ok": True, "status": "accepted"}
    assert len(inbox()) == 11 and small_cap.sent == []
    assert "[noti-maint] row cap failed: RuntimeError" in capsys.readouterr().out
