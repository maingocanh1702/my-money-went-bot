"""handlers/parse_utils.py — the helpers both bank parsers share (email and phone notifications).

posted_at is client-supplied text and becomes the transaction's date (its month bucket, its age check), so
most of these tests are about what must NOT be believed: an ambiguous numeric date, a time nobody wrote, a
device clock running ahead, hostile input. The amount and reference helpers moved here from email_parser
and must behave exactly as before.
"""
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest

from handlers import email_parser
from handlers.parse_utils import find_ref_code, parse_amount_str, parse_posted_at

ROOT = Path(__file__).resolve().parents[2]
RECEIVED = "2026-12-04T17:30:00+07:00"   # the server's clock, in the form noti_ingest writes it


# ─── Moved from email_parser, unchanged ──────────────────────────

def test_email_parser_still_exposes_the_moved_helpers_under_their_old_names():
    assert email_parser._parse_amount_str is parse_amount_str
    assert email_parser._find_ref_code is find_ref_code


@pytest.mark.parametrize("text, amount", [
    ("500,000 VND", 500000.0), ("-50.000đ", 50000.0), ("+2,000,000", 2000000.0), ("45.000 đ", 45000.0),
    ("1.234.567,89", 1234567.89), ("1,234,567.89", 1234567.89), ("100.50", 100.5), ("1,5", 1.5),
    ("no digits here", 0.0), ("", 0.0), ("1,,", 0.0),
])
def test_parse_amount_str_behaves_as_it_did_in_email_parser(text, amount):
    assert parse_amount_str(text) == pytest.approx(amount)


@pytest.mark.parametrize("body, ref", [
    ("Mã GD: FT26338ABC12", "FT26338ABC12"), ("Reference: ABCDEF12", "ABCDEF12"),
    ("Transaction ID 1234567890", "1234567890"), ("Số tham chiếu: N500000000", "N500000000"),
    ("Mã GD: 1234567", None), ("no reference at all", None),
])
def test_find_ref_code_behaves_as_it_did_in_email_parser(body, ref):
    assert find_ref_code(body) == ref


# ─── posted_at: the forms that are believed ──────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("Dec 4, 2026 at 5:26\u202fPM", "2026-12-04T17:26:00+07:00"),     # the real iOS bytes: U+202F before PM
    ("Dec 4, 2026 at 5:26\u00a0PM", "2026-12-04T17:26:00+07:00"),
    ("Dec 4, 2026 at 5:26 PM", "2026-12-04T17:26:00+07:00"),
    ("Dec 4, 2026 at 5:26PM", "2026-12-04T17:26:00+07:00"),
    ("  Dec  4,  2026  at  5:26 \u202f PM ", "2026-12-04T17:26:00+07:00"),
    ("Dec 4, 2026, 5:26 PM", "2026-12-04T17:26:00+07:00"),
    ("December 4, 2026 at 5:26 PM", "2026-12-04T17:26:00+07:00"),
    ("dec 4, 2026 at 5:26 pm", "2026-12-04T17:26:00+07:00"),
    ("Dec 4, 2026 at 5:26:07 PM", "2026-12-04T17:26:07+07:00"),
    ("Dec 4, 2026 at 17:26", "2026-12-04T17:26:00+07:00"),             # a 24-hour device
    ("Dec 4, 2026 at 17:26:07", "2026-12-04T17:26:07+07:00"),
    ("Dec 4, 2026 at 12:05 AM", "2026-12-04T00:05:00+07:00"),
    ("Dec 4, 2026 at 12:05 PM", "2026-12-04T12:05:00+07:00"),
    ("Sep 4, 2026 at 9:00 AM", "2026-09-04T09:00:00+07:00"),
    ("Sept 4, 2026 at 9:00 AM", "2026-09-04T09:00:00+07:00"),
    ("2026-12-04T17:26:00+07:00", "2026-12-04T17:26:00+07:00"),
    ("2026-12-04T10:26:00Z", "2026-12-04T17:26:00+07:00"),
    ("2026-12-04T05:26:00-05:00", "2026-12-04T17:26:00+07:00"),
    ("2026-12-04T17:26:00", "2026-12-04T17:26:00+07:00"),               # naive = Vietnam time
    ("2026-12-04 17:26", "2026-12-04T17:26:00+07:00"),
    ("2026-12-04T17:26:00.250+07:00", "2026-12-04T17:26:00.250000+07:00"),
])
def test_posted_at_forms_that_are_believed(raw, expected):
    for received in (RECEIVED, ""):
        when = parse_posted_at(raw, received)
        assert when.isoformat() == expected
        assert when.tzinfo.zone == "Asia/Ho_Chi_Minh" and when.utcoffset() == timedelta(hours=7)


# ─── posted_at: what is not believed, and the fallback ───────────

@pytest.mark.parametrize("raw", [
    "", "   ", "garbage", "today", None, 12345, 1764841587000,
    "12/04/2026 17:26", "04/12/2026 17:26", "4/12/26, 5:26 PM",   # numeric day/month: 4 Dec or 12 Apr?
    "2026-12-04",                                                 # no time: midnight would be invented
    "2026-W49-5T17:26", "20261204T172600", "2026-12-04T17",       # fromisoformat reads these; we do not
    "2026-12-04T24:00:00", "Dec 32, 2026 at 5:26 PM", "Feb 30, 2026 at 5:26 PM",
    "Dec 4, 2026 at 13:26 PM", "Dec 4, 2026 at 0:26 AM", "Dec 4, 2026 at 24:00", "Dec 4, 2026 at 5:60 PM",
    "Foo 4, 2026 at 5:26 PM", "Dec 4 2026 at 5:26 PM", "Dec 4, 26 at 5:26 PM",
    "4 Dec 2026 at 17:26",                                        # day first: not a form the Shortcut sends
    "Dec 4, 2026 at 5:26 PM\x00", "Dec\x004, 2026 at 5:26 PM",
    "\uff12\uff10\uff12\uff16-12-04T17:26",                       # fullwidth digits
    "9999-12-31T23:59:59-12:00", "0001-01-01T00:00:00+14:00",     # ISO, but outside datetime's range in VN time
    "2026-12-04T17:26:00+07:00" + " " * 60,                       # longer than any date
])
def test_an_unreadable_posted_at_falls_back_to_received_at(raw):
    assert parse_posted_at(raw, RECEIVED).isoformat() == RECEIVED
    assert parse_posted_at(raw, "") is None
    assert parse_posted_at(raw) is None


def test_a_posted_at_ahead_of_the_server_clock_is_not_believed():
    """A skewed device clock would file the transaction in a later month: up to 10 minutes ahead is drift
    and is believed, more is not. Compared as instants, so the offset it is written in does not matter."""
    assert parse_posted_at("2026-12-04T17:40:00+07:00", RECEIVED).isoformat() == "2026-12-04T17:40:00+07:00"
    assert parse_posted_at("2026-12-04T17:40:01+07:00", RECEIVED).isoformat() == RECEIVED
    assert parse_posted_at("2026-12-04T10:40:00Z", RECEIVED).isoformat() == "2026-12-04T17:40:00+07:00"
    assert parse_posted_at("2026-12-04T10:40:01Z", RECEIVED).isoformat() == RECEIVED
    assert parse_posted_at("Dec 4, 2026 at 5:41 PM", RECEIVED).isoformat() == RECEIVED
    assert parse_posted_at("Jan 1, 2027 at 12:01 AM", RECEIVED).isoformat() == RECEIVED   # next month
    # The text says 2027 against 2026, the instants are 5 minutes apart: believed.
    assert parse_posted_at("2027-01-01T00:00:00+07:00", "2026-12-31T16:55:00Z").isoformat() == (
        "2027-01-01T00:00:00+07:00")


def test_a_late_posted_at_is_believed():
    """The Android outbox keeps notifications for 7 days. How old is too old is sepay's age check."""
    assert parse_posted_at("2026-11-28T08:00:00+07:00", RECEIVED).isoformat() == "2026-11-28T08:00:00+07:00"
    assert parse_posted_at("Dec 4, 2025 at 5:26 PM", RECEIVED).isoformat() == "2025-12-04T17:26:00+07:00"


@pytest.mark.parametrize("received, expected", [
    ("2026-12-04T17:30:00+07:00", "2026-12-04T17:30:00+07:00"),
    ("2026-12-04T10:30:00Z", "2026-12-04T17:30:00+07:00"),
    ("2026-12-04T17:30:00", "2026-12-04T17:30:00+07:00"),
    ("Dec 4, 2026 at 5:30 PM", None),       # the server writes ISO; anything else is not its clock
    ("garbage", None), ("", None), (None, None),
])
def test_received_at_is_read_as_iso_only(received, expected):
    when = parse_posted_at("unreadable", received)
    assert (when.isoformat() if when else None) == expected


def test_without_a_usable_received_at_a_readable_posted_at_is_believed_as_is():
    for received in ("", "garbage", None):
        assert parse_posted_at("Dec 4, 2027 at 5:26 PM", received).isoformat() == "2027-12-04T17:26:00+07:00"


HOSTILE = [
    "x" * 16_000, " " * 16_000, "1" * 16_000, "\x00" * 16_000, "\u202f" * 16_000,
    "Dec 4, 2026 at " + "5" * 16_000, "2026-12-04T17:26:00" + "0" * 16_000,
]


@pytest.mark.parametrize("hostile", HOSTILE, ids=[f"hostile{i}" for i in range(len(HOSTILE))])
def test_hostile_posted_at_is_refused_quickly_and_never_raises(hostile):
    started = time.monotonic()
    for _ in range(50):
        assert parse_posted_at(hostile, hostile) is None
    assert time.monotonic() - started < 1.0


# ─── No credentials needed ───────────────────────────────────────

def test_the_parse_modules_import_without_config_or_sheets():
    """config.py exits when the bot's env is missing; the offline scripts import these modules."""
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "import handlers.parse_utils, handlers.noti_parser, handlers.noti_parser_tcb, handlers.noti_parser_ocb, handlers.noti_parser_tpb, handlers.noti_payload\n"
        "assert 'config' not in sys.modules and 'sheets' not in sys.modules, sorted(sys.modules)\n"
    ) % str(ROOT)
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
