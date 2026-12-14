"""POST /webhook/notification, capture mode (Phase 0 of the noti-ingestion feature).

The endpoint is public and its payload is attacker-controlled, so most of these
tests are about what must NOT happen: no unauthenticated write, no OTP stored,
no formula in a cell, no text in a log, nothing reaching the transaction path.
"""
import ast
import importlib.util
import re
from pathlib import Path

import pytest
from google.oauth2.service_account import Credentials
from httpx import ASGITransport, AsyncClient

SECRET = "test-noti-secret-0123456789abcdef"
ROOT = Path(__file__).resolve().parents[2]
URL = "/webhook/notification"


class _Phone:
    """Drives the real ASGI app the way a phone would."""

    def __init__(self, ss):
        self.ss = ss

    async def post(self, payload=None, *, raw=None, token=SECRET, headers=None, method="POST"):
        import main

        sent = {} if token is None else {"Authorization": f"Bearer {token}"}
        sent.update(headers or {})
        kwargs = {"content": raw} if raw is not None else {"json": payload}
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            return await client.request(method, URL, headers=sent, **kwargs)

    def inbox(self) -> list[list[str]]:
        return self.ss._sheets["Noti Inbox"].get_all_values()

    def rows(self) -> list[list[str]]:
        """Stored notifications, without the header."""
        return self.inbox()[1:] if "Noti Inbox" in self.ss._sheets else []


def _tx(**overrides) -> dict:
    payload = {
        "platform": "android",
        "bank_hint": "tcb",
        "app_id": "vn.com.techcombank.bb.app",
        "title": "Biến động số dư",
        "body": "TK 1903***888 +2,000,000 VND. SD 5,000,000 VND. ND: chuyen tien",
        "posted_at": "2026-11-03T14:05:09+07:00",
        "device_id": "device-1",
        "client_version": "0.1",
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def phone(monkeypatch, fake_ss):
    """App with the secret set, an empty fake spreadsheet and a clean limiter.

    Pinned to capture mode: these are the Phase 0 tests of storing a notification, and process mode (the
    default since Phase 1) is covered by test_noti_webhook.py. Telegram is stubbed because a dropped OTP that
    also looks like a transaction now alerts the owner, and a test must never reach the real API."""
    import i18n.core
    import telegram_api
    from handlers import noti_alerts, noti_ingest

    async def no_telegram(*_a, **_k):
        return {"ok": True}

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", SECRET)
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    monkeypatch.setattr(telegram_api, "send_text", no_telegram)
    monkeypatch.setattr(noti_alerts, "ZALO_ENABLED", False)
    monkeypatch.setattr(i18n.core, "_lang_cache", "vi")
    noti_ingest.reset_rate_limits()
    noti_alerts.reset_alert_limits()
    yield _Phone(fake_ss)
    noti_ingest.reset_rate_limits()
    noti_alerts.reset_alert_limits()


def _assert_metadata_only(row: list[str]) -> None:
    """A dropped OTP's row (Phase 1): received_at, platform, bank_hint, app_id, status and note, nothing else.

    In Phase 0 a drop left no row at all. A payer writes the memo, so a memo that mentions "OTP" would drop a real
    transaction without a trace once push is a bank's only channel: the drop now leaves this text-free record."""
    received_at, platform, _bank, _app, *text, status, note = row
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+07:00", received_at)
    assert platform in ("android", "ios")
    assert text == [""] * 7          # title, subtitle, body, posted_at, notif_key, device_id, client_version
    assert status == "dropped_otp" and note in ("", "tx_shaped")


# ─── Fail closed and authentication ──────────────────────────────

async def test_endpoint_is_disabled_until_a_secret_is_configured(phone, monkeypatch):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", "")
    for token in (SECRET, "", None):
        response = await phone.post(_tx(), token=token)
        assert response.status_code == 503
        assert response.json() == {"ok": False, "error": "noti_disabled"}
    assert phone.rows() == []


@pytest.mark.parametrize("token", [None, "wrong", SECRET + "x", SECRET[:-1], "", "tökén"])
async def test_missing_or_wrong_token_is_401_and_stores_nothing(phone, token):
    response = await phone.post(
        _tx(), token=None,
        headers=None if token is None else {"Authorization": b"Bearer " + token.encode("utf-8")},
    )
    assert response.status_code == 401
    assert phone.rows() == []


async def test_only_the_bearer_scheme_is_accepted(phone):
    for header in (f"Basic {SECRET}", SECRET, f"Token {SECRET}", f"Bearer{SECRET}"):
        response = await phone.post(_tx(), token=None, headers={"Authorization": header})
        assert response.status_code == 401, header
    # RFC 7235: the scheme name is case-insensitive.
    response = await phone.post(_tx(), token=None, headers={"Authorization": f"bearer {SECRET}"})
    assert response.status_code == 200


async def test_the_secret_in_the_body_or_query_is_not_a_credential(phone):
    response = await phone.post({**_tx(), "secret": SECRET, "token": SECRET}, token=None)
    assert response.status_code == 401


async def test_only_post_is_routed(phone):
    for method in ("GET", "PUT", "DELETE"):
        response = await phone.post(_tx(), method=method)
        assert response.status_code == 405, method
    assert phone.rows() == []


# ─── Size and JSON shape ─────────────────────────────────────────

def _body_of_exactly(n_bytes: int) -> bytes:
    prefix, suffix = b'{"platform":"android","body":"', b'"}'
    return prefix + b"a" * (n_bytes - len(prefix) - len(suffix)) + suffix


async def test_a_body_over_16_kb_is_413_before_any_parsing(phone):
    # Declares its length. Not even valid JSON: if it were parsed first this would be a 400.
    response = await phone.post(raw=b"x" * (16 * 1024 + 1))
    assert response.status_code == 413
    assert phone.rows() == []
    # A body of exactly 16 KB is fine (it is then truncated, not refused).
    exact = _body_of_exactly(16 * 1024)
    assert len(exact) == 16 * 1024
    response = await phone.post(raw=exact)
    assert response.status_code == 200
    assert len(phone.rows()[0][6]) == 2000


async def test_a_chunked_body_with_no_length_is_capped_while_it_streams(phone):
    async def chunks():
        for _ in range(8):
            yield b"x" * 4096  # 32 KB, and no Content-Length to check up front

    response = await phone.post(raw=chunks())
    assert response.status_code == 413
    assert phone.rows() == []


@pytest.mark.parametrize("raw", [
    b"{nope", b"", b"\xff\xfe\xfa", b'{"platform": "ios",',
    b"[" * 8000 + b"]" * 8000,   # deep nesting must not become a RecursionError 500
])
async def test_undecodable_json_is_400(phone, raw):
    response = await phone.post(raw=raw)
    assert response.status_code == 400
    assert response.json() == {"ok": False, "error": "invalid JSON"}


@pytest.mark.parametrize("raw", [b"[1, 2]", b"null", b"123", b'"text"', b"true"])
async def test_a_json_value_that_is_not_an_object_is_400(phone, raw):
    response = await phone.post(raw=raw)
    assert response.status_code == 400
    assert response.json() == {"ok": False, "error": "JSON object required"}


# ─── Validation ──────────────────────────────────────────────────

@pytest.mark.parametrize("change, field", [
    ({"platform": None}, "platform"),
    ({"platform": "palm"}, "platform"),
    ({"platform": 7}, "platform"),
    ({"body": None}, "body"),
    ({"body": ""}, "body"),
    ({"body": " \n\t "}, "body"),
    ({"body": "\x00\x07"}, "body"),
    ({"body": 12345}, "body"),
    ({"body": ["a"]}, "body"),
    ({"title": 5}, "title"),
    ({"subtitle": {"a": 1}}, "subtitle"),
    ({"bank_hint": True}, "bank_hint"),
    ({"device_id": ["x"]}, "device_id"),
    ({"posted_at": 1730617509}, "posted_at"),
])
async def test_wrong_types_and_missing_required_fields_are_422(phone, change, field):
    response = await phone.post(_tx(**change))
    assert response.status_code == 422
    assert response.json() == {"ok": False, "error": "invalid payload", "field": field}
    assert phone.rows() == []


async def test_a_missing_platform_or_body_key_is_422(phone):
    for key in ("platform", "body"):
        payload = _tx()
        del payload[key]
        assert (await phone.post(payload)).status_code == 422


async def test_unknown_keys_are_ignored_and_null_optionals_are_absent(phone):
    response = await phone.post({
        "platform": "IOS", "body": "x 50,000 VND", "title": None, "device_id": None,
        "extra": {"deep": [1, 2]}, "secret": "ignored",
    })
    assert response.status_code == 200
    row = phone.rows()[0]
    assert row[1] == "ios"  # platform is normalised
    assert row[4] == "" and row[9] == ""


# ─── What is stored ──────────────────────────────────────────────

async def test_a_notification_becomes_one_row_with_the_documented_columns(phone):
    import sheets as sh

    response = await phone.post(_tx(subtitle="TCB", notif_key="0|vn.x|1|null|10001"))
    assert response.status_code == 200
    assert response.json() == {"ok": True, "status": "captured"}

    inbox = phone.inbox()
    assert inbox[0] == sh.NOTI_INBOX_HEADER == [
        "received_at", "platform", "bank_hint", "app_id", "title", "subtitle", "body",
        "posted_at", "notif_key", "device_id", "client_version", "status", "note",
    ]
    assert len(inbox) == 2
    received_at, *rest = inbox[1]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+07:00", received_at)  # Asia/Ho_Chi_Minh
    # Phase 1: a row capture mode stores on purpose says so in its note, so it is not mistaken for a processing
    # run cut off half way (both are "captured").
    assert rest == [
        "android", "tcb", "vn.com.techcombank.bb.app", "Biến động số dư", "TCB",
        "TK 1903***888 +2,000,000 VND. SD 5,000,000 VND. ND: chuyen tien",
        "2026-11-03T14:05:09+07:00", "0|vn.x|1|null|10001", "device-1", "0.1", "captured", "capture_mode",
    ]


async def test_several_notifications_append_in_order(phone):
    for n in range(3):
        assert (await phone.post(_tx(body=f"giao dich {n} 10,000 VND"))).status_code == 200
    assert [r[6] for r in phone.rows()] == [f"giao dich {n} 10,000 VND" for n in range(3)]


@pytest.mark.parametrize("text", [
    '=HYPERLINK("http://evil.example","click")',
    "+1+1", "-2+3", "@SUM(1+1)", "=IMPORTXML(\"http://evil.example\",\"//a\")",
])
async def test_text_that_looks_like_a_formula_is_stored_literally(phone, text):
    response = await phone.post(_tx(title=text, body=text, subtitle=text))
    assert response.status_code == 200
    row = phone.rows()[0]
    assert row[4] == row[5] == row[6] == text
    # The cell is not left to the sheet's own parsing: it is sent as RAW.
    assert phone.ss._sheets["Noti Inbox"].value_input_options == ["RAW"]


async def test_fields_are_truncated_and_control_characters_stripped(phone):
    response = await phone.post(_tx(
        body="b" * 5000, title="t" * 300, subtitle="s" * 201, device_id="d" * 999,
    ))
    assert response.status_code == 200
    row = phone.rows()[0]
    assert len(row[6]) == 2000          # body: NOTI_MAX_BODY_CHARS
    assert (len(row[4]), len(row[5]), len(row[9])) == (200, 200, 200)

    response = await phone.post(_tx(body="a\x00b\x1b[31mc\r\nd\te\x7ff", title="x\x85y"))
    assert response.status_code == 200
    stored = phone.rows()[1]
    assert stored[6] == "ab[31mc\nd ef"   # NUL, ESC, DEL vanish; CRLF is one newline; TAB is a space
    assert stored[4] == "x\ny"            # NEL is a line break


async def test_the_body_limit_is_configurable(phone, monkeypatch):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_MAX_BODY_CHARS", 120)
    await phone.post(_tx(body="z" * 500))
    assert len(phone.rows()[0][6]) == 120


async def test_a_lone_surrogate_cannot_make_a_notification_undeliverable(phone):
    # A half emoji, as a Java/Kotlin client can produce; it cannot be UTF-8 encoded.
    response = await phone.post(raw=b'{"platform":"ios","body":"cafe \\ud83d 50,000 VND"}')
    assert response.status_code == 200
    stored = phone.rows()[0][6]
    assert stored == "cafe \ufffd 50,000 VND"
    stored.encode("utf-8")  # would raise on a surrogate


# ─── OTP is never stored ─────────────────────────────────────────

@pytest.mark.parametrize("title, body", [
    ("Techcombank", "Mã OTP của bạn là 482913. Không chia sẻ cho bất kỳ ai."),
    ("Techcombank", "Ma OTP cua ban la 482913. Khong chia se cho bat ky ai."),
    ("MA OTP", "482913"),
    ("Cake", "Mã xác thực: 482913"),
    ("Cake", "ma xac thuc 482913"),
    ("Cake", "Mã xác nhận giao dịch 4829"),
    ("Cake", "Ma xac nhan: 48291356"),
    ("Cake", "Mã xác minh 482913"),
    ("Bank", "Your verification code is 482913"),
    ("Bank", "Use passcode 482913 to sign in"),
    ("Bank", "Your one-time password is 482913"),
    ("Verification Code", "482913"),
    ("Bank", "OTP: 482913"),
    ("Bank", "smart-OTP 482913"),
    ("", "Ma OTP de xac nhan giao dich chuyen tien 5,000,000 VND den TK 1903***888 la 482913"),
    ("Bank", "a" * 2500 + " OTP 482913"),   # past the truncation point: still seen
    ("Bank", "Ma SmartOTP cua Quy khach la 123456"),          # glued to a prefix
    ("Bank", "Nhap ma eOTP 123456"),
    ("Bank", "SoftOTP 482913"),
    ("Bank", "Mã kích hoạt của bạn là 482913"),
    ("Bank", "Mã đăng nhập 123456"),
    ("Bank", "Mã truy cập 998877"),
    ("Bank", "Mã bảo mật 1234"),
    ("Bank", "Ma PIN: 4829"),
    ("Bank", "Mat khau dang nhap moi: abc123"),
    ("Bank", "Your login code is 482913"),
    ("Bank", "Sign-in code 123456"),
    ("Bank", "2FA code 482913"),
    ("Bank", "Your temporary password is x9y8"),
    ("Bank", "Nhập mã 482913 để xác thực giao dịch"),          # the code is not next to the keyword
    ("Bank", "Your code is 482913. Do not share this code."),
    ("Bank", "Mã của bạn là 482913"),
    ("Bank", "Mã của Quý khách là: 12345678"),
    ("Bank", "Không cung cấp mã này cho bất kỳ ai: 482913"),
    ("Bank", "Your PIN code is 1234"),
    ("Bank", "One-Time-Password: 482913"),                    # hyphens between the words
    ("Bank", "Verification-code 482913"),
    ("Bank", "login_code 123456"),
    ("Bank", "Mã dùng một lần: 482913"),
    ("Bank", "Don't share your code with anyone"),
    ("Bank", "Don\u2019t share this code"),                    # a typographic apostrophe
    ("Bank", "Your code is 482913"),                          # each phrase must be caught ALONE
    ("Bank", "Code is: 5521"),
    ("Bank", "Enter your PIN code to continue"),
    ("Bank", "Mã số xác thực của bạn: 123456"),               # "ma SO xac thuc"
    ("Bank", "Ma so OTP 1234"),
    ("Bank", "Mã số bảo mật 8821"),
    ("Bank", "Mật mã giao dịch: 123456"),
    ("Bank", "Your code: 482913"),                              # cues, not a bare "code + digits" rule
    ("Bank", "Code: 482913. Do not share it with anyone"),
    ("Bank", "482913 is your Techcombank code"),
    ("Bank", "Ma cua ban: 482913"),
    ("Bank", "OTPs are valid for 5 minutes"),
    ("Bank", "Your password is 482913"),                        # English prompts without the word "code"
    ("Bank", "Password: 482913"),
    ("Bank", "Password reset code: 482913"),
    ("Bank", "Use 482913 to verify your login"),
    ("Bank", "Enter 482913 to sign in"),
    ("Bank", "Your verification number is 482913"),
    ("Bank", "Quy khach vui long nhap ma 482913 de hoan tat giao dich"),
    ("Bank", "Nhập mã để đăng nhập"),
    ("Bank", "Vui long nhap ma 482913"),                       # each cue ALONE
    ("Bank", "Giao dich can duoc xac nhan de hoan tat"),
    ("Bank", "Bam vao day de dang nhap"),
    # a keyword that is styled or split so that a plain match misses it
    ("Bank", "Ma \uff2f\uff34\uff30: 482913"),                  # full-width OTP
    ("Bank", "\U0001d40e\U0001d413\U0001d40f 482913"),           # mathematical bold OTP
    ("Bank", "\U0001d442\U0001d447\U0001d443 482913"),           # mathematical italic OTP
    ("Bank", "O\u200bTP 482913"),                                # zero-width space
    ("Bank", "O\u00adTP 482913"),                                # soft hyphen
    ("Bank", "O\u2060T\u200dP 482913"),                          # word joiner and zero-width joiner
    ("Bank", "\uff2d\u00e3 \uff58\u00e1c \uff54h\u1ef1c 482913"),   # a full-width Vietnamese phrase
])
async def test_otp_messages_are_dropped_and_never_stored(phone, title, body):
    response = await phone.post(_tx(title=title, body=body))
    assert response.status_code == 200
    assert response.json() == {"ok": True, "status": "dropped_otp"}
    # Phase 1: one text-free row instead of none (see _assert_metadata_only); the labels are the plain _tx ones.
    (row,) = phone.rows()
    _assert_metadata_only(row)
    assert row[1:4] == ["android", "tcb", "vn.com.techcombank.bb.app"]


async def test_an_otp_in_the_subtitle_is_dropped_too(phone):
    response = await phone.post(_tx(subtitle="Mã OTP 482913", body="Techcombank"))
    assert response.json()["status"] == "dropped_otp"
    (row,) = phone.rows()                           # Phase 1: a text-free row, not none
    _assert_metadata_only(row)


@pytest.mark.parametrize("body", [
    "TK 1903***888 +2,000,000 VND. SD 5,000,000 VND. ND: chuyen tien",
    "Thanh toan Hotpot Quan -350,000d",
    "Photoshop subscription -199,000 VND",
    "-50.000đ tai SIEU THI ABC. Số dư: 1.000.000đ",
    "Footprint cafe -45,000d", "OTPBank transfer received", "Mã GD: 123456789012",
    "Ma giao dich 998877 thanh cong", "Giao dich thanh cong. Vui long khong chia se thong tin.",
    "Mã tham chiếu FT26307123456", "Transaction code: 123456", "Mã giảm giá SALE50 cho đơn tiếp theo",
    "Hot\u00adpot Quan -350,000d", "\uff33\uff24 5,000,000 VND", "\u0130stanbul cafe -45,000d",   # folding must not invent a match
    "Mã số GD: 123456789012", "Mã số thuế 0123456789", "Ma so giao dich 998877",                  # a reference is not a code
    "Promo code SALE50", "Postal code 100000", "Referral code ABC123", "Tai khoan cua ban da nhan +2,000,000 VND",
    "Thanh toan hoan tat -50.000d", "Giao dich da hoan tat", "Tra gop hoan tat 3/12",         # "hoan tat" alone is a receipt
])
async def test_ordinary_transaction_text_is_not_mistaken_for_an_otp(phone, body):
    response = await phone.post(_tx(body=body, title="Biến động số dư"))
    assert response.json() == {"ok": True, "status": "captured"}
    assert len(phone.rows()) == 1


# ─── Failure handling ────────────────────────────────────────────

async def test_a_sheet_failure_is_a_retryable_503_and_leaks_nothing(phone, monkeypatch, capsys):
    import sheets as sh

    def boom(_values):
        raise RuntimeError("quota exceeded while writing SECRET-MEMO-TEXT")

    monkeypatch.setattr(sh, "append_noti_inbox_row", boom)
    response = await phone.post(_tx(body="SECRET-MEMO-TEXT 50,000 VND"))
    assert response.status_code == 503
    assert response.json() == {"ok": False, "error": "retryable processing failure"}
    logged = capsys.readouterr().out
    assert "SECRET-MEMO-TEXT" not in logged
    assert "RuntimeError" in logged


async def test_the_retry_after_a_sheet_failure_is_stored_once(phone, monkeypatch):
    import sheets as sh

    real = sh.append_noti_inbox_row
    attempts = []

    def flaky(values):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("temporarily unavailable")
        real(values)

    monkeypatch.setattr(sh, "append_noti_inbox_row", flaky)
    assert (await phone.post(_tx())).status_code == 503
    assert (await phone.post(_tx())).status_code == 200
    assert len(phone.rows()) == 1


# ─── Rate limit ──────────────────────────────────────────────────

@pytest.fixture
def clock(monkeypatch):
    from handlers import noti_ingest

    now = [1000.0]
    monkeypatch.setattr(noti_ingest, "_now", lambda: now[0])
    return now


async def test_requests_above_the_limit_are_429_per_device(phone, monkeypatch, clock):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 3)
    for _ in range(3):
        assert (await phone.post(_tx(device_id="phone-a"))).status_code == 200
    blocked = await phone.post(_tx(device_id="phone-a"))
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "60"
    assert len(phone.rows()) == 3                       # the 429 stored nothing
    # Another device has its own budget.
    assert (await phone.post(_tx(device_id="phone-b"))).status_code == 200
    # The window slides: a minute later the first device may send again.
    clock[0] += 61
    assert (await phone.post(_tx(device_id="phone-a"))).status_code == 200


async def test_requests_without_a_device_id_share_one_budget(phone, monkeypatch, clock):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 2)
    statuses = [(await phone.post(_tx(device_id=""))).status_code for _ in range(3)]
    assert statuses == [200, 200, 429]


async def test_rotating_device_ids_cannot_get_past_the_token_ceiling(phone, monkeypatch, clock):
    from handlers import noti_ingest

    ceiling = noti_ingest.TOKEN_LIMIT_PER_MIN
    statuses = [(await phone.post(_tx(device_id=f"fresh-{n}"))).status_code for n in range(ceiling + 2)]
    assert statuses == [200] * ceiling + [429, 429]
    assert len(phone.rows()) == ceiling


async def test_raising_the_per_device_limit_does_not_raise_the_token_ceiling(phone, monkeypatch, clock):
    """The briefed default (60 a minute) would have spent the whole Sheets write quota that
    SePay, email and Telegram share. The ceiling is a constant, not a multiple of the setting."""
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 60)
    ceiling = noti_ingest.TOKEN_LIMIT_PER_MIN
    statuses = [(await phone.post(_tx(device_id="one-phone"))).status_code for _ in range(ceiling + 3)]
    assert statuses == [200] * ceiling + [429] * 3
    assert ceiling * 6 <= 60        # at most a sixth of the ~60 writes a minute the service account has


async def test_rejected_and_dropped_requests_do_not_spend_the_rate_budget(phone, monkeypatch, clock):
    """Otherwise anyone without the token could push the owner's phone into 429."""
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 2)
    for _ in range(6):
        assert (await phone.post(_tx(), token="wrong")).status_code == 401
        assert (await phone.post(_tx(platform="palm"))).status_code == 422
        assert (await phone.post(raw=b"{nope")).status_code == 400
        assert (await phone.post(_tx(body="Mã OTP 482913"))).json()["status"] == "dropped_otp"
    assert [(await phone.post(_tx())).status_code for _ in range(3)] == [200, 200, 429]


async def test_the_limiter_keys_on_the_stored_device_id_not_a_16_kb_one(phone, monkeypatch, clock):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 2)
    shared = "d" * 200
    statuses = [(await phone.post(_tx(device_id=shared + str(n) * 5000))).status_code for n in range(3)]
    assert statuses == [200, 200, 429]                  # same first 200 chars = same device
    assert all(len(key) <= len("device:") + 200 for key in noti_ingest._hits)


def test_the_limiter_does_not_grow_without_bound(monkeypatch):
    from handlers import noti_ingest

    now = [0.0]
    monkeypatch.setattr(noti_ingest, "_now", lambda: now[0])
    noti_ingest.reset_rate_limits()
    for n in range(3000):
        now[0] += 61          # every window has expired by the next request
        assert noti_ingest._rate_limited(f"device-{n}") is False
    assert len(noti_ingest._hits) <= noti_ingest._MAX_TRACKED_KEYS + 2
    noti_ingest.reset_rate_limits()


# ─── Authentication first, strict JSON, weak secrets ─────────────

async def test_authentication_comes_before_the_body_is_read(phone):
    """An unauthenticated caller gets 401 whatever it sends: a 413 or 400 would show the body was looked at."""
    for raw in (b"x" * (16 * 1024 + 1), b"{nope", b"[1]", b""):
        assert (await phone.post(raw=raw, token="wrong")).status_code == 401, raw[:8]

    pulled = []

    async def chunks():
        for n in range(100):
            pulled.append(n)
            yield b"x" * 4096

    assert (await phone.post(raw=chunks(), token=None)).status_code == 401
    assert len(pulled) <= 1          # not even the 16 KB cap's worth is read for a caller without the token


async def test_reading_stops_at_the_cap_instead_of_buffering_the_whole_upload(phone):
    pulled = []

    async def chunks():
        for n in range(1000):          # 4 MB on offer
            pulled.append(n)
            yield b"x" * 4096

    assert (await phone.post(raw=chunks())).status_code == 413
    assert len(pulled) <= 6            # the 16 KB cap is 4 chunks; the 5th crosses it


@pytest.mark.parametrize("secret", ["q7hd-weak", "x" * 31])
async def test_a_secret_shorter_than_32_characters_keeps_the_endpoint_off(phone, monkeypatch, secret):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", secret)
    response = await phone.post(_tx(), token=secret)            # even with the right token
    assert response.status_code == 503
    assert response.json() == {"ok": False, "error": "noti_disabled"}
    assert phone.rows() == []
    (note,) = noti_ingest.startup_warnings()
    assert "32" in note and "disabled" in note and secret not in note


async def test_a_secret_of_exactly_32_characters_is_enough(phone, monkeypatch):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", "k" * 32)
    assert (await phone.post(_tx(), token="k" * 32)).status_code == 200
    assert noti_ingest.startup_warnings() == []


@pytest.mark.parametrize("raw", [
    b'{"platform":"ios","body":"first","body":"second"}',
    b'{"platform":"ios","platform":"android","body":"x"}',
    # a memo pasted unescaped into a macro's JSON string closes the string and adds its own body
    b'{"platform":"android","title":"x","body":"hi","body":"override"}',
    b'{"platform":"ios","body":"x","extra":{"a":1,"a":2}}',
])
async def test_a_repeated_key_is_refused_not_silently_overridden(phone, raw):
    response = await phone.post(raw=raw)
    assert response.status_code == 400
    assert response.json() == {"ok": False, "error": "invalid JSON"}
    assert phone.rows() == []


async def test_the_sheet_write_runs_off_the_event_loop(phone, monkeypatch):
    """A Sheets 429 makes the shared client sleep for seconds; that must not freeze the loop."""
    import asyncio
    import threading
    import time

    import sheets as sh

    seen = {}
    ticks = 0

    def slow_write(_values):
        seen["thread"] = threading.get_ident()
        time.sleep(0.3)                  # stands in for the quota backoff

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    monkeypatch.setattr(sh, "append_noti_inbox_row", slow_write)
    task = asyncio.create_task(ticker())
    try:
        response = await phone.post(_tx())
    finally:
        task.cancel()
    assert response.status_code == 200
    assert seen["thread"] != threading.get_ident()
    assert ticks >= 10                   # the loop kept running during the write; blocked, it would be ~0


# ─── Reading the inbox back ──────────────────────────────────────

def test_reading_a_missing_inbox_tab_returns_nothing_and_creates_nothing(fake_ss):
    import sheets as sh

    assert sh.read_noti_inbox() == []
    assert "Noti Inbox" not in fake_ss._sheets


def test_the_inbox_is_read_by_the_sheets_own_header_with_its_row_numbers(fake_ws):
    import sheets as sh

    ws = fake_ws("Noti Inbox", sh.NOTI_INBOX_HEADER + ["added_later"])
    ws.append_row(["t1", "android", "tcb", "vn.x", "T", "S", "B", "p", "k", "d", "v", "captured", "", "x"])
    ws.append_row(["t2", "ios", "cake"])
    first, second = sh.read_noti_inbox()
    assert (first["_row"], second["_row"]) == (2, 3)                       # the header is row 1
    assert first["body"] == "B" and first["added_later"] == "x"            # a column added later is read too
    assert second["platform"] == "ios" and second["bank_hint"] == "cake"


def test_a_ragged_row_reads_without_error(monkeypatch):
    """gspread pads rows itself; if it ever stopped, a short row must still read."""
    import sheets as sh

    class RaggedSheet:
        def worksheet(self, name):
            return self

        def get_all_values(self):
            return [["received_at", "platform", "body"], ["t1", "ios"], []]

    monkeypatch.setattr(sh, "_get_spreadsheet", lambda: RaggedSheet())
    rows = sh.read_noti_inbox()
    assert rows[0] == {"received_at": "t1", "platform": "ios", "_row": 2}
    assert rows[1] == {"_row": 3}


# ─── The outer limit on authenticated requests ───────────────────

async def test_rejected_authenticated_requests_still_hit_an_outer_limit(phone, clock):
    """With a leaked token, 16 KB bodies that are rejected or dropped as OTPs still cost parsing CPU on the
    single event loop. They do not spend the capture budget, but they do spend this one."""
    from handlers import noti_ingest

    limit = noti_ingest.AUTHENTICATED_LIMIT_PER_MIN
    statuses = [(await phone.post(_tx(platform="palm"))).status_code for _ in range(limit + 2)]
    assert statuses == [422] * limit + [429, 429]
    clock[0] += 61                                          # the window slides
    assert (await phone.post(_tx(platform="palm"))).status_code == 422


async def test_a_flood_of_otp_shaped_bodies_is_stopped_too(phone, clock):
    from handlers import noti_ingest

    big_otp = "Ma OTP cua ban la 482913 " + "x" * 15000
    limit = noti_ingest.AUTHENTICATED_LIMIT_PER_MIN
    statuses = [(await phone.post(_tx(body=big_otp))).status_code for _ in range(limit + 3)]
    assert statuses == [200] * limit + [429] * 3
    # Phase 1: drops leave text-free rows, but only DROP_ROWS_PER_MIN a minute however many arrive.
    rows = phone.rows()
    assert len(rows) == noti_ingest.DROP_ROWS_PER_MIN
    for row in rows:
        _assert_metadata_only(row)


async def test_the_outer_limit_answers_before_the_body_is_read(phone, clock):
    from handlers import noti_ingest

    for _ in range(noti_ingest.AUTHENTICATED_LIMIT_PER_MIN):
        await phone.post(_tx(platform="palm"))
    pulled = []

    async def chunks():
        for n in range(1000):
            pulled.append(n)
            yield b"x" * 4096

    blocked = await phone.post(raw=chunks())
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60"
    assert len(pulled) <= 1                  # at most the transport's first chunk; never the 4 MB on offer


async def test_unauthenticated_requests_cannot_spend_the_outer_limit(phone, clock):
    from handlers import noti_ingest

    for _ in range(noti_ingest.AUTHENTICATED_LIMIT_PER_MIN * 2):
        assert (await phone.post(_tx(), token="wrong")).status_code == 401
    assert (await phone.post(_tx())).status_code == 200


def test_the_outer_limit_sits_between_the_capture_ceiling_and_a_cpu_budget():
    """Above the capture ceiling, because every capture spends the outer budget too. Below 120, because a
    16 KB request costs the event loop about 2-5 ms of CPU, and up to about 20 ms for text built from
    characters that expand 18x under NFKD (U+FDFA): 60 a minute is about a second of CPU a minute at the
    very worst, while thousands a minute would be a stall.

    Phase 1: process mode spends far more Sheets quota per notification, so its token ceiling may not exceed the
    capture one, and the transactions it lets through are a share of that ceiling, never more."""
    from handlers import noti_ingest

    assert noti_ingest.TOKEN_LIMIT_PER_MIN < noti_ingest.AUTHENTICATED_LIMIT_PER_MIN <= 120
    assert noti_ingest.PROCESS_LIMIT_PER_MIN <= noti_ingest.PROCESS_TOKEN_LIMIT_PER_MIN <= noti_ingest.TOKEN_LIMIT_PER_MIN


# ─── Raw control characters, budgets, real sheet failures, concurrency ───

async def test_whitespace_like_controls_become_whitespace_not_nothing(phone):
    """Deleting a TAB glued '+50.000d<TAB>SD<TAB>5.000.000d' into one word (and hid the balance from the anonymiser)."""
    response = await phone.post(_tx(body="+50.000đ\tSD\t5.000.000đ\x0b!\x0c", title="a\rb"))
    assert response.status_code == 200
    row = phone.rows()[0]
    assert row[6] == "+50.000đ SD 5.000.000đ !"
    assert row[4] == "a\nb"


async def test_a_raw_newline_or_tab_inside_the_json_string_is_accepted(phone):
    """What a macro that pastes the notification text unescaped sends for a two-line push."""
    raw = b'{"platform":"android","bank_hint":"tcb","body":"TK 1903***888 +2,000,000 VND\nSD 5,000,000 VND\tOK"}'
    response = await phone.post(raw=raw)
    assert response.status_code == 200
    assert phone.rows()[0][6] == "TK 1903***888 +2,000,000 VND\nSD 5,000,000 VND OK"
    # A stray quote still breaks the JSON, and a repeated key is still refused.
    assert (await phone.post(raw=b'{"platform":"android","body":"say "hi" now"}')).status_code == 400
    assert (await phone.post(raw=b'{"platform":"ios","body":"a\nb","body":"c"}')).status_code == 400


async def test_oversized_and_disabled_requests_do_not_spend_the_rate_budget(phone, monkeypatch, clock):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 2)
    for _ in range(5):
        assert (await phone.post(raw=b"x" * (16 * 1024 + 1))).status_code == 413
    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", "")
    for _ in range(5):
        assert (await phone.post(_tx())).status_code == 503
    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", SECRET)
    assert [(await phone.post(_tx())).status_code for _ in range(3)] == [200, 200, 429]


async def test_a_failed_sheet_write_still_spends_the_budget(phone, monkeypatch, clock):
    """A phone retrying into a struggling Sheets API must not be able to hammer it."""
    import sheets as sh
    from handlers import noti_ingest

    def down(_values):
        raise RuntimeError("Sheets is down")

    monkeypatch.setattr(noti_ingest, "NOTI_RATE_LIMIT_PER_MIN", 2)
    monkeypatch.setattr(sh, "append_noti_inbox_row", down)
    assert [(await phone.post(_tx())).status_code for _ in range(3)] == [503, 503, 429]


async def test_real_sheet_errors_through_the_writer_are_503_and_the_retry_lands(phone, monkeypatch):
    """Drives the real append_noti_inbox_row, not a stand-in: a tab that cannot be created, then a row that cannot be appended."""
    def raiser(*_args, **_kwargs):
        raise RuntimeError("Google API error")

    with monkeypatch.context() as patched:
        patched.setattr(phone.ss, "add_worksheet", raiser)
        assert (await phone.post(_tx())).status_code == 503
    assert "Noti Inbox" not in phone.ss._sheets

    assert (await phone.post(_tx(body="first 1,000 VND"))).status_code == 200
    with monkeypatch.context() as patched:
        patched.setattr(phone.ss._sheets["Noti Inbox"], "append_row", raiser)
        assert (await phone.post(_tx(body="second 2,000 VND"))).status_code == 503
    assert (await phone.post(_tx(body="second 2,000 VND"))).status_code == 200
    assert [r[6] for r in phone.rows()] == ["first 1,000 VND", "second 2,000 VND"]


def test_two_first_captures_at_once_create_the_tab_once_and_keep_both_rows(fake_ss, monkeypatch):
    """The endpoint writes from worker threads. Unserialised, both see no tab and both create it
    (the second replaces the first, losing its row), or one appends before the header is written."""
    import threading
    import time

    import sheets as sh

    created = []
    real_add = fake_ss.add_worksheet

    def slow_add(title, rows=100, cols=26):
        created.append(title)
        time.sleep(0.05)
        return real_add(title, rows, cols)

    monkeypatch.setattr(fake_ss, "add_worksheet", slow_add)
    errors = []

    def write(n):
        try:
            sh.append_noti_inbox_row({"platform": "ios", "body": f"b{n}", "status": "captured"})
        except Exception as exc:  # pragma: no cover - the assertion below reports it
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [] and created == ["Noti Inbox"]
    rows = fake_ss._sheets["Noti Inbox"].get_all_values()
    assert rows[0] == sh.NOTI_INBOX_HEADER
    assert sorted(r[6] for r in rows[1:]) == ["b0", "b1", "b2", "b3"]


# ─── Logging ─────────────────────────────────────────────────────

async def test_one_log_line_per_request_and_never_any_text(phone, capsys):
    secret_words = ("MEMO-SECRET", "TITLE-SECRET", "device-private-id", SECRET)
    await phone.post(_tx(
        title="TITLE-SECRET", body="MEMO-SECRET 50,000 VND", device_id="device-private-id",
    ))
    await phone.post(_tx(), token="wrong")
    await phone.post(_tx(body="Mã OTP 482913 MEMO-SECRET"))
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[noti]")]

    assert len(lines) == 3
    assert re.fullmatch(
        r"\[noti\] platform=android src=tcb chars=22 outcome=captured http=200 ms=\d+", lines[0]
    )
    assert "outcome=unauthorized http=401" in lines[1]
    assert "outcome=dropped_otp http=200" in lines[2]
    assert not any(word in line for line in lines for word in secret_words)


async def test_a_client_chosen_label_cannot_forge_a_log_line(phone, capsys):
    await phone.post(_tx(bank_hint="tcb\n[noti] outcome=forged http=200 ms=0", app_id=""))
    out = capsys.readouterr().out
    assert len([ln for ln in out.splitlines() if ln.startswith("[noti]")]) == 1
    assert "\n[noti] outcome=forged" not in out


# ─── Capture only: the transaction pipeline is untouched ─────────

async def test_a_captured_notification_never_reaches_the_transaction_pipeline(phone, monkeypatch):
    import sheets as sh
    from handlers import sepay

    def must_not_run(*_a, **_k):
        raise AssertionError("capture mode reached the transaction pipeline")

    for name in ("append_transaction", "find_recent_duplicate", "record_excluded_event"):
        monkeypatch.setattr(sh, name, must_not_run)
    for name in ("handle_sepay_webhook", "handle_trusted_email_transaction"):
        monkeypatch.setattr(sepay, name, must_not_run)

    response = await phone.post(_tx())
    assert response.json() == {"ok": True, "status": "captured"}
    assert set(phone.ss._sheets) == {"Noti Inbox"}   # no Transactions, no Excluded Events


@pytest.mark.parametrize("module", ["noti_ingest", "noti_payload"])
def test_capture_modules_do_not_import_the_transaction_path(module):
    """Phase 1 changed what this can pin. noti_ingest now imports handlers.noti_process, which imports the pipeline
    (handlers.sepay), so "capture never reaches the pipeline" is a runtime property, checked by spies (above, and
    in test_noti_webhook.py). What is still true and pinned here: neither module imports the pipeline DIRECTLY,
    noti_process is noti_ingest's one door to it, and noti_payload stays pure (no bot module at all)."""
    tree = ast.parse((ROOT / "handlers" / f"{module}.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {f"{node.module}.{a.name}" for a in node.names}
    forbidden = {"handlers.sepay", "handlers.email_parser", "handlers.account_resolver"}
    assert not imported & forbidden
    if module == "noti_ingest":
        assert "handlers.noti_process" in imported
    else:
        assert not {name.split(".")[0] for name in imported} & {"handlers", "sheets", "config", "main"}


# ─── Configuration ───────────────────────────────────────────────

def test_startup_warns_when_the_secret_is_unset(monkeypatch):
    from handlers import noti_ingest

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", "")
    (note,) = noti_ingest.startup_warnings()
    assert "NOTI_SECRET" in note and "disabled" in note

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", SECRET)
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "capture")
    assert noti_ingest.startup_warnings() == []
    # Phase 1: "process" is a real mode now (the default); an unknown value is what earns the warning.
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "process")
    assert noti_ingest.startup_warnings() == []
    monkeypatch.setattr(noti_ingest, "NOTI_MODE", "batch")
    (note,) = noti_ingest.startup_warnings()
    assert "NOTI_MODE" in note and "capture" in note


def _load_config(monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda: False)  # ignore a developer's .env
    spec = importlib.util.spec_from_file_location("config_noti_test", ROOT / "config.py")
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    return config


def test_noti_settings_have_safe_defaults(monkeypatch):
    for name in ("NOTI_SECRET", "NOTI_MODE", "NOTI_MAX_BODY_CHARS", "NOTI_RATE_LIMIT_PER_MIN"):
        monkeypatch.delenv(name, raising=False)
    config = _load_config(monkeypatch)
    assert config.NOTI_SECRET == ""
    assert config.NOTI_MODE == "process"                 # Phase 1: the default records transactions
    assert config.NOTI_MAX_BODY_CHARS == 2000
    assert config.NOTI_RATE_LIMIT_PER_MIN == 5
    assert config.SHEETS.NOTI_INBOX == "Noti Inbox"


def test_noti_settings_read_the_environment(monkeypatch):
    monkeypatch.setenv("NOTI_SECRET", f"  {SECRET}\n")   # a pasted value with stray whitespace
    monkeypatch.setenv("NOTI_MODE", " Capture ")
    monkeypatch.setenv("NOTI_MAX_BODY_CHARS", "500")
    monkeypatch.setenv("NOTI_RATE_LIMIT_PER_MIN", "not-a-number")
    config = _load_config(monkeypatch)
    assert config.NOTI_SECRET == SECRET
    assert config.NOTI_MODE == "capture"
    assert config.NOTI_MAX_BODY_CHARS == 500
    assert config.NOTI_RATE_LIMIT_PER_MIN == 5            # unparseable -> the default


def test_production_still_boots_without_noti_secret(monkeypatch, tmp_path):
    """The secret is optional: a deploy that lands before the variable exists must not crash the bot."""
    credential_path = tmp_path / "credentials.json"
    credential_path.write_text("{}", encoding="utf-8")
    for name, value in {
        "BOT_TOKEN": "123456:production-token", "CHAT_ID": "123", "SHEET_ID": "sheet-id",
        "GOOGLE_CREDS": str(credential_path), "SEPAY_SECRET": "a", "EMAIL_SECRET": "b",
        "TELEGRAM_WEBHOOK_SECRET": "c", "CRON_SECRET": "d",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GOOGLE_CREDS_JSON", raising=False)
    monkeypatch.delenv("NOTI_SECRET", raising=False)
    monkeypatch.setattr(Credentials, "from_service_account_file", staticmethod(lambda path: object()))

    config = _load_config(monkeypatch)
    assert config.NOTI_SECRET == ""


def test_env_example_documents_the_noti_settings():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in ("NOTI_SECRET", "NOTI_MODE", "NOTI_MAX_BODY_CHARS", "NOTI_RATE_LIMIT_PER_MIN"):
        assert re.search(rf"^#?\s*{name}=", example, re.M), name


# ─── The simulator speaks the endpoint's contract ────────────────

def _load_sim():
    spec = importlib.util.spec_from_file_location("sim_webhook_under_test", ROOT / "scripts" / "sim_webhook.py")
    sim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sim)
    return sim


@pytest.mark.parametrize("command, platform", [("noti-android", "android"), ("noti-ios", "ios")])
async def test_sim_webhook_notifications_are_accepted_by_the_endpoint(phone, monkeypatch, command, platform):
    sim = _load_sim()
    sent = {}
    monkeypatch.setattr(sim, "NOTI_SECRET", SECRET)
    monkeypatch.setattr(sim, "_post", lambda path, payload, headers=None: sent.update(
        path=path, payload=payload, headers=headers) or {"status": 200, "body": ""})
    args = sim.build_parser().parse_args([
        command, "--bank", "tcb", "--app-id", "vn.com.techcombank.bb.app", "--title", "Biến động số dư",
        "--body", "+2,000,000 VND", "--device-id", "sim-1",
    ])
    assert args.func(args)["status"] == 200
    assert sent["path"] == URL

    response = await phone.post(sent["payload"], token=None, headers=sent["headers"])
    assert response.json() == {"ok": True, "status": "captured"}
    stored = phone.rows()[0]
    assert stored[1] == platform and stored[2] == "tcb" and stored[6] == "+2,000,000 VND"


def test_sim_webhook_sends_no_credential_when_none_is_configured(monkeypatch):
    sim = _load_sim()
    sent = {}
    monkeypatch.setattr(sim, "NOTI_SECRET", "")
    monkeypatch.setattr(sim, "_post", lambda path, payload, headers=None: sent.update(headers=headers) or {"status": 0})
    args = sim.build_parser().parse_args(["noti-android", "--body", "x"])
    args.func(args)
    assert sent["headers"] == {}


# ─── Every text field is screened; a headerless tab; the macro template ───

@pytest.mark.parametrize("field", ["notif_key", "device_id", "app_id", "client_version", "posted_at", "bank_hint", "subtitle"])
async def test_an_otp_in_any_stored_field_is_dropped(phone, field):
    """A macro variable mapped to the wrong key must not carry a code past the filter."""
    response = await phone.post(_tx(**{field: "Ma OTP cua ban la 482913"}))
    assert response.json() == {"ok": True, "status": "dropped_otp"}
    # Phase 1: a text-free row instead of none; a code in bank_hint / app_id becomes "?" there.
    (row,) = phone.rows()
    _assert_metadata_only(row)
    assert not any("482913" in cell or "OTP" in cell for cell in row)


async def test_ordinary_values_in_the_other_fields_are_not_mistaken_for_otps(phone):
    response = await phone.post(_tx(
        notif_key="0|vn.com.techcombank.bb.app|1|null|10001", device_id="macrodroid-1",
        client_version="macrodroid 5.62", app_id="vn.com.techcombank.bb.app", subtitle="Techcombank",
    ))
    assert response.json() == {"ok": True, "status": "captured"}


async def test_a_tab_whose_header_write_failed_still_reads_back(phone, monkeypatch):
    """Creating the tab is two calls. If the header write fails, the phone's retry finds an empty tab and
    the first notification lands in row 1: with no header row, every row must still be read as data."""
    import sheets as sh

    real_add = phone.ss.add_worksheet

    def add_then_fail_the_header(title, rows=100, cols=26):
        ws = real_add(title, rows, cols)

        def broken_update(*_a, **_k):
            raise RuntimeError("header write failed")

        ws.update = broken_update
        return ws

    with monkeypatch.context() as patched:
        patched.setattr(phone.ss, "add_worksheet", add_then_fail_the_header)
        assert (await phone.post(_tx(body="first 1,000 VND"))).status_code == 503   # tab created, no header
    assert (await phone.post(_tx(body="second 2,000 VND"))).status_code == 200      # appended to row 1
    assert (await phone.post(_tx(body="third 3,000 VND"))).status_code == 200

    rows = sh.read_noti_inbox()
    assert [r["_row"] for r in rows] == [1, 2]
    assert [r["body"] for r in rows] == ["second 2,000 VND", "third 3,000 VND"]
    assert rows[0]["status"] == "captured" and rows[0]["platform"] == "android"


def _macro_body(memo: str) -> bytes:
    """The MacroDroid template from docs/noti, with {notification} replaced unescaped by `memo`."""
    template = ('{"platform":"android","bank_hint":"tcb","app_id":"vn.com.techcombank.bb.app","title":"Bien dong so du",'
                '"subtitle":"","body":"%s","posted_at":"","notif_key":"1","device_id":"macrodroid-1","client_version":"macrodroid"}')
    return (template % memo).encode("utf-8")


async def test_a_memo_cannot_override_a_key_the_macro_template_lists(phone):
    for key in ("body", "title", "subtitle", "posted_at", "platform", "bank_hint", "notif_key"):
        response = await phone.post(raw=_macro_body('hi","%s":"forged' % key))
        assert response.status_code == 400, key
    assert phone.rows() == []


async def test_a_memo_with_a_new_key_is_accepted_but_the_text_after_it_is_lost(phone):
    """What the MacroDroid guide says: only keys the template lists are protected. A new key is ignored, and
    the stored body ends where the memo closed the string, so a short body is a sign to compare with the push."""
    response = await phone.post(raw=_macro_body('TK 1903***888 +2,000,000 VND ND: hi","zz":"x SD 5,000,000 VND'))
    assert response.status_code == 200
    assert phone.rows()[0][6] == "TK 1903***888 +2,000,000 VND ND: hi"


# ─── Nothing sensitive reaches the log, even from a mis-mapped field ───

@pytest.mark.parametrize("field", ["bank_hint", "app_id"])
@pytest.mark.parametrize("value", [
    "Ma OTP cua ban la 482913", "TK 19031234567888 SD 15234567", "482913", "19031234567888",
    "Ma xac thuc: 482913", "chuyen cho NGUYEN VAN A 15234567", "x" * 100,
    "tk19031234567888", "ref482913", "acct.19031234567888.vnd",       # shaped like a name, but carrying digits
])
async def test_a_mis_mapped_label_never_reaches_the_log(phone, capsys, field, value):
    """bank_hint / app_id are logged as `src`. A macro variable mapped to the wrong key puts the notification there."""
    await phone.post(_tx(**{field: value}))
    logged = capsys.readouterr().out
    for secret in ("482913", "19031234567888", "15234567", "NGUYEN", "OTP", "xxxxxxxxxx"):
        assert secret not in logged, (secret, logged)
    assert all(line.startswith("[noti]") or line.startswith("[sheets]") for line in logged.splitlines() if line)


async def test_a_real_bank_or_package_name_is_still_logged(phone, capsys):
    await phone.post(_tx(bank_hint="tcb", app_id=""))
    await phone.post(_tx(bank_hint="", app_id="vn.com.techcombank.bb.app", device_id="d2"))
    await phone.post(_tx(bank_hint="", app_id="", device_id="d3"))
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[noti]")]
    assert [ln.split()[2] for ln in lines] == ["src=tcb", "src=vn.com.techcombank.bb.app", "src=-"]


async def test_a_dropped_otp_logs_no_label_at_all(phone, capsys):
    await phone.post(_tx(bank_hint="tcb", body="Ma OTP cua ban la 482913"))
    (line,) = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[noti]")]
    assert "src=-" in line and "outcome=dropped_otp" in line and "tcb" not in line


# ─── The OTP filter stays linear on hostile text ─────────────────

@pytest.mark.parametrize("hostile", [
    "ma" + " " * 16000 + "x", "ma " * 5000, "ma so " * 2500, "one" + "-" * 16000 + "tim",
    "is your " * 2000 + "xx", "is your " + "a " * 7000, "code is" + " " * 16000, "code is " + ":" * 8000 + "1",
    "do not " * 2300, "don" + "'" * 16000, "mat " * 4000, "de xac " * 2300, "khong chia se " * 1100,
    "ma cua ban " * 1400, "otps " * 3000, "ma" + "_" * 16000 + "pin", "ma\n\t" * 5000, "login" + "_" * 16000 + "cod",
    "\u200b" * 16000, "\ufdfa" * 5000,       # invisible characters; characters that expand 18x under NFKD
    # FT-034 review: "_" is both a separator and a word character, so "your" / "<app>" + one word + "code" was cubic
    # (16.8 s for 3,200 underscores); and the worst case of every rule FT-034 added.
    "your" + "_" * 16000 + "x", "google" + "_" * 16000 + "x", "zalo" + "_a" * 8000, "your_code_" * 1600,
    "pin" + " " * 16000 + ":" + " " * 16000 + "x", "1234" + "_" * 16000 + "is", "482913" + "." * 16000,
    "khong" + "_" * 16000 + "chia", "use" + "_" * 16000 + "1234", "hieu" + "_" * 16000 + "luc",
])
def test_the_otp_filter_is_linear_on_hostile_text(hostile):
    """The filter runs on the event loop over up to 16 KB of attacker-chosen text: a quadratic pattern in the
    phrase list would be a denial of service."""
    import time

    from handlers.noti_payload import looks_like_otp

    started = time.monotonic()
    looks_like_otp(hostile, hostile)
    assert time.monotonic() - started < 1.0


# ─── One definition of "looks like a bank or package name" ───────

@pytest.mark.parametrize("value, max_chars, expected", [
    ("tcb", 40, True), ("cake", 40, True), ("vn.com.techcombank.bb.app", 40, True), ("com.example.app2", 40, True),
    ("bank-1", 40, True), ("a_b.c-d", 40, True),
    ("19031234567888", 40, False), ("tk19031234567888", 40, False), ("acct.19031234567888.vnd", 40, False),
    ("ref482913", 40, False), ("482913", 40, False), ("tcb2026", 40, False),
    ("tcb123", 40, True),                                        # a run of 3 digits is fine, 4 is not
    ("a b", 40, False), ("a\nb", 40, False), (".hidden", 40, False), ("-x", 40, False), ("a..b", 40, False),
    ("", 40, False), ("a" * 40, 40, True), ("a" * 41, 40, False), ("a" * 100, 100, True), ("a" * 101, 100, False),
])
def test_looks_like_label(value, max_chars, expected):
    from handlers.noti_payload import looks_like_label

    assert looks_like_label(value, max_chars) is expected


# ─── A hung write, a client that disconnects, the startup warning ───

def test_a_write_that_never_returns_does_not_block_the_next_capture_forever(fake_ss, monkeypatch):
    """One Sheets call with no HTTP timeout can hang. It holds the inbox lock; the next capture must get a
    prompt, retryable error instead of waiting behind it for good."""
    import threading
    import time

    import sheets as sh

    started, release = threading.Event(), threading.Event()

    class Hung:
        def append_row(self, row, value_input_option=None):
            started.set()
            release.wait(10)

    real_ensure = sh._ensure_noti_inbox_tab
    monkeypatch.setattr(sh, "_NOTI_INBOX_LOCK_WAIT_SEC", 0.2)
    monkeypatch.setattr(sh, "_ensure_noti_inbox_tab", lambda: Hung())
    first = threading.Thread(target=lambda: sh.append_noti_inbox_row({"platform": "ios", "body": "first"}))
    first.start()
    assert started.wait(5)

    began = time.monotonic()
    with pytest.raises(TimeoutError):
        sh.append_noti_inbox_row({"platform": "ios", "body": "second"})
    assert time.monotonic() - began < 3

    release.set()
    first.join(5)
    monkeypatch.setattr(sh, "_ensure_noti_inbox_tab", real_ensure)
    sh.append_noti_inbox_row({"platform": "ios", "body": "third"})            # the lock was released
    assert [r[6] for r in fake_ss._sheets["Noti Inbox"].get_all_values()[1:]] == ["third"]


async def test_a_busy_inbox_is_a_retryable_503_not_a_hang(phone, monkeypatch, capsys):
    import sheets as sh

    def busy(_values):
        raise TimeoutError("another Noti Inbox write is still running")

    monkeypatch.setattr(sh, "append_noti_inbox_row", busy)
    response = await phone.post(_tx())
    assert response.status_code == 503
    assert response.json() == {"ok": False, "error": "retryable processing failure"}
    assert "TimeoutError" in capsys.readouterr().out


async def test_a_client_that_disconnects_mid_upload_gets_a_400_and_stores_nothing(phone, capsys):
    """Calls the handler directly: httpx's transport cannot drop a connection half way through a body."""
    from starlette.requests import ClientDisconnect

    from handlers import noti_ingest

    class DroppedRequest:
        headers = {"authorization": f"Bearer {SECRET}"}

        async def stream(self):
            raise ClientDisconnect()
            yield b""                                      # makes this an async generator

    response = await noti_ingest.handle_notification_request(DroppedRequest())
    assert response.status_code == 400
    assert phone.rows() == []
    assert "outcome=client_disconnected http=400" in capsys.readouterr().out


async def test_startup_prints_the_noti_warnings(monkeypatch, capsys):
    """main.on_startup is what makes startup_warnings() visible in the Railway log."""
    import asyncio

    import main
    from handlers import noti_ingest

    async def no_telegram():
        return None

    monkeypatch.setattr(main, "_set_telegram_commands_safe", no_telegram)
    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", "")
    await main.on_startup()
    await asyncio.sleep(0)                                  # let the task it creates finish
    out = capsys.readouterr().out
    assert "[startup] NOTI_SECRET not set: POST /webhook/notification is disabled (503)" in out

    monkeypatch.setattr(noti_ingest, "NOTI_SECRET", SECRET)
    await main.on_startup()
    await asyncio.sleep(0)
    assert "NOTI_SECRET" not in capsys.readouterr().out
