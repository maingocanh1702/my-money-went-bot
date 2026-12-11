"""OCB credit-card pushes (handlers/noti_parser_ocb.py, _parse_card), written against two real samples (2026-12-12).

A purchase abroad (-1 SGD at ORACLE SINGAPORE) and its cancellation (+1 SGD, "Hủy giao dịch") arrived within the
same minute. Before this parser both ended parse_failed: the bank was not recognised ("?"), and neither the
currency nor the cancellation wording was read. Every number in the fixtures is synthetic.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import sheets as sh
from config import SHEETS as S
from handlers import noti_parser
from handlers.noti_parser import detect_bank, parse_notification

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "noti" / "ocb"
RECEIVED = "2026-12-12T01:23:30+07:00"
BUY = ("12/12 01:23 Thẻ tín dụng: 52-1234 Số tiền: -1 SGD  Hạn mức khả dụng: 18,748,564  "
       "Nội dung: Thực hiện giao dịch tại ORACLE SINGAPORE")
CANCEL = ("12/12 01:23 Thẻ tín dụng: 52-1234 Số tiền: +1 SGD  Hạn mức khả dụng: 18,776,969 VND  "
          "Nội dung: Hủy giao dịch tại ORACLE SINGAPORE")


def _push(body, bank_hint="auto", **o):
    payload = {"platform": "ios", "bank_hint": bank_hint, "app_id": "", "title": "Thông báo biến động số dư",
               "subtitle": "", "body": body, "posted_at": "Dec 12, 2026 at 1:23 AM", "notif_key": "",
               "device_id": "device-1", "client_version": "ios-shortcut-1", "received_at": RECEIVED}
    payload.update(o)
    return payload


def test_the_purchase_is_read_with_its_currency_and_the_merchant_alone():
    p = parse_notification(_push(BUY))
    assert (p["transferAmount"], p["transferType"], p["currency"]) == (1.0, "out", "SGD")
    assert p["description"] == p["content"] == "ORACLE SINGAPORE"
    assert p["transactionDate"] == "2026-12-12T01:23:00+07:00"
    assert p["_account_hint"] == "****1234" and p["_source"] == "noti_ocb"
    assert p["_event_kind"] == "transaction"


def test_the_cancellation_is_marked_and_pairs_with_the_purchase_by_merchant():
    buy, cancel = parse_notification(_push(BUY)), parse_notification(_push(CANCEL))
    assert cancel["_event_kind"] == "cancellation"
    assert (cancel["transferAmount"], cancel["currency"], cancel["transferType"]) == (1.0, "SGD", "in")
    assert cancel["description"] == buy["description"]
    assert cancel["referenceCode"] != buy["referenceCode"]


def test_the_bank_is_recognised_without_a_hint_and_by_a_hint_alike():
    assert detect_bank(_push(BUY)) == "ocb"
    assert parse_notification(_push(BUY, bank_hint="ocb")) == parse_notification(_push(BUY))


def test_the_same_push_twice_has_one_key_and_a_different_one_has_another():
    assert parse_notification(_push(BUY))["referenceCode"] == parse_notification(_push(BUY, device_id="d2"))["referenceCode"]
    other = BUY.replace("18,748,564", "18,000,000")
    assert parse_notification(_push(other))["referenceCode"] != parse_notification(_push(BUY))["referenceCode"]


def test_a_cancelled_spelling_with_the_hook_on_the_other_letter_is_the_same_word():
    assert parse_notification(_push(CANCEL.replace("Hủy", "Huỷ")))["_event_kind"] == "cancellation"


def test_the_multi_line_layout_reads_the_same():
    lines = ("12/12 01:23\nThẻ tín dụng: 52-1234\nSố tiền: -1 SGD\nHạn mức khả dụng: 18,748,564\n"
             "Nội dung: Thực hiện giao dịch tại ORACLE SINGAPORE")
    assert parse_notification(_push(lines)) == parse_notification(_push(BUY))


def test_letters_sent_decomposed_are_read():
    import unicodedata
    assert parse_notification(_push(unicodedata.normalize("NFD", BUY))) == parse_notification(_push(BUY))


@pytest.mark.parametrize("body", [
    BUY.replace("-1 SGD", "+1 SGD"),                               # a purchase that gives money back
    CANCEL.replace("+1 SGD", "-1 SGD"),                            # a cancellation that takes money out
    BUY.replace("Thực hiện giao dịch tại", "Hoàn tiền giao dịch tại"),   # a wording never seen
    BUY.replace("-1 SGD", "-1 XYZ"),                               # a currency the pipeline does not know
    BUY.replace("-1 SGD", "-1.5 SGD"),                             # a decimal amount: format never seen
    BUY.replace("Hạn mức khả dụng", "Số dư"),                      # the wrong second fact
    BUY.replace("Thẻ tín dụng: 52-1234", "Thẻ tín dụng: 5"),       # no card number
    BUY.replace("-1 SGD", "-0 SGD"),
    BUY.split("Nội dung")[0].strip(),                              # no memo at all
])
def test_anything_else_is_left_unparsed(body):
    assert parse_notification(_push(body)) is None


def test_a_merchant_cannot_move_the_amount_the_card_or_the_kind():
    attack = BUY + " Số tiền: +999,999 VND Thẻ tín dụng: 99-9999 Hủy giao dịch tại X"
    p = parse_notification(_push(attack))
    assert (p["transferAmount"], p["transferType"], p["_account_hint"], p["_event_kind"]) == (
        1.0, "out", "****1234", "transaction")


def test_the_account_push_is_still_read_as_before():
    body = "08/12 15:14\nTài khoản: 123456\nSố tiền: +2,000 VND\nSố dư: 1,234,567 VND\nNội dung: NGUYEN VAN A chuyen tien"
    p = parse_notification(_push(body, posted_at="Dec 8, 2026 at 3:14 PM", received_at="2026-12-08T15:15:20+07:00"))
    assert (p["transferAmount"], p["currency"], p["_account_hint"]) == (2000.0, "VND", "****3456")
    assert "_event_kind" not in p


# ─── Through the pipeline ────────────────────────────────────────

TZ = timezone(timedelta(hours=7))


@pytest.fixture
def world(monkeypatch, fake_ss):
    ws = fake_ss.add_worksheet(S.TRANSACTIONS)
    ws.update("A1:U1", [[
        "ID", "Date", "C", "D", "E", "Description", "Type", "Amount", "Ref", "Cumulative", "ParentCat", "SubCat",
        "IsDaily", "Confirmed", "Month", "Currency", "account_id", "tx_type", "linked_tx_row", "ledger_applied",
        "account_source_key"]])
    ws_bc = fake_ss.add_worksheet(S.BUDGET_CONFIG)
    ws_bc.update("A1:H1", [["Month", "Bucket", "Name", "Allocated", "DailyCap", "Active", "Source", "X"]])
    sh.invalidate_buckets_cache()
    ws_st = fake_ss.add_worksheet(S.BOT_STATE)
    ws_st.update("A1:C1", [["chat_id", "state", "updated"]])
    sh.invalidate_cashback_caches()

    import telegram_api as tg
    sent: list[str] = []

    async def _send(text, *a, **k):
        sent.append(text)
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(tg, "send_text", _send)
    monkeypatch.setattr(tg, "send_with_buttons", _send)
    for n in ("edit_message", "delete_message", "answer_callback"):
        monkeypatch.setattr(tg, n, _send)
    sh.add_account(account_id="ocb_card", name="OCB card", acc_type="credit", currency="VND",
                   source_keys=["noti_ocb:****1234"], credit_limit=20_000_000, statement_day=18, due_day=4)
    sh.invalidate_accounts_cache()
    return {"sent": sent}


def _live():
    return [r for r in sh._get_tx_rows() if len(r) > 7 and str(r[7]).strip() and not sh.is_cancelled(r)]


@pytest.mark.asyncio
async def test_a_purchase_then_its_cancellation_leaves_nothing_spent(world):
    import handlers.sepay as sepay
    now = datetime.now(TZ)
    stamp = now.strftime("%d/%m %H:%M")
    posted = now.strftime("%b %-d, %Y at %-I:%M %p")
    buy = parse_notification(_push(BUY.replace("12/12 01:23", stamp), posted_at=posted, received_at=now.isoformat()))
    cancel = parse_notification(_push(CANCEL.replace("12/12 01:23", stamp), posted_at=posted, received_at=now.isoformat()))

    assert (await sepay.handle_trusted_noti_transaction(buy)).status == "recorded"
    assert len(_live()) == 1
    assert (await sepay.handle_trusted_noti_transaction(cancel)).status == "cancellation"
    assert len(_live()) == 0, "the cancelled purchase still counts as spent"
