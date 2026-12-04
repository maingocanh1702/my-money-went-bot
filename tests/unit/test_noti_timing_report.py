"""scripts/noti_timing_report.py — the arrival-time gap between a notification and its email.

The numbers this prints decide whether Phase 1 widens the 180 s dedup window,
so the arithmetic (pairing, percentiles, signs) is pinned here with known gaps.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import noti_timing_report as tr  # noqa: E402

VN = timezone(timedelta(hours=7))
T0 = datetime(2026, 11, 3, 14, 0, 0, tzinfo=VN)
# U+202F, written by its name: an invisible character typed into source is too easy to lose in an edit.
NNBSP = "\N{NARROW NO-BREAK SPACE}"
# "Nov 3, 2026 at 2:00 PM" = T0, the way a real iPhone Shortcut writes posted_at: locale form, no time zone,
# U+202F before PM, minute precision.
IOS_T0 = f"Nov 3, 2026 at 2:00{NNBSP}PM"


def _amount(text):
    return tr.read_money(text)[0]


def _direction(text):
    return tr.read_money(text)[1]


def _iso(delta_sec: float = 0, base: datetime = T0) -> str:
    return (base + timedelta(seconds=delta_sec)).isoformat()


def _inbox(body="+2,000,000 VND", bank="tcb", at=0, status="captured", **extra):
    row = {"bank_hint": bank, "title": "", "subtitle": "", "body": body, "posted_at": _iso(at),
           "received_at": _iso(at + 2), "status": status}
    row.update(extra)
    return row


def _tx(amount="2.000.000", at=0, source="email_tcb:19031234567888", currency="VND"):
    row = [""] * 21
    row[1], row[6], row[7], row[15], row[20] = _iso(at), "Tiền vào", amount, currency, source
    return row


@pytest.mark.parametrize("text, expected", [
    ("+2,000,000 VND", 2_000_000), ("-50.000đ", 50_000), ("GD -350,000d tai quan", 350_000),
    ("VND 1,250,000", 1_250_000), ("Số tiền: 75.000 ₫", 75_000), ("500đ", 500), ("-12.500.000VND", 12_500_000),
    ("TK 1903***888 +2,000,000 VND. SD 5,000,000 VND", 2_000_000),   # the balance is not the amount
    ("SD 5,000,000 VND\n+300.000đ", 300_000),                          # even when it comes first
    ("Biến động số dư: 2.000.000 VND", 2_000_000),
    ("+2,000,000.00 VND", 2_000_000), ("-50.000,50đ", 50_000),      # a fraction is not part of the dong
    ("+2.000.000 dong", 2_000_000), ("-1.250.000 đồng", 1_250_000), ("Nhận 350,000 DONG", 350_000),
    ("chuyen khoan 2000000", None), ("giam 50% hom nay", None), ("500d", None), ("10 days", None),
    ("5 dong", None), ("2 dong tien", None),                         # a small number before "dong" is not money
    ("Số dư TK 0123456789 tăng 2.000.000 VND", 2_000_000),            # an amount worded as a change is the amount
    ("So du TK 12345678901 giam 50,000 VND", 50_000), ("Số dư thay đổi 500.000đ", 500_000),
    ("2 điểm thưởng", None), ("5 đi chơi", None), ("30 đêm", None),   # đ- words are not the dong sign
    ("Tặng 50.000đ.", 50_000), ("+50.000đ, SD 1.000.000đ", 50_000), ("-250.000₫/lần", 250_000),
    ("SD 5,000,000 VND", None), ("", None), (None, None),
])
def test_crude_amount(text, expected):
    assert _amount(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("+2,000,000 VND", "in"), ("-50.000đ", "out"), ("GD - 350,000d", "out"), ("\u2212120.000đ", "out"),
    ("TK 1903***888 +2,000,000 VND. SD 5,000,000 VND", "in"),
    ("SD 5,000,000 VND\n-300.000đ", "out"),               # the balance is skipped, then the sign is read
    ("Số tiền: 75.000 ₫", None), ("VND 1,250,000", None), ("khong co so tien", None), ("", None),
])
def test_crude_direction_is_the_sign_in_front_of_the_amount(text, expected):
    assert _direction(text) == expected


def _when(**row):
    """The notification time the report uses for an inbox row, or None when the row has none."""
    events, _ = tr.notification_events([_inbox(**row)])
    return events[0]["time"] if events else None


@pytest.mark.parametrize("posted_at, expected", [
    ("2026-11-03T14:05:09+07:00", datetime(2026, 11, 3, 14, 5, 9, tzinfo=VN)),
    ("2026-11-03T07:05:09Z", datetime(2026, 11, 3, 14, 5, 9, tzinfo=VN)),
    ("2026-11-03 14:05:09", datetime(2026, 11, 3, 14, 5, 9, tzinfo=VN)),           # no offset = Vietnam time
    (IOS_T0, datetime(2026, 11, 3, 14, 0, 0, tzinfo=VN)),                          # the iPhone locale form
    (f"Nov 3, 2026 at 2:05:30{NNBSP}PM", datetime(2026, 11, 3, 14, 5, 30, tzinfo=VN)),
    ("Nov 3, 2026, 2:05 PM", datetime(2026, 11, 3, 14, 5, 0, tzinfo=VN)),          # plain space before PM
    ("Nov 3, 2026 at 12:05\N{NO-BREAK SPACE}AM", datetime(2026, 11, 3, 0, 5, 0, tzinfo=VN)),   # NBSP; 12 AM = just after midnight
    ("November 3, 2026 at 14:05", datetime(2026, 11, 3, 14, 5, 0, tzinfo=VN)),     # full month name, 24-hour clock
])
def test_notification_time_reads_iso_and_the_ios_locale_form(posted_at, expected):
    assert _when(posted_at=posted_at, received_at=_iso(7)) == expected


def test_a_posted_at_that_is_not_a_time_falls_back_to_received_at_not_to_dropping_the_row():
    """A macro variable mapped to the wrong key puts text in posted_at: the push still counts, at received_at."""
    assert _when(posted_at="hôm qua", received_at=_iso(7)) == T0 + timedelta(seconds=7)
    assert _when(posted_at="03/11/2026 14:00", received_at=_iso(7)) == T0 + timedelta(seconds=7)   # ambiguous: refused
    assert _when(posted_at="hôm qua", received_at="") is None                                   # nothing to go by


def test_a_posted_at_far_after_received_at_is_not_believed():
    """A phone clock that runs ahead must not stretch every gap: the same rule the server applies."""
    assert _when(posted_at=_iso(3600), received_at=_iso(2)) == T0 + timedelta(seconds=2)
    assert _when(posted_at=_iso(300), received_at=_iso(2)) == T0 + timedelta(seconds=300)   # inside 10 minutes: kept


# ─── notifications ───────────────────────────────────────────────

def test_notification_events_keep_captured_rows_with_an_amount_and_a_time():
    rows = [
        _inbox(), _inbox("khuyen mai 50%", bank="tcb"), _inbox(status="dropped_otp"),
        _inbox(bank="CAKE", body="-50.000đ"), _inbox(bank="", body="+10.000đ"),
        _inbox(posted_at="", received_at=_iso(7)), _inbox(posted_at="x", received_at=""),
    ]
    events, no_amount = tr.notification_events(rows)
    assert [(e["bank"], e["amount"]) for e in events] == [
        ("tcb", 2_000_000), ("cake", 50_000), ("?", 10_000), ("tcb", 2_000_000),
    ]
    assert no_amount == {"tcb": 2}          # the promotion, and the row with no usable time
    assert events[3]["time"] == T0 + timedelta(seconds=7)   # received_at stands in for a missing posted_at


def test_the_amount_is_found_in_the_title_or_subtitle_too():
    events, _ = tr.notification_events([_inbox(body="Xem chi tiết", title="+75.000đ")])
    assert events[0]["amount"] == 75_000


# ─── emails ──────────────────────────────────────────────────────

def test_email_events_come_only_from_email_sourced_vnd_rows():
    rows = [
        _tx("50.000", at=1), _tx("50,000", at=2), _tx(50000, at=3), _tx("1.200.000", source="email_cake:cake_cc"),
        _tx("9", source="sepay:1900123456"),            # SePay copy: not an email
        _tx("100.00", currency="HKD", source="email_hangseng:123"),
        _tx(""), _tx("not money"), [""] * 3,          # unreadable or short rows are skipped
        _tx("50.000", source=""),                     # legacy row without a source
    ]
    events = tr.email_events(rows)
    assert [(e["bank"], e["amount"]) for e in events] == [
        ("tcb", 50_000), ("tcb", 50_000), ("tcb", 50_000), ("cake", 1_200_000),
    ]
    assert events[0]["time"] == T0 + timedelta(seconds=1)
    assert [e["direction"] for e in events] == ["in", "in", "in", "in"]      # column G: "Tiền vào"


@pytest.mark.parametrize("kind, direction", [
    ("Tiền vào", "in"), ("tien vao", "in"), ("Tiền ra", "out"), (" TIỀN RA ", "out"), ("chuyển khoản", None), ("", None),
])
def test_email_direction_comes_from_the_transaction_type_column(kind, direction):
    row = _tx()
    row[6] = kind
    assert tr.email_events([row])[0]["direction"] == direction


def test_a_push_with_a_sign_reads_its_direction():
    events, _ = tr.notification_events([_inbox("-50.000đ"), _inbox("+75.000đ"), _inbox("75.000đ")])
    assert [e["direction"] for e in events] == ["out", "in", None]


# ─── pairing ─────────────────────────────────────────────────────

def _event(bank="tcb", amount=100_000, at=0, direction=None):
    return {"bank": bank, "amount": amount, "time": T0 + timedelta(seconds=at), "direction": direction}


def test_a_pair_needs_the_same_amount_inside_the_window():
    notis = [_event(at=100)]
    assert tr.pair_up(notis, [_event(at=0)], 1800) == [(0, 100.0)]
    assert tr.pair_up(notis, [_event(at=0, amount=100_001)], 1800) == []
    assert tr.pair_up(notis, [_event(at=-2000)], 1800) == []         # 2100 s apart: outside
    assert tr.pair_up(notis, [_event(at=-1700)], 1800) == [(0, 1800.0)]  # exactly on the edge counts


def test_a_notification_before_its_email_has_a_negative_gap():
    assert tr.pair_up([_event(at=0)], [_event(at=45)], 1800) == [(0, -45.0)]


def test_directions_must_agree_when_both_sides_know_one():
    assert tr.pair_up([_event(direction="in")], [_event(direction="out")], 1800) == []
    assert tr.pair_up([_event(direction="out")], [_event(direction="out")], 1800) == [(0, 0.0)]
    assert tr.pair_up([_event(direction=None)], [_event(direction="out")], 1800) == [(0, 0.0)]
    assert tr.pair_up([_event(direction="in")], [_event(direction=None)], 1800) == [(0, 0.0)]


def test_a_refund_of_the_same_amount_does_not_steal_the_purchases_email():
    """+500k and -500k within minutes: each push pairs only with the email of its own direction."""
    notis = [_event(amount=500_000, at=0, direction="out"), _event(amount=500_000, at=40, direction="in")]
    emails = [_event(amount=500_000, at=30, direction="in"), _event(amount=500_000, at=5, direction="out")]
    assert sorted(tr.pair_up(notis, emails, 1800)) == [(0, -5.0), (1, 10.0)]


def test_banks_must_agree_unless_the_notification_has_none():
    assert tr.pair_up([_event("cake")], [_event("tcb")], 1800) == []
    assert tr.pair_up([_event("?")], [_event("tcb")], 1800) == [(0, 0.0)]


def test_pairing_is_closest_first_not_first_come():
    """The pushes are listed out of time order. Taking them in list order would pair
    push@100 with email@0 and push@0 with email@100 (gaps +100 and -100); closest-first
    pairs each push with the email it actually belongs to (gaps 0 and 0)."""
    notis = [_event(at=100), _event(at=0)]
    emails = [_event(at=0), _event(at=100)]
    assert sorted(tr.pair_up(notis, emails, 1800)) == [(0, 0.0), (1, 0.0)]


def test_two_purchases_minutes_apart_each_keep_their_own_email():
    notis = [_event(at=0), _event(at=300)]
    emails = [_event(at=-60), _event(at=290)]
    assert sorted(tr.pair_up(notis, emails, 1800)) == [(0, 60.0), (1, 10.0)]


def test_one_email_cannot_serve_two_notifications():
    pairs = tr.pair_up([_event(at=0), _event(at=5)], [_event(at=0)], 1800)
    assert pairs == [(0, 0.0)]


# ─── statistics ──────────────────────────────────────────────────

def test_percentile_is_nearest_rank():
    assert tr.percentile(list(range(1, 101)), 95) == 95
    assert tr.percentile(list(range(1, 101)), 50) == 50
    assert tr.percentile([10, 20, 30], 95) == 30
    assert tr.percentile([7], 95) == 7
    assert tr.percentile([30, 10, 20], 50) == 20            # order does not matter
    assert tr.percentile([-5, -1, 9, 4], 95) == 9


def test_summarise_reports_the_gaps_per_bank():
    inbox = [
        _inbox(bank="tcb", at=10),                                  # pairs with the email at 0:   +10
        _inbox(bank="tcb", at=3600 - 20),                           # email at 3600:               -20
        _inbox(bank="tcb", at=7200 + 200),                          # email at 7200:               +200
        _inbox("khuyen mai", bank="tcb"),                           # no amount
        _inbox("+999.999đ", bank="tcb", at=9000),                   # amount, but no email: unmatched
        _inbox("-50.000đ", bank="cake", at=0),                      # cake has no email at all
    ]
    tx = [_tx(at=0), _tx(at=3600), _tx(at=7200), _tx("50.000", source="email_tcb:1", at=50_000)]
    report = tr.summarise(inbox, tx, 1800)

    assert report["tcb"] == {
        "captured": 5, "no_amount": 1, "matched": 3, "unmatched": 1,
        "min": -20.0, "median": 10.0, "p95": 200.0, "max": 200.0, "p95_abs": 200.0,
    }
    assert report["cake"]["matched"] == 0 and report["cake"]["unmatched"] == 1
    assert report["cake"]["median"] is None and report["cake"]["p95_abs"] is None


def test_an_ios_shortcut_row_pairs_with_its_email_and_the_gap_is_the_minute_rounded_one():
    """posted_at "2:00 PM" is 14:00:00; the email says 14:00:20: the push is 20 s EARLIER than the email, not lost."""
    ios_row = _inbox("+2,000,000 VND", posted_at=IOS_T0, received_at=_iso(4), platform="ios")
    report = tr.summarise([ios_row], [_tx(at=20)], 1800)
    assert report["tcb"]["captured"] == 1 and report["tcb"]["no_amount"] == 0
    assert report["tcb"]["matched"] == 1 and report["tcb"]["median"] == -20.0


def test_ios_and_iso_rows_of_one_bank_are_reported_together():
    rows = [_inbox(posted_at=IOS_T0, received_at=_iso(3)), _inbox(at=3600 - 20)]
    report = tr.summarise(rows, [_tx(at=0), _tx(at=3600)], 1800)
    assert report["tcb"]["matched"] == 2 and report["tcb"]["unmatched"] == 0
    assert sorted((report["tcb"]["min"], report["tcb"]["max"])) == [-20.0, 0.0]


def test_a_bank_with_only_amountless_notifications_still_appears():
    report = tr.summarise([_inbox("Ban co tin nhan moi", bank="hdb")], [], 1800)
    assert report["hdb"]["captured"] == 1 and report["hdb"]["no_amount"] == 1 and report["hdb"]["matched"] == 0


def test_the_report_text_lists_every_bank_and_flags_the_dedup_window():
    report = tr.summarise([_inbox(at=10), _inbox("-5.000đ", bank="cake")], [_tx(at=0)], 1800)
    text = tr.format_report(report, 1800, 180)
    lines = text.splitlines()
    header = next(ln for ln in lines if ln.startswith("bank"))
    assert header.split() == ["bank", "captured", "no_amount", "matched", "unmatched",
                              "min", "median", "p95", "max", "p95_abs"]
    tcb = next(ln for ln in lines if ln.startswith("tcb")).split()
    assert tcb[:5] == ["tcb", "1", "0", "1", "0"] and tcb[5:] == ["10", "10", "10", "10", "10"]
    assert next(ln for ln in lines if ln.startswith("cake")).split()[-5:] == ["-"] * 5
    assert "DEDUP_WINDOW_SEC is 180" in text and "A p95_abs above 150" in text
    assert "negative = the push came first" in text and "+-30 min" in text
    assert "minute precision" in text           # an iOS posted_at blurs the gap by up to a minute


def test_the_dedup_window_in_the_report_is_whatever_the_bot_uses():
    """Not a copy: with another window the threshold moves with it."""
    text = tr.format_report(tr.summarise([_inbox(at=10)], [_tx(at=0)], 1800), 1800, 120)
    assert "DEDUP_WINDOW_SEC is 120" in text and "A p95_abs above 100" in text


def test_main_reports_the_bots_own_dedup_window(monkeypatch, capsys):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_inbox(at=30)])
    monkeypatch.setattr(sh, "_get_tx_rows", lambda force_refresh=False: [_tx(at=0)])
    monkeypatch.setattr(sh, "DEDUP_WINDOW_SEC", 240)
    tr.main([])
    assert "DEDUP_WINDOW_SEC is 240" in capsys.readouterr().out


def test_main_creates_nothing_when_the_inbox_tab_does_not_exist(fake_ss, capsys):
    assert tr.main([]) == 0
    assert "No captured notifications" in capsys.readouterr().out
    assert fake_ss._sheets == {}


# ─── main ────────────────────────────────────────────────────────

def test_main_prints_the_report(monkeypatch, capsys):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_inbox(at=30)])
    monkeypatch.setattr(sh, "_get_tx_rows", lambda force_refresh=False: [_tx(at=0)])
    assert tr.main([]) == 0
    out = capsys.readouterr().out
    assert next(ln for ln in out.splitlines() if ln.startswith("tcb")).split()[3] == "1"


def test_the_window_is_configurable(monkeypatch, capsys):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_inbox(at=900)])
    monkeypatch.setattr(sh, "_get_tx_rows", lambda force_refresh=False: [_tx(at=0)])
    tr.main(["--window-min", "10"])        # 900 s apart, window 600 s
    assert next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("tcb")).split()[3] == "0"
    tr.main(["--window-min", "20"])
    assert next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("tcb")).split()[3] == "1"


def test_main_without_captured_rows_says_so(monkeypatch, capsys):
    import sheets as sh

    monkeypatch.setattr(sh, "read_noti_inbox", lambda: [_inbox(status="dropped_otp")])
    assert tr.main([]) == 0
    assert "No captured notifications" in capsys.readouterr().out


def test_decomposed_unicode_does_not_turn_a_balance_into_the_amount():
    import unicodedata

    for text in ("Số dư: 5.000.000đ\n-50.000đ", "So du 5.000.000 đồng, GD -50.000 đồng"):
        assert _amount(unicodedata.normalize("NFD", text)) == 50_000
        assert _amount(text) == 50_000


def test_a_bank_hint_that_is_not_a_bank_never_reaches_the_report():
    """The report is pasted into a committed file; a mis-mapped macro variable puts the notification in bank_hint."""
    rows = [_inbox("+2,000,000 VND", bank="TK 19031234567888 SD 15,234,567 VND chuyen cho NGUYEN VAN A"),
            _inbox("-50.000đ", bank="Ma xac thuc 482913"), _inbox("+1.000đ", bank="tcb")]
    text = tr.format_report(tr.summarise(rows, [], 1800), 1800, 180)
    for leaked in ("19031234567888", "15,234,567", "NGUYEN", "482913"):
        assert leaked not in text, leaked
    banks = [ln.split()[0] for ln in text.splitlines() if ln[:1].isalpha() or ln[:1] == "?"]
    assert "?" in banks and "tcb" in banks


@pytest.mark.parametrize("value, label", [
    ("TCB", "tcb"), (" cake ", "cake"), ("", "?"), (None, "?"), ("a b", "?"), ("x" * 41, "?"), ("vn.com.x", "vn.com.x"),
    ("19031234567888", "?"), ("tk19031234567888", "?"), ("acct.19031234567888.vnd", "?"), ("ref482913", "?"),
])
def test_bank_label(value, label):
    assert tr.bank_label(value) == label
