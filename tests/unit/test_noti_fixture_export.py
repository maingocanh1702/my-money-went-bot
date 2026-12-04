"""scripts/export_noti_fixtures.py — Noti Inbox rows in, reviewable fixture files out.

The inbox is the only copy of real notifications and the fixtures are what the
Phase 1 parser is written against, so the exporter must never destroy work
(an `expected` someone filled in) and never write outside its folder.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import export_noti_fixtures as exp  # noqa: E402

# U+202F, written by its name: an invisible character typed into source is too easy to lose in an edit.
NNBSP = "\N{NARROW NO-BREAK SPACE}"
# What a real iPhone Shortcut sends as posted_at: the locale form, U+202F before PM, no time zone.
IOS_POSTED_AT = f"Dec 4, 2026 at 5:26{NNBSP}PM"


def _row(body="+2,000,000 VND", bank="tcb", app="vn.com.techcombank.bb.app", status="captured", **extra):
    row = {
        "received_at": "2026-11-03T14:05:12+07:00", "platform": "android", "bank_hint": bank,
        "app_id": app, "title": "Biến động số dư", "subtitle": "", "body": body,
        "posted_at": "2026-11-03T14:05:09+07:00", "notif_key": "k", "device_id": "dev-1",
        "client_version": "0.1", "status": status, "note": "", "_row": 2,
    }
    row.update(extra)
    return row


# ─── build_export ────────────────────────────────────────────────

def test_only_captured_rows_are_exported_and_they_are_grouped_by_bank():
    rows = [
        _row("a 1,000 VND"), _row("b 2,000 VND", bank="cake", app="com.cake"),
        _row("c", status="dropped_otp"), _row("d", status="parse_failed"), _row("e", status="recorded"),
        _row("f 3,000 VND", status=" CAPTURED "),
    ]
    groups, _ = exp.build_export(rows)
    assert {g: [p["body"] for p in ps] for g, ps in groups.items()} == {
        "tcb": ["a 1,000 VND", "f 3,000 VND"], "cake": ["b 2,000 VND"],
    }


def test_a_row_without_a_bank_hint_is_grouped_by_app_id_then_unknown():
    groups, _ = exp.build_export([
        _row(bank="", app="com.some.Bank"), _row("x", bank="", app=""),
    ])
    assert set(groups) == {"com.some.bank", "unknown"}


def test_a_retry_stored_twice_is_exported_once_but_a_new_notification_is_kept():
    groups, apps = exp.build_export([_row(), _row(), _row("different 5,000 VND")])
    assert len(groups["tcb"]) == 2
    assert apps == {"vn.com.techcombank.bb.app": 2}


def test_apps_are_counted_per_app_id():
    _, apps = exp.build_export([
        _row("1 VND"), _row("2 VND"), _row("3 VND", bank="cake", app="com.cake"), _row("4 VND", app=""),
    ])
    assert apps == {"vn.com.techcombank.bb.app": 2, "com.cake": 1}


def test_exported_payloads_are_anonymised():
    groups, _ = exp.build_export([_row("TK 19031234567888 +2,000,000 VND. SD 5,000,000 VND")])
    payload = groups["tcb"][0]
    assert payload["body"] == "TK **********7888 +2,000,000 VND. SD 9,999,999 VND"
    assert payload["device_id"] == "fixture-device" and payload["notif_key"] == ""


@pytest.mark.parametrize("hostile", [
    "../../etc", "..", ".", "a/../../b", "/abs/path", "x\\..\\y", "tcb\x00", "..hidden", "", "   ",
    "_apps.json", "__x", "._hidden",
])
def test_a_client_chosen_bank_name_cannot_name_a_path(hostile):
    name = exp.safe_dir_name(hostile)
    assert "/" not in name and "\\" not in name and "\x00" not in name
    assert not name.startswith((".", "_")) and len(name) <= 60


def test_group_names_are_lowercase_directory_safe():
    assert exp.group_name({"bank_hint": "TCB"}) == "tcb"
    assert exp.group_name({"bank_hint": "../x", "app_id": "a"}) != "a"   # not silently swapped: it sanitises
    assert exp.group_name({"bank_hint": "..", "app_id": "com.app"}) == "com.app"
    assert exp.group_name({}) == "unknown"


# ─── write_fixtures ──────────────────────────────────────────────

def test_fixtures_are_numbered_and_carry_a_null_expected(tmp_path):
    groups, apps = exp.build_export([_row("a 1,000 VND"), _row("b 2,000 VND")])
    written = exp.write_fixtures(tmp_path, groups, apps)

    assert written == {"tcb": 2}
    assert sorted(p.name for p in (tmp_path / "tcb").iterdir()) == ["001.json", "002.json"]
    first = json.loads((tmp_path / "tcb" / "001.json").read_text(encoding="utf-8"))
    assert first["expected"] is None
    assert first["payload"]["body"] == "a 1,000 VND" and first["payload"]["bank_hint"] == "tcb"
    assert json.loads((tmp_path / "_apps.json").read_text(encoding="utf-8")) == {
        "vn.com.techcombank.bb.app": 2,
    }


def test_the_files_are_written_as_readable_utf8_json(tmp_path):
    groups, apps = exp.build_export([_row("Thanh toán cà phê -45.000đ")])
    exp.write_fixtures(tmp_path, groups, apps)
    text = (tmp_path / "tcb" / "001.json").read_text(encoding="utf-8")
    assert "Thanh toán cà phê" in text           # not \u escaped: the owner has to read it
    assert text.endswith("\n")


def test_running_again_never_rewrites_or_duplicates_an_existing_fixture(tmp_path):
    groups, apps = exp.build_export([_row("a 1,000 VND")])
    exp.write_fixtures(tmp_path, groups, apps)
    path = tmp_path / "tcb" / "001.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    fixture["expected"] = {"amount": 1000, "direction": "in"}      # filled in by hand later
    path.write_text(json.dumps(fixture), encoding="utf-8")
    before = path.read_text(encoding="utf-8")

    groups, apps = exp.build_export([_row("a 1,000 VND"), _row("b 2,000 VND")])
    written = exp.write_fixtures(tmp_path, groups, apps)

    assert written == {"tcb": 1}
    assert path.read_text(encoding="utf-8") == before               # untouched, expected and all
    assert sorted(p.name for p in (tmp_path / "tcb").iterdir()) == ["001.json", "002.json"]
    assert json.loads((tmp_path / "tcb" / "002.json").read_text(encoding="utf-8"))["payload"]["body"] == "b 2,000 VND"


def test_numbering_continues_after_the_highest_existing_file_even_with_gaps(tmp_path):
    folder = tmp_path / "tcb"
    folder.mkdir()
    (folder / "007.json").write_text("not json at all", encoding="utf-8")   # unreadable, keeps its number
    (folder / "notes.md").write_text("ignored", encoding="utf-8")
    groups, apps = exp.build_export([_row("new 9,000 VND")])
    exp.write_fixtures(tmp_path, groups, apps)
    assert (folder / "008.json").exists()


def test_apps_json_accumulates_across_runs_and_never_loses_an_app(tmp_path):
    (tmp_path / "_apps.json").write_text(json.dumps({"com.old.app": 5, "com.cake": 9}), encoding="utf-8")
    exp.write_fixtures(tmp_path, {}, {"com.cake": 2, "vn.new": 3})
    merged = json.loads((tmp_path / "_apps.json").read_text(encoding="utf-8"))
    assert merged == {"com.cake": 11, "com.old.app": 5, "vn.new": 3}        # a run's counts ADD
    assert list(merged) == ["com.cake", "com.old.app", "vn.new"]            # most seen first


def test_the_app_counts_are_the_total_over_several_exports(monkeypatch, tmp_path):
    """20 rows, then 15 more: the file says 35, not the larger of the two runs (each row is exported once)."""
    import sheets as sh

    rows = [_row(f"first {n} VND", received_at=f"2026-11-03T10:00:{n:02d}+07:00") for n in range(20)]
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: rows)
    exp.main(["--out", str(tmp_path)])
    rows += [_row(f"later {n} VND", received_at=f"2026-11-04T10:00:{n:02d}+07:00") for n in range(15)]
    exp.main(["--out", str(tmp_path)])
    exp.main(["--out", str(tmp_path)])                                       # a third run adds nothing
    assert json.loads((tmp_path / "_apps.json").read_text(encoding="utf-8")) == {"vn.com.techcombank.bb.app": 35}
    assert len(list((tmp_path / "tcb").glob("*.json"))) == 35


def test_creating_over_an_existing_fixture_is_an_error_never_an_overwrite(tmp_path, monkeypatch):
    folder = tmp_path / "tcb"
    folder.mkdir()
    (folder / "001.json").write_text('{"payload": {}, "expected": {"amount": 1}}', encoding="utf-8")
    monkeypatch.setattr(exp, "_existing", lambda _folder: (set(), 0))      # numbering logic fooled
    groups, apps = exp.build_export([_row("a 1,000 VND")])
    with pytest.raises(FileExistsError):
        exp.write_fixtures(tmp_path, groups, apps)
    assert (folder / "001.json").read_text(encoding="utf-8") == '{"payload": {}, "expected": {"amount": 1}}'


@pytest.mark.parametrize("junk", ['[1, 2]', '"text"', 'null', 'not json', '{"a": "x", "b": 2.5, "c": true, "d": 3}'])
def test_an_unreadable_apps_json_is_ignored_not_a_crash(tmp_path, junk):
    (tmp_path / "_apps.json").write_text(junk, encoding="utf-8")
    exp.write_fixtures(tmp_path, {}, {"com.cake": 2})
    merged = json.loads((tmp_path / "_apps.json").read_text(encoding="utf-8"))
    assert merged["com.cake"] == 2 and all(isinstance(v, int) and v is not True for v in merged.values())
    assert set(merged) <= {"com.cake", "d"}


def test_a_bank_named_like_the_apps_file_gets_a_folder_that_does_not_collide_with_it(tmp_path):
    groups, apps = exp.build_export([_row("x 1 VND", bank="_apps.json")])
    exp.write_fixtures(tmp_path, groups, apps)
    assert (tmp_path / "_apps.json").is_file()                              # still the apps file
    assert (tmp_path / "apps.json" / "001.json").is_file()


def test_nothing_is_written_for_an_empty_export(tmp_path):
    assert exp.write_fixtures(tmp_path, {}, {}) == {}
    assert list(tmp_path.iterdir()) == []


# ─── main ────────────────────────────────────────────────────────

@pytest.fixture
def inbox(monkeypatch):
    import sheets as sh

    rows = [_row("a 1,000 VND"), _row("b 2,000 VND"), _row("c 3,000 VND", bank="cake", app="com.cake")]
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: rows)
    return rows


def test_dry_run_prints_counts_per_bank_and_writes_nothing(inbox, tmp_path, capsys):
    assert exp.main(["--dry-run", "--out", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert "tcb" in out and "cake" in out and "2 notification(s)" in out
    assert "new fixture file" not in out
    assert "Nothing was committed" in out and "Read every fixture" in out
    assert not (tmp_path / "out").exists()


def test_a_real_run_writes_files_and_reminds_the_owner_to_review(inbox, tmp_path, capsys):
    assert exp.main(["--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2 new fixture file(s)" in out and "Nothing was committed" in out
    assert (tmp_path / "tcb" / "002.json").exists() and (tmp_path / "cake" / "001.json").exists()


def test_a_hostile_bank_hint_is_left_out_and_nothing_is_written_outside(monkeypatch, tmp_path, capsys):
    """Two lines of defence: a row whose bank_hint is not a bank name is not exported at all, and a name
    that does pass is still reduced to a safe folder name (safe_dir_name, tested above)."""
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_row("x 1 VND", bank="../../escape")])
    out = tmp_path / "fixtures"
    exp.main(["--out", str(out)])
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    assert "1 with a bank / app / time field that is not one" in capsys.readouterr().out


def test_a_bank_hint_that_passes_stays_inside_the_output_folder(monkeypatch, tmp_path):
    """A leading dot no longer gets this far (a label must start with a letter); one that does pass is
    still lower-cased into a plain folder name inside the output folder."""
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_row("x 1 VND", bank="Tcb.Main"), _row("y 2 VND", bank="..hidden", received_at="2026-11-04T09:00:00+07:00")])
    out = tmp_path / "fixtures"
    exp.main(["--out", str(out)])
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert written and all(out in p.parents for p in written)
    assert (out / "tcb.main" / "001.json").is_file()
    assert not (out / "hidden").exists()                      # the dotted hint was left out, not renamed


def test_an_empty_inbox_is_not_an_error(monkeypatch, tmp_path, capsys):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [])
    assert exp.main(["--out", str(tmp_path)]) == 0
    assert "No captured notifications" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


# ─── The offline tools need no credentials just to start ─────────

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def test_the_offline_tools_import_without_touching_config_or_sheets():
    """config.py exits when the bot's env is missing, so importing it at the top of a
    script would break --help for anyone without the credentials at hand."""
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "import export_noti_fixtures, noti_timing_report, noti_anonymise\n"
        "assert 'config' not in sys.modules and 'sheets' not in sys.modules, sorted(sys.modules)\n"
    ) % str(SCRIPTS)
    import subprocess
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("script", ["export_noti_fixtures.py", "noti_timing_report.py", "sim_webhook.py"])
def test_help_works_with_an_empty_environment(script):
    import subprocess
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / script), "--help"],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, cwd=str(SCRIPTS.parent),
    )
    assert done.returncode == 0, done.stderr
    assert "usage:" in done.stdout


# ─── The real inbox writer and reader feed the exporter ──────────

def test_rows_written_by_the_inbox_writer_export_as_fixtures(fake_ss, tmp_path):
    import sheets as sh

    base = {"platform": "android", "app_id": "vn.com.techcombank.bb.app", "title": "Biến động số dư",
            "posted_at": "2026-11-03T14:05:09+07:00", "device_id": "dev-1", "client_version": "0.1",
            "received_at": "2026-11-03T14:05:12+07:00", "note": ""}
    sh.append_noti_inbox_row({**base, "bank_hint": "tcb", "body": "TK 19031234567888 +2,000,000 VND", "status": "captured"})
    sh.append_noti_inbox_row({**base, "bank_hint": "tcb", "body": "hong", "status": "parse_failed"})
    sh.append_noti_inbox_row({**base, "bank_hint": "cake", "app_id": "com.cake", "body": "-50.000đ", "status": "captured"})

    rows = sh.read_noti_inbox()
    assert [r["_row"] for r in rows] == [2, 3, 4] and rows[0]["bank_hint"] == "tcb"
    groups, apps = exp.build_export(rows)
    assert {g: [p["body"] for p in ps] for g, ps in groups.items()} == {
        "tcb": ["TK **********7888 +2,000,000 VND"], "cake": ["-50.000đ"],
    }
    assert apps == {"vn.com.techcombank.bb.app": 1, "com.cake": 1}
    exp.write_fixtures(tmp_path, groups, apps)
    assert (tmp_path / "tcb" / "001.json").is_file() and (tmp_path / "cake" / "001.json").is_file()


def test_a_dry_run_against_a_sheet_without_the_inbox_creates_nothing(fake_ss, tmp_path, capsys):
    assert exp.main(["--dry-run", "--out", str(tmp_path / "out")]) == 0
    assert "No captured notifications" in capsys.readouterr().out
    assert fake_ss._sheets == {}                       # --dry-run writes nothing, not even a tab
    assert not (tmp_path / "out").exists()


# ─── OTPs and hand-fixed fixtures ────────────────────────────────

def test_a_row_that_looks_like_an_otp_is_never_exported(monkeypatch, tmp_path, capsys):
    import sheets as sh

    rows = [_row("TK 1903***888 +2,000,000 VND"), _row("Ma OTP cua ban la 482913"),
            _row("Your login code is 5521", bank="cake", app="com.cake")]
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: rows)
    assert exp.main(["--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2 that look like an OTP" in out
    assert [p.name for p in tmp_path.glob("*/*.json")] == ["001.json"]
    assert not (tmp_path / "cake").exists()
    assert "482913" not in "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))


def test_a_hand_fixed_fixture_is_not_brought_back_by_the_next_run(monkeypatch, tmp_path, capsys):
    """An anonymiser miss is fixed by editing the file. The next run must not re-export the original."""
    import sheets as sh

    rows = [_row("Nguyen Van B chuyen 1.000 VND")]
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: rows)
    exp.main(["--out", str(tmp_path)])
    path = tmp_path / "tcb" / "001.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    fixture["payload"]["body"] = "XXXXX chuyen 1.000 VND"              # the owner scrubs the body by hand
    fixture["expected"] = {"amount": 1000}
    path.write_text(json.dumps(fixture), encoding="utf-8")
    before = path.read_text(encoding="utf-8")

    rows.append(_row("a later 2.000 VND", received_at="2026-11-04T09:00:00+07:00"))
    capsys.readouterr()
    exp.main(["--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert "1 already exported" in out and "1 new fixture file(s)" in out
    assert path.read_text(encoding="utf-8") == before                 # untouched
    assert sorted(p.name for p in (tmp_path / "tcb").iterdir()) == ["001.json", "002.json"]
    assert json.loads((tmp_path / "tcb" / "002.json").read_text(encoding="utf-8"))["payload"]["body"] == "a later 2.000 VND"


def test_the_exported_record_depends_on_no_text_at_all(monkeypatch, tmp_path):
    """The file is committed next to the fixtures. A hash of the text would let anyone recover the few
    digits and names the anonymiser masked by hashing candidates: so nothing text-derived may be in it."""
    import sheets as sh

    first = _row("TK 19031234567888 +2,000,000 VND. SD 5,123,456 VND chuyen cho NGUYEN VAN SECRET")
    other = _row("a completely different text -9.999 VND", title="other title", subtitle="other subtitle")
    assert exp.row_fingerprint(first) == exp.row_fingerprint(other)          # same metadata, any text
    assert exp.row_fingerprint(_row("x", received_at="2026-11-04T09:00:00+07:00")) != exp.row_fingerprint(first)
    assert exp.row_fingerprint(_row("x", bank="cake", app="com.cake")) != exp.row_fingerprint(first)

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [first])
    exp.main(["--out", str(tmp_path)])
    record = json.loads((tmp_path / "_exported.json").read_text(encoding="utf-8"))
    assert record == ["2026-11-03T14:05:12+07:00|2026-11-03T14:05:09+07:00|tcb|vn.com.techcombank.bb.app"]
    text = (tmp_path / "_exported.json").read_text(encoding="utf-8")
    assert "SECRET" not in text and "19031234567888" not in text and "123456" not in text


def test_notifications_that_share_a_second_are_all_exported_in_one_run(monkeypatch, tmp_path):
    import sheets as sh

    rows = [_row("-60.000đ cafe sang"), _row("-70.000đ cafe sang"), _row("-80.000đ cafe sang")]   # same second, same app
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: rows)
    exp.main(["--out", str(tmp_path)])
    assert len(list((tmp_path / "tcb").glob("*.json"))) == 3


def test_a_dry_run_records_nothing(monkeypatch, tmp_path):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_row("x 1.000 VND")])
    exp.main(["--dry-run", "--out", str(tmp_path)])
    assert list(tmp_path.iterdir()) == []


def test_a_missing_exported_record_is_an_empty_one_and_records_merge(tmp_path):
    assert exp.load_exported(tmp_path) == set()
    exp.record_exported(tmp_path, ["fp-1"])
    exp.record_exported(tmp_path, ["fp-2"])
    assert exp.load_exported(tmp_path) == {"fp-1", "fp-2"}               # merged, never replaced


def test_non_string_entries_in_a_valid_record_are_ignored(tmp_path):
    (tmp_path / "_exported.json").write_text('[1, null, true, "fp-1", 3]', encoding="utf-8")
    assert exp.load_exported(tmp_path) == {"fp-1"}


@pytest.mark.parametrize("junk", [
    "not json", '{"a": 1}', '"text"', "", "[",
    '<<<<<<< HEAD\n["a"]\n=======\n["b"]\n>>>>>>> feature\n',      # git conflict markers
])
def test_a_corrupt_exported_record_stops_the_run_and_is_never_overwritten(monkeypatch, tmp_path, capsys, junk):
    """Treating it as empty and writing a new one would lose it, and the next run would bring back the unfixed
    original of every fixture the owner hand-fixed."""
    import sheets as sh

    (tmp_path / "_exported.json").write_text(junk, encoding="utf-8")
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_row("x 1.000 VND")])
    with pytest.raises(ValueError):
        exp.load_exported(tmp_path)
    assert exp.main(["--out", str(tmp_path)]) == 1
    assert (tmp_path / "_exported.json").read_text(encoding="utf-8") == junk       # untouched
    assert [p.name for p in tmp_path.iterdir()] == ["_exported.json"]               # nothing exported
    assert "cannot be read" in capsys.readouterr().err


def test_select_rows_keeps_only_new_captured_rows_that_are_not_otps():
    fresh = _row("new 1.000 VND", received_at="2026-11-05T10:00:00+07:00")
    known = _row("old 2.000 VND")
    rows = [fresh, known, _row("Mã OTP 482913"), _row("Mã xác thực 1234"), _row("x", status="parse_failed")]
    kept, skipped = exp.select_rows(rows, {exp.row_fingerprint(known)})
    assert kept == [fresh] and skipped == {"otp": 2, "metadata": 0, "exported": 1}


def test_a_styled_otp_is_not_exported_either():
    """The exporter reuses the server's predicate, so a full-width or split keyword is caught here too."""
    rows = [_row("Ma \uff2f\uff34\uff30 482913"), _row("O\u200bTP 482913", received_at="2026-11-04T09:00:00+07:00")]
    assert exp.select_rows(rows, set()) == ([], {"otp": 2, "metadata": 0, "exported": 0})


@pytest.mark.parametrize("field", ["notif_key", "app_id", "client_version", "subtitle", "bank_hint"])
def test_an_otp_in_any_field_keeps_the_row_out_of_the_fixtures(field):
    """The server screens every stored field; the exporter must apply the same test to the same fields."""
    kept, skipped = exp.select_rows([_row("x 1.000 VND", **{field: "Ma OTP cua ban la 482913"})], set())
    assert kept == [] and skipped == {"otp": 1, "metadata": 0, "exported": 0}


# ─── A mis-mapped macro variable must not reach fixtures, folders or the committed record ───

@pytest.mark.parametrize("change", [
    {"posted_at": "TK 19031234567888 SD 15,234,567 VND"},      # the notification text mapped to posted_at
    {"posted_at": "hôm qua"},
    {"posted_at": "04/12/2026 5:26 PM"},     # day/month order is ambiguous (4 Dec in Vietnam, 12 Apr in the US): refused
    {"posted_at": "Dec 40, 2026 at 5:26 PM"}, {"posted_at": "Dec 4, 2026 at 5:26 PM and some more words"},
    {"bank_hint": "Techcombank: TK 19031234567888"},
    {"bank_hint": "So du 4821 VND"},
    {"app_id": "chuyen cho NGUYEN VAN A"},
    {"app_id": "x" * 101},
    {"bank_hint": "../../etc"},
    {"bank_hint": "19031234567888"}, {"bank_hint": "tk19031234567888"}, {"app_id": "acct.19031234567888.vnd"},
    {"app_id": "ref482913"},            # shaped like a name but carrying digits: the server will not log these either
])
def test_a_row_with_text_in_a_bank_app_or_time_field_is_left_out_and_reported(monkeypatch, tmp_path, capsys, change):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_row("x 1.000 VND", **change), _row("ok 2.000 VND", received_at="2026-11-04T09:00:00+07:00")])
    exp.main(["--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert "1 with a bank / app / time field that is not one" in out
    everything = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json")) + "".join(p.name for p in tmp_path.rglob("*"))
    for leaked in ("19031234567888", "15,234,567", "NGUYEN", "4821", "etc"):
        assert leaked not in everything, leaked
    assert [p.name for p in tmp_path.glob("*/*.json")] == ["001.json"]       # only the well-formed row


@pytest.mark.parametrize("fine", [
    {"posted_at": "2026-11-03T14:05:09+07:00"}, {"posted_at": "2026-11-03 14:05:09"}, {"posted_at": "2026-11-03T07:05:09Z"},
    {"posted_at": ""}, {"bank_hint": ""}, {"bank_hint": "tcb"}, {"bank_hint": "", "app_id": "vn.com.techcombank.bb.app"},
    {"app_id": "com.example." + "a" * 60},                          # a long package name is fine (up to 100)
    {"posted_at": IOS_POSTED_AT},                                   # the iPhone Shortcut's own format
    {"posted_at": "Dec 4, 2026 at 5:26 PM"}, {"posted_at": "Dec 4, 2026, 5:26 PM"}, {"posted_at": "Dec 4, 2026 at 17:26:09"},
    {"posted_at": f"December 4, 2026 at 5:26:09{NNBSP}PM"},
])
def test_ordinary_metadata_is_accepted(fine):
    assert exp.unexpected_metadata(_row("x 1.000 VND", **fine)) is False


# ─── An iPhone Shortcut row: posted_at is the locale form, not ISO 8601 ──────

def test_an_ios_shortcut_row_is_exported_and_its_posted_at_text_is_kept_exactly(monkeypatch, tmp_path, capsys):
    """The exporter used to drop these as "unexpected metadata", so a real iPhone capture produced no fixture."""
    import sheets as sh

    ios_row = _row("Account: ******1111", platform="ios", bank="tcb", app="", title="+ VND 10,000",
                   posted_at=IOS_POSTED_AT)
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [ios_row])
    assert exp.main(["--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "0 with a bank / app / time field that is not one" in out and "1 new fixture file(s)" in out
    fixture = json.loads((tmp_path / "tcb" / "001.json").read_text(encoding="utf-8"))
    assert fixture["payload"]["posted_at"] == IOS_POSTED_AT          # U+202F and all, as the inbox holds it
    assert NNBSP in (tmp_path / "tcb" / "001.json").read_text(encoding="utf-8")
    assert fixture["payload"]["platform"] == "ios"


def test_select_rows_keeps_ios_and_iso_rows_and_still_leaves_out_a_text_in_posted_at():
    iso = _row("a 1.000 VND")
    ios = _row("b 2.000 VND", posted_at=IOS_POSTED_AT, received_at="2026-12-04T17:26:07+07:00")
    text = _row("c 3.000 VND", posted_at="Chuyen khoan 3.000 VND", received_at="2026-12-04T17:27:07+07:00")
    kept, skipped = exp.select_rows([iso, ios, text], set())
    assert kept == [iso, ios] and skipped == {"otp": 0, "metadata": 1, "exported": 0}


def test_an_unreadable_posted_at_is_not_rescued_by_received_at():
    """parse_posted_at falls back to received_at; the exporter must NOT let that hide a text in posted_at."""
    row = _row("x 1.000 VND", posted_at="TK 19031234567888 SD 15,234,567 VND")
    assert row["received_at"] and exp.unexpected_metadata(row) is True


def test_the_fingerprint_of_an_ios_row_still_holds_only_metadata(monkeypatch, tmp_path):
    import sheets as sh

    row = _row("Account: ******1111 Balance: VND 9,999,999", posted_at=IOS_POSTED_AT)
    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [row])
    exp.main(["--out", str(tmp_path)])
    record = json.loads((tmp_path / "_exported.json").read_text(encoding="utf-8"))
    assert record == [f"2026-11-03T14:05:12+07:00|{IOS_POSTED_AT}|tcb|vn.com.techcombank.bb.app"]
