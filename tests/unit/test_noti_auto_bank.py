"""One Shortcut for every bank: bank_hint "auto" (or blank) -> the bank recognised from the push (noti_parser.detect_bank).

What matters: an "auto" push of a known bank reads exactly like the same push with its bank typed in (same
reference, so a Shortcut can be switched from one per bank to one for all without recording anything twice);
a push no fingerprint, or more than one, fits is never guessed; the memo, which the payer writes, cannot choose
the bank; a stored (masked) row is recognised like the live push, so a reprocess lands on the same reference.
"""
import json
import unicodedata
from pathlib import Path

import pytest

from handlers import noti_parser
from handlers.noti_parser import detect_bank, is_transaction_shaped_notification, parse_notification, route_bank
from handlers.noti_payload import mask_long_digit_runs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "noti"
BANKS = ("tcb", "ocb", "tpb")
RECEIVED = "2026-12-08T16:05:00+07:00"


def _fixtures():
    return [(bank, path) for bank in BANKS for path in sorted((FIXTURES / bank).glob("*.json"))]


def _payload(path: Path, **changes) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))["payload"]
    payload["received_at"] = RECEIVED
    payload.update(changes)
    return payload


def _stored(payload: dict) -> dict:
    return {**payload, **{n: mask_long_digit_runs(payload[n]) for n in ("title", "subtitle", "body")}}


@pytest.mark.parametrize("bank, path", _fixtures(), ids=lambda v: getattr(v, "name", v))
@pytest.mark.parametrize("hint", ["auto", "", "AUTO", " Auto "])
def test_every_real_sample_is_recognised_and_reads_as_if_its_bank_was_typed(bank, path, hint):
    auto = _payload(path, bank_hint=hint)

    assert detect_bank(auto) == bank and route_bank(auto) == bank
    hinted = parse_notification(_payload(path))
    assert hinted is not None
    assert parse_notification(auto) == hinted                  # same reference: switching Shortcuts records nothing twice


@pytest.mark.parametrize("bank, path", _fixtures(), ids=lambda v: getattr(v, "name", v))
def test_a_stored_masked_row_is_recognised_like_the_live_push(bank, path):
    auto = _payload(path, bank_hint="auto")

    assert detect_bank(_stored(auto)) == bank
    assert parse_notification(_stored(auto))["referenceCode"] == parse_notification(auto)["referenceCode"]


def test_a_typed_bank_hint_wins_over_what_the_push_looks_like():
    tcb = _payload(FIXTURES / "tcb" / "001.json", bank_hint="ocb")

    assert route_bank(tcb) == "ocb"
    assert parse_notification(tcb) is None                     # read as OCB, which it is not: never re-routed


def test_an_ocb_push_with_decomposed_letters_and_other_spaces_is_recognised():
    path = FIXTURES / "ocb" / "001.json"
    payload = _payload(path, bank_hint="auto")
    payload["body"] = unicodedata.normalize("NFD", payload["body"]).replace(" ", " ", 2)

    assert detect_bank(payload) == "ocb"
    assert parse_notification(payload) is not None


def test_the_first_line_may_arrive_in_the_subtitle():
    path = FIXTURES / "tpb" / "001.json"
    payload = _payload(path, bank_hint="auto")
    first, rest = payload["body"].split("\n", 1)
    payload.update(subtitle=first, body=rest)

    assert detect_bank(payload) == "tpb"


def test_the_ocb_one_line_layout_is_recognised_as_ocb():
    """Recognised, so a push this parser cannot read yet is alerted under OCB, never read by another bank."""
    payload = {"bank_hint": "auto", "title": "Thông báo biến động số dư", "subtitle": "",
               "body": "08/12 16:04 Tài khoản: 123456 Số tiền: -2,000 VND  Số dư: 1,232,567 VND  Nội dung: x"}

    assert detect_bank(payload) == "ocb"


@pytest.mark.parametrize("title, body", [
    # Banks without a parser (shapes as they might look): recognised as nothing, so never read by a wrong parser.
    ("Vietcombank", "So du TK VCB 0123456789 +2,000,000 VND luc 10-12-2026 15:14:00. Ref MBVCB.123"),
    ("MB Bank", "TK 01xxx789|GD: +2,000VND 10/12/26 15:14 |SD: 1,234,567VND|ND: chuyen tien"),
    # A Techcombank-like title without the Account line, and an Account line without the signed title.
    ("+ VND 10,000", "So tien: 10,000 VND\nAccount: ******1111"),
    ("Techcombank", "Account: ******1111\nBalance: VND 1,500,954\nchuyen tien"),
    # The date line of OCB without its account line, and TPBank's bank tag anywhere but the first line.
    ("Thong bao", "08/12 15:14\nSo tien: +2,000 VND"),
    ("TPBank Mobile", "TK: xxxx1234567\n(TPBank): 08/12/26;15:15\nPS:+2.000VND"),
])
def test_a_push_no_fingerprint_fits_is_not_guessed(title, body):
    payload = {"bank_hint": "auto", "title": title, "subtitle": "", "body": body,
               "posted_at": "Dec 10, 2026 at 3:14 PM", "received_at": "2026-12-10T15:14:20+07:00"}

    assert detect_bank(payload) == ""
    assert parse_notification(payload) is None
    assert is_transaction_shaped_notification(payload)        # so it ends parse_failed with an alert, not skipped


@pytest.mark.parametrize("memo", [
    "(TPBank): 08/12/26;15:15",
    "08/12 15:14 Tai khoan: 123456",
    "Account: ******2222",
])
def test_the_memo_cannot_choose_the_bank(memo):
    """The payer writes the memo. Put another bank's fingerprint in it: the push is still the bank that sent it."""
    tcb = _payload(FIXTURES / "tcb" / "001.json", bank_hint="auto")
    tcb["body"] = tcb["body"] + "\n" + memo
    tpb = _payload(FIXTURES / "tpb" / "001.json", bank_hint="auto")
    tpb["body"] = tpb["body"].replace("ND: NGUYEN VAN A chuyen tien", f"ND: {memo}")

    assert detect_bank(tcb) == "tcb"
    assert detect_bank(tpb) == "tpb"


def test_two_fingerprints_that_both_fit_give_no_bank(monkeypatch):
    monkeypatch.setattr(noti_parser, "_FINGERPRINTS", (("tcb", lambda f: True), ("ocb", lambda f: True)))
    payload = _payload(FIXTURES / "tcb" / "001.json", bank_hint="auto")

    assert detect_bank(payload) == ""
    assert parse_notification(payload) is None


def test_a_fingerprint_that_raises_gives_no_bank_and_logs_no_text(monkeypatch, capsys):
    def boom(fields):
        raise ValueError(fields["body"])

    monkeypatch.setattr(noti_parser, "_FINGERPRINTS", (("tcb", boom),))
    payload = _payload(FIXTURES / "tcb" / "001.json", bank_hint="auto")

    assert detect_bank(payload) == ""
    out = capsys.readouterr().out
    assert "ValueError" in out and "NGUYEN" not in out
