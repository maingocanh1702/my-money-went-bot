"""Security round 1: cashback learning (FT-030) and own-transfer auto-pairing (FT-031)."""
from datetime import datetime, timedelta

import pytest

import handlers.cashback as cb
import sheets as sh
from config import SHEETS as S
from handlers import own_transfer as ot
from tests.unit.test_own_transfer import TZ, _add, world  # noqa: F401  (fixture import)

PAYOO = "PAYOO*SIEUTHIABC_1234 TP HCM VN"


@pytest.fixture
def tx(world, monkeypatch):
    """One purchase row on the Transactions tab, its description as given; returns its row number."""
    async def _edit(*a, **k):
        return {"ok": True}

    monkeypatch.setattr(cb.tg, "edit_message", _edit)
    monkeypatch.setattr(cb.tg, "send_text", _edit)
    monkeypatch.setattr(cb, "_tg_card_view", _edit)
    sh.invalidate_cashback_caches()

    def _tx(description):
        ws = sh._sheet(S.TRANSACTIONS)
        row = _add(ws, 1, datetime.now(TZ), "Tiền ra", 150_000, "bank_a", "expense")
        ws.update_cell(row, 6, description)
        return row
    return _tx


# ── FT-030: what one tap teaches ─────────────────────────────────────────────

@pytest.mark.parametrize("description, broad, specific", [
    (PAYOO, "sieuthiabc", "sieuthiabc hcm"),
    ("VNP*SHOPABC", "shopabc", "shopabc"),
    ("MOMO*CGV CINEMAS HCM", "cgv", "cgv cinemas"),
    ("GOOGLE *YouTube", "youtube", "youtube"),
    ("THANH TOAN QR MOMO", "", ""),          # no merchant behind the gateway: nothing to learn
])
def test_ft030_the_gateway_is_never_the_learned_keyword(description, broad, specific):
    assert sh.extract_keyword_from_description(description) == broad
    assert sh.extract_keyword_from_description(description, specific=True) == specific


@pytest.mark.asyncio
async def test_ft030_no_cashback_behind_a_gateway_spares_its_other_merchants(tx):
    sh.add_mcc_map("bhx", "5411", "Siêu thị")
    await cb.handle_cashback_learn_callback(["cb", "learn", "no", str(tx(PAYOO))], 1)

    assert sh.is_mcc_excluded(PAYOO)                                  # the merchant itself: never asked again
    assert not sh.is_mcc_excluded("PAYOO*PHARMACITY_55 TP HCM VN")    # another Payoo merchant: still asked
    assert sh.resolve_mcc_or_exclusion("PAYOO*BHX_9272 TP THU DUC")["mcc_code"] == "5411"


@pytest.mark.asyncio
async def test_ft030_a_crafted_descriptor_cannot_exclude_the_brand_it_names(tx):
    await cb.handle_cashback_learn_callback(["cb", "learn", "no", str(tx("GRAB X SHOP 123"))], 1)

    assert sh.is_mcc_excluded("GRAB X SHOP 456")
    assert not sh.is_mcc_excluded("GRAB*SERVICE 123")
    assert not sh.is_mcc_excluded("GRAB FOOD 789")
    sh.add_mcc_map("grab", "4121", "Di chuyển")                       # the owner maps Grab later
    assert sh.resolve_mcc_or_exclusion("GRAB*SERVICE 123")["mcc_code"] == "4121"


@pytest.mark.asyncio
async def test_ft030_an_mcc_learned_behind_a_gateway_labels_only_that_merchant(tx):
    await cb.handle_cashback_learn_callback(["cb", "learn", "mcc", str(tx(PAYOO)), "5411"], 1)

    assert sh.match_mcc(PAYOO)["mcc_code"] == "5411"                  # the same merchant's next charge
    assert sh.match_mcc("PAYOO*PHARMACITY_55 TP HCM VN") is None


@pytest.mark.asyncio
async def test_ft030_wrong_cashback_excludes_that_merchant_not_its_namesakes(tx):
    sh.add_mcc_map("shopee", "5262", "Sàn TMĐT")
    await cb.handle_cashback_learn_callback(["cb", "learn", "wrong", str(tx("SHOPEE FOOD ORDER 456"))], 1)

    assert sh.resolve_mcc_or_exclusion("SHOPEE FOOD ORDER 789") is None
    assert sh.resolve_mcc_or_exclusion("SHOPEE FOODIE MART 1")["mcc_code"] == "5262"


@pytest.mark.asyncio
async def test_ft030_wrong_cashback_sticks_on_a_cake_descriptor(tx):
    """Bare, the learned "payoo bachhoaxanh" was no substring of "payoo*bachhoaxanh_9272 …": the tap did nothing."""
    sh.add_mcc_map("bachhoaxanh", "5411", "Siêu thị")
    bhx = "PAYOO*BACHHOAXANH_9272 TP THU DUC"
    await cb.handle_cashback_learn_callback(["cb", "learn", "wrong", str(tx(bhx))], 1)

    assert sh.resolve_mcc_or_exclusion(bhx) is None
    assert sh.resolve_mcc_or_exclusion("PAYOO*BACHHOAXANH_1111 TP HCM VN")["mcc_code"] == "5411"


def test_ft030_rows_learned_before_the_fix_still_match_as_substrings(fake_ss):
    """Old rows are bare text and keep today's meaning: nothing in the sheet is reinterpreted."""
    sh.add_mcc_exclusion("payoo", notes="declined from tx row 7")
    sh.add_mcc_map("shopee", "5262", "Sàn TMĐT")
    assert sh.is_mcc_excluded("PAYOO*ANYSHOP_1 TP HCM")
    assert sh.match_mcc("SHOPEE 2024123456 VN")["mcc_code"] == "5262"


@pytest.mark.asyncio
async def test_ft030_skip_keeps_the_whole_phrase_and_learned_rules_can_be_undone(tx):
    await cb.handle_cashback_mcc_input("skip circle k", {})
    assert sh.is_mcc_excluded("CIRCLE K 123")
    assert not sh.is_mcc_excluded("CIRCLEMART 1")                     # "skip circle k" used to skip "circle"

    row = tx("GRAB X SHOP 123")
    await cb.handle_cashback_learn_callback(["cb", "learn", "no", str(row)], 1)
    await cb.handle_cashback_mcc_input("unskip GRAB SHOP", {})
    assert not sh.is_mcc_excluded("GRAB X SHOP 123")

    await cb.handle_cashback_learn_callback(["cb", "learn", "mcc", str(row), "5411"], 1)
    assert '"GRAB SHOP"' in cb.mcc_pattern_overview_text()            # shown as stored, quotes and all
    await cb.handle_cashback_mcc_input("del GRAB SHOP", {})
    assert sh.match_mcc("GRAB X SHOP 123") is None


@pytest.mark.asyncio
async def test_ft030_a_learned_rule_is_re_pointed_by_its_bare_name(tx):
    """Not a bare twin that would tie with the learned row and lose."""
    await cb.handle_cashback_learn_callback(["cb", "learn", "mcc", str(tx("VNP*SHOPABC")), "5411"], 1)
    await cb.handle_cashback_mcc_input("SHOPABC 5812", {})
    assert sh.match_mcc("VNP*SHOPABC")["mcc_code"] == "5812"
    assert [m["pattern"] for m in sh.get_mcc_map(force_refresh=True)] == ['"shopabc"']


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["no", "wrong"])
async def test_ft030_a_tap_with_no_merchant_learns_nothing_and_says_so(tx, monkeypatch, action):
    """Nothing to remember, so "Sai CB" must not void a line the recompute would rebuild,
    nor reply that it was voided: the reply points at `skip` instead."""
    calls, replies = [], []
    monkeypatch.setattr(sh, "void_cashback_for_tx", lambda row: calls.append("void"))
    monkeypatch.setattr(sh, "recompute_cashback_for_tx", lambda row: calls.append("recompute"))

    async def _edit(message_id, text, *a, **k):
        replies.append(text)
    monkeypatch.setattr(cb.tg, "edit_message", _edit)

    await cb.handle_cashback_learn_callback(["cb", "learn", action, str(tx("THANH TOAN QR MOMO"))], 1)

    assert calls == [] and sh.get_mcc_exclusions() == []
    assert replies and "skip <pattern>" in replies[-1], replies


def test_ft030_the_key_does_not_depend_on_the_unicode_form():
    """Keys are stored in the sheet: NFC dropped "ử" and kept "à", NFD kept both."""
    import unicodedata
    name = "Cửa hàng Bách Hóa Xanh"
    nfc, nfd = (unicodedata.normalize(form, name) for form in ("NFC", "NFD"))
    for specific in (False, True):
        assert sh.extract_keyword_from_description(nfc, specific=specific) == \
            sh.extract_keyword_from_description(nfd, specific=specific)
    assert sh.extract_keyword_from_description(nfc, specific=True) == "cua hang"


@pytest.mark.parametrize("description", [
    "Giao dịch TCB", "Giao dịch Cake", "Giao dịch OCB", "Giao dịch",
    "Thanh toán thẻ qua ECOM", "Thanh toán POS", "Hang Seng transfer", "Không có mô tả",
])
def test_ft030_a_parsers_stand_in_for_a_missing_memo_names_no_merchant(description):
    assert sh.extract_keyword_from_description(description) == ""
    assert sh.extract_keyword_from_description(description, specific=True) == ""


@pytest.mark.parametrize("description, broad, specific", [
    ("Giao dich Highlands", "highlands", "highlands"),
    ("GIAO DICH HIGHLANDS COFFEE", "highlands", "highlands coffee"),
])
def test_ft030_a_leading_giao_dich_is_skipped_like_thanh_toan(description, broad, specific):
    assert sh.extract_keyword_from_description(description) == broad
    assert sh.extract_keyword_from_description(description, specific=True) == specific


@pytest.mark.asyncio
@pytest.mark.parametrize("description", ["Giao dịch Cake", "Thanh toán thẻ qua ECOM"])
async def test_ft030_one_tap_on_a_memo_less_purchase_reaches_no_other(tx, description):
    await cb.handle_cashback_learn_callback(["cb", "learn", "no", str(tx(description))], 1)
    assert sh.get_mcc_exclusions() == []
    assert not sh.is_mcc_excluded(description)                       # the next one like it
    assert not sh.is_mcc_excluded("Giao dịch TCB")


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ['skip "circle k"', "skip \u201ccircle k\u201d"])
async def test_ft030_a_quoted_skip_is_the_phrase_not_a_literal(tx, typed):
    await cb.handle_cashback_mcc_input(typed, {})
    assert sh.is_mcc_excluded("CIRCLE K 123")
    await cb.handle_cashback_mcc_input("un" + typed, {})
    assert not sh.is_mcc_excluded("CIRCLE K 123")


@pytest.mark.asyncio
async def test_ft030_ren_reaches_a_learned_rule(tx):
    await cb.handle_cashback_learn_callback(["cb", "learn", "mcc", str(tx(PAYOO)), "5411"], 1)
    await cb.handle_cashback_mcc_input('ren "sieuthiabc hcm" sieuthiabc', {})
    # The owner's own (bare) rule now: every branch, not the one the tap came from.
    assert sh.match_mcc("PAYOO*SIEUTHIABC_5678 TP HN")["mcc_code"] == "5411"


@pytest.mark.asyncio
async def test_ft030_ren_with_more_than_two_names_changes_nothing(tx, monkeypatch):
    """Quotes forgotten: "ren sieuthiabc hn sieuthiabc" renamed sieuthiabc to "hn"."""
    from i18n.core import t
    sent = []

    async def _send(text, *a, **k):
        sent.append(text)
    monkeypatch.setattr(cb.tg, "send_text", _send)
    sh.add_mcc_map("sieuthiabc", "5411", "Siêu thị")

    await cb.handle_cashback_mcc_input("ren sieuthiabc hn sieuthiabc", {})

    assert sent == [t("cb.mcc_ren_need_input")] and '"' in sent[0]   # usage, with the quoting hint
    assert sh.match_mcc("CIRCLE K 123 TP HN VN") is None
    assert sh.match_mcc(PAYOO)["mcc_code"] == "5411"


# ── FT-031: a payback is not a move between own accounts ─────────────────────

def _leg(ws, n, when, kind, account, ltype, memo):
    row = _add(ws, n, when, kind, 150_000, account, ltype)
    ws.update_cell(row, 6, memo)
    return row


def test_ft031_a_same_amount_payback_minutes_after_a_purchase_stays_income(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    out = _leg(ws, 1, now, "Tiền ra", "bank_a", "expense", PAYOO)
    inc = _leg(ws, 2, now + timedelta(minutes=5), "Tiền vào", "bank_b", "income", "TRAN THI B chuyen tien")

    assert ot.auto_pair(inc) is None
    rows = ws.get_all_values()
    assert rows[out - 1][17] == "expense" and rows[inc - 1][17] == "income"


def test_ft031_a_real_move_recorded_minutes_apart_is_paired_with_the_button(world):
    ws = sh._sheet(S.TRANSACTIONS)
    now = datetime.now(TZ)
    out = _leg(ws, 1, now, "Tiền ra", "bank_a", "expense", "NGUYEN VAN A chuyen tien")
    inc = _leg(ws, 2, now + timedelta(minutes=5), "Tiền vào", "bank_b", "income", "NGUYEN VAN A chuyen tien")

    assert ot.auto_pair(inc) is None                                  # no longer guessed ...
    o = ot.apply_outgoing_as_transfer(out)                            # ... one tap, as before auto-pairing
    assert o.status == "paired" and o.partner_row == inc


# ── FT-030 on Zalo: the numbered learn flow stores the same exact merchant key ──

@pytest.mark.asyncio
async def test_zalo_learn_flows_store_the_exact_merchant_not_the_gateway(monkeypatch):
    import main

    stored = []
    monkeypatch.setattr(main.sh, "get_transaction_row", lambda row: ["", "", "", "", "", "PAYOO*SIEUTHIABC HCM VN"])
    monkeypatch.setattr(main.sh, "add_mcc_exclusion", lambda pattern, notes="": stored.append(("excl", pattern)))
    monkeypatch.setattr(main.sh, "add_mcc_map", lambda **kw: stored.append(("map", kw["pattern"])) or True)
    monkeypatch.setattr(main.sh, "recompute_cashback_for_tx", lambda row: {"lines": []})
    monkeypatch.setattr(main.sh, "clear_state", lambda key: None)

    async def quiet(*_a, **_k):
        return None
    monkeypatch.setattr(main, "_zalo_send", quiet)

    rules = [{"mcc": "5411", "name": "Grocery"}]
    await main._zalo_handle_cb_learn_mcc("chat-1", "0", {"row_num": 7, "rules": rules}, "zalo:chat-1")
    await main._zalo_handle_cb_learn_mcc("chat-1", "1", {"row_num": 7, "rules": rules}, "zalo:chat-1")

    assert stored and all(p.startswith('"') and "payoo" not in p for _, p in stored), stored
