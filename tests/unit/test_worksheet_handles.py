"""sheets._worksheet: a tab lookup is one Sheets read, so the handle is remembered for a few minutes.

The handle carries no data; every read and write through it addresses cells by the tab's title. What this file
pins is when a lookup is skipped and when it is not: expiry, another spreadsheet object, a tab that does not exist
yet (never remembered), and the number of Sheets calls of the work this was done for: an auto-paired transfer leg.
"""
import gspread
import pytest

import sheets as sh


class _Ss:
    def __init__(self, names):
        self.names, self.lookups = set(names), 0

    def worksheet(self, name):
        self.lookups += 1
        if name not in self.names:
            raise gspread.WorksheetNotFound(name)
        return object()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    sh.invalidate_worksheet_handles()
    yield
    sh.invalidate_worksheet_handles()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(sh.time, "time", lambda: now[0])
    return now


def test_a_second_lookup_of_the_same_tab_is_not_a_read(clock):
    ss = _Ss({"A", "B"})
    first = sh._worksheet(ss, "A")
    assert sh._worksheet(ss, "A") is first and ss.lookups == 1
    sh._worksheet(ss, "B")
    assert ss.lookups == 2                                   # another tab is its own entry


def test_the_handle_is_looked_up_again_after_the_ttl(clock):
    ss = _Ss({"A"})
    sh._worksheet(ss, "A")
    clock[0] += sh._WORKSHEET_TTL - 1
    sh._worksheet(ss, "A")
    assert ss.lookups == 1
    clock[0] += 2
    sh._worksheet(ss, "A")
    assert ss.lookups == 2


def test_a_tab_that_does_not_exist_is_never_remembered(clock):
    ss = _Ss(set())
    for _ in range(2):
        with pytest.raises(gspread.WorksheetNotFound):
            sh._worksheet(ss, "A")
    ss.names.add("A")                                        # created meanwhile: found at once
    assert sh._worksheet(ss, "A") is not None


def test_another_spreadsheet_object_does_not_see_the_remembered_handles(clock):
    one, two = _Ss({"A"}), _Ss({"A"})
    a = sh._worksheet(one, "A")
    assert sh._worksheet(two, "A") is not a and two.lookups == 1


def test_invalidate_forgets_everything(clock):
    ss = _Ss({"A"})
    sh._worksheet(ss, "A")
    sh.invalidate_worksheet_handles()
    sh._worksheet(ss, "A")
    assert ss.lookups == 2


# ─── What an auto-paired transfer leg costs ──────────────────────

from tests.unit.test_noti_process import sheets_calls  # noqa: E402,F401  (fixture import)
from tests.unit.test_noti_webhook import (  # noqa: E402,F401  (fixture import)
    bot, fake_world, limiter_clock, post, push, seed_tcb, transactions,
)

READS_OF_A_PAIRED_LEG = 20   # measured 19 after this change; it was 50 of the ~60 reads a minute the quota gives
READS_OF_A_PLAIN_LEG = 8     # measured 6; it was 13


async def test_an_auto_paired_incoming_leg_stays_far_below_the_minute_quota(bot, limiter_clock, sheets_calls):
    """Two transfers a minute apart used to exhaust the Sheets read quota: the second leg of the second one was
    refused with 503 and never recorded. Measured with warm caches, like the ceilings test next door."""
    seed_tcb("1111", "2222")

    def leg(sign, account, amount, n):
        return push(3 if sign == "-" else 1, title=f"{sign} VND {amount:,}",
                    body=f"Account: ******{account}\nBalance: VND {n},999,999\nMemo {n}. Ma tham chieu {100000 + n}")

    for n, (sign, account) in enumerate((("-", "1111"), ("+", "2222"))):       # warm the caches, create the tabs
        limiter_clock[0] += 61
        await post(leg(sign, account, 220_000, n))
    costs = {}
    for label, (sign, account) in (("out", ("-", "1111")), ("in", ("+", "2222"))):
        limiter_clock[0] += 61
        sheets_calls.update(reads=0, writes=0)
        assert (await post(leg(sign, account, 330_000, 7))).status_code == 200
        costs[label] = sheets_calls["reads"]
    rows = transactions()
    assert rows[-1][6] == "Tiền vào" and rows[-1][17] == "transfer", rows[-1]       # it was paired
    assert costs["in"] <= READS_OF_A_PAIRED_LEG and costs["out"] <= READS_OF_A_PLAIN_LEG, costs


# ─── A remembered size is never acted on ──────────────────────────

class _Tab:
    def __init__(self, title, rows, cols):
        self.title, self.row_count, self.col_count, self.resized = title, rows, cols, []

    def resize(self, rows=None, cols=None):
        self.resized.append((rows, cols))
        if rows:
            self.row_count = rows
        if cols:
            self.col_count = cols


class _SsOfTabs:
    def __init__(self):
        self.live = _Tab("T", 1000, 20)

    def worksheet(self, name):
        return self.live if name == "T" else (_ for _ in ()).throw(gspread.WorksheetNotFound(name))


def test_auto_expand_decides_on_the_real_size_not_a_remembered_one(monkeypatch, clock):
    """The handle was remembered when the tab had 1000 rows; the grid has since grown to 3000 (append_row grows it
    on the server). Needing row 2500 must not resize anything, and above all must not shrink the grid."""
    ss = _SsOfTabs()
    monkeypatch.setattr(sh, "_get_spreadsheet", lambda: ss)
    old = sh._sheet("T")
    ss.live = _Tab("T", 3000, 20)                  # what the server says now
    sh._auto_expand(old, 2500)
    assert ss.live.resized == [] and old.resized == []
    sh._auto_expand(old, 3500)                     # really too small: grown from the real size, 3000
    assert ss.live.resized == [(4000, None)]


def test_ensure_min_cols_decides_on_the_real_width(monkeypatch, clock):
    ss = _SsOfTabs()
    monkeypatch.setattr(sh, "_get_spreadsheet", lambda: ss)
    old = sh._sheet("T")
    ss.live = _Tab("T", 1000, 30)
    sh._ensure_min_cols(old, 25)
    assert ss.live.resized == []
