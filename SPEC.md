# Portfolio Monitor: Build Specification

Version 1.0 · Week 1 project, Mastering Agentic AI (The Gen Academy)

## 1. Overview

Portfolio Monitor is a local Streamlit app that reviews an investment portfolio. The user uploads a brokerage positions export (CSV). The app validates the file, stores it as a dated snapshot, updates the current list of positions, looks up up to 10 years of price history for each security, and computes performance against inflation and market benchmarks. A user-configured LLM, reached through any OpenAI-compatible endpoint, then writes a plain-language review of what is working and what may need attention.

**Design rule:** Python computes every number. The LLM only explains numbers it is given. It never calculates, forecasts or recommends trades.

## 2. Goals and non-goals

### Goals (version 1)

- Import a positions CSV, report problems by row, and import the valid rows.
- Keep a history of uploads. The newest upload defines current positions, and positions missing from it are marked closed but stay viewable.
- Compute 6-month, 1-year, 5-year and 10-year performance for each security, compared with inflation and, for equity funds and stocks, with the S&P 500 and the Dow Jones Industrial Average.
- Show volatility for each security.
- Show current value against cost basis for each position.
- Rate each security with a deterministic rule, then have the LLM write a review grounded in those ratings and metrics.
- Configure the LLM endpoint, model and API key in a Settings page.

### Non-goals (version 1)

- Forecasting future performance.
- Buy or sell recommendations.
- Importing brokerage transaction history, or connecting to a brokerage account.
- Holding-period or tax-lot tracking. Purchase dates are not in the export.
- Multiple users or authentication. The app runs locally for one user.

## 3. Tech stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Environment and packages | uv only (`pyproject.toml`, `uv.lock`). No pip, venv, conda or requirements.txt. |
| UI | Streamlit |
| Data | pandas, numpy |
| Charts | Plotly |
| Market data | yfinance, using adjusted close so dividends and splits are included |
| Inflation | FRED CPI-U series `CPIAUCSL`, downloaded as CSV from `https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCSL` (no API key) |
| Storage | SQLite (Python standard library `sqlite3`), file at `data/portfolio.db` |
| LLM client | `openai` Python SDK with a configurable `base_url`, so any OpenAI-compatible server works |
| Configuration | `python-dotenv` reading `.env` |
| Tests | pytest |
| Source control | Git and GitHub |

## 4. Input file format

The app accepts a brokerage positions export in the format of `sample_data/sample_positions_v1.csv`.

### Columns

`Account number, Account name, Symbol, Description, Quantity, Last price, Last price change, Current value, Today's gain/loss dollar, Today's gain/loss percent, Total gain/loss dollar, Total gain/loss percent, Percent of account, Cost basis total, Average cost basis, Type`

The app uses: Account number, Account name, Symbol, Description, Quantity, Last price, Current value, Cost basis total and Average cost basis. It ignores the rest. `Type` means cash or margin account, not asset type, so it is not used for classification.

### Parsing rules

1. Every data row ends with a trailing comma, which produces an extra empty column. Ignore it.
2. Data rows end at the first blank line. Everything after it is disclaimer text. Discard it, except for the line matching `Date downloaded <Mon-DD-YYYY> <time> ET`.
3. The `Date downloaded` value is the snapshot's as-of date. If the line is missing, use the upload time and show a warning.
4. Money values look like `$8026.40`, `+$3206.40` or `-$269.50`. Percentages look like `+66.52%` or `11.39%`. Strip `$`, `+`, `%` and `,` before converting. A `-` means negative.
5. Prices can have up to 4 decimal places.
6. Money market rows have a symbol ending in `**` (for example `SPAXX**`) or a description containing `MONEY MARKET`. Strip the `**`, classify the row as cash, store its current value, and exclude it from performance analysis. These rows have no quantity, price or cost basis. That is expected, not an error.
7. Mutual funds show `$0.00` and `0.00%` for today's gain during the trading day. That is expected.

## 5. Validation

Validation runs before anything is stored. Results appear on the Positions page in a table with columns row number, field, severity and message.

| Check | Severity | Behavior |
|---|---|---|
| File is empty, not CSV, or missing a required column | Error (file) | Reject the whole file |
| File has a header but no valid rows after validation | Error (file) | Reject the whole file; nothing is stored |
| Quantity, price or current value is not numeric (non-cash rows) | Error (row) | Skip the row |
| Quantity is zero or negative | Error (row) | Skip the row |
| Same account number and symbol appear twice | Error (row) | Skip both rows and name them |
| Cost basis missing | Warning | Import the row; cost-basis metrics show "Not available" |
| Symbol not found in market data | Warning | Import the row; performance shows "No market data" |
| Quantity × price differs from current value by more than 1% | Warning | Import the row |
| `Date downloaded` line missing | Warning | Use the upload time as the as-of date |
| As-of date is older than the latest stored snapshot | Warning | Ask the user to confirm; if confirmed, store the snapshot but do not change open or closed status |
| File content is identical to an existing snapshot | Warning | Ask the user to confirm before storing a duplicate |

After validation, the page shows "Import N valid rows." Importing is disabled when there is a file-level error or when no valid rows remain. An empty file is a file-level error. A file with no valid rows is never imported, because the snapshot would mark every open position closed.

`sample_data/sample_positions_invalid.csv` contains one of each row-level problem: a non-numeric quantity (FTIHX), an unknown symbol (ZZZQX), missing cost basis (VTI) and a duplicate row (VXUS). Validation must catch all four.

## 6. Data model and update behavior

### Keys

A position is identified by **account number + symbol**. The same fund in two accounts is two positions, because the cost basis differs. Positions are never merged across accounts.

### Tables

| Table | Purpose |
|---|---|
| `snapshots` | One row per upload: id, as-of date, uploaded at, file name, file hash, row counts |
| `accounts` | Account number, account name |
| `securities` | Symbol, description, asset class (`equity`, `bond` or `cash`), whether the asset class was set by the user, first trade date found in price history |
| `positions` | Account number, symbol, status (`open` or `closed`), first seen as-of date, last seen as-of date, closed as-of date |
| `position_snapshots` | Snapshot id, account number, symbol, quantity, last price, current value, cost basis total, average cost basis |
| `price_history` | Symbol, date, adjusted close, fetched at |
| `cpi` | Month, CPI value, fetched at |
| `analyses` | Snapshot id, created at, endpoint, model, input JSON sent, response text |
| `settings` | Key, value. Non-secret settings only. |

### What an upload does

1. Store the new snapshot and its rows.
2. Each position in the file becomes open, with its latest values. A closed position that reappears is reopened.
3. Each open position missing from the file is marked closed as of the new snapshot's date.
4. Closed positions keep their full history and stay viewable.

Uploading `sample_positions_v1.csv` and then `sample_positions_v2_update.csv` must produce:
- Closed: RIVN in Z10000001, VXUS in 200000004
- Opened: AAPL in Z10000001
- Quantity changed: MSFT in 100000003 (35 to 40), VTI in Z10000001 (30 to 32)
- Cash balances updated in Z10000001, 100000003 and 200000004
- All other positions unchanged and open

## 7. Asset classification

Each security gets an asset class:
- **cash:** money market rows (section 4, rule 6)
- **bond:** the yfinance fund category contains "Bond" (for example FXNAX)
- **equity:** everything else, including target-date funds such as FFFEX

The Settings page lists every security with its asset class and lets the user override it. Overrides are stored and win over the automatic rule.

## 8. Market data and caching

- Fetch daily adjusted close for every non-cash security and for the benchmarks SPY (S&P 500) and DIA (DJIA), going back 10 years plus one month.
- Use SPY and DIA, not `^GSPC` and `^DJI`. The indexes exclude dividends, and the funds being compared include them.
- Cache prices in `price_history`. Refetch a symbol only when its newest stored price is more than one trading day old.
- Fetch CPI monthly and cache it. CPI is published with a delay of about two weeks, so every inflation window ends at the latest available CPI month.
- If a fetch fails, keep the cached data, show when it was last updated, and mark the affected metrics "Data unavailable." Never compute a portfolio total from partial data without saying so.
- A refetch replaces a symbol's whole cached history, because adjusted closes change retroactively when a dividend or split is paid. An empty reply never erases cached history.
- Market holidays are not known, so a holiday counts as a trading day when deciding whether prices are stale.
- The CPI cache is refreshed when it is more than 7 days old.
- The Settings page has a "Refresh market data" button.

## 9. Metrics

All metrics are per security and computed in `portfolio/metrics.py`.

### Look-back windows

6 months, 1 year, 5 years and 10 years, all ending at the latest available price date. If a security's history is shorter than a window, that window shows "Insufficient history (since <first date>)."

Rules for how windows are measured:
- Each security's windows end at its own latest price date. The benchmarks (SPY, DIA) are evaluated as of the same start and end dates.
- A window's start price is the last price on or before the start date. A first price up to 4 calendar days after the start date still counts as covered, to allow for weekends and holidays; beyond that the window is "Insufficient history."
- An inflation window ends at the latest available CPI month and starts exactly N months earlier (6, 12, 60 or 120). If CPI does not reach back that far, only that window shows "Data unavailable."
- For windows of 1 year or more, real return and the differences against SPY and DIA use annualized figures. For the 6-month window they use total figures. Total return is shown for every window.
- If a refresh failed but cached prices exist, metrics are computed from the cache and the page shows when prices were last updated. "Data unavailable" is used only when there is no cached data at all.

### For every non-cash security, per window

| Metric | Definition |
|---|---|
| Total return | Adjusted close at the end of the window ÷ adjusted close at the start − 1 |
| Annualized return | (1 + total return)^(1 / years) − 1. Shown for 1, 5 and 10 years; the 6-month window shows total return only. |
| Inflation | CPI at the window's last available month ÷ CPI at its first month − 1, annualized the same way |
| Real return | Return minus inflation for the same window |
| vs. S&P 500 | Security return minus SPY return over the same window. Equity only. |
| vs. DJIA | Security return minus DIA return over the same window. Equity only. |

### Volatility

Annualized standard deviation of daily returns (daily standard deviation × √252) over the 1-year and 5-year windows. Also compute maximum drawdown over 5 years: the largest drop from a peak to a later low.

### For every position (account + symbol)

| Metric | Definition |
|---|---|
| Current value | From the latest snapshot |
| Cost basis total | From the latest snapshot |
| Unrealized gain | Current value − cost basis total, in dollars and percent |

Label unrealized gain "since purchase (purchase date not in file)." It cannot be annualized or compared with inflation, because the export has no purchase dates.

## 10. Performance rating

Ratings are computed in Python with a fixed rule (`portfolio/rating.py`), so they are consistent and testable. Rating is per security.

| Rating | Rule |
|---|---|
| **Performing well** | Beats inflation over 6 months **and** over the longest available long window (10 years, else 5, else 1), using annualized figures for the long window |
| **Mixed** | Beats inflation in exactly one of those two |
| **Underperforming** | Beats inflation in neither |
| **Insufficient history** | Less than 1 year of price history, because the rule needs both a 6-month result and a long-window (1, 5 or 10 year) result |
| **Not rated** | Cash, or no market data |

- The 6-month comparison uses total return and total inflation. The long-window comparison uses annualized return and annualized inflation. "Beats" means strictly greater.
- If inflation data is unavailable, the security is "Not rated".
- Bond funds are rated against inflation only.
- Equity ratings also use inflation only. S&P 500 and DJIA comparisons are shown and passed to the LLM as context, but they don't change the rating in version 1.
- The rule's thresholds live in one place so later versions can change them.

## 11. LLM analysis

### Connection

- Any OpenAI-compatible endpoint, called through the `openai` SDK with `base_url`.
- Version 1 targets a self-hosted Strata server on the local network.
- Settings: base URL, model name, API key, temperature (default 0.2) and timeout (default 180 seconds, because a full portfolio analysis can take a minute or more).
- Defaults come from `.env`: `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`.
- **The API key is never written to SQLite, logs or analysis records.** The Settings page shows whether a key is set. A key typed into Settings is kept for the session only.
- A "Test connection" button lists the models the endpoint serves, or sends a one-word prompt, and shows success or the error.

### What is sent

A JSON document containing, for each open non-cash position: symbol, description, asset class, account name (not account number), current value, percent of total portfolio, cost basis, unrealized gain, every computed metric, and the rating. Include portfolio totals and the as-of date. **Account numbers are never sent.**

### Instructions to the model

The system prompt tells the model to:
- Use only the numbers provided and never calculate new figures.
- Explain which holdings are performing well and why, which are mixed or underperforming and why, and point out concentration, such as one security making up a large share of the portfolio.
- Phrase concerns as "consider reviewing," never as instructions to buy or sell.
- Say when data is missing or insufficient instead of guessing.
- Not predict future returns.
- End with a statement that this is informational only and not financial advice.

### Output

- A short portfolio summary.
- A section for each rating group.
- A list of positions to consider reviewing, each with its reason.

Store each run in `analyses` with the exact input JSON, so a result can be traced to its data. Show the input JSON in an expander under the response.

### Errors

Show a clear message, not a stack trace, when the key is missing, the endpoint can't be reached, the call times out, or the response is empty.

## 12. User interface

Streamlit with sidebar navigation and four pages.

### Positions (main page)

- File uploader and the validation report (section 5).
- Grid of positions from the latest snapshot: account name, account number (last 4 digits only), symbol, description, asset class, quantity, last price, current value, cost basis total, unrealized gain ($ and %), status.
- Filter: open, closed or all. Default is open.
- Closed positions appear muted and show their closed date. Their last known values are shown as of that date.
- Totals for open positions: total value, total cost basis, total unrealized gain, and cash.
- Grouped by account, with a portfolio total.

### History

- Pick one or more securities and a window (6 months, 1, 5 or 10 years).
- Line chart of the growth of $10,000 for the chosen securities, with optional SPY, DIA and CPI lines for comparison.
- Metrics table for the chosen securities and window: return, annualized return, inflation, real return, vs. S&P 500, vs. DJIA, volatility and maximum drawdown.
- Closed securities can be selected, labeled "(closed)."

### Analysis

- Ratings table for every security, with its key metrics.
- "Run analysis" button, the LLM response, and the input JSON in an expander.
- List of past analyses, newest first.

### Settings

- LLM: base URL, model, API key status and session-only key field, temperature, timeout, Test connection button.
- Asset class overrides.
- Refresh market data, showing when each source was last updated.

Every page works with no data loaded and asks the user to upload a file first.

## 13. Project structure

```
portfolio-monitor/
├── app.py                  # Streamlit entry point and navigation
├── pyproject.toml
├── uv.lock
├── README.md
├── SPEC.md
├── CLAUDE.md
├── .env.example
├── .gitignore
├── pages/                  # one module per page: positions, history, analysis, settings
├── portfolio/
│   ├── parsing.py          # CSV parsing and cleanup
│   ├── validation.py       # validation rules and report
│   ├── store.py            # SQLite schema, snapshots, open/closed updates
│   ├── market_data.py      # price provider interface + yfinance implementation + cache
│   ├── inflation.py        # CPI download and cache
│   ├── classification.py   # asset class rules and overrides
│   ├── metrics.py          # returns, inflation, benchmarks, volatility, drawdown
│   ├── rating.py           # deterministic rating rule
│   └── llm.py              # OpenAI-compatible client, prompt building, analysis
├── sample_data/            # synthetic sample files only
├── tests/
└── data/                   # SQLite database (git-ignored)
```

`market_data.py` defines a small provider interface so yfinance can be replaced later without changing the metrics code.

## 14. Testing

Write pytest tests for:

1. **Parsing:** `sample_positions_v1.csv` parses to 22 rows, 4 accounts and 4 cash rows; money and percent strings convert correctly; the as-of date is 2026-12-10.
2. **Validation:** `sample_positions_invalid.csv` reports exactly the four problems in section 5.
3. **Update behavior:** loading v1 then v2 produces exactly the changes in section 6.
4. **Metrics:** using a synthetic price series with a known growth rate, total return, annualized return, volatility and maximum drawdown match expected values to 4 decimal places. Short histories return "insufficient history."
5. **Rating:** each rating outcome, using fixed inputs.
6. **LLM:** the request is built correctly and contains no account numbers or API key; error handling works against a mocked endpoint.

Tests never call live market data or a live LLM.

## 15. Security and privacy

- `.gitignore` covers `data/`, `.env`, `*.db` and any CSV outside `sample_data/`.
- Real portfolio files never go in the repo, tests, screenshots or the demo video. Use the synthetic samples.
- The LLM request omits account numbers. The default endpoint is on the local network, so holdings don't leave it.
- The API key lives in `.env` or session memory only.

## 16. Acceptance criteria

- [ ] `uv run streamlit run app.py` starts the app from a fresh clone, following only the README.
- [ ] All four pages render with no data loaded.
- [ ] The invalid sample file produces exactly four row-level findings.
- [ ] Uploading v1 then v2 shows RIVN (Individual) and VXUS (HSA) as closed, and both remain viewable.
- [ ] Money market rows appear as cash and are absent from ratings and analysis.
- [ ] FXNAX is classified as a bond and shows no S&P 500 or DJIA comparison.
- [ ] Each security shows 6-month, 1-, 5- and 10-year metrics, or "insufficient history."
- [ ] The History chart overlays SPY, DIA and CPI.
- [ ] "Test connection" reports success against a working endpoint and a readable error against a bad one.
- [ ] An analysis run returns a review that uses only the supplied numbers, flags positions to consider reviewing, and ends with the disclaimer.
- [ ] The data sent to the LLM contains no account numbers.
- [ ] `uv run pytest` passes.

## 17. Build order

Build one milestone at a time. Confirm each works and commit it before starting the next.

1. Project setup: uv, Streamlit skeleton with four empty pages, `.gitignore`, `.env.example`, README stub.
2. Parsing and validation, with tests.
3. SQLite store, snapshots and the open/closed update, with tests. Positions page grid.
4. Market data and CPI with caching; asset classification.
5. Metrics and rating, with tests. History page.
6. LLM client, Settings page, Test connection.
7. Analysis page.
8. README, final test pass, acceptance-criteria check.

## 18. Future versions

- Import transaction history to get purchase dates, holding periods and annualized personal returns.
- Score ratings against the benchmarks as well as inflation.
- Trend of portfolio value across snapshots.
- Week 2 (RAG): ground the analysis in fund documents or news.
- Week 3 (agents): give the LLM the metrics and price functions as tools instead of one context block.
- Week 4 (evals): check each analysis for numbers or claims not present in its input.
