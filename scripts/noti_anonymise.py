"""
scripts/noti_anonymise.py — pure text anonymiser for notification fixtures.

Used by export_noti_fixtures.py. No I/O, standard library only, so it is unit
tested without credentials.

What is rewritten (a fixture is committed to git; a bank balance and a
stranger's name must not be):
  * account / card / phone numbers keep only their last 4 digits, the rest
    become "*" at the same length:  19031234567888 -> **********7888
  * person names in transfer memos become NGUYEN VAN A
  * balance figures (after SD / Số dư / Balance) keep their format but every
    digit becomes 9:  5.000.000 -> 9.999.999
  * the local part of an e-mail address, which a payer can type into a memo:
    nguyenvanan@gmail.com -> ***@gmail.com

What is deliberately kept: transaction amounts, dates and bank reference
codes. The parser tests need them and none of them identifies a person.

These are heuristics, not a guarantee, and the known gaps are real: a balance
written with a sign (a negative or credit balance), a name whose family name is
also an ordinary word (Do, Ho, Ha, Mai, Lam, Cao) when no Van/Thi follows and
the name is not written in capitals (MAI KIM LAN is masked, Mai Kim Lan is
not), a name written in lowercase, a name with an unlisted family name and no
Van/Thi, a given name that is also a memo word (Nguyen Van Tien, Pham Thanh
Tung), a phone number written with spaces, a bare balance of 10+ digits. The
owner reads every fixture before committing it.
"""
import re
import unicodedata

NAME_PLACEHOLDER = "NGUYEN VAN A"

_WORD = re.compile(r"[^\W\d_]+")
# Family names that are seldom an ordinary word in a memo.
_FAMILY_NAMES = {
    "nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo", "dang", "bui",
    "ngo", "duong", "ly", "truong", "doan", "trinh", "luong", "dinh",
    "dao", "luu", "phung", "vuong", "quach", "kieu", "nghiem",
}
# Family names that are ALSO ordinary words ("HA NOI", "DO" = by, "MAI" = tomorrow):
# counted only when the next word is a typical middle name, or when the whole name is written in
# capitals (MAI KIM LAN; see mask_person_names).
_AMBIGUOUS_FAMILY_NAMES = {"do", "ho", "ha", "mai", "lam", "cao", "thai", "ta", "to", "chau"}
_ALL_FAMILY_NAMES = _FAMILY_NAMES | _AMBIGUOUS_FAMILY_NAMES
_MIDDLE_NAMES = {"van", "thi"}
# A capitalised word before Van/Thi and one more capitalised word is a name whatever the first word is
# ("LAI VAN AN", "TONG THI HOA") ... except the words that make an ordinary phrase: "SIEU THI ABC".
_NOT_A_NAME_BEFORE_MIDDLE = {"sieu"}
# Memo words that end a name, so "TRAN VAN B CHUYEN TIEN" keeps its verb. "noi" is the "NOI DUNG" label
# and the end of "HA NOI": with it, a name stops there instead of swallowing the label, and HA NOI is no name.
_MEMO_WORDS = {
    "chuyen", "tien", "ck", "gui", "thanh", "toan", "nap", "rut", "tra", "mua", "cho",
    "tu", "den", "vao", "ra", "nhan", "dong", "phi", "ngay", "luong", "hoan", "dat", "noi",
}
_MAX_NAME_WORDS = 4

_MASK_CHARS = "*x•"  # compared on folded (lowercase) text
_MASKED_TOKEN = re.compile(r"(?<![\w*•])[0-9*x•]{4,}(?![\w*•])")
# A sign is not a separator ("Tai khoan: -500000 VND" is an AMOUNT), and a figure
# followed by a currency is an amount too, whatever label sits in front of it.
_LABELLED_NUMBER = re.compile(
    r"\b(?:stk|tk|so\s+tk|so\s+tai\s+khoan|tai\s+khoan|acc(?:ount)?|a/c|card|visa|mastercard|the)"
    r"(?:\b|(?<=tk)(?=\d))[\s:.]{0,3}(\d{4,})(?!\d)(?!\s?(?:vnd|dong|d)\b)"
)
_LONG_DIGITS = re.compile(r"(?<!\w)\d{10,}(?!\w)(?!\s?(?:vnd|dong|d)\b)")
_REF_LABEL_BEFORE = re.compile(
    r"(?:ma\s+gd|ma\s+giao\s+dich|ma\s+tham\s+chieu|so\s+tham\s+chieu|ref(?:erence)?|trace"
    r"|so\s+ct|ma\s+tra\s+cuu)\W*$"
)
# "Biến động số dư" is the notification's TITLE, not a balance label: a figure
# after it is the transaction amount, and the parser tests need that amount.
_BALANCE_LABEL = re.compile(
    r"(?<!bien dong )\b(?:sd|sdc|sdck|sdkd|so\s+du|balance|bal|du\s+no|han\s+muc|kha\s+dung"
    r"|available|avail)\b"
)
# "So du TK 0123456789 tang 2.000.000 VND": the figure after these words is the CHANGE, not the balance.
_DELTA_WORDS = re.compile(r"\b(?:tang|giam|thay\s+doi|bien\s+dong)\b")
_FIGURE_TOKEN = re.compile(r"[0-9*x•][0-9*x•.,]*")
# Grouped, or 4+ plain digits, with an optional fraction ("15,234,567.00", "15.234.567,00"): a feed that
# prints one must not leave the balance in clear.
_MONEY_FIGURE = re.compile(r"(?:\d{1,3}(?:[.,]\d{3})+|\d{4,9})(?:[.,]\d{1,2})?")
_BALANCE_REACH = 60  # characters after a label that are searched for its figure
# A digit within that reach, on the same line: the label has a figure to protect (see mask_person_names).
_DIGIT_NEAR = re.compile(rf"[^\n\d]{{0,{_BALANCE_REACH}}}\d")


def _fold(text: str) -> str:
    """Lowercase and strip diacritics, one output character per input character.

    Same length as the input, so a match found in the folded copy can be
    applied to the original at the same offsets (and the patterns above can be
    plain ASCII yet still match "Số dư" or "Nguyễn").
    """
    out = []
    for ch in text:
        base = unicodedata.normalize("NFD", ch.lower())[0]
        out.append("d" if base == "đ" else base)
    return "".join(out)


def _edit(pattern: re.Pattern, text: str, replace) -> str:
    """re.sub that matches on the folded text but rewrites the original."""
    out, pos = [], 0
    for match in pattern.finditer(_fold(text)):
        out.append(text[pos:match.start()])
        out.append(replace(match, text))
        pos = match.end()
    out.append(text[pos:])
    return "".join(out)


# How many digits at the end of an account number stay readable. Three was too few: the owner's two
# Techcombank accounts share their last 3 digits, so two fixtures could no longer be told apart.
_KEPT_DIGITS = 4


def _keep_last_digits(token: str) -> str:
    """Mask every digit of a number except the (up to) _KEPT_DIGITS digits at its very end.

    Only digits that touch the end count. In an already partly masked "1903***888" the visible
    "1903" is the start of the number, not its last digits: taking the last 4 digits of the whole
    digit list would leave a stray "3" ("***3***888") that is neither.
    """
    kept = 0
    while kept < min(_KEPT_DIGITS, len(token)) and token[len(token) - 1 - kept] in "0123456789":
        kept += 1
    cut = len(token) - kept
    return "".join("*" if ch in "0123456789" else ch for ch in token[:cut]) + token[cut:]


# ─── Names ───────────────────────────────────────────────────────

def _capitalised_after(words: list, i: int, text: str) -> bool:
    """Whether words[i + 1] is a capitalised word glued to words[i] by a single space."""
    return (
        i + 1 < len(words)
        and text[words[i].end():words[i + 1].start()] == " "
        and words[i + 1].group()[0].isupper()
    )


def _starts_a_name(words: list, i: int, text: str) -> bool:
    word = words[i].group()
    if not word[0].isupper():
        return False
    folded = _fold(word)
    if folded in _FAMILY_NAMES:
        return True
    followed_by_middle = _capitalised_after(words, i, text) and _fold(words[i + 1].group()) in _MIDDLE_NAMES
    if folded in _AMBIGUOUS_FAMILY_NAMES:
        return followed_by_middle
    not_a_name = _NOT_A_NAME_BEFORE_MIDDLE | _MEMO_WORDS      # "Mua VAN PHONG pham", "THANH TOAN VAN PHONG"
    return followed_by_middle and folded not in not_a_name and _capitalised_after(words, i + 1, text)


def _name_end(words: list, i: int, text: str, labels: set, all_caps: bool) -> int:
    """Index just past the name that begins with the family name words[i].

    The words that continue it are glued by single spaces and start with a capital (ALL of them
    capitals when all_caps). A one-letter initial, such as the A of NGUYEN VAN A, closes the name: no
    real name goes on after one, and the placeholder itself must not swallow the word after it, or a
    second run over the output would change it again. A memo word ends the name too, and so does a
    balance label that has its figure after it: "TRAN VAN B SD 5.000.000" must keep its SD, or the
    balance pass finds no label and leaves the figure in clear.
    """
    j = i + 1
    while j < len(words) and j - i < _MAX_NAME_WORDS and text[words[j - 1].end():words[j].start()] == " ":
        word = words[j].group()
        capital = word.isupper() if all_caps else word[0].isupper()
        if not capital or _fold(word) in _MEMO_WORDS or words[j].start() in labels:
            break
        j += 1
        if len(word) == 1:
            break
    return j


def mask_person_names(text: str) -> str:
    """Replace a Vietnamese personal name (a family name plus 1-3 capitalised words)."""
    text = unicodedata.normalize("NFC", text or "")
    words = list(_WORD.finditer(text))
    folded = _fold(text)
    # Only a label with a digit after it: "NGUYEN KHA DUNG chuyen tien" is a name, not the label "kha dung".
    labels = {m.start() for m in _BALANCE_LABEL.finditer(folded) if _DIGIT_NEAR.match(folded, m.end())}
    out, pos, i = [], 0, 0
    while i < len(words):
        first = words[i].group()
        j = _name_end(words, i, text, labels, False) if _starts_a_name(words, i, text) else i
        if j - i < 2 and first.isupper() and _fold(first) in _ALL_FAMILY_NAMES:
            # "MAI KIM LAN": a family name that is also an ordinary word (MAI, HA, DO) is a word in a
            # sentence, so it needs Van/Thi there; a run of capitals is no sentence, and banks print
            # names that way without diacritics. Same memo-word stops, no Van/Thi needed.
            j = _name_end(words, i, text, labels, True)
        if j - i >= 2:
            out += [text[pos:words[i].start()], NAME_PLACEHOLDER]
            pos, i = words[j - 1].end(), j
            continue
        i += 1
    out.append(text[pos:])
    return "".join(out)


# ─── Account / card numbers ──────────────────────────────────────

def mask_account_numbers(text: str) -> str:
    """Keep the last 4 digits of an account, card or phone number."""
    text = unicodedata.normalize("NFC", text or "")

    def masked_token(match, original):
        token = original[match.start():match.end()]
        folded = match.group()
        has_mask = any(ch in _MASK_CHARS for ch in folded)
        digits = sum(ch in "0123456789" for ch in folded)
        # fewer digits than are kept: nothing to hide, and "x12" is no account number
        return _keep_last_digits(token) if has_mask and digits >= _KEPT_DIGITS else token

    def labelled(match, original):
        start = match.start(1)
        return original[match.start():start] + _keep_last_digits(match.group(1))

    def long_digits(match, original):
        before = _fold(original[max(0, match.start() - 30):match.start()])
        if _REF_LABEL_BEFORE.search(before):  # a bank reference is kept
            return match.group()
        return _keep_last_digits(match.group())

    text = _edit(_MASKED_TOKEN, text, masked_token)
    text = _edit(_LABELLED_NUMBER, text, labelled)
    return _edit(_LONG_DIGITS, text, long_digits)


# ─── Balances ────────────────────────────────────────────────────

def _balance_figures(folded: str) -> list:
    """(start, end) of the money figure that follows each balance label.

    Looks past an account number ("So du TK 1903***888: 5.000.000") and a date
    part, and stops at a newline or a sign: a signed figure after a balance
    label is a delta, not a balance.
    """
    spans = set()
    for label in _BALANCE_LABEL.finditer(folded):
        pos, stop = label.end(), min(len(folded), label.end() + _BALANCE_REACH)
        while True:
            token = _FIGURE_TOKEN.search(folded, pos, stop)
            if token is None:
                break
            between = folded[pos:token.start()]
            if "\n" in between or "+" in between or "-" in between or _DELTA_WORDS.search(between):
                break
            figure = token.group().rstrip(".,")
            neighbours = (folded[token.start() - 1:token.start()], folded[token.end():token.end() + 1])
            if _MONEY_FIGURE.fullmatch(figure) and "/" not in neighbours:
                spans.add((token.start(), token.start() + len(figure)))
                break
            pos = token.end()  # an account number or a date part: look past it
    return sorted(spans)


def _rewrite_balances(text: str, replace) -> str:
    text = unicodedata.normalize("NFC", text or "")
    out, pos = [], 0
    for start, end in _balance_figures(_fold(text)):
        out += [text[pos:start], replace(text[start:end])]
        pos = end
    out.append(text[pos:])
    return "".join(out)


def mask_balances(text: str) -> str:
    """Keep a balance's format but make every digit a 9."""
    return _rewrite_balances(text, lambda figure: re.sub(r"\d", "9", figure))


def remove_balances(text: str) -> str:
    """The text without its balance figures (so a balance is never read as the amount)."""
    return _rewrite_balances(text, lambda figure: "")


# Anchored at the start of a token: without the lookbehind the engine retries from every position of a
# long run of word characters and backtracks each time, which is quadratic on hostile text.
_EMAIL_LOCAL = re.compile(r"(?<![\w.+-])[\w.+-]+(?=@[\w-]+\.)")


def mask_email_addresses(text: str) -> str:
    """Mask the local part of an e-mail address; the domain stays."""
    return _EMAIL_LOCAL.sub("***", unicodedata.normalize("NFC", text or ""))


def anonymise_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    return mask_balances(mask_account_numbers(mask_email_addresses(mask_person_names(text))))


# ─── A whole payload ─────────────────────────────────────────────

PAYLOAD_FIELDS = (
    "platform", "bank_hint", "app_id", "title", "subtitle", "body",
    "posted_at", "notif_key", "device_id", "client_version",
)


def anonymise_payload(row: dict) -> dict:
    """The fixture payload for one Noti Inbox row.

    Text fields are anonymised; device_id and notif_key identify a phone, not a
    transaction, so they are replaced. Platform, bank, app, time and client
    version are kept.
    """
    payload = {name: str(row.get(name) or "") for name in PAYLOAD_FIELDS}
    for name in ("title", "subtitle", "body", "client_version"):
        payload[name] = anonymise_text(payload[name])
    payload["device_id"] = "fixture-device"
    payload["notif_key"] = ""
    return payload
