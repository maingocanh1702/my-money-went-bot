"""scripts/noti_mask_inbox.py — mask the account numbers rows stored before Phase 1 still hold.

It rewrites cells of the live bot's sheet, so what is pinned here is what keeps that safe: a dry run by default
that writes nothing, only the changed cells of columns E:G, written RAW, only after the row is re-read and still
holds what was read (a retention delete shifts rows), a second run that finds nothing, and output that is counts
and never the number it just masked.
"""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import noti_mask_inbox as mi  # noqa: E402

ACCOUNT = "19031234567888"
MASKED_ACCOUNT = "**********7888"      # the same length, the last four digits kept


def _row(n=2, title="+ VND 10,000", subtitle="", body="x", **extra):
    row = {"received_at": "2026-12-04T17:26:07+07:00", "platform": "ios", "bank_hint": "tcb", "app_id": "",
           "title": title, "subtitle": subtitle, "body": body, "posted_at": "Dec 4, 2026 at 5:26 PM",
           "notif_key": "", "device_id": "iphone-1", "client_version": "ios-shortcut-1", "status": "recorded",
           "note": "", "_row": n}
    row.update(extra)
    return row


# ─── what would change ───────────────────────────────────────────

def test_plan_lists_only_the_rows_and_columns_that_change():
    rows = [
        _row(2, body=f"Account: {ACCOUNT}\nBalance: VND 9,999,999"),
        _row(3),                                                        # nothing to mask
        _row(4, title=f"TK {ACCOUNT}", subtitle=f"so {ACCOUNT}", body="memo"),
        _row(5, body=f"{ACCOUNT} va {ACCOUNT}"),
    ]
    assert mi.plan_masking(rows) == [
        (2, {"body": f"Account: {MASKED_ACCOUNT}\nBalance: VND 9,999,999"}),
        (4, {"title": f"TK {MASKED_ACCOUNT}", "subtitle": f"so {MASKED_ACCOUNT}"}),
        (5, {"body": f"{MASKED_ACCOUNT} va {MASKED_ACCOUNT}"}),
    ]


@pytest.mark.parametrize("text, masked", [
    ("1234567", "1234567"),                      # 7 digits: not a run of 8
    ("12345678", "****5678"),                    # 8 digits: masked, last 4 kept
    ("ref 123456789012", "ref ********9012"),
    ("1903 1234 5678", "**** **** 5678"),        # FT-034: groups joined by a space are one number, masked too
    ("+ VND 10,000,000", "+ VND 10,000,000"),    # an amount with separators is never a run
    ("so du 10000000 VND", "so du ****0000 VND"),   # a separator-less amount of 8+ digits IS masked: the literal rule
    ("****1111", "****1111"), ("******1111", "******1111"),
    ("", ""),
])
def test_what_counts_as_a_run_to_mask(text, masked):
    assert mi.plan_masking([_row(2, body=text)]) == ([] if text == masked else [(2, {"body": masked})])


def test_empty_and_missing_cells_are_not_changes():
    assert mi.plan_masking([_row(2, title=None, subtitle="", body="")]) == []


def test_only_the_columns_the_server_does_not_mask_are_never_planned():
    """CHANGED: notif_key, device_id, client_version, app_id, bank_hint and posted_at ARE masked now (decision 27: every
    stored field but platform), so a Phase 0 row whose macro put an account number there is no longer left in the clear."""
    row = _row(2, platform=ACCOUNT, status=ACCOUNT, note=ACCOUNT, received_at=ACCOUNT)
    assert mi.plan_masking([row]) == []          # an enum, the status and note, the arrival time: never the notification


@pytest.mark.parametrize("column", mi.TEXT_COLUMNS)
def test_a_long_digit_run_is_planned_and_masked_in_each_of_the_nine_columns(column):
    row = _row(2, **{column: f"x {ACCOUNT} y"})
    assert mi.plan_masking([row]) == [(2, {column: f"x {MASKED_ACCOUNT} y"})]


def test_the_nine_columns_are_c_to_k_and_the_same_rule_as_the_server_applies():
    assert mi.TEXT_COLUMNS == ("bank_hint", "app_id", "title", "subtitle", "body", "posted_at", "notif_key", "device_id",
                               "client_version")
    row = _row(2, bank_hint=f"b{ACCOUNT}", app_id=ACCOUNT, posted_at=f"2026-12-04T17:26:07.{ACCOUNT}+07:00",
               notif_key=ACCOUNT, device_id=f"dev-{ACCOUNT}", client_version=ACCOUNT)
    ((_, changes),) = mi.plan_masking([row])
    assert set(changes) == {"bank_hint", "app_id", "posted_at", "notif_key", "device_id", "client_version"}
    assert all(ACCOUNT not in text and "7888" in text for text in changes.values())
    assert changes["posted_at"] == f"2026-12-04T17:26:07.{MASKED_ACCOUNT}+07:00"       # the same cut the server makes


def test_planning_twice_over_the_masked_result_finds_nothing():
    rows = [_row(2, body=f"Account: {ACCOUNT}"), _row(3, title=f"x {ACCOUNT} y", subtitle=f"{ACCOUNT}")]
    for number, changes in mi.plan_masking(rows):
        rows[number - 2].update(changes)
    assert mi.plan_masking(rows) == []


def test_summarise_counts_rows_cells_and_cells_per_column():
    plan = mi.plan_masking([_row(2, body=f"{ACCOUNT}"), _row(3, title=f"{ACCOUNT}", body=f"{ACCOUNT}"), _row(4)])
    assert mi.summarise(plan) == (2, 3, {"title": 1, "body": 2})


def test_summarise_counts_every_column_it_finds():
    plan = mi.plan_masking([_row(2, bank_hint=ACCOUNT, device_id=ACCOUNT), _row(3, posted_at=ACCOUNT, device_id=ACCOUNT)])
    assert mi.summarise(plan) == (2, 4, {"bank_hint": 1, "device_id": 2, "posted_at": 1})


# ─── over a (fake) sheet ─────────────────────────────────────────

def _store(sh, body, title="+ VND 10,000", subtitle="", received_at="2026-12-04T17:26:07+07:00", status="recorded", **extra):
    values = {"received_at": received_at, "platform": "ios", "bank_hint": "tcb", "app_id": "", "title": title,
              "subtitle": subtitle, "body": body, "posted_at": "Dec 4, 2026 at 5:26 PM", "notif_key": "7",
              "device_id": "iphone-1", "client_version": "ios-shortcut-1", "status": status, "note": "x"}
    values.update(extra)
    return sh.append_noti_inbox_row(values)


@pytest.fixture
def inbox(fake_ss, monkeypatch):
    """A Noti Inbox with two rows holding a full account number and two that do not."""
    import sheets as sh

    monkeypatch.setattr(mi, "PAUSE_SEC", 0.0)
    _store(sh, f"Account: {ACCOUNT}\nBalance: VND 9,999,999\nSECRET MEMO", received_at="2026-12-04T17:26:07+07:00")
    _store(sh, "Account: ******1111\nBalance: VND 9,999,999", received_at="2026-12-04T17:27:07+07:00")
    _store(sh, "memo", title=f"TK {ACCOUNT}", subtitle=f"so {ACCOUNT}", received_at="2026-12-04T17:28:07+07:00")
    _store(sh, "-50.000d", received_at="2026-12-04T17:29:07+07:00")
    return fake_ss.worksheet("Noti Inbox")


def test_a_dry_run_is_the_default_it_counts_and_writes_nothing(inbox, capsys):
    before, writes = [list(r) for r in inbox._rows], len(inbox.update_calls)
    appends = list(inbox.value_input_options)

    assert mi.main([]) == 0
    out = capsys.readouterr().out

    assert "DRY RUN" in out and "2 of 4 stored row(s)" in out and "3 cell(s)" in out
    assert "title 1, subtitle 1, body 1" in out and "Run again with --apply" in out
    assert [list(r) for r in inbox._rows] == before
    assert len(inbox.update_calls) == writes and inbox.value_input_options == appends
    assert "SECRET" not in out and ACCOUNT not in out and "7888" not in out


def test_apply_changes_only_the_cells_that_change_in_columns_e_to_g_written_raw(inbox):
    before, writes = [list(r) for r in inbox._rows], len(inbox.update_calls)

    assert mi.main(["--apply"]) == 0

    after = inbox._rows
    assert after[1][6] == f"Account: {MASKED_ACCOUNT}\nBalance: VND 9,999,999\nSECRET MEMO"       # row 2, body
    assert (after[3][4], after[3][5], after[3][6]) == (f"TK {MASKED_ACCOUNT}", f"so {MASKED_ACCOUNT}", "memo")
    changed_cells = [(r, c) for r, row in enumerate(after) for c, cell in enumerate(row) if cell != before[r][c]]
    assert changed_cells == [(1, 6), (3, 4), (3, 5)]                          # three cells, nothing else on any row
    calls = inbox.update_calls[writes:]
    assert [c["range"] for c in calls] == ["G2", "E4", "F4"]                  # a cell each, in E:G
    assert all(c["value_input_option"] == "RAW" for c in calls)


def test_apply_leaves_every_other_column_of_a_changed_row_alone(inbox):
    mi.main(["--apply"])
    row = inbox._rows[1]
    assert row[0] == "2026-12-04T17:26:07+07:00" and row[1:4] == ["ios", "tcb", ""]
    assert row[7:] == ["Dec 4, 2026 at 5:26 PM", "7", "iphone-1", "ios-shortcut-1", "recorded", "x"]


def test_the_second_run_finds_nothing_to_do(inbox, capsys):
    assert mi.main(["--apply"]) == 0
    snapshot, writes = [list(r) for r in inbox._rows], len(inbox.update_calls)
    capsys.readouterr()

    assert mi.main(["--apply"]) == 0
    assert "Nothing to mask" in capsys.readouterr().out
    assert [list(r) for r in inbox._rows] == snapshot and len(inbox.update_calls) == writes


def test_output_is_counts_only_never_the_text_or_the_number(inbox, capsys):
    mi.main([])
    mi.main(["--apply"])
    out = capsys.readouterr().out
    for leaked in ("SECRET", "MEMO", ACCOUNT, "7888", "Account", "VND", "TK "):
        assert leaked not in out, leaked
    assert "Masked 2 row(s); skipped 0" in out


def test_a_missing_tab_is_nothing_to_mask_and_creates_nothing(fake_ss, capsys):
    assert mi.main(["--apply"]) == 0
    assert "Nothing to mask" in capsys.readouterr().out
    assert fake_ss._sheets == {}


# ─── the re-read check ───────────────────────────────────────────

def _read_and_plan():
    import sheets as sh

    rows = sh.read_noti_inbox()
    return rows, mi.plan_masking(rows)


def test_rows_that_moved_since_they_were_read_are_skipped_and_nothing_lands_on_the_wrong_row(inbox):
    """Retention deletes the oldest row after the read: every row below it moves up one."""
    rows, plan = _read_and_plan()
    assert [n for n, _ in plan] == [2, 4]
    inbox.delete_rows(2)                       # what was row 2 is gone; row 4 is now row 3, row 3 is now row 2
    before = [list(r) for r in inbox._rows]

    masked, skipped = mi.apply_masking(inbox, plan, rows)

    assert (masked, skipped) == (0, 2)
    assert [list(r) for r in inbox._rows] == before                   # not one cell written
    assert len(inbox._rows) == 4


def test_a_row_rewritten_since_it_was_read_is_skipped_but_the_others_are_masked(inbox):
    rows, plan = _read_and_plan()
    inbox.update("G2", [["the bot rewrote this row"]], value_input_option="RAW")      # row 2 no longer as read

    masked, skipped = mi.apply_masking(inbox, plan, rows)

    assert (masked, skipped) == (1, 1)
    assert inbox._rows[1][6] == "the bot rewrote this row"             # left as it is
    assert inbox._rows[3][4] == f"TK {MASKED_ACCOUNT}"                 # the other row was masked


def test_the_arrival_time_is_part_of_the_check(inbox):
    rows, plan = _read_and_plan()
    inbox.update("A2", [["2026-12-04T17:26:08+07:00"]], value_input_option="RAW")      # same texts, another arrival time

    assert mi.apply_masking(inbox, plan, rows) == (1, 1)
    assert ACCOUNT in inbox._rows[1][6]


@pytest.mark.parametrize("column, letter", [("title", "E"), ("subtitle", "F"), ("body", "G")])
def test_each_of_the_three_texts_is_part_of_the_check(inbox, column, letter):
    rows, plan = _read_and_plan()
    target = [r for r in rows if r["_row"] == 4][0]
    inbox.update(f"{letter}4", [[str(target[column]) + " (edited)"]], value_input_option="RAW")
    assert mi.apply_masking(inbox, [p for p in plan if p[0] == 4], rows) == (0, 1)


_LETTERS = [(column, chr(ord("C") + n)) for n, column in enumerate(mi.TEXT_COLUMNS)]


def _store_in(sh, column, text):
    """A stored row with `text` in the one column; the others hold ordinary values."""
    return _store(sh, text if column == "body" else "memo", **({} if column == "body" else {column: text}))


@pytest.mark.parametrize("column, letter", _LETTERS)
def test_apply_masks_a_number_in_each_column_and_changes_only_that_cell_written_raw(fake_ss, monkeypatch, column, letter):
    import sheets as sh

    monkeypatch.setattr(mi, "PAUSE_SEC", 0.0)
    _store_in(sh, column, f"id {ACCOUNT}")
    ws = fake_ss.worksheet("Noti Inbox")
    before, writes = [list(r) for r in ws._rows], len(ws.update_calls)

    assert mi.main(["--apply"]) == 0

    index = ord(letter) - ord("A")
    assert ws._rows[1][index] == f"id {MASKED_ACCOUNT}"
    assert [(r, c) for r, row in enumerate(ws._rows) for c, cell in enumerate(row) if cell != before[r][c]] == [(1, index)]
    (call,) = ws.update_calls[writes:]
    assert call["range"] == f"{letter}2" and call["value_input_option"] == "RAW"


@pytest.mark.parametrize("column, letter", _LETTERS)
def test_a_second_apply_finds_nothing_in_any_column(fake_ss, monkeypatch, capsys, column, letter):
    import sheets as sh

    monkeypatch.setattr(mi, "PAUSE_SEC", 0.0)
    _store_in(sh, column, f"id {ACCOUNT}")
    assert mi.main(["--apply"]) == 0
    ws = fake_ss.worksheet("Noti Inbox")
    snapshot, writes = [list(r) for r in ws._rows], len(ws.update_calls)
    capsys.readouterr()
    assert mi.main(["--apply"]) == 0
    assert "Nothing to mask" in capsys.readouterr().out
    assert [list(r) for r in ws._rows] == snapshot and len(ws.update_calls) == writes


@pytest.mark.parametrize("column, letter", _LETTERS)
def test_a_row_edited_in_any_column_since_it_was_read_is_skipped(fake_ss, monkeypatch, column, letter):
    import sheets as sh

    monkeypatch.setattr(mi, "PAUSE_SEC", 0.0)
    _store_in(sh, column, f"id {ACCOUNT}")
    ws = fake_ss.worksheet("Noti Inbox")
    rows, plan = _read_and_plan()
    other = "J" if letter != "J" else "C"                     # a column that holds nothing to mask
    ws.update(f"{other}2", [["the bot rewrote this cell"]], value_input_option="RAW")

    assert mi.apply_masking(ws, plan, rows) == (0, 1)
    assert ACCOUNT in ws._rows[1][ord(letter) - ord("A")]


def test_a_changed_platform_makes_a_row_skipped_too(inbox):
    rows, plan = _read_and_plan()
    inbox.update("B2", [["android"]], value_input_option="RAW")
    assert mi.apply_masking(inbox, plan, rows) == (1, 1)               # the row whose platform changed is skipped


def test_the_dry_run_names_only_the_columns_that_would_change(fake_ss, monkeypatch, capsys):
    import sheets as sh

    _store(sh, "memo", bank_hint=f"x{ACCOUNT}", device_id=ACCOUNT, notif_key=ACCOUNT)
    assert mi.main([]) == 0
    out = capsys.readouterr().out
    assert "bank_hint 1, notif_key 1, device_id 1" in out and "title" not in out and "body" not in out
    assert ACCOUNT not in out and "7888" not in out


def test_a_notification_carrying_a_formula_prefix_is_written_as_text(fake_ss, monkeypatch):
    import sheets as sh

    monkeypatch.setattr(mi, "PAUSE_SEC", 0.0)
    _store(sh, f"=HYPERLINK(\"x\") {ACCOUNT}")
    mi.main(["--apply"])
    ws = fake_ss.worksheet("Noti Inbox")
    assert ws._rows[1][6] == f"=HYPERLINK(\"x\") {MASKED_ACCOUNT}"
    assert ws.update_calls[-1]["value_input_option"] == "RAW"          # RAW: Sheets keeps it as text, not a formula


def test_a_sheets_error_stops_the_run_with_the_type_only_and_a_rerun_finishes(inbox, monkeypatch, capsys):
    real_update, calls = inbox.update, []

    def flaky(range_str, values, **kwargs):
        calls.append(range_str)
        if len(calls) == 2:
            raise RuntimeError(f"quota exceeded while writing {ACCOUNT}")
        return real_update(range_str, values, **kwargs)

    monkeypatch.setattr(inbox, "update", flaky)
    assert mi.main(["--apply"]) == 1
    err = capsys.readouterr().err
    assert "RuntimeError" in err and ACCOUNT not in err and "run the tool again" in err
    assert inbox._rows[1][6].count(MASKED_ACCOUNT) == 1                # the first row is done

    monkeypatch.setattr(inbox, "update", real_update)
    assert mi.main(["--apply"]) == 0
    assert all(ACCOUNT not in cell for row in inbox._rows for cell in row)


def test_main_cannot_read_the_sheet_is_a_non_zero_exit_that_prints_only_the_error_type(monkeypatch, capsys):
    import sheets as sh

    def unreadable():
        raise RuntimeError(f"quota exceeded for {ACCOUNT}")

    monkeypatch.setattr(sh, "read_noti_inbox", unreadable)
    assert mi.main(["--apply"]) == 1
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err and ACCOUNT not in captured.err + captured.out


def test_the_pause_goes_between_rows_only(monkeypatch):
    slept = []
    monkeypatch.setattr(mi.time, "sleep", slept.append)

    class Ws:
        def row_values(self, n):
            return []

        def update(self, *a, **k):
            raise AssertionError("nothing matches, so nothing is written")

    rows = [_row(2, body=ACCOUNT), _row(3, body=ACCOUNT), _row(4, body=ACCOUNT)]
    assert mi.apply_masking(Ws(), mi.plan_masking(rows), rows, pause=2.0) == (0, 3)
    assert slept == [2.0, 2.0]


# ─── the offline contract ────────────────────────────────────────

def test_the_column_positions_are_the_inbox_headers():
    import sheets as sh

    header = sh.NOTI_INBOX_HEADER
    assert {name: header.index(name) for name in mi.COLUMN_INDEX} == mi.COLUMN_INDEX
    assert list(mi.COLUMN_INDEX) == ["received_at", "platform", *mi.TEXT_COLUMNS]       # A, B, then C to K in order
    assert [mi.COLUMN_INDEX[name] for name in mi.TEXT_COLUMNS] == list(range(2, 11))


def test_the_script_imports_without_touching_config_or_sheets():
    code = f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import noti_mask_inbox\n" \
           "assert 'config' not in sys.modules and 'sheets' not in sys.modules, sorted(sys.modules)\n"
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_help_works_with_an_empty_environment():
    done = subprocess.run([sys.executable, str(SCRIPTS / "noti_mask_inbox.py"), "--help"], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin"}, cwd=str(SCRIPTS.parent))
    assert done.returncode == 0, done.stderr
    assert "usage:" in done.stdout and "--apply" in done.stdout
