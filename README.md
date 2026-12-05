# AlphaDesk

The deal desk of a mid-sized fund. AI agents find underpriced assets every morning (property, local businesses, electronics, cars, bikes and more), value them, negotiate with sellers through an inbox that looks real, and watch metals, commodities and stocks for short-term opportunities, which they run in a simulator. No agent acts alone: AI-written rules, enforced in code, can veto anything, and a person approves actions according to the trust level.

Intro to LLM · Assignment 2 (App Development) · due before 14 December.

| Read | For |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | What we're building: decisions, agents, pages, data models, evaluation, demo |
| [docs/PLAN.md](docs/PLAN.md) | 12 sessions of work packages. Write your name next to a package when you take it. |
| [docs/research/](docs/research/) | Research notes from session 1 (R1–R6) |
| [docs/TEAM_NOTES.md](docs/TEAM_NOTES.md) | Open decisions, known problems, and how to use what's already built. Read before taking a package. |
| [AGENTS.md](AGENTS.md) | Rules for coding agents (and humans): take one work package, the hard rules, when it counts as done |

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

flask --app alphadesk init-db     # create the database with the default settings
flask --app alphadesk run         # fund platform: http://127.0.0.1:5000   Seller Sim: /seller
pytest
```

Every page is already there as a shell. Each one names the work package that fills it.

## Layout

```
alphadesk/
  __init__.py         app factory, CLI commands (init-db, seed-demo)
  config.py           .env settings + default settings and fund policy
  models.py           data models (SPEC §7), frozen after session 1
  fund/               fund platform routes (/)
  seller/             Seller Sim routes (/seller)
  templates/          Jinja + Tailwind + HTMX pages
  agents/             scout, appraiser, portfolio_manager, closer, reader, risk_agent,
                      market_analyst, market_watcher (buyer side) · personas (seller side)
  plugins/            one lead source per asset type
  channel.py          message channel interface + DummyChannel
  guard.py            injection / scam / PII checks on all incoming text
  rules.py            rule engine (enforces what the Risk agent writes)
  simulator.py        simulated trades for market suggestions
  llm.py              the one place LLM calls go through
data/snapshots/       saved source data, so the demo runs offline
tests/
```

Stack: Flask, HTMX, Tailwind, SQLite (Flask-SQLAlchemy). LLM on Groq or Gemini. Added when needed: APScheduler, NetworkX, ChromaDB, LangGraph, RAGAS (see `requirements.txt`).

## Rules

1. **Nothing real leaves the app.** No real emails, messages, purchases or trades. Sellers live in the Seller Sim.
2. **No scraping sites whose terms forbid it.** Use official APIs, open data, or saved snapshots.
3. **No secrets in git.** Keys go in `.env`.
4. **All arithmetic in Python, never in the LLM.**
5. One branch per work package (e.g. `wp-2c-channel`). Merge it to `main` yourself once `pytest` passes. `main` must always start.

## Team

| Name | ID |
|---|---|
| | |
| | |
| | |
| | |
| | |
