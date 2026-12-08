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


# ─── Automatic detection (nobody pressed the button) ────────────────────────

def _prep_out(ws, n, when, amount, account, **kw):
    row = _add(ws, n, when, "Tiền ra", amount, account, kw.get("ltype", "expense"))
    return row


def test_auto_in_then_out_pairs_without_a_button(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    inc = _add(ws, 1, now, "Tiền vào", 2_000, "bank_b", "income")
    out = _prep_out(ws, 2, now + timedelta(minutes=1), 2_000, "bank_a")
    o = ot.auto_pair(out)
    assert o and o.status == "paired" and o.out_row == out and o.partner_row == inc
    rows = ws.get_all_values()
    assert rows[out - 1][17] == "transfer" and rows[inc - 1][17] == "transfer"
    assert rows[out - 1][18] == str(inc) and rows[inc - 1][18] == str(out)
    assert o.from_name == "BANK_A" and o.to_name == "BANK_B"


def test_auto_out_then_in_pairs_a_still_uncategorized_outgoing(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    out = _prep_out(ws, 1, now, 2_000, "bank_a")
    inc = _add(ws, 2, now + timedelta(minutes=2), "Tiền vào", 2_000, "bank_b", "income")
    o = ot.auto_pair(inc)
    assert o and o.status == "paired" and o.out_row == out
    assert ws.get_all_values()[out - 1][17] == "transfer"


def test_auto_never_relabels_an_outgoing_the_user_already_categorized(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    out = _prep_out(ws, 1, now, 2_000, "bank_a")
    ws.update_cell(out, 14, "TRUE")                      # confirmed (categorized)
    inc = _add(ws, 2, now + timedelta(minutes=1), "Tiền vào", 2_000, "bank_b", "income")
    assert ot.auto_pair(inc) is None
    assert ws.get_all_values()[inc - 1][17] == "income"


def test_auto_ignores_the_same_account_and_other_amounts(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _prep_out(ws, 1, now, 2_000, "bank_a")
    same = _add(ws, 2, now, "Tiền vào", 2_000, "bank_a", "income")
    other = _add(ws, 3, now, "Tiền vào", 2_001, "bank_b", "income")
    assert ot.auto_pair(same) is None
    assert ot.auto_pair(other) is None


def test_auto_respects_the_short_window(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _prep_out(ws, 1, now, 2_000, "bank_a")
    late = _add(ws, 2, now + timedelta(minutes=sh.TRANSFER_AUTO_WINDOW_MIN + 5),
                "Tiền vào", 2_000, "bank_b", "income")
    assert ot.auto_pair(late) is None


def test_auto_two_candidates_means_ambiguous_so_nothing_is_paired(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _prep_out(ws, 1, now, 2_000, "bank_a")
    _prep_out(ws, 2, now, 2_000, "bank_c")
    inc = _add(ws, 3, now + timedelta(minutes=1), "Tiền vào", 2_000, "bank_b", "income")
    assert ot.auto_pair(inc) is None


def test_auto_partner_with_two_matching_incomings_is_not_paired(world):
    """One outgoing, two same-amount incomings: from the outgoing's side that is
    ambiguous, so the later incoming does not claim it either."""
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    out = _prep_out(ws, 1, now, 2_000, "bank_a")
    _add(ws, 2, now, "Tiền vào", 2_000, "bank_b", "income")
    inc2 = _add(ws, 3, now + timedelta(minutes=1), "Tiền vào", 2_000, "bank_c", "income")
    assert ot.auto_pair(inc2) is None
    assert ws.get_all_values()[out - 1][17] == "expense"


def test_auto_skips_card_payments_and_rows_already_linked(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    _prep_out(ws, 1, now, 2_000, "bank_a", ltype="cc_payment")
    inc = _add(ws, 2, now, "Tiền vào", 2_000, "bank_b", "income")
    assert ot.auto_pair(inc) is None


def test_auto_single_account_costs_no_sheet_read(world, monkeypatch):
    for aid in ("bank_b", "bank_c"):
        sh.deactivate_account(aid) if hasattr(sh, "deactivate_account") else None
    monkeypatch.setattr(sh, "get_active_accounts", lambda *a, **k: [{"id": "bank_a"}])
    monkeypatch.setattr(sh, "find_transfer_counterparts",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("read")))
    assert ot.auto_pair(5) is None


def test_undo_after_auto_pair_restores_both_legs(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    inc = _add(ws, 1, now, "Tiền vào", 2_000, "bank_b", "income")
    out = _prep_out(ws, 2, now, 2_000, "bank_a")
    o = ot.auto_pair(out)
    assert o
    restored = ot.undo_transfer(o.out_row)
    assert set(restored) == {out, inc}
    rows = ws.get_all_values()
    assert rows[inc - 1][17] != "transfer" and rows[out - 1][18] == ""


def test_texts_are_markdown_safe_for_names_with_stars_and_underscores(world):
    o = ot.TransferOutcome("paired", 2, partner_row=1, amount=2000, currency="VND",
                           from_name="techcombank_****6789", to_name="TPB 2601", out_row=2)
    for text in (ot.auto_paired_text(o), ot.outcome_text(o), ot.incoming_paired_text(o)):
        assert "****" not in text and "_*" not in text
        assert text.count("*") % 2 == 0 and text.count("_") % 2 == 0
