"""Every transaction notification says which account the transaction belongs to."""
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
    sh.add_account(account_id="bank_main", name="Bank Main", acc_type="bank",
                   currency="VND", source_keys=["sepay:1900123456"],
                   starting_balance=0)
    sh.invalidate_accounts_cache()
    sent = []

    async def _text(text, chat_id=None):
        sent.append(text)

    async def _buttons(text, buttons, chat_id=None):
        sent.append(text)

    monkeypatch.setattr(sepay.tg, "send_text", _text)
    monkeypatch.setattr(sepay.tg, "send_with_buttons", _buttons)
    return sent


def _payload(kind, ref, number="1900123456"):
    return {"transferType": kind, "transferAmount": 120_000,
            "content": "ABC", "referenceCode": ref, "accountNumber": number,
            "transactionDate": "2026-05-25 14:00:00"}


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_income_names_the_account(world):
    await sepay.handle_sepay_webhook(_payload("in", "FT1"))
    msg = next(t for t in world if "vừa vào tài khoản" in t)
    assert "🏦 Bank Main" in msg


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_outgoing_picker_names_the_account(world):
    await sepay.handle_sepay_webhook(_payload("out", "FT2"))
    msg = next(t for t in world if "Khoản này thuộc mục nào" in t)
    assert "🏦 Bank Main" in msg


@freeze_time(FROZEN)
@pytest.mark.asyncio
async def test_unknown_account_is_labelled_not_blank(world):
    await sepay.handle_sepay_webhook(_payload("out", "FT3", number="7777777777"))
    msg = next(t for t in world if "Khoản này thuộc mục nào" in t)
    assert "🏦 chưa xác định" in msg
