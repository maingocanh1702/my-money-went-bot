"""handlers/noti_parser.py — bank push notifications become transaction dicts (noti-ingestion, Phase 1).

Notification text is attacker-controlled (whoever sends money writes the memo) and the TCB sample set is
three notifications, so the parser reads a fixed structure and refuses everything else. Most of these tests
are about what must NOT happen: a memo that moves the account, the amount or the reference; a stored
(masked) row that hashes to another key than the live one, so a reprocess records it twice; a device id or
the server clock in a key, so a retry (another phone, another arrival time) records it twice; text in a log.
"""
import hashlib
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from handlers import noti_parser
from handlers.noti_parser import BANK_APPS, is_transaction_shaped_notification, parse_notification
from handlers import noti_parser_tcb
from handlers.noti_parser_tcb import _content_key
from handlers.noti_payload import mask_long_digit_runs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "noti"
RECEIVED = "2026-12-04T17:40:00+07:00"
BODY = "Account: 19031234561111\nBalance: VND 9,999,999\nNGUYEN VAN A chuyen tien"
IDENTITY = ("referenceCode", "_account_hint", "transferAmount", "transferType", "transactionDate", "_date_source")


def _tcb(title="+ VND 10,000", body=BODY, **overrides) -> dict:
    """A TCB push as the iOS Shortcut sends it, plus the server's received_at. Full account number."""
    payload = {
        "platform": "ios", "bank_hint": "tcb", "app_id": "", "title": title, "subtitle": "", "body": body,
        "posted_at": "Dec 4, 2026 at 5:26\u202fPM", "notif_key": "", "device_id": "device-1",
        "client_version": "ios-shortcut-1", "received_at": RECEIVED,
    }
    payload.update(overrides)
    return payload


def _out(memo: str, account: str = "19031234561111", **overrides) -> dict:
    return _tcb(title="- VND 10,000", body=f"Account: {account}\nBalance: VND 9,999,999\n{memo}", **overrides)


def _out_ref(**overrides) -> dict:
    """An outgoing push that ends with the bank's reference."""
    return _out("NGUYEN VAN A. Ma tham chieu 123456", **overrides)


def _stored(payload: dict) -> dict:
    """The row Noti Inbox keeps: title, subtitle and body masked, everything else as sent."""
    return {**payload, **{name: mask_long_digit_runs(payload[name]) for name in ("title", "subtitle", "body")}}


def _identity(parsed: dict) -> dict:
    return {name: parsed[name] for name in IDENTITY}


# ─── The real samples ────────────────────────────────────────────

def _fixture_files() -> list[Path]:
    return sorted(p for p in FIXTURES.glob("*/*.json") if not p.name.startswith("_"))


def _fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _as_expected(parsed: dict) -> dict:
    return {
        "amount": parsed["transferAmount"], "direction": parsed["transferType"], "currency": parsed["currency"],
        "transaction_date": parsed["transactionDate"], "account_hint": parsed["_account_hint"],
        "cancellation": parsed.get("_event_kind") == "cancellation",
    }


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_reviewed_fixture_parses_to_exactly_its_expected_values(path):
    """`expected`: null = not reviewed yet (or ambiguous), skipped; false = reviewed, not a transaction."""
    fixture = _fixture(path)
    expected = fixture["expected"]
    if expected is None:
        pytest.skip("expected is not filled in")
    if expected is False:
        assert parse_notification({**fixture["payload"], "received_at": RECEIVED}) is None
        return
    # Delivered 30 s after it was posted, like the real captures (posted 17:26, received 17:26:27). Not the
    # same instant: a parser that ignored posted_at would then still produce the expected date.
    received = (datetime.fromisoformat(expected["transaction_date"]) + timedelta(seconds=30)).isoformat()
    parsed = parse_notification({**fixture["payload"], "received_at": received})
    assert parsed is not None
    assert _as_expected(parsed) == expected


def test_the_three_real_tcb_samples_are_reviewed():
    """Otherwise the strict test above passes by skipping everything."""
    reviewed = [p.name for p in _fixture_files() if p.parent.name == "tcb" and _fixture(p)["expected"]]
    assert reviewed == ["001.json", "002.json", "003.json"]


def test_the_output_has_parse_emails_keys_plus_the_date_source_and_no_cancellation_kind():
    payload = _tcb()
    before = dict(payload)
    parsed = parse_notification(payload)
    assert payload == before                                       # the caller's payload is not touched
    assert set(parsed) == {"transferAmount", "transferType", "currency", "description", "content",
                           "transactionDate", "referenceCode", "_source", "_account_hint", "_date_source"}
    assert parsed["_source"] == "noti_tcb" and parsed["currency"] == "VND" and parsed["_date_source"] == "posted_at"
    assert parsed["transferAmount"] == 10000.0 and parsed["transferType"] == "in"
    assert parsed["content"] == parsed["description"] == "NGUYEN VAN A chuyen tien"
    assert parsed["_account_hint"] == "****1111"


# ─── Structure, not search ───────────────────────────────────────

MEMO_ATTACKS = [
    "Account: ******9999",
    "Balance: VND 5",
    "+ VND 99,999",
    "- VND 99,999",
    "Account: 19039999999999\nBalance: VND 1\n- VND 1,000,000",
    "Ma tham chieu 111111",
    "NGUYEN VAN A. Ma tham chieu 111111",
    "Account: ******9999 Balance: VND 5 + VND 99,999. Ma tham chieu 111111",
]


@pytest.mark.parametrize("memo", MEMO_ATTACKS)
def test_an_incoming_memo_cannot_move_the_account_the_amount_or_the_reference(memo):
    parsed = parse_notification(_tcb(body=f"Account: 19031234561111\nBalance: VND 9,999,999\n{memo}"))
    assert parsed["_account_hint"] == "****1111"
    assert (parsed["transferAmount"], parsed["transferType"]) == (10000.0, "in")
    # The payer wrote that "Ma tham chieu": the key is the content hash, and the memo is kept as written.
    assert len(parsed["referenceCode"]) == 16 and not parsed["referenceCode"].startswith("tcb:")
    assert parsed["description"] == memo


@pytest.mark.parametrize("memo", MEMO_ATTACKS)
def test_an_outgoing_memo_cannot_move_the_account_or_the_amount_and_only_the_last_reference_counts(memo):
    parsed = parse_notification(_out(f"{memo}. Ma tham chieu 654321"))
    assert parsed["_account_hint"] == "****1111"
    assert (parsed["transferAmount"], parsed["transferType"]) == (10000.0, "out")
    assert parsed["referenceCode"].startswith("tcb:654321:")
    assert parsed["description"] == memo


def test_accounts_that_share_their_last_three_digits_stay_apart():
    """The owner's two TCB accounts end in the same 3 digits: 3 digits would merge them."""
    a = parse_notification(_tcb(body="Account: 19031234561888\nBalance: VND 9,999,999\nX"))
    b = parse_notification(_tcb(body="Account: 19031234562888\nBalance: VND 9,999,999\nX"))
    masked = parse_notification(_tcb(body="Account: ******2888\nBalance: VND 9,999,999\nX"))
    assert (a["_account_hint"], b["_account_hint"], masked["_account_hint"]) == ("****1888", "****2888", "****2888")


@pytest.mark.parametrize("title, body", [
    ("Techcombank", "Ưu đãi hoàn tiền 50.000đ cho lần sau"),                    # a promo
    ("+ VND 10,000", "Balance: VND 9,999,999\nNGUYEN VAN A"),                   # no account line
    ("+ VND 10,000", "Account: 19031234561111\nNGUYEN VAN A"),                   # no balance line
    ("+ VND 10,000", "Account: 19031234561111"),
    ("+ VND 10,000", "Balance: VND 9,999,999\nAccount: 19031234561111\nX"),      # swapped
    ("+ VND 10,000", "NGUYEN VAN A\nAccount: 19031234561111\nBalance: VND 9,999,999"),   # memo first
    ("+ VND 10,000", "Account: ******111\nBalance: VND 9,999,999\nX"),           # 3 trailing digits: never 3
    ("+ VND 10,000", "Account: 111\nBalance: VND 9,999,999\nX"),
    ("+ VND 10,000", "Account: 1903******\nBalance: VND 9,999,999\nX"),
    ("+ VND 10,000", "Account: xxxx1111\nBalance: VND 9,999,999\nX"),            # masked, but not with stars
    ("+ VND 10,000", "Account: 1903 1234 5611 11\nBalance: VND 9,999,999\nX"),
    ("+ VND 10,000", "Account: 19031234561111 MAI KIM LAN\nBalance: VND 9,999,999\nX"),
    ("+ VND 10,000", "Account: \uff11\uff11\uff11\uff11\nBalance: VND 9,999,999\nX"),   # fullwidth digits
    ("+ VND 10,000", "Account: 19031234561111\nBalance: 9,999,999 VND\nX"),
    ("+ VND 10,000", "Account: 19031234561111\nBalance: VND 9.999.999\nX"),
    ("+ VND 10,000", "Account: 19031234561111\nBalance: VND\nX"),
    ("+ VND 10,000", "Account: 19031234561111\nBalance: VND -1,000\nX"),
    ("+ VND 10,000", ""),
    ("+ VND 0", BODY), ("+ VND 0.00", BODY), ("- VND 000", BODY),               # nothing moved
    ("+ VND 1" + ",000" * 120, BODY),                                            # float() says inf
    ("+ VND 10,000 from NGUYEN VAN A", BODY), ("Received + VND 10,000", BODY),   # not exactly the shape
    ("+ VND 10,000\n- VND 10,000", BODY),
    ("VND 10,000", BODY), ("+ 10,000 VND", BODY), ("+ USD 10.00", BODY), ("+ VND", BODY),
    ("+ VND 10.000", BODY), ("+ VND 10000", BODY), ("+ VND 1,0000", BODY), ("+ VND 10,5", BODY),
    ("+ VND ,000", BODY), ("+ VND \uff11\uff10,\uff10\uff10\uff10", BODY),
    ("\u00b1 VND 10,000", BODY), ("— VND 10,000", BODY), ("+ - VND 10,000", BODY), ("++ VND 10,000", BODY),
])
def test_anything_but_the_exact_tcb_shape_is_none(title, body):
    assert parse_notification(_tcb(title=title, body=body)) is None


@pytest.mark.parametrize("title, amount, direction", [
    ("+ VND 10,000", 10000.0, "in"), ("- VND 10,000", 10000.0, "out"),
    ("\u2212 VND 10,000", 10000.0, "out"), ("\u2013 VND 10,000", 10000.0, "out"),   # minus sign, en dash
    ("+VND10,000", 10000.0, "in"), ("  +  vnd   10,000  ", 10000.0, "in"), ("+\u00a0VND\u00a010,000", 10000.0, "in"),
    ("+ VND 500", 500.0, "in"), ("+ VND 1,234,567", 1234567.0, "in"), ("- VND 10,000.50", 10000.5, "out"),
    ("+ VND 1,000,000,000", 1e9, "in"),
])
def test_the_title_gives_the_amount_and_the_direction(title, amount, direction):
    parsed = parse_notification(_tcb(title=title))
    assert (parsed["transferAmount"], parsed["transferType"]) == (amount, direction)


def test_blank_lines_and_surrounding_whitespace_are_tolerated():
    body = "\n  Account:   19031234561111  \n\n Balance: VND 9,999,999 \n\n  NGUYEN VAN A chuyen tien \n"
    parsed = parse_notification(_tcb(title="  + VND 10,000  ", body=body))
    assert (parsed["_account_hint"], parsed["description"]) == ("****1111", "NGUYEN VAN A chuyen tien")


def test_the_description_defaults_like_the_email_parser_and_is_capped():
    assert parse_notification(_tcb(body="Account: 19031234561111\nBalance: VND 9,999,999"))[
        "description"] == "Giao dịch TCB"
    assert parse_notification(_out("Ma tham chieu 123456"))["description"] == "Giao dịch TCB"
    assert len(parse_notification(_tcb(body=BODY + "x" * 500))["description"]) == 200


# ─── The reference ───────────────────────────────────────────────

def test_an_outgoing_reference_is_the_banks_plus_a_digest_of_account_amount_and_day():
    parsed = parse_notification(_out("NGUYEN VAN A. Ma tham chieu 123456", account="******1111"))
    assert parsed["referenceCode"] == "tcb:123456:" + hashlib.md5(b"123456|1111|10000|20261204").hexdigest()[:8]
    assert parsed["description"] == "NGUYEN VAN A"
    cents = parse_notification(_tcb(title="- VND 10,000.50", body=_out("X. Ma tham chieu 123456")["body"]))
    assert cents["referenceCode"] == "tcb:123456:" + hashlib.md5(b"123456|1111|10000.5|20261204").hexdigest()[:8]


def test_the_same_six_digits_on_another_day_account_or_amount_is_another_key():
    """A 6-digit reference repeats; the ledger looks keys up in the whole Transactions column."""
    keys = {
        parse_notification(_out("X. Ma tham chieu 123456"))["referenceCode"],
        parse_notification(_out("X. Ma tham chieu 123456", posted_at="Dec 5, 2026 at 5:26 PM",
                                received_at="2026-12-05T17:40:00+07:00"))["referenceCode"],
        parse_notification(_out("X. Ma tham chieu 123456", account="19031234562222"))["referenceCode"],
        parse_notification(_tcb(title="- VND 10,001", body=_out("X. Ma tham chieu 123456")["body"]))["referenceCode"],
    }
    assert len(keys) == 4 and all(key.startswith("tcb:123456:") for key in keys)


@pytest.mark.parametrize("memo, description", [
    ("NGUYEN VAN A. Ma tham chieu 123456", "NGUYEN VAN A"),
    ("NGUYEN VAN A.Ma tham chieu 123456", "NGUYEN VAN A"),
    ("NGUYEN VAN A Ma tham chieu 123456", "NGUYEN VAN A"),
    ("NGUYEN VAN A.  MA THAM CHIEU   123456  ", "NGUYEN VAN A"),
    ("NGUYEN VAN A. Mã tham chiếu 123456", "NGUYEN VAN A"),
    ("NGUYEN VAN A. MÃ THAM CHIẾU 123456", "NGUYEN VAN A"),
    ("Thanh toan QR. Ma tham chieu 999999. Ma tham chieu 123456", "Thanh toan QR. Ma tham chieu 999999"),
    ("Ma tham chieu 123456", "Giao dịch TCB"),
])
def test_the_banks_reference_is_read_from_the_end_of_an_outgoing_memo(memo, description):
    parsed = parse_notification(_out(memo))
    assert parsed["referenceCode"].startswith("tcb:123456:")
    assert parsed["description"] == description


@pytest.mark.parametrize("memo", [
    "NGUYEN VAN A. Ma tham chieu 12345", "NGUYEN VAN A. Ma tham chieu 1234567",
    "NGUYEN VAN A. Ma tham chieu 123456.", "NGUYEN VAN A. Ma tham chieu 123456 cam on",
    "NGUYEN VAN AMa tham chieu 123456", "NGUYEN VAN A. Ma tham chieu: 123456",
    "NGUYEN VAN A. Ma tham chieu \uff11\uff12\uff13\uff14\uff15\uff16",
])
def test_anything_else_is_not_the_banks_reference(memo):
    parsed = parse_notification(_out(memo))
    assert len(parsed["referenceCode"]) == 16 and not parsed["referenceCode"].startswith("tcb:")
    assert parsed["description"] == memo


def test_an_incoming_reference_hashes_bank_title_masked_body_and_the_devices_time():
    body = "Account: 19031234561111\nBalance:  VND 9,999,999\n\n  NGUYEN VAN A chuyen tien  "
    normalised = "Account: **********1111 Balance: VND 9,999,999 NGUYEN VAN A chuyen tien"
    key_input = f"tcb|+ VND 10,000|{normalised}|2026-12-04T17:26:00+07:00"
    expected = hashlib.md5(key_input.encode()).hexdigest()[:16]
    assert parse_notification(_tcb(title=" +  VND 10,000 ", body=body))["referenceCode"] == expected
    assert parse_notification(_tcb(body=body, received_at="2026-12-04T17:29:59+07:00"))["referenceCode"] == expected


def test_two_same_amount_pushes_with_different_balances_are_two_keys():
    first = parse_notification(_tcb())
    second = parse_notification(_tcb(body=BODY.replace("9,999,999", "10,009,999")))
    assert first["referenceCode"] != second["referenceCode"]


def test_two_pushes_that_differ_only_in_the_title_are_two_keys():
    """Same account, body and time, but another amount or direction: another transaction, so another key."""
    hundred = parse_notification(_tcb(title="+ VND 100"))["referenceCode"]
    assert parse_notification(_tcb(title="+ VND 50"))["referenceCode"] != hundred
    assert parse_notification(_tcb(title="- VND 100"))["referenceCode"] != hundred


def test_a_title_that_differs_only_in_whitespace_is_the_same_key():
    hundred = parse_notification(_tcb(title="+ VND 100"))["referenceCode"]
    assert parse_notification(_tcb(title="  +  VND\u00a0 100 "))["referenceCode"] == hundred


@pytest.mark.parametrize("payload", [_tcb(), _out("NGUYEN VAN A. Ma tham chieu 123456"), _out("no reference")])
def test_the_same_push_twice_is_one_key_whichever_device_sent_it(payload):
    """notif_key, device_id and the client never enter a key: a retry from another phone must collide."""
    again = {**payload, "device_id": "other-device", "notif_key": "0|vn.com.techcombank.bb.app|42|null|10123",
             "client_version": "0.2", "platform": "android", "received_at": "2026-12-04T17:31:00+07:00"}
    assert parse_notification(again) == parse_notification(payload)


# ─── The key never moves with the server clock ───────────────────
# A retry of one push arrives at another received_at. When the date has to come from received_at (posted_at
# unreadable, missing or too far ahead) the DATE moves with it; the KEY must not, or the ledger records twice.

BOTH_DIRECTIONS = pytest.mark.parametrize("make", [_tcb, _out_ref], ids=["incoming", "outgoing-with-ref"])


@pytest.mark.parametrize("raw", ["4 thg 12, 2026 lúc 17:26", "12/4/2026 17:26", "04/12/2026 17h26"])
@BOTH_DIRECTIONS
def test_a_retry_with_an_unreadable_posted_at_keeps_its_key_whatever_the_server_clock_says(make, raw):
    first = parse_notification(make(posted_at=raw, received_at="2026-12-04T17:26:30+07:00"))
    retry = parse_notification(make(posted_at=raw, received_at="2026-12-04T19:02:11+07:00"))
    assert first["referenceCode"] == retry["referenceCode"]
    assert first["_date_source"] == retry["_date_source"] == "received_at"
    assert (first["transactionDate"], retry["transactionDate"]) == (
        "2026-12-04T17:26:30+07:00", "2026-12-04T19:02:11+07:00")


def test_an_unreadable_posted_at_is_keyed_by_its_text_and_an_outgoing_ref_falls_back_to_the_body():
    raw = "4 thg 12, 2026 lúc 17:32"
    out = parse_notification(_out_ref(posted_at=raw))
    # No trustworthy day, so no tcb:<ref>:<digest>; the body still carries the reference and the balance.
    normalised = "Account: **********1111 Balance: VND 9,999,999 NGUYEN VAN A. Ma tham chieu 123456"
    assert out["referenceCode"] == hashlib.md5(f"tcb|- VND 10,000|{normalised}|{raw}".encode()).hexdigest()[:16]
    # Not in the key, so it stays in the description: the bank's number is never lost from the row.
    assert out["description"] == "NGUYEN VAN A. Ma tham chieu 123456"
    incoming = parse_notification(_tcb(posted_at=raw))
    normalised = "Account: **********1111 Balance: VND 9,999,999 NGUYEN VAN A chuyen tien"
    assert incoming["referenceCode"] == hashlib.md5(f"tcb|+ VND 10,000|{normalised}|{raw}".encode()).hexdigest()[:16]


def test_an_unreadable_posted_at_still_tells_two_pushes_apart_but_whitespace_does_not():
    first = parse_notification(_tcb(posted_at="4 thg 12, 2026 lúc 17:26"))["referenceCode"]
    assert parse_notification(_tcb(posted_at="4 thg 12, 2026 lúc 17:27"))["referenceCode"] != first
    assert parse_notification(_tcb(posted_at=" 4 thg 12,\u202f2026  lúc 17:26 "))["referenceCode"] == first


@BOTH_DIRECTIONS
def test_a_posted_at_hours_ahead_is_dated_by_the_server_but_keyed_by_the_device(make):
    ahead = "Dec 5, 2026 at 1:00 AM"                      # 3 hours ahead of the server, past midnight
    retries = [parse_notification(make(posted_at=ahead, received_at=received))
               for received in ("2026-12-04T22:00:00+07:00", "2026-12-04T22:07:41+07:00")]
    normal = parse_notification(make(posted_at=ahead, received_at="2026-12-05T01:00:30+07:00"))
    assert [r["transactionDate"] for r in retries] == ["2026-12-04T22:00:00+07:00", "2026-12-04T22:07:41+07:00"]
    assert [r["_date_source"] for r in retries] == ["received_at", "received_at"]
    assert (normal["transactionDate"], normal["_date_source"]) == ("2026-12-05T01:00:00+07:00", "posted_at")
    assert [r["referenceCode"] for r in retries] == [normal["referenceCode"]] * 2


def test_the_bank_ref_digest_takes_the_devices_day_even_when_the_date_is_the_servers():
    ahead = parse_notification(_out_ref(posted_at="Dec 5, 2026 at 1:00 AM", received_at="2026-12-04T22:00:00+07:00"))
    assert ahead["transactionDate"] == "2026-12-04T22:00:00+07:00"
    assert ahead["referenceCode"] == "tcb:123456:" + hashlib.md5(b"123456|1111|10000|20261205").hexdigest()[:8]


@BOTH_DIRECTIONS
def test_the_same_instant_in_any_accepted_form_is_one_key(make):
    forms = [
        "Dec 4, 2026 at 5:26\u202fPM", "Dec 4, 2026, 5:26 PM", "December 4, 2026 at 17:26",
        "2026-12-04T17:26:00+07:00", "2026-12-04T10:26:00Z", "2026-12-04T05:26:00-05:00",
        "2026-12-04 17:26", "2026-12-04T17:26:00.000+07:00",
    ]
    assert len({parse_notification(make(posted_at=form))["referenceCode"] for form in forms}) == 1


# ─── No time from the phone, no key ──────────────────────────────
# A posted_at that does not parse is keyed by its text. Unless that text holds a DATE and a CLOCK TIME (8 or more
# digits and an hh:mm / hh h mm) a recurring push would get the same key every day or week and the ledger (searched
# across every row) would answer "duplicate" to the second one: refused instead, so it ends parse_failed (owner
# alert, row kept). A date alone is what a Format Date step without its time option sends.

@pytest.mark.parametrize("raw", [
    "", "   ", "\u202f", "*********7000", "17:26 4/12", "1234567", "no date",
    "2026-12-04", "04/12/2026", "04.12.2026", "2026-12-04T17",      # a date and no clock time (8+ digits)
    "17:26", "12345678", "1764841587000",                            # a clock time and no date; digits and no clock
    "2026-12-04+07:00", "2026-12-04-05:00", "04/12/2026 GMT+07:00",  # a UTC offset is not a clock time
    "2026-11-03T{hour}:{minute}:{second}+07:00",                     # a template whose time variables were not expanded
])
@BOTH_DIRECTIONS
def test_a_posted_at_that_carries_no_time_is_refused(make, raw):
    assert parse_notification(make(posted_at=raw)) is None


def test_the_same_push_every_week_without_a_posted_at_is_refused_not_lost_as_a_duplicate():
    """'+ VND 2,000,000' and 'Balance: VND 2,000,000' every week, same memo: the owner spends it back to zero
    in between. Both weeks would share one time-free key, and the second would vanish as a duplicate."""
    body = "Account: 19031234561111\nBalance: VND 2,000,000\nLUONG TUAN"
    weeks = [_tcb(title="+ VND 2,000,000", body=body, posted_at="", received_at=received)
             for received in ("2026-12-04T09:00:00+07:00", "2026-12-11T09:00:00+07:00")]
    assert [parse_notification(week) for week in weeks] == [None, None]
    assert parse_notification({k: v for k, v in weeks[0].items() if k != "posted_at"}) is None   # key left out


@pytest.mark.parametrize("raw, recorded", [
    ("17:26 4/12", False), ("17:26 04/12", True),                    # 7 and 8 digits, each with a clock time
    ("04122026", False), ("2026-12-04", False),                      # 8 digits and no clock time
    ("04/12/2026 17:26", True), ("17h26 04/12", True), ("4 thg 12, 2026 lúc 17:26", True),
    ("2026-12-04T17:26:30.*****6789+07:00", True),                   # a masked long fraction still shows a clock time
    ("17:26:30 +07:00 04/12/2026", True),                            # the clock time wins over the offset after it
    ("04/12/2026 17:26+07:00", True),
])
def test_a_date_and_a_clock_time_is_enough_for_a_key(raw, recorded):
    parsed = parse_notification(_tcb(posted_at=raw))
    assert (parsed is not None) is recorded
    assert not recorded or parsed["_date_source"] == "received_at"


# ─── An implausible amount is not booked ─────────────────────────
# One request must not be able to book an expense that swamps every total of the month (round 4 security review):
# MAX_AMOUNT_VND is one thousand billion dong, and the comma-grouped shape stops at 15 digits.

@pytest.mark.parametrize("title, parsed", [
    ("- VND 1,000,000,000,000", True),                               # exactly the cap
    ("- VND 1,000,000,000,001", False), ("+ VND 999,999,999,999,999", False),
    ("- VND " + ",".join(["999"] * 40), False),                     # absurd length: refused by the shape
    ("- VND 1,000,000,000,000.50", False),                           # a fraction over the cap
])
def test_an_implausible_amount_is_refused(title, parsed):
    assert (parse_notification(_tcb(title=title)) is not None) is parsed


def test_the_amount_at_the_cap_is_booked_exactly():
    incoming = parse_notification(_tcb(title="+ VND 1,000,000,000,000"))
    outgoing = parse_notification(_tcb(
        title="- VND 1,000,000,000,000",
        body="Account: 19031234561111\nBalance: VND 9,999,999\nNGUYEN VAN A. Ma tham chieu 123456"))
    assert incoming["transferAmount"] == outgoing["transferAmount"] == 10 ** 12
    # An outgoing bank reference folds the canonical amount into its digest: no float artefact at the cap.
    digest = hashlib.md5(b"123456|1111|1000000000000|20261204").hexdigest()[:8]
    assert outgoing["referenceCode"] == f"tcb:123456:{digest}"


def test_the_title_shape_alone_stops_at_fifteen_digits():
    assert noti_parser_tcb._TITLE.fullmatch("- VND 999,999,999,999,999") is not None
    assert noti_parser_tcb._TITLE.fullmatch("- VND 1,000,000,000,000,000") is None


def test_the_balance_line_is_bounded_too():
    body = "Account: 19031234561111\nBalance: VND " + ",".join(["999"] * 40) + "\nCK"
    assert parse_notification(_tcb(body=body)) is None


def test_the_cap_is_a_money_amount_nobody_has():
    assert noti_parser_tcb.MAX_AMOUNT_VND == 10 ** 12


# ─── Identity: a stored (masked) row reproduces the live key ──────

def _fixture_payloads() -> list[dict]:
    return [{**_fixture(p)["payload"], "received_at": RECEIVED} for p in _fixture_files()]


FULL_NUMBER_VARIANTS = [
    _tcb(),
    _out("NGUYEN VAN A. Ma tham chieu 123456"),
    _out("Thanh toan hoa don 12345678901234567890"),
    _tcb(body="Account: 1903123456789012345\nBalance: VND 12,345,678\nCK tu 0123456789012 ngay 20261204"),
    _tcb(body="Account: 19031234561111\nBalance: VND 9,999,999\n"
              "MA GD \uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19"),
    _tcb(title="  +  VND\u00a0 1,234,567 "),                                  # the title is stored masked too
    _tcb(title="- VND 1,234,567.89", body=_out("no reference")["body"]),
] + [  # every server-clock case above, both directions
    make(posted_at=posted_at, received_at=received)
    for make in (_tcb, _out_ref)
    for posted_at, received in [
        ("4 thg 12, 2026 lúc 17:26", RECEIVED), ("04/12/2026 17h26", RECEIVED), ("17:26 04/12", RECEIVED),
        ("Dec 5, 2026 at 1:00 AM", "2026-12-04T22:00:00+07:00"), ("2026-12-04T10:26:00Z", RECEIVED),
    ]
]


@pytest.mark.parametrize("payload", _fixture_payloads() + FULL_NUMBER_VARIANTS)
def test_a_stored_masked_row_parses_to_the_same_identity_as_the_live_push(payload):
    """Noti Inbox stores the masked text and a reprocess parses that. A different key there would record an
    already-recorded transaction a second time."""
    live = parse_notification(payload)
    stored = parse_notification(_stored(payload))
    assert live is not None and stored is not None
    assert _identity(stored) == _identity(live)
    assert _identity(parse_notification(_stored(_stored(payload)))) == _identity(live)


@pytest.mark.parametrize("payload", FULL_NUMBER_VARIANTS)
def test_the_identity_variants_really_are_changed_by_masking(payload):
    """Otherwise the identity test above would pass even with the unmasked body in the hash."""
    assert _stored(payload)["body"] != payload["body"]


def test_the_content_key_reads_the_title_and_body_as_stored():
    """Masking never changes a TCB title that parses (the amount is comma-grouped: no run of 8 digits), so the
    test above cannot show the title's masking. The key function itself must give the masked (stored) title
    and body the live key; and a title that masking does change is refused, live and stored alike."""
    title, body, key_date = "+ VND 123456789", BODY + " CK 0123456789012", "2026-12-04T17:26:00+07:00"
    assert mask_long_digit_runs(title) != title
    stored = _content_key(mask_long_digit_runs(title), mask_long_digit_runs(body), key_date)
    assert stored == _content_key(title, body, key_date)
    payload = _tcb(title=title)
    assert parse_notification(payload) is None and parse_notification(_stored(payload)) is None


# ─── The date ────────────────────────────────────────────────────

def _date(payload: dict) -> tuple[str, str]:
    parsed = parse_notification(payload)
    return parsed["transactionDate"], parsed["_date_source"]


def test_the_date_comes_from_posted_at_else_the_servers_clock_else_nothing():
    assert _date(_tcb()) == ("2026-12-04T17:26:00+07:00", "posted_at")
    assert _date(_tcb(posted_at="2026-12-04T10:26:09Z")) == ("2026-12-04T17:26:09+07:00", "posted_at")  # ISO
    assert _date(_tcb(posted_at="4/12/2026 17:26")) == (RECEIVED, "received_at")            # unreadable
    assert _date(_tcb(posted_at="Dec 4, 2026 at 6:26 PM")) == (RECEIVED, "received_at")     # 46 min ahead
    assert parse_notification(_tcb(posted_at="")) is None                    # missing: no time for the key
    unguarded = {k: v for k, v in _tcb().items() if k != "received_at"}
    assert _date(unguarded) == ("2026-12-04T17:26:00+07:00", "posted_at")                   # nothing to guard by
    assert parse_notification(_tcb(posted_at="garbage", received_at="")) is None
    no_server_clock = {k: v for k, v in _tcb(posted_at="").items() if k != "received_at"}
    assert parse_notification(no_server_clock) is None


# ─── Routing ─────────────────────────────────────────────────────

def test_routing_by_bank_hint_then_app_id_then_the_push_itself():
    assert BANK_APPS == {}                                          # Phase 3 fills it
    assert parse_notification(_tcb(bank_hint=" TCB "))["_source"] == "noti_tcb"
    assert parse_notification(_tcb(bank_hint="vcb")) is None         # a bank with no parser
    # No hint and no app to route by: recognised from its shape (tests/unit/test_noti_auto_bank.py), the same reading
    # as with the hint typed in.
    assert parse_notification(_tcb(bank_hint="")) == parse_notification(_tcb())
    assert parse_notification(_tcb(bank_hint="", app_id="vn.com.techcombank.bb.app")) == parse_notification(_tcb())


def test_an_app_id_in_bank_apps_routes_only_when_there_is_no_hint(monkeypatch):
    monkeypatch.setitem(BANK_APPS, "vn.com.techcombank.bb.app", "tcb")
    assert parse_notification(_tcb(bank_hint="", app_id="vn.com.techcombank.bb.app"))["_source"] == "noti_tcb"
    assert parse_notification(_tcb(bank_hint="vcb", app_id="vn.com.techcombank.bb.app")) is None
    monkeypatch.setitem(BANK_APPS, "com.ocb.omni", "ocb")           # a known app beats what the push looks like
    assert parse_notification(_tcb(bank_hint="auto", app_id="com.ocb.omni")) is None


def test_the_cake_route_is_a_stub_until_there_are_real_samples():
    for title, body in [("+ VND 10,000", BODY), ("Cake", "+50.000đ tu NGUYEN VAN A. So du 1.000.000đ")]:
        assert parse_notification(_tcb(bank_hint="cake", title=title, body=body)) is None


# ─── Never raises, never logs text ───────────────────────────────

def test_a_parser_exception_becomes_none_and_logs_only_its_class(monkeypatch, capsys):
    def boom(fields):
        raise ValueError(fields["body"])

    monkeypatch.setitem(noti_parser._PARSERS, "tcb", boom)
    assert parse_notification(_tcb()) is None
    out = capsys.readouterr().out
    assert "ValueError" in out and "NGUYEN" not in out and "1111" not in out


def test_nothing_the_notification_says_reaches_the_log(capsys):
    secret = "SECRETMEMO 19037777777777 VND 7,777"
    for title, body in [
        (f"Techcombank {secret}", secret), ("+ VND 10,000", secret),
        ("+ VND 10,000", f"Account: 19037777777777\n{secret}"),
        ("+ VND 0", f"Account: 1903777\nBalance: VND 7\n{secret}"),
    ]:
        assert parse_notification(_tcb(title=title, body=body)) is None
    parse_notification(_tcb(body=f"Account: 19037777777777\nBalance: VND 7,777\n{secret}"))
    parse_notification(_tcb(bank_hint=secret))
    is_transaction_shaped_notification(_tcb(body=secret))
    out = capsys.readouterr().out
    assert out and "SECRET" not in out and "7777" not in out and "777" not in out


HOSTILE_BODIES = [
    " " * 16_000, "\n" * 16_000, "1" * 16_000, "Account: " * 1_800, "Account: 1\n" * 1_400,
    "Account: " + "*" * 16_000 + "1111\nBalance: VND 1\nx",
    "Account: 1903" + "1" * 16_000 + "\nBalance: VND 1\nx",
    "Account: 19031234561111\nBalance: VND " + "1,000" * 3_000 + "\nx",
    "Account: 19031234561111\nBalance: VND 9,999,999\n" + "Ma tham chieu " * 1_100 + "123456",
    "Account: 19031234561111\nBalance: VND 9,999,999\nMa" + " " * 16_000 + "x",
    "Account: 19031234561111\nBalance: VND 9,999,999\n" + "1 " * 8_000,
    "\u202f" * 16_000, "ﷺ" * 5_000, "-" * 16_000, "vnd " * 4_000, "1" + " " * 16_000 + "x",
]


@pytest.mark.parametrize("body", HOSTILE_BODIES, ids=[f"hostile{i}" for i in range(len(HOSTILE_BODIES))])
def test_a_16_kb_hostile_body_is_handled_quickly(body):
    """Parsed on the event loop; a quadratic pattern on 16 KB of attacker text would be a denial of service."""
    started = time.monotonic()
    for title in ("+ VND 10,000", "- VND 10,000", "+ VND 1" + ",000" * 4_000, "-" * 16_000):
        parse_notification(_tcb(title=title, body=body))
        is_transaction_shaped_notification({"title": title, "subtitle": body, "body": body})
    assert time.monotonic() - started < 1.0


# ─── Masking before storage ──────────────────────────────────────

@pytest.mark.parametrize("text, masked", [
    ("1234567", "1234567"),                                       # 7 digits: kept
    ("12345678", "****5678"),                                     # 8: masked to the last 4
    ("Account: 19031234561111", "Account: **********1111"),
    ("a 12345678 b 1234567890123 c 123", "a ****5678 b *********0123 c 123"),
    ("10,000,000 VND", "10,000,000 VND"),                         # grouped amounts have no run of 8
    ("1234 5678 9012", "**** **** 9012"),                         # FT-034: the same number in groups is masked too
    ("**********1111", "**********1111"),
    ("", ""),
    ("\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19", "*****\uff16\uff17\uff18\uff19"),   # fullwidth
])
def test_mask_long_digit_runs(text, masked):
    assert mask_long_digit_runs(text) == masked
    assert len(masked) == len(text)                               # length preserving
    assert mask_long_digit_runs(masked) == masked                 # idempotent


def test_masking_16_kb_of_digits_is_quick_and_keeps_the_last_four():
    started = time.monotonic()
    assert mask_long_digit_runs("1" * 15_996 + "2345") == "*" * 15_996 + "2345"
    assert time.monotonic() - started < 1.0


# ─── Does it look like money? ────────────────────────────────────

@pytest.mark.parametrize("title, subtitle, body, shaped", [
    ("+ VND 10,000", "", "Account: ******1111\nBalance: VND 9,999,999\nX", True),
    ("Techcombank", "", "Giam 50.000d cho lan sau", True),          # a promo: an accepted false positive
    ("Techcombank", "", "Giảm 50.000đ cho lần sau", True),
    ("Hang Seng", "", "USD 12.50", True),
    ("Hang Seng", "", "Paid HKD250.00 to X", True),
    ("Cake", "", "+50.000đ tu NGUYEN VAN A", True),
    ("Cake", "", "Số dư: 1.000.000 VNĐ", True),
    ("Cake", "", "Tiền vào 10,000 (VND)", True),
    ("Cake", "", "Amount (VND): 10,000", True),
    ("Cake", "", "10 000 đồng", True),
    ("", "", "\u20ab50", True), ("", "", "50 \u20ab", True), ("", "", "JPY1000", True),
    ("", "+ VND 10,000", "", True),                                 # the subtitle counts
    ("-50.000", "", "", True), ("\u221250.000", "", "", True),      # a signed amount in the title
    ("Biến động số dư +1.000.000", "", "", True),
    ("Nhận 50.000đ", "", "", True),                                  # the title alone, folded (đ -> d)
    ("\uff11\uff10,\uff10\uff10\uff10 VND", "", "", True),           # the title alone, folded (fullwidth)
    ("", "", "\uff11\uff10,\uff10\uff10\uff10 VND", True),          # fullwidth digits fold to ASCII
    ("", "", "10\u200b,000 VND", True),                             # a zero-width space does not hide it
    ("Techcombank", "", "Dang nhap thanh cong", False),
    ("Techcombank", "", "Đăng nhập thành công lúc 17:26 04/12/2026", False),
    ("", "", "", False),
    ("Lịch hẹn 2026-12-04", "", "", False),                          # a date is not a signed amount
    ("Your order 12345678 shipped", "", "Arrives in 3 days", False),
    ("Ưu đãi", "", "Còn 5 ngày, giảm 30%", False),
    ("", "", "50k", False), ("", "", "15 USDT", False), ("", "", "-50.000 in the body", False),
])
def test_is_transaction_shaped_notification(title, subtitle, body, shaped):
    assert is_transaction_shaped_notification({"title": title, "subtitle": subtitle, "body": body}) is shaped


def test_fold_text_is_public():
    from handlers import noti_payload

    assert not hasattr(noti_payload, "_fold")      # the old private alias had no user left and was deleted
    assert noti_payload.fold_text("Mã Xác Thực\u200b Đ") == "ma xac thuc d"


# The same text as Noti Inbox stores it (a run of 8+ digits cut to "*" + its last 4) must be judged like the live
# text: a reprocess judges the STORED text, and a parse_failed row that stopped looking like money would be
# rewritten as skipped_non_tx, which nothing selects again (round 3 review).
@pytest.mark.parametrize("title, subtitle, body, shaped", [
    ("+10000000", "", "", True),                                    # a signed amount, no separators
    ("", "", "VND 12345678", True),                                 # an amount after the currency
    ("", "", "Thanh toan 12345678 VND", True),                      # an amount before the currency
    ("", "", "So tien 123456789d", True), ("- 100000000", "", "", True),
    ("+ VND 10,000", "", "Account: 19031234561111", True),          # separators: masking leaves the amount alone
    ("", "", "TK 19031234561111 dang nhap thanh cong", False),      # an account number is not money
    ("Ma don 123456789012", "", "Cam on ban", False),
    ("", "", "Hen gap luc 2026-12-04", False),
    ("", "", "", False),
])
def test_the_shape_answer_is_the_same_for_the_live_and_the_masked_text(title, subtitle, body, shaped):
    live = {"title": title, "subtitle": subtitle, "body": body}
    masked = {name: mask_long_digit_runs(text) for name, text in live.items()}
    assert is_transaction_shaped_notification(live) is shaped
    assert is_transaction_shaped_notification(masked) is shaped


def test_the_masked_cases_above_really_are_masked():
    """So the parametrized test is not comparing a text with itself."""
    assert mask_long_digit_runs("+10000000") == "+****0000"
    assert mask_long_digit_runs("VND 12345678") == "VND ****5678"
    assert mask_long_digit_runs("Thanh toan 12345678 VND") == "Thanh toan ****5678 VND"


@pytest.mark.parametrize("text", ["VND ****5678", "****5678 VND", "+****0000", "So tien ****5678d"])
def test_a_masked_amount_still_looks_like_money(text):
    assert is_transaction_shaped_notification({"title": text if text.startswith("+") else "", "body": text}) is True


def test_is_transaction_shaped_notification_takes_missing_fields():
    assert is_transaction_shaped_notification({}) is False
    assert is_transaction_shaped_notification({"title": None, "body": "VND 10,000"}) is True
