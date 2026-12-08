"""handlers/own_transfer.py — moves between the user's own accounts.

Each side of such a move reaches the bot as its own transaction (a "Tiền ra" on
the source account, a "Tiền vào" on the destination). Left alone the incoming
leg is counted as income and the outgoing one as spending. This module lets the
user flag the outgoing leg as "Chuyển tiền giữa các tài khoản", pairs it with
the matching incoming leg (in either arrival order) and offers an undo.

Both channels call the same functions here; only the wording of the reply is
channel specific (Telegram markdown vs Zalo plain text, which the messenger
strips itself).

Nothing here moves money. Balances come from the ledger, and each leg keeps its
own single ledger entry on its own account whether or not it is paired.
"""
from __future__ import annotations

from dataclasses import dataclass

import sheets as sh
from i18n.core import t

TRANSFER_BUCKET_ID = "xfer"          # callback / numbered-list sentinel


@dataclass
class TransferOutcome:
    status: str                      # paired | unpaired | ambiguous | invalid
    row_num: int
    partner_row: int | None = None
    amount: float = 0.0
    currency: str = "VND"
    from_name: str = ""
    to_name: str = ""
    reason: str = ""


def _account_name(account_id: str) -> str:
    acc = sh.find_account_by_id(account_id) if account_id else None
    return (acc or {}).get("name") or account_id or "?"


def _facts(row: list) -> tuple[float, str, str]:
    amount = sh._parse_amount(row[7]) if len(row) > 7 else 0.0
    account = (row[16] if len(row) > 16 else "").strip()
    return amount or 0.0, sh.row_currency(row), account


def apply_outgoing_as_transfer(row_num: int) -> TransferOutcome:
    """The user chose "Chuyển tiền giữa các tài khoản" for an outgoing row."""
    row = sh.get_transaction_row(row_num)
    if not row or len(row) < 8:
        return TransferOutcome("invalid", row_num, reason="row_not_found")
    row = sh._pad(row)
    if sh.is_cancelled(row):
        return TransferOutcome("invalid", row_num, reason="cancelled")
    if (row[17] or "").strip().lower() in ("transfer", "cc_payment"):
        return TransferOutcome("invalid", row_num, reason="already_internal")
    if row[6] != "Tiền ra":
        return TransferOutcome("invalid", row_num, reason="not_outgoing")

    amount, currency, account = _facts(row)

    # Cashback was computed when the outgoing row was recorded; a transfer is
    # not a purchase, so take it back (same as /recat does before re-filing).
    try:
        sh.void_cashback_for_tx(row_num)
    except Exception as e:
        print(f"[own_transfer] cashback void failed row={row_num}: {e}")

    sh.mark_transfer_leg(row_num)

    partners = sh.find_transfer_counterparts(row_num)
    out = TransferOutcome("unpaired", row_num, amount=amount, currency=currency,
                          from_name=_account_name(account))
    if len(partners) > 1:
        out.status = "ambiguous"
        return out
    if partners:
        partner = partners[0]
        sh.mark_transfer_leg(partner, linked_row=row_num)
        sh.link_transfer_rows(row_num, partner)
        partner_row = sh.get_transaction_row(partner)
        out.status = "paired"
        out.partner_row = partner
        out.to_name = _account_name(_facts(partner_row)[2])
    return out


def pair_incoming_if_flagged(row_num: int) -> TransferOutcome | None:
    """An incoming row just arrived: is it the other half of a flagged transfer?

    Only an outgoing row the user ALREADY marked as a transfer (and that is
    still unlinked) can claim it, and only when exactly one such row matches.
    Anything else stays plain income. Never raises into the webhook path.
    """
    try:
        partners = sh.find_transfer_counterparts(row_num)
        if len(partners) != 1:
            return None
        partner = partners[0]
        sh.mark_transfer_leg(row_num, linked_row=partner)
        sh.link_transfer_rows(row_num, partner)
        row = sh.get_transaction_row(row_num)
        amount, currency, account = _facts(row)
        src = sh.get_transaction_row(partner)
        return TransferOutcome(
            "paired", row_num, partner_row=partner, amount=amount,
            currency=currency, from_name=_account_name(_facts(src)[2]),
            to_name=_account_name(account),
        )
    except Exception as e:
        print(f"[own_transfer] pair incoming failed row={row_num}: {e}")
        return None


def undo_transfer(row_num: int) -> list[int]:
    """Undo a transfer (and its partner, if linked). Returns the rows restored.

    The outgoing row goes back to "unconfirmed" so the caller can show its
    category picker again; the incoming row is income again.
    """
    row = sh._pad(sh.get_transaction_row(row_num) or [])
    partner = row[18].strip()
    restored = []
    if sh.unmark_transfer_leg(row_num):
        restored.append(row_num)
    if partner.isdigit() and sh.unmark_transfer_leg(int(partner)):
        restored.append(int(partner))
    return restored


def outcome_text(o: TransferOutcome) -> str:
    return t(
        f"xfer.{o.status}" if o.status in ("paired", "ambiguous", "unpaired") else "xfer.unpaired",
        label=t("xfer.label"),
        amount=sh.fmt_amount(o.amount, o.currency),
        from_name=o.from_name,
        to_name=o.to_name,
    )


def incoming_paired_text(o: TransferOutcome) -> str:
    return t(
        "xfer.incoming_paired",
        label=t("xfer.label"),
        amount=sh.fmt_amount(o.amount, o.currency),
        from_name=o.from_name,
        to_name=o.to_name,
    )


def invalid_text(o: TransferOutcome) -> str:
    key = {
        "cancelled": "xfer.invalid.cancelled",
        "already_internal": "xfer.invalid.already_internal",
        "not_outgoing": "xfer.invalid.not_outgoing",
    }.get(o.reason, "xfer.invalid.not_found")
    return t(key)
