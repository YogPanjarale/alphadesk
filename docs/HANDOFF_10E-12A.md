# Handoff: 10E, 11A, 11C, 12A (finished 7 Dec)

Yog's agents stopped at the usage limit with each branch pushed as **WIP**. Rushil finished all four on 7 Dec.
Notes for the team are in `docs/TEAM_NOTES.md` (section 4, "10E, 11A, 11C, 12A").

| Branch | Finished with | Tests |
|---|---|---|
| `wp-10e-eval-fixes` | R73: sized tightening, or switch the rule off. Ghoster follow-ups name no amount; the Seller Sim reads the standing offer. `docs/results.md` 10B/10C/10D re-run (mock). | `tests/test_10e_eval_fixes.py` (7); 694 pass on the branch |
| `wp-11a-ui-polish` | Pages finished: local time (R54), citations and vector-only comparables (R43), Top leads. `docs/checks/11A.md`. | `tests/test_11a_ui_polish.py` (9); 696 pass on the branch |
| `wp-11c-screenshots-diagram` | 15 screenshots re-taken from 10E + 11A combined; `docs/media/README.md`; `architecture.md` (Mermaid); two diagram labels fixed. | `tests/test_11c_screenshots.py` (6) |
| `wp-12a-slides` | Deck rebuilt with the new screenshots; slide 8 and the numbers updated for 10E; PLAN, TEAM_NOTES and this file. | `tests/test_12a_deck.py` (4, needs python-pptx) |

**Merge order:** 10E → 11A → 11C → 12A. Run `ALPHADESK_SCHEDULER=0 python -m pytest -q` on `main` after the last
merge (713 with python-pptx installed).

**Still to do:**
- 12A by the team: names and IDs (slide 13 and the README Team table), check the AI disclosure slide and delete its
  amber banner, names in the speaker notes. Then rebuild: `python docs/slides/build_deck.py`.
- By hand: 11B (backup video), 12B (rehearse twice), 12C (submit before 14 Dec).

**Notes:**
- The Groq model is `openai/gpt-oss-120b`.
- The offline backup starts with `flask --app alphadesk demo-offline --reset`.
- After any UI change: `python scripts/screenshots.py`, then `python docs/slides/build_deck.py`.
