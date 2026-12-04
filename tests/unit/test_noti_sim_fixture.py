"""scripts/sim_webhook.py --fixture: a fixture file is POSTed exactly as it is.

noti-android / noti-ios --fixture <path> sends the "payload" of a tests/fixtures/noti/<bank>/NNN.json
file to /webhook/notification. Nothing touches the network: the module's _post is replaced, the way
tests/unit/test_noti_capture.py does it.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sim_webhook.py"
NO_ENV = {"PATH": "/usr/bin:/bin"}   # the tool must start with none of the bot's credentials around
POSTED_AT = "Dec 4, 2026 at 5:26\u202fPM"   # what iOS sends: U+202F (narrow no-break space) before PM


def _load_sim():
    spec = importlib.util.spec_from_file_location("sim_webhook_fixture_test", SCRIPT)
    sim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sim)
    return sim


def _run(monkeypatch, argv, secret="s3cret"):
    """Parse argv like the command line would and run it; return what _post was asked to send."""
    sim = _load_sim()
    sent = {}
    monkeypatch.setattr(sim, "NOTI_SECRET", secret)
    monkeypatch.setattr(sim, "_post", lambda path, payload, headers=None: sent.update(
        path=path, payload=payload, headers=headers) or {"status": 200, "body": ""})
    args = sim.build_parser().parse_args(argv)
    assert args.func(args)["status"] == 200
    return sent


def _fixture(tmp_path, payload, expected=None):
    path = tmp_path / "001.json"
    path.write_text(json.dumps({"payload": payload, "expected": expected}, ensure_ascii=False), encoding="utf-8")
    return str(path)


PAYLOAD = {
    "platform": "ios", "bank_hint": "tcb", "app_id": "", "title": "+ VND 10,000", "subtitle": "",
    "body": "Account: ******1111\nBalance: VND 9,999,999\nNGUYEN VAN A chuyen tien",
    "posted_at": POSTED_AT, "notif_key": "", "device_id": "fixture-device", "client_version": "ios-shortcut-1",
}


@pytest.mark.parametrize("command", ["noti-android", "noti-ios"])
def test_the_payload_is_posted_as_the_fixture_holds_it(tmp_path, monkeypatch, command):
    sent = _run(monkeypatch, [command, "--fixture", _fixture(tmp_path, PAYLOAD, expected={"amount": 10000})])
    assert sent["path"] == "/webhook/notification"
    # empty values are dropped (as without --fixture), `expected` is test data and never leaves the machine
    assert sent["payload"] == {k: v for k, v in PAYLOAD.items() if v}
    assert "expected" not in sent["payload"]
    # the time text is not parsed, trimmed or normalised on the way: U+202F reaches the server intact
    assert sent["payload"]["posted_at"] == POSTED_AT and "\u202f" in sent["payload"]["posted_at"]
    assert json.loads(json.dumps(sent["payload"]))["posted_at"] == POSTED_AT


@pytest.mark.parametrize("command, fixture_platform, expected", [
    ("noti-android", "ios", "ios"),          # the fixture says which phone it came from: the subcommand does not override it
    ("noti-ios", "android", "android"),
    ("noti-android", None, "android"),       # no platform in the fixture: the subcommand supplies it
    ("noti-ios", None, "ios"),
    ("noti-android", "", "android"),         # an empty one is no platform either
])
def test_the_subcommand_only_names_a_missing_platform(tmp_path, monkeypatch, command, fixture_platform, expected):
    payload = {k: v for k, v in PAYLOAD.items() if k != "platform"}
    if fixture_platform is not None:
        payload["platform"] = fixture_platform
    sent = _run(monkeypatch, [command, "--fixture", _fixture(tmp_path, payload)])
    assert sent["payload"]["platform"] == expected


def test_the_other_options_are_ignored_with_a_fixture(tmp_path, monkeypatch):
    sent = _run(monkeypatch, [
        "noti-android", "--fixture", _fixture(tmp_path, PAYLOAD), "--bank", "cake", "--app-id", "com.cake",
        "--title", "other title", "--body", "other body", "--posted-at", "2030-01-01T00:00:00+07:00",
        "--device-id", "other-device",
    ])
    assert sent["payload"] == {k: v for k, v in PAYLOAD.items() if v}
    assert sent["payload"]["client_version"] == "ios-shortcut-1"   # not the "sim" the flags path stamps


def test_body_is_required_without_a_fixture_and_not_with_one(tmp_path, monkeypatch, capsys):
    sim = _load_sim()
    monkeypatch.setattr(sim, "_post", lambda *a, **k: pytest.fail("nothing may be posted without a body"))
    args = sim.build_parser().parse_args(["noti-android"])
    with pytest.raises(SystemExit) as exit_info:
        args.func(args)
    assert exit_info.value.code == 2 and "--body" in capsys.readouterr().err
    # with --fixture the parser accepts the command line as it is
    assert sim.build_parser().parse_args(["noti-ios", "--fixture", _fixture(tmp_path, PAYLOAD)]).body is None


def test_the_flags_path_is_unchanged(monkeypatch):
    sent = _run(monkeypatch, ["noti-ios", "--bank", "tcb", "--title", "t", "--body", "+2,000,000 VND",
                              "--posted-at", "2026-12-04T17:26:00+07:00", "--device-id", "d1"])
    assert sent["payload"] == {
        "platform": "ios", "bank_hint": "tcb", "title": "t", "body": "+2,000,000 VND",
        "posted_at": "2026-12-04T17:26:00+07:00", "device_id": "d1", "client_version": "sim",
    }


@pytest.mark.parametrize("secret, headers", [("s3cret", {"Authorization": "Bearer s3cret"}), ("", {})])
def test_authentication_is_unchanged_with_a_fixture(tmp_path, monkeypatch, secret, headers):
    sent = _run(monkeypatch, ["noti-ios", "--fixture", _fixture(tmp_path, PAYLOAD)], secret=secret)
    assert sent["headers"] == headers


@pytest.mark.parametrize("fixture", sorted((ROOT / "tests" / "fixtures" / "noti").glob("*/[0-9]*.json")), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_committed_fixture_posts_its_own_payload(monkeypatch, fixture):
    payload = json.loads(fixture.read_text(encoding="utf-8"))["payload"]
    sent = _run(monkeypatch, ["noti-ios", "--fixture", str(fixture)])
    assert sent["payload"] == {k: v for k, v in payload.items() if v}


# ─── A bad fixture file ends the run with one line and none of its content ───

def _bad(tmp_path, name):
    path = tmp_path / "bad.json"
    if name == "missing":
        return tmp_path / "does-not-exist.json"
    if name == "directory":
        return tmp_path
    content = {
        "truncated_json": b'{"payload": {"body": "TOPSECRET-BODY", "title": "TOPSECRET-TITLE"',
        "not_utf8": b'\xff\xfe{"payload": {"body": "TOPSECRET-BODY"}}',
        "json_list": b'["TOPSECRET-BODY"]',
        "no_payload": b'{"expected": "TOPSECRET-BODY"}',
        "payload_is_text": b'{"payload": "TOPSECRET-BODY"}',
        "nested_too_deep": b"[" * 200000 + b'"TOPSECRET-BODY"',
        "empty_file": b"",
    }[name]
    path.write_bytes(content)
    return path


@pytest.mark.parametrize("name", [
    "missing", "directory", "truncated_json", "not_utf8", "json_list", "no_payload", "payload_is_text",
    "nested_too_deep", "empty_file", "empty_path",
])
@pytest.mark.parametrize("command", ["noti-android", "noti-ios"])
def test_a_missing_or_invalid_fixture_exits_with_one_line_and_none_of_its_content(tmp_path, command, name):
    path = "" if name == "empty_path" else str(_bad(tmp_path, name))   # --fixture "" is a path, not "no fixture"
    done = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), command, "--fixture", path],
        capture_output=True, text=True, env=NO_ENV, cwd=str(ROOT), timeout=60,
    )
    assert done.returncode != 0
    assert done.stdout == ""                                   # nothing was posted, so no "POST result" either
    assert done.stderr.count("\n") == 1 and done.stderr.endswith("\n"), done.stderr   # one line, no traceback
    assert repr(path) in done.stderr                          # it names the file ...
    assert "TOPSECRET" not in done.stderr and "Traceback" not in done.stderr   # ... and says nothing of its content


def test_the_fixture_is_read_as_utf8_whatever_the_locale(tmp_path):
    """The default encoding of open() depends on the machine (Windows, a C locale). The U+202F of an iOS
    time would then come out as other characters, and the posted time would no longer be the fixture's."""
    code = (
        "import json, sys\n"
        "sys.path.insert(0, %r)\n"
        "import sim_webhook as sim\n"
        "sent = {}\n"
        "sim._post = lambda path, payload, headers=None: sent.update(payload=payload) or {'status': 200, 'body': ''}\n"
        "args = sim.build_parser().parse_args(['noti-ios', '--fixture', %r])\n"
        "args.func(args)\n"
        "print(json.dumps(sent['payload']))\n"    # ensure_ascii: printable whatever the stdout encoding
    ) % (str(ROOT / "scripts"), _fixture(tmp_path, PAYLOAD))
    # -X utf8=0 switches Python's UTF-8 default off, and the C locale then makes open() read ASCII
    done = subprocess.run([sys.executable, "-I", "-X", "utf8=0", "-c", code], capture_output=True, text=True,
                          env={**NO_ENV, "LC_ALL": "C"}, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {k: v for k, v in PAYLOAD.items() if v}


# ─── The tool still starts without the bot's credentials ───

@pytest.mark.parametrize("command", [[], ["noti-android"], ["noti-ios"]])
def test_help_works_with_an_empty_environment_and_lists_the_option(command):
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *command, "--help"],
        capture_output=True, text=True, env=NO_ENV, cwd=str(ROOT),
    )
    assert done.returncode == 0, done.stderr
    assert "usage:" in done.stdout
    assert command == [] or "--fixture" in done.stdout


def test_importing_the_tool_does_not_touch_config_or_sheets():
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "import sim_webhook\n"
        "assert 'config' not in sys.modules and 'sheets' not in sys.modules, sorted(sys.modules)\n"
    ) % str(ROOT / "scripts")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env=NO_ENV)
    assert done.returncode == 0, done.stderr
