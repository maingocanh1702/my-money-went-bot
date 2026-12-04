"""scripts/noti_anonymise.py — what a committed fixture may and may not still contain.

The rules come from the phase brief: account and card numbers keep only their
last 4 digits (the owner's two Techcombank accounts share their last 3, so 3
merged them), personal names become NGUYEN VAN A, balances keep their format
with the digits replaced, and transaction amounts and dates stay exactly as
they were because the parser tests are written against them.
"""
import sys
import time
import unicodedata
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import noti_anonymise as anon  # noqa: E402


def test_the_documented_example():
    assert anon.anonymise_text("19031234567888") == "**********7888"


@pytest.mark.parametrize("raw, expected", [
    ("TK 19031234567888 +2,000,000 VND", "TK **********7888 +2,000,000 VND"),
    ("Thẻ 4111111111111111 vừa thanh toán", "Thẻ ************1111 vừa thanh toán"),
    ("SDT 0912345678", "SDT ******5678"),
    ("lien he +84912345678", "lien he +*******5678"),
    ("TK 1903***888", "TK *******888"),               # already partly masked: the leading digits go too
    ("TK 1903******5678", "TK **********5678"),        # ... even when 4 digits are left at the end
    ("TK 1903123456**", "TK ************"),            # a digit that does not touch the end is not a LAST digit
    ("STK: 190312345678 ", "STK: ********5678 "),
    ("Số tài khoản 190312345678: +100,000", "Số tài khoản ********5678: +100,000"),
    ("Account 12345", "Account *2345"),                # one digit more than is kept: the first goes
    ("the x12345", "the x*2345"),
    ("TK1234567890 +2,000,000 VND", "TK******7890 +2,000,000 VND"),         # the number glued to its label
    ("STK1903123456", "STK******3456"),
    ("Account: 19031234561111", "Account: **********1111"),                  # TCB prints the whole number
    ("toi nguyenvanan@gmail.com chuyen tien", "toi ***@gmail.com chuyen tien"),   # an e-mail typed into a memo
    ("x.y+z@sub-domain.vn", "***@sub-domain.vn"),
    ("mail: a.b@c.co, sdt 0912345678", "mail: ***@c.co, sdt ******5678"),
])
def test_account_card_and_phone_numbers_keep_only_their_last_4_digits(raw, expected):
    assert anon.anonymise_text(raw) == expected


def test_two_accounts_that_share_their_last_3_digits_stay_apart():
    """The reason for 4: with 3, the owner's accounts ...7111 and ...2111 both became ***111 and two
    fixtures could no longer say which account a notification came from."""
    account_a = anon.anonymise_text("Account: 19031234567111")
    account_b = anon.anonymise_text("Account: 19039876542111")
    assert account_a == "Account: **********7111" and account_b == "Account: **********2111"
    assert account_a != account_b


@pytest.mark.parametrize("text", [
    "+2,000,000 VND", "-50.000đ", "GD -350,000d tai quan", "+1.500.000 VND", "50000d",
    "luc 03/11/2026 14:05", "2026-11-03T14:05:09+07:00", "ngay 03-11-2026",
    "+5000000000 VND",                               # a 10-digit AMOUNT is not an account number
    "Biến động số dư: 2.000.000 VND",                # the title phrase, not a balance label
    "Biến động số dư\n+2,000,000 VND",
    "So du: -500,000 VND",                           # a signed figure is a delta, not a balance
    "Mã GD: 123456789012", "Ma giao dich 123456789012", "FT26307123456789", "Ref: 998877665544",
    "SIEU THI ABC", "Thanh toan tai HA NOI", "nguyen van a all lowercase is not capitalised",
    "x2", "xxxx", "xxx", "****", "OK", "",
    # a run of 4 digits is already only the last 4: a year or a card suffix is not an account number
    "2026", "nam 2026", "TK 2026", "the 2026", "Account 1234", "Thẻ ****1234", "the x1234 GD", "STK 0001",
    "ID 4x23", "TK 12*3",                                            # fewer digits than are kept: nothing to hide
    # the committed fixtures are in their final form: the exporter must not change them again
    "Account: ******1111", "Account: ******2222", "Balance: VND 9,999,999",
    "Account: ******1111\nBalance: VND 9,999,999\nNGUYEN VAN A chuyen tien",
    "Account: ******2222\nBalance: VND 99,999\nNGUYEN VAN A chuyen tien",
    "Account: ******1111\nBalance: VND 9,999,999\nNGUYEN VAN A. Ma tham chieu 123456",
    # an amount written WITHOUT separators, behind a label or a sign: it is the figure the parser tests need
    "Thanh toan the 500000 VND", "Tai khoan: -500000 VND", "TK 5000000d", "Card 250000 VND", "STK +1200000đ",
    "Tai khoan: -5000000", "TK +1200000 chuyen khoan",             # a signed figure is an amount even without a unit
    "Card 250000 đồng", "STK 5000000 dong", "Tai khoan 1500000 đ",   # dong is a currency too
    "Thanh toan Thai Lan -350.000đ",                                 # THAI alone is a country, not a family name
    "SD 500đ",                                                       # a balance under 1.000 is not masked
    "SIEU THI ABC", "Thanh toan SIEU THI BIG C",                     # a supermarket, not Thi
    "Mua VAN PHONG pham", "THANH TOAN VAN PHONG PHAM", "Chuyen VAN PHONG",   # stationery, not a name
    "Số dư thay đổi 500.000đ", "So du tang 2.000.000 VND", "So du giam 50.000 VND",   # the CHANGE, not a balance
    "x@y", "=@SUM(1+1)", "gui @ nha",                                # not an e-mail address
])
def test_amounts_dates_references_and_ordinary_words_are_left_alone(text):
    assert anon.anonymise_text(text) == text


@pytest.mark.parametrize("raw, expected", [
    ("NGUYEN VAN A chuyen tien", "NGUYEN VAN A chuyen tien"),
    ("TRAN THI BICH NGOC chuyen tien", "NGUYEN VAN A chuyen tien"),
    ("Nguyễn Văn Bình gửi", "NGUYEN VAN A gửi"),
    ("ND: MBVCB.123456.PHAM MINH TUAN thanh toan", "ND: MBVCB.123456.NGUYEN VAN A thanh toan"),
    ("TRAN VAN B CHUYEN TIEN", "NGUYEN VAN A CHUYEN TIEN"),   # the memo verb is not part of the name
    ("HO THI LAN gui tien", "NGUYEN VAN A gui tien"),         # Hồ: also an ordinary word, so needs Thi/Van
    ("DO VAN BINH nap tien", "NGUYEN VAN A nap tien"),
    ("tu LE HOANG LONG den ban", "tu NGUYEN VAN A den ban"),
    ("Dang Thi Hoa va Bui Van Nam", "NGUYEN VAN A va NGUYEN VAN A"),
    ("DAO MINH TUAN", "NGUYEN VAN A"), ("LUU THI HOA", "NGUYEN VAN A"), ("PHUNG VAN NAM", "NGUYEN VAN A"),
    ("THAI VAN BINH chuyen", "NGUYEN VAN A chuyen"),                       # THAI is ambiguous: needs Van/Thi
    # a family name that is not on the list, with Van/Thi and one more capitalised word after it
    ("LAI VAN AN chuyen tien", "NGUYEN VAN A chuyen tien"), ("TONG THI HOA", "NGUYEN VAN A"),
    ("CHU VAN BINH", "NGUYEN VAN A"), ("KIM THI LAN", "NGUYEN VAN A"), ("Lại Văn An", "NGUYEN VAN A"),
    ("Luong Van An", "NGUYEN VAN A"),
    # an UPPER-CASE name without diacritics whose family name is also an ordinary word: no Van/Thi needed
    ("MAI KIM LAN", "NGUYEN VAN A"),                                        # the real sample that slipped through
    ("MAI KIM LAN chuyen tien", "NGUYEN VAN A chuyen tien"),
    ("MAI KIM LAN CHUYEN TIEN", "NGUYEN VAN A CHUYEN TIEN"),                # the memo verb is not part of the name
    ("MBVCB.123456.MAI KIM LAN thanh toan", "MBVCB.123456.NGUYEN VAN A thanh toan"),
    ("tu MAI KIM LAN den ban", "tu NGUYEN VAN A den ban"),
    ("HA MY LINH gui tien", "NGUYEN VAN A gui tien"), ("DO MINH TUAN nap tien", "NGUYEN VAN A nap tien"),
    ("LAM ANH TUAN", "NGUYEN VAN A"), ("CAO MINH QUAN", "NGUYEN VAN A"), ("TA QUANG BUU", "NGUYEN VAN A"),
    ("CHAU MINH ANH", "NGUYEN VAN A"), ("THAI MINH ANH", "NGUYEN VAN A"), ("HO NGOC DIEP gui", "NGUYEN VAN A gui"),
    ("TO HOAI NAM", "NGUYEN VAN A"), ("MAI ANH", "NGUYEN VAN A"),            # two words are enough
    ("DO MINH T den ban", "NGUYEN VAN A den ban"),                           # a one-letter initial closes the name ...
    ("MAI NGOC A BANK", "NGUYEN VAN A BANK"),                                # ... and nothing after it joins
    ("TRAN VAN B LE VAN C", "NGUYEN VAN A NGUYEN VAN A"),                    # two names side by side, one initial each
    ("MAI NGỌC ANH chuyển tiền", "NGUYEN VAN A chuyển tiền"),                # the same name with diacritics
    ("TRAN VAN B NOI DUNG", "NGUYEN VAN A NOI DUNG"),                        # "noi dung" is the memo label
    ("NGUYEN KHA DUNG chuyen tien", "NGUYEN VAN A chuyen tien"),             # a name that spells the label "kha dung"
])
def test_personal_names_become_the_placeholder(raw, expected):
    assert anon.anonymise_text(raw) == expected


@pytest.mark.parametrize("text", [
    # the notification's own words and ordinary all-capital banking text
    "BIEN DONG SO DU", "THANH TOAN THE", "CHUYEN KHOAN", "SIEU THI ABC", "MUA VAN PHONG PHAM",
    "VND", "TCB", "OTP", "SD", "BIEN DONG SO DU +2,000,000 VND",
    "TAI KHOAN", "NGAN HANG TMCP KY THUONG VIET NAM", "NOI DUNG CHUYEN KHOAN", "SO DU KHA DUNG",
    "GIAO DICH THANH CONG", "MA GIAO DICH", "NAP TIEN DIEN THOAI", "THANH TOAN HOA DON", "HOAN TIEN",
    "TIEN DIEN THANG 11", "THANH TOAN TIEN NHA", "MUA HANG ONLINE", "RUT TIEN ATM", "TECHCOMBANK",
    "TRA GOP THE TIN DUNG", "GUI TIEN TIET KIEM", "CK NHANH 24/7", "PHI DUY TRI TAI KHOAN", "LAI SUAT TIEN GUI",
    # a family name that ends here, or is followed by a word that is never part of a name
    "HA NOI", "TP HA NOI VIET NAM", "WINMART HA NOI VN", "NOP LE PHI TRUOC BA",
    "CHUYEN TIEN CHO MAI", "THANH TOAN DO",                                   # the family name is the LAST word: no run
    "Do VNPAY xu ly giao dich", "Mai VCB chuyen",                              # "Do" and "Mai" in a sentence are words
    "Thanh toan MAI Linh Taxi",                                                # only a run written ENTIRELY in capitals
])
def test_ordinary_all_capital_banking_text_is_not_taken_for_a_name(text):
    assert anon.anonymise_text(text) == text


def test_an_all_capital_place_that_reads_like_a_name_is_masked_too():
    """Known false positive of the all-capitals rule, accepted on purpose like the street above: a
    fixture that says NGUYEN VAN A for a city loses nothing, one that keeps a stranger's name leaks."""
    assert anon.anonymise_text("GRAB HO CHI MINH VN") == "GRAB NGUYEN VAN A"


@pytest.mark.parametrize("raw, expected", [
    ("TRAN VAN B SD 5,000,000 VND", "NGUYEN VAN A SD 9,999,999 VND"),
    ("Nguyen Van A SD 5,000,000", "NGUYEN VAN A SD 9,999,999"),
    ("MAI KIM LAN SD: 5.000.000đ", "NGUYEN VAN A SD: 9.999.999đ"),
    ("MAI NGOC SD 5,000,000", "NGUYEN VAN A SD 9,999,999"),
    ("MAI NGOC SO DU 5,000,000", "NGUYEN VAN A SO DU 9,999,999"),
    ("MAI NGOC BALANCE: VND 5,000,000", "NGUYEN VAN A BALANCE: VND 9,999,999"),
])
def test_a_name_never_swallows_the_balance_label_after_it(raw, expected):
    """A name run takes up to 4 words: without this stop it ate the SD, the balance pass then found no
    label, and the real balance went into the fixture in clear."""
    assert anon.anonymise_text(raw) == expected


def test_a_real_shaped_techcombank_notification_is_anonymised_end_to_end():
    raw = "Account: 19031234561111\nBalance: VND 5,000,000\nMAI KIM LAN chuyen tien"
    assert anon.anonymise_text(raw) == "Account: **********1111\nBalance: VND 9,999,999\nNGUYEN VAN A chuyen tien"


@pytest.mark.parametrize("raw, expected", [
    ("SD 5,000,000 VND", "SD 9,999,999 VND"),
    ("SD: 5.000.000đ", "SD: 9.999.999đ"),
    ("Số dư: 12.345.678đ", "Số dư: 99.999.999đ"),
    ("Số dư cuối: 1,250,000 VND", "Số dư cuối: 9,999,999 VND"),
    ("So du TK 800.000 VND", "So du TK 999.999 VND"),
    ("Balance: VND 1,250,000", "Balance: VND 9,999,999"),
    ("TK 1903***888 +2,000,000 VND. SD 5,000,000 VND.", "TK *******888 +2,000,000 VND. SD 9,999,999 VND."),
    # every balance-like figure, not only the first, and the card / abbreviation forms
    ("Số dư: 5.000.000 VND, khả dụng 4.000.000 VND", "Số dư: 9.999.999 VND, khả dụng 9.999.999 VND"),
    ("SDC 1.250.000đ SDKD 900.000đ", "SDC 9.999.999đ SDKD 999.999đ"),
    ("Dư nợ: 3.500.000đ", "Dư nợ: 9.999.999đ"),
    ("Hạn mức khả dụng: 6.500.000đ", "Hạn mức khả dụng: 9.999.999đ"),
    # an account number stands between the label and the balance: mask BOTH, and the right figure
    ("Số dư TK 1903***888: 5.000.000 VND", "Số dư TK *******888: 9.999.999 VND"),
    ("So du TK 19031234567888 la 5,000,000 VND", "So du TK **********7888 la 9,999,999 VND"),
    ("SD luc 03/11/2026 14:05: 5.000.000 VND", "SD luc 03/11/2026 14:05: 9.999.999 VND"),   # date and time stay
    # an amount worded as a change: the amount stays, the real balance after it is still masked
    ("Số dư TK 0123456789 tăng 2.000.000 VND", "Số dư TK ******6789 tăng 2.000.000 VND"),
    ("So du TK 12345678901 giam 50,000 VND", "So du TK *******8901 giam 50,000 VND"),
    # a balance with a fraction, in either separator convention; the transaction amount keeps its own
    ("SD: 15,234,567.00 VND", "SD: 99,999,999.99 VND"),
    ("So du: 15.234.567,00 VND", "So du: 99.999.999,99 VND"),
    ("Số dư khả dụng: 15,234,567.50 VND", "Số dư khả dụng: 99,999,999.99 VND"),
    ("SD 15234567.00", "SD 99999999.99"),
    ("+2,000,000.00 VND SD 5,000,000.00", "+2,000,000.00 VND SD 9,999,999.99"),
    ("Số dư TK 0123456789 tăng 2.000.000 VND. SD 5.000.000 VND", "Số dư TK ******6789 tăng 2.000.000 VND. SD 9.999.999 VND"),
])
def test_balances_keep_their_format_but_not_their_digits(raw, expected):
    assert anon.anonymise_text(raw) == expected


def test_a_street_that_reads_like_a_name_is_masked_too():
    """Known false positive, accepted on purpose: over-masking a fixture is harmless,
    leaking a real person's name is not. The owner reads every fixture anyway."""
    assert anon.anonymise_text("Nguyen Hue walking street") == "NGUYEN VAN A walking street"


def test_a_whole_notification_keeps_the_figures_the_parser_needs():
    raw = ("Techcombank: TK 19031234567888 +2,000,000 VND luc 03/11/2026 14:05. "
           "SD 5,000,000 VND. ND: NGUYEN VAN B chuyen tien")
    assert anon.anonymise_text(raw) == (
        "Techcombank: TK **********7888 +2,000,000 VND luc 03/11/2026 14:05. "
        "SD 9,999,999 VND. ND: NGUYEN VAN A chuyen tien"
    )


def test_it_is_idempotent_and_accepts_decomposed_unicode():
    raw = "Số dư: 5.000.000đ TK 1903***888 Trần Thị B"
    once = anon.anonymise_text(raw)
    assert anon.anonymise_text(once) == once
    assert anon.anonymise_text(unicodedata.normalize("NFD", raw)) == once


@pytest.mark.parametrize("raw", [
    "MAI NGOC A BANK", "NGUYEN VAN A BANK", "TRAN VAN B LE VAN C", "MAI KIM LAN chuyen tien",
    "Account: 19031234561111\nBalance: VND 5,000,000\nMAI KIM LAN CHUYEN TIEN",
])
def test_a_second_pass_over_the_output_changes_nothing(raw):
    """The placeholder ends in an initial, which closes a name: it must not take the next word with it."""
    once = anon.anonymise_text(raw)
    assert anon.anonymise_text(once) == once


@pytest.mark.parametrize("hostile", [
    "x" * 20000 + "1", "*" * 20000, "1" * 20000, ("1 " * 10000), "SD " * 5000,
    "TK " * 5000 + "1234", "Nguyen " * 5000, "Số dư" * 5000, "\x00‮\ud800" * 100,
    "SD " + "1." * 20000, "SD " + "x" * 20000, "SD 12 " * 5000, "Số dư TK " + "*" * 20000 + " 5.000.000",
    "x" * 20000 + "@y.zz", "a@" * 10000, "." * 20000, "a.b@" * 5000, "@" * 20000, "a@b" * 7000,   # e-mail pattern
    # the all-capitals name rule: ~16 KB of capital words, family names everywhere, and one huge word
    "MAI KIM LAN " * 1300, "NGUYEN VAN A " * 1300, "MAI " * 4200, "HA " * 5500, "DO NOT " * 2400, "HA NOI " * 2400,
    "MAI NGOC A SD " * 1200, "BIEN DONG SO DU TAI KHOAN CHUYEN TIEN " * 430, "MAI " + "A" * 16000, ("MAI " * 4 + "\n") * 1000,
])
def test_hostile_text_is_handled_in_reasonable_time(hostile):
    started = time.monotonic()
    anon.anonymise_text(hostile)
    assert time.monotonic() - started < 2.0


def test_a_payload_loses_the_identity_of_the_phone_and_keeps_what_the_parser_needs():
    row = {
        "received_at": "2026-11-03T14:05:12+07:00", "platform": "android", "bank_hint": "tcb",
        "app_id": "vn.com.techcombank.bb.app", "title": "Biến động số dư",
        "subtitle": "TK 19031234567888", "body": "+2,000,000 VND. SD 5,000,000 VND",
        "posted_at": "2026-11-03T14:05:09+07:00", "notif_key": "0|vn.x|1|null|10001",
        "device_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "client_version": "0.1",
        "status": "captured", "note": "private", "_row": 7,
    }
    assert anon.anonymise_payload(row) == {
        "platform": "android", "bank_hint": "tcb", "app_id": "vn.com.techcombank.bb.app",
        "title": "Biến động số dư", "subtitle": "TK **********7888",
        "body": "+2,000,000 VND. SD 9,999,999 VND", "posted_at": "2026-11-03T14:05:09+07:00",
        "notif_key": "", "device_id": "fixture-device", "client_version": "0.1",
    }


def test_a_missing_field_becomes_an_empty_string():
    payload = anon.anonymise_payload({"platform": "ios", "body": "x"})
    assert payload["title"] == payload["bank_hint"] == "" and payload["body"] == "x"
    assert set(payload) == set(anon.PAYLOAD_FIELDS)


def test_remove_balances_drops_only_the_balance_figure():
    assert anon.remove_balances("+2,000,000 VND. SD 5,000,000 VND.") == "+2,000,000 VND. SD  VND."
    assert anon.remove_balances("Biến động số dư: 2.000.000 VND") == "Biến động số dư: 2.000.000 VND"
    assert anon.remove_balances("Số dư: 12.345.678đ\n-50.000đ") == "Số dư: đ\n-50.000đ"


def test_remove_balances_and_the_masks_accept_decomposed_unicode():
    import unicodedata

    nfd = unicodedata.normalize("NFD", "Số dư: 5.000.000đ\n-50.000đ")
    assert anon.remove_balances(nfd) == "Số dư: đ\n-50.000đ"
    assert anon.mask_balances(nfd) == "Số dư: 9.999.999đ\n-50.000đ"
    assert anon.mask_person_names(unicodedata.normalize("NFD", "Nguyễn Văn Bình gửi")) == "NGUYEN VAN A gửi"
    assert anon.mask_person_names(unicodedata.normalize("NFD", "MAI NGỌC ANH chuyển")) == "NGUYEN VAN A chuyển"


def test_client_version_is_anonymised_like_the_text_fields():
    """A macro variable mapped to client_version must not carry an account number into a fixture."""
    payload = anon.anonymise_payload({"platform": "android", "body": "x", "client_version": "TK 19031234567888 SD 5.000.000đ"})
    assert payload["client_version"] == "TK **********7888 SD 9.999.999đ"
    assert anon.anonymise_payload({"platform": "ios", "body": "x", "client_version": "macrodroid 5.62"})["client_version"] == "macrodroid 5.62"
