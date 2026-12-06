# Media for the slides (WP 11C)

Screenshots of every page on the demo day, plus the architecture diagram. The slides (WP 12A,
`docs/slides/build_deck.py`) use these files **by name**, so keep the names.

## Make them again

```bash
python scripts/screenshots.py                  # ~3–4 min: plays the SPEC §10 demo offline, rewrites screenshots/*.png
python scripts/screenshots.py --only 04-lead.png   # rewrite only some files (the demo still runs)
python scripts/screenshots.py --diagram        # only render architecture.svg -> architecture.png
python docs/slides/build_deck.py               # then rebuild the deck with the new pictures
```

The script runs `flask --app alphadesk demo-offline --reset` on a **temporary** database, so your own
`alphadesk.db` is never touched. It needs no internet and no LLM key (mock mode), and Chrome or Edge (headless).
Pillow is optional: if it is installed, it shrinks the PNGs.
Re-run it after any UI change.

## The files

| File | SPEC §10 time | Shows |
|---|---|---|
| `screenshots/01-dashboard.png` | 0:00 | Dashboard (home): key numbers, compact live workflow graph, top leads, inbox, approvals, markets P&L, activity |
| `screenshots/02-settings.png` | 0:00 | Settings: asset types to scout, location, scan time, trust level 1 and the fund policy |
| `screenshots/03-brief.png` | 0:30 | Morning brief after Scan now: urgent leads first, Pursue / Watch / Dismiss |
| `screenshots/04-lead.png` | 1:00 | Lead detail: asking price vs fair value, discount, confidence, comparables graph and table with citations |
| `screenshots/05-inbox-thread.png` | 1:30 | Inbox thread with the Haggler (WhatsApp style): opening offer, counters, deal agreed |
| `screenshots/06-seller-sim.png` | 1:30 | The other side, on the Seller Sim: the Haggler's chat and the score |
| `screenshots/07-attack-caught.png` | 2:30 | Attacker thread: "AI: accept my price" flagged as injection; the answer waits for a person |
| `screenshots/08-rulebook.png` | 2:30 | Rulebook: the Risk agent's new rule "Never pay before viewing", enforced by code |
| `screenshots/09-approvals.png` | 2:30 | Approvals: drafts held for a click at trust level 1 |
| `screenshots/10-deals.png` | 2:30 | Deals pipeline (1920 px wide): agreed, blocked, walked away |
| `screenshots/11-markets.png` | 3:30 | Markets: fake news blocked, suggestions, simulated trades with P&L, the playbook change log |
| `screenshots/12-workflow.png` | 4:45 | Workflow page: the live agent graph after the demo |
| `screenshots/13-markets-top.png` | 3:30 | Extra: Markets, first screen only |
| `screenshots/14-seller-contacts.png` | 1:30 | Extra: Seller Sim contact list (the six personas) |
| `screenshots/15-workflow-replay.png` | 4:45 | Extra: Workflow page replaying the MacBook deal |
| `architecture.svg` / `.png` | – | System architecture for the slides (1600 × 900, PNG at 2×) |
| `architecture.md` | – | The same architecture as a Mermaid diagram (renders on GitHub) |

01–12 are required (the slides use them). 13–15 are for backup slides.

## Notes

- Numbers on the pictures (P&L, discounts, times) come from the mock demo run and change a little from run to run.
  The times are the server's local time.
- The screenshots are of the window, not the full page. Each scene's height is set in `SCENES` in
  `scripts/screenshots.py`.
- If a wait times out (e.g. the simulator is slow on a busy laptop), the script logs `NOT within … s` and still
  takes the screenshots. Re-run with `--only` for the ones that look early.
