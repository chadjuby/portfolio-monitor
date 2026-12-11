# Working rules for Claude Code

This repo builds **Portfolio Monitor**. `SPEC.md` is the source of truth. Read it before any work.

## How we work

1. **Plan before code.** For each milestone in SPEC.md section 17, describe the files you'll create or change and how you'll test them. Wait for my go-ahead before writing code.
2. **One milestone at a time.** Don't start the next milestone until the current one works, its tests pass, and I've approved it.
3. **Small, reviewable changes.** Prefer several small commits over one large one. Use clear commit messages.
4. **Ask when the spec is unclear or wrong.** Don't fill gaps with assumptions. If you think the spec should change, say so and explain why.
5. **Update the build log.** After each milestone, append an entry to `docs/BUILD_LOG.md` covering what was built, what went wrong, what you changed, and anything I should check by hand.

## Rules

- **Use uv only.** Add packages with `uv add`, run with `uv run`. Don't use pip, venv, conda or requirements.txt.
- **Python computes every number.** The LLM only explains numbers it is given. Never ask the model to calculate.
- **No real financial data.** Use only the files in `sample_data/` for tests, examples and screenshots. Never commit `data/`, `.env`, database files or CSVs outside `sample_data/`.
- **Never store or log the API key.** It comes from `.env` or session state only.
- **Never send account numbers to the LLM.**
- **Tests never hit live services.** Mock yfinance, FRED and the LLM endpoint.
- **Keep the layout in SPEC.md section 13.** UI code stays in `pages/`; logic stays in `portfolio/`.
- **Show errors as readable messages,** never as stack traces in the UI.

## Commands

- Run the app: `uv run streamlit run app.py`
- Run tests: `uv run pytest`
