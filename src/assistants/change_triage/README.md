# change_triage

Auto-triages the freshness **obsolete queue**. For each Veraltet source it judges the diff
**per hunk**: **ignore** for recurring page furniture (timestamps, weather, navigation, news),
**adopt** for a one-time change that does not affect the description (accepted as the new
baseline), and **keep** for anything that might touch a funding fact (amount, deadline,
eligibility, region, purpose, program status), which goes on to the rescraper or a human. A robot
curator — it acts through the same `repo` path a curator uses and never edits program content.

Design & reasoning: **`docs/change-triage-agent.md`**.

```bash
# triage up to 50 obsolete programs and apply rules
uv run python -m src.assistants.change_triage.run --limit 50

# inspect verdicts without writing anything (prompt tuning)
uv run python -m src.assistants.change_triage.run --limit 20 --dry-run
```

Needs `OPENROUTER_API_KEY` (reasoning LLM) + the Supabase env the repo uses. Model:
`google/gemini-3.8-flash` via OpenRouter (`config.yaml`).

Layout: `agent.py` (batched per-hunk LLM call), `schema.py` (`TriageResult`), `prompts.py`
(taxonomy + asymmetric keep-bias + injection fence), `run.py` (selection + apply).
