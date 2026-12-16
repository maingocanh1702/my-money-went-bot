"""
handlers/email_parser.py — Parse bank notification emails thành transaction data

Supported banks:
  - Cake by VPBank               — VND

Adding a bank is two things: its notification sender in BANK_SENDERS (and in
google_apps_script.js, so the forwarder picks the mail up), and a _parse_<bank>
returning the dict shape below. Follow _parse_cake as the worked example.

Flow:
  Google Apps Script nhận email → POST /webhook/email
  → parse_email() → dict giống SePay payload (có thêm field "currency")
  → handle_sepay_webhook() xử lý như bình thường
"""

import re
import hashlib
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

# The push parsers' ceiling (one thousand billion): a larger figure is a typo or a forgery (FT-038).
from handlers.noti_parser_lines import MAX_AMOUNT_VND
# Moved to parse_utils (the notification parser needs them too); the old private names stay importable here.
from handlers.parse_utils import find_ref_code as _find_ref_code, parse_amount_str as _parse_amount_str


# ─── Sender → parser mapping ──────────────────────────────────────────────────

BANK_SENDERS = {
    "no-reply@cake.vn":                    "cake",
    "notification@cake.vn":                "cake",
    "noreply@cake.vn":                     "cake",
}


def parse_email(from_addr: str, subject: str, body: str, date: str, *,
                message_id: str = "", forwarders: dict | None = None) -> dict | None:
    """
    Parse một email thông báo ngân hàng thành dict giống SePay payload.
    Trả về None nếu không nhận ra format hoặc không phải email giao dịch.

    Hỗ trợ 2 trường hợp:
    1. Email gốc từ bank → match qua sender header (exact address only)
    2. Email forward từ Gmail account khác (vd forwarder-account → your-account):
       header `From:` lúc này là forwarder, sender thật chỉ nằm trong body
       sau dòng "Forwarded message". Only from an address in `forwarders`
       (EMAIL_FORWARDERS, address → bank) and only for its own bank: from
       anyone else that block is text anyone can type (FT-006). A forwarded
       cancellation is never parsed.

    `message_id` is Gmail's id for the mail. It keeps two identical mails the
    bank gave no reference apart, while a retry of one mail keeps it (FT-016).
    """
    forwarders = forwarders or {}
    sender = _extract_email_addr(from_addr)
    bank = _route_by_sender(sender)
    forwarded = bank is None and sender in forwarders
    if forwarded:
        inner = _route_by_sender(_extract_forwarded_sender(body) or "")
        bank = inner if inner == forwarders[sender] else None
        print(f"[email_parser] mail from a configured {forwarders[sender]} forwarder → forwarded bank={inner!r}")

    if bank is None:
        claimed = _claimed_bank(from_addr, body)
        print(f"[email_parser] not parsed: a {claimed} mail neither from that bank's address nor from its forwarder"
              if claimed else "[email_parser] not parsed: not a bank sender")
        return None

    # Strip "Fwd:" / "Fw:" prefix khỏi subject — parser sau dùng subject để
    # confirm transaction kind.
    clean_subject = re.sub(r'^\s*(?:Fwd?:?\s*)+', '', subject, flags=re.IGNORECASE)

    parser = {"cake": _parse_cake}[bank]
    result = parser(clean_subject, body, date, message_id)
    if result is None:
        return None
    # FT-038: the push path's ceiling. None here means retried, then parked in Email Unparsed with an
    # alert, like any transaction-shaped mail that cannot be read: never booked, never silently dropped.
    if result["transferAmount"] > MAX_AMOUNT_VND:
        print(f"[email_parser][{bank}] amount above the ceiling — not parsed")
        return None
    # FT-006: a cancellation reverses a real purchase with no confirmation. Only the bank's own mail may
    # do that; a forwarded one is parked in Email Unparsed for the owner instead.
    if forwarded and result.get("_event_kind") == "cancellation":
        print(f"[email_parser][{bank}] a forwarded cancellation is never applied — not parsed")
        return None
    return result


def _route_by_sender(sender: str) -> str | None:
    """Map email địa chỉ → bank code. Return None nếu không match.

    Exact addresses only (FT-006): a domain that merely contains "cake" or
    "cake" (pancake.io, cake.vn.evil.example) is anyone's to register.
    """
    return BANK_SENDERS.get(sender.strip().lower())


def _claimed_bank(from_addr: str, body: str) -> str | None:
    """The bank a mail names: its sender, else the sender of a forwarded block, whoever forwarded it.

    Not authentication (FT-006): it only decides whether a mail parse_email() refused is retried and
    parked in Email Unparsed rather than acknowledged, and labels that row. It never selects a parser.

    Every <address> in the raw From header counts here too. Strict parsing reads a display name with an
    unquoted "," ";" "[", or one that repeats the address, as nobody ("Cake by VPBank,
    Alerts <no-reply@cake.vn>", as getFrom() decodes it). Such a mail is still never
    parsed, but it is parked with an alert instead of being acknowledged unread.
    """
    raw = str(from_addr or "")
    for candidate in (_extract_email_addr(raw), *_ANGLE_ADDRESS.findall(raw), _extract_forwarded_sender(body)):
        bank = _route_by_sender(candidate or "")
        if bank:
            return bank
    return None


# Subjects of bank mail that is not about money moving (a fee change, an offer, terms, maintenance, a statement). A
# phrase here must not occur in the subject of a transaction mail; the list is short for that reason.
_NOTICE_SUBJECT = re.compile(
    r"điều chỉnh (?:mức )?phí|dieu chinh (?:muc )?phi|thay đổi (?:mức )?phí|thay doi (?:muc )?phi|biểu phí|bieu phi"
    r"|khuyến mãi|khuyen mai|ưu đãi|uu dai|điều khoản|dieu khoan"
    r"|chính sách|chinh sach|bảo trì|bao tri|nâng cấp|nang cap|sao kê|sao ke|khảo sát|khao sat|chúc mừng"
    r"|chuc mung|newsletter|promotion|statement|terms and conditions|maintenance"
)


def is_transaction_shaped_bank_email(from_addr: str, subject: str, body: str) -> bool:
    """Whether a supported email claims to be a transaction notification.

    Statements and newsletters can safely be acknowledged. A message with the
    narrow markers that a parser uses, but an unfamiliar format, remains
    retryable rather than silently discarding a possible financial event.
    That includes one parse_email() refused to trust (FT-006): a forwarded
    bank mail from a sender not in EMAIL_FORWARDERS, or of another bank than
    its forwarder's, is parked in Email Unparsed with an alert, not
    acknowledged and lost.
    """
    bank = _claimed_bank(from_addr, body)
    clean_subject = re.sub(r'^\s*(?:Fwd?:?\s*)+', '', subject, flags=re.IGNORECASE).lower()
    if bank == "cake":
        # An announcement is acknowledged even when its subject also says "thông báo" or "biến động" ("Thông báo
        # điều chỉnh phí SMS biến động số dư"). Only the subject is read: the bank writes it, a payer's memo cannot.
        if _NOTICE_SUBJECT.search(clean_subject):
            return False
        if any(marker in clean_subject for marker in (
            "biến động", "bien dong", "giao dịch", "giao dich", "thông báo", "thong bao",
        )):
            return True
        return bool(re.search(
            r'(?:số tiền|giá trị|giao dịch)[:\s]|^[+-][\d,.]+\s*(?:đ|d|vnd)',
            body.strip(), re.IGNORECASE | re.MULTILINE,
        ))
    return False


def _extract_forwarded_sender(body: str) -> str | None:
    """
    Tìm sender gốc trong body của email đã forward.

    Gmail forward template (zh & en):
      ---------- Forwarded message ---------
      From: <Display Name> <email@domain.com>
      Date: ...
      Subject: ...

    Trả về địa chỉ email (lowercase), read like the outer sender (FT-006).
    """
    # Tìm block "Forwarded message" — Gmail dùng dashes hoặc html h-prefix
    fwd_idx = -1
    for marker in ("Forwarded message", "Forwarded Message", "tin nhắn được chuyển tiếp"):
        idx = body.find(marker)
        if idx >= 0:
            fwd_idx = idx
            break
    if fwd_idx < 0:
        return None

    # Trong block sau marker, tìm dòng "From: ..."
    fwd_block = body[fwd_idx:fwd_idx + 2000]  # đủ rộng cho full header
    m = re.search(r'^\s*From\s*:\s*(.+)$', fwd_block, re.MULTILINE | re.IGNORECASE)
    if not m:
        return None

    # Not the first <…> on the line: a display name can supply that one.
    return _extract_email_addr(m.group(1)) or None


# ─── Cake by VPBank parser ────────────────────────────────────────────────────

def _parse_cake(subject: str, body: str, date: str, message_id: str = "") -> dict | None:
    """
    Cake email — 2 formats:

    Format 1 — Tài khoản/biến động số dư:
      Body bắt đầu bằng +/-amount, sau đó Số dư / Từ / Nội dung / Lúc

    Format 2 — Thẻ tín dụng (từ email thực tế):
      Giao dịch:   Thanh toán POS
      Giá trị:     45.000 đ
      Vào lúc:     12:34 03/05/2026
      Tại:         PAYOO*SIEUTHIABC_1234 TP HCM VN
      Tình trạng:  Thành công
    """
    subject_lower = subject.lower()
    if not any(kw in subject_lower for kw in [
        "biến động", "bien dong", "giao dịch", "giao dich",
        "thông báo", "thong bao", "cake"
    ]):
        print(f"[email_parser][cake] skipping subject ({len(subject)} chars)")  # FT-035
        return None

    # ── Amount ──────────────────────────────────────────────────
    amount_patterns = [
        r'^([+-][\d,\.]+(?:đ|d|VND))',                          # format 1: đầu body
        r'Số tiền[:\s]+([+-]?[\d,\.]+\s*(?:đ|d|VND))',
        r'Giá trị[:\s]+([\d,\.]+\s*(?:đ|d|VND))',              # format 2: "Giá trị: 45.000 đ"
        r'([+-][\d,\.]+)\s*(?:đ|VND)',
    ]
    amount_str = None
    for pattern in amount_patterns:
        m = re.search(pattern, body.strip(), re.IGNORECASE | re.MULTILINE)
        if m:
            amount_str = m.group(1)
            break

    if not amount_str:
        print(f"[email_parser][cake] could not find amount")
        return None

    amount = _parse_amount_str(amount_str)

    # FT-033: the card fields below ("Giao dịch", "Tình trạng", "Tại") are read only from the bank's
    # own label lines, never from a payer's memo. And a body that opens with ±amount is an account
    # movement (format 1), whose memo is the payer's: it can never be a card payment or a cancellation.
    account_movement = bool(re.match(r'[+-][0-9]', body.strip()))
    gd_text = _label_value(body, "Giao dịch").lower()

    # ── Transaction type ─────────────────────────────────────────
    # Format 1: xác định từ dấu +/-
    # Format 2: thẻ tín dụng "Thanh toán" luôn là out; hoàn tiền là in
    if amount_str.strip().startswith("+"):
        tx_type = "in"
    elif amount_str.strip().startswith("-"):
        tx_type = "out"
    else:
        # Format 2 — không có dấu, xác định từ loại giao dịch. The old "Giao dịch[:\s]+" crossed the
        # newline after the "Thông tin giao dịch" header and read "Số thẻ: ••1234", so a refund was
        # never seen (FT-033).
        if any(kw in gd_text for kw in ["hoàn", "hoan", "refund", "tiền vào", "tien vao"]):
            tx_type = "in"
        else:
            tx_type = "out"  # Thanh toán POS / QR / online đều là out

    # ── Description ──────────────────────────────────────────────
    desc_patterns = [
        _LABEL_LINE.format("Tại") + r'([^\n]+?)(?:Tình trạng|$)',      # format 2: merchant name
        r'Nội dung[:\s]+(.+?)(?:\n|Lúc|Số dư|$)',
        # Anchored like the others: unanchored, "từ hệ thống của Cake" in the footer was "Từ: hệ".
        _LABEL_LINE.format("Từ") + r'([^\n]+)',
        _LABEL_LINE.format("Giao dịch") + r'([^\n]+)',                # format 2 fallback
        r'Description[:\s]+(.+?)(?:\n|$)',
    ]
    description = "Giao dịch Cake"
    for pattern in desc_patterns:
        m = re.search(pattern, body, re.IGNORECASE | re.DOTALL | re.MULTILINE)
        if m:
            val = m.group(1).strip()[:200]
            if val:
                description = val
                break

    # ── Cancellation ─────────────────────────────────────────────
    # Cake sends the SAME table twice. The purchase is
    #   "[CAKE] ... thẻ Cake thành công"  /  Tình trạng: Thành công
    # and its reversal is
    #   "[CAKE] ... thẻ Cake bị huỷ"      /  Tình trạng: Thất bại
    # with every other field — card, merchant, amount — byte-identical; only
    # "Vào lúc" moves on. Nothing in the body carries a sign, so the direction
    # keywords below never saw it and all 292 card e-mails in this account's
    # history were recorded as spending, refunds included.
    #
    # "Thất bại" here does not mean the notification failed. It means the card
    # transaction was cancelled and the money given back, so the right response
    # is to cancel the original row — not to write an income row, which would
    # leave the purchase in the bucket total and its cashback intact.
    status = _label_value(body, "Tình trạng").lower()
    subject_says_cancelled = any(kw in subject_lower for kw in (
        "bị huỷ", "bị hủy", "bi huy", "huỷ giao dịch", "huy giao dich",
    ))
    status_says_failed = any(kw in status for kw in (
        "thất bại", "that bai", "bị huỷ", "bị hủy", "bi huy", "đã huỷ", "đã hủy", "da huy",
    ))
    is_cancellation = not account_movement and (subject_says_cancelled or status_says_failed)

    # ── Date ────────────────────────────────────────────────────
    tx_date = _parse_cake_date(body) or date

    # Cake has 2 product lines, distinguished by email body shape:
    #   - Format 1 (bank account biến động): starts with ±amount, has
    #     "Số dư", "Từ", "Nội dung", "Lúc" lines.
    #   - Format 2 (credit card POS/QR payment): has "Giao dịch: Thanh toán"
    #     header, no signed amount prefix, has "Tại:" / "Vào lúc:" / "Tình trạng:".
    # The merchant-ref suffix (_NNNN) is a Payoo merchant code, NOT a card
    # last-4 — different merchants will yield different IDs even for the
    # same physical card. So we don't try to extract a card identifier.
    # Instead: one hint per product line (`cake_main` for bank, `cake_cc`
    # for credit card). User maps each to its own account on first sight.
    # Decided by the bank's "Giao dịch" / "Nguồn tiền" lines only (FT-033): a
    # memo of "thanh toan qr" used to book a transfer onto the credit card. A
    # card refund ("Giao dịch: Hoàn tiền …") stays on the card.
    funding = _label_value(body, "Nguồn tiền").lower()
    is_cc_payment = not account_movement and bool(
        re.match(r'thanh\s*to[áa]n', gd_text)                 # "Thanh toán POS / QR / thẻ qua ECOM"
        or any(re.search(r't[íi]n\s*d[ụu]ng', v) for v in (gd_text, funding))   # thẻ / tài khoản tín dụng
    )
    account_hint = "cake_cc" if is_cc_payment else "cake_main"

    return {
        "transferAmount":  amount,
        "transferType":    tx_type,
        "currency":        "VND",
        "description":     description,
        "content":         description,
        "transactionDate": tx_date,
        **_identity(_find_ref_code(body), f"{amount}|{description}|{tx_date}", message_id),
        "_source":         "email_cake",
        "_account_hint":   account_hint,
        "_event_kind":     "cancellation" if is_cancellation else "transaction",
    }


def _parse_cake_date(body: str) -> str | None:
    patterns = [
        # Format 2: "Vào lúc: 12:34 03/05/2026"
        (r'Vào lúc[:\s]+(\d{2}:\d{2})\s+(\d{2}/\d{2}/\d{4})', "split"),
        # Format 1: "Lúc: 15/01/2024 14:30"
        (r'Lúc[:\s]+(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2})', "normal"),
        (r'(\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}:\d{2})', "normal"),
        (r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})', "iso"),
    ]
    for pattern, fmt in patterns:
        m = re.search(pattern, body, re.IGNORECASE)
        if m:
            try:
                if fmt == "split":
                    # group(1)=HH:MM, group(2)=DD/MM/YYYY
                    raw = f"{m.group(2)} {m.group(1)}"
                    dt = datetime.strptime(raw, "%d/%m/%Y %H:%M")
                    return dt.isoformat()
                elif fmt == "normal":
                    raw = m.group(1).strip()
                    for fmt_str in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
                        try:
                            return datetime.strptime(raw, fmt_str).isoformat()
                        except ValueError:
                            continue
                elif fmt == "iso":
                    return m.group(1)
            except ValueError:
                continue
    return None


# ─── Shared helpers ───────────────────────────────────────────────────────────

_MAX_FROM_CHARS = 512
# An <address> anywhere in a From header (only _claimed_bank reads these). Linear: no nesting.
_ANGLE_ADDRESS = re.compile(r'<([^<>]*)>')


def _extract_email_addr(from_str: str) -> str:
    """'Bank Name <email@bank.com>' → 'email@bank.com' (lowercase); "" when unclear.

    The stdlib parser, not the first <…> (FT-006): a display name can carry
    one, and '"<no-reply@cake.vn>" <x@evil.example>' is from x@evil.example.
    A header it cannot read unambiguously (two addresses, say) gives "".
    So does one longer than any real From line: parseaddr recurses once per
    nested "(", and a few hundred of them raised RecursionError on every retry.
    """
    from_str = str(from_str or "")
    if len(from_str) > _MAX_FROM_CHARS:
        return ""
    return parseaddr(from_str)[1].strip().lower()


def _identity(bank_ref: str | None, content: str, message_id: str) -> dict:
    """referenceCode for a mail: the bank's own reference, else a hash of its content.

    Cake card mails carry no reference and their time stops at the minute, so
    two identical purchases in one minute hashed alike and the second was
    dropped as a replay, without a trace (FT-016). Gmail's message id tells two
    mails apart, and a retry of one mail keeps it. `_legacy_ref` is the hash
    without it: a mail recorded under that before this change and retried
    after it is still a duplicate (main._process_email checks it).
    """
    if bank_ref:
        return {"referenceCode": bank_ref}
    legacy = hashlib.md5(content.encode()).hexdigest()[:16]
    if not message_id:
        return {"referenceCode": legacy}
    return {"referenceCode": hashlib.md5(f"{content}|{message_id}".encode()).hexdigest()[:16],
            "_legacy_ref": legacy}


# A line that starts with a bank label ("Giao dịch: …"). The value may sit on
# the next line when the label stands alone (a table rendered as text).
# [^\S\n] is any whitespace but the line break, so a line led by a no-break
# space, or a CRLF break before the value, still counts; a memo still cannot
# start a line. Possessive runs keep it linear on hostile input (FT-019).
# The colon is optional: Cake's plain text has none ("Tại Grab* A-… 00 VN"), and a reader that demanded one read
# the footer's "từ hệ thống của Cake" as the merchant. The value may follow on the same line, or on the next line
# (a blank line or two may sit between). (Used with str.format, so the one repeat count is written {{1,3}}.)
_LABEL_LINE = (r'^[^\S\n]*+{}(?:'
               r'[^\S\n]*+:[^\S\n]*+(?:\n[^\S\n]*+)?'    # "Label: value" / "Label:\nvalue"
               r'|[^\S\n]*+(?:\n[^\S\n]*+){{1,3}}'        # "Label\nvalue"
               r'|[^\S\n]++)')                              # "Label value"

def _label_value(body: str, label: str) -> str:
    """The value on the bank's own "<label>:" line, or "" (FT-033).

    The label must start its line, so the same words inside a payer's memo
    ("Nội dung: … Tình trạng: Thất bại") are never read as the bank's field.
    """
    m = re.search(_LABEL_LINE.format(label) + r'([^\n]*)', body, re.IGNORECASE | re.MULTILINE)
    return m.group(1).strip() if m else ""


# ─── Sender authentication: Gmail's Authentication-Results (FT-006) ──────────

_GMAIL_AUTHSERV_ID = re.compile(r'mx\.google\.com(?: [0-9]+)?')
_RESULT_TOKEN = re.compile(r'([a-z0-9-]+)=([a-z0-9-]+)')
_PROPERTY_TOKEN = re.compile(r'(?:[a-z0-9-]+\.[a-z0-9-]+|reason)=\S+')
_AUTH_RESULTS_MAX_CHARS = 4000          # the Apps Script sends at most 2000
# Public second-level labels under a two-letter country code (biz.vn, idv.hk …), so
# "attacker.biz.vn" is not taken for the organisation of "company.biz.vn".
# ponytail: a heuristic, not the Public Suffix List (provincial .vn names are missing).
_COUNTRY_SECOND_LEVEL = {"ac", "biz", "co", "com", "edu", "gov", "health", "idv", "info", "int",
                         "name", "net", "org", "pro"}


def email_auth_verdict(auth_results: str, from_addr: str) -> str:
    """Gmail's verdict on a mail's From domain: "pass", "fail", or "missing" (no header sent).

    `auth_results` is the Authentication-Results header Gmail's mx.google.com
    added on receipt (the Apps Script forwards it). "pass" needs, for the From
    domain, dmarc=pass with header.from equal to it, or a dkim=pass whose
    signer (header.d, or the domain of header.i) is in its organisational domain.

    The header also carries text the sender chose: its envelope address, in
    spf's comment and in smtp.mailfrom. So comments are dropped and quoted
    strings emptied before anything is read; every clause must be a plain
    "method=result ptype.property=value …"; and a header from another
    authserv-id, or one that does not read that way, is "fail" — never a pass.
    """
    auth_results = str(auth_results or "")
    if not auth_results.strip():
        return "missing"
    address = _extract_email_addr(from_addr)
    domain = address.rpartition("@")[2] if "@" in address else ""
    text = _without_comments(auth_results) if len(auth_results) <= _AUTH_RESULTS_MAX_CHARS else None
    if not domain or text is None:
        return "fail"
    authserv_id, *clauses = text.lower().split(";")
    if not _GMAIL_AUTHSERV_ID.fullmatch(" ".join(authserv_id.split())):
        return "fail"
    dmarc, dkim = [], []
    for clause in clauses:
        tokens = clause.split()
        if not tokens:
            continue
        head = _RESULT_TOKEN.fullmatch(tokens[0])
        if not head or not all(_PROPERTY_TOKEN.fullmatch(tok) for tok in tokens[1:]):
            return "fail"
        method, result = head.groups()
        props = dict(tok.split("=", 1) for tok in tokens[1:])
        if method == "dmarc":
            dmarc.append((result, props.get("header.from", "")))
        elif method == "dkim":
            signer = props.get("header.d") or props.get("header.i", "").rpartition("@")[2]
            dkim.append((result, signer.rstrip(".")))
    # One DMARC result is all Gmail writes; two that disagree are not a pass.
    if dmarc and all(result == "pass" and header_from == domain for result, header_from in dmarc):
        return "pass"
    # DMARC's relaxed alignment: signer and From share an organisational domain, so a
    # d=em.cake.vn signature vouches for no-reply@cake.vn (and d=cake.vn for a subdomain).
    org = _org_domain(domain)
    if any(result == "pass" and signer and _org_domain(signer) == org for result, signer in dkim):
        return "pass"
    return "fail"


def _without_comments(text: str) -> str | None:
    """`text` with (comments) dropped and "quoted strings" emptied; None if either is unbalanced.

    A quoted string is opaque inside a comment too, so a quoted envelope
    address in spf's comment cannot close that comment early and let the rest
    of its text pass for header clauses.
    """
    out, depth, i, n = [], 0, 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":                       # a quoted-pair is never a delimiter
            i += 2
            continue
        if c == '"':
            end = i + 1
            while end < n and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            if end >= n:
                return None
            if not depth:
                out.append('""')
            i = end + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            if not depth:
                return None
            depth -= 1
        elif not depth:
            out.append(c)
        i += 1
    return None if depth else "".join(out)


def _org_domain(domain: str) -> str:
    """mail.example.com → example.com; example.com.vn stays example.com.vn.

    ponytail: two-label heuristic (three under a country's com/net/org/…), no
    Public Suffix List. Right for the bank and forwarder domains in use (cake.vn, gmail.com); add the list if a
    sender ever sits under a suffix this misreads.
    """
    labels = domain.split(".")
    keep = 3 if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in _COUNTRY_SECOND_LEVEL else 2
    return ".".join(labels[-keep:])
