#!/usr/bin/env python3
"""scripts/noti_reprocess.py — ask the BOT to run Noti Inbox rows through the pipeline again.

The rows are reprocessed INSIDE the bot (POST /trigger/noti-reprocess, handlers/noti_reprocess.py), never here:
the pipeline's write ordering is per process, so a second process on your laptop next to the live bot could put two
writes on one row and lose a transaction. The bot also uses its own settings (INGESTION_START_AT, the age windows),
not your .env. This script only calls the route, so it needs no .env and imports nothing from the bot:

  export BOT_URL=https://<railway-domain>
  read -rs CRON_SECRET && export CRON_SECRET     # the bot's CRON_SECRET; typed, so it stays out of your shell history

  .venv/bin/python scripts/noti_reprocess.py --dry-run     # ALWAYS first: how many rows of each kind, nothing runs
  .venv/bin/python scripts/noti_reprocess.py               # parse_failed, error and cut-off `processing` rows

Which rows. With no flag: status parse_failed or error, and `captured` rows that were cut off mid-run (note
`processing`) and are more than 10 minutes old (a newer one may still be in flight). Two kinds are left alone and
counted, so the dry run shows how many there are:
  * `captured` rows stored in capture mode (note `capture_mode`): --include-capture runs them;
  * Phase 0 samples (`captured`, empty note): real transactions of the capture week that may already exist through
    their email or SePay copy. --include-unmarked runs them: read the dry run first, then do it deliberately.
Never recorded / duplicate / excluded / cancellation / skipped_non_tx / dropped_otp rows. A recovered transaction sends
the usual Telegram / Zalo message; a row already recorded is found by its reference and recorded nothing twice.
--since keeps only rows received at or after it. A real run is refused (HTTP 409, capture_mode) while NOTI_MODE on the
bot is capture; a dry run is always answered.

Pace. The bot waits 20 s after each row that reached the transaction pipeline (about 3 a minute, what the webhook
allows: a recovered transaction costs a dozen Sheets calls out of a shared ~60 a minute) and stops a call after about
2 minutes. This script then calls again, starting strictly after the last row the bot ran (the cursor it answers
with), until none are left (at most 50 calls); every row is visited once per run, however many arrived in the same
second. A row that is still parse_failed is picked up again by a LATER run. --limit caps the rows per call (1..100).
A call can take a few minutes, so --timeout waits 900 s for one by default; if it runs out, the bot may still be
finishing the batch: run --dry-run to see what is left. Output is counts only, never a notification's text. The
secret travels in an Authorization header, never in the URL, and the script never follows a redirect with it.
Exit 0, 1 when the bot answers an error or cannot be reached, 2 for a missing or bad BOT_URL / CRON_SECRET.
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter

ROUTE = "/trigger/noti-reprocess"
MAX_CALLS = 50
DEFAULT_TIMEOUT = 900.0
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
_NAME = re.compile(r"[a-z][a-z_]{0,23}")             # a status or kind name; anything else the bot sends prints as "other"
_ERROR = re.compile(r"[A-Za-z0-9_ ]{1,40}")           # an error field: a class name or a short reason
# What a kind of selected row is, printed beside its count in the dry run.
_KIND_NOTES = {
    "processing": "a run cut off before its status update",
    "capture_mode": "stored in capture mode",
    "unmarked": "Phase 0 samples",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib forwards the Authorization header to wherever a redirect points, even to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def call_route(base_url: str, secret: str, params: dict, timeout: float) -> tuple[int, dict]:
    """POST the route: (HTTP status, the JSON object it answered with, or {}). A network error propagates."""
    request = urllib.request.Request(
        f"{base_url}{ROUTE}?{urllib.parse.urlencode(params)}", data=b"", method="POST",
        headers={"Authorization": f"Bearer {secret}"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, _as_object(response.read())
    except urllib.error.HTTPError as error:
        with error:
            return error.code, _as_object(error.read())


def _as_object(raw: bytes) -> dict:
    try:
        loaded = json.loads(raw)
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _bot_url(raw: str) -> str | None:
    """The bot's address, or None when it is not one safe to send a secret to: https (http only for localhost)."""
    parts = urllib.parse.urlsplit(raw.strip())
    bare = not (parts.username or parts.password or parts.query or parts.fragment)
    secure = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS)
    return raw.strip().rstrip("/") if secure and parts.hostname and bare else None


def _number(body: dict, key: str) -> int:
    value = body.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _counts(body: dict, key: str) -> Counter:
    """{name: n} from one of the bot's count objects (by_status, by_kind), keeping only names that look like one."""
    counts: Counter = Counter()
    found = body.get(key)
    for name, n in (found.items() if isinstance(found, dict) else ()):
        counts[name if isinstance(name, str) and _NAME.fullmatch(name) else "other"] += n if isinstance(n, int) else 0
    return counts


def _cursor(body: dict) -> dict | None:
    """The params that make the next call start strictly after the last row this one ran, or None when the bot
    gave no place to go on from. `since` is left out when that row had no readable time (the bot sent null)."""
    row = body.get("next_after_row")
    if not isinstance(row, int) or isinstance(row, bool) or row < 0:
        return None
    since = body.get("next_since")
    return {"after_row": str(row), **({"since": since} if isinstance(since, str) and since else {})}


def _print_counts(counts: Counter, notes: dict | None = None) -> None:
    for name, n in sorted(counts.items()):
        note = (notes or {}).get(name)
        print(f"  {name:<16}{n:>5}" + (f"   {note}" if note else ""))


def _print_left_alone(first: dict) -> None:
    """What the first answer says it left alone: captured rows stored in capture mode, and Phase 0 samples."""
    capture, unmarked = _number(first, "capture_mode_skipped"), _number(first, "unmarked_skipped")
    if capture or unmarked:
        print("Left alone, not run:")
    if capture:
        print(f"  {capture} captured row(s) stored in capture mode: --include-capture runs them.")
    if unmarked:
        print(f"  {unmarked} captured row(s) with no note (Phase 0 samples): real transactions that may already exist "
              "through their email or SePay copy. --include-unmarked runs them: look at this dry run first, then do "
              "it deliberately.")


def _timed_out(exc: Exception) -> bool:
    """A socket timeout, bare or wrapped by urllib in a URLError."""
    return isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)


def _hint(status: int, error: str | None) -> str:
    """One fixed line of advice for an answer worth explaining; chosen by the status and the error NAME only."""
    if status == 403:
        return "the CRON_SECRET is not the bot's"
    if status == 409 and error == "busy":
        return "a reprocess is already running in the bot: try again in a minute"
    if status == 409 and error == "capture_mode":
        return "NOTI_MODE on the bot is capture; set process first or use --dry-run"
    return ""


def _fail(status: int, body: dict) -> int:
    error = body.get("error")
    name = error if isinstance(error, str) and _ERROR.fullmatch(error) else None
    hint = _hint(status, name)
    print(f"The bot answered HTTP {status}{f' ({name})' if name else ''}{f': {hint}' if hint else ''}. "
          "Nothing more was run.", file=sys.stderr)
    return 1


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Ask the bot to run Noti Inbox rows (parse_failed, error, cut-off processing) through the "
                    "pipeline again. Needs BOT_URL and CRON_SECRET in the environment. Dry run it first.")
    parser.add_argument("--dry-run", action="store_true",
                        help="only count what would run, by kind; nothing runs or is written (always do this first)")
    parser.add_argument("--since", metavar="ISO_DATE_OR_DATETIME",
                        help="only rows received at or after this (Vietnam time when it has no offset)")
    parser.add_argument("--include-capture", action="store_true",
                        help="also run captured rows that were stored in capture mode (skipped by default)")
    parser.add_argument("--include-unmarked", action="store_true",
                        help="also run captured rows with no note: Phase 0 samples, real transactions that may "
                             "already exist through email or SePay (skipped by default; dry run first)")
    parser.add_argument("--limit", type=int, default=20, help="rows per call, 1..100 (default 20; the bot clamps it)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help="seconds to wait for one call (default 900: the bot pauses 20 s after each recovered "
                             "transaction and stops a call after about 2 minutes)")
    return parser.parse_args(argv)


def main(argv=None, *, call=call_route, environ=None) -> int:
    args = _parse_args(argv)
    env = os.environ if environ is None else environ
    secret = env.get("CRON_SECRET", "").strip()
    base_url = _bot_url(env.get("BOT_URL", ""))
    if not secret or base_url is None:
        print("Set BOT_URL (an https address such as https://<railway-domain>) and CRON_SECRET (the bot's cron secret) "
              "in the environment.", file=sys.stderr)
        return 2

    def ask(cursor, dry_run):
        params = {"dry_run": "1" if dry_run else "0", "limit": str(args.limit),
                  "include_capture": "1" if args.include_capture else "0",
                  "include_unmarked": "1" if args.include_unmarked else "0", **cursor}
        try:
            return call(base_url, secret, params, args.timeout)
        except Exception as exc:  # the type only: a message can quote the address or the request
            if _timed_out(exc):
                # The bot goes on with the batch it was given after the client gives up: do not say nothing ran.
                print(f"No answer within {args.timeout:g} s: the bot may still be finishing the batch. "
                      "Run --dry-run to see what is left.", file=sys.stderr)
            else:
                print(f"Cannot reach the bot ({type(exc).__name__})."
                      + ("" if dry_run else " If a batch had started, run --dry-run to see what is left."),
                      file=sys.stderr)
            return None

    answer = ask({"since": args.since} if args.since else {}, args.dry_run)
    if answer is None:
        return 1
    status, first = answer
    if status != 200:
        return _fail(status, first)
    if args.dry_run:
        print(f"Dry run: {_number(first, 'selected')} row(s) would be reprocessed; nothing was run or written:")
        _print_counts(_counts(first, "by_kind"), _KIND_NOTES)
        _print_left_alone(first)
        return 0

    total, processed, unwritten, calls, body = Counter(), 0, 0, 0, first
    while True:
        calls += 1
        total += _counts(body, "by_status")
        processed += _number(body, "processed")
        unwritten += _number(body, "status_not_written")
        cursor = _cursor(body)
        if not _number(body, "remaining") or not _number(body, "processed") or cursor is None or calls >= MAX_CALLS:
            break
        answer = ask(cursor, False)
        if answer is None:
            return 1
        status, body = answer
        if status != 200:
            return _fail(status, body)
    print(f"Reprocessed {processed} of {_number(first, 'selected')} row(s) in {calls} call(s); "
          "the status each ended with:")
    _print_counts(total)
    _print_left_alone(first)
    if unwritten:
        print(f"The status was not written for {unwritten} row(s): they keep their old status and the next run "
              "picks them up again, which is safe.")
    if _number(body, "remaining"):
        print(f"{_number(body, 'remaining')} row(s) are still waiting (the call limit, or the bot gave no place to "
              "continue from): run the script again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
