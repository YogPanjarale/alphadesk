# Handoff: 10E, 11A, 11C, 12A (unfinished, 7 Dec)

The agents stopped at the usage limit. Each branch is pushed as **WIP**. Nothing is merged into `main`.
**Tests were not checked after they stopped.** Before merging a branch, run:
`ALPHADESK_SCHEDULER=0 python -m pytest -q` (the base had 687 passing).

| Branch | Done | Left |
|---|---|---|
| `wp-10e-eval-fixes` | Started on R73 (`market_analyst.py`, `eval10d.py`) and the Ghoster follow-ups (`closer.py`) | Finish both. Re-run the mock 10B and 10D evaluations and update `docs/results.md`. Add `tests/test_10e_*.py`. |
| `wp-11a-ui-polish` | ~26 templates and a new `fund/display.py` (stopped while on the dashboard's top leads and the brief card) | Finish the pages. Dubai time instead of UTC (R54). Citations on the lead page (R43). Write `docs/checks/11A.md` and tests. |
| `wp-11c-screenshots-diagram` | `scripts/screenshots.py`, 14 screenshots (taken **before** the 11A polish), `docs/media/architecture.svg` and `.png` | `docs/media/README.md`, `architecture.md` (Mermaid), `tests/test_11c_screenshots.py`. **After 11A is merged**, re-run `python scripts/screenshots.py`. |
| `wp-12a-slides` | `docs/slides/build_deck.py`, `AlphaDesk.pptx`, README, test | Check the deck. After 11C is merged, rebuild with `python docs/slides/build_deck.py` so the screenshots go in. Fill in names and IDs, and check the AI disclosure slide. |

**Merge order:** 10E → 11A → 11C (then re-run the screenshots) → 12A (then rebuild the deck).
After that: tick the rows in PLAN.md and add notes to TEAM_NOTES.md.
**Still to do by hand:** 11B (backup video), 12B (rehearse twice), 12C (submit before 14 Dec).
**Notes:**
- The Groq model is `openai/gpt-oss-120b`.
- The offline backup starts with `flask --app alphadesk demo-offline --reset`.
