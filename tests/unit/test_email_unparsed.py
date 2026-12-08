"""An unreadable transaction-shaped bank email stops being retried forever."""
import pytest

import main
import sheets as sh
from config import SHEETS as S
from handlers import email_unparsed, noti_alerts

UNREADABLE = {
    "from": "no-reply@cake.vn",
    "subject": "Thông báo biến động số dư",
    "body": "Tài khoản 19031234567890 có giao dịch mới, không đọc được số tiền.\n= SUM(A1)",
    "date": "2026-06-30T12:00:00+07:00",
}


@pytest.fixture(autouse=True)
def _fresh():
    email_unparsed.reset()
    yield
    email_unparsed.reset()


@pytest.fixture
def world(fake_ss, monkeypatch):
    sent = []

    async def deliver(kind, text):
        sent.append((kind, text))
        return True

    monkeypatch.setattr(noti_alerts, "_deliver", deliver)
    return sent


def _rows():
    return sh._sheet(S.EMAIL_UNPARSED).get_all_values()


@pytest.mark.asyncio
async def test_retries_a_few_times_then_parks_the_email_and_acknowledges(world):
    results = [await main._process_email(dict(UNREADABLE)) for _ in range(email_unparsed.MAX_ATTEMPTS)]
    assert results == [False] * (email_unparsed.MAX_ATTEMPTS - 1) + [True]

    header, row = _rows()
    assert header[:3] == ["received_at", "bank", "from"]
    assert row[1] == "cake" and "cake" in row[2]
    assert row[7] == "quarantined" and row[6] == str(email_unparsed.MAX_ATTEMPTS)
    # A long digit run is cut to its last 4; text that looks like a formula stays literal.
    assert "19031234567890" not in row[5] and row[5].count("7890") == 1
    assert "= SUM(A1)" in row[5]
    assert len(world) == 1 and world[0][0] == "email_unparsed"
    assert "cake" in world[0][1] and "Email Unparsed" in world[0][1]


@pytest.mark.asyncio
async def test_the_alert_never_carries_email_text(world):
    for _ in range(email_unparsed.MAX_ATTEMPTS):
        await main._process_email(dict(UNREADABLE))
    text = world[0][1]
    assert "SUM" not in text and "19031234567890" not in text and "biến động" not in text


@pytest.mark.asyncio
async def test_different_emails_have_separate_budgets(world):
    other = {**UNREADABLE, "subject": "Thông báo biến động số dư (2)"}
    for _ in range(email_unparsed.MAX_ATTEMPTS - 1):
        assert await main._process_email(dict(UNREADABLE)) is False
    assert await main._process_email(dict(other)) is False      # its own first attempt
    assert await main._process_email(dict(UNREADABLE)) is True


@pytest.mark.asyncio
async def test_if_the_sheet_write_fails_the_email_keeps_being_retried(world, monkeypatch):
    def boom(values):
        raise RuntimeError("sheets down")

    monkeypatch.setattr(sh, "append_email_unparsed_row", boom)
    results = [await main._process_email(dict(UNREADABLE)) for _ in range(email_unparsed.MAX_ATTEMPTS + 2)]
    assert results == [False] * (email_unparsed.MAX_ATTEMPTS + 2)
    assert world == []                                           # nothing was parked, so no alert


def test_the_age_limit_also_gives_up(world):
    fp = email_unparsed.fingerprint("a", "b", "c", "d")
    assert email_unparsed.should_give_up(fp, now=1_000.0) is False
    assert email_unparsed.should_give_up(fp, now=1_000.0 + email_unparsed.MAX_AGE_SECONDS) is True


def test_the_counter_table_is_bounded(world):
    for i in range(email_unparsed._MAX_TRACKED + 50):
        email_unparsed.should_give_up(email_unparsed.fingerprint("a", str(i), "c", "d"))
    assert len(email_unparsed._attempts) <= email_unparsed._MAX_TRACKED


@pytest.mark.asyncio
async def test_a_second_unreadable_email_within_the_hour_is_stored_but_not_alerted_again(world):
    other = {**UNREADABLE, "subject": "Thông báo biến động số dư (2)"}
    for payload in (UNREADABLE, other):
        for _ in range(email_unparsed.MAX_ATTEMPTS):
            await main._process_email(dict(payload))
    assert len(_rows()) == 3                                     # header + 2 rows
    assert len(world) == 1


@pytest.mark.asyncio
async def test_non_transaction_and_readable_emails_are_unchanged(world):
    assert await main._process_email({
        "from": "no-reply@cake.vn", "subject": "Sao kê tháng 6", "body": "Newsletter",
        "date": "2026-06-30T12:00:00+07:00",
    }) is True
    assert email_unparsed._attempts == {}
