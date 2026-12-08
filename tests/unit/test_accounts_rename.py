"""/accounts rename <slug> <name> — display name only, cache refreshed at once."""
import pytest

import main
import messenger
import sheets as sh
import telegram_api as tg
from handlers import accounts as acc_handlers

ZALO_CHAT = "9990001112223"


@pytest.fixture
def world(monkeypatch, fake_ss):
    from config import SHEETS as S
    fake_ss.add_worksheet(S.BOT_STATE).update("A1:C1", [["chat_id", "state", "ts"]])
    sh._ensure_accounts_tab()
    sh.add_account(account_id="bank_6789", name="Techcombank 1900123456",
                   acc_type="bank", currency="VND",
                   source_keys=["sepay:1900123456"], starting_balance=0)
    sh.invalidate_accounts_cache()
    sent = {"telegram": [], "zalo": []}

    async def _tg(text, chat_id=None):
        sent["telegram"].append(text)

    async def _zalo(recipient_id, text):
        sent["zalo"].append(text)

    monkeypatch.setattr(tg, "send_text", _tg)
    monkeypatch.setattr(messenger, "_zalo_send_text", _zalo)
    return sent


@pytest.mark.asyncio
async def test_rename_updates_sheet_cache_and_keeps_id(world):
    sh.get_active_accounts()          # warm the cache with the old name
    await acc_handlers.cmd_accounts("/accounts rename bank_6789 Techcombank •••• 6789")
    acc = sh.find_account_by_id("bank_6789")
    assert acc["name"] == "Techcombank •••• 6789"
    assert acc["source_keys"] == ["sepay:1900123456"]
    assert "Techcombank 1900123456 → Techcombank •••• 6789" in world["telegram"][-1]


@pytest.mark.asyncio
async def test_rename_unknown_slug_and_usage(world):
    await acc_handlers.cmd_accounts("/accounts rename nope Something")
    assert "không tồn tại" in world["telegram"][-1]
    await acc_handlers.cmd_accounts("/accounts rename bank_6789")
    assert "Usage" in world["telegram"][-1]
    assert sh.find_account_by_id("bank_6789")["name"] == "Techcombank 1900123456"


@pytest.mark.asyncio
async def test_rename_rejects_long_name(world):
    await acc_handlers.cmd_accounts("/accounts rename bank_6789 " + "x" * 61)
    assert "60" in world["telegram"][-1]
    assert sh.find_account_by_id("bank_6789")["name"] == "Techcombank 1900123456"


@pytest.mark.asyncio
async def test_zalo_rename(world):
    await main._zalo_cmd_accounts(ZALO_CHAT, "/accounts rename bank_6789 TCB 6789", f"zalo:{ZALO_CHAT}")
    assert sh.find_account_by_id("bank_6789")["name"] == "TCB 6789"
    assert world["zalo"]


@pytest.mark.parametrize("lang", ["vi", "en"])
def test_transfer_and_account_texts_follow_language(lang, monkeypatch):
    from handlers import own_transfer as ot
    from i18n import core
    monkeypatch.setattr(core, "_lang_cache", lang)
    o = ot.TransferOutcome("paired", 5, partner_row=6, amount=2000, currency="VND",
                           from_name="A", to_name="B")
    label = "Transfer between my accounts" if lang == "en" else "Chuyển tiền giữa các tài khoản"
    assert label in ot.outcome_text(o)
    assert label in tg.transfer_button_text()
    for status in ("unpaired", "ambiguous"):
        o.status = status
        assert label in ot.outcome_text(o)
    assert ("Paired" if lang == "en" else "Đã ghép") in ot.incoming_paired_text(o)
    for reason in ("cancelled", "already_internal", "not_outgoing", "row_not_found"):
        assert ot.invalid_text(ot.TransferOutcome("invalid", 1, reason=reason))


def test_every_new_key_exists_in_both_languages():
    from i18n.en import STRINGS as EN
    from i18n.vi import STRINGS as VI
    keys = [k for k in VI if k.startswith(("xfer.", "acct.", "report.cc_pay"))]
    assert keys and all(k in EN for k in keys)
    assert not [k for k in EN if k not in VI]
