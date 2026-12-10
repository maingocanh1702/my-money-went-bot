# Command Reference

Commands work on both channels. On **Telegram** they use inline buttons; on **Zalo** (when `ZALO_ENABLED=true`) the same commands work through numbered-text menus — reply with a number to choose.

## `/today`

Shows today's spending against the daily spending bucket.

Use it after setup to verify the bot replies.

## `/report`

Shows a spending report.

The report supports period and lens controls through Telegram inline buttons:

- Week
- Month
- Quarter
- Year
- Account lens
- Category lens

## `/accounts`

Lists tracked accounts and account management actions.

Common flows:

- Add a new account (`/accounts add`).
- Assign old unmapped transactions to an account (`/accounts assign <slug>`).
- Rename an account: `/accounts rename <slug> <new name>` changes the display name shown on notices and reports; the slug and its history stay the same.
- Review account names and source routing.

Every transaction notice (income, category picker, keyword auto-categorize) carries a "🏦 <account name>" line, so you can see which account it came from. An account the bot does not know yet shows "chưa xác định".

## `/manage`

Manages categories.

Use it to:

- Add categories.
- Rename categories.
- Delete categories.
- Edit bucket amounts.

## `/keywords`

Manages auto-categorization rules.

Example:

```text
GRAB -> Daily Spending
Spotify -> Subscription
```

When a new transaction matches a keyword rule, the bot can categorize it without asking.

## `/allocate`

Sets or edits monthly budget allocations by category.

First use opens the setup flow. Later uses open edit mode so you can change one bucket at a time.

## `/recat <row>`

Re-categorizes a past transaction by its sheet row number, e.g. `/recat 125`. It uses that transaction's own month, so older rows show the correct buckets.

You can also fix the *just-logged* transaction by tapping the "🔄 Sai mục?" button on its confirmation (Telegram). On Zalo, an uncategorized expense is categorized by replying with the bucket number from the picker menu.

## `/cashback`

Tracks credit-card cashback per card, using MCC-based rules.

- `/cashback` — overview: earned, caps, per-MCC breakdown for the current cycle.
- `/cashback templates` — list the built-in card templates.
- `/cashback seed <template> [card]` — apply a template to one of your cards.
- `/cashback setup [card]` — wizard for a card no template covers: rate, cap, gate, cycle, then MCC rules.

**Editing the MCC map** (`/cashback` → a card → 🏷️ MCC). The map turns a merchant
name into an MCC code, which is what decides the cashback rate:

| Type this | What happens |
|---|---|
| `WINMART 5411 Siêu thị` | adds the pattern, or **re-points it** to a different MCC if it already exists |
| `ren WIMART WINMART` | **renames the keyword**, keeping its MCC and label |
| `del WINMART` | turns the pattern off (the row stays in the sheet with `active=FALSE`) |
| `skip TIKTOKSHOP` | never earn cashback here, and stop the bot asking about it |
| `unskip TIKTOKSHOP` | undo that |

Renaming onto a keyword that already exists is refused rather than merged — two
rows would have to collapse into one MCC, and which one to keep is your call.
Delete one first, then rename.

`skip` writes to the **no-cashback list**, not the map. The two are resolved
together by longest-pattern-wins, with exclusion taking ties — so skipping a
merchant overrides a map entry of the same name without deleting it, and a
*more specific* map pattern still wins over a broader skip. The list is shown at
the bottom of the MCC screen, which is the only place it appears.

Use `skip` when a merchant should never score (the bank stopped giving cashback
there); use `del` when the merchant is fine but its **category** is wrong, and
re-point it instead.

The MCC must be **four digits**. A pattern is a case- and accent-insensitive
substring of the transaction description, so `tiktok` also matches `TIKTOKSHOP` —
keep patterns specific enough not to catch merchants you did not mean.

If your pattern contains a space, remove it (`TIKTOKSHOP`, not `TIKTOK SHOP`):
the first word is read as the pattern and the second as the MCC.
- `/cashback export [card]` — dump the card's config as YAML.
- `/cashback savetemplate [card]` — save the card's config as a reusable template.

Templates live in `card_templates/` as YAML. Adding a card for a bank nobody has covered yet is a pull request, not a code change.

## `/pending`

Lists transactions that arrived while you were in the middle of another flow and shows the category picker for them. Nothing is lost when a bank notification interrupts you mid-command.

## `/cancel_tx [row]`

Cancels a transaction that already happened — a refund, a charge that never
landed, a duplicate. With no argument it offers the 3 most recent and pages
back through older ones up to 30 days; `/cancel_tx 218` targets a sheet row.

Cancelling is a soft delete, not a row deletion: the Cashback Ledger and the
Account Ledger both key on the transaction's row number, so removing the row
would break every reference underneath it. The row stays and is marked
cancelled, which means the reverse is available too — pick a cancelled row and
the bot offers to restore it.

What it puts back:

- the account's outstanding balance and available credit limit
- the cashback that transaction earned, and the cycle cap it consumed — the
  whole billing cycle is recomputed, so a later transaction that was refused
  as `mcc_cap_full` can become eligible again

Income rows are refused: the confirmation would promise the opposite of what
the ledger does. So is anything older than 30 days, in both directions.

## `/transfer` and `/cc pay`

Records money you moved yourself: `/transfer <amount> <from> <to>` between two of your accounts, `/cc pay` for a credit-card payment. Neither counts as spending.

You rarely need `/transfer` when both accounts are tracked:

- **Automatic.** When money leaves one tracked account and the same amount and currency arrives on another within 10 minutes (either order), the bot pairs the two, keeps them out of spending and income, and shows an Undo button. It pairs only when exactly one candidate fits on both sides, and never relabels a transaction you already categorized.
- **The 🔁 button.** When it is not sure, the category picker of the outgoing transaction has **🔁 Chuyển tiền giữa các tài khoản** (Telegram and Zalo). It flags the row as a transfer and pairs it with the matching incoming row within 30 minutes. `/report` counts the move once, and balances do not change.

## `/lang`

Switches the bot's language between Vietnamese and English. It covers the whole bot, Zalo included, and the choice survives restarts and deploys. Sheet values, the `đ` suffix and the words the bot reads in your input stay Vietnamese.

## `/help` and `/start`

Shows the command list. `/cancel` aborts whatever flow is half-finished.

## Amount shorthand

Anywhere the bot asks for an amount you can type `500k`, `3tr`, `3tr5`, or `1m2` instead of the full number.
