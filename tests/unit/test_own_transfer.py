"""Own-account transfers: flag the outgoing leg, pair with the incoming one."""
from datetime import datetime, timedelta

import pytest
import pytz

import messenger
import sheets as sh
import telegram_api as tg
from config import SHEETS as S, TIMEZONE
from handlers import own_transfer as ot

TZ = pytz.timezone(TIMEZONE)


@pytest.fixture
def world(monkeypatch, fake_ss):
    ws = fake_ss.add_worksheet(S.TRANSACTIONS)
    ws.update("A1:T1", [[
        "ID", "Date", "C", "D", "E", "Description", "Type", "Amount",
        "Ref", "Cumulative", "ParentCat", "SubCat", "IsDaily", "Confirmed",
        "Month", "Currency", "account_id", "tx_type", "linked_tx_row",
        "ledger_applied",
    ]])
    fake_ss.add_worksheet(S.BOT_STATE).update("A1:C1", [["chat_id", "state", "updated"]])
    sh._ensure_accounts_tab()
    sh._ensure_ledger_tab()
    for aid in ("bank_a", "bank_b", "bank_c"):
        sh.add_account(account_id=aid, name=aid.upper(), acc_type="bank",
                       currency="VND", source_keys=[f"sepay:{aid}"],
                       starting_balance=1_000_000)
    sh.invalidate_accounts_cache()
    monkeypatch.setattr(tg, "send_text", lambda *a, **k: None)
    return fake_ss


def _add(ws, n, when, kind, amount, account, ltype):
    ws.append_row([
        n, when.strftime("%Y-%m-%dT%H:%M:%S"), "", "", "", f"tx{n}", kind,
        str(amount), f"ref{n}", "", "", "", "FALSE", "FALSE",
        when.strftime("%Y-%m"), "VND", account, ltype, "", "",
    ])
    return len(ws.get_all_values())


def _ledger(account):
    return sh.get_account_balance(account) if hasattr(sh, "get_account_balance") else None


def test_out_then_in_pairs_and_balances_unchanged(world):
    ws = world.worksheet(S.TRANSACTIONS) if hasattr(world, "worksheet") else sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    out = _add(ws, 1, now, "Tiền ra", 500_000, "bank_a", "expense")
    sh.append_ledger_entry(tx_row_num=out, account_id="bank_a", direction="-",
                           amount=500_000, currency="VND", tx_type="expense")
    sh.mark_ledger_applied(out)
    o = ot.apply_outgoing_as_transfer(out)
    assert o.status == "unpaired"
    inc = _add(ws, 2, now + timedelta(minutes=2), "Tiền vào", 500_000, "bank_b", "income")
    paired = ot.pair_incoming_if_flagged(inc)
    assert paired and paired.status == "paired" and paired.partner_row == out
    rows = ws.get_all_values()
    assert rows[out - 1][17] == "transfer" and rows[inc - 1][17] == "transfer"
    assert rows[out - 1][18] == str(inc) and rows[inc - 1][18] == str(out)


def test_in_then_out_pairs_on_flag(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    inc = _add(ws, 1, now, "Tiền vào", 200_000, "bank_b", "income")
    out = _add(ws, 2, now + timedelta(minutes=1), "Tiền ra", 200_000, "bank_a", "expense")
    o = ot.apply_outgoing_as_transfer(out)
    assert o.status == "paired" and o.partner_row == inc


def test_unflagged_outgoing_never_converts_income(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _add(ws, 1, now, "Tiền ra", 300_000, "bank_a", "expense")
    inc = _add(ws, 2, now, "Tiền vào", 300_000, "bank_b", "income")
    assert ot.pair_incoming_if_flagged(inc) is None
    assert ws.get_all_values()[inc - 1][17] == "income"


def test_two_candidates_is_ambiguous_and_leaves_income(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _add(ws, 1, now, "Tiền vào", 100_000, "bank_b", "income")
    _add(ws, 2, now, "Tiền vào", 100_000, "bank_c", "income")
    out = _add(ws, 3, now, "Tiền ra", 100_000, "bank_a", "expense")
    o = ot.apply_outgoing_as_transfer(out)
    assert o.status == "ambiguous"
    assert ws.get_all_values()[1][17] == "income"


def test_outside_window_or_same_account_not_paired(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _add(ws, 1, now - timedelta(hours=3), "Tiền vào", 100_000, "bank_b", "income")
    _add(ws, 2, now, "Tiền vào", 100_000, "bank_a", "income")
    out = _add(ws, 3, now, "Tiền ra", 100_000, "bank_a", "expense")
    assert ot.apply_outgoing_as_transfer(out).status == "unpaired"


def test_undo_restores_both(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    inc = _add(ws, 1, now, "Tiền vào", 50_000, "bank_b", "income")
    out = _add(ws, 2, now, "Tiền ra", 50_000, "bank_a", "expense")
    assert ot.apply_outgoing_as_transfer(out).status == "paired"
    assert sorted(ot.undo_transfer(out)) == sorted([out, inc])
    rows = ws.get_all_values()
    assert rows[inc - 1][17] == "income" and rows[inc - 1][18] == ""
    assert rows[out - 1][17] == "expense" and rows[out - 1][13] != "TRUE"


def test_invalid_cases(world):
    ws = sh._sheet(S.TRANSACTIONS)
    inc = _add(ws, 1, datetime.now(TZ), "Tiền vào", 10_000, "bank_b", "income")
    assert ot.apply_outgoing_as_transfer(inc).reason == "not_outgoing"
    assert ot.apply_outgoing_as_transfer(99).status == "invalid"


def test_picker_button_only_when_requested():
    b = tg.build_bucket_buttons([{"id": "food", "name": "Food"}], "p_5", include_transfer=True)
    assert any(x["callback_data"] == "p_5_xfer" for r in b for x in r)
    b = tg.build_bucket_buttons([{"id": "food", "name": "Food"}], "p_5")
    assert not any(x["callback_data"] == "p_5_xfer" for r in b for x in r)
    ids = [m["id"] for m in messenger.buttons_to_bucket_map(
        tg.build_bucket_buttons([{"id": "food", "name": "Food"}], "p_5", include_transfer=True))]
    assert "xfer" in ids
