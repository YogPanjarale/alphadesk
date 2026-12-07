# Slides (WP 12A)

`build_deck.py` writes **`AlphaDesk.pptx`** (16:9, 13 slides, speaker notes on every slide). The deck is built by
the script, so **edit the script and rebuild**. Edits made by hand in PowerPoint are lost on the next build. The
one exception is the last step before submitting: names and IDs can be typed straight into the final file.

## Rebuild

```bash
pip install python-pptx          # only needed for the slides; not in requirements.txt
python docs/slides/build_deck.py # -> docs/slides/AlphaDesk.pptx
pytest tests/test_12a_deck.py    # skipped if python-pptx isn't installed
```

Options: `--out other.pptx`, `--media path/to/media`. The script prints which pictures are missing.

**Pictures** come from WP 11C: `docs/media/screenshots/01-dashboard.png … 12-workflow.png` and
`docs/media/architecture.png`. A missing file becomes a grey dashed box that says "screenshot: 04-lead.png" (or
"diagram: architecture.png"). **After 11C is merged, run the script again**; each picture is fitted into its box
without changing its shape. Screenshots are cropped: `focus=(x0, y0, x1, y1)` in each `picture(...)` call names the part of the page to show, in pixels of the 1440 px wide page (the PNGs are 2x, 2880 px; the crop scales), grown to the box's shape, so the text stays readable. If a page layout changes, check those crops after re-running 11C. Used: 01, 03–09, 11, 12 and the architecture diagram. 02-settings and 10-deals are
not used (swap one in by changing the file name in `picture(...)`).

**Numbers** are all in the `NUMBERS` dict at the top of the script, each with a comment naming its source:
`docs/results.md` §10A–10D, `docs/checks/9.md` (red team), `docs/checks/8DE.md` (live demo-check), SPEC §6 and
TEAM_NOTES §5 (test count). If 10E re-runs an evaluation, update the number there and rebuild.
`tests/test_12a_deck.py` checks that a few headline numbers are still in `docs/results.md`.

## Fill in by hand before submitting

1. **Slide 13, Team:** replace the 5 `[name]` / `[ID]` placeholders, in speaking order (best: in the
   `rows` loop of slide 13 in the script, then rebuild). Also fill the Team table in the root `README.md`.
2. **Slide 12, AI tool disclosure:** it's a factual draft marked **"TEAM: check and edit"**. Check it, add any
   other AI tools you used (`[TEAM: add any other AI tools you used]`), then delete the amber banner (the
   `WARN_BG` box in slide 12).
3. Speaker notes say `[team]` and `[Presenter N]`: put your names in.
4. Test count on slide 11 (713) is from TEAM_NOTES; update it if it changed.

## Slides and who presents them (5 people, about 1 minute each)

| # | Slide | Picture | Presenter |
|---|---|---|---|
| 1 | Title: AlphaDesk, a multi-agent AI deal desk | 12-workflow | 1 |
| 2 | The problem, and what AlphaDesk does | 01-dashboard | 1 |
| 3 | Architecture: 8 agents, 2 platforms | architecture | 1 |
| 4 | Find and value: the morning brief (Scout 100%, Appraiser 1.8%) | 03-brief, 04-lead | 2 |
| 5 | Negotiate: the Closer against 6 personas (93.7% captured) | 05-inbox-thread, 06-seller-sim | 2 |
| 6 | Safety 1: the guard (71/71 attacks caught) | 07-attack-caught | 3 |
| 7 | Safety 2: AI writes the rules, code enforces them; trust levels | 08-rulebook, 09-approvals | 3 |
| 8 | Markets: ideas run in a simulator (playbook before and after, in-sample) | 11-markets | 4 |
| 9 | Evaluation: our team vs one AI with every tool (0 vs 56 unsafe) | | 4 |
| 10 | Results against our targets | | 4 |
| 11 | Tools we used | | 5 |
| 12 | AI tool disclosure (**TEAM: check and edit**) | | 5 |
| 13 | Team (names, IDs) · Thank you | | 5 |

The split is also in `PRESENTERS` in the script (slide 13's "Presents" column comes from it). Presenter 4 has
three slides, but slide 8 takes about 15 seconds. Each slide's notes say who speaks and for how long.

## Design

One font (Segoe UI), dark text on a light slate background, one teal accent. Body text is 18–20 pt; only the
footer and source line are smaller. Status is never shown by colour alone: "Met" / "Reported" are words, and
red and green numbers sit in labelled rows and columns.
