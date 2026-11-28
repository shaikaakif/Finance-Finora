# Finora

Private personal financial intelligence, inside Telegram.

Finora records transactions from natural language, keeps account balances from real records, produces daily, weekly and monthly reports, generates PDF/CSV/XLSX/DOCX files, tracks budgets and savings goals, and holds a compact long-term memory of your preferences. It runs locally on your own computer with SQLite and the DeepSeek API.

The database, not the AI, is the source of financial truth. Every balance and report total is calculated by deterministic code.

## Quick start (Windows)

1. Install Python 3.10 or newer and make sure `python` works in a terminal.
2. Run `setup.bat`. It creates `.venv`, installs dependencies and initializes the database.
3. Open `.env` and fill:
   - `TELEGRAM_BOT_TOKEN` from @BotFather
   - `TELEGRAM_ALLOWED_USER_IDS` from @userinfobot (comma-separated numeric IDs)
   - `DEEPSEEK_API_KEY` from the DeepSeek platform
4. Validate: `.venv\Scripts\python.exe main.py --check`
5. Start: `run.bat`, then open your bot in Telegram and send `/start`.

Only IDs in the allowlist can use Finora, and only in a private chat. Everyone else is refused.

Linux or WSL: run `bash deploy/deploy.sh`, edit `.env`, then `./run.sh`.

## What it does

- Natural transaction capture: spent, paid, bought, received, earned, transferred, refunded.
- Five transaction types: expense, income, transfer, refund, adjustment.
- Multiple accounts with calculated balances, opening balances and reconciliation.
- Editing, deletion and undo with a full audit trail.
- Duplicate detection before a questionable record is saved.
- Daily report at 23:59 local time with restart-safe catch-up, sent as text plus a PDF.
- On-demand weekly, monthly and custom-period reports, in prose or a monospace table.
- Foreign-currency entries (dollars, euros, dirhams and more) converted to INR at an approximate daily rate, with the original amount kept in the description.
- PDF styling on request: colourful headers, tables only, or minimal.
- Budgets by category with usage alerts, and savings goals kept separate from real money.
- PDF, CSV, XLSX, DOCX, Markdown and TXT generation, delivered through Telegram.
- General financial education and spending observations based on recorded data.
- AI usage and estimated cost tracking, separate from your finances.

## Talking to Finora

Examples:

```
Spent 250 on groceries
Paid 80 for lunch yesterday
Received 5000 from my client
Earned 8500 from software development
Transferred 1000 from cash to my bank account
Refunded 300 for shoes
Set my food budget to 2000 this month
How much of my food budget is left?
Create a savings goal for a laptop
How much did I spend this week?
Compare this month with last month
Create my November financial report PDF
Export all November transactions as CSV
```

If a critical detail is missing or ambiguous, Finora asks one short question before saving. It never invents an amount, account, date or balance.

## Commands

| Command | Purpose |
| --- | --- |
| `/start` | Welcome and quick actions |
| `/help` | Short usage guide |
| `/whoami` | Your Telegram ID and Finora settings |
| `/add <text>` | Record a transaction from text |
| `/today` | Today's financial summary |
| `/week`, `/weekly` | Calendar-week report |
| `/month`, `/monthly`, `/report` | Monthly report |
| `/transactions [period]` | Recent transactions |
| `/balance`, `/accounts` | Account balances |
| `/budget [category amount]` | Set or view budgets |
| `/budgets` | All budgets for this month |
| `/goals` | Savings goals |
| `/export [period] [format]` | Create a file, e.g. `/export November pdf` |
| `/usage`, `/usage_week`, `/usage_month` | DeepSeek token and cost usage |
| `/settings` | Runtime configuration summary |
| `/reset` | Clear conversation context only; financial data stays |

Natural language is the primary interface. Commands are shortcuts, not a requirement.

## Files

Generated files are written only inside `data/output` (or `OUTPUT_DIR`) with generated names, path-traversal checks and validation before delivery. Supported formats are PDF, CSV, XLSX, DOCX, Markdown and TXT. Reports include totals, category and daily breakdowns, account balances, budgets, goals, largest expenses and observations. Charts use recorded data only.

## Architecture

```
app/telegram_bot.py  Telegram UX, authorization, status messages, splitting, delivery
app/agent.py         Orchestrator: deterministic intents first, AI only when useful
app/intents.py       Rule-based intent routing
app/parser.py        Deterministic transaction extraction
app/extract.py       Small, validated AI fallback for unusual transaction phrasing
app/service.py       Financial operations and confirmations
app/reports.py       Deterministic daily/weekly/monthly reporting engine
app/files.py         Safe PDF/CSV/XLSX/DOCX/MD/TXT generation
app/db.py            SQLite schema, migrations, balances, audit, memory, usage
app/context.py       Token-budgeted context assembly and FTS retrieval
app/compaction.py    Recoverable conversation compaction
app/deepseek.py      DeepSeek client, retries, usage accounting
app/scheduler.py     Restart-safe daily and month-end scheduling
app/config.py        Environment configuration and validation
main.py              Startup checks, logging, lock, health, polling lifecycle
```

Data lives in `data/finora.db` with WAL mode, foreign keys and atomic financial updates. Raw conversation history is separate from transaction records. Compaction never deletes raw messages.

## Financial integrity

- Balances are always recalculated from the opening balance plus recorded transactions.
- Transfers move money between accounts and are excluded from income and spending totals.
- Refunds reduce net spending and are tracked separately.
- Adjustments carry an explicit audit record.
- Edits and deletions keep before/after audit rows.
- Report periods are explicit, and comparisons only appear when data exists.
- The AI receives a compact financial snapshot; it is instructed never to compute or invent totals.

## Token and cost efficiency

Finora answers common requests deterministically without calling the AI: recording, balances, reports, budgets, goals, files, undo, help and greetings. AI calls use layered context: stable system prompt, compact core memory, active context, relevant FTS memories, a bounded recent window and the complete current request. Old context is compacted into memories; raw messages remain. `/usage` reports actual token fields when DeepSeek returns them and labels estimates clearly. Pricing is only estimated when you configure all three price variables.

## Tests

```
.venv\Scripts\python.exe -m pytest -q
```

57 tests cover money and date parsing, transaction capture, foreign-currency conversion, balances, transfers, refunds, adjustments, audit history, duplicate handling, reports, budgets, goals, PDF/CSV/XLSX/DOCX generation, context budgets, compaction, AI extraction validation, authorization, message splitting, scheduling, catch-up and duplicate prevention.

## Security

Secrets stay in `.env`, which is gitignored. Generated files are sandboxed to the output directory. SQL is parameterized. Telegram identity and private-chat checks guard every handler and callback. Logs redact bot tokens and API keys and avoid financial message bodies. The AI has no shell, filesystem, network or tool-execution access.

## Known limitations

- This is not a licensed financial adviser. Advice is general education.
- Text messages only; no voice transcription.
- One private user (or a small allowlist) per installation.
- DeepSeek is required for free-form chat and unusual transaction phrasing. Deterministic features do not call it, but startup validation requires the key.
- A sleeping or powered-off computer stops Finora. See `DEPLOYMENT.md` for honest 24/7 setup.
