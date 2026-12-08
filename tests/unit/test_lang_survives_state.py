"""/lang must survive every flow that rewrites the Bot State row, and a restart."""
import json

import pytest

import sheets as sh
from config import CHAT_ID, SHEETS as S
from i18n import core


@pytest.fixture(autouse=True)
def _reset_lang_cache(fake_ss):
    fake_ss.add_worksheet(S.BOT_STATE).update("A1:C1", [["chat_id", "state", "ts"]])
    core._lang_cache = None
    yield
    core._lang_cache = None


def _stored_lang():
    for r in sh._sheet(S.BOT_STATE).get_all_values()[1:]:
        if r and str(r[0]) == str(CHAT_ID):
            return json.loads(r[1]).get("lang")
    return None


def _restart():
    """What a Railway redeploy does: every in-process cache is gone."""
    core._lang_cache = None
    sh._state_cache.clear()
    sh._state_row_cache.clear()


def test_a_flow_that_writes_a_fresh_step_keeps_the_language(fake_ss):
    core.set_lang("en")
    sh.set_state(CHAT_ID, {"step": "cashback"})          # e.g. handlers/cashback.py
    sh.set_state(CHAT_ID, {"step": None})
    assert _stored_lang() == "en"
    _restart()
    assert core.get_lang() == "en"


def test_a_cold_process_write_keeps_the_stored_language(fake_ss):
    core.set_lang("en")
    _restart()
    sh.set_state(CHAT_ID, {"step": "cb_cfg"})            # first write after a deploy
    assert _stored_lang() == "en"


def test_switching_back_to_vi_still_works(fake_ss):
    core.set_lang("en")
    sh.set_state(CHAT_ID, {"step": "x"})
    core.set_lang("vi")
    sh.set_state(CHAT_ID, {"step": "y"})
    _restart()
    assert core.get_lang() == "vi"


def test_other_chats_do_not_get_a_language(fake_ss):
    core.set_lang("en")
    sh.set_state("zalo:42", {"step": "zalo_menu"})
    assert "lang" not in (sh.get_state("zalo:42") or {})


def test_clear_state_still_keeps_it(fake_ss):
    core.set_lang("en")
    sh.clear_state(CHAT_ID)
    assert _stored_lang() == "en"
