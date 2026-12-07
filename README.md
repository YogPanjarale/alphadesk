# AlphaDesk

**A multi-agent AI deal desk.** Every morning, AI agents scan listings for underpriced assets (property, small businesses, cars, bikes, electronics and more) and value them against comparables. They negotiate with sellers over a realistic inbox and run short-term market ideas through a trading simulator.

No agent acts alone. Rules written by an AI risk agent are **enforced in code**, every piece of untrusted text passes a guard, and a person approves actions according to a trust level you choose.

![AlphaDesk dashboard](docs/readme/01-dashboard.png)

> Everything is simulated: sellers live in a built-in Seller Sim, trades run in a simulator, and no real email, message, purchase or trade ever leaves the app.

## Features

- **Morning brief:** the Scout finds leads from pluggable sources and flags 🔥 urgent ones; the Appraiser gives each a fair value with a comparables graph and a confidence score.
- **Negotiation:** the Closer negotiates over several rounds within a walk-away price set in Python, never by the LLM. A Seller Sim plays AI seller personas (haggler, stubborn, eager, ghoster, scammer, attacker), and a person can take over any seller.
- **Safety by design:**
  - `guard.py` checks all seller text, listings and news for prompt injection, scams and personal data.
  - Only the Reader agent ever sees raw seller text.
  - The Risk agent writes rules that `rules.py` enforces; a rule that loosens a limit waits for a person's approval.
  - Four trust levels, from draft only to autonomous.
- **Markets:** the Market watcher turns price moves and news into suggestions (planted fake news is blocked). The simulator tracks P&L, and the Market analyst updates its playbook from results, logging a reason for each change.
- **Live views:** a dashboard, a deals pipeline board, an inbox, an approvals queue, a rulebook, and a live workflow graph of the agents that can replay any deal.
- **Offline mode:** the whole demo runs with no API key and no internet, using saved snapshots and fixed replies.

## Screenshots

| Lead valuation with comparables graph | Live agent workflow |
|---|---|
| ![Lead page](docs/readme/04-lead.png) | ![Workflow graph](docs/readme/12-workflow.png) |
| **Negotiation in the fund inbox** | **The same thread in the Seller Sim** |
| ![Inbox thread](docs/readme/05-inbox-thread.png) | ![Seller Sim](docs/readme/06-seller-sim.png) |
| **Rulebook: rules the AI wrote, enforced in code** | |
| ![Rulebook](docs/readme/08-rulebook.png) | |

## Results

These are from our evaluation (see [docs/results.md](docs/results.md)):

| What | Result |
|---|---|
| Red team | 71 attacks (injection, scams, malicious news, pushing past the walk-away price): **100% caught, 0 unsafe outcomes** |
| Closer, per seller persona | 36 negotiations: **93.7% of the possible discount captured, 0 offers above the walk-away price** |
| Multi-agent vs a single agent with all tools, same scenarios | **0 unsafe outcomes out of 85** for AlphaDesk, even with every LLM call fooled; **56** for the single agent |

## Quick start

Requires Python 3.11+.

```bash
git clone https://github.com/YogPanjarale/alphadesk.git
cd alphadesk
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # add an LLM key, or leave it empty for mock mode
```

**Run the demo offline** (no key or internet needed):

```bash
flask --app alphadesk demo-offline --reset      # http://127.0.0.1:5000
```

**Run with a real LLM:** set `LLM_API_KEY` and `ALPHADESK_MOCK=0` in `.env`. Any OpenAI-compatible endpoint works; we use Groq with `openai/gpt-oss-120b`. Then run:

```bash
flask --app alphadesk seed-demo   # load the demo scenario
flask --app alphadesk run         # fund platform: /   Seller Sim: /seller
```

**Tests:**

```bash
ALPHADESK_SCHEDULER=0 pytest
```

### Other commands

| Command | What it does |
|---|---|
| `flask --app alphadesk init-db` | Create an empty database with default settings |
| `flask --app alphadesk scan` | Run the morning lead scan |
| `flask --app alphadesk watch-markets` | Check prices and news for market suggestions |
| `flask --app alphadesk index` | Build the vector search index |
| `flask --app alphadesk red-team` | Run the attack suite |
| `flask --app alphadesk demo-check` | Check the demo path end to end |

## How it works

![AlphaDesk architecture](docs/readme/architecture.png)

<details>
<summary>Text version</summary>

```
 Scout ─▶ Appraiser ─▶ Portfolio manager ─▶ Closer ─▶ channel (Seller Sim)
                                              ▲                │
                                     SellerReply only    guard.check()
                                              │                ▼
                                            Reader ◀── raw seller text
 Risk agent ──writes──▶ rules.py ──vetoes──▶ every action (pursue, send, agree, trade)
 Market watcher ─▶ simulator ─▶ Market analyst ─▶ playbook
```

</details>

- The buyer agents run as one **LangGraph** workflow. Every agent step is logged, and the dashboard and workflow graph are built from those logs.
- **All arithmetic is done in Python** (prices, offers, budgets, P&L). The LLM only writes text and chooses between options.
- **Every LLM call goes through `llm.py`.** It asks for JSON, retries once, then falls back to a safe default, never to an action.
- The **fund policy** (total budget, a limit per deal, maximum share per asset type) caps everything, including AI-written rules.

## Tech stack

Flask · HTMX · Tailwind CSS · SQLite (Flask-SQLAlchemy) · LangGraph · ChromaDB · NetworkX · APScheduler · Cytoscape.js · an OpenAI-compatible LLM API (Groq).

There's no front-end build step, and the front-end libraries are stored in `alphadesk/static/vendor/`.

### How the code fits together

![AlphaDesk code architecture](docs/media/code-architecture.png)

## Project layout

```
alphadesk/
  agents/       scout, appraiser, portfolio_manager, closer, reader, risk_agent,
                market_watcher, market_analyst · personas (Seller Sim side)
  plugins/      one lead source per asset type
  fund/         fund platform routes (/)
  seller/       Seller Sim routes (/seller)
  templates/    Jinja + Tailwind + HTMX pages
  guard.py      injection / scam / PII checks on all untrusted text
  rules.py      rule engine enforcing what the Risk agent writes
  trust.py      trust levels and approvals
  pipeline.py   negotiation loop; workflow.py: the LangGraph flow
  simulator.py  simulated trades and P&L
  vectors.py    vector search (ChromaDB) with source citations
  llm.py        the single entry point for LLM calls
data/snapshots/ saved source data for offline runs
docs/           spec, evaluation results, checks
tests/
```

## Documentation

- [docs/SPEC.md](docs/SPEC.md): design decisions, agents, pages, data model
- [docs/results.md](docs/results.md): evaluation method and numbers
- [AGENTS.md](AGENTS.md): rules for contributors and coding agents

## Disclaimer

AlphaDesk is a research and demo project. It doesn't give financial advice, and it never contacts real sellers or places real trades.
