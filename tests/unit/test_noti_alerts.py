"""Owner alerts from the notification ingest (handlers/noti_alerts.py, noti-ingestion Phase 1).

What an alert may carry (a known bank code or "?", a row number, a time, counts), how often it may go out, how
the two channels stand apart, that Telegram can parse it, and that it never raises: an alert follows a request
whose money is already recorded or not, and must not turn it into an error.
"""
import importlib
import re
from datetime import datetime, timedelta

import pytest
import pytz

import telegram_api
from handlers import noti_alerts, noti_parser
from i18n.core import t

TZ = pytz.timezone("Asia/Ho_Chi_Minh")
ZALO_CHAT = "1000000000000000001"


class Channels:
    """Telegram and Zalo stand-ins that record, and accept, refuse or raise."""

    def __init__(self):
        self.telegram: list[str] = []
        self.zalo: list[tuple] = []
        self.telegram_does = "accept"
        self.zalo_does = "accept"

    async def send_telegram(self, text, chat_id=None):
        self.telegram.append(text)
        if self.telegram_does == "raise":
            raise RuntimeError(f"telegram down while sending {text}")
        return {"ok": self.telegram_does == "accept"}

    async def send_messenger(self, text, channel="telegram", recipient_id=None, chat_id=None):
        self.zalo.append((channel, recipient_id, text))
        if self.zalo_does == "raise":
            raise RuntimeError(f"zalo down while sending {text}")


@pytest.fixture
def clock(monkeypatch):
    now = [TZ.localize(datetime(2026, 12, 4, 9, 0))]
    monkeypatch.setattr(noti_alerts, "_now", lambda: now[0])
    return now


@pytest.fixture
def channels(monkeypatch, clock):
    import i18n.core
    import messenger

    stand_in = Channels()
    monkeypatch.setattr(telegram_api, "send_text", stand_in.send_telegram)
    monkeypatch.setattr(messenger, "send_text", stand_in.send_messenger)
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", False)
    monkeypatch.setattr(noti_alerts, "ZALO_CHAT_ID", ZALO_CHAT)
    monkeypatch.setattr(i18n.core, "_lang_cache", "vi")
    noti_alerts.reset_alert_limits()
    yield stand_in
    noti_alerts.reset_alert_limits()


# ─── Once per bank per hour ─────────────────────────────────────────────────

async def test_a_parse_failure_alerts_once_per_bank_and_hour(channels, clock):
    assert await noti_alerts.alert_parse_failed("tcb", 7) is True
    assert channels.telegram == [t("noti.alert.parse_failed", bank="tcb", row=7)]

    clock[0] += timedelta(minutes=59)
    assert await noti_alerts.alert_parse_failed("tcb", 8) is False      # same bank, same hour
    assert await noti_alerts.alert_parse_failed("cake", 9) is True      # its own bank
    clock[0] += timedelta(minutes=1)                                    # an hour after the first tcb alert
    assert await noti_alerts.alert_parse_failed("tcb", 10) is True
    assert len(channels.telegram) == 3


async def test_the_parse_and_the_otp_alerts_count_separately(channels):
    assert await noti_alerts.alert_parse_failed("tcb", 7) is True
    assert await noti_alerts.alert_otp_tx_shaped("tcb", "2026-12-04T14:05:00+07:00") is True
    assert await noti_alerts.alert_otp_tx_shaped("tcb", "2026-12-04T14:06:00+07:00") is False
    assert len(channels.telegram) == 2


async def test_made_up_labels_share_one_slot_and_cannot_silence_a_real_bank(channels, clock):
    """The label is client-chosen: a leaked token rotating it gets one "?" alert an hour, and a real bank still gets
    its own."""
    sent = [await noti_alerts.alert_parse_failed(label, n) for n, label in enumerate(
        ["bank0", "vietcombank", "tcb2", "TK 19031234561111", "acb", "mb", "vib", "sacombank", "shb", "x"])]
    assert sent == [True] + [False] * 9
    assert channels.telegram == [t("noti.alert.parse_failed", bank="?", row=0)]

    assert await noti_alerts.alert_parse_failed("tcb", 11) is True       # a known bank keeps its own slot
    assert await noti_alerts.alert_parse_failed("TCB", 12) is False      # the same bank in other letters: same slot
    assert await noti_alerts.alert_parse_failed(" Tcb ", 13) is False
    clock[0] += timedelta(hours=1)
    assert await noti_alerts.alert_parse_failed("new-made-up", 14) is True   # the "?" hour is over
    slots = {bank for sent_at in noti_alerts._last_sent.values() for bank in sent_at}
    assert slots <= noti_parser.known_banks() | {"?"}                    # bounded whatever the client sends


# ─── What the text carries ──────────────────────────────────────────────────

@pytest.mark.parametrize("bank, shown", [
    ("tcb", "tcb"), ("TCB", "tcb"), (" Cake ", "cake"),
    ("vn.com.techcombank.bb.app", "?"),                   # an app id names no bank until BANK_APPS maps it
    ("tcb_x", "?"), ("bank1", "?"), ("vietcombank", "?"),
    ("19031234561111", "?"), ("TK 19031234561111 NGUYEN VAN A", "?"), ("[x](https://evil.example)", "?"),
    ("a*b", "?"), ("", "?"), (None, "?"),
])
async def test_an_alert_names_a_known_bank_or_a_question_mark(channels, bank, shown):
    await noti_alerts.alert_parse_failed(bank, 3)
    (text,) = channels.telegram
    assert text == t("noti.alert.parse_failed", bank=shown, row=3)


async def test_a_bank_code_still_goes_through_md_safe(channels, monkeypatch):
    """No known code holds a Markdown character today; a code added to BANK_APPS later must not open an entity."""
    monkeypatch.setattr(noti_parser, "BANK_APPS", {"vn.example.bank": "my_bank"})
    assert "my_bank" in noti_parser.known_banks()
    await noti_alerts.alert_parse_failed("my_bank", 3)
    assert channels.telegram == [t("noti.alert.parse_failed", bank="mybank", row=3)]


@pytest.mark.parametrize("lang", ["vi", "en"])
@pytest.mark.parametrize("key", ["noti.alert.parse_failed", "noti.alert.otp_tx_shaped", "noti.alert.inbox_trimmed",
                                 "noti.alert.credit_cap"])
def test_the_alert_templates_are_balanced_markdown(lang, key):
    """Telegram's legacy Markdown refuses a message with an unclosed entity, and the fake Telegram in the tests
    accepts anything, so this is the only guard. Code spans go first: a "_" inside one is literal."""
    template = importlib.import_module(f"i18n.{lang}").STRINGS[key]
    assert template.count("`") % 2 == 0
    outside_code = re.sub(r"`[^`]*`", "", template)
    assert outside_code.count("*") % 2 == 0
    # An EVEN count of "_" is not enough: legacy Markdown pairs them into italics and DROPS the underscores, so
    # "parse_failed ... NOTI_SECRET" would read "parsefailed ... NOTISECRET". Every identifier goes in backticks.
    assert "_" not in outside_code
    assert "[" not in outside_code                        # no link entity either


@pytest.mark.parametrize("row, shown", [(12, 12), (None, "?"), ("12; ignore", "?")])
async def test_the_row_number_is_a_number_or_a_question_mark(channels, row, shown):
    await noti_alerts.alert_parse_failed("tcb", row)
    assert channels.telegram == [t("noti.alert.parse_failed", bank="tcb", row=shown)]


@pytest.mark.parametrize("received_at, shown", [
    ("2026-12-04T14:05:09+07:00", "14:05 04/12"),
    ("2026-12-04T07:05:09+00:00", "14:05 04/12"),        # shown in Vietnam time
    ("2026-12-04T14:05:09", "14:05 04/12"),              # naive = Vietnam time, like the rest of the sheet
    ("garbage", "?"), ("", "?"), (None, "?"),
])
async def test_the_otp_alert_carries_only_the_label_and_the_time(channels, received_at, shown):
    await noti_alerts.alert_otp_tx_shaped("tcb", received_at)
    assert channels.telegram == [t("noti.alert.otp_tx_shaped", bank="tcb", time=shown)]


# ─── The inbox trim: once a Vietnam calendar day ────────────────────────────

async def test_the_trim_alert_goes_out_once_a_day_with_counts_only(channels, clock):
    clock[0] = TZ.localize(datetime(2026, 12, 4, 0, 5))
    assert await noti_alerts.alert_inbox_trimmed(2000, 20000) is True
    assert channels.telegram == [t("noti.alert.inbox_trimmed", cap=20000, count=2000)]
    clock[0] = TZ.localize(datetime(2026, 12, 4, 23, 59))
    assert await noti_alerts.alert_inbox_trimmed(5, 20000) is False
    clock[0] = TZ.localize(datetime(2026, 12, 5, 0, 0))
    assert await noti_alerts.alert_inbox_trimmed(7, 20000) is True
    assert len(channels.telegram) == 2



async def test_the_credit_ceiling_alert_goes_out_once_a_day_with_the_ceiling_only(channels, clock):
    """Held-back credit-card expenses may be a forged flood: said once a day, with the ceiling and nothing else."""
    clock[0] = TZ.localize(datetime(2026, 12, 4, 0, 5))
    assert await noti_alerts.alert_credit_cap(30) is True
    assert channels.telegram == [t("noti.alert.credit_cap", cap=30)]
    assert "30" in channels.telegram[0]
    clock[0] = TZ.localize(datetime(2026, 12, 4, 23, 59))
    assert await noti_alerts.alert_credit_cap(30) is False
    assert await noti_alerts.alert_inbox_trimmed(5, 100) is True        # each once-a-day alert has its own day
    clock[0] = TZ.localize(datetime(2026, 12, 5, 0, 0))
    assert await noti_alerts.alert_credit_cap(30) is True
    assert channels.telegram.count(t("noti.alert.credit_cap", cap=30)) == 2


async def test_the_credit_ceiling_alert_limit_is_reset_with_the_others(channels):
    assert await noti_alerts.alert_credit_cap(30) is True
    assert await noti_alerts.alert_credit_cap(30) is False
    noti_alerts.reset_alert_limits()
    assert await noti_alerts.alert_credit_cap(30) is True

def test_the_alert_clock_is_vietnam_time():
    """Calendar days and the time in the text are Vietnam's: the server itself runs on UTC."""
    assert noti_alerts._now().utcoffset() == timedelta(hours=7)


# ─── Channels, failures, and never raising ──────────────────────────────────

async def test_zalo_gets_the_same_alert_when_enabled_and_stands_alone(channels, monkeypatch):
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", True)
    channels.telegram_does = "raise"

    assert await noti_alerts.alert_parse_failed("tcb", 4) is True       # Zalo accepted it
    text = t("noti.alert.parse_failed", bank="tcb", row=4)
    assert channels.zalo == [("zalo", ZALO_CHAT, text)]


async def test_zalo_needs_both_the_switch_and_a_chat(channels, monkeypatch):
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", True)
    monkeypatch.setattr(noti_alerts, "ZALO_CHAT_ID", "")
    await noti_alerts.alert_parse_failed("tcb", 4)
    assert channels.zalo == [] and len(channels.telegram) == 1


@pytest.mark.parametrize("telegram, zalo, enabled, accepted", [
    ("accept", "accept", False, True),
    ("refuse", "accept", False, False),        # telegram_api answers Telegram's refusal instead of raising
    ("raise", "accept", False, False),
    ("refuse", "accept", True, True),
    ("raise", "raise", True, False),
])
async def test_the_answer_says_whether_any_channel_took_the_alert(channels, monkeypatch, telegram, zalo,
                                                                  enabled, accepted):
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", enabled)
    channels.telegram_does, channels.zalo_does = telegram, zalo
    assert await noti_alerts.alert_inbox_trimmed(3, 100) is accepted


async def test_a_dead_channel_spends_the_slot_so_it_is_not_hit_again(channels):
    channels.telegram_does = "raise"
    assert await noti_alerts.alert_parse_failed("tcb", 4) is False
    assert await noti_alerts.alert_parse_failed("tcb", 5) is False
    assert len(channels.telegram) == 1                                   # the second was never attempted


async def test_a_text_that_cannot_be_built_spends_nothing_and_raises_nothing(channels, monkeypatch, capsys):
    """t() can read the language from Sheets on a cold start; if that fails nothing was sent, so nothing is spent."""
    def broken(*_args, **_kwargs):
        raise ConnectionError("Sheets unreachable")

    monkeypatch.setattr(noti_alerts, "t", broken)
    assert await noti_alerts.alert_parse_failed("tcb", 4) is False
    assert await noti_alerts.alert_inbox_trimmed(3, 100) is False
    assert channels.telegram == []
    monkeypatch.setattr(noti_alerts, "t", t)
    assert await noti_alerts.alert_parse_failed("tcb", 4) is True
    assert await noti_alerts.alert_inbox_trimmed(3, 100) is True
    assert "[noti-alert] parse_failed: ConnectionError" in capsys.readouterr().out


async def test_failures_log_class_names_and_never_the_text(channels, monkeypatch, capsys):
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", True)
    channels.telegram_does = channels.zalo_does = "raise"
    await noti_alerts.alert_otp_tx_shaped("tcb", "2026-12-04T14:05:00+07:00")
    out = capsys.readouterr().out
    assert "[noti-alert] otp_tx_shaped: telegram RuntimeError" in out
    assert "[noti-alert] otp_tx_shaped: zalo RuntimeError" in out
    assert "14:05" not in out and "tcb" not in out


async def test_no_alert_ever_raises(channels, monkeypatch):
    def clock_breaks():
        raise OverflowError("clock")

    monkeypatch.setattr(noti_alerts, "_now", clock_breaks)
    assert await noti_alerts.alert_parse_failed("tcb", 1) is False
    assert await noti_alerts.alert_otp_tx_shaped("tcb", "2026-12-04T14:05:00+07:00") is False
    assert await noti_alerts.alert_inbox_trimmed(1, 100) is False
    assert await noti_alerts.alert_credit_cap(30) is False
