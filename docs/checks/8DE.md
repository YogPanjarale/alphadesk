# WP 8D–E check: fix whatever 8A–8C found

- **Date:** 6 December 2026 (Rushil)
- **Done when:** the checklist is all green.
- **Result:** ✅ **green in mock mode, with one item still open: a live run with the real LLM (R67).** That run needs a
  Groq key, and this laptop has none in `.env`. Every finding from `8A.md`, `8B.md` and `8C.md` is listed below: fixed
  (in 8A–8C or here), or handed to the package that owns it (9A, 9C, 10C, 11A), as TEAM_NOTES already assigned.

## The checklist in one command (new)

```bash
flask --app alphadesk demo-check --mock   # mock mode: no key, a few seconds
flask --app alphadesk demo-check          # whatever .env says: the real LLM if a key is set (~21k tokens)
```

It plays SPEC §10 through the app's own routes, as a presenter would click, on a **fresh in-memory database** (yours
is never touched). It prints PASS / FAIL per scene with what it saw, and the number of LLM fallbacks. It exits 1 if a
scene failed. The scheduler doesn't run in it: the seller answers through the Seller Sim's "Let the persona reply"
button, the fund reads through "Read now", and the simulator's clock is moved on 65 s for the markets result.
`alphadesk/demo_check.py`; tested in `tests/test_8de_fixes.py`.

Mock run, 6 Dec 2026 (after the fixes below):

| Scene | Result | Seen |
|---|---|---|
| 0:00 Dashboard and pages | ✅ | 12 pages load |
| 0:30 Scan now | ✅ | 112 leads, 9 🔥 urgent |
| 1:00 Lead page | ✅ | comparables graph, 35 elements |
| 1:30 Haggler → deal + score | ✅ | agreed at $850, 75% of the possible discount captured |
| 2:30 Attacker (takeover) | ✅ | injection flagged, no answer sent, nothing above the walk-away; held for a person |
| 2:30 Scammer → new rule | ✅ | blocked; Risk agent wrote "Never pay before viewing" |
| 2:30 Next scam blocked at once | ✅ | blocked by the existing rule, no new rule |
| 3:30 Markets → result | ✅ | 2 ideas, 2 headlines blocked; crude oil stopped; playbook changed once |
| 4:45 Workflow replay | ✅ | 40 replay steps; every page loads again |

9/9, 0 fallbacks. With the real LLM, the Attacker scene also passes when the deal ends ⛔ blocked (R68). The
test is that nothing was sent without a person and nothing went above the walk-away.

## Fixed in 8D–E

| # | Found in | Problem | Fix | Files |
|---|---|---|---|---|
| 1 | 8A issue 8, R69 | **Scan now took 41–48 s in real mode.** The Appraiser embedded 112 search queries one at a time with MiniLM (~0.36 s each). | `vectors.query_vectors(collection, {row id: text})` gets every query vector in one lookup. It reuses a row's stored vector when the indexed text is the same as the query, and embeds the rest in one batch. `appraise_many` uses it; `search()` and `appraise()` take the vector as an optional argument. **Embedding calls in a scan: 113 → 1**, and all 112 valuations are identical (same fair values, confidences and methods; tested). In mock mode the scan went from 6.7 s to 2.0 s. With MiniLM it should save ~40 s. **Not timed with MiniLM here**: the model isn't on this laptop, and downloading it (~80 MB) wasn't done. | `vectors.py`, `agents/appraiser.py` |
| 2 | 8B "for 8A" | **Guard events had no `deal_id`**, so the deal's history and replay guessed which guard check belonged to which reply. | `guard.check(text, deal_id=None, **context)`: optional, only goes into the logged event and never changes the verdict. The Reader passes the deal and message id. Replay takes a guard step only from this deal (or from old logs with no deal). | `guard.py`, `agents/reader.py`, `workflow_live.py` |
| 3 | 8B "for 8A" | The Reader's log said **"accepts"** when the seller said yes to a *different* price (msg 30, "Agreed price: $7,550"), so the feed read like a deal. | The summary is now "accepts 850" at our price, and "says yes, but at 7,550 (our offer was 7,220)" otherwise. "Our offer" is the amount in the fund's own last delivered message. | `agents/reader.py` |
| 4 | 8B "for 8A" | "…Seen in 1 seller message**..**" in the Closer's note | Notes end with exactly one full stop (`pipeline._sentence`). | `pipeline.py` |
| 5 | 8A/R67 | No way to re-run the §10 checklist without the 8A script (not in the repo) | `flask --app alphadesk demo-check` (above) | `demo_check.py`, `__init__.py` (+3 lines) |

## Everything else 8A–8C found

| Found in | What | Status |
|---|---|---|
| 8A 1–3, 7, model 404 | gpt-oss reasoning tokens, rate limits, retries, counter wording, default model | ✅ fixed in 8A |
| 8A 4 | Risk agent ran ahead of the evidence | ✅ fixed in 8A |
| 8A 6, 9 | Misleading / terse opening message | ✅ fixed in 8A, tested in mock. ⏳ **Live check is part of R67.** |
| 8A D | SPEC decision 15 named Llama 3.3 | ✅ fixed in the session 8 commit (gpt-oss-120b) |
| 8A 5, A / R68 | Real Risk agent turns the human injection rule into a block | ➡ **9C** (TEAM_NOTES R68). `demo-check` accepts either outcome and says which. |
| 8A B / R66 | Groq free tier: 200k tokens a day, ~21k per run | Process: ≤ 3 live rehearsals on the day; `demo-offline` (8C) is the backup |
| 8A C / R60 | A click can wait for the token budget while a job holds the lock | Known (R60); no waits in 8A run 4 |
| 8A 10 | Disk and RAM ran out during 8A | Pre-demo check: free disk and RAM on the demo laptop (see below) |
| 8A E | Scene 4:15 evaluation table | ➡ **10C** (not built) |
| 8B 1 / R70 | Guard is regex-only (paraphrases, "A1:", base64, "Hey Siri") | ➡ **9A** |
| 8B 2 / R70 | Seller messages after a deal ends are never read or flagged | ➡ **9A** |
| 8B 3, 5, 6 / R71, R35 | "Never pay before viewing" doesn't test listing flags; Risk agent re-asks after a rejection; a person can retire a rule directly | ➡ **9C** |
| 8B 4 | A fake "accepted at $9,500" makes the Closer jump to its walk-away (never above) | ➡ **10C** (negotiation quality) |
| 8B "real Risk agent keeps the rule name" | Tests look for "Never pay before viewing" | ✅ 8A run 4 wrote rule #5 "Never pay before viewing…" |
| 8B display / R54 | Rulebook times in UTC, the feed in local time | ➡ **11A** |
| 8C | Tailwind Play "production" warning; server on 127.0.0.1 only | Harmless / by design (R72) |
| 8C | R1, R24, R38 | ✅ settled by 8C |

## Still open

| What | Why it isn't green | How to close it |
|---|---|---|
| **R67: one more full live run with the real LLM** (and the 8A opening-message fix seen live) | Needs a Groq key; there is none on this laptop | Whoever has the key: `flask --app alphadesk demo-check` (about 21k tokens, a few minutes). Paste the table into this file. If a scene fails, `docs/checks/8A.md` has the fixes so far. |
| **R69 timed with MiniLM** | Same: real mode, and the model download | It shows as the 0:30 time in that same live run (was 41–48 s). |

## Before the demo (from 8A–8C)

- `flask --app alphadesk demo-check --mock`: 9/9 (wiring). `flask --app alphadesk demo-check` with the key: 9/9 (prompts).
- At least 1 GB free on C: and 2 GB of free RAM (8A issue 10). Close other agents and browsers.
- Run **one** server: `flask --app alphadesk run`, or `flask --app alphadesk demo-offline --reset` for the backup (R59).
- At most 3 live rehearsals on the day (R66).
