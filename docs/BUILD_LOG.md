# Build log

Claude Code appends one entry per milestone (see CLAUDE.md).

## Milestone 1: Project setup (2026-12-11)

**Built**
- uv project (`pyproject.toml`, `uv.lock`, `.python-version`) with streamlit, pandas, numpy, plotly, yfinance, openai, python-dotenv, and pytest as a dev dependency.
- `app.py` using `st.navigation` with four pages: Positions (default), History, Analysis, Settings. Each page in `pages/` shows an "upload a positions file first" message.
- Stub modules in `portfolio/` matching SPEC section 13, `tests/` with a smoke test, and a README stub.

**What went wrong**
- The repo path in the session context (`Development/AI Class/Session1`) no longer existed. The project lives at `Development/AI-Class/Session1`. No repo files referenced the old path.
- `uv init` picked Python 3.13. The spec says 3.12, so I pinned 3.12 (`uv python pin 3.12`) and set `requires-python = ">=3.12,<3.13"`.
- My first smoke tests used the `AppTest` API incorrectly. Fixed.

**Changed**
- The repo root is treated as `portfolio-monitor/` from SPEC section 13 (agreed with you).
- `.gitignore` and `.env.example` already matched SPEC section 15 and were left alone.

**Check by hand**
- Run `uv run streamlit run app.py` and confirm the sidebar shows exactly four entries, with no duplicates from the root `pages/` folder. The automated tests cannot see the sidebar.
- Nothing is committed yet, per your instruction.

**Tests:** `uv run pytest` gives 5 passed.

## Milestone 2: Parsing and validation (2026-12-11)

**Built**
- `portfolio/parsing.py`: reads the export, drops the trailing empty column, stops at the first blank line, extracts the `Date downloaded` line as the as-of date (date only, no time zone conversion), converts money and percent strings to `Decimal`, strips `**` from money market symbols and flags them as cash, and hashes the file. Unusable files (empty, not UTF-8, header only, missing required column) raise `FileFormatError` with a readable message.
- `portfolio/validation.py`: row-level checks from SPEC section 5, a `ValidationReport` (findings, valid rows, `can_import`), and `validate_file()`, which turns file-level problems into a report instead of an exception. The unknown-symbol check takes an optional `symbol_checker` function.
- Positions page: uploader, validation table (row, field, severity, message), and an "Import N valid rows" button.
- Tests: 33 new tests in `tests/test_parsing.py` and `tests/test_validation.py`. `uv run pytest` gives 38 passed.

**Decisions (agreed before building)**
- A duplicate account+symbol is one finding that names every row involved, so the invalid sample gives exactly four findings. All duplicate rows are skipped.
- Money and quantity are `Decimal`. Percentages are percentage points (66.52, not 0.6652).
- Row numbers are file line numbers (header is row 1).

**Choices I made that the spec didn't cover**
- Cost basis that is non-numeric text is treated the same as missing (warning, not error), because the spec's numeric-error rule only lists quantity, price and current value.
- A cash row with no numeric current value is a row error, because the value is the only thing stored for cash.
- A non-cash row with an empty quantity, price or current value is an error ("missing"), not just non-numeric text.
- Required columns are the nine the app uses (SPEC section 4), not all sixteen.

**What went wrong**
- The smoke tests timed out at Streamlit's 3-second default once the Positions page imported pandas. I raised the test timeout to 30 seconds.

**Not done yet (by design)**
- The "Import" button is disabled. Saving needs the store (Milestone 3).
- The unknown-symbol warning (ZZZQX) appears in the UI only after Milestone 4 supplies a real market-data checker. The test uses a fake checker and confirms all four findings.
- Snapshot-level checks (older as-of date, duplicate file hash) need the database and arrive in Milestone 3.

**Check by hand**
- Run the app, upload `sample_data/sample_positions_invalid.csv`, and confirm the table shows 3 findings (non-numeric quantity on FTIHX, missing cost basis on VTI, duplicate VXUS) and "Import 20 valid rows."
- Upload `sample_positions_v1.csv` and confirm "No problems found" and "Import 22 valid rows."
- Upload a non-CSV file (for example a PNG renamed to .csv) and confirm a readable error with no stack trace.

## Milestone 3: SQLite store, snapshots, open/closed update, Positions grid (2026-12-11)

**Built**
- `portfolio/store.py`: all nine tables from SPEC section 6 (only the snapshot and position tables are used so far). `import_snapshot()` stores the snapshot and its rows and applies the open/closed update in one transaction, so a failure saves nothing. `check_snapshot()` runs the two database-level checks (older as-of date, identical file hash). `current_positions()` returns one row per position, open and closed, with its latest known values.
- `portfolio/metrics.py`: `unrealized_gain()` (dollars and percent, `None` when cost basis is missing) and `position_totals()`.
- Positions page: import button with confirmation checkboxes, a summary of what changed after import, portfolio totals, a by-account table, and the positions grid (Open/Closed/All filter, default Open; closed rows muted with their closed date; account number shown as the last 4 digits only).
- Tests: 27 new tests. `uv run pytest` gives 65 passed. `tests/conftest.py` points every test at its own temp database through `PORTFOLIO_DB`, so tests never touch `data/`.

**Verified**
- v1 then v2 produces exactly the SPEC section 6 changes: RIVN (Z10000001) and VXUS (200000004) closed, AAPL (Z10000001) opened, MSFT 35 to 40 and VTI 30 to 32, three cash balances updated, 15 positions unchanged. Closed positions stay viewable with their last values.
- Driven through the page with a stub uploader: import v1, import v2, then re-upload v1 (older and duplicate warnings appear, button disabled until confirmed).

**Decisions (agreed before building)**
- Money and quantities are stored as `REAL`.
- Cash rows are stored as positions with asset class `cash`. Non-cash securities default to `equity` until Milestone 4 adds bond detection.
- Totals leave out positions with no cost basis and say how many were left out.
- An older-dated snapshot that the user confirms is stored, but never changes open/closed status and never counts as the latest.

**Spec deviation to approve**
- SPEC section 5 says importing is disabled only on a file-level error. I also disable it when there are zero valid rows, because importing an empty snapshot would mark every open position closed. Suggest adding this to the spec.

**Choices the spec didn't cover**
- "Total value" includes cash. Cost basis and unrealized gain cover non-cash positions only.
- Unrealized gain for a zero cost basis shows dollars but "Not available" for percent.
- After an import, the same file is not importable again in the same session (the page shows the result instead). A later upload of the same content hits the duplicate check.
- A position that appears only in a confirmed older snapshot is not added to the positions table, because that would change status.
- When an account is renamed in a newer file, the newest name wins. Older snapshots do not change names or descriptions.

**What went wrong**
- One test had a wrong expected count (my arithmetic, not the code). Fixed: 15 unchanged positions in v2, not 16.

**Not done yet**
- Unknown-symbol warning in the UI and bond classification (Milestone 4).
- The data folder `data/portfolio.db` is created on first use and is git-ignored.

**Check by hand**
- Run the app, upload v1 and click Import, then upload v2 and click Import. The grid should show RIVN and VXUS under Closed, AAPL (…0001) newly open, and totals for open positions.
- Try re-uploading v1: you should see the older-date and duplicate warnings and a disabled button until you tick them.
- Delete `data/portfolio.db` afterwards if you want a clean slate.

## Milestone 4: Market data, CPI and asset classification (2026-12-11)

**First, a spec change you asked for.** SPEC section 5 now says a file with no valid rows is a file-level error and is never imported (importing it would close every open position). `validation.py` now sets `file_error` in that case, and the page shows the error together with the row-level findings. This replaced the store-only guard from Milestone 3.

**Built**
- `portfolio/market_data.py`: `PriceProvider` interface, `YFinanceProvider` (adjusted close, 10 years plus one month), and the SQLite price cache.
  - A symbol is refetched only when its newest stored price is more than one trading day old (weekends skipped; market holidays are not known and count as trading days).
  - A refetch replaces the symbol's whole history, because adjusted closes change retroactively after a dividend or split.
  - A failed fetch keeps the cache and reports when it was last updated. An empty reply never erases cached history.
  - `SymbolLookup` is the symbol check used by validation. It remembers results, skips symbols already cached, and treats a failed request as "not found" while recording the error so the page can say so.
  - `refresh_all()` refreshes prices (plus SPY and DIA), CPI and asset classes, and returns problems instead of raising.
- `portfolio/inflation.py`: FRED `CPIAUCSL` download, parsing and cache. Refreshes when the cache is older than 7 days. Failures keep the cache.
- `portfolio/classification.py`: bond if the fund category contains "Bond", otherwise equity; cash comes from the file. Overrides are stored with the security and win over the automatic rule, including on later uploads. Clearing an override goes back to the automatic rule.
- Positions page: the real symbol check runs on upload (so the ZZZQX warning now appears), and an import triggers a market data refresh with a spinner. If the refresh fails, the snapshot stays saved and a warning explains what is unavailable.
- Settings page (partial): asset class table with overrides, Refresh market data button, and a table of newest data and last-updated time per source. LLM settings arrive in Milestone 6.
- Tests: 66 new tests, 133 total, all passing, none touching a live service. `tests/conftest.py` now replaces the price provider and CPI download for every test; `tests/fakes.py` has the fake provider and synthetic CPI.

**What went wrong, and what the live check found**
The fake-based tests passed, but a manual check against the real services (public tickers only, scratch database outside the repo) found three bugs that fakes could not:
1. **Bond detection did not work live.** Yahoo returns an empty `category` in `Ticker.info` for FXNAX. Fixed: fall back to `funds_data.fund_overview["categoryName"]` for mutual funds and ETFs. FXNAX now classifies as a bond. Regression tests fake the yfinance `Ticker` object.
2. **FRED download failed on SSL** (uv's Python could not find the system CA bundle). Fixed with `certifi` (added with `uv add certifi`).
3. **FRED stalled on a custom User-Agent.** Fixed by keeping urllib's default one. A test locks this in.
Also fixed during testing: my upload stub leaked into other tests through the shared `streamlit` module. Now it uses pytest's `monkeypatch`.

**Live results (public tickers, 2026-12-11)**
- 12 symbols (sample v1 holdings, SPY, DIA) fetched with about 10 years of history (first date 2016-11-14). CPI has 958 months, latest 2026-11.
- FXNAX is the only bond. FFFEX, FSKAX, FTIHX and the rest are equity.
- RIVN only has data since 2021-11-10, so it will show "Insufficient history" for the 10-year window in Milestone 5.
- Mutual funds' newest price is one day behind ETFs and stocks (fund prices post after the close).

**Decisions (agreed before building)**
- Classification and market data refresh run automatically after an import, and on the Refresh button.
- The symbol check runs on upload, remembers results for the session, and a network failure shows a note instead of blocking the import.

**Choices the spec didn't cover**
- `first_trade_date` is the oldest date in the cached window. For symbols older than the window it is just the window start, so Milestone 5 must read it as "history starts here," not "first ever trade."
- The Refresh button forces a refetch of everything. The automatic refresh after import respects the one-trading-day rule.
- Classification makes one lookup per security on each refresh (about 15 calls). It is not cached.
- Not-found, failed and no-data are three different states internally. The page shows "No market data" for symbols with none and "Data unavailable" for failures.

**Not done yet**
- The History and Analysis pages do not use the cached prices yet (Milestones 5 and 7).
- Metrics must show "Data unavailable" when a refresh failed and the cache is missing, and flag stale data otherwise. That wiring is Milestone 5.

**Check by hand**
- Run the app and upload `sample_positions_invalid.csv`. The validation table should show four findings, including "ZZZQX was not found in market data." (Needs internet.)
- Import v1. After the spinner, the grid should show FXNAX as `bond`. Open Settings: each symbol, SPY, DIA and CPI should show a newest date and last-updated time.
- Change an asset class in Settings, click Save, then import v2. The override should remain.
- Turn off Wi-Fi and click Refresh market data. You should see a warning that lists what failed, with cached data kept.

## Milestone 5: Metrics, rating and the History page (2026-12-11)

**Spec change (approved as option A):** SPEC section 10 now says "Insufficient history" means less than 1 year of prices, because the rule needs both a 6-month result and a long-window result. It also states that the 6-month comparison uses total figures, the long-window comparison uses annualized figures, "beats" means strictly greater, and missing inflation data means "Not rated".

**Built**
- `portfolio/metrics.py` (extended): 6-month, 1-, 5- and 10-year windows with total return, annualized return, inflation, real return, and the difference against SPY and DIA (equity only); 1- and 5-year volatility; 5-year maximum drawdown; and growth-of-$10,000 helpers for the chart. Each value is a `MetricValue` that holds either a number or the reason there is none ("Insufficient history (since 2021-11-10)", "Data unavailable", "No market data", "Not applicable"). `compute_security_metrics()` is pure (no database, no network); `load_security_metrics()` reads the cache.
- `portfolio/rating.py`: the fixed rule, with every threshold in one `RatingRules` object.
- `pages/history.py`: security picker (closed securities labeled "(closed)"), window picker, growth-of-$10,000 chart with optional SPY, DIA and CPI lines, and a metrics table. Securities without enough history for the window are left off the chart with a note. Warnings appear for missing market data and for stale cached prices.
- Tests: 62 new tests (195 total, all passing).

**Rules as built (the Milestone 5 plan defaults)**
- Each security's windows end at its own latest price date. SPY and DIA are evaluated as of the same start and end dates.
- The start price is the last price on or before the start date. A first price up to 4 calendar days after the start still counts as covered.
- Inflation ends at the latest CPI month and starts exactly N months earlier. If CPI does not reach back that far, only that window shows "Data unavailable".
- Windows of 1 year or more compare on annualized figures; 6 months compares on totals. This is the basis for real return, benchmark differences and ratings.
- Stale or failed refresh: metrics are computed from the cache with a warning showing when prices were last updated. "Data unavailable" appears only when there is no cached data at all.
- Maximum drawdown is a negative fraction (-0.50 means a 50% fall). The "vs." columns are shown in percentage points.

**How well the tests check the maths**
- Expected values come from independent formulas (known growth rates, an alternating +1%/-1% series with a hand-calculated standard deviation, and a crafted 100, 200, 100, 300, 240 path that must give exactly -50%), compared to 4 decimal places.
- I also checked the tests themselves by breaking the code on purpose: sample vs population standard deviation, wrong trading-day count, a missing "-1" in annualizing, drawdown against the global peak, an inflation window off by one month, real return on the wrong basis, benchmarks applied to bonds, a looser start tolerance, "greater than or equal" instead of "greater than" in the rating, reversed labels, and the shortest instead of longest long window. The first run caught 10 of 11. The survivor ("greater or equal") exposed a missing test for a tie between return and inflation, which I added; both comparisons are now caught.
- On the live cached data (public tickers), SPY's 1-year return, 5-year annualized return, 1-year volatility and 5-year CPI figure match an independent pandas calculation.

**What went wrong**
- My first History tests passed formatted labels to the multiselect, which takes the raw symbols. Test mistake, fixed. The chart is read through `proto.spec` in Streamlit's test harness.

**Choices the spec didn't cover**
- A security counts as "(closed)" in the picker only if every position in it is closed. VXUS is closed in the HSA but open elsewhere, so it is not labeled closed.
- The CPI line on the chart runs over exactly N months ending at the latest CPI month, so its end point matches the inflation figure in the table. It starts at the first of a month, so it can begin a few days before the price lines.
- A mutual fund's prices run one day behind stocks and ETFs, which is normal. It is not flagged as stale until it is more than one trading day old.

**Not done yet**
- The rating and ratings table are used by the Analysis page in Milestone 7. Nothing displays ratings yet.
- The Positions grid does not show metrics.

**Check by hand**
- Open History after importing v1 (with market data refreshed). Pick FXNAX, VTI and RIVN, choose 10 years: FXNAX should show "Not applicable" for the S&P and DJIA comparisons, and RIVN should show "Insufficient history (since 2021-11-10)" and be missing from the chart.
- Switch windows and confirm the chart restarts at $10,000 each time and the S&P, DJIA and inflation lines can be hidden.
- Check the chart renders cleanly in your browser (I can only test it headlessly).

## Milestone 6: LLM client, Settings page, Test connection (2026-12-11)

**Built**
- `portfolio/llm.py`:
  - `LLMConfig` (base URL, model, API key, temperature, timeout). The key is hidden from `repr`.
  - `load_config()`: saved Settings override `.env`, which overrides built-in defaults (temperature 0.2, timeout 60 s). The key is only ever the session key or the `.env` key. `.env` is read with `dotenv_values`, so nothing is added to the process environment, and unedited `.env.example` values count as "not configured".
  - `make_client()`: the `openai` SDK with `base_url`, the user's timeout, and `max_retries=0`, so a failure shows up straight away instead of after several timeouts.
  - `check_connection()`: lists the models the endpoint serves; if the endpoint has no model list (404/405/501) it sends a one-word prompt instead. It warns if the configured model is not in the list.
  - `complete()`: one chat call, used now for the fallback and in Milestone 7 for the analysis. An empty reply is an error.
  - `explain_error()`: every failure becomes one plain-English line (missing key, bad URL, cannot connect, timeout, rejected key, wrong address or model, rate limit, other HTTP errors, empty response). The key is redacted from all messages, and the raw SDK error is not chained, so no stack trace can reach the UI.
- `portfolio/store.py`: `get_setting`, `set_setting`, `delete_setting`. `set_setting` refuses names that look like secrets (api_key, secret, password, token).
- `pages/settings.py`: a new LLM section at the top that works with no data loaded: base URL, model, temperature and timeout with validation, Save and "Reset to .env defaults", a status line for the key ("set (from .env)", "set (typed in this session only)", "not set"), a session-only password field with "Use this key for this session" and "Forget the session key", and Test connection with the model list in an expander.
- Tests: 79 new tests, 274 in total, all passing. `tests/conftest.py` now gives every test an empty `.env` and a mock LLM server at the HTTP layer; any route a test has not set up answers 404, so no test can reach a real server or read your real `.env`.

**What the tests check**
- The requests the SDK really sends: URL, `Authorization: Bearer <key>` header, model, temperature, messages, and `max_tokens` on the fallback prompt. The key appears only in the header, never in a request body.
- Precedence rules, validation, the fallback logic, and each error message, including a server that echoes the key back in its error text. The key never appears in an error message, on the Settings page, or in the SQLite file.
- I broke the code 13 ways on purpose (no redaction, key in `repr`, retries on, fallback on 401, env key beating session key, env beating saved settings, chained errors, no unlisted-model warning, empty replies allowed, model never required, secret-name guard removed, key box not cleared, Test connection ignoring the session key). All 13 were caught.

**Live check against your configured endpoint**
- I ran the same Test connection logic against the endpoint in your `.env` (reading it in code only; I did not print or open the key). The server was reached and **answered 401: it rejected the API key.** So the URL and network path work and the error message is correct, but a successful connection has not been confirmed live.
- The key is well formed (no stray spaces or quotes, not the placeholder, 42 characters) and the base URL ends in `/v1`, so the likely cause is that the key is expired, mistyped, or belongs to a different server. To check without editing `.env`, paste a key into the session-only field on the Settings page and click Test connection.

**Choices the spec didn't cover**
- A missing key is an error (as the spec says), even though some local servers need none.
- Test connection tests the saved settings, not unsaved edits in the form. The page says so.
- Temperature is sent on every call. Some reasoning models reject a temperature value; if that happens the error message from the server is shown.

**Not done yet (Milestone 7)**
- The analysis input JSON, system prompt, `analyses` storage and the Analysis page. The tests for "no account numbers and no key in the request" (SPEC section 14, item 6) land there with the code they check.

**Check by hand**
- Open Settings, fix the key (or paste a working one into the session field), and click Test connection. A working endpoint should show "Connected" and the model list; check your model appears in it.
- Save a different model name, reload the page, and confirm it stuck; click "Reset to .env defaults" and confirm it goes back.
- Confirm the key is not shown anywhere on the page, and that `data/portfolio.db` does not contain it (for example `grep -c "<your key>" data/portfolio.db` should print 0).

**Milestone 6 addendum: live connection confirmed (2026-12-11)**
- After you corrected the API key, Test connection succeeded against your endpoint: the server lists one model (`qwen4-35b-a3b-ultra`) and a real one-word chat call returned a reply.
- Your configured model name (`Strata-Qwen4`) is not in the server's model list, but a real chat call with it also worked, so the server accepts it as an alias. I reworded the "model not in the list" warning so it no longer says to change a name that works; it now says the name may still work as an alias.
- **Timing to keep in mind for Milestone 7:** a trivial one-word prompt took about 14 seconds on this server. A full portfolio analysis is a much larger prompt and may take longer than the 60-second default timeout. If an analysis times out, raise the timeout in Settings.
- Tests: 274 passed.

## Milestone 7: Analysis page (2026-12-11)

**Built**
- `portfolio/llm.py` (extended):
  - `build_analysis_input()`: the JSON document sent to the model, for the latest snapshot. It holds the as-of date, portfolio totals (value, cash, cost basis, unrealized gain), rating counts, one entry per open non-cash security (description, asset class, value and percent of portfolio combined across accounts, accounts held in, rating and reason, every metric), one entry per open non-cash position (account **name**, value, percent of portfolio, cost basis, unrealized gain), and `data_notes` for missing or stale data. Missing numbers are reason text such as "Insufficient history (since 2021-11-10)", never guesses. Closed positions are left out, and cash appears only in the totals.
  - `SYSTEM_PROMPT` with the SPEC section 11 rules plus the two brevity and "only supported comparisons" rules added after the live run (below).
  - `assert_no_account_numbers()`: scans the finished JSON for every known account number and refuses to send if one appears anywhere.
  - `run_analysis()`: builds, checks, calls the model, and saves the run (snapshot id, time, endpoint, model, the exact input JSON, the response). The endpoint is recorded without any `user:password@` part. The API key is never part of the input or the record.
  - `ensure_disclaimer()`: adds the informational-only statement for display if the model left it out; the saved response is not changed.
  - `list_analyses()`: newest first.
- `pages/analysis.py`: ratings table for every non-cash security (open first, closed marked "(closed)", then by rating), a Run analysis button (disabled with a reason when the LLM is not configured), the review, the input JSON in an expander under it, and past analyses newest first. Streamlit cannot nest expanders, so older analyses use an expander with Review and Input tabs inside.
- Tests: 46 new tests, 320 in total, all passing.

**What the tests check**
- The request the SDK sends: system prompt, user message containing exactly the stored input JSON, model, temperature, bearer header. No account numbers and no key anywhere in the request body or the database file.
- The document: totals match the Python totals; percents add up to 100 with cash; a fund held in three accounts is combined; ratings and metrics are the Python results; bonds show "Not applicable" for benchmark comparisons; stale, missing and cost-basis gaps are flagged.
- Errors (missing key or model, 401, 500, timeout, cannot connect, empty reply) are readable messages and nothing is saved; "nothing to analyze" is a warning, not an error.
- I broke the code 16 ways on purpose (scan removed, account number added to positions, closed positions or cash included, wrong percent base, endpoint credentials kept, disclaimer never or always added, stored response altered, unavailable check removed, ratings overwritten, input stored in a different form than sent, tampered prompt, cash in the table, run button never disabled, unhandled warning). All 16 were caught.

**Live acceptance run (your real model, synthetic sample portfolio with real public prices)**
- The model was reached and returned a review that explains the ratings, flags concentration (FTIHX 30%, FFFEX 26%, FSKAX 21%), lists positions to consider reviewing with "consider reviewing" wording, and ends with the disclaimer. A rough automated check found every number in the review also appears verbatim in the input. (Full checking of claims is the Week 4 evals work.)
- **First run: 120 seconds and about 1,500 words.** It repeated every metric for every holding, and one sentence in the summary made a garbled comparison the numbers did not support. I added two rules to the prompt (only comparisons the numbers directly support; be concise, one or two sentences per holding, about 600 words). **Second run: 39 seconds, about 530 words**, clean summary, same ratings coverage.

**Needs your decision: default timeout.** Section 11 sets the default timeout to 60 seconds. On this server the first, verbose analysis took 120 seconds and the tightened one 39 seconds, so 60 seconds is too close for comfort and a slower moment would fail with a timeout message. Recommendation: change the spec default to 180 seconds (it can still be set per run in Settings). I have not changed it. Until then, raise the timeout on the Settings page if a run times out.

**Choices the spec didn't cover**
- The JSON has a `securities` list (metrics and rating once per symbol) and a `positions` list (per account), with combined concentration per security, instead of repeating all metrics on every position. Same information, about half the size.
- Percent of portfolio uses the total open portfolio value including cash.
- The ratings table lists closed securities (marked) as well as open ones; the analysis input covers open positions only.
- The prompt asks for under about 600 words. A model may still run longer.

**Not done yet**
- Milestone 8: README, final test pass, acceptance-criteria check.
- Checking that the review's claims are grounded in its input is out of scope for version 1 (Week 4 evals).

**Check by hand**
- Import v1 then v2, refresh market data, then open Analysis: confirm cash rows (SPAXX, FDRXX) are not in the ratings table and RIVN is marked "(closed)".
- Click Run analysis and read the review. Check it uses only numbers you can see in the ratings table or the input expander, and that "Input sent to the model" contains account names but no account numbers.
- If it times out, raise the timeout in Settings (try 180) and run again.

## Milestone 8: README, final test pass, acceptance-criteria check (2026-12-11)

**Done first:** the default LLM timeout is now 180 seconds (SPEC section 11, `portfolio/llm.py` and its tests), as you approved after the live analysis took 120 seconds on the first, verbose run.

**Built**
- `README.md`: what the app does, setup with uv, configuring `.env`, a walkthrough of the four pages using the sample files, how the data and ratings work, privacy and safety, tests, project layout, troubleshooting for the problems hit during the build (401, timeouts, unlisted model name, "No market data", "Data unavailable", "Insufficient history"), and known limits. I wrote one message in the first draft that the app does not actually show and corrected it before finishing. No screenshots (I cannot capture a browser here; use the sample files for yours).
- `tests/test_acceptance.py`: one test for each SPEC section 16 criterion, run through the real pages with fake market data and a fake LLM. `tests/conftest.py` gained an `upload_file` fixture.
- `uv run pytest`: **334 passed.**

**Acceptance-criteria check (SPEC section 16)**
| # | Criterion | How verified |
|---|---|---|
| 1 | Starts from a fresh clone using only the README | Copied exactly the files that would be committed (48 files, no `.env`, `data/` or database) into an empty folder, then ran `uv sync` (Python 3.12), `cp .env.example .env`, started the app (health and page both HTTP 200, no errors in the log) and ran the tests there (334 passed). |
| 2 | All four pages render with no data | Automated |
| 3 | Invalid sample gives exactly four row-level findings | Automated, through the Positions page (real symbol-check path, fake price source) |
| 4 | v1 then v2: RIVN (Individual) and VXUS (HSA) closed and viewable | Automated |
| 5 | Money market rows are cash and absent from ratings and analysis | Automated, including the request sent to the model |
| 6 | FXNAX is a bond with no S&P 500 or DJIA comparison | Automated; also confirmed on live data (Milestone 4) |
| 7 | Every security shows 6-month, 1-, 5- and 10-year metrics or "insufficient history" | Automated |
| 8 | History chart overlays SPY, DIA and CPI | Automated (chart traces); the look in a browser is yours to check |
| 9 | Test connection succeeds against a working endpoint and gives a readable error against a bad one | Automated with a mock server; also confirmed live against your real endpoint (success, and a readable 401 before the key was fixed) |
| 10 | Analysis returns a review that uses only the supplied numbers, flags positions to consider reviewing, and ends with the disclaimer | Pipeline automated with a fake model. The model's actual behaviour was checked by hand against your real endpoint twice; in the final run every number in the review also appeared in the input, it flagged positions with "consider reviewing", and it ended with the disclaimer. Whether a model uses only the supplied numbers cannot be proved by a unit test (Week 4 evals). |
| 11 | No account numbers sent to the LLM | Automated (request body, stored input, displayed input) |
| 12 | `uv run pytest` passes | 334 passed, also in the fresh clone |

**Audit**
- **Secrets:** searched all 69 project files (including `.git`, `docs/`, tests and `data/`), your real `data/portfolio.db`, and every scratch database used for live checks for your API key. It appears nowhere except `.env`. `.env`, `data/`, `*.db` and caches are git-ignored. The only CSVs that would be committed are the three in `sample_data/`.
- **Real data:** only the fictional sample files were used in tests, examples and live checks.
- **Spec versus code:** I documented in SPEC.md the rules we agreed during the build but that were only in code and tests: how windows are measured (own end date, start price rule with 4-day tolerance, inflation window, annualized versus total basis, cache fallback), full-history replacement on refetch, holidays, and the 7-day CPI refresh.

**All spec changes made during the build** (each approved by you)
1. Section 5: a file with no valid rows is a file-level error and is never imported.
2. Section 10: "Insufficient history" means less than 1 year of prices; comparison basis, strictly-greater rule and "Not rated" when inflation data is missing are stated.
3. Section 11: default timeout is 180 seconds.
4. Sections 8 and 9: the measurement and cache rules listed above (documentation of agreed behaviour).

**Verified live versus mocks only**
- Live: Yahoo prices and fund categories, FRED CPI, Test connection, and two real analysis runs (using the fictional sample portfolio with real public prices).
- Mocks only: failure paths (offline, rate limits, 4xx/5xx, timeouts) and the browser look of the pages. Please click through the app once in a browser.

**Known limits and ideas for later** (also in the README)
- Market holidays count as trading days when judging stale prices.
- Yahoo data is unofficial and can be rate limited.
- The review is not fact-checked automatically (Week 4 evals). The model sometimes wrote loosely worded comparisons before the prompt was tightened.
- Per-position metrics are not shown on the Positions grid, only on History and Analysis.
- Version 2 ideas are in SPEC section 18.

**Git**
- Committed in five logical commits as agreed (option A): setup and spec, parsing and validation, core logic with its tests, the Streamlit app and pages with their tests, and README, acceptance tests and this log. Nothing is pushed; there is no remote.

**Check by hand**
- Run `uv run streamlit run app.py`, import v1 then v2, and click through all four pages in a browser (sidebar shows four entries, chart renders, closed positions muted).
- Run one analysis and read it.
- Delete `data/portfolio.db` if you want a clean database before sharing screenshots.
