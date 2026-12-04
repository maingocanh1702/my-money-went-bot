#!/usr/bin/env python3
"""scripts/sim_webhook.py — craft fake webhook payloads and POST to the bot.

Use this for smoke-testing every phase of the Account Tracking feature.

Examples
--------
  python scripts/sim_webhook.py sepay --account 1903xxx888 --amount 50000 --type out --desc "highland"
  python scripts/sim_webhook.py sepay --amount 200000 --type in --desc "salary"
  python scripts/sim_webhook.py email-cake --amount 50000 --type out --desc "PAYOO BHX"
  python scripts/sim_webhook.py noti-android --bank tcb --app-id vn.com.techcombank.bb.app --title "Biến động số dư" --body "TK 1903***888 +2,000,000 VND. SD 5,000,000 VND"
  python scripts/sim_webhook.py noti-ios --bank cake --body "+50.000đ ... " --device-id my-iphone
  python scripts/sim_webhook.py noti-ios --fixture tests/fixtures/noti/tcb/001.json
  python scripts/sim_webhook.py replay <ref_code>
  python scripts/sim_webhook.py transfer --from bank_main --to cake_main --amount 1000000

Env:
  BOT_URL  — base URL (default http://localhost:8000)
  EMAIL_SECRET / SEPAY_SECRET — passed through if set
  NOTI_SECRET — sent as "Authorization: Bearer" by noti-android / noti-ios

--fixture sends the "payload" of a fixture file exactly as the file holds it (empty values dropped, the
posted_at text untouched); --bank, --title, --body ... are ignored. The subcommand only names the
platform when the fixture has none.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from urllib import request, error


BOT_URL = os.environ.get("BOT_URL", "http://localhost:8000").rstrip("/")
EMAIL_SECRET = os.environ.get("EMAIL_SECRET", "")
SEPAY_SECRET = os.environ.get("SEPAY_SECRET", "")
NOTI_SECRET = os.environ.get("NOTI_SECRET", "")


def _post(path: str, payload: dict, headers: dict | None = None) -> dict:
    url = BOT_URL + path
    body = json.dumps(payload).encode("utf-8")
    req = request.Request(
        url, data=body, headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=10) as resp:
            text = resp.read().decode("utf-8", errors="replace")
            return {"status": resp.status, "body": text}
    except error.HTTPError as e:
        return {"status": e.code, "body": e.read().decode("utf-8", errors="replace")}
    except Exception as e:
        return {"status": -1, "body": str(e)}


def _ref(amount: float, desc: str, dt: str, source: str = "") -> str:
    seed = f"{source}|{amount}|{desc}|{dt}"
    return "SIM_" + hashlib.md5(seed.encode()).hexdigest()[:12]


def cmd_sepay(args) -> dict:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    direction = args.type.lower()  # "in" or "out"
    payload = {
        "transferType": direction,
        "transferAmount": args.amount,
        "description": args.desc or f"sim {direction} {args.amount}",
        "transactionDate": now,
        "currency": args.currency or "VND",
        "referenceCode": args.ref or _ref(args.amount, args.desc or "", now, "sepay"),
    }
    if args.account:
        payload["accountNumber"] = args.account
    if args.subaccount:
        payload["subAccount"] = args.subaccount
    if args.gateway:
        payload["gateway"] = args.gateway
    if SEPAY_SECRET:
        payload["apikey"] = SEPAY_SECRET
    return _post("/webhook", payload)


def cmd_email_cake(args) -> dict:
    sign = "+" if args.type == "in" else "-"
    body = (
        f"{sign}{int(args.amount):,}đ\n"
        f"Số dư: 500.000đ\n"
        f"Nội dung: {args.desc or 'sim cake tx'}\n"
        f"Lúc: {datetime.now().strftime('%d/%m/%Y %H:%M')}\n"
    )
    return _post(
        "/webhook/email",
        {
            "secret": EMAIL_SECRET,
            "from": "no-reply@cake.vn",
            "subject": "Cake - Bien dong",
            "body": body,
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
    )


def _fixture_payload(path: str) -> dict:
    """The "payload" of a tests/fixtures/noti/<bank>/NNN.json file.

    A fixture holds (anonymised) bank text and this tool's output ends up pasted into chats and PRs, so a
    missing or broken file ends the run with ONE line that names the file and says nothing of what is in
    it: no JSON error text (it can quote the text) and no traceback.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        sys.exit(f"sim_webhook: fixture {path!r} not found")
    except OSError:
        sys.exit(f"sim_webhook: fixture {path!r} cannot be read")
    except (ValueError, RecursionError):  # not JSON, not UTF-8, or nested absurdly deep
        sys.exit(f"sim_webhook: fixture {path!r} is not valid JSON")
    payload = data.get("payload") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        sys.exit(f"sim_webhook: fixture {path!r} has no \"payload\" object")
    return payload


def _noti_command(platform: str, parser: argparse.ArgumentParser):
    """A phone notification as the Android app / iOS Shortcut would send it."""
    def run(args) -> dict:
        if args.fixture is not None:
            payload = _fixture_payload(args.fixture)
        else:
            if args.body is None:  # argparse cannot say "required unless --fixture"
                parser.error("the following arguments are required: --body (or --fixture)")
            payload = {
                "platform": platform,
                "bank_hint": args.bank,
                "app_id": args.app_id,
                "title": args.title,
                "body": args.body,
                "posted_at": args.posted_at or datetime.now().astimezone().isoformat(timespec="seconds"),
                "device_id": args.device_id,
                "client_version": "sim",
            }
        payload = {k: v for k, v in payload.items() if v}
        payload.setdefault("platform", platform)  # a fixture names its own platform; the subcommand fills a gap
        auth = {"Authorization": f"Bearer {NOTI_SECRET}"} if NOTI_SECRET else {}
        return _post("/webhook/notification", payload, auth)
    return run


def cmd_replay(args) -> dict:
    """Replay a previous SePay payload using a known ref_code (idempotency check)."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = {
        "transferType": "out",
        "transferAmount": 50000,
        "description": "replay",
        "transactionDate": now,
        "currency": "VND",
        "referenceCode": args.ref_code,
    }
    if SEPAY_SECRET:
        payload["apikey"] = SEPAY_SECRET
    return _post("/webhook", payload)


def cmd_transfer(args) -> dict:
    print(
        "Note: /transfer is a Telegram command. This sim does not have a Telegram\n"
        "context — run `/transfer <amount> <from> <to>` directly in your bot chat."
    )
    return {"status": 0, "body": "see note above"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Simulate webhook calls to the bot")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--amount", type=float, required=True)
        sp.add_argument("--type", choices=["in", "out"], default="out")
        sp.add_argument("--desc", default="")
        sp.add_argument("--currency", default=None)
        sp.add_argument("--account", default=None)
        sp.add_argument("--ref", default=None)

    sp = sub.add_parser("sepay")
    common(sp)
    sp.add_argument("--subaccount", default=None)
    sp.add_argument("--gateway", default=None)
    sp.set_defaults(func=cmd_sepay)

    sp = sub.add_parser("email-cake")
    common(sp)
    sp.set_defaults(func=cmd_email_cake)

    for name in ("noti-android", "noti-ios"):
        sp = sub.add_parser(name, help="POST a phone notification to /webhook/notification")
        sp.add_argument("--fixture", default=None, metavar="PATH",
                        help="POST the payload of a fixture file (tests/fixtures/noti/<bank>/NNN.json) as it is; "
                             "the options below are then ignored")
        sp.add_argument("--bank", default=None, help="bank_hint, e.g. tcb or cake")
        sp.add_argument("--app-id", default=None, help="Android package name")
        sp.add_argument("--title", default="")
        sp.add_argument("--body", default=None, help="notification text (required unless --fixture)")
        sp.add_argument("--posted-at", default=None, help="ISO 8601 with offset (default: now)")
        sp.add_argument("--device-id", default="sim-device")
        sp.set_defaults(func=_noti_command("android" if name == "noti-android" else "ios", sp))

    sp = sub.add_parser("replay")
    sp.add_argument("ref_code", help="ref_code to replay")
    sp.set_defaults(func=cmd_replay)

    sp = sub.add_parser("transfer")
    sp.add_argument("--from", dest="from_acct", required=True)
    sp.add_argument("--to", dest="to_acct", required=True)
    sp.add_argument("--amount", type=float, required=True)
    sp.set_defaults(func=cmd_transfer)

    return p


def main() -> int:
    args = build_parser().parse_args()
    out = args.func(args)
    print(f"→ POST result: {out}")
    return 0 if out.get("status") in (200, 0) else 1


if __name__ == "__main__":
    sys.exit(main())
