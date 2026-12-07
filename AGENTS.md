# Instructions for coding agents

These rules apply to any AI coding agent working in this repo (Claude Code, Cursor, Copilot, Codex…), and to people too.

## What this project is

AlphaDesk is the deal desk of a mid-sized fund. AI agents find underpriced assets, value them, negotiate with **simulated** sellers, and run market ideas in a **simulator**. It's a 5-person university project with a 5-minute live demo.

Read these before changing anything:
1. `docs/SPEC.md`: what we're building and the decisions already made. Don't reopen them.
2. `docs/PLAN.md`: the work packages (WPs) and when each one counts as done.
3. `alphadesk/models.py`: the shared data models.
4. `docs/TEAM_NOTES.md`: open decisions, known problems, and how to use the packages already built. Add to it when you find something the team should know.

## How to take a task

- **Your task is one work package**, such as "do WP 2C". If you're only told "do session N", ask which package. Several people work on the same session at once, and two agents doing the same package creates conflicts.
- Read the package's row in `PLAN.md`, the stub files it fills (each says `NotImplementedError("WP …")`), and the SPEC sections it touches.
- Work on a branch named `wp-<id>-<topic>`, for example `wp-2c-channel`. Merge it to `main` yourself once `pytest` passes.
- Stay inside your package. If you need a change elsewhere, keep it as small as possible and say so in the commit message.

## Hard rules

1. **Nothing real leaves the app.** Don't connect real email, WhatsApp, SMS, payment, purchase or brokerage APIs. Messages go through `channel.py` (`DummyChannel`). Sellers live in the Seller Sim. Trades go to `simulator.py`.
2. **Don't scrape sites whose terms forbid it.** Use official APIs, open data, or saved snapshots in `data/snapshots/`. Check `docs/research/` first.
3. **Keep the function signatures in the stub files.** Other packages are built against them. Change only what's inside.
4. **`models.py` is frozen after session 1.** Changing a model needs agreement from the team. Don't rename or remove fields on your own.
5. **All arithmetic is done in Python, never by the LLM.** That covers prices, discounts, offers, budgets and P&L. The LLM writes text and picks between options. Clamp every offer to `deal.walk_away_price` in code.
6. **Every LLM call goes through `llm.py`.** Ask for JSON, parse it, retry once, then fall back to a **safe** default (pass or block), never to an action.
7. **Untrusted text goes through `guard.check()` first**: seller messages, listings and news.
8. **Privilege separation:** only `agents/reader.py` reads raw seller text, and it returns only a `SellerReply`. The Closer and the other buyer agents never see raw text.
9. **Keep the seller side separate.** `agents/personas.py` and `Contact.secret_min_price` belong to the Seller Sim. Buyer-side agents must never import or read them.
10. **The Risk agent writes rules and `rules.py` enforces them.** A rule that loosens a limit is saved as `pending_approval`. Nothing may exceed the fund policy in Settings.
11. **Log every agent step** with `models.log(agent, message, deal_id=..., **data)`. The dashboard and the workflow graph are built from these logs.
12. **Mock mode must keep working.** With `ALPHADESK_MOCK=1`, every agent returns fixed answers with no LLM key and no internet. The tests and the backup demo depend on this.
13. **No secrets in git.** Keys go in `.env`, which is git-ignored. Add any new setting to `.env.example` with an empty value.
14. **Dependencies:** to add one, uncomment it in `requirements.txt` (or add it there), then tell the team to reinstall.

## UI conventions

- Pages are Jinja templates in `alphadesk/templates/`, styled with Tailwind and made interactive with HTMX. There's no React and no build step.
- Live updates use HTMX polling of a partial route (see `fund/inbox.html` and `/inbox/threads`).
- When a page is finished, replace its `todo(...)` placeholder.
- Never use colour alone to show status. Add a word or icon (for example "🔥 Urgent", "⚠ injection").
- Dark mode comes from `static/theme.css`, which gives each Tailwind colour class a dark value. Use plain classes (no `dark:` variants needed); if you use a light colour class that isn't in `theme.css` yet, add it there (`tests/test_flow_editor_dark_mode.py` lists any that are missing).

## When a package is done

- Its "done when" in `PLAN.md` is met.
- You added at least one test in `tests/`, and the whole `pytest` run passes.
- `flask --app alphadesk run` still starts, and the pages you touched load.
- In `PLAN.md`, add `✅` to the start of your package's ID cell.
- Commit message format: `WP 2C: dummy message channel` followed by a short list of what changed.

## Research packages (1C–1E)

Write one file per task (`docs/research/R1.md` to `R6.md`) using the template in `docs/research/README.md`. For each source, record how it can be accessed (official API, allowed, or forbidden), what fields it provides, what it costs, and link its terms of service. Give a clear recommendation. If a source can't be used, say what the saved snapshot should contain instead.

## Commands

```bash
pip install -r requirements.txt
flask --app alphadesk init-db      # create the database with the default settings
flask --app alphadesk run          # fund platform at /, Seller Sim at /seller
pytest
```
