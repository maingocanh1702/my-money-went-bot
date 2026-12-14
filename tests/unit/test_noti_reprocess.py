"""Reprocessing Noti Inbox rows runs INSIDE the bot: handlers/noti_reprocess.py, POST /trigger/noti-reprocess and
scripts/noti_reprocess.py, the thin client of that route.

The pipeline's write ordering is per process, so a second process (the owner's laptop) running it next to the live
bot could put two writes on one row and lose a transaction. What is pinned here is what keeps the bot-side run safe:
the rows it selects (never a newer captured row, never one stored in capture mode and never a Phase 0 sample unless
asked), that a dry run (the default) runs and writes nothing, that a real run is refused while the bot only captures,
that only the owner's secret gets in, that one run goes at a time, that every row is written back through the identity
the sheet checks, that one failing row does not stop the rest, that a second run changes nothing, that a client loop
visits every row once (a (received_at, sheet row) cursor, however many rows share a second), that a recovered
transaction is followed by a wait (it costs a dozen calls of a quota the live bot shares) and that a call stops after
a time box, and that nothing it answers or prints is notification text. The clock and the sleeper are fakes in this
file: nothing here really waits. The client is tested over a fake HTTP layer; the real pipeline is used end to end.
"""
import asyncio
import json
import socket
import subprocess
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import pytest
from httpx import ASGITransport, AsyncClient

import sheets as sh
from handlers import noti_ingest, noti_process
from handlers import noti_reprocess as nr
from tests.unit.test_phase1_sepay_flow import fake_world, _seed_account  # noqa: F401  (fixture import)

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import noti_reprocess as client  # noqa: E402  (the script: a client of the route)

VN = timezone(timedelta(hours=7))
NOW = datetime(2026, 12, 4, 18, 0, 0, tzinfo=VN)
CRON = "test-cron-secret-0123456789abcdef"
ROUTE = "/trigger/noti-reprocess"
SECRET_TEXT = "SECRET MEMO NGUYEN VAN A 19031234567888"
# The production numbers, read before any fixture changes them.
PRODUCTION = {"pause": nr.PAUSE_SEC, "write_pause": nr.STATUS_WRITE_PAUSE_SEC,
              "pipeline_pause": nr.PIPELINE_PAUSE_SEC, "box": nr.MAX_RUN_SECONDS}
THE_SECOND = datetime(2026, 12, 3, 10, 0, 0, tzinfo=VN)   # rows that share one received_at, and rows around it


class Result(NamedTuple):
    """Same shape as handlers.noti_process.NotiResult."""
    status: str
    note: str = ""
    http_status: int = 200


class FakeTime:
    """The module's clock and sleeper, replaced: sleeping moves the clock and nothing really waits."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def ticks(monkeypatch):
    """Every test in this file runs on a fake clock and a fake sleeper, with no wait between rows and the bot in
    process mode (a developer's own NOTI_MODE must not decide a test). Pacing tests ask for real_waits."""
    fake = FakeTime()
    monkeypatch.setattr(nr, "_clock", fake.clock)
    monkeypatch.setattr(nr, "_sleep", fake.sleep)
    monkeypatch.setattr(nr, "PAUSE_SEC", 0.0)
    monkeypatch.setattr(nr, "STATUS_WRITE_PAUSE_SEC", 0.0)
    monkeypatch.setattr(nr, "PIPELINE_PAUSE_SEC", 0.0)
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "process")
    return fake


@pytest.fixture
def real_waits(monkeypatch):
    """The production waits and time box, for the tests about pacing (the sleeper and the clock are still fakes)."""
    monkeypatch.setattr(nr, "PAUSE_SEC", PRODUCTION["pause"])
    monkeypatch.setattr(nr, "STATUS_WRITE_PAUSE_SEC", PRODUCTION["write_pause"])
    monkeypatch.setattr(nr, "PIPELINE_PAUSE_SEC", PRODUCTION["pipeline_pause"])
    monkeypatch.setattr(nr, "MAX_RUN_SECONDS", PRODUCTION["box"])


def _ago(seconds: float, now: datetime = NOW) -> str:
    return (now - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _row(n=2, status="captured", age=3600, bank="tcb", note="", **extra):
    row = {
        "received_at": _ago(age), "platform": "ios", "bank_hint": bank, "app_id": "", "title": "+ VND 10,000",
        "subtitle": "", "body": "Account: ******1111\nBalance: VND 9,999,999\nNGUYEN VAN A chuyen tien",
        "posted_at": "Dec 4, 2026 at 5:26 PM", "notif_key": "", "device_id": "iphone-1",
        "client_version": "ios-shortcut-1", "status": status, "note": note, "_row": n,
    }
    row.update(extra)
    return row


def _cut_off(n=2, age=3600, **extra):
    """A `captured` row a process-mode run left behind: its note says `processing`."""
    return _row(n, "captured", age=age, note="processing", **extra)


def _at(n, second, status="error", **extra):
    """A row on sheet row n received `second` seconds after THE_SECOND."""
    return _row(n, status, received_at=(THE_SECOND + timedelta(seconds=second)).isoformat(timespec="seconds"), **extra)


def _numbers(rows, now=NOW, since=None, include_capture=False, include_unmarked=False, after_row=0):
    return [r["_row"] for r in nr.select_rows(rows, now, since, include_capture, include_unmarked, after_row).rows]


# ─── which rows ──────────────────────────────────────────────────

@pytest.mark.parametrize("status, expected", [
    ("parse_failed", True), ("error", True), ("captured", True),
    ("recorded", False), ("duplicate", False), ("excluded", False), ("cancellation", False),
    ("skipped_non_tx", False), ("dropped_otp", False), ("", False), ("something_new", False),
])
def test_selection_by_status(status, expected):
    assert bool(_numbers([_row(status=status, age=3600, note="processing")])) is expected


def test_the_status_is_read_without_regard_to_case_or_spaces():
    assert _numbers([_row(status=" PARSE_FAILED "), _row(status="Error", n=3)]) == [2, 3]


@pytest.mark.parametrize("age_sec, expected", [
    (0, False), (60, False), (599, False),
    (600, False),                    # exactly 10 minutes: the request may still be in flight, so it is left alone
    (601, True), (3600, True), (86400 * 3, True),
])
def test_a_captured_row_is_touched_only_once_it_is_older_than_ten_minutes(age_sec, expected):
    assert bool(_numbers([_cut_off(age=age_sec)])) is expected


@pytest.mark.parametrize("status", ["parse_failed", "error"])
def test_a_failed_row_is_selected_whatever_its_age(status):
    """Only `captured` can be in flight; parse_failed and error already ended once."""
    assert _numbers([_row(status=status, age=1)])


def test_selection_keeps_the_order_it_was_given_and_the_rows_themselves():
    rows = [_row(5, "error"), _row(3, "recorded"), _row(4, "parse_failed")]
    selection = nr.select_rows(rows, NOW)
    assert selection.rows == [rows[0], rows[2]] and selection.by_kind == {"error": 1, "parse_failed": 1}
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (0, 0)


def test_since_keeps_only_rows_received_at_or_after_it():
    rows = [_row(2, "error", age=7200), _row(3, "error", age=3600), _row(4, "error", age=1800)]
    since = NOW - timedelta(seconds=3600)
    assert _numbers(rows, since=since) == [3, 4]                  # at the instant: kept
    assert _numbers(rows, since=None) == [2, 3, 4]


def test_since_does_not_loosen_the_ten_minute_rule():
    rows = [_cut_off(2, age=300), _cut_off(3, age=900)]
    assert _numbers(rows, since=NOW - timedelta(hours=1)) == [3]


def test_a_row_with_no_readable_time_is_never_called_old_or_recent():
    undated_captured = _cut_off(2, received_at="")
    undated_error = _row(3, "error", received_at="not a time")
    assert _numbers([undated_captured, undated_error]) == [3]
    assert _numbers([undated_captured, undated_error], since=NOW - timedelta(days=1)) == []


# ─── what a `captured` row is: cut off, capture mode, or a Phase 0 sample ───

def test_a_cut_off_processing_row_is_selected_and_counted_as_processing():
    selection = nr.select_rows([_cut_off(2), _cut_off(3, age=7200)], NOW)
    assert [r["_row"] for r in selection.rows] == [2, 3] and selection.by_kind == {"processing": 2}
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (0, 0)


@pytest.mark.parametrize("note", ["processing", "PROCESSING", " processing ", "something_else", "x"])
def test_any_note_but_capture_mode_and_an_empty_one_is_a_cut_off_run(note):
    selection = nr.select_rows([_row(2, "captured", note=note)], NOW)
    assert [r["_row"] for r in selection.rows] == [2] and selection.by_kind == {"processing": 1}


@pytest.mark.parametrize("note", ["capture_mode", "CAPTURE_MODE", " Capture_Mode "])
def test_a_capture_mode_note_is_read_without_regard_to_case_or_spaces(note):
    """A hand-edited note must not turn a row stored on purpose into a cut-off run that gets recorded."""
    selection = nr.select_rows([_row(2, "captured", note=note)], NOW)
    assert selection.rows == [] and selection.capture_mode_skipped == 1 and selection.unmarked_skipped == 0


@pytest.mark.parametrize("note", ["", "   ", None])
def test_an_empty_note_is_a_phase_zero_sample(note):
    selection = nr.select_rows([_row(2, "captured", note=note)], NOW)
    assert selection.rows == [] and selection.unmarked_skipped == 1 and selection.capture_mode_skipped == 0


def test_a_captured_row_stored_in_capture_mode_is_left_alone_and_counted():
    rows = [_row(2, "captured", age=3600, note="capture_mode"), _row(3, "captured", age=7200, note="capture_mode"),
            _row(4, "parse_failed")]
    selection = nr.select_rows(rows, NOW)
    assert [r["_row"] for r in selection.rows] == [4]
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (2, 0)


def test_include_capture_runs_them_and_they_are_no_longer_counted_as_skipped():
    rows = [_row(2, "captured", age=3600, note="capture_mode"), _row(3, "captured", age=7200, note="capture_mode")]
    selection = nr.select_rows(rows, NOW, include_capture=True)
    assert [r["_row"] for r in selection.rows] == [2, 3] and selection.by_kind == {"capture_mode": 2}
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (0, 0)


def test_a_phase_zero_sample_is_left_alone_and_counted_unless_asked():
    rows = [_row(2, "captured", age=3600), _row(3, "captured", age=7200), _cut_off(4)]
    selection = nr.select_rows(rows, NOW)
    assert [r["_row"] for r in selection.rows] == [4] and selection.by_kind == {"processing": 1}
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (0, 2)

    asked = nr.select_rows(rows, NOW, include_unmarked=True)
    assert [r["_row"] for r in asked.rows] == [2, 3, 4] and asked.by_kind == {"unmarked": 2, "processing": 1}
    assert (asked.capture_mode_skipped, asked.unmarked_skipped) == (0, 0)


def test_the_two_flags_are_independent():
    rows = [_row(2, "captured", note="capture_mode"), _row(3, "captured", note=""), _cut_off(4)]
    assert _numbers(rows) == [4]
    assert _numbers(rows, include_capture=True) == [2, 4]
    assert _numbers(rows, include_unmarked=True) == [3, 4]
    assert _numbers(rows, include_capture=True, include_unmarked=True) == [2, 3, 4]


def test_a_parse_failed_or_error_row_is_selected_whatever_its_note():
    """A plain parse failure has an EMPTY note: it must never be mistaken for a Phase 0 sample."""
    rows = [_row(2, "parse_failed", note=""), _row(3, "parse_failed", note="pipeline_skipped"),
            _row(4, "error", note="APIError"), _row(5, "error", note=""), _row(6, "parse_failed", note="credit_daily_cap")]
    selection = nr.select_rows(rows, NOW)
    assert len(selection.rows) == 5 and selection.by_kind == {"parse_failed": 3, "error": 2}
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (0, 0)


def test_the_selection_says_how_many_rows_of_each_kind_exist():
    rows = [_row(2, "parse_failed"), _row(3, "parse_failed"), _row(4, "error"),
            _cut_off(5), _cut_off(6), _cut_off(7),
            _row(8, "captured", note="capture_mode"), _row(9, "captured", note=""), _row(10, "captured", note="")]
    selection = nr.select_rows(rows, NOW)
    assert selection.by_kind == {"parse_failed": 2, "error": 1, "processing": 3}
    assert (selection.capture_mode_skipped, selection.unmarked_skipped) == (1, 2)


def test_only_a_row_that_would_otherwise_run_is_counted_as_skipped():
    """A row still inside the 10 minutes, or received before --since, was never a candidate."""
    rows = [_row(2, "captured", age=120, note="capture_mode"), _row(3, "captured", age=120, note=""),
            _row(4, "captured", age=7200, note="capture_mode"), _row(5, "captured", age=7200, note=""),
            _row(6, "captured", age=3600, note="capture_mode"), _row(7, "captured", age=3600, note="")]
    selection = nr.select_rows(rows, NOW, since=NOW - timedelta(seconds=4000))
    assert selection.rows == [] and (selection.capture_mode_skipped, selection.unmarked_skipped) == (1, 1)   # rows 6, 7


def test_since_never_brings_a_phase_zero_sample_back():
    """The two-run sequence: a first real run with --since, then one with none. Both leave the samples alone."""
    rows = [_row(2, "captured", age=86400 * 3), _row(3, "captured", age=3600), _cut_off(4, age=1800)]
    assert _numbers(rows, since=NOW - timedelta(hours=2)) == [4]
    assert _numbers(rows) == [4]


@pytest.mark.parametrize("text, expected", [
    ("", None),
    ("2026-12-01", datetime(2026, 12, 1, 0, 0, tzinfo=VN)),                   # a date: its midnight, Vietnam time
    ("2026-12-01T09:30", datetime(2026, 12, 1, 9, 30, tzinfo=VN)),            # no offset: Vietnam time
    ("2026-12-01 09:30:15", datetime(2026, 12, 1, 9, 30, 15, tzinfo=VN)),
    ("2026-12-01T09:30:00+07:00", datetime(2026, 12, 1, 9, 30, tzinfo=VN)),
    ("2026-12-01T02:30:00Z", datetime(2026, 12, 1, 9, 30, tzinfo=VN)),        # an offset is honoured
])
def test_parse_since(text, expected):
    assert nr.parse_since(text) == expected


@pytest.mark.parametrize("bad", ["yesterday", "01/12/2026", "2026-13-01", "2026-12-01T25:00", "2026-12-01T09"])
def test_a_bad_since_is_a_value_error(bad):
    with pytest.raises(ValueError):
        nr.parse_since(bad)


def test_a_naive_since_is_vietnam_time_not_utc():
    rows = [_row(2, "error", received_at="2026-12-01T08:59:59+07:00"), _row(3, "error", received_at="2026-12-01T09:00:00+07:00")]
    assert _numbers(rows, since=nr.parse_since("2026-12-01T09:00")) == [3]


# ─── the cursor: (received_at, sheet row), strictly after ────────

def test_since_alone_keeps_every_row_received_at_or_after_it_whatever_its_sheet_row():
    rows = [_at(9, -1), _at(2, 0), _at(30, 0), _at(5, 1)]
    assert _numbers(rows, since=THE_SECOND) == [2, 30, 5]


def test_after_row_only_matters_among_the_rows_received_at_the_since_second():
    rows = [_at(5, 0), _at(6, 0), _at(7, 0), _at(3, 1), _at(4, -1)]
    # row 6 was the last one run: rows 5 and 6 are behind the cursor, row 7 is after it, and row 3 is a later second
    # (it passes whatever its sheet row), while row 4 is an earlier second
    assert _numbers(rows, since=THE_SECOND, after_row=6) == [7, 3]


def test_the_cursor_is_strict_so_the_last_row_run_is_never_selected_again():
    rows = [_at(6, 0)]
    assert _numbers(rows, since=THE_SECOND, after_row=6) == []
    assert _numbers(rows, since=THE_SECOND, after_row=5) == [6]


def test_a_later_second_passes_whatever_after_row_says_and_an_earlier_one_never_does():
    rows = [_at(3, 1), _at(2, 5), _at(8, -1)]
    assert _numbers(rows, since=THE_SECOND, after_row=10 ** 6) == [3, 2]


@pytest.mark.parametrize("after_row", [0, -3])
def test_after_row_zero_or_less_is_no_row_constraint(after_row):
    assert _numbers([_at(1, 0), _at(2, 0)], since=THE_SECOND, after_row=after_row) == [1, 2]


def test_a_row_with_no_readable_time_sorts_first_so_only_a_loop_without_since_can_end_on_it():
    rows = [_row(5, "error", received_at=""), _row(6, "error", received_at="not a time"), _at(2, 0)]
    assert _numbers(rows) == [5, 6, 2]
    assert _numbers(rows, after_row=5) == [6, 2]       # a loop that ended on row 5 goes on with 6, then the dated rows
    assert _numbers(rows, since=THE_SECOND) == [2]     # under a since, an undated row can never be shown recent enough


# ─── the core: one row at a time ─────────────────────────────────

class FakeProcess:
    """An async processor that records its calls. `outcomes` maps a body to the status it returns, or to
    (status, note); `default` and `default_note` answer every other body. With `clock` it spends `cost` fake
    seconds a row."""

    def __init__(self, outcomes=None, default="recorded", raises=(), default_note=None, clock=None, cost=0.0):
        self.calls = []
        self.outcomes = outcomes or {}
        self.default = default
        self.default_note = default_note
        self.raises = set(raises)
        self.clock, self.cost = clock, cost

    async def __call__(self, fields, received_at):
        self.calls.append((dict(fields), received_at))
        if self.clock is not None:
            self.clock.now += self.cost
        if fields["body"] in self.raises:
            raise RuntimeError("boom with text that must never be printed: " + fields["body"])
        outcome = self.outcomes.get(fields["body"], self.default)
        status, note = outcome if isinstance(outcome, tuple) else (outcome, self.default_note)
        if note is None:
            note = "cross_source" if status == "duplicate" else ""
        return Result(status, note)


class FakeWriter:
    """An async status writer that records its calls, like the thread-pool wrapper the bot passes."""

    def __init__(self, returns=True, raises=()):
        self.calls = []
        self.returns = returns
        self.raises = set(raises)

    async def __call__(self, row_number, identity, status, note=""):
        self.calls.append((row_number, dict(identity), status, note))
        if row_number in self.raises:
            raise RuntimeError("sheet unavailable")
        return self.returns


def _run(rows, process, writer, **kwargs):
    return asyncio.run(nr.reprocess(rows, process, writer, **kwargs))


def _few(count, status="error", **extra):
    """`count` rows, oldest first, each with its own body."""
    return [_row(2 + i, status, age=900 - 10 * i, body=f"r{i}", **extra) for i in range(count)]


def test_a_full_run_updates_each_row_once_with_the_identity_it_was_read_with():
    rows = [_row(5, "error", age=600, body="five"), _row(3, "parse_failed", age=7200, body="three"),
            _cut_off(4, age=1800, body="four")]
    process = FakeProcess({"three": "recorded", "four": "duplicate", "five": "excluded"})
    writer = FakeWriter()

    ran = _run(rows, process, writer)

    assert [call[0]["body"] for call in process.calls] == ["three", "four", "five"]       # oldest first
    assert [call[0] for call in writer.calls] == [3, 4, 5]                                # one write per row
    for (row_number, identity, status, note), row in zip(writer.calls, [rows[1], rows[2], rows[0]]):
        assert row_number == row["_row"]
        assert identity == {name: row[name] for name in nr.IDENTITY_COLUMNS}              # the first 11 columns, as read
        assert list(identity) == list(nr.IDENTITY_COLUMNS) and len(identity) == 11
        assert "status" not in identity and "note" not in identity and "_row" not in identity
    assert [(call[2], call[3]) for call in writer.calls] == [("recorded", ""), ("duplicate", "cross_source"), ("excluded", "")]
    assert ran.unwritten == 0 and ran.counts == {"recorded": 1, "duplicate": 1, "excluded": 1}
    assert ran.rows == [rows[1], rows[2], rows[0]] and ran.stopped_by_time is False


def test_the_processor_gets_the_stored_text_and_the_original_received_at():
    row = _row(2, "parse_failed", age=7200, body="Account: ******1111", title="+ VND 10,000", subtitle="s",
               bank="tcb", app_id="vn.app", posted_at="Dec 4, 2026 at 5:26 PM", notif_key="k", device_id="d",
               client_version="v")
    process = FakeProcess()
    _run([row], process, FakeWriter())
    (fields, received_at), = process.calls
    assert received_at == row["received_at"]                    # the arrival time, not "now"
    assert fields == {
        "platform": "ios", "bank_hint": "tcb", "app_id": "vn.app", "title": "+ VND 10,000", "subtitle": "s",
        "body": "Account: ******1111", "posted_at": "Dec 4, 2026 at 5:26 PM", "notif_key": "k", "device_id": "d",
        "client_version": "v",
    }


def test_the_identity_does_not_change_when_the_processor_edits_the_fields_it_was_given():
    class Scribbler(FakeProcess):
        async def __call__(self, fields, received_at):
            fields["body"] = "scribbled"
            fields.clear()
            return Result("recorded")

    writer = FakeWriter()
    _run([_row(2, "error", body="original")], Scribbler(), writer)
    assert writer.calls[0][1]["body"] == "original" and len(writer.calls[0][1]) == 11


def test_the_run_is_oldest_first_by_received_at_whatever_the_list_order():
    rows = [_row(2, "error", age=100, body="newest"), _row(9, "error", age=9000, body="oldest"),
            _row(5, "error", age=500, body="middle")]
    process = FakeProcess()
    _run(rows, process, FakeWriter())
    assert [call[0]["body"] for call in process.calls] == ["oldest", "middle", "newest"]


def test_rows_sharing_one_second_run_in_sheet_row_order_and_undated_rows_come_first():
    rows = [_at(9, 5, body="nine"), _at(4, 5, body="four"), _at(3, 7, body="three"),
            _row(8, "error", received_at="", body="undated"), _at(2, 5, body="two")]
    process = FakeProcess()
    _run(rows, process, FakeWriter())
    assert [call[0]["body"] for call in process.calls] == ["undated", "two", "four", "nine", "three"]


def test_a_failing_processor_counts_as_error_and_the_loop_goes_on():
    rows = [_row(2, "error", age=300, body="one"), _row(3, "error", age=200, body="bad"), _row(4, "error", age=100, body="three")]
    process = FakeProcess(raises=["bad"])
    writer = FakeWriter()
    ran = _run(rows, process, writer)
    assert len(process.calls) == 3                                           # the third row still ran
    assert [call[2] for call in writer.calls] == ["recorded", "error", "recorded"]
    assert writer.calls[1][3] == "RuntimeError"                              # the class name, never the message
    assert ran.counts == {"recorded": 2, "error": 1} and ran.unwritten == 0


@pytest.mark.parametrize("make", [lambda: FakeWriter(returns=False), lambda: FakeWriter(raises=[2, 3])])
def test_a_status_that_cannot_be_written_is_counted_and_does_not_stop_the_run(make):
    process, writer = FakeProcess(), make()
    ran = _run([_row(2, "error", age=300), _row(3, "error", age=200)], process, writer)
    assert len(process.calls) == 2 and len(writer.calls) == 2
    assert ran.unwritten == 2 and sum(ran.counts.values()) == 2


def test_counts_are_per_status_only():
    rows = [_row(2, "error", bank="tcb", age=300), _row(3, "error", bank="Ma xac thuc 482913", age=200)]
    assert _run(rows, FakeProcess(), FakeWriter()).counts == {"recorded": 2}


def test_the_identity_columns_are_the_first_eleven_of_the_inbox_header():
    assert nr.IDENTITY_COLUMNS == tuple(sh.NOTI_INBOX_HEADER[:11]) and sh.NOTI_INBOX_HEADER[11:] == ["status", "note"]


# ─── pacing: a recovered transaction is followed by a wait ───────

def test_the_production_numbers():
    assert PRODUCTION == {"pause": 1.0, "write_pause": 3.0, "pipeline_pause": 20.0, "box": 120.0}
    # One row that reached the pipeline per 20 s is the 3 a minute the webhook's own pipeline ceiling allows.
    assert 60 / PRODUCTION["pipeline_pause"] == noti_ingest.PROCESS_LIMIT_PER_MIN == 3
    assert (nr.DEFAULT_LIMIT, nr.MAX_LIMIT) == (20, 100)       # the time box, not the limit, bounds a call


@pytest.mark.parametrize("status, note, wait", [
    ("recorded", "", 20.0), ("recorded", "date_from_received_at", 20.0), ("cancellation", "", 20.0),
    ("duplicate", "same_ref", 20.0), ("duplicate", "cross_source", 20.0), ("excluded", "older_than_max_age", 20.0),
    ("error", "APIError", 20.0), ("parse_failed", "pipeline_skipped", 20.0),
    ("parse_failed", "", 3.0), ("parse_failed", "credit_daily_cap", 3.0), ("skipped_non_tx", "", 3.0),
])
def test_the_wait_after_a_row_depends_on_whether_it_reached_the_pipeline(real_waits, ticks, status, note, wait):
    """The rows start as `error`, so an outcome that never reached the pipeline REWRITES the status (2 reads + 1
    write): 3 s. One that ends as the row already says is the next test."""
    process = FakeProcess(default=status, default_note=note)
    _run(_few(2), process, FakeWriter())
    assert ticks.sleeps == [wait]


def test_each_row_pays_its_own_wait_before_the_next_and_the_first_pays_none(real_waits, ticks):
    process = FakeProcess({"r0": "recorded", "r1": "skipped_non_tx", "r2": ("parse_failed", ""), "r3": "duplicate",
                           "r4": "recorded"})
    _run(_few(5), process, FakeWriter())
    assert ticks.sleeps == [20.0, 3.0, 3.0, 20.0]       # before r1, r2, r3, r4: none before r0, none after r4


@pytest.mark.parametrize("status, note", [
    ("parse_failed", ""), ("parse_failed", "credit_daily_cap"), ("skipped_non_tx", ""), ("error", "APIError"),
])
def test_a_row_that_ends_as_it_already_says_is_not_written_again(real_waits, ticks, status, note):
    """A parse_failed the parser still cannot read: nothing to write, no Sheets call, only the short wait (round 4)."""
    rows = [_row(2 + i, status, age=900 - 10 * i, note=note, body=f"r{i}") for i in range(3)]
    process, writer = FakeProcess(default=status, default_note=note), FakeWriter()
    ran = _run(rows, process, writer)
    if status == "error":
        assert ticks.sleeps == [20.0, 20.0]             # an error ran the pipeline: still the pipeline wait
    else:
        assert ticks.sleeps == [1.0, 1.0]
    assert writer.calls == [] and ran.unwritten == 0 and len(process.calls) == 3


def test_a_row_whose_status_changes_is_written_and_one_that_does_not_is_not(real_waits, ticks):
    rows = [_row(2, "parse_failed", age=900, body="same"), _row(3, "parse_failed", age=800, body="changes")]
    process = FakeProcess({"same": ("parse_failed", ""), "changes": ("skipped_non_tx", "")})
    writer = FakeWriter()
    ran = _run(rows, process, writer)
    assert [call[0] for call in writer.calls] == [3] and ran.unwritten == 0
    assert ran.counts == {"parse_failed": 1, "skipped_non_tx": 1}
    assert ticks.sleeps == [1.0]                          # after "same": nothing was written


def test_the_comparison_ignores_case_and_padding_the_way_the_selection_does(real_waits, ticks):
    """A hand-edited "Parse_Failed " with a padded empty note is the status the processor just returned: no write."""
    rows = [_row(2, " Parse_Failed ", age=900, note="  ", body="r0")]
    writer = FakeWriter()
    ran = _run(rows, FakeProcess(default="parse_failed", default_note=""), writer)
    assert writer.calls == [] and ran.unwritten == 0


@pytest.mark.parametrize("make, unwritten", [
    (lambda: FakeWriter(returns=False), 2),     # the writer declines both rows
    (lambda: FakeWriter(raises=[2]), 1),        # it raises on the first one only
])
def test_a_rewritten_status_that_cannot_be_written_still_pays_the_write_wait(real_waits, ticks, make, unwritten):
    """The write was attempted (2 reads on the shared quota even when it fails), so the 3 s apply, and it is counted."""
    rows = [_row(2, "error", age=900, body="r0"), _row(3, "error", age=800, body="r1")]
    writer = make()
    ran = _run(rows, FakeProcess(default="skipped_non_tx"), writer)
    assert ticks.sleeps == [3.0]
    assert len(writer.calls) == 2 and ran.unwritten == unwritten


def test_a_changed_note_alone_is_a_change(real_waits):
    rows = [_row(2, "parse_failed", age=900, note="", body="r0")]
    writer = FakeWriter()
    _run(rows, FakeProcess(default="parse_failed", default_note="pipeline_skipped"), writer)
    assert [(call[2], call[3]) for call in writer.calls] == [("parse_failed", "pipeline_skipped")]


def test_the_wait_owed_by_the_last_row_is_paid_only_when_more_rows_follow(real_waits, ticks):
    """So the next call may start at once and the spacing still holds across two calls."""
    _run(_few(2), FakeProcess(), FakeWriter(), more_after=True)
    assert ticks.sleeps == [20.0, 20.0]
    ticks.sleeps.clear()
    _run(_few(2), FakeProcess(), FakeWriter())
    assert ticks.sleeps == [20.0]


def test_a_row_whose_processor_raised_pays_the_pipeline_wait(real_waits, ticks):
    _run([_row(2, "error", age=300, body="bad"), _row(3, "error", age=200)], FakeProcess(raises=["bad"]), FakeWriter())
    assert ticks.sleeps == [20.0]


def test_no_wait_means_the_sleeper_is_never_called(ticks):
    _run(_few(3), FakeProcess(), FakeWriter(), more_after=True)
    assert ticks.sleeps == []


def test_nothing_in_this_module_waits_except_through_the_sleeper(real_waits, ticks, monkeypatch):
    """A direct asyncio.sleep would really wait 20 s: this makes it fail at once instead."""
    async def forbidden(seconds):
        raise AssertionError("reprocess slept without going through nr._sleep")

    monkeypatch.setattr(nr.asyncio, "sleep", forbidden)
    _run(_few(3), FakeProcess(), FakeWriter(), more_after=True)
    assert ticks.sleeps == [20.0, 20.0, 20.0]


# ─── the time box ────────────────────────────────────────────────

def _timed(ticks, cost=5.0, **kwargs):
    """A processor that takes `cost` fake seconds a row."""
    return FakeProcess(clock=ticks, cost=cost, **kwargs)


def test_a_call_starts_no_row_once_it_has_run_the_time_box(real_waits, ticks):
    process = _timed(ticks)
    ran = _run(_few(10), process, FakeWriter(), max_seconds=120.0)
    # r0 starts at 0, then r1 at 25, r2 50, r3 75, r4 100 (5 s a row, a 20 s wait between); r5 would start at 125
    assert [c[0]["body"] for c in process.calls] == ["r0", "r1", "r2", "r3", "r4"]
    assert ran.stopped_by_time is True and len(ran.rows) == 5
    assert ticks.sleeps == [20.0] * 5                   # the wait before r5 was paid, then the box said stop


def test_the_box_counts_a_row_that_would_start_exactly_at_it_as_too_late(real_waits, ticks):
    ran = _run(_few(2), _timed(ticks, cost=100.0), FakeWriter(), max_seconds=120.0)       # r1 would start at 120
    assert len(ran.rows) == 1 and ran.stopped_by_time is True
    ran = _run(_few(2), _timed(ticks, cost=99.0), FakeWriter(), max_seconds=120.0)        # r1 would start at 119
    assert len(ran.rows) == 2 and ran.stopped_by_time is False


def test_the_first_row_always_runs_so_a_call_makes_progress(ticks):
    ran = _run(_few(3), _timed(ticks, cost=500.0), FakeWriter(), max_seconds=0.0)
    assert len(ran.rows) == 1 and ran.stopped_by_time is True


def test_the_box_is_counted_from_when_the_call_started_not_from_the_first_row(real_waits, ticks):
    ran = _run(_few(3), FakeProcess(), FakeWriter(), started=ticks.now - 110.0, max_seconds=120.0)
    assert len(ran.rows) == 1 and ran.stopped_by_time is True       # 110 s already gone: the wait takes it to 130


def test_a_run_that_finishes_inside_the_box_is_not_stopped_by_time(real_waits, ticks):
    ran = _run(_few(3), FakeProcess(), FakeWriter(), max_seconds=120.0)
    assert len(ran.rows) == 3 and ran.stopped_by_time is False


def test_a_last_row_that_ends_after_the_box_is_not_a_stop_because_nothing_was_left_to_start(ticks):
    ran = _run(_few(1), _timed(ticks, cost=500.0), FakeWriter(), max_seconds=1.0)
    assert len(ran.rows) == 1 and ran.stopped_by_time is False


def test_a_stop_by_time_does_not_pay_the_owed_wait_a_second_time(real_waits, ticks):
    _run(_few(10), _timed(ticks), FakeWriter(), more_after=True, max_seconds=120.0)
    assert ticks.sleeps == [20.0] * 5                   # not six: the wait before the stop already was the owed one


def test_the_box_is_read_when_the_loop_runs(real_waits, ticks, monkeypatch):
    monkeypatch.setattr(nr, "MAX_RUN_SECONDS", 30.0)
    ran = _run(_few(10), _timed(ticks), FakeWriter())         # r0 at 0, r1 at 25, r2 would be at 50
    assert len(ran.rows) == 2 and ran.stopped_by_time is True


# ─── run_reprocess, over fake sheets ─────────────────────────────

def _store(age_sec, status="captured", bank="tcb", note="", **extra):
    values = {
        "received_at": (datetime.now(VN) - timedelta(seconds=age_sec)).isoformat(timespec="seconds"),
        "platform": "ios", "bank_hint": bank, "app_id": "", "title": "+ VND 10,000", "subtitle": "",
        "body": "Account: ******1111\nBalance: VND 9,999,999\nSECRET MEMO", "posted_at": "Dec 4, 2026 at 5:26 PM",
        "notif_key": "", "device_id": "iphone-1", "client_version": "ios-shortcut-1", "status": status, "note": note,
    }
    values.update(extra)
    return sh.append_noti_inbox_row(values)


def _inbox():
    return {row["_row"]: row for row in sh.read_noti_inbox()}


@pytest.fixture
def fakes(monkeypatch):
    """The processor and the status writer swapped for recorders, over a fake sheet."""
    process, writer = FakeProcess(), FakeWriter()
    monkeypatch.setattr(noti_process, "process_notification", process)
    real = sh.update_noti_inbox_status

    def recording(row_number, identity, status, note=""):
        writer.calls.append((row_number, dict(identity), status, note))
        return real(row_number, identity, status, note)

    monkeypatch.setattr(sh, "update_noti_inbox_status", recording)
    return process, writer


async def test_a_dry_run_is_the_default_and_runs_and_writes_nothing(fake_ss, fakes):
    process, writer = fakes
    _store(3600, "parse_failed", body="memo one")
    _store(7200, "captured", note="processing", body="memo two")
    _store(60, "captured", note="processing", body="fresh")
    ws = fake_ss.worksheet("Noti Inbox")
    before, updates = [list(r) for r in ws._rows], len(ws.update_calls)

    result = await nr.run_reprocess()

    assert result == {"dry_run": True, "selected": 2, "processed": 0, "remaining": 2,
                      "by_status": {"parse_failed": 1, "captured": 1}, "by_kind": {"parse_failed": 1, "processing": 1},
                      "status_not_written": 0, "capture_mode_skipped": 0, "unmarked_skipped": 0,
                      "stopped_by_time": False, "next_since": None, "next_after_row": None}
    assert process.calls == [] and writer.calls == []
    assert [list(r) for r in ws._rows] == before and len(ws.update_calls) == updates


async def test_a_dry_run_shows_how_many_rows_of_each_kind_exist(fake_ss, fakes):
    for age in (5000, 4900):
        _store(age, "parse_failed")
    _store(4800, "error")
    for age in (4700, 4600, 4500):
        _store(age, "captured", note="processing")
    _store(4400, "captured", note="capture_mode")
    for age in (4300, 4200):
        _store(age, "captured", note="")
    _store(30, "captured", note="processing")                      # still inside the 10 minutes: not a candidate

    result = await nr.run_reprocess()

    assert result["by_kind"] == {"parse_failed": 2, "error": 1, "processing": 3} and result["selected"] == 6
    assert (result["capture_mode_skipped"], result["unmarked_skipped"]) == (1, 2)
    asked = await nr.run_reprocess(include_capture=True, include_unmarked=True)
    assert asked["by_kind"] == {"parse_failed": 2, "error": 1, "processing": 3, "capture_mode": 1, "unmarked": 2}
    assert (asked["capture_mode_skipped"], asked["unmarked_skipped"], asked["selected"]) == (0, 0, 9)


async def test_a_dry_run_without_an_inbox_tab_creates_nothing(fake_ss, fakes):
    result = await nr.run_reprocess()
    assert result["selected"] == 0 and result["remaining"] == 0 and fake_ss._sheets == {}


async def test_a_real_run_writes_back_status_and_note_in_columns_l_to_m_only(fake_ss, fakes):
    process, writer = fakes
    process.outcomes = {"Account: ******1111\nBalance: VND 9,999,999\nSECRET MEMO": "recorded"}
    _store(3600, "parse_failed")
    _store(7200, "captured", note="processing")
    _store(120, "captured", note="processing")      # received two minutes ago: possibly in flight
    _store(9000, "recorded")                        # already ended
    ws = fake_ss.worksheet("Noti Inbox")
    before, writes_before = [list(r) for r in ws._rows], len(ws.update_calls)

    result = await nr.run_reprocess(dry_run=False)

    assert (result["selected"], result["processed"], result["remaining"], result["by_status"]) == (2, 2, 0, {"recorded": 2})
    after = _inbox()
    assert [after[n]["status"] for n in (2, 3, 4, 5)] == ["recorded", "recorded", "captured", "recorded"]
    for index, row in enumerate(ws._rows):                       # nothing outside L:M changed, on any row
        assert row[:11] == before[index][:11]
    written = ws.update_calls[writes_before:]
    assert sorted(call["range"] for call in written) == ["L2:M2", "L3:M3"]       # one write per row, status + note only
    assert all(call["value_input_option"] == "RAW" for call in written)


async def test_a_second_run_changes_nothing(fake_ss, fakes):
    process, writer = fakes
    for age, status in ((3600, "parse_failed"), (4000, "error"), (5000, "captured"), (6000, "captured")):
        _store(age, status, note="processing" if status == "captured" else "")
    process.outcomes = {}
    first = await nr.run_reprocess(dry_run=False)
    ws = fake_ss.worksheet("Noti Inbox")
    snapshot, updates = [list(r) for r in ws._rows], len(ws.update_calls)
    assert first["processed"] == 4 and len(process.calls) == 4

    second = await nr.run_reprocess(dry_run=False)
    assert second["selected"] == 0 and second["processed"] == 0 and len(process.calls) == 4
    assert [list(r) for r in ws._rows] == snapshot and len(ws.update_calls) == updates


async def test_capture_mode_and_phase_zero_rows_are_never_run_unless_asked(fake_ss, fakes):
    process, _ = fakes
    _store(3600, "captured", note="capture_mode", body="stored in capture mode")
    _store(3700, "captured", note="", body="a phase 0 sample")
    _store(3800, "captured", note="processing", body="cut off")
    dry = await nr.run_reprocess()
    assert (dry["selected"], dry["capture_mode_skipped"], dry["unmarked_skipped"]) == (1, 1, 1)

    real = await nr.run_reprocess(dry_run=False)
    assert real["processed"] == 1 and [c[0]["body"] for c in process.calls] == ["cut off"]
    assert [r["status"] for r in _inbox().values()] == ["captured", "captured", "recorded"]   # the other two: untouched
    again = await nr.run_reprocess(dry_run=False)
    assert again["processed"] == 0 and len(process.calls) == 1                                # still left alone

    capture = await nr.run_reprocess(dry_run=False, include_capture=True)
    assert capture["processed"] == 1 and process.calls[-1][0]["body"] == "stored in capture mode"
    unmarked = await nr.run_reprocess(dry_run=False, include_unmarked=True)
    assert unmarked["processed"] == 1 and process.calls[-1][0]["body"] == "a phase 0 sample"
    assert {r["status"] for r in _inbox().values()} == {"recorded"}


# The cursor. NOT tested here: retention or the row cap deleting rows BETWEEN two calls of a loop. The sheet rows
# above the deletion shift up, so a loop can skip rows (a later run picks them up: they are still unprocessed) but
# never visit one twice, because a row number only ever goes down. Pinning that needs a deletion at an exact moment
# of an HTTP loop, which a fake sheet cannot give without simulating the race it is about.

async def _loop(**kwargs):
    """What the client does: repeat the call from the cursor the last answer gave, until nothing remains."""
    since, after_row, answers = kwargs.pop("since", None), 0, []
    for _ in range(100):
        answer = await nr.run_reprocess(since=since, after_row=after_row, dry_run=False, **kwargs)
        answers.append(answer)
        if not answer["remaining"] or answer["next_after_row"] is None:
            break
        since = nr.parse_since(answer["next_since"]) if answer["next_since"] else None
        after_row = answer["next_after_row"]
    return answers


async def test_limit_takes_the_oldest_rows_and_the_cursor_moves_past_them(fake_ss, fakes):
    process, _ = fakes
    for age in (5000, 4700, 4400, 4100, 3800):                  # five rows, 300 s apart, oldest first in the sheet
        _store(age, "error", body=f"memo-{age}")
    stored = {row["body"]: row for row in sh.read_noti_inbox()}

    first = await nr.run_reprocess(dry_run=False, limit=2)
    assert (first["selected"], first["processed"], first["remaining"]) == (5, 2, 3)
    assert [c[0]["body"] for c in process.calls] == ["memo-5000", "memo-4700"]
    # the cursor is the FULL received_at and the sheet row of the last row run (not a second later)
    assert first["next_since"] == stored["memo-4700"]["received_at"] and first["next_after_row"] == stored["memo-4700"]["_row"]
    second = await nr.run_reprocess(since=nr.parse_since(first["next_since"]), after_row=first["next_after_row"],
                                    dry_run=False, limit=2)
    assert (second["selected"], second["processed"], second["remaining"]) == (3, 2, 1)
    assert [c[0]["body"] for c in process.calls][2:] == ["memo-4400", "memo-4100"]
    third = await nr.run_reprocess(since=nr.parse_since(second["next_since"]), after_row=second["next_after_row"],
                                   dry_run=False, limit=2)
    assert (third["selected"], third["processed"], third["remaining"]) == (1, 1, 0)
    assert (third["next_since"], third["next_after_row"]) == (None, None)       # nothing remains: no cursor
    assert len(process.calls) == 5                              # every row exactly once


async def test_rows_sharing_one_second_are_each_visited_once_when_the_batch_limit_splits_them(fake_ss, fakes):
    """25 rows received in the same second that all stay parse_failed, ten a call: the old cursor (the last second
    plus one) dropped the 15 that did not fit, and never counted them as remaining."""
    process, _ = fakes
    process.default = "parse_failed"
    same = "2026-12-04T10:00:00+07:00"
    for i in range(25):
        _store(0, "parse_failed", body=f"row-{i:02d}", received_at=same)

    answers = await _loop(limit=10)

    assert [a["processed"] for a in answers] == [10, 10, 5] and [a["remaining"] for a in answers] == [15, 5, 0]
    assert [a["selected"] for a in answers] == [25, 15, 5]
    assert [(a["next_since"], a["next_after_row"]) for a in answers] == [(same, 11), (same, 21), (None, None)]
    bodies = [c[0]["body"] for c in process.calls]
    assert bodies == [f"row-{i:02d}" for i in range(25)]        # each row once, in sheet order
    # they are still parse_failed, so a LATER run visits them again: the cursor only governs one loop
    later = await nr.run_reprocess(dry_run=False, limit=100)
    assert later["selected"] == 25 and later["processed"] == 25


async def test_rows_that_stay_unreadable_neither_loop_nor_starve_the_rows_behind_them(fake_ss, fakes):
    """Three rows the parser still cannot read come first. Re-selecting them every call would never reach the good ones."""
    process, _ = fakes
    process.default = "recorded"
    for age in (6000, 5900, 5800):
        _store(age, "parse_failed", body=f"stuck-{age}")
    for age in (3000, 2900):
        _store(age, "captured", note="processing", body=f"good-{age}")
    process.outcomes = {f"stuck-{age}": "parse_failed" for age in (6000, 5900, 5800)}

    answers = await _loop(limit=2)

    bodies = [c[0]["body"] for c in process.calls]
    assert sorted(bodies) == ["good-2900", "good-3000", "stuck-5800", "stuck-5900", "stuck-6000"]
    assert len(bodies) == 5 and answers[-1]["remaining"] == 0     # each row ran once, and the good ones were reached


async def test_a_row_with_no_readable_time_can_end_a_batch_and_the_loop_goes_on_without_since(fake_ss, fakes):
    process, _ = fakes
    process.default = "error"                                  # they stay failed: only the cursor stops a revisit
    _store(0, "error", body="undated one", received_at="")
    _store(0, "error", body="undated two", received_at="not a time")
    _store(3000, "error", body="dated")

    answers = await _loop(limit=1)

    assert [c[0]["body"] for c in process.calls] == ["undated one", "undated two", "dated"]
    # the undated rows have no time to give, so their cursor is the sheet row alone; the last row ends the loop
    assert [(a["next_since"], a["next_after_row"]) for a in answers] == [(None, 2), (None, 3), (None, None)]
    assert [a["remaining"] for a in answers] == [2, 1, 0]


async def test_limit_is_clamped_to_one_through_a_hundred(fake_ss, fakes):
    process, _ = fakes
    for n in range(103):
        _store(7000 - n, "error", body=f"m{n}")
    assert (await nr.run_reprocess(dry_run=False, limit=1000))["processed"] == 100
    assert len(process.calls) == 100
    assert (await nr.run_reprocess(dry_run=False, limit=0))["processed"] == 1
    assert (await nr.run_reprocess(dry_run=False, limit=-5))["processed"] == 1


async def test_a_call_stops_after_the_time_box_and_answers_where_it_stopped(fake_ss, fakes, real_waits, ticks):
    process, _ = fakes
    process.clock, process.cost = ticks, 5.0
    for i in range(8):
        _store(5000 - 100 * i, "error", body=f"r{i}")
    stored = {row["body"]: row for row in sh.read_noti_inbox()}

    first = await nr.run_reprocess(dry_run=False, limit=100)

    assert (first["selected"], first["processed"], first["remaining"], first["stopped_by_time"]) == (8, 5, 3, True)
    assert first["next_since"] == stored["r4"]["received_at"] and first["next_after_row"] == stored["r4"]["_row"]
    assert [c[0]["body"] for c in process.calls] == ["r0", "r1", "r2", "r3", "r4"]
    second = await nr.run_reprocess(since=nr.parse_since(first["next_since"]), after_row=first["next_after_row"],
                                    dry_run=False, limit=100)
    assert (second["selected"], second["processed"], second["remaining"], second["stopped_by_time"]) == (3, 3, 0, False)
    assert [c[0]["body"] for c in process.calls] == [f"r{i}" for i in range(8)]       # every row once
    assert ticks.sleeps.count(20.0) == 5 + 2                    # 5 in the first call (the last one before the stop), 2 in the second


async def test_the_box_counts_the_time_the_call_spent_reading_the_inbox(fake_ss, fakes, real_waits, ticks, monkeypatch):
    """The HTTP call starts before the inbox is read, and a big inbox takes a while: that time is the call's too."""
    process, _ = fakes
    for i in range(4):
        _store(5000 - 100 * i, "error", body=f"r{i}")
    real_read = sh.read_noti_inbox

    def slow_read():
        ticks.now += 110.0
        return real_read()

    monkeypatch.setattr(sh, "read_noti_inbox", slow_read)
    result = await nr.run_reprocess(dry_run=False)
    # 110 s are gone before the first row; the wait it owes takes the call to 130 s, so the second row never starts
    assert (result["processed"], result["remaining"], result["stopped_by_time"]) == (1, 3, True)
    assert [c[0]["body"] for c in process.calls] == ["r0"]


async def test_the_wait_owed_by_a_batch_that_is_not_the_whole_selection_is_paid_before_the_call_returns(fake_ss, fakes, real_waits, ticks):
    process, _ = fakes
    for i in range(3):
        _store(5000 - 100 * i, "error", body=f"r{i}")
    first = await nr.run_reprocess(dry_run=False, limit=2)
    assert (first["processed"], first["remaining"], first["stopped_by_time"]) == (2, 1, False)
    assert ticks.sleeps == [20.0, 20.0]                         # between r0 and r1, then the one r1 owes the next call
    ticks.sleeps.clear()
    last = await nr.run_reprocess(since=nr.parse_since(first["next_since"]), after_row=first["next_after_row"],
                                  dry_run=False, limit=2)
    assert last["remaining"] == 0 and ticks.sleeps == []        # nothing follows the last row: no wait


async def test_a_dry_run_never_waits(fake_ss, fakes, real_waits, ticks):
    for i in range(5):
        _store(5000 - 100 * i, "error")
    await nr.run_reprocess()
    assert ticks.sleeps == []


async def test_a_row_that_moved_during_the_run_still_gets_its_own_status(fake_ss, fakes, monkeypatch):
    """Retention deletes rows while the run goes on: the identity it passes is what finds the row again."""
    process, writer = fakes
    _store(90000, "recorded", body="old row that retention deletes")
    _store(3600, "parse_failed", body="mine")
    _store(3000, "recorded", body="bystander")
    ws = fake_ss.worksheet("Noti Inbox")
    process.outcomes = {"mine": "recorded"}

    class Deleting(FakeProcess):
        async def __call__(self, fields, received_at):
            ws.delete_rows(2)                                    # row "mine" is now row 2, not row 3
            return await super().__call__(fields, received_at)

    monkeypatch.setattr(noti_process, "process_notification", Deleting({"mine": "recorded"}))
    result = await nr.run_reprocess(dry_run=False)
    assert result["by_status"] == {"recorded": 1}
    assert [(r["body"], r["status"]) for r in _inbox().values()] == [("mine", "recorded"), ("bystander", "recorded")]
    assert ws.update_calls[-1]["range"] == "L2:M2"


async def test_a_status_the_sheet_refuses_is_counted(fake_ss, fakes, monkeypatch):
    _store(3600, "error")
    monkeypatch.setattr(sh, "update_noti_inbox_status", lambda *a, **k: False)
    result = await nr.run_reprocess(dry_run=False)
    assert result["processed"] == 1 and result["status_not_written"] == 1


ANSWER_FIELDS = {"dry_run", "selected", "processed", "remaining", "by_status", "by_kind", "status_not_written",
                 "capture_mode_skipped", "unmarked_skipped", "stopped_by_time", "next_since", "next_after_row"}


async def test_only_counts_and_a_time_come_back_and_nothing_is_logged_but_counts(fake_ss, fakes, capsys):
    process, _ = fakes
    _store(5000, "parse_failed", body=SECRET_TEXT, title="+ VND 77,001")
    _store(4000, "error", bank="Ma xac thuc 482913", body="Ma OTP 482913", title="TK 19031234567888")
    _store(3000, "error", body="more", note="capture_mode")
    process.raises = {SECRET_TEXT}
    for dry_run in (True, False):
        result = await nr.run_reprocess(dry_run=dry_run, limit=1)
        everything = json.dumps(result) + capsys.readouterr().out
        for leaked in ("SECRET", "NGUYEN", "19031234567888", "482913", "77,001", "boom", "OTP", "Account", "Ma xac"):
            assert leaked not in everything, leaked
        assert set(result) == ANSWER_FIELDS


# ─── a real run is refused while the bot only captures ───────────

@pytest.mark.parametrize("mode", ["capture", "weird", ""])
async def test_a_real_run_is_refused_while_the_bot_is_not_in_process_mode(fake_ss, fakes, monkeypatch, capsys, mode):
    process, writer = fakes
    _store(3600, "parse_failed")
    _store(3700, "captured", note="processing")
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", mode)
    reads = []
    real_read = sh.read_noti_inbox
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: reads.append(1) or real_read())

    assert await nr.run_reprocess(dry_run=False) == {"refused": "capture_mode"}
    assert await nr.run_reprocess(dry_run=False, include_capture=True, include_unmarked=True) == {"refused": "capture_mode"}

    assert reads == [] and process.calls == [] and writer.calls == []         # nothing was read, run or written
    assert [r["status"] for r in _inbox().values()] == ["parse_failed", "captured"]
    out = capsys.readouterr().out
    assert out.count("[noti-reprocess] refused: NOTI_MODE is not process\n") == 2   # one fixed line, no text, no mode


async def test_a_dry_run_is_still_answered_while_the_bot_only_captures(fake_ss, fakes, monkeypatch):
    process, writer = fakes
    _store(3600, "parse_failed")
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    result = await nr.run_reprocess()
    assert result["dry_run"] is True and result["selected"] == 1 and result["by_kind"] == {"parse_failed": 1}
    assert process.calls == [] and writer.calls == []


async def test_the_mode_is_read_when_the_call_is_made(fake_ss, fakes, monkeypatch):
    """The owner switches the bot to process (a redeploy), and the same tool then works."""
    process, _ = fakes
    _store(3600, "parse_failed")
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    assert await nr.run_reprocess(dry_run=False) == {"refused": "capture_mode"}
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "process")
    assert (await nr.run_reprocess(dry_run=False))["processed"] == 1 and len(process.calls) == 1


# ─── one run at a time; never raises on a Sheets error ───────────

async def test_a_second_call_while_a_run_is_going_is_answered_busy_and_reads_nothing(fake_ss, fakes, monkeypatch):
    process, _ = fakes
    _store(3600, "error", body="slow")
    started, release = asyncio.Event(), asyncio.Event()

    class Slow(FakeProcess):
        async def __call__(self, fields, received_at):
            started.set()
            await release.wait()
            return await super().__call__(fields, received_at)

    monkeypatch.setattr(noti_process, "process_notification", Slow())
    first = asyncio.create_task(nr.run_reprocess(dry_run=False))
    await asyncio.wait_for(started.wait(), 5)

    reads = []
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: reads.append(1) or [])
    assert await asyncio.wait_for(nr.run_reprocess(dry_run=False), 5) == {"busy": True}
    assert await asyncio.wait_for(nr.run_reprocess(), 5) == {"busy": True}      # a dry run waits its turn too
    assert reads == []

    release.set()
    assert (await first)["processed"] == 1
    assert not nr._lock.locked()


async def test_the_lock_is_released_after_an_error(fake_ss, fakes, monkeypatch):
    def unreadable():
        raise RuntimeError(f"quota exceeded for {SECRET_TEXT}")

    monkeypatch.setattr(sh, "read_noti_inbox", unreadable)
    assert await nr.run_reprocess(dry_run=False) == {"error": "RuntimeError"}
    assert not nr._lock.locked()


async def test_a_sheets_error_is_an_error_dict_with_the_class_name_only(fake_ss, fakes, monkeypatch, capsys):
    def unreadable():
        raise RuntimeError(f"quota exceeded for {SECRET_TEXT}")

    monkeypatch.setattr(sh, "read_noti_inbox", unreadable)
    result = await nr.run_reprocess()
    assert result == {"error": "RuntimeError"}
    assert "SECRET" not in json.dumps(result) + capsys.readouterr().out


# ─── POST /trigger/noti-reprocess ────────────────────────────────

@pytest.fixture
def bot(fake_ss, monkeypatch):
    import main

    monkeypatch.setattr(main, "CRON_SECRET", CRON)
    return main


async def post(params=None, *, bearer=CRON, headers=None):
    import main

    headers = dict(headers or {})
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as http:
        return await http.post(ROUTE, params=params or {}, headers=headers)


@pytest.fixture
def recorder(bot, monkeypatch):
    """run_reprocess swapped for a recorder: what the route hands it."""
    calls = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return {"dry_run": kwargs["dry_run"], "selected": 0, "processed": 0, "remaining": 0, "by_status": {}}

    monkeypatch.setattr(nr, "run_reprocess", fake)
    return calls


@pytest.mark.parametrize("bearer, params", [
    (None, {}), ("wrong-secret", {}), ("", {}), (None, {"secret": "wrong-secret"}), (None, {"secret": ""}),
    ("wrong-secret", {"secret": "wrong-secret", "dry_run": "0"}),
])
async def test_without_the_cron_secret_nothing_runs(recorder, bearer, params):
    response = await post(params, bearer=bearer)
    assert response.status_code == 403
    assert response.json() == {"error": True, "message": "invalid cron secret"}
    assert recorder == []


async def test_only_the_secret_in_a_bearer_header_gets_in(recorder):
    assert (await post(bearer=CRON)).status_code == 200
    assert (await post({"secret": CRON}, bearer=None)).status_code == 403   # FT-004: the URL is not a credential
    assert len(recorder) == 1


async def test_validation_comes_after_the_secret_so_a_stranger_learns_nothing(recorder):
    for bad in ({"since": "yesterday"}, {"limit": "abc"}, {"after_row": "abc"}):
        response = await post(bad, bearer=None)
        assert response.status_code == 403 and recorder == []


@pytest.mark.parametrize("params", [{}, {"dry_run": "1"}, {"dry_run": "true"}, {"dry_run": "TRUE"}, {"dry_run": ""},
                                    {"dry_run": "no"}, {"dry_run": "off"}, {"dry_run": "maybe"}, {"dry_run": "yes"},
                                    {"dry_run": "00"}, {"dry_run": " "}])
async def test_dry_run_is_the_default_and_only_zero_or_false_processes(recorder, params):
    assert (await post(params)).status_code == 200
    assert recorder[0]["dry_run"] is True


@pytest.mark.parametrize("value", ["0", "false", "False", "FALSE", " 0 ", " false"])
async def test_dry_run_zero_or_false_processes(recorder, value):
    assert (await post({"dry_run": value})).status_code == 200
    assert recorder[0]["dry_run"] is False


async def test_the_default_run_calls_neither_the_processor_nor_the_writer(bot, fake_ss, fakes):
    process, writer = fakes
    _store(3600, "parse_failed")
    response = await post()
    assert response.status_code == 200 and response.json()["dry_run"] is True and response.json()["selected"] == 1
    assert process.calls == [] and writer.calls == []
    assert _inbox()[2]["status"] == "parse_failed"


async def test_dry_run_zero_processes_and_answers_counts(bot, fake_ss, fakes):
    process, writer = fakes
    _store(3600, "parse_failed", body="memo")
    response = await post({"dry_run": "0"})
    body = response.json()
    assert response.status_code == 200 and body["dry_run"] is False and body["processed"] == 1
    assert body["by_status"] == {"recorded": 1} and len(process.calls) == 1 and len(writer.calls) == 1
    assert _inbox()[2]["status"] == "recorded"


@pytest.mark.parametrize("value, expected", [
    ("", 20), ("7", 7), ("1", 1), ("100", 100), ("101", 100), ("1000000", 100), ("0", 1), ("-5", 1), (" 9 ", 9),
])
async def test_limit_is_clamped_to_one_through_a_hundred_and_defaults_to_twenty(recorder, value, expected):
    assert (await post({"limit": value})).status_code == 200
    assert recorder[0]["limit"] == expected


async def test_an_omitted_limit_is_twenty(recorder):
    await post()
    assert recorder[0]["limit"] == 20


@pytest.mark.parametrize("value", ["abc", "1.5", "1e3", "--1"])
async def test_a_limit_that_is_not_a_whole_number_is_422(recorder, value):
    response = await post({"limit": value})
    assert response.status_code == 422 and response.json() == {"error": "invalid limit"} and recorder == []


@pytest.mark.parametrize("value, expected", [
    ("", None), ("2026-12-01", datetime(2026, 12, 1, tzinfo=VN)), ("2026-12-01T09:30", datetime(2026, 12, 1, 9, 30, tzinfo=VN)),
    ("2026-12-01T09:30:00+07:00", datetime(2026, 12, 1, 9, 30, tzinfo=VN)),
    ("2026-12-01T02:30:00Z", datetime(2026, 12, 1, 9, 30, tzinfo=VN)),
])
async def test_since_is_an_iso_date_or_datetime_in_vietnam_time(recorder, value, expected):
    assert (await post({"since": value})).status_code == 200
    assert recorder[0]["since"] == expected


@pytest.mark.parametrize("value", ["yesterday", "01/12/2026", "2026-13-01", "2026-12-01T25:00"])
async def test_an_invalid_since_is_422_and_nothing_runs(recorder, value):
    response = await post({"since": value})
    assert response.status_code == 422 and response.json() == {"error": "invalid since"} and recorder == []


@pytest.mark.parametrize("value, expected", [("", 0), ("0", 0), ("7", 7), (" 12 ", 12), ("-4", 0), ("99999999999", 99999999999)])
async def test_after_row_is_a_whole_number_that_defaults_to_zero_and_never_goes_below(recorder, value, expected):
    assert (await post({"after_row": value})).status_code == 200
    assert recorder[0]["after_row"] == expected


async def test_an_omitted_after_row_is_zero(recorder):
    await post()
    assert recorder[0]["after_row"] == 0


@pytest.mark.parametrize("value", ["abc", "1.5", "1e3", "--1", "0x10"])
async def test_an_after_row_that_is_not_a_whole_number_is_422_and_nothing_runs(recorder, value):
    response = await post({"after_row": value})
    assert response.status_code == 422 and response.json() == {"error": "invalid after_row"} and recorder == []


@pytest.mark.parametrize("value, expected", [(None, False), ("0", False), ("false", False), ("", False), ("no", False),
                                             ("1", True), ("true", True), ("TRUE", True), (" 1 ", True)])
async def test_include_capture_is_off_unless_one_or_true(recorder, value, expected):
    await post({} if value is None else {"include_capture": value})
    assert recorder[0]["include_capture"] is expected


@pytest.mark.parametrize("value, expected", [(None, False), ("0", False), ("false", False), ("", False), ("no", False),
                                             ("yes", False), ("on", False), ("1", True), ("true", True), ("TRUE", True),
                                             (" 1 ", True)])
async def test_include_unmarked_is_off_unless_one_or_true(recorder, value, expected):
    await post({} if value is None else {"include_unmarked": value})
    assert recorder[0]["include_unmarked"] is expected
    assert recorder[0]["include_capture"] is False              # the two flags are separate parameters


async def test_a_run_going_already_is_409_busy(bot, fake_ss, fakes):
    _store(3600, "error")
    await nr._lock.acquire()                        # another run is in progress in this process
    try:
        response = await asyncio.wait_for(post({"dry_run": "0"}), 5)
    finally:
        nr._lock.release()
    assert response.status_code == 409 and response.json() == {"error": "busy"}
    assert _inbox()[2]["status"] == "error"          # nothing ran


async def test_a_real_run_while_the_bot_only_captures_is_409_capture_mode_and_nothing_runs(bot, fake_ss, fakes, monkeypatch):
    process, writer = fakes
    _store(3600, "parse_failed")
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")

    for params in ({"dry_run": "0"}, {"dry_run": "false", "include_capture": "1", "include_unmarked": "1"}):
        response = await post(params)
        assert response.status_code == 409 and response.json() == {"error": "capture_mode"}
    assert process.calls == [] and writer.calls == [] and _inbox()[2]["status"] == "parse_failed"


async def test_a_dry_run_is_answered_200_while_the_bot_only_captures(bot, fake_ss, fakes, monkeypatch):
    _store(3600, "parse_failed")
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    for params in ({}, {"dry_run": "1"}):
        response = await post(params)
        assert response.status_code == 200 and response.json()["dry_run"] is True and response.json()["selected"] == 1


async def test_a_busy_answer_and_a_capture_mode_answer_are_told_apart(bot, fake_ss, fakes, monkeypatch):
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    refused = await post({"dry_run": "0"})
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "process")
    await nr._lock.acquire()
    try:
        busy = await asyncio.wait_for(post({"dry_run": "0"}), 5)
    finally:
        nr._lock.release()
    assert (refused.status_code, refused.json()) == (409, {"error": "capture_mode"})
    assert (busy.status_code, busy.json()) == (409, {"error": "busy"})


async def test_a_sheets_error_is_503_with_the_class_name_only(bot, fake_ss, monkeypatch, capsys):
    def unreadable():
        raise RuntimeError(f"quota exceeded for {SECRET_TEXT}")

    monkeypatch.setattr(sh, "read_noti_inbox", unreadable)
    response = await post({"dry_run": "0"})
    assert response.status_code == 503 and response.json() == {"error": "RuntimeError"}
    assert "SECRET" not in response.text + capsys.readouterr().out


async def test_the_route_answers_what_run_reprocess_returned(bot, fake_ss, fakes):
    _store(3600, "error")
    body = (await post({"limit": "5"})).json()
    assert set(body) == ANSWER_FIELDS


async def test_the_route_forwards_the_cursor_and_the_flags_to_the_real_run(bot, fake_ss, fakes):
    process, _ = fakes
    same = "2026-12-04T10:00:00+07:00"
    for i in range(4):
        _store(0, "parse_failed", body=f"row-{i}", received_at=same)
    first = (await post({"dry_run": "0", "limit": "2"})).json()
    assert (first["processed"], first["remaining"], first["next_since"], first["next_after_row"]) == (2, 2, same, 3)
    rest = (await post({"dry_run": "0", "limit": "5", "since": first["next_since"], "after_row": first["next_after_row"]})).json()
    assert (rest["selected"], rest["processed"], rest["remaining"]) == (2, 2, 0)
    assert [c[0]["body"] for c in process.calls] == ["row-0", "row-1", "row-2", "row-3"]


# ─── end to end, with the REAL pipeline ──────────────────────────

LIVE_BODY = "Account: 19031234561111\nBalance: VND 9,999,999\nNGUYEN VAN A chuyen tien"


@pytest.fixture
def world(fake_world, bot, monkeypatch):
    """The real pipeline over fake sheets, one TCB account known by email alias, the age windows pinned."""
    import handlers.sepay as sepay

    monkeypatch.setattr(sepay, "INGESTION_START_AT", "")
    monkeypatch.setattr(sepay, "NOTI_TX_MAX_AGE_MINUTES", 7 * 24 * 60)
    _seed_account(account_id="tcb_1111", source="email_tcb:****1111")
    return fake_world


def _stored(age_sec, body=LIVE_BODY, **extra):
    """An inbox row as the endpoint stores it: the account number masked, posted a few minutes before it arrived."""
    from handlers.noti_payload import mask_long_digit_runs

    posted = (datetime.now(VN) - timedelta(seconds=age_sec + 120)).isoformat(timespec="seconds")
    values = {
        "received_at": (datetime.now(VN) - timedelta(seconds=age_sec)).isoformat(timespec="seconds"),
        "platform": "ios", "bank_hint": "tcb", "app_id": "", "title": "+ VND 10,000", "subtitle": "",
        "body": mask_long_digit_runs(body), "posted_at": posted, "notif_key": "", "device_id": "iphone-1",
        "client_version": "ios-shortcut-1", "status": "captured", "note": "",
    }
    values.update(extra)
    sh.append_noti_inbox_row(values)
    return values


def _transactions():
    return sh._sheet(sh.S.TRANSACTIONS).get_all_values()[1:]


async def test_a_parse_failed_row_is_recorded_once_the_parser_reads_it(world):
    """The row failed before a parser fix; after it, the same stored text parses."""
    _stored(3600, status="parse_failed")
    assert _transactions() == []

    response = await post({"dry_run": "0"})

    assert response.json()["by_status"] == {"recorded": 1}
    assert len(_transactions()) == 1
    assert (_inbox()[2]["status"], _inbox()[2]["note"]) == ("recorded", "")


async def test_a_cut_off_row_whose_first_run_recorded_records_nothing_again(world):
    """The live run recorded the transaction and then died before it wrote the row's status: the row says `processing`."""
    values = _stored(3600, note="processing")
    live = await noti_process.process_notification(
        {name: values[name] for name in nr.IDENTITY_COLUMNS[1:]} | {"body": LIVE_BODY}, values["received_at"])
    assert live.status == "recorded" and len(_transactions()) == 1

    body = (await post({"dry_run": "0"})).json()

    assert body["by_status"] == {"duplicate": 1}
    assert len(_transactions()) == 1                               # still one transaction row
    assert (_inbox()[2]["status"], _inbox()[2]["note"]) == ("duplicate", "same_ref")
    assert (await post({"dry_run": "0"})).json()["selected"] == 0   # and a second run has nothing to do


async def test_a_cut_off_row_that_never_recorded_is_recorded(world):
    _stored(3600, note="processing")
    body = (await post({"dry_run": "0"})).json()
    assert body["by_status"] == {"recorded": 1} and len(_transactions()) == 1
    assert (_inbox()[2]["status"], _inbox()[2]["note"]) == ("recorded", "")


async def test_rows_stored_in_capture_mode_are_never_recorded_unless_asked(world):
    _stored(3600, note="capture_mode")
    dry = (await post()).json()
    assert (dry["selected"], dry["capture_mode_skipped"]) == (0, 1)
    assert (await post({"dry_run": "0"})).json()["processed"] == 0
    assert _transactions() == [] and _inbox()[2]["status"] == "captured"

    asked = (await post({"dry_run": "0", "include_capture": "1"})).json()
    assert asked["by_status"] == {"recorded": 1} and len(_transactions()) == 1


async def test_a_run_with_no_flag_records_the_cut_off_row_and_leaves_a_phase_zero_sample_alone(world):
    """The alerts and the guide tell the owner to run the tool with no flags: that must not record the capture week."""
    _stored(86400 * 3)                                             # Phase 0: captured days ago, no note
    _stored(3600, note="processing")                               # a cut-off process-mode run
    dry = (await post()).json()
    assert (dry["selected"], dry["by_kind"], dry["unmarked_skipped"]) == (1, {"processing": 1}, 1)

    run = (await post({"dry_run": "0"})).json()
    assert run["by_status"] == {"recorded": 1} and len(_transactions()) == 1
    assert [(r["status"], r["note"]) for r in _inbox().values()] == [("captured", ""), ("recorded", "")]
    assert (await post({"dry_run": "0"})).json()["selected"] == 0   # a second run: nothing, and the sample is still alone
    assert len(_transactions()) == 1


async def test_a_run_with_since_and_then_one_without_both_leave_the_phase_zero_samples_alone(world):
    _stored(86400 * 3)
    _stored(1800)                                                  # a sample inside the since window too
    since = (datetime.now(VN) - timedelta(hours=1)).isoformat(timespec="seconds")
    first = (await post({"since": since, "dry_run": "0"})).json()
    second = (await post({"dry_run": "0"})).json()
    assert (first["selected"], first["processed"], second["processed"]) == (0, 0, 0)
    assert first["unmarked_skipped"] == 1 and second["unmarked_skipped"] == 2
    assert _transactions() == [] and {r["status"] for r in _inbox().values()} == {"captured"}


async def test_include_unmarked_records_the_phase_zero_samples_only_when_asked_for(world):
    _stored(86400 * 3)
    dry = (await post({"include_unmarked": "1"})).json()
    assert (dry["selected"], dry["by_kind"], dry["unmarked_skipped"]) == (1, {"unmarked": 1}, 0)
    assert _transactions() == []                                   # the dry run recorded nothing

    run = (await post({"include_unmarked": "1", "dry_run": "0"})).json()
    assert run["by_status"] == {"recorded": 1} and len(_transactions()) == 1
    assert (_inbox()[2]["status"], _inbox()[2]["note"]) == ("recorded", "")


async def test_a_real_run_is_refused_in_capture_mode_so_nothing_is_recorded_behind_the_kill_switch(world, monkeypatch):
    _stored(3600, status="parse_failed")
    _stored(3700, note="processing")
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    response = await post({"dry_run": "0"})
    assert (response.status_code, response.json()) == (409, {"error": "capture_mode"})
    assert _transactions() == [] and [r["status"] for r in _inbox().values()] == ["parse_failed", "captured"]


# ─── the client script, over a fake HTTP layer ───────────────────

BOT = "https://your-app.up.railway.app"
ENV = {"BOT_URL": BOT, "CRON_SECRET": CRON}


def _answer(processed=0, remaining=0, selected=None, by_status=None, next_since=None, next_after_row=None, **more):
    return 200, {"dry_run": False, "selected": processed + remaining if selected is None else selected,
                 "processed": processed, "remaining": remaining, "by_status": by_status or {}, "by_kind": {},
                 "status_not_written": 0, "capture_mode_skipped": 0, "unmarked_skipped": 0, "stopped_by_time": False,
                 "next_since": next_since, "next_after_row": next_after_row, **more}


class FakeBot:
    """The HTTP layer: answers from a list (the last one repeats) and records every call."""

    def __init__(self, *answers, error=None):
        self.answers, self.calls, self.error = list(answers), [], error

    def __call__(self, base_url, secret, params, timeout):
        self.calls.append({"base_url": base_url, "secret": secret, "params": dict(params), "timeout": timeout})
        assert len(self.calls) <= 200, "runaway loop"        # a loop that never ends fails here instead of hanging
        if self.error:
            raise self.error
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def _main(argv, bot, env=None):
    return client.main(argv, call=bot, environ=ENV if env is None else env)


def test_a_real_run_repeats_the_call_from_the_cursor_the_last_answer_gave_until_nothing_remains(capsys):
    """The first two cursors are in the SAME second: only after_row tells the rows of that second apart."""
    second = "2026-12-04T10:00:00+07:00"
    bot = FakeBot(_answer(2, 3, by_status={"recorded": 2}, next_since=second, next_after_row=6),
                  _answer(2, 1, by_status={"recorded": 1, "duplicate": 1}, next_since=second, next_after_row=8),
                  _answer(1, 0, by_status={"parse_failed": 1}))
    assert _main(["--since", "2026-12-04T09:30"], bot) == 0

    assert [(c["params"].get("since"), c["params"].get("after_row")) for c in bot.calls] == [
        ("2026-12-04T09:30", None), (second, "6"), (second, "8")]
    assert all(c["params"]["dry_run"] == "0" and c["params"]["limit"] == "20" and c["params"]["include_capture"] == "0"
               and c["params"]["include_unmarked"] == "0" for c in bot.calls)
    out = capsys.readouterr().out
    assert "Reprocessed 5 of 5 row(s) in 3 call(s)" in out
    lines = {ln.split()[0]: int(ln.split()[1]) for ln in out.splitlines() if ln.startswith("  ")}
    assert lines == {"duplicate": 1, "parse_failed": 1, "recorded": 3}
    assert "still waiting" not in out


def test_a_loop_with_no_since_of_its_own_starts_with_neither_and_follows_the_cursor_after(capsys):
    bot = FakeBot(_answer(1, 1, by_status={"recorded": 1}, next_since="2026-12-04T10:00:00+07:00", next_after_row=3),
                  _answer(1, 0, by_status={"recorded": 1}))
    assert _main([], bot) == 0
    assert "since" not in bot.calls[0]["params"] and "after_row" not in bot.calls[0]["params"]
    assert (bot.calls[1]["params"]["since"], bot.calls[1]["params"]["after_row"]) == ("2026-12-04T10:00:00+07:00", "3")


def test_a_cursor_with_no_time_goes_on_with_after_row_alone(capsys):
    """The bot ended its batch on a row with no readable received_at: it answers null for next_since."""
    bot = FakeBot(_answer(1, 2, by_status={"recorded": 1}, next_since=None, next_after_row=4),
                  _answer(2, 0, by_status={"recorded": 2}))
    assert _main([], bot) == 0
    assert bot.calls[1]["params"]["after_row"] == "4" and "since" not in bot.calls[1]["params"]
    assert "Reprocessed 3 of 3 row(s) in 2 call(s)" in capsys.readouterr().out


def test_a_dry_run_makes_one_call_that_runs_nothing_and_prints_how_many_rows_of_each_kind(capsys):
    bot = FakeBot(_answer(0, 6, selected=6, by_status={"parse_failed": 3, "error": 1, "captured": 2}, dry_run=True,
                          by_kind={"parse_failed": 3, "error": 1, "processing": 2},
                          capture_mode_skipped=5, unmarked_skipped=12))
    assert _main(["--dry-run", "--limit", "50"], bot) == 0
    assert len(bot.calls) == 1
    assert bot.calls[0]["params"] == {"dry_run": "1", "limit": "50", "include_capture": "0", "include_unmarked": "0"}
    out = capsys.readouterr().out
    assert "Dry run: 6 row(s) would be reprocessed; nothing was run or written" in out
    kinds = {ln.split()[0]: int(ln.split()[1]) for ln in out.splitlines() if ln.startswith("  ") and ln.split()[1].isdigit()}
    assert kinds == {"error": 1, "parse_failed": 3, "processing": 2}
    assert "a run cut off before its status update" in out
    assert "Left alone, not run:" in out
    assert "5 captured row(s) stored in capture mode" in out and "--include-capture runs them" in out
    assert "12 captured row(s) with no note (Phase 0 samples)" in out and "--include-unmarked runs them" in out
    assert "may already exist through their email or SePay copy" in out and "dry run first" in out


def test_a_real_run_says_what_it_left_alone_from_the_first_answer(capsys):
    bot = FakeBot(_answer(2, 1, by_status={"recorded": 2}, capture_mode_skipped=3, unmarked_skipped=7,
                          next_since="2026-12-04T10:00:00+07:00", next_after_row=4),
                  _answer(1, 0, by_status={"recorded": 1}, capture_mode_skipped=0, unmarked_skipped=0))
    assert _main([], bot) == 0
    out = capsys.readouterr().out
    assert "Left alone, not run:" in out and "3 captured row(s) stored in capture mode" in out
    assert "7 captured row(s) with no note (Phase 0 samples)" in out and "--include-unmarked runs them" in out


def test_a_dry_run_with_nothing_left_alone_says_nothing_about_it(capsys):
    assert _main(["--dry-run"], FakeBot(_answer(0, 1, by_kind={"parse_failed": 1}, dry_run=True))) == 0
    assert "Left alone" not in capsys.readouterr().out


def test_the_flags_are_passed_on_as_separate_parameters():
    bot = FakeBot(_answer())
    assert _main(["--dry-run", "--include-unmarked"], bot) == 0
    assert (bot.calls[0]["params"]["include_unmarked"], bot.calls[0]["params"]["include_capture"]) == ("1", "0")
    assert _main(["--dry-run", "--include-capture", "--include-unmarked"], bot) == 0
    assert (bot.calls[1]["params"]["include_unmarked"], bot.calls[1]["params"]["include_capture"]) == ("1", "1")


def test_the_flags_are_sent_on_every_call_of_the_loop():
    bot = FakeBot(_answer(1, 1, next_since="2026-12-04T10:00:00+07:00", next_after_row=3), _answer(1, 0))
    assert _main(["--include-unmarked"], bot) == 0
    assert [c["params"]["include_unmarked"] for c in bot.calls] == ["1", "1"]


def test_the_call_cap_ends_a_loop_that_never_gets_to_zero(capsys):
    bot = FakeBot(_answer(1, 5, by_status={"recorded": 1}, next_since="2026-12-04T10:00:01+07:00", next_after_row=9))
    assert _main([], bot) == 0
    assert len(bot.calls) == client.MAX_CALLS == 50
    assert "5 row(s) are still waiting" in capsys.readouterr().out


@pytest.mark.parametrize("last", [
    _answer(0, 4, next_since="2026-12-04T10:00:01+07:00", next_after_row=9),     # no progress
    _answer(2, 4, next_since="2026-12-04T10:00:01+07:00", next_after_row=None),  # nowhere to go on from
    _answer(2, 4, next_since=None, next_after_row=None),
])
def test_a_call_that_made_no_progress_or_gave_no_place_to_continue_from_ends_the_loop(last, capsys):
    bot = FakeBot(last)
    assert _main([], bot) == 0
    assert len(bot.calls) == 1 and "4 row(s) are still waiting" in capsys.readouterr().out


@pytest.mark.parametrize("row", ["7", True, False, -1, 1.5, [7], None])
def test_a_cursor_row_that_is_not_a_whole_number_of_at_least_zero_is_no_cursor(row, capsys):
    bot = FakeBot(_answer(2, 4, next_since="2026-12-04T10:00:01+07:00", next_after_row=row))
    assert _main([], bot) == 0
    assert len(bot.calls) == 1 and "4 row(s) are still waiting" in capsys.readouterr().out


def test_the_secret_is_in_the_header_argument_only_never_in_the_params_the_url_or_the_output(capsys):
    bot = FakeBot(_answer(1, 0, by_status={"recorded": 1}))
    assert _main([], bot) == 0
    call = bot.calls[0]
    assert call["secret"] == CRON and call["base_url"] == BOT
    assert CRON not in json.dumps(call["params"]) and "secret" not in call["params"]
    captured = capsys.readouterr()
    assert CRON not in captured.out + captured.err


@pytest.mark.parametrize("env", [{}, {"BOT_URL": BOT}, {"CRON_SECRET": CRON}, {"BOT_URL": "", "CRON_SECRET": CRON},
                                 {"BOT_URL": BOT, "CRON_SECRET": "  "}])
def test_a_missing_variable_is_one_line_on_stderr_and_exit_two_with_no_call(env, capsys):
    bot = FakeBot(_answer())
    assert _main([], bot, env=env) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and len(captured.err.strip().splitlines()) == 1 and "BOT_URL" in captured.err
    assert "CRON_SECRET" in captured.err and bot.calls == []


@pytest.mark.parametrize("url", ["http://bot.example.com", "ftp://bot.example.com", "https://user:pw@bot.example.com",
                                 "https://bot.example.com?x=1", "https://bot.example.com#frag", "bot.example.com",
                                 "https://", "http://localhost.evil.com"])
def test_a_bot_url_the_secret_must_not_go_to_is_refused(url, capsys):
    bot = FakeBot(_answer())
    assert _main([], bot, env={"BOT_URL": url, "CRON_SECRET": CRON}) == 2 and bot.calls == []
    assert CRON not in capsys.readouterr().err


@pytest.mark.parametrize("url, sent", [
    (BOT, BOT), (BOT + "/", BOT), ("http://localhost:8000", "http://localhost:8000"),
    ("http://127.0.0.1:8000/", "http://127.0.0.1:8000"),
])
def test_https_and_a_local_http_address_are_accepted(url, sent):
    bot = FakeBot(_answer())
    assert _main(["--dry-run"], bot, env={"BOT_URL": url, "CRON_SECRET": CRON}) == 0
    assert bot.calls[0]["base_url"] == sent


CAPTURE_HINT = "NOTI_MODE on the bot is capture; set process first or use --dry-run"


@pytest.mark.parametrize("status, body, shown, hint", [
    (403, {"error": True, "message": "invalid cron secret"}, "HTTP 403", "CRON_SECRET"),
    (409, {"error": "busy"}, "HTTP 409 (busy)", "already running"),
    (409, {"error": "capture_mode"}, "HTTP 409 (capture_mode)", CAPTURE_HINT),
    (503, {"error": "APIError", "detail": SECRET_TEXT}, "HTTP 503 (APIError)", None),
    (422, {"error": "invalid since"}, "HTTP 422 (invalid since)", None),
    (500, {}, "HTTP 500", None),
    (502, {"error": SECRET_TEXT + "\nmore text"}, "HTTP 502", None),         # an error field that is not a short name
])
def test_a_non_200_prints_the_status_code_and_the_error_field_only(status, body, shown, hint, capsys):
    bot = FakeBot((status, body))
    assert _main([], bot) == 1
    captured = capsys.readouterr()
    assert shown in captured.err and captured.out == "" and len(bot.calls) == 1
    assert (hint in captured.err) if hint else True
    assert "MEMO" not in captured.err and "NGUYEN" not in captured.err and CRON not in captured.err


def test_the_capture_mode_hint_is_one_line_and_belongs_to_that_error_alone(capsys):
    assert _main([], FakeBot((409, {"error": "capture_mode"}))) == 1
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1 and CAPTURE_HINT in err and "already running" not in err
    for other in ({"error": "busy"}, {"error": "something_else"}, {}):
        assert _main([], FakeBot((409, other))) == 1
        assert CAPTURE_HINT not in capsys.readouterr().err
    assert _main([], FakeBot((503, {"error": "capture_mode"}))) == 1          # only a 409 earns it
    assert CAPTURE_HINT not in capsys.readouterr().err


def test_an_error_in_the_middle_of_a_loop_stops_it_and_says_so(capsys):
    bot = FakeBot(_answer(2, 3, by_status={"recorded": 2}, next_since="2026-12-04T10:00:01+07:00", next_after_row=5),
                  (503, {"error": "APIError"}))
    assert _main([], bot) == 1
    assert len(bot.calls) == 2 and "HTTP 503 (APIError)" in capsys.readouterr().err


def test_a_network_error_prints_its_class_only(capsys):
    bot = FakeBot(error=ConnectionError(f"cannot reach {BOT}/trigger/noti-reprocess?since=x with {CRON}"))
    assert _main([], bot) == 1
    captured = capsys.readouterr()
    assert "ConnectionError" in captured.err and CRON not in captured.err + captured.out and BOT not in captured.err
    assert "No answer" not in captured.err                             # that is the timeout's message, not this one
    assert "run --dry-run to see what is left" in captured.err          # a batch may have started: do not imply it did not


def test_a_dry_run_that_cannot_reach_the_bot_does_not_talk_about_a_batch(capsys):
    assert _main(["--dry-run"], FakeBot(error=ConnectionError("down"))) == 1
    err = capsys.readouterr().err
    assert "ConnectionError" in err and "batch" not in err


@pytest.mark.parametrize("error", [
    TimeoutError("timed out"), socket.timeout("timed out"),
    urllib.error.URLError(TimeoutError("timed out")),                   # urllib wraps a connect timeout like this
    urllib.error.URLError(socket.timeout(f"timed out talking to {BOT} with {CRON}")),
])
def test_a_timeout_says_the_bot_may_still_be_finishing_the_batch_and_never_that_nothing_ran(error, capsys):
    bot = FakeBot(error=error)
    assert _main(["--timeout", "5"], bot) == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == ("No answer within 5 s: the bot may still be finishing the batch. "
                                    "Run --dry-run to see what is left.")
    assert "nothing" not in captured.err.lower() and CRON not in captured.err + captured.out and BOT not in captured.err
    assert captured.out == "" and len(bot.calls) == 1


def test_a_timeout_in_the_middle_of_a_loop_says_so_and_stops(capsys):
    bot = FakeBot(_answer(2, 3, by_status={"recorded": 2}, next_since="2026-12-04T10:00:01+07:00", next_after_row=5))
    calls = []                                                           # the second call times out

    def flaky(base_url, secret, params, timeout):
        calls.append(params)
        if len(calls) == 2:
            raise TimeoutError("timed out")
        return bot(base_url, secret, params, timeout)

    assert client.main([], call=flaky, environ=ENV) == 1
    assert len(calls) == 2 and "No answer within 900 s" in capsys.readouterr().err


def test_only_counts_are_printed_whatever_the_bot_answers(capsys):
    hostile = _answer(3, 0, by_status={"recorded": 1, SECRET_TEXT: 2, "parse_failed": "NGUYEN VAN A"},
                      note=SECRET_TEXT, extra={"text": SECRET_TEXT})
    assert _main([], FakeBot(hostile)) == 0
    out = capsys.readouterr().out
    assert "MEMO" not in out and "NGUYEN" not in out and "19031234567888" not in out
    assert "recorded" in out and "other" in out


def test_only_counts_are_printed_for_a_hostile_dry_run_too(capsys):
    hostile = _answer(0, 3, dry_run=True, by_kind={"parse_failed": 1, SECRET_TEXT: 2, "processing": "NGUYEN VAN A"},
                      capture_mode_skipped=SECRET_TEXT, unmarked_skipped=True)
    assert _main(["--dry-run"], FakeBot(hostile)) == 0
    out = capsys.readouterr().out
    assert "MEMO" not in out and "NGUYEN" not in out and "19031234567888" not in out
    assert "parse_failed" in out and "other" in out and "Left alone" not in out    # a non-integer count counts for nothing


def test_a_status_the_sheet_refused_to_write_is_reported(capsys):
    bot = FakeBot(_answer(2, 0, by_status={"recorded": 2}, status_not_written=1))
    assert _main([], bot) == 0
    assert "The status was not written for 1 row(s)" in capsys.readouterr().out


def test_the_timeout_and_limit_flags_are_passed_on():
    bot = FakeBot(_answer())
    assert _main(["--dry-run", "--timeout", "42", "--limit", "7"], bot) == 0
    assert bot.calls[0]["timeout"] == 42 and bot.calls[0]["params"]["limit"] == "7"


def test_the_default_timeout_is_comfortably_above_a_call():
    """A call runs MAX_RUN_SECONDS, plus the wait its last row owes and one row's own time."""
    bot = FakeBot(_answer())
    assert _main(["--dry-run"], bot) == 0
    assert bot.calls[0]["timeout"] == client.DEFAULT_TIMEOUT == 900
    assert client.DEFAULT_TIMEOUT >= 3 * (PRODUCTION["box"] + PRODUCTION["pipeline_pause"])


# the real HTTP layer, with urllib faked out

class _Response:
    def __init__(self, status, payload):
        self.status, self._payload = status, json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_call_route_sends_a_post_with_the_secret_in_a_header_and_the_cursor_encoded(monkeypatch):
    seen = []
    monkeypatch.setattr(client._OPENER, "open", lambda request, timeout: seen.append((request, timeout)) or _Response(200, {"a": 1}))
    status, body = client.call_route(BOT, CRON, {"dry_run": "1", "since": "2026-12-04T10:00:01+07:00", "after_row": "6"}, 12)
    (request, timeout), = seen
    assert (status, body, timeout) == (200, {"a": 1}, 12)
    assert request.get_method() == "POST" and request.full_url.startswith(f"{BOT}{client.ROUTE}?")
    assert request.get_header("Authorization") == f"Bearer {CRON}"
    assert "since=2026-12-04T10%3A00%3A01%2B07%3A00" in request.full_url      # a "+" would have become a space
    assert "after_row=6" in request.full_url
    assert CRON not in request.full_url


def test_call_route_returns_the_status_and_body_of_an_http_error(monkeypatch):
    import io

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 409, "Conflict", {}, io.BytesIO(b'{"error": "busy"}'))

    monkeypatch.setattr(client._OPENER, "open", refuse)
    assert client.call_route(BOT, CRON, {}, 5) == (409, {"error": "busy"})


@pytest.mark.parametrize("raw, expected", [(b"not json", {}), (b"[1, 2]", {}), (b'"text"', {}), (b"", {}), (b'{"a": 2}', {"a": 2})])
def test_an_answer_that_is_not_a_json_object_is_an_empty_one(raw, expected):
    assert client._as_object(raw) == expected


def test_a_redirect_is_never_followed_because_it_would_carry_the_secret_along():
    assert client._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example") is None


# the whole way: client -> route -> bot-side run -> real pipeline -> fake sheets

def _over_http(loop):
    """The client's HTTP layer, pointed at the real route on this loop (the client itself runs in a worker thread)."""
    def over_http(base_url, secret, params, timeout):
        response = asyncio.run_coroutine_threadsafe(post(params, bearer=secret), loop).result(60)
        return response.status_code, response.json()
    return over_http


async def test_the_client_and_the_route_and_the_real_pipeline_end_to_end(world):
    for age in (5000, 4000, 3000):
        _stored(age, status="parse_failed")                              # one account; each push has its own posted_at
    over_http = _over_http(asyncio.get_running_loop())

    async def run(*argv):
        return await asyncio.to_thread(client.main, list(argv), call=over_http, environ=ENV)

    assert await run("--dry-run") == 0
    assert _transactions() == []                                          # a dry run recorded nothing
    assert await run("--limit", "1") == 0                                 # three calls, one row each
    assert len(_transactions()) == 3 and {r["status"] for r in _inbox().values()} == {"recorded"}
    assert await run("--limit", "1") == 0                                 # a second run changes nothing
    assert len(_transactions()) == 3


async def test_25_rows_sharing_one_second_are_each_visited_once_by_the_client_loop(bot, fake_ss, fakes, capsys):
    """The round-3 finding: ten a call, the old cursor dropped the 15 rows of that second that did not fit."""
    process, _ = fakes
    process.default = "parse_failed"                                      # the parser still cannot read any of them
    same = "2026-12-04T10:00:00+07:00"
    for i in range(25):
        _store(0, "parse_failed", body=f"row-{i:02d}", received_at=same)
    over_http = _over_http(asyncio.get_running_loop())

    assert await asyncio.to_thread(client.main, ["--limit", "10"], call=over_http, environ=ENV) == 0

    bodies = [c[0]["body"] for c in process.calls]
    assert len(bodies) == 25 and sorted(set(bodies)) == [f"row-{i:02d}" for i in range(25)]    # all, each exactly once
    out = capsys.readouterr().out
    assert "Reprocessed 25 of 25 row(s) in 3 call(s)" in out and "still waiting" not in out
    assert {ln.split()[0]: int(ln.split()[1]) for ln in out.splitlines() if ln.startswith("  ")} == {"parse_failed": 25}
    # still parse_failed, so a LATER run goes through all of them again
    assert await asyncio.to_thread(client.main, ["--limit", "10"], call=over_http, environ=ENV) == 0
    assert len(process.calls) == 50


async def test_a_client_loop_follows_the_cursor_through_a_time_boxed_call_to_the_end(bot, fake_ss, fakes, real_waits, ticks, capsys):
    """Each call stops after the time box (5 rows here); the client carries on from the cursor until nothing remains."""
    process, _ = fakes
    process.clock, process.cost = ticks, 5.0
    same = "2026-12-04T10:00:00+07:00"
    for i in range(12):
        _store(0, "error", body=f"row-{i:02d}", received_at=same)
    over_http = _over_http(asyncio.get_running_loop())

    assert await asyncio.to_thread(client.main, ["--limit", "100"], call=over_http, environ=ENV) == 0

    assert [c[0]["body"] for c in process.calls] == [f"row-{i:02d}" for i in range(12)]      # every row once, in order
    assert "Reprocessed 12 of 12 row(s) in 3 call(s)" in capsys.readouterr().out             # 5 + 5 + 2


# ─── the offline contract ────────────────────────────────────────

def test_the_script_imports_nothing_from_the_bot():
    code = f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import noti_reprocess\n" \
           "bad = [m for m in sys.modules if m in ('config', 'sheets', 'handlers', 'main') or m.startswith('handlers.')]\n" \
           "assert not bad, bad\n"
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_help_works_with_an_empty_environment():
    done = subprocess.run([sys.executable, str(SCRIPTS / "noti_reprocess.py"), "--help"], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin"}, cwd=str(SCRIPTS.parent))
    assert done.returncode == 0, done.stderr
    for flag in ("--dry-run", "--since", "--include-capture", "--include-unmarked", "--limit", "--timeout",
                 "BOT_URL", "CRON_SECRET"):
        assert flag in done.stdout, flag
    assert "always do this first" in " ".join(done.stdout.split())      # the dry run comes first


def test_a_missing_environment_is_exit_two_not_a_traceback():
    done = subprocess.run([sys.executable, str(SCRIPTS / "noti_reprocess.py"), "--dry-run"], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin"}, cwd=str(SCRIPTS.parent))
    assert done.returncode == 2 and "BOT_URL" in done.stderr and "Traceback" not in done.stderr
