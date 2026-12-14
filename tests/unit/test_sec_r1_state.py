"""Security round 1, slice U: Bot State, the pending queue and stale buttons.

FT-012 (MSG-4): an old picker or confirm button acted on whatever the row and
the state were by then. FT-017 (ML-8, ML-9, ML-12, MSG-8): pending_tx_queue
overflowed its Bot State cell and was dropped by flow starters, crons, the
daily recap and read-modify-writes across awaits. FT-028 (MSG-9, MSG-10):
/manage sub-category callbacks and callback_data length. FT-042 (SH-4):
update_bucket wrote formatted values back. All over the in-memory fake
spreadsheet; nothing leaves the machine.
"""
import json
from datetime import datetime, timedelta

import pytest
import pytz

import handlers.sepay as sepay
import sheets as sh
import telegram_api as tg
from config import CHAT_ID, SHEETS as S
from i18n.core import t
from tests.conftest import FakeWorksheet
from tests.unit.test_noti_webhook import (  # noqa: F401  (fixtures)
    bot, fake_world, now_vn, seed_tcb, transactions,
)
from tests.unit.test_phase1_sepay_flow import _seed_account
from tests.unit.test_sepay_event_identity import _payload

TZ = pytz.timezone("Asia/Ho_Chi_Minh")


def _sepay_out(n, content="WINMART HOMYLAND"):
    """A debit on the TCB account `_tcb_world` onboards (as in the ML PoCs)."""
    return {"id": 660000 + n, "gateway": "Techcombank",
            "transactionDate": (now_vn() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"),
            "accountNumber": "1903999888", "transferType": "out",
            "transferAmount": 10_000 + n, "content": content,
            "referenceCode": f"FT26348{n:07d}"}


def _tcb_world():
    seed_tcb("1111")
    sh.add_source_key_to_account("tcb_1111", "sepay:1903999888")
    sh.invalidate_accounts_cache()


def _queue_rows():
    return [q["row_num"] for q in (sh.get_state(CHAT_ID) or {}).get("pending_tx_queue") or []]


def _stored_state(chat_id=CHAT_ID):
    """The Bot State cell as the sheet holds it, not the in-process cache."""
    for r in sh._sheet(S.BOT_STATE).get_all_values()[1:]:
        if r[0] == str(chat_id):
            return json.loads(r[1])
    return None


def _sub_tab(ss, *subs):
    ws = ss.add_worksheet(S.SUBCATEGORY)
    ws.update("A1:D1", [["bucket", "key", "label", "active"]])
    for i, (bucket, key, label) in enumerate(subs, start=2):
        ws.update(f"A{i}:D{i}", [[bucket, key, label, "TRUE"]])
    return ws


# ─── FT-012: stale buttons ───────────────────────────────────────────────────

@pytest.mark.parametrize("since", ["transfer", "cancelled"])
async def test_an_old_parent_picker_cannot_file_a_transfer_leg_or_cancelled_row(fake_world, monkeypatch, since):
    import handlers.transaction as txm
    _seed_account()
    await sepay.handle_sepay_webhook(_payload(sepay_id=88001, desc="CK DEN TK KHAC", amount=50000, tx_type="out"))
    month = sh.fmt_month(datetime.now(TZ))
    if since == "transfer":
        sh.mark_transfer_leg(2)                              # row 2 became a transfer leg
    else:
        sh.set_transaction_cancelled(2, "2026-12-14T10:00:00+07:00")
    _sub_tab(fake_world)
    sh._invalidate_tx_rows_cache()
    before = sh.get_transaction_row(2)[10:14]
    spent = sh.get_bucket_status("daily_spending", month)["spent"]
    edits = []

    async def _edit(mid, text, chat_id=None, inline_keyboard=None):
        edits.append(inline_keyboard)
    monkeypatch.setattr(tg, "edit_message", _edit)

    await txm.handle_parent_selected("p_2_daily_spending".split("_"), 1)   # the old picker's button

    sh._invalidate_tx_rows_cache()
    assert sh.get_transaction_row(2)[10:14] == before        # K..N untouched
    assert sh.get_bucket_status("daily_spending", month)["spent"] == spent
    assert edits == [[]]                                     # the stale picker loses its buttons


async def test_an_old_sub_picker_files_the_row_under_its_own_parent(fake_world):
    import handlers.transaction as txm
    _seed_account()
    await sepay.handle_sepay_webhook(_payload(sepay_id=88002, desc="HIGHLANDS", amount=45000, tx_type="out"))
    _sub_tab(fake_world, ("daily_spending", "coffee", "Coffee"))
    # Row 2's parent was picked as daily_spending; a later flow for another row
    # put "subscription" into the state. The owner then taps row 2's OLD sub button.
    sh.finalize_transaction(2, "daily_spending", "")
    other_flow = {"step": "await_sub", "row_num": 99, "parent_category": "subscription"}
    sh.set_state(CHAT_ID, other_flow)

    await txm.handle_sub_selected("s_2_coffee".split("_"), 1)

    sh._invalidate_tx_rows_cache()
    row = sh.get_transaction_row(2)
    assert (row[10], row[11]) == ("daily_spending", "Coffee")
    state = sh.get_state(CHAT_ID)
    assert {k: state.get(k) for k in other_flow} == other_flow   # row 99's flow is still open


async def test_an_older_assign_confirm_cannot_apply_the_latest_preview(fake_world, monkeypatch):
    from handlers import accounts
    sh._sheet(S.TRANSACTIONS).update("A2:T2", [[
        "", "2026-12-01T10:00:00", "", "", "", "x", "Tiền ra", "9000", "R2", "0",
        "", "", "FALSE", "FALSE", "2026-12", "VND", "", "expense", "", "FALSE",
    ]])
    edits = []

    async def _edit(mid, text, *a, **k):
        edits.append(text)
    monkeypatch.setattr(tg, "edit_message", _edit)
    # Previewed bank_main, then cake_main: the bank_main button is still on screen.
    sh.set_state(CHAT_ID, {"step": "await_assign_confirm", "assign_slug": "cake_main", "assign_rows": [2]})

    await accounts.handle_assign_callback("asg_yes_bank_main".split("_"), 5)
    assert sh.get_transaction_row(2)[16] == ""
    assert edits == [t("accounts.handle_assign_callback.2")]

    await accounts.handle_assign_callback("asg_yes_cake_main".split("_"), 6)
    assert sh.get_transaction_row(2)[16] == "cake_main"


# ─── FT-017: the pending queue ───────────────────────────────────────────────

@pytest.mark.parametrize("command", ["/manage", "/keywords", "/allocate"])
async def test_a_command_that_starts_a_flow_keeps_the_pending_queue(bot, command):   # ML-12
    import main
    _tcb_world()
    for n in (20, 21, 22):
        await sepay.handle_sepay_webhook(_sepay_out(n), authenticated=True)
    before = _queue_rows()

    await main._handle_message({"chat": {"id": CHAT_ID}, "from": {"is_bot": False}, "text": command})

    assert len(before) == 2 and _queue_rows() == before
    assert _stored_state()["pending_tx_queue"] == sh.get_state(CHAT_ID)["pending_tx_queue"]


def test_flows_and_clear_state_carry_the_queue_unless_one_is_passed(fake_world):   # ML-12 crons
    queue = [{"row_num": 5, "amount": 1000}]
    sh.set_state(CHAT_ID, {"step": "await_parent", "row_num": 4, "pending_tx_queue": queue, "lang": "en"})
    sh.set_state(CHAT_ID, {"step": "manage", "month_key": "2026-12"})     # a flow starter
    assert sh.get_state(CHAT_ID)["pending_tx_queue"] == queue
    sh.clear_state(CHAT_ID)                                                # crons, /cancel, ...
    assert sh.get_state(CHAT_ID) == {"pending_tx_queue": queue, "lang": "en"}
    sh.set_state(CHAT_ID, {"pending_tx_queue": []})                        # /pending drained it
    assert sh.get_state(CHAT_ID) == {"pending_tx_queue": [], "lang": "en"} == _stored_state()


def test_get_state_hands_out_a_copy(fake_world):
    sh.set_state(CHAT_ID, {"step": "x", "pending_tx_queue": [{"row_num": 1}]})
    got = sh.get_state(CHAT_ID)
    got["pending_tx_queue"].append({"row_num": 2})
    got["step"] = "y"
    assert sh.get_state(CHAT_ID) == {"step": "x", "pending_tx_queue": [{"row_num": 1}]}


async def test_a_queued_webhook_persists_and_a_refused_write_leaves_no_ghost(bot, monkeypatch):
    _tcb_world()
    sh.set_state(CHAT_ID, {"step": "await_manage_amount"})        # owner mid-typing: webhooks queue
    await sepay.handle_sepay_webhook(_sepay_out(30), authenticated=True)
    # sepay appends to the list get_state returned, then calls set_state: still saved.
    assert [q["row_num"] for q in _stored_state()["pending_tx_queue"]] == [2]

    def refuse(*a, **k):
        raise RuntimeError("APIError 400: more than 50000 characters in a single cell")
    monkeypatch.setattr(sh._sheet(S.BOT_STATE), "update", refuse)
    with pytest.raises(RuntimeError):
        await sepay.handle_sepay_webhook(_sepay_out(31), authenticated=True)
    assert sh.get_state(CHAT_ID) == _stored_state()               # cache == sheet: no ghost item


async def test_a_long_absence_fills_the_queue_without_overflowing_its_cell(bot, monkeypatch):   # ML-8
    import main
    _tcb_world()
    real_update = FakeWorksheet.update

    def capped(self, range_str, values, **kw):                    # Sheets: ≤ 50,000 chars per cell
        if any(len(str(v)) > 50_000 for row in values for v in row):
            raise RuntimeError("APIError 400: more than 50000 characters in a single cell")
        return real_update(self, range_str, values, **kw)
    monkeypatch.setattr(FakeWorksheet, "update", capped)
    sh.set_state(CHAT_ID, {"step": "await_manage_amount"})        # a /manage prompt left open
    memo = "THANH TOAN QR " + "X" * 386
    for n in range(130):
        await sepay.handle_sepay_webhook(_sepay_out(100 + n, content=memo), authenticated=True)

    assert len(transactions()) == 130 and len(bot.sent) >= 130    # every purchase recorded and announced
    state = _stored_state()
    queue = [q["row_num"] for q in state["pending_tx_queue"]]
    assert queue == sorted(queue) and queue[-1] == 131             # newest kept, oldest dropped
    assert state["pending_tx_dropped"] == 130 - len(queue) > 0
    assert len(json.dumps(state, ensure_ascii=False)) <= 50_000

    pickers = []

    async def _buttons(text, kb, chat_id=None):
        pickers.append(text)
        return {"ok": True, "result": {"message_id": 1}}
    monkeypatch.setattr(tg, "send_with_buttons", _buttons)
    await main._tg_cmd_pending()
    await main._tg_cmd_pending()
    notice = t("main.tg_cmd_pending.dropped", n=state["pending_tx_dropped"])
    assert notice in pickers[0] and notice not in pickers[1]       # said once


def test_the_overflow_notice_points_where_the_dropped_rows_really_are():
    """No-arg /recat lists only the 8 latest outgoing rows, so "/recat lists them"
    was false: the rows stay Confirmed = FALSE in the sheet, or /recat <row>."""
    from i18n.en import STRINGS as EN
    from i18n.vi import STRINGS as VI
    for strings in (VI, EN):
        notice = strings["main.tg_cmd_pending.dropped"]
        assert "Confirmed = FALSE" in notice and "/recat <" in notice and "{n}" in notice


async def test_the_daily_recap_leaves_open_flows_and_queues_alone(fake_world, monkeypatch):   # MSG-8
    import messenger
    import handlers.reports as rp

    async def _noop(*a, **k):
        return {"ok": True}
    monkeypatch.setattr(messenger, "send_text", _noop)
    monkeypatch.setattr(rp, "ZALO_ENABLED", True)
    monkeypatch.setattr(rp, "ZALO_CHAT_ID", "999")
    monkeypatch.setattr(sh, "get_active_buckets", lambda *a, **k: [{"id": "daily_spending", "daily_cap": 100000}])
    monkeypatch.setattr(sh, "get_daily_status", lambda *a, **k: {"spent": 250000, "cap": 100000, "remaining": -150000})
    tg_flow = {"step": "await_parent", "row_num": 5, "pending_tx_queue": [{"row_num": 6}, {"row_num": 7}]}
    zalo_flow = {"step": "await_zalo_parent", "row_num": 8, "queue": [{"row_num": 9}]}
    sh.set_state(CHAT_ID, tg_flow)
    sh.set_state("zalo:999", zalo_flow)

    await rp.send_daily_recap()
    assert sh.get_state(CHAT_ID) == tg_flow and sh.get_state("zalo:999") == zalo_flow

    sh.clear_state(CHAT_ID)                       # idle channels still get the excuse prompt
    sh.clear_state("zalo:999")
    await rp.send_daily_recap()
    assert sh.get_state(CHAT_ID)["step"] == "await_daily_excuse"
    assert sh.get_state(CHAT_ID)["pending_tx_queue"] == tg_flow["pending_tx_queue"]
    assert sh.get_state("zalo:999")["step"] == "await_zalo_daily_excuse"


# Tonight: 250,000 spent against a 100,000 daily cap.
def _recap_fmt():
    return dict(v=datetime.now(TZ).strftime("%d/%m"), v2=sh.fmt_amount(250_000),
                pct=sh.calc_pct(250_000, 100_000), v3=sh.fmt_amount(150_000))


@pytest.fixture
def recap(fake_world, monkeypatch):
    """The daily recap with both channels on; records what each channel is sent."""
    import main
    import messenger
    import handlers.reports as rp
    sent = {"tg": [], "zalo": []}

    async def _tg(text, chat_id=None):
        sent["tg"].append(text)
        return {"ok": True, "result": {"message_id": 1}}

    async def _zalo(text, channel=None, recipient_id=None, **k):
        sent["zalo"].append(text)
        return {"ok": True}
    monkeypatch.setattr(tg, "send_text", _tg)
    monkeypatch.setattr(messenger, "send_text", _zalo)
    for module in (rp, main):
        monkeypatch.setattr(module, "ZALO_CHAT_ID", "999")
    monkeypatch.setattr(rp, "ZALO_ENABLED", True)
    monkeypatch.setattr(sh, "get_active_buckets", lambda *a, **k: [{"id": "daily_spending", "daily_cap": 100000}])
    monkeypatch.setattr(sh, "get_daily_status", lambda *a, **k: {"spent": 250000, "cap": 100000, "remaining": -150000})
    return sent


# Review of FT-017 (MSG-8): the recap invited a reply that the open flow then took
# (a custom sub name, a rename, /help); yesterday's unanswered question blocked
# tonight's and was acknowledged with yesterday's amount.
@pytest.mark.parametrize("before, reply_goes_to", [
    ({}, "excuse"),
    ({"step": "await_daily_excuse", "date": "2026-12-13", "overspent": 999}, "excuse"),
    ({"step": "await_freetext", "row_num": 2, "parent_category": "daily_spending"}, "handle_freetext_sub"),
    ({"step": "await_manage_rename", "edit_bucket_id": "daily_spending"}, "handle_manage_rename"),
    ({"step": "await_parent", "row_num": 2}, "_tg_cmd_help"),
])
async def test_the_recap_asks_for_a_reason_only_where_the_reply_reaches_it(recap, monkeypatch, before, reply_goes_to):
    import main
    import handlers.reports as rp
    if before:
        sh.set_state(CHAT_ID, before)
    reached = []
    for name in ("handle_freetext_sub", "handle_manage_rename", "_tg_cmd_help"):
        async def _spy(*a, _name=name, **k):
            reached.append(_name)
        monkeypatch.setattr(main, name, _spy)

    await rp.send_daily_recap()
    asks = reply_goes_to == "excuse"
    assert recap["tg"][-1] == (t("reports.send_daily_recap.2", **_recap_fmt()) if asks
                               else t("reports.daily_recap.over", **_recap_fmt()))
    if not asks:
        assert sh.get_state(CHAT_ID) == before                     # the open flow is untouched

    await main._handle_message({"chat": {"id": CHAT_ID}, "from": {"is_bot": False}, "text": "an sinh nhat ban"})
    if asks:                                                       # acknowledged with tonight's amount
        assert recap["tg"][-1] == t("reports.handle_daily_excuse.1", v=sh.fmt_amount(150_000))
    assert reached == ([] if asks else [reply_goes_to])


@pytest.mark.parametrize("before, asks", [
    ({}, True),
    ({"step": "await_zalo_daily_excuse", "date": "2026-12-13", "overspent": 999}, True),
    # Lingers after every transaction categorised on Telegram.
    ({"step": "await_zalo_parent", "row_num": 8, "queue": [], "buckets": {"1": "daily_spending"}}, False),
])
async def test_the_zalo_recap_asks_for_a_reason_only_where_the_reply_reaches_it(recap, before, asks):
    import main
    import handlers.reports as rp
    if before:
        sh.set_state("zalo:999", before)

    await rp.send_daily_recap()
    assert recap["zalo"][-1] == (t("reports.send_daily_recap.3", **_recap_fmt()) if asks
                                 else t("reports.daily_recap.over_zalo", **_recap_fmt()))
    if not asks:
        assert sh.get_state("zalo:999") == before

    await main._handle_zalo_text({"message": {"chat": {"id": "999"}, "text": "an sinh nhat ban"}})
    assert recap["zalo"][-1] == (t("main.handle_zalo_text.6", v=sh.fmt_amount(150_000)) if asks
                                 else t("main.handle_zalo_text.7"))   # the picker's "invalid number"


@pytest.mark.parametrize("failure", ["tg_raises", "tg_refused", "zalo_raises", "tg_raises_after_owner_moved_on"])
async def test_an_undelivered_recap_takes_back_the_reply_it_armed(recap, monkeypatch, failure):
    """Arming happens before the send; a recap that never arrived must not leave
    an invisible question behind (the next text would get "Noted…")."""
    import messenger
    import handlers.reports as rp
    queue = [{"row_num": 6}]
    sh.set_state(CHAT_ID, {"pending_tx_queue": queue})

    async def tg_send(text, chat_id=None):
        if failure == "tg_raises_after_owner_moved_on":
            sh.set_state(CHAT_ID, {"step": "manage", "month_key": "2026-12"})   # a command landed mid-send
        if failure.startswith("tg_raises"):
            raise OSError("network down")
        return {"ok": failure != "tg_refused", "description": "Too Many Requests"}

    async def zalo_send(text, channel=None, recipient_id=None, **k):
        if failure == "zalo_raises":
            raise OSError("network down")
    monkeypatch.setattr(tg, "send_text", tg_send)
    monkeypatch.setattr(messenger, "send_text", zalo_send)

    await rp.send_daily_recap()                   # never raises: it runs as a background task

    steps = ((sh.get_state(CHAT_ID) or {}).get("step"), (sh.get_state("zalo:999") or {}).get("step"))
    assert steps == {
        "tg_raises": (None, "await_zalo_daily_excuse"),        # Zalo still got its recap
        "tg_refused": (None, "await_zalo_daily_excuse"),
        "zalo_raises": ("await_daily_excuse", None),
        "tg_raises_after_owner_moved_on": ("manage", "await_zalo_daily_excuse"),   # not ours any more
    }[failure]
    assert sh.get_state(CHAT_ID)["pending_tx_queue"] == queue


async def test_a_night_within_the_cap_closes_an_unanswered_question(recap, monkeypatch):
    import handlers.reports as rp
    monkeypatch.setattr(sh, "get_daily_status", lambda *a, **k: {"spent": 50000, "cap": 100000, "remaining": 50000})
    queue = [{"row_num": 6}]
    sh.set_state(CHAT_ID, {"step": "await_daily_excuse", "date": "2026-12-13", "overspent": 999,
                           "pending_tx_queue": queue})
    sh.set_state("zalo:999", {"step": "await_zalo_daily_excuse", "date": "2026-12-13", "overspent": 999})

    await rp.send_daily_recap()

    assert sh.get_state(CHAT_ID) == {"pending_tx_queue": queue}    # closed; the queue stays
    assert not sh.get_state("zalo:999").get("step")


async def test_purchases_queued_while_a_category_is_saved_stay_reachable(bot, monkeypatch):   # ML-9
    from handlers import transaction as txn
    _tcb_world()
    for n in (10, 11):                            # A (picker shown) and B (queued behind A)
        await sepay.handle_sepay_webhook(_sepay_out(n), authenticated=True)
    row_a = sh.get_state(CHAT_ID)["row_num"]
    assert _queue_rows() == [row_a + 1]
    fired = []

    async def send_with_buttons(text, kb, chat_id=None):
        if not fired:                             # C and D land while _finalize(A) awaits Telegram
            fired.append(True)
            for n in (12, 13):
                await sepay.handle_sepay_webhook(_sepay_out(n), authenticated=True)
        return {"ok": True, "result": {"message_id": 99}}
    monkeypatch.setattr(tg, "send_with_buttons", send_with_buttons)

    await txn._finalize(row_a, "daily_spending", "", message_id=1)   # the owner taps A's category

    reachable = set(_queue_rows()) | {sh.get_state(CHAT_ID).get("row_num")}
    unconfirmed = {i + 2 for i, r in enumerate(transactions()) if r[13] != "TRUE"}
    assert unconfirmed == {row_a + 1, row_a + 2, row_a + 3} and unconfirmed <= reachable


# ─── FT-028: /manage sub callbacks and callback_data length ─────────────────

@pytest.fixture
def manage_ui(fake_world, monkeypatch):
    sent = {"keyboards": [], "texts": [], "edits": []}

    async def _buttons(text, kb, chat_id=None):
        sent["keyboards"].append(kb)
        return {"ok": True, "result": {"message_id": 1}}

    async def _text(text, chat_id=None):
        sent["texts"].append(text)

    async def _edit(mid, text, *a, **k):
        sent["edits"].append(text)
    monkeypatch.setattr(tg, "send_with_buttons", _buttons)
    monkeypatch.setattr(tg, "send_text", _text)
    monkeypatch.setattr(tg, "edit_message", _edit)
    return sent


async def test_manage_sub_menu_works_for_a_bucket_id_with_underscores(fake_world, manage_ui):   # MSG-9
    import handlers.manage as mg
    _sub_tab(fake_world, ("daily_spending", "coffee", "☕ Coffee"))

    async def tap(label):
        data = next(b["callback_data"] for row in manage_ui["keyboards"][-1] for b in row if b["text"] == label)
        await mg.handle_manage_callback(data.split("_"), 7)

    await mg._show_sub_list("daily_spending")
    await tap("☕ Coffee")
    await tap(t("mg.btn_delete"))
    await tap(t("btn.confirm_delete"))
    assert sh.get_sub_categories("daily_spending") == []            # really deleted
    assert manage_ui["edits"][-1] == t("mg.sub_deleted", name="☕ Coffee")


async def test_manage_never_reports_a_sub_change_that_did_not_happen(fake_world, manage_ui):   # MSG-9
    import handlers.manage as mg
    _sub_tab(fake_world)
    await mg.handle_manage_callback("mg_csdel_daily_spending.gone".split("_"), 7)
    assert manage_ui["edits"] == [t("invalid_state")]

    state = {"step": "await_sub_rename", "edit_bucket_id": "daily_spending", "edit_sub_key": "gone"}
    await mg.handle_sub_rename("New name", state)
    assert manage_ui["texts"] == [t("invalid_state")]


def test_a_long_custom_sub_name_still_fits_in_callback_data(fake_ss):   # MSG-10
    ws = _sub_tab(fake_ss)
    sh.save_custom_sub("daily_spending", "an trua voi dong nghiep o quan pho bo gan cong ty moi chuyen")
    key = ws.get_all_values()[1][1]
    assert key and len(key) <= 24
    for data in (f"s_123456_{key}", f"mg_csdel_daily_spending.{key}"):
        assert len(data.encode()) <= 64


@pytest.mark.parametrize("create", ["manage", "allocate", "picker"])
async def test_a_long_category_name_gets_an_id_every_button_can_carry(fake_world, create):   # MSG-10
    """fit_callback_data drops an over-long button, so an uncapped id left its
    category unpickable on Telegram and on Zalo (whose menu mirrors the buttons)."""
    month = sh.fmt_month(datetime.now(TZ))
    long_name = "Chi phi sua chua nha cua va mua sam do dung gia dinh cuoi nam"
    if create == "manage":
        import handlers.manage as mg
        await mg.handle_add_cat_name(long_name, {"month_key": month})
        nid = sh.get_state(CHAT_ID)["new_cat_id"]
    elif create == "allocate":
        import handlers.allocation as al
        await al.handle_new_bucket_name(long_name, {"month_key": month})
        nid = sh.get_state(CHAT_ID)["new_bucket_id"]
    else:                                        # "➕ New category" on a picker: names up to 40 chars
        import handlers.transaction as txm
        _seed_account()
        await sepay.handle_sepay_webhook(_payload(sepay_id=88003, desc="SUA NHA", amount=45000, tx_type="out"))
        name40 = long_name[:40]
        await txm.handle_inline_new_cat_name(name40, {"row_num": 2, "message_id": 1})
        nid = next(b["id"] for b in sh.get_active_buckets(month, force_refresh=True) if b["name"] == name40)
        assert sh.get_transaction_row(2)[10] == nid              # filed under the id it was created with

    assert nid.startswith("chi_phi_sua_chua")
    # The longest carrier: /manage's delete-sub confirmation with a full-length key.
    assert len(f"mg_csdel_{nid}.{'k' * 24}".encode()) <= 64
    assert tg.build_bucket_buttons([{"id": nid, "name": long_name}], "p_1234567")   # raises if > 64 bytes


@pytest.mark.parametrize("clash", ["added_earlier_in_the_wizard", "already_in_the_month"])
async def test_allocate_refuses_a_name_whose_shortened_id_is_taken(fake_world, monkeypatch, clash):
    """Two long names can shorten to one id; saving merged them silently (the
    summary showed both budgets, the sheet kept one) or overwrote a bucket."""
    import handlers.allocation as al
    month = sh.fmt_month(datetime.now(TZ))
    first = "Chi phi sua chua nha cua va mua sam thang 11"
    second = "Chi phi sua chua nha cua va mua sam thang 12"
    taken = "chi_phi_sua_chua_nha_cua_va_mu"                       # both names, shortened
    texts = []

    async def _text(text, chat_id=None):
        texts.append(text)
        return {"ok": True, "result": {"message_id": 1}}
    monkeypatch.setattr(tg, "send_text", _text)
    if clash == "already_in_the_month":                            # /allocate edit view → ➕ Add
        sh.write_budget_row(month, {"id": taken, "name": first, "allocated": 1_000_000, "daily_cap": None})
        sh.invalidate_buckets_cache()
        sh.set_state(CHAT_ID, {"step": "await_edit_choice", "month_key": month})
    else:                                                          # wizard: add one, then ➕ Add again
        sh.set_state(CHAT_ID, {"step": "await_add_bucket", "month_key": month, "allocations": []})
        await al._prompt_new_bucket_name()
        await al.handle_new_bucket_name(first, sh.get_state(CHAT_ID))
        await al.handle_new_bucket_amount("1000000", sh.get_state(CHAT_ID))
    await al._prompt_new_bucket_name()
    texts.clear()

    await al.handle_new_bucket_name(second, sh.get_state(CHAT_ID))

    assert sh.get_state(CHAT_ID)["step"] == "await_new_bucket_name"   # asked again, nothing merged
    assert texts == [t("al.add_duplicate_id", name=second, id=taken)]


async def test_an_id_created_before_the_cap_still_works(fake_world):
    import handlers.transaction as txm
    _seed_account()
    await sepay.handle_sepay_webhook(_payload(sepay_id=88004, desc="SUA NHA", amount=45000, tx_type="out"))
    old_id = "chi_phi_sua_chua_nha_cua_va_mua_sam_do"          # 38 chars: ids are only capped when made
    sh.write_budget_row(sh.fmt_month(datetime.now(TZ)), {"id": old_id, "name": "Old", "allocated": 0, "daily_cap": None})
    sh.invalidate_buckets_cache()
    _sub_tab(fake_world)

    await txm.handle_parent_selected(f"p_2_{old_id}".split("_"), 1)

    sh._invalidate_tx_rows_cache()
    assert sh.get_transaction_row(2)[10] == old_id


def test_button_builders_refuse_callback_data_telegram_would_reject(monkeypatch):   # MSG-10
    subs = [{"key": "coffee", "label": "Coffee"}, {"key": "k" * 60, "label": "Long"}]
    with pytest.raises(ValueError):
        tg.build_sub_buttons(subs, "s_12345")            # tests: loud
    monkeypatch.delenv("PYTEST_CURRENT_TEST")            # production: only that button goes
    assert tg.build_sub_buttons(subs, "s_12345") == [[{"text": "Coffee", "callback_data": "s_12345_coffee"}]]
    buckets = [{"id": "b" * 70, "name": "Long"}, {"id": "food", "name": "Food"}]
    assert tg.build_bucket_buttons(buckets, "p_2") == [[{"text": "Food", "callback_data": "p_2_food"}]]


# ─── FT-042: update_bucket ───────────────────────────────────────────────────

def test_update_bucket_rewrites_only_the_changed_column(fake_ss, monkeypatch):   # SH-4
    ws = fake_ss.add_worksheet(S.BUDGET_CONFIG)
    ws.update("A1:F1", [["Month", "Bucket", "Name", "Allocated", "DailyCap", "Active"]])
    ws.update("A2:F2", [["2026-12", "daily_spending", "🛒 Daily", 3000000, 100000, "TRUE"]])
    raw = ws.get_all_values

    def formatted():                                     # gspread reads FORMATTED_VALUE
        return [r[:3] + [f"{int(v):,} ₫".replace(",", ".") if v.isdigit() else v for v in r[3:5]] + r[5:]
                for r in raw()]
    monkeypatch.setattr(ws, "get_all_values", formatted)

    assert sh.update_bucket("2026-12", "daily_spending", {"name": "🛒 Daily Spending"})
    assert raw()[1][2:5] == ["🛒 Daily Spending", "3000000", "100000"]
    assert sh.update_bucket("2026-12", "daily_spending", {"allocated": 4_000_000})
    assert raw()[1][2:5] == ["🛒 Daily Spending", "4000000", "100000"]


def test_zalo_created_bucket_ids_are_capped_too():
    """Both Zalo paths that create a bucket (category reply, /manage add) slug through here."""
    import main
    import sheets as sh

    long_name = "Chi phí sinh hoạt gia đình và các khoản linh tinh hằng tháng"
    nid = main._zalo_slugify_label(long_name)
    assert nid and len(nid) <= sh.BUCKET_ID_MAX
    assert main._zalo_slugify_label("!!!") == "custom"


@pytest.mark.asyncio
async def test_a_command_keeps_the_queue_with_one_state_write(fake_world, monkeypatch):
    """clear_state already carries the queue; re-writing it cost a second Sheets write per command."""
    import main

    async def _noop():
        pass

    monkeypatch.setattr(main, "send_today_status", _noop)
    sh.set_state(main.CHAT_ID, {"step": "await_manage_amount",
                                "pending_tx_queue": [{"row_num": 5, "amount": 1000, "currency": "VND",
                                                      "description": "x", "tx_direction": "out"}]})
    writes = []
    real_set = sh.set_state
    monkeypatch.setattr(sh, "set_state", lambda *a, **k: writes.append(a) or real_set(*a, **k))

    await main._handle_message({"chat": {"id": 0}, "text": "/today"})

    assert len(writes) == 1
    assert len((sh.get_state(main.CHAT_ID) or {}).get("pending_tx_queue") or []) == 1


@pytest.mark.asyncio
async def test_every_keyboard_is_fitted_where_it_is_sent(monkeypatch):
    """A builder that forgets fit_callback_data can no longer lose the whole message."""
    import telegram_api as tg

    sent = []

    async def capture(method, payload, label):
        sent.append(payload)
        return {"ok": True}

    monkeypatch.setattr(tg, "_post_with_md_fallback", capture)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)      # production behaviour: drop, not raise
    keyboard = [[{"text": "ok", "callback_data": "p_5_daily"}, {"text": "long", "callback_data": "x" * 80}]]

    await tg.send_with_buttons("pick", keyboard)
    await tg.edit_message(7, "pick", inline_keyboard=keyboard)

    for payload in sent:
        assert payload["reply_markup"]["inline_keyboard"] == [[{"text": "ok", "callback_data": "p_5_daily"}]]
