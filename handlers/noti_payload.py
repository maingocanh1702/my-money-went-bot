"""
handlers/noti_payload.py — validation and OTP filtering for phone notifications.

Pure functions, no I/O. Notification text is attacker-controlled (whoever sends
money writes the memo) and the same bank apps push one-time passwords, so
everything that arrives at POST /webhook/notification passes through here
before it is stored: control characters stripped, types checked, OTPs refused.
"""
import re
import unicodedata

PLATFORMS = ("android", "ios")
FIELD_MAX_CHARS = 200
_OPTIONAL_FIELDS = (
    "bank_hint", "app_id", "title", "subtitle", "posted_at",
    "notif_key", "device_id", "client_version",
)


_LABEL_SHAPE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*")


def looks_like_label(value: str, max_chars: int = 40) -> bool:
    """True for a bank name or a package name: it starts with a letter, holds only letters, digits, dots,
    hyphens and underscores, is at most max_chars long and has no run of 4 digits.

    bank_hint / app_id are free text up to 200 characters, and a macro variable mapped to the wrong key puts a
    notification there (a code, an account number). The log, the fixture exporter and the timing report all
    print or copy these fields, so they share ONE rule for what counts as a label.
    """
    return (
        0 < len(value) <= max_chars
        and _LABEL_SHAPE.fullmatch(value) is not None
        and re.search(r"\d{4}", value) is None
    )


class PayloadError(ValueError):
    """Well-formed JSON that is not a valid notification (HTTP 422).

    Carries only the field NAME. The value is never echoed back or logged.
    """

    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


def clean_text(value: str) -> str:
    """Drop control characters except newline; replace lone surrogates with U+FFFD.

    NUL, ESC and friends have no place in a sheet cell, and a stray one is how a
    value starts a second line in a log. Newline stays: a notification body can
    legitimately span lines. Whitespace-like controls become whitespace instead
    of vanishing, so "+50.000d<TAB>SD<TAB>5.000.000d" does not glue into one
    word: TAB, VT and FF become a space, CR and NEL a newline.

    A Java/Kotlin client can emit an unpaired surrogate (an emoji cut in half by
    a truncation). Python keeps it as a character that cannot be encoded as
    UTF-8, so the sheet write would fail on every retry: a notification the
    phone can never deliver. U+FFFD is what a lenient decoder would have shown.
    """
    kept = []
    for ch in value.replace("\r\n", "\n"):
        category = unicodedata.category(ch)
        if category == "Cs":
            kept.append("\ufffd")
        elif ch in "\r\x85":
            kept.append("\n")
        elif ch in "\t\x0b\x0c":
            kept.append(" ")
        elif ch == "\n" or category != "Cc":
            kept.append(ch)
    return "".join(kept)


def _optional_text(payload: dict, name: str) -> str:
    value = payload.get(name)
    if value is None:  # absent, or an explicit null from a serializer
        return ""
    if not isinstance(value, str):
        raise PayloadError(name)
    return clean_text(value).strip()


def validate_payload(payload: dict) -> dict:
    """Decoded JSON object -> {field: cleaned str}; "" for an absent optional.

    Required: `platform` ("android" | "ios") and a non-empty string `body`.
    Unknown keys are ignored. Nothing is truncated here: the OTP filter must
    see the whole text, because a code can sit past the truncation point.
    Raises PayloadError(field).
    """
    platform = payload.get("platform")
    if not isinstance(platform, str) or platform.strip().lower() not in PLATFORMS:
        raise PayloadError("platform")
    body = payload.get("body")
    if not isinstance(body, str):
        raise PayloadError("body")
    body = clean_text(body).strip()
    if not body:
        raise PayloadError("body")

    fields = {"platform": platform.strip().lower(), "body": body}
    for name in _OPTIONAL_FIELDS:
        fields[name] = _optional_text(payload, name)
    return fields


def truncate_fields(fields: dict, max_body_chars: int) -> dict:
    """Cap `body` at max_body_chars and every other field at FIELD_MAX_CHARS."""
    return {
        name: value[: max_body_chars if name == "body" else FIELD_MAX_CHARS]
        for name, value in fields.items()
    }


# ─── OTP / verification-code filter ──────────────────────────────

def fold_text(text: str) -> str:
    """Lowercase and strip Vietnamese diacritics ("Mã xác thực" -> "ma xac thuc").

    One comparison form for text typed with and without diacritics; Vietnamese
    SMS and push text arrives both ways. Compatibility forms are folded to plain
    letters (full-width "ＯＴＰ", math-bold "𝐎𝐓𝐏") and invisible format characters
    (zero-width space, soft hyphen, joiners, bidi marks) are dropped, so a
    keyword that is styled or split by them is still the keyword.
    """
    # Lowercase AFTER the compatibility fold: mathematical letters have no case mapping of their own,
    # so "𝐎𝐓𝐏".lower() is unchanged and only becomes plain (upper-case) "OTP" once NFKD has run.
    decomposed = unicodedata.normalize("NFKD", text).lower()
    kept = (c for c in decomposed if unicodedata.category(c) not in ("Mn", "Cf"))
    return "".join(kept).replace("đ", "d")


# A closed list of phrases, matched on folded text. The match stays linear in the text length because no two
# neighbouring repeats can take the same character: a run of separators (_S) is always followed by a literal, a
# digit or [^\W_] (a letter or digit, never "_": \w would also take the underscores _S takes, and "your" followed by
# 16 KB of "_" then cost minutes, FT-034 review); every other window is bounded. test_noti_capture.py and
# test_sec_r1_noti.py time it on hostile text. The phrase alone is enough: a
# Vietnamese OTP message puts the code far from the keyword ("Ma OTP de xac
# nhan giao dich chuyen tien 5,000,000 VND den TK ... la 482913"), so "a code
# next to the word" would let the most common format through.
#
# "otp" has NO leading word boundary so SmartOTP / SoftOTP / eOTP are caught;
# the trailing guard keeps Hotpot, Footprint and OTPBank out. Activation,
# login and access codes, PINs, one-time passwords, the words "password",
# "verify" and "verification" on their own, and the Vietnamese prompts "nhap ma",
# "de dang nhap" and "de hoan tat" are treated as OTPs too, whether the words
# are joined by a space, a hyphen or an underscore, and so are the usual warnings and sentences around
# a code ("do not share this code", "code is 482913", "ma cua ban la 482913").
# A false positive costs one notification that email still covers; a false
# negative stores a live code. A plain "ma GD 123456" (a transaction reference)
# is NOT matched: banks print those on ordinary notifications.
#
# FT-034 (PI-10) added wordings the screen let through: "ma token", "ma bi mat" and "code xac nhan"; a validity in
# minutes ("co hieu luc trong 5 phut"); and, only next to an OTP-length code (_CODE), "PIN: 4829", "your <app> code
# 482-913", "<app> code 48291" for the apps that send login codes, "use 482913 to confirm", "482913 is your ...
# confirmation" and "482913. Khong cung cap cho bat ky ai". The code is what keeps a merchant ("ZALO QR CODE",
# "GOOGLE PLAY CODE" on a card push that has no email copy) or a memo ("khong chia se cho ai", "Use 2026 to pay")
# from dropping a real transaction. Still never a bare "code + digits": "Transaction code: 123456" and "Postal code
# 100000" are ordinary text.
_S = r"[\s_-]+"
_CODE = r"(?:\d{3}[ -]\d{3}|\d{4,8})(?!\d)"   # 4 to 8 digits, or two groups of 3 ("482-913")
_DONT_SHARE = rf"(?:khong|dung){_S}(?:chia{_S}se|cung{_S}cap|tiet{_S}lo){_S}cho{_S}(?:bat{_S}ky{_S})?ai"
_OTP_RE = re.compile(
    r"otps?(?![a-z])"
    r"|\bpasscode\b"
    rf"|\b(?:one[\s_-]*time|temporary){_S}(?:password|code|passcode|pin)\b"
    r"|\b(?:verification|security|confirmation|authentication|auth|login|log[\s_-]*in|sign[\s_-]*in"
    r"|access|activation|2fa|mfa|pin)[\s_-]*code\b"
    rf"|\b(?:ma|code)(?:{_S}so)?{_S}(?:xac{_S}(?:thuc|nhan|minh)|bao{_S}mat|kich{_S}hoat|dang{_S}nhap|truy{_S}cap"
    rf"|pin|token|bi{_S}mat|dung{_S}(?:mot|1){_S}lan)\b"
    rf"|\bmat{_S}(?:khau|ma)\b"
    r"|\b(?:password|passwd|verify|verification)\b"
    rf"|\bnhap{_S}ma\b"
    rf"|\bde{_S}(?:dang{_S}nhap|hoan{_S}tat)\b"
    rf"|\b(?:to|and){_S}(?:sign|log){_S}in\b"
    rf"|\bde{_S}xac{_S}(?:thuc|nhan|minh)\b"
    rf"|\b(?:khong|dung){_S}(?:chia{_S}se|cung{_S}cap|tiet{_S}lo){_S}ma\b"
    rf"|\b{_CODE}\W{{0,5}}{_DONT_SHARE}\b|\b{_DONT_SHARE}\W{{0,5}}{_CODE}"
    rf"|\b(?:do{_S}not|don['\u2019]?t|never){_S}share\b"
    rf"|\byour{_S}code\b"
    rf"|\byour{_S}[^\W_]+{_S}code[\s:]*{_CODE}"
    rf"|\b(?:telegram|whatsapp|viber|zalo|facebook|instagram|google|microsoft|apple)(?:{_S}[^\W_]+)?{_S}code[\s:]*{_CODE}"
    rf"|\bis{_S}your\b[^\n]{{0,40}}?\bcode\b"
    rf"|\b{_CODE}{_S}is{_S}your\b[^\n]{{0,40}}?\b(?:code|confirmation|verification|password|pin)\b"
    rf"|\b(?:use|enter){_S}{_CODE}{_S}(?:as{_S}your|to{_S}(?:confirm|verify|complete|authenticate|authori[sz]e"
    rf"|approve|activate|access|continue|proceed|reset|validate))\b"
    rf"|\bpin\s*:\s*{_CODE}"
    rf"|\bcode{_S}is[\s:]*\d{{4,8}}\b"
    rf"|\bma{_S}cua{_S}(?:ban|quy{_S}khach)\b"
    rf"|\b(?:hieu{_S}luc|het{_S}han)(?:{_S}(?:trong|sau))?{_S}\d{{1,3}}{_S}(?:phut|giay)\b"
    rf"|\b(?:valid{_S}for|expires?{_S}in){_S}\d{{1,3}}{_S}(?:minutes?|mins?|seconds?|secs?)\b"
)
# FT-034 (PI-10): Cyrillic and Greek letters that look like Latin ones ("\u041e\u0422\u0420" in Cyrillic reads as OTP). Applied
# for this screen only, after fold_text: the parsers keep their own folding, so a lookalike can never make a push
# read as a bank's.
_LOOKALIKES = str.maketrans("\u0430\u0432\u0435\u0451\u043a\u043c\u043d\u043e\u0440\u0441\u0442\u0443\u0445\u0456\u0458\u0455\u0501\u04bb\u04cf\u03b1\u03b2\u03b5\u03b9\u03ba\u03bd\u03bf\u03c1\u03c4\u03c5\u03c7\u03b3", "abeekmhopctyxijsdhlabeikvoptuxy")


def looks_like_otp(*texts: str) -> bool:
    """True when any text mentions an OTP / verification code.

    Callers pass EVERY text field they are about to store, not just the title and
    body: a macro variable mapped to the wrong key must not carry a code past the filter.

    A false positive costs one notification that email still covers; a false
    negative stores a live one-time code, which the privacy promise forbids.
    """
    return bool(_OTP_RE.search(fold_text("\n".join(texts)).translate(_LOOKALIKES)))


# ─── Masking before storage ──────────────────────────────────────

_LONG_DIGIT_RUN = re.compile(r"\d{8,}")
# FT-034 (PI-11): the same numbers written in groups, joined by ONE space or dash: "1903 1234 5611 11",
# "0912-345-678", a card in fours, "CCCD 0792 0300 1234". Never dots or commas, and never a line break: those group
# the thousands of the amounts and balances, or end the lines, that the parsers read back from a stored row (a
# deferred push is recorded from that row alone).
_JOIN = r"[   \-‐-–]"
_DIGIT_RUN = re.compile(rf"(?<!\d)\d+(?:{_JOIN}\d+)*")   # maximal: one pass, linear in the text length
_GROUP = re.compile(r"\d+")
# A run of groups next to a currency marker is an amount ("10 000 000 VND", "VND 10 000 000", "12 345 678d"), whatever
# the thousands are joined with: it is never read as an account number (FT-034 review).
_CURRENCY_AFTER = re.compile(
    r"[   ]?(?:vn[dđ]|đồng|dong|đ|₫|hkd|usd|sgd|eur|d)(?![^\W\d_])", re.IGNORECASE)
_CURRENCY_BEFORE = re.compile(r"(?:vn[dđ]|đ|₫|hkd|usd|sgd|eur)[   ]?\Z", re.IGNORECASE)
_ATTACHED = re.compile(r"(?:\d[/:.,]|\*)\Z")   # the end of a date, time, amount or mask a first group belongs to


def _keep_last_four(text: str) -> str:
    """Every digit but the last 4 a star; every other character (a joiner) where it was."""
    hide = sum(c.isdecimal() for c in text) - 4
    out = []
    for c in text:
        if hide > 0 and c.isdecimal():
            c, hide = "*", hide - 1
        out.append(c)
    return "".join(out)


def _holds_a_long_number(sizes: list) -> bool:
    """Whether groups of these sizes hold a number of 8+ digits: a group of 8+, or groups that read as one number.
    A group between two others has 3+ digits, so a date and a time never read as one ("2026-12-04 17:26" is
    2026-12 and 04 17)."""
    if max(sizes) >= 8:
        return True
    i = 0
    while i < len(sizes) - 1:
        j = i + 1
        while j < len(sizes) - 1 and sizes[j] >= 3:
            j += 1
        if sum(sizes[i:j + 1]) >= 8:
            return True
        i = j + 1
    return False


def _mask_each_long_group(text: str) -> str:
    """Each group of 8+ digits on its own, its last 4 kept: the rule from before FT-034."""
    return _LONG_DIGIT_RUN.sub(lambda m: "*" * (len(m.group()) - 4) + m.group()[-4:], text)


def _mask_run(match: re.Match) -> str:
    run, text, start = match.group(), match.string, match.start()
    groups = [group.start() for group in _GROUP.finditer(run)]
    # The marker is looked for right after the run, or in the 5 characters before it: the pass stays linear.
    amount = _CURRENCY_AFTER.match(text, match.end()) or _CURRENCY_BEFORE.search(text, max(0, start - 5), start)
    # A first group that continues a token before it ("04/12 1903...", "17:26 ...", a masked "****5678 1234") is
    # not part of the number after it: a date keeps its day, and masking twice changes nothing.
    head = 1 if len(groups) > 1 and _ATTACHED.search(text, max(0, start - 2), start) else 0
    # A run holding a group of 8+ digits is never an amount: masking splits such a run, and the piece
    # left away from the marker would be masked again on a second pass (stored row != live push).
    if (amount and max(len(g) for g in _GROUP.findall(run)) < 8) or len(groups) - head < 2:
        return _mask_each_long_group(run)
    number = run[groups[head]:]
    sizes = [len(group) for group in _GROUP.findall(number)]
    # Groups: one number, masked whole (no group of it left readable) when it holds 8+ digits.
    return _mask_each_long_group(run[:groups[head]]) + (_keep_last_four(number) if _holds_a_long_number(sizes)
                                                        else number)


def mask_long_digit_runs(text: str) -> str:
    """Every number of 8 or more digits -> stars, keeping its last 4 ("19031234561111" -> "**********1111"), whether
    its digits are written together or in groups joined by one space or dash ("1903 1234 5611 11" ->
    "**** **** **11 11"; "1903 12345611 11" -> "**** ******11 11": a run of groups is masked whole). A run of
    groups next to a currency marker is an amount and keeps its groups.

    TCB pushes print the whole account number and Noti Inbox keeps the text for weeks, so title, subtitle
    and body are masked before a row is stored. Only digits turn into stars, so the length and every other
    character keep their place (noti_parser._shape_text relies on it), and masking twice changes nothing: the
    parser hashes the masked form, which is how a stored row reproduces the reference of the live notification
    it came from (handlers/noti_parser_tcb.py). A number written in one piece is masked as before FT-034. A run
    of groups can cross a single space but never a line break, so a parser that keys on part of a line must cut
    it at a label or a line break, as the TCB, OCB and TPB parsers do. Any Unicode digit counts, fullwidth
    included: a number is masked however it is written.
    """
    return _DIGIT_RUN.sub(_mask_run, text)
