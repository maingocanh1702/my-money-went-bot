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


# A closed list of phrases, matched on folded text. No nested quantifiers, so
# the match is linear in the text length. The phrase alone is enough: a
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
_S = r"[\s_-]+"
_OTP_RE = re.compile(
    r"otps?(?![a-z])"
    r"|\bpasscode\b"
    rf"|\b(?:one[\s_-]*time|temporary){_S}(?:password|code|passcode|pin)\b"
    r"|\b(?:verification|security|confirmation|authentication|auth|login|log[\s_-]*in|sign[\s_-]*in"
    r"|access|activation|2fa|mfa|pin)[\s_-]*code\b"
    rf"|\bma(?:{_S}so)?{_S}(?:xac{_S}(?:thuc|nhan|minh)|bao{_S}mat|kich{_S}hoat|dang{_S}nhap|truy{_S}cap|pin"
    rf"|dung{_S}(?:mot|1){_S}lan)\b"
    rf"|\bmat{_S}(?:khau|ma)\b"
    r"|\b(?:password|passwd|verify|verification)\b"
    rf"|\bnhap{_S}ma\b"
    rf"|\bde{_S}(?:dang{_S}nhap|hoan{_S}tat)\b"
    rf"|\b(?:to|and){_S}(?:sign|log){_S}in\b"
    rf"|\bde{_S}xac{_S}(?:thuc|nhan|minh)\b"
    rf"|\b(?:khong|dung){_S}(?:chia{_S}se|cung{_S}cap|tiet{_S}lo){_S}ma\b"
    rf"|\b(?:do{_S}not|don['\u2019]?t|never){_S}share\b"
    rf"|\byour{_S}code\b"
    rf"|\bis{_S}your\b[^\n]{{0,40}}?\bcode\b"
    rf"|\bcode{_S}is[\s:]*\d{{4,8}}\b"
    rf"|\bma{_S}cua{_S}(?:ban|quy{_S}khach)\b"
)


def looks_like_otp(*texts: str) -> bool:
    """True when any text mentions an OTP / verification code.

    Callers pass EVERY text field they are about to store, not just the title and
    body: a macro variable mapped to the wrong key must not carry a code past the filter.

    A false positive costs one notification that email still covers; a false
    negative stores a live one-time code, which the privacy promise forbids.
    """
    return bool(_OTP_RE.search(fold_text("\n".join(texts))))


# ─── Masking before storage ──────────────────────────────────────

_LONG_DIGIT_RUN = re.compile(r"\d{8,}")


def mask_long_digit_runs(text: str) -> str:
    """Every run of 8 or more digits -> stars, keeping its last 4 ("19031234561111" -> "**********1111").

    TCB pushes print the whole account number and Noti Inbox keeps the text for weeks, so title, subtitle
    and body are masked before a row is stored. The length is kept, and a masked run is a run of 4 digits,
    so masking twice changes nothing: the parser hashes the masked form, which is how a stored row
    reproduces the reference of the live notification it came from (handlers/noti_parser_tcb.py).
    Any Unicode digit counts, fullwidth included: a number is masked however it is written.
    """
    return _LONG_DIGIT_RUN.sub(lambda m: "*" * (len(m.group()) - 4) + m.group()[-4:], text)
