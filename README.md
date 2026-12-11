# Portfolio Monitor

A local Streamlit app that reviews an investment portfolio. You upload a brokerage positions export (CSV). The app validates it, keeps a dated history of your uploads, looks up up to 10 years of prices, and computes each security's performance against inflation and the S&P 500 and Dow Jones. An LLM you configure then writes a plain-language review of what is working and what may deserve a second look.

**Python computes every number. The LLM only explains numbers it is given.** It never calculates, forecasts, or recommends trades. The review is informational only and is not financial advice.

Everything runs on your machine. Your holdings leave it only in the analysis request to the LLM endpoint you configure, and that request never includes account numbers.

The full design is in [`SPEC.md`](SPEC.md). How it was built, step by step, is in [`docs/BUILD_LOG.md`](docs/BUILD_LOG.md).

## Requirements

- [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python 3.12 and the dependencies for you. Do not use pip, venv or conda.
- An internet connection for market data (Yahoo Finance) and inflation data (FRED).
- An OpenAI-compatible LLM endpoint and API key, only for the written review. Everything else works without one.

## Set up and run

```
uv sync
cp .env.example .env
```

Edit `.env` and fill in your endpoint (the file is git-ignored):

```
LLM_BASE_URL=http://your-llm-host:8080/v1
LLM_MODEL=your-model-name
LLM_API_KEY=your-api-key
```

Then start the app:

```
uv run streamlit run app.py
```

Open the address Streamlit prints (usually http://localhost:8501).

You can also leave `.env` empty and set everything on the Settings page. Values saved there override `.env`. The API key is the exception: it is never saved. It comes from `.env`, or from a field on the Settings page that keeps it for the current session only.

## Try it with the sample data

The `sample_data/` folder has fictional files in the brokerage export format. Use only these for trying the app and for screenshots.

1. **Positions.** Upload `sample_positions_invalid.csv` to see validation at work: it reports a non-numeric quantity (FTIHX), an unknown symbol (ZZZQX), a missing cost basis (VTI) and a duplicate row (VXUS). Bad rows are skipped; the rest can still be imported.
2. Upload `sample_positions_v1.csv` and click **Import**. The first import also downloads prices and inflation data and classifies each fund, which can take a while.
3. Upload `sample_positions_v2_update.csv` and click **Import**. RIVN (Individual) and VXUS (Health Savings Account) become **closed**, AAPL (Individual) opens, two quantities change and the cash balances update. Closed positions stay viewable: set the filter to Closed or All.
4. **History.** Pick securities and a window (6 months, 1, 5 or 10 years). The chart shows the growth of $10,000, with optional S&P 500 (SPY), Dow Jones (DIA) and inflation (CPI) lines. The table shows return, annualized return, inflation, real return, the difference against each index, volatility and maximum drawdown.
5. **Analysis.** The ratings table covers every non-cash security. Click **Run analysis** for the written review. The exact data sent to the model is shown under it, and past analyses are kept.
6. **Settings.** Configure the LLM and click **Test connection**. Override a security's asset class. Refresh market data and see when each source was last updated.

## How it works

- **Positions are account + symbol.** The same fund in two accounts is two positions, because the cost basis differs. The newest upload defines what is open; a position missing from it is marked closed but keeps its history.
- **Data checks.** A file with an error that makes it unusable (empty, missing a column, or no valid rows) is rejected. Bad rows are skipped and reported by row number. Warnings (missing cost basis, unknown symbol, quantity × price off by more than 1%) still import.
- **Prices** are adjusted closes, so dividends and splits are included. They are cached and refetched when more than one trading day old. If a refresh fails, the cached data is kept and the page says when it was last updated.
- **Inflation** is the CPI-U series from FRED. Its windows end at the latest published month, which lags prices by about two weeks.
- **Asset class.** Money market rows are cash and are not analyzed. A fund whose category contains "Bond" is a bond; everything else is equity. You can override any class.
- **Ratings** are a fixed rule in `portfolio/rating.py`. A security needs at least a year of prices. It is "Performing well" if it beats inflation over 6 months and over the longest long window available (10, else 5, else 1 year), "Mixed" if it beats it in only one of the two, and "Underperforming" if in neither. Bonds and equities are both rated against inflation only. The S&P 500 and Dow Jones comparisons are context for the reader and the LLM and do not change a rating.
- **Unrealized gain** is shown since purchase. The export has no purchase dates, so it is never annualized or compared with inflation.

## Privacy and safety

- Real portfolio files never belong in this repository. `.gitignore` excludes `data/`, `.env`, database files and every CSV outside `sample_data/`.
- The LLM request contains account **names**, never account numbers. Before sending, the code scans the data for every known account number and refuses to send if it finds one.
- The API key is never written to the database, logs or analysis records, and is redacted from error messages.
- Errors appear as readable messages, not stack traces.

## Tests

```
uv run pytest
```

The tests never reach live services. Market data, the FRED download and the LLM endpoint are all replaced with fakes, and every test uses its own temporary database. `tests/test_acceptance.py` checks the acceptance criteria in SPEC section 16.

## Project layout

```
app.py              Streamlit entry point and navigation
pages/              one module per page: positions, history, analysis, settings
portfolio/
  parsing.py        CSV parsing and cleanup
  validation.py     validation rules and report
  store.py          SQLite schema, snapshots, open/closed updates, settings
  market_data.py    price provider interface, yfinance, price cache
  inflation.py      CPI download and cache
  classification.py asset class rules and overrides
  metrics.py        returns, inflation, benchmarks, volatility, drawdown
  rating.py         deterministic rating rule
  llm.py            LLM client, connection test, analysis input and run
sample_data/        fictional sample files
tests/              pytest suite
data/               SQLite database (created on first run, git-ignored)
```

The database path is `data/portfolio.db`. Delete it to start over. Set the `PORTFOLIO_DB` environment variable to use a different file.

## Troubleshooting

- **"The endpoint rejected the API key (HTTP 401)."** The key is wrong or not valid for that server. Fix `LLM_API_KEY` in `.env` and restart, or paste a key into the session field on Settings and click Test connection.
- **"The request ... timed out."** A full analysis can take a minute or more. The default timeout is 180 seconds; raise it on the Settings page.
- **"The model ... is not in the list this server reports."** Some servers accept model names they do not list. If an analysis works, ignore this.
- **"No market data" for a symbol.** Yahoo Finance has no prices for it. Check the symbol, or the security may be too new or delisted.
- **"Data unavailable", or "Some prices are out of date".** A refresh failed (offline, or Yahoo rate limiting). "Data unavailable" means there is no cached data to fall back on; the other message means figures use the last cached prices. Wait and use **Refresh market data** on Settings.
- **"Insufficient history (since ...)".** The security has less price history than that window needs.

## Known limits

- Market holidays are not known, so a holiday counts as a trading day when deciding whether prices are stale.
- Yahoo Finance data is unofficial and can change or be rate limited. The price source is behind a small interface (`portfolio/market_data.py`) so it can be replaced.
- The written review is not fact-checked against its input. In testing, every number in it appeared in the data sent, but checking claims automatically is future work.
- Version 1 has no forecasts, trade recommendations, transaction history, tax lots, or multiple users.
