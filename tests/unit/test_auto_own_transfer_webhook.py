"""End to end: a move between two own accounts is recognised without a button."""
import pytest
from freezegun import freeze_time

import handlers.sepay as sepay
import sheets as sh
from config import SHEETS as S

FROZEN = "2026-05-25 07:05:00"
HEADER = [
    "ID", "Date", "C", "D", "E", "Description", "Type", "Amount", "Ref",
    "Cumulative", "Bucket", "Sub", "IsDaily", "Confirmed", "Month",
    "Currency", "account_id", "ledger_tx_type", "linked_tx_row",
    "ledger_applied", "account_source_key",
]
TCB, TPB = "1900123456", "1903888777"


@pytest.fixture
def world(fake_ss, monkeypatch):
    fake_ss.add_worksheet(S.TRANSACTIONS).update("A1:U1", [HEADER])
    fake_ss.add_worksheet(S.BOT_STATE).update("A1:C1", [["chat_id", "state", "ts"]])
    bc = fake_ss.add_worksheet(S.BUDGET_CONFIG)
    bc.update("A1:F1", [["Month", "Bucket ID", "Name", "Allocated", "Daily Cap", "Active"]])
    bc.update("A2:F2", [["2026-05", "food", "🍕 Food", 0, "", "TRUE"]])
    sh._buckets_cache.clear()
    sh._ensure_accounts_tab()
    sh._ensure_ledger_tab()
    for aid, name, key in (("bank_tcb", "Techcombank 6789", TCB), ("bank_tpb", "TPB 2601", TPB)):
        sh.add_account(account_id=aid, name=name, acc_type="bank", currency="VND",
                       source_keys=[f"sepay:{key}"], starting_balance=0)
    sh.invalidate_accounts_cache()
    sent = {"text": [], "buttons": []}

    async def _text(text, chat_id=None):
        sent["text"].append(text)

    async def _buttons(text, buttons, chat_id=None):
        sent["buttons"].append((text, buttons))

    monkeypatch.setattr(sepay.tg, "send_text", _text)
    monkeypatch.setattr(sepay.tg, "send_with_buttons", _buttons)
    return sent


def _payload(kind, ref, number, amount=2_000, when="2026-05-25 14:00:00"):
    return {"transferType": kind, "transferAmount": amount, "content": "chuyen tien",
            "referenceCode": ref, "accountNumber": number, "transactionDate": when}


def _types():
    return [(r[6], r[17], r[18]) for r in sh._sheet(S.TRANSACTIONS).get_all_values()[1:]]


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_outgoing_first_then_incoming_pairs_and_offers_undo(world):
    await sepay.handle_sepay_webhook(_payload("out", "A1", TCB))
    assert any("Khoản này thuộc mục nào" in b[0] for b in world["buttons"])  # picker shown
    world["buttons"].clear()

    await sepay.handle_sepay_webhook(_payload("in", "A2", TPB))
    assert _types() == [("Tiền ra", "transfer", "3"), ("Tiền vào", "transfer", "2")]
    text, kb = world["buttons"][-1]
    assert "Techcombank 6789" in text and "TPB 2601" in text
    assert kb[0][0]["callback_data"] == "xu_2"          # points at the outgoing leg


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_incoming_first_then_outgoing_skips_the_category_picker(world):
    await sepay.handle_sepay_webhook(_payload("in", "B1", TPB))
    await sepay.handle_sepay_webhook(_payload("out", "B2", TCB))
    assert _types() == [("Tiền vào", "transfer", "3"), ("Tiền ra", "transfer", "2")]
    assert not any("Khoản này thuộc mục nào" in b[0] for b in world["buttons"])
    assert world["buttons"][-1][1][0][0]["callback_data"] == "xu_3"


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_different_amounts_stay_income_and_spending(world):
    await sepay.handle_sepay_webhook(_payload("out", "C1", TCB, amount=2_000))
    await sepay.handle_sepay_webhook(_payload("in", "C2", TPB, amount=5_000))
    assert [t[1] for t in _types()] == ["expense", "income"]


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_a_real_income_from_outside_the_tracked_accounts_is_untouched(world):
    await sepay.handle_sepay_webhook(_payload("out", "D1", TCB))
    await sepay.handle_sepay_webhook(_payload("in", "D2", "7777777777"))   # unknown account
    assert [t[1] for t in _types()] == ["expense", "income"]


# ── the outgoing half already asked "which category?" ─────────────────────────
@pytest.fixture
def picker_world(world, monkeypatch):
    edits = []

    async def _buttons(text, buttons, chat_id=None):
        world["buttons"].append((text, buttons))
        return {"ok": True, "result": {"message_id": 777}}

    async def _edit(message_id, text, chat_id=None, inline_keyboard=None):
        edits.append((message_id, text, inline_keyboard))

    monkeypatch.setattr(sepay.tg, "send_with_buttons", _buttons)
    monkeypatch.setattr(sepay.tg, "edit_message", _edit)
    return edits


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_the_stale_category_picker_is_taken_down_when_the_pair_forms(world, picker_world):
    await sepay.handle_sepay_webhook(_payload("out", "A1", TCB))
    assert sh.get_state(sepay.CHAT_ID)["step"] == "await_parent"
    assert sh.get_state(sepay.CHAT_ID)["picker_msg_id"] == 777

    await sepay.handle_sepay_webhook(_payload("in", "B1", TPB, when="2026-05-25 14:01:00"))

    # The picker message was edited into a plain note and lost its buttons ...
    assert len(picker_world) == 1
    msg_id, text, keyboard = picker_world[0]
    assert msg_id == 777 and keyboard == []
    assert "Không cần chọn mục" in text
    # ... and the flow state no longer waits for a category for that row.
    assert (sh.get_state(sepay.CHAT_ID) or {}).get("step") in (None, "")
    # The Undo notice is still sent.
    assert any("tự nhận diện" in b[0] for b in world["buttons"])


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_queued_transactions_survive_retiring_the_picker(world, picker_world):
    await sepay.handle_sepay_webhook(_payload("out", "A1", TCB))
    state = sh.get_state(sepay.CHAT_ID)
    queued = {"row_num": 999, "amount": 1, "currency": "VND", "description": "x",
              "tx_direction": "out", "tx_date": "2026-05-25"}
    sh.set_state(sepay.CHAT_ID, {**state, "pending_tx_queue": [queued]})

    await sepay.handle_sepay_webhook(_payload("in", "B1", TPB, when="2026-05-25 14:01:00"))

    after = sh.get_state(sepay.CHAT_ID)
    assert after.get("pending_tx_queue") == [queued]
    assert after.get("step") in (None, "")
    assert any("1" in t and "/pending" in t for t in world["text"])


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_a_picker_for_a_different_row_is_left_alone(world, picker_world):
    await sepay.handle_sepay_webhook(_payload("out", "A1", TCB, amount=7_000))
    await sepay.handle_sepay_webhook(_payload("out", "C1", TCB, amount=2_000,
                                              when="2026-05-25 14:00:30"))
    # amount 7000 picker is live, 2000 was queued behind it; now 2000 arrives as income elsewhere
    await sepay.handle_sepay_webhook(_payload("in", "B1", TPB, amount=2_000,
                                              when="2026-05-25 14:01:00"))
    state = sh.get_state(sepay.CHAT_ID)
    assert state["step"] == "await_parent" and state["amount"] == 7_000
    assert state.get("pending_tx_queue") == []          # the paired one left the queue
    assert picker_world == []                            # the live picker was not edited


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_retiring_the_picker_drops_the_paired_row_from_the_queue(world, picker_world):
    """Review of FT-017: with the paired row as the queue's only item, `kept` was
    empty, nothing was written, and clear_state carried the old queue over."""
    await sepay.handle_sepay_webhook(_payload("out", "A1", TCB))
    state = sh.get_state(sepay.CHAT_ID)
    itself = {"row_num": state["row_num"], "amount": 1, "currency": "VND", "description": "x",
              "tx_direction": "out", "tx_date": "2026-05-25"}
    sh.set_state(sepay.CHAT_ID, {**state, "pending_tx_queue": [itself]})

    await sepay.handle_sepay_webhook(_payload("in", "B1", TPB, when="2026-05-25 14:01:00"))

    after = sh.get_state(sepay.CHAT_ID) or {}
    assert not after.get("pending_tx_queue")
    assert after.get("step") in (None, "")
