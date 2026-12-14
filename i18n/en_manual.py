"""Hand-written English strings (module-level labels the extractor skips)."""

EXTRA: dict[str, str] = {
    "ctx.refuse.not_found": "⚠️ Transaction not found.",
    "ctx.refuse.two_leg": (
        "⚠️ Transfers / card payments have a two-sided ledger — they cannot be cancelled here. "
        "Record an opposite transaction instead of cancelling."
    ),
    "ctx.refuse.too_old": (
        "⚠️ This transaction is older than {days} days — that statement period is "
        "probably closed, and cancelling now would overwrite a period you already reconciled."
    ),
    "ctx.refuse.income": (
        "⚠️ This is an incoming transaction — cancelling it here would SUBTRACT money, not refund it. "
        "Record an opposite transaction instead of cancelling."
    ),
    "ctx.refuse.bad_date": "⚠️ The transaction date cannot be read — fix the Date column in the sheet first.",
    "ctx.refuse.not_cancelled": "⚠️ This transaction is normal, there is nothing to restore.",
    "xfer.picker_retired": "🔁 {label} (detected automatically): {amount}. No category needed.",
    "xfer.auto_paired": "🔁 *{label}* (detected automatically)\n{amount}: {from_name} → {to_name}\n_Not counted as income or spending. Wrong? Tap Undo._",
    "email.alert.unparsed": "⚠️ A bank email ({bank}) looks like a transaction but the bot cannot read its format. The bot stopped retrying and saved it in the \"{tab}\" tab (row {row}). The original email is still in Gmail. This format needs a parser.",
    "report.period.w": "Week",
    "report.period.m": "Month",
    "report.period.q": "Quarter",
    "report.period.y": "Year",
    "cashback.setup.rate": "💰 Default cashback rate? (e.g. `0.05` = 5%, `0.20` = 20%)",
    "cashback.setup.cap": "📊 Cap per MCC/period? (e.g. `200000` = 200k VND)",
    "cashback.setup.gate": "🚧 Activation gate (minimum spend per period to earn cashback)?\nType `0` if none.",
    "cashback.setup.period": "📆 Cap period:\n`1` = Statement cycle\n`2` = Calendar month",
    "cashback.setup.mcc": (
        "➕ Add an MCC rule. Use this format:\n"
        "`<mcc_code> <name> [rate] [daily_limit]`\n\n"
        "E.g. `5411 Supermarket 0.02 1`\n"
        "E.g. `5262 Ecommerce` (rate inherited, no limit)\n\n"
        "Type `done` when finished."
    ),
    'main.tg_cmd_pending.dropped': '⚠️ Up to {n} older queued transactions no longer fit in /pending. They stay uncategorized (Confirmed = FALSE) in the Transactions tab: filter that column in the sheet, or use /recat <row>.\n\n',
    # Overspend recap without the reply invitation: sent where a flow is open,
    # so the reply would not reach the excuse handler (FT-017, MSG-8).
    'reports.daily_recap.over': '🌙 *End of day — {v}*\n\nDaily spending: *{v2}* ({pct}% of limit)\nOver the daily cap by *{v3}*.',
    'reports.daily_recap.over_zalo': 'End of day — {v}\n\nDaily spending: {v2} ({pct}% of limit)\nOver the daily cap by {v3}.',
}
