#!/usr/bin/env python3
"""scripts/export_noti_fixtures.py — turn captured Noti Inbox rows into test fixtures.

Run locally with your own credentials (the same .env the bot uses):

  python scripts/export_noti_fixtures.py --dry-run   # counts per bank, writes nothing
  python scripts/export_noti_fixtures.py             # writes tests/fixtures/noti/

Reads the "Noti Inbox" tab, keeps rows with status "captured", groups them by
bank_hint (else app_id), anonymises them (scripts/noti_anonymise.py) and writes

  tests/fixtures/noti/<bank>/<NNN>.json   {"payload": {...}, "expected": null}
  tests/fixtures/noti/_apps.json          {app_id: count}: the package names SEEN, to check by hand. Anyone
                                          holding the token can send any app_id, so it is not a whitelist.

A row whose bank / app / posted_at field is not a bank, an app or a time is left out and reported. posted_at
may be ISO 8601 or the iOS locale form (handlers/parse_utils.parse_posted_at); the fixture keeps the text
exactly as the inbox holds it.

It never commits, and it never overwrites a fixture that exists: a file you (or
a later phase) already filled an `expected` into is left alone, and a
notification already exported is not written twice, even after you hand-edited
its fixture (tests/fixtures/noti/_exported.json remembers which inbox rows were
exported by when they arrived and were posted, and by which bank and app: it
holds no text and nothing derived from text). A row that looks like an OTP is
never exported. READ EVERY FIXTURE before you commit it. The anonymiser is a set
of heuristics, not a guarantee.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

# Repo root on sys.path so `import sheets` works no matter the cwd.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A sibling module: scripts/ is sys.path[0] when this file is run as a script.
from noti_anonymise import PAYLOAD_FIELDS, anonymise_payload
from handlers.noti_payload import looks_like_label, looks_like_otp  # pure module: no config, no credentials
from handlers.parse_utils import parse_posted_at  # pure module too: the server's own reader of posted_at

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "noti"
REMINDER = (
    "Nothing was committed. Read every fixture before you commit it: the anonymiser is a set of "
    "heuristics, so a name, an account or a balance can still slip through (for example a name "
    "in lowercase or with an unlisted family name, a phone number with spaces, a negative "
    "balance). Commit fixtures to the private repository only."
)


def safe_dir_name(value) -> str:
    """A directory name from client-supplied text: [a-z0-9_.-], no leading dot or underscore, <= 60 chars.

    bank_hint is typed into a phone app, so "../../x" must not leave the fixtures
    folder, and "_apps.json" must not become a folder next to the _apps.json file.
    """
    return re.sub(r"[^a-z0-9_.-]", "_", str(value or "").strip().lower()).lstrip("._")[:60]


def group_name(row: dict) -> str:
    return safe_dir_name(row.get("bank_hint")) or safe_dir_name(row.get("app_id")) or "unknown"


def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def row_fingerprint(row: dict) -> str:
    """Identifies an inbox row by metadata alone: when it arrived, when it was posted, which bank and app.

    Recorded in _exported.json, a file that gets COMMITTED next to the fixtures, so nothing in it may
    depend on the notification text. A hash of the text was tried and is a brute-force oracle: the
    committed fixture already gives away everything except the few digits the anonymiser masked, and
    hashing each candidate balance or account prefix against the record recovers them.

    Skipping a row by this, rather than by its anonymised text, is what stops the next run re-exporting
    the original of a fixture you hand-fixed after an anonymiser miss, or the whole inbox again after
    the anonymiser changed. Two notifications that share a second and an app are both exported in the
    run that first sees them; they could only be confused if an export ran between them.
    """
    return "|".join(str(row.get(name) or "") for name in ("received_at", "posted_at", "bank_hint", "app_id"))


def load_exported(out_dir: Path) -> set:
    """Fingerprints of the inbox rows already exported to out_dir.

    A MISSING record is an empty one. A record that exists but cannot be read (git conflict markers after
    committing from two checkouts, a typo from a hand edit, an interrupted write) RAISES: treating it as empty
    and then writing a new one would destroy it, and the next run would export the unfixed original of every
    fixture you hand-fixed.
    """
    try:
        text = (out_dir / "_exported.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    loaded = json.loads(text)
    if not isinstance(loaded, list):
        raise ValueError("it must hold a JSON list of fingerprints")
    return {item for item in loaded if isinstance(item, str)}


def record_exported(out_dir: Path, fingerprints) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    merged = sorted(load_exported(out_dir) | set(fingerprints))
    (out_dir / "_exported.json").write_text(
        json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def unexpected_metadata(row: dict) -> bool:
    """True when bank_hint, app_id or posted_at does not look like one.

    The server stores any text up to 200 characters there, and a macro variable mapped to the wrong key puts
    the notification in it. These fields are copied into fixtures, folder names, _apps.json and the committed
    _exported.json, so such a row is left out and reported instead.

    posted_at is a time when the server's own reader (parse_posted_at) can read it: ISO 8601, or the locale
    form a real iPhone Shortcut sends ("Dec 4, 2026 at 5:26 PM", U+202F before PM, no time zone). The row's
    received_at is NOT passed along: parse_posted_at would fall back to it, and a notification text mapped
    to posted_at by mistake would then look like a time.
    """
    for name in ("bank_hint", "app_id"):
        value = str(row.get(name) or "")
        if value and not looks_like_label(value, max_chars=100):
            return True
    posted = str(row.get("posted_at") or "")
    return bool(posted) and parse_posted_at(posted) is None


def select_rows(rows: list, exported: set) -> tuple[list, dict]:
    """The captured rows still to export, and how many were left out and why.

    An OTP that slipped past the server is never turned into a fixture headed for git, and neither is a
    row whose bank, app or time field holds something that is not a bank, an app or a time.
    """
    keep, skipped = [], {"otp": 0, "metadata": 0, "exported": 0}
    for row in rows:
        if str(row.get("status", "")).strip().lower() != "captured":
            continue
        if looks_like_otp(*(str(row.get(name) or "") for name in PAYLOAD_FIELDS)):
            skipped["otp"] += 1
        elif unexpected_metadata(row):
            skipped["metadata"] += 1
        elif row_fingerprint(row) in exported:
            skipped["exported"] += 1
        else:
            keep.append(row)
    return keep, skipped


def build_export(rows: list) -> tuple[dict, dict]:
    """Inbox rows -> ({group: [anonymised payload]}, {app_id: count}).

    Only status "captured". A payload identical to one already seen is dropped:
    a phone that retried after a timeout stored the same notification twice.
    """
    per_group: dict = {}
    apps: Counter = Counter()
    seen: set = set()
    for row in rows:
        if str(row.get("status", "")).strip().lower() != "captured":
            continue
        payload = anonymise_payload(row)
        key = _canonical(payload)
        if key in seen:
            continue
        seen.add(key)
        per_group.setdefault(group_name(row), []).append(payload)
        if payload["app_id"]:
            apps[payload["app_id"]] += 1
    return per_group, dict(apps)


def _existing(folder: Path) -> tuple[set, int]:
    """(canonical payloads already written, highest NNN used) for one bank folder."""
    payloads, highest = set(), 0
    for path in folder.glob("*.json") if folder.is_dir() else []:
        if not re.fullmatch(r"\d+", path.stem):
            continue
        highest = max(highest, int(path.stem))
        try:
            payloads.add(_canonical(json.loads(path.read_text(encoding="utf-8"))["payload"]))
        except (OSError, ValueError, KeyError, TypeError):
            pass  # a hand-edited file we cannot read still keeps its number
    return payloads, highest


def _load_apps(path: Path) -> dict:
    """{app_id: count} from an existing _apps.json. Anything that is not that is ignored."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {
        key: value for key, value in loaded.items()
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool)
    }


def write_fixtures(out_dir: Path, per_group: dict, apps: dict) -> dict:
    """Write the new fixtures; returns {group: number of files written}."""
    written = {}
    for group, payloads in per_group.items():
        folder = out_dir / group
        known, number = _existing(folder)
        written[group] = 0
        for payload in payloads:
            if _canonical(payload) in known:
                continue
            number += 1
            folder.mkdir(parents=True, exist_ok=True)
            fixture = {"payload": payload, "expected": None}
            # Mode "x": creating over an existing file is an error, never an overwrite.
            with open(folder / f"{number:03d}.json", "x", encoding="utf-8") as handle:
                handle.write(json.dumps(fixture, ensure_ascii=False, indent=2) + "\n")
            written[group] += 1
    if apps:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "_apps.json"
        merged = _load_apps(path)
        # Each inbox row is exported once (_exported.json), so a run's counts ADD to the file's. An app is
        # never dropped: retention trims the inbox, and a counted app can vanish from it.
        merged = {k: merged.get(k, 0) + apps.get(k, 0) for k in {*merged, *apps}}
        ordered = dict(sorted(merged.items(), key=lambda kv: (-kv[1], kv[0])))
        path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return written


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Export captured notifications as anonymised fixtures")
    parser.add_argument("--dry-run", action="store_true", help="print counts per bank, write nothing")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="fixtures folder (default: tests/fixtures/noti)")
    args = parser.parse_args(argv)

    import sheets as sh  # imported late so --help works without credentials

    try:
        exported = load_exported(args.out)
    except (OSError, ValueError) as exc:
        print(
            f"{args.out / '_exported.json'} exists but cannot be read ({exc}). Nothing was exported or "
            "written: fix the file (a git conflict marker?) or delete it, then run again.",
            file=sys.stderr,
        )
        return 1
    rows, skipped = select_rows(sh.read_noti_inbox(), exported)
    per_group, apps = build_export(rows)
    if not per_group and not any(skipped.values()):
        print("No captured notifications in the Noti Inbox tab.")
        return 0
    written = {} if args.dry_run else write_fixtures(args.out, per_group, apps)
    if rows and not args.dry_run:
        record_exported(args.out, [row_fingerprint(row) for row in rows])
    for group in sorted(per_group):
        extra = "" if args.dry_run else f", {written[group]} new fixture file(s)"
        print(f"{group:<24} {len(per_group[group]):>4} notification(s){extra}")
    print(f"left out: {skipped['otp']} that look like an OTP (never exported), "
          f"{skipped['metadata']} with a bank / app / time field that is not one (check the macro's mapping), "
          f"{skipped['exported']} already exported")
    print(REMINDER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
