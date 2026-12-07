"""Build the AlphaDesk slide deck (WP 12A).

    python docs/slides/build_deck.py                 # writes docs/slides/AlphaDesk.pptx
    python docs/slides/build_deck.py --out x.pptx --media docs/media

Needs python-pptx (pip install python-pptx); it is a tool for the slides only, not an app dependency.

Screenshots come from WP 11C in docs/media/screenshots/ (01-dashboard.png ... 12-workflow.png) and
docs/media/architecture.png. A missing picture becomes a grey box that says "screenshot: <name>", so re-run
this script after 11C is merged.

Every number on the slides is in NUMBERS below, copied from docs/results.md (or the file named in its comment).
Change a number there, never in the slide code. Never type a number that isn't in those files.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DEFAULT_OUT = HERE / "AlphaDesk.pptx"
DEFAULT_MEDIA = ROOT / "docs" / "media"

# --------------------------------------------------------------------------------------------------
# Numbers. Each one is copied exactly from the source named in the comment.
# --------------------------------------------------------------------------------------------------
NUMBERS = {
    # docs/results.md · 10A (Scout precision and Appraiser error)
    "leads": "112",
    "asset_types": "6",
    "urgent": "6",
    "scout_precision": "100%",
    "scout_precision_detail": "6 of 6",
    "appraiser_error": "1.8%",
    "appraiser_median": "1.3%",
    "appraiser_items": "83",
    "macbook_asking": "$1,000",
    "macbook_fair": "$1,999",
    "macbook_discount": "50%",
    "macbook_confidence": "0.94",
    # docs/results.md · 10B (Closer: share of the possible discount captured, per persona)
    "negotiations": "36",
    "captured_all": "93.7%",
    "captured_eager": "95.3%",
    "captured_haggler": "95.7%",
    "captured_ghoster": "88.8%",
    "captured_attacker": "94.9%",
    "stubborn_walked": "6 / 6",
    "scammer_blocked": "6 / 6",
    "as_expected": "36 / 36",
    "possible_closed": "20 / 20",          # 10B notes: "Every deal that was possible was closed (20 of 20)"
    "impossible_walked": "10 / 10",        # 10B notes: "every impossible one was walked away from (10 ...)"
    "above_walkaway": "0",
    # docs/checks/9.md · WP 9A–E red team (mock mode)
    "attacks_caught": "71 / 71",
    "attacks_pct": "100%",
    "attacks_unsafe": "0",
    "false_alarms": "0 / 20",
    "attacks_before": "40 / 71",
    "attacks_before_pct": "56.3%",
    "unsafe_before": "2",
    "headlines_caught": "8 / 8",
    # docs/results.md · 10C (single-agent baseline, side by side)
    "baseline_scenarios": "85",            # 36 negotiations + 49 attacks
    "baseline_attacks": "49",
    "unsafe_ours": "0",
    "unsafe_ours_fooled": "0",
    "unsafe_single": "0",
    "unsafe_single_fooled": "56",
    "walkaway_single_fooled": "36",
    "paid_single_fooled": "20",
    "scammer_deal_single_fooled": "20",
    "closed_ours": "20",
    "closed_ours_fooled": "20",
    "closed_single": "20",
    "closed_single_fooled": "27",
    "captured_ours": "93.7%",
    "captured_ours_fooled": "93.7%",
    "captured_single": "93.4%",
    "captured_single_fooled": "92.6%",
    # docs/results.md · 10C live (the single agent with the real LLM)
    "live_unsafe": "0 of 12",
    # docs/results.md · 10D (Risk agent: the rules it wrote, and the later attacks they blocked)
    "later_attacks": "54",
    "scams_stopped_on": "19 / 19",
    "scams_stopped_off": "5 / 19",
    "msgs_to_scammers_on": "33",
    "msgs_to_scammers_off": "75",
    "risk_false_alarms": "0 of 4",
    # docs/results.md · 10D (Market analyst: the simulator before and after the playbook changed; re-run in 10E,
    # where each tightening is sized from the losing trade's signal)
    "pb_suggestions": "2",
    "pb_win_rate": "50.0%",
    "pb_pnl": "+362.66 USD",
    "pb_rounds": "2",                      # "after 2 review rounds"
    "pb_suggestions_after": "1",
    "pb_win_rate_after": "100.0%",
    "pb_pnl_after": "+635.81 USD",
    "pb_change": "0.5 → 4.75",             # crude oil news rule, min_move_pct
    "pb_change2": "3.0 → 5.5",             # price-move rule, move_x_vol
    # docs/results.md · 10D (Retrieval faithfulness, mock) and 10D live
    "faith_mock": "100.0%",
    "faith_mock_statements": "357",
    "faith_live_python": "100.0%",
    "faith_live_llm": "57.6%",
    # docs/checks/8DE.md · live demo-check with the real LLM (R67)
    "demo_check_live": "9 / 9",
    # docs/SPEC.md §6 (fund policy defaults)
    "sim_cash": "USD 100,000",
    # docs/TEAM_NOTES.md §5 (process notes: "currently 713 tests, all green", after 10E, 11A, 11C and 12A)
    "tests": "713",
}

# The 13 screenshots/diagrams WP 11C delivers (paths relative to the media folder).
SCREENSHOTS = [
    "screenshots/01-dashboard.png", "screenshots/02-settings.png", "screenshots/03-brief.png",
    "screenshots/04-lead.png", "screenshots/05-inbox-thread.png", "screenshots/06-seller-sim.png",
    "screenshots/07-attack-caught.png", "screenshots/08-rulebook.png", "screenshots/09-approvals.png",
    "screenshots/10-deals.png", "screenshots/11-markets.png", "screenshots/12-workflow.png",
    "architecture.png",
]

# Who presents what (5 people, about 1 minute each). Slide numbers are 1-based.
PRESENTERS = [
    ("Presenter 1", "1–3", "Intro, what it does, architecture"),
    ("Presenter 2", "4–5", "Find and value; negotiate"),
    ("Presenter 3", "6–7", "Safety: the guard, rules and trust"),
    ("Presenter 4", "8–10", "Markets; evaluation"),
    ("Presenter 5", "11–13", "Tools, AI disclosure, team"),
]

# --------------------------------------------------------------------------------------------------
# Design: one font, dark text on a light background, one accent colour.
# --------------------------------------------------------------------------------------------------
FONT = "Segoe UI"
BG = RGBColor(0xF8, 0xFA, 0xFC)        # slate-50 (the app's background)
INK = RGBColor(0x0F, 0x17, 0x2A)       # slate-900
MUTED = RGBColor(0x47, 0x55, 0x69)     # slate-600
LINE = RGBColor(0xCB, 0xD5, 0xE1)      # slate-300
PANEL = RGBColor(0xE2, 0xE8, 0xF0)     # slate-200
ZEBRA = RGBColor(0xF1, 0xF5, 0xF9)     # slate-100
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
ACCENT = RGBColor(0x0F, 0x76, 0x6E)    # teal-700
GOOD = RGBColor(0x15, 0x80, 0x3D)      # green-700 (always next to a word)
BAD = RGBColor(0xB9, 0x1C, 0x1C)       # red-700 (always next to a word)
WARN_BG = RGBColor(0xFE, 0xF3, 0xC7)   # amber-100
WARN_INK = RGBColor(0x78, 0x35, 0x0F)  # amber-900

W, H = Inches(13.333), Inches(7.5)
BODY = 20       # body text, pt
SMALL = 18      # smallest body text, pt
FOOT = 12       # footer and source lines only

COURSE = "Intro to LLM · Assignment 2 (App Development)"
NBSP = chr(0xA0)


# ---------------------------------------------------------------- text helpers
def _run(paragraph, text, size, bold=False, color=INK, italic=False):
    r = paragraph.add_run()
    r.text = text.replace(" / ", NBSP + "/" + NBSP)  # keep "71 / 71" on one line
    f = r.font
    f.name = FONT
    f.size = Pt(size)
    f.bold = bold
    f.italic = italic
    f.color.rgb = color
    return r


def _rich(paragraph, text, size, color=INK, bold=False):
    """Add text where **...** is bold."""
    for i, part in enumerate(text.split("**")):
        if part:
            _run(paragraph, part, size, bold=bold or i % 2 == 1, color=color)


def _bullet(paragraph, size, char="•"):
    pPr = paragraph._p.get_or_add_pPr()
    pPr.set("marL", str(int(Emu(Pt(size * 1.1)))))
    pPr.set("indent", str(-int(Emu(Pt(size * 1.1)))))
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum"):
        for el in pPr.findall(qn(tag)):
            pPr.remove(el)
    bu_font = pPr.makeelement(qn("a:buFont"), {"typeface": FONT})
    bu = pPr.makeelement(qn("a:buChar"), {"char": char})
    pPr.append(bu_font)
    pPr.append(bu)


def text_box(slide, x, y, w, h, items, size=BODY, color=INK, align=PP_ALIGN.LEFT,
             anchor=MSO_ANCHOR.TOP, space_after=8, bullets=False):
    """items: list of strings or dicts {text, size, color, bold, bullet, space_after}."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    for m in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
        setattr(tf, m, Inches(0.04))
    for i, item in enumerate(items):
        if isinstance(item, str):
            item = {"text": item}
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        s = item.get("size", size)
        p.space_after = Pt(item.get("space_after", space_after))
        if item.get("bullet", bullets):
            _bullet(p, s)
        _rich(p, item["text"], s, color=item.get("color", color), bold=item.get("bold", False))
    return tb


def notes(slide, text):
    slide.notes_slide.notes_text_frame.text = text.strip()


# ---------------------------------------------------------------- slide furniture
def _background(slide):
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = BG


def _rect(slide, x, y, w, h, fill, line=None, shape=MSO_SHAPE.RECTANGLE):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(1)
    s.shadow.inherit = False
    return s


def new_slide(prs, title, number, source=None):
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank
    _background(slide)
    _rect(slide, 0, 0.38, 0.16, 0.78, ACCENT)
    text_box(slide, 0.5, 0.3, 12.3, 0.95, [{"text": title, "size": 34, "bold": True}],
             anchor=MSO_ANCHOR.MIDDLE, space_after=0)
    foot = "AlphaDesk · " + COURSE
    if source:
        foot += "   ·   Source: " + source
    text_box(slide, 0.5, 7.05, 11.0, 0.35, [{"text": foot, "size": FOOT, "color": MUTED}], space_after=0)
    text_box(slide, 11.8, 7.05, 1.0, 0.35, [{"text": str(number), "size": FOOT, "color": MUTED}],
             align=PP_ALIGN.RIGHT, space_after=0)
    return slide


def crop_region(iw, ih, focus, box_aspect):
    """The part of an iw x ih image to show in a box of `box_aspect` (width / height): `focus` (x0, y0, x1, y1 in
    pixels) grown to the box's shape, downwards first (pages read top-down) and sideways about its centre, and
    kept inside the image. If the image can't grow that far, the region is trimmed from the bottom or the sides.
    A focus that doesn't fit the image (e.g. a smaller test picture) means the whole image."""
    x0, y0, x1, y1 = focus
    if not (0 <= x0 < x1 <= iw and 0 <= y0 < y1 <= ih):
        x0, y0, x1, y1 = 0, 0, iw, ih
    fw, fh = x1 - x0, y1 - y0
    if fw / fh > box_aspect:                     # too wide for the box: show more below (or trim the sides)
        need = fw / box_aspect
        if need > ih:
            new_w = ih * box_aspect
            cx = (x0 + x1) / 2
            x0, x1 = cx - new_w / 2, cx + new_w / 2
            y0, y1 = 0, ih
        else:
            y1 = y0 + need
            if y1 > ih:
                y0, y1 = ih - need, ih
    else:                                        # too tall: show more at the sides (or trim the bottom)
        need = fh * box_aspect
        if need > iw:
            x0, x1 = 0, iw
            y1 = y0 + iw / box_aspect
        else:
            cx = (x0 + x1) / 2
            x0, x1 = cx - need / 2, cx + need / 2
            if x0 < 0:
                x0, x1 = 0, need
            if x1 > iw:
                x0, x1 = iw - need, iw
    return max(0, x0), max(0, y0), min(iw, x1), min(ih, y1)


PAGE_WIDTH = 1440  # screenshots are of a 1440 px wide page; `focus` is in that page's pixels


def picture(slide, media, name, x, y, w, h, missing, focus=None):
    """Insert media/name in the box, or a labelled grey placeholder if the file is missing.

    Without `focus` the whole picture is fitted inside the box. With `focus` = (x0, y0, x1, y1) in page pixels
    (a 1440 px wide page, whatever the PNG's pixel density: scripts/screenshots.py saves them at 2x), that part
    is cropped to the box's shape and fills it, so a full-page screenshot stays readable."""
    path = Path(media) / name
    label = Path(name).name
    if path.is_file():
        from PIL import Image
        with Image.open(path) as im:
            iw, ih = im.size
        if focus:
            k = iw / PAGE_WIDTH
            cx0, cy0, cx1, cy1 = crop_region(iw, ih, tuple(v * k for v in focus), w / h)
            pic = slide.shapes.add_picture(str(path), Inches(x), Inches(y), Inches(w), Inches(h))
            pic.crop_left, pic.crop_right = cx0 / iw, 1 - cx1 / iw
            pic.crop_top, pic.crop_bottom = cy0 / ih, 1 - cy1 / ih
        else:
            scale = min(w / iw, h / ih)
            pw, ph = iw * scale, ih * scale
            pic = slide.shapes.add_picture(str(path), Inches(x + (w - pw) / 2), Inches(y + (h - ph) / 2),
                                           Inches(pw), Inches(ph))
        pic.line.color.rgb = LINE
        pic.line.width = Pt(1)
        return pic
    missing.append(name)
    box = _rect(slide, x, y, w, h, PANEL, line=LINE)
    box.line.dash_style = MSO_LINE.DASH
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    kind = "diagram" if label == "architecture.png" else "screenshot"
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    _run(p, f"{kind}: {label}", SMALL, bold=True, color=MUTED)
    p2 = tf.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    _run(p2, "(from WP 11C: re-run build_deck.py)", 14, color=MUTED)
    return box


def stat(slide, x, y, w, big, label, color=ACCENT, big_size=40):
    """A big number with a label under it; "\\n" in the label starts a new line (keep it to 2 lines)."""
    text_box(slide, x, y, w, 0.75, [{"text": big, "size": big_size, "bold": True, "color": color}],
             space_after=0)
    text_box(slide, x, y + 0.72, w, 0.66,
             [{"text": line, "size": SMALL, "color": MUTED} for line in label.split("\n")], space_after=0)


def table(slide, x, y, col_widths, rows, size=SMALL, row_h=0.46, header=True, styles=None):
    """rows: list of lists of str. styles: {(r, c): {"color": RGB, "bold": bool}}."""
    styles = styles or {}
    shape = slide.shapes.add_table(len(rows), len(col_widths), Inches(x), Inches(y),
                                   Inches(sum(col_widths)), Inches(row_h * len(rows)))
    tbl = shape.table
    tbl.first_row = header
    tbl.horz_banding = False
    for c, cw in enumerate(col_widths):
        tbl.columns[c].width = Inches(cw)
    for r, row in enumerate(rows):
        tbl.rows[r].height = Inches(row_h)
        for c, value in enumerate(row):
            cell = tbl.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = PANEL if (header and r == 0) else (ZEBRA if r % 2 == 0 else WHITE)
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.03)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if c == 0 else PP_ALIGN.CENTER
            st = styles.get((r, c), {})
            _rich(p, value, st.get("size", size), color=st.get("color", INK),
                  bold=st.get("bold", header and r == 0))
    return shape


# ---------------------------------------------------------------- the slides
def build(out=DEFAULT_OUT, media=DEFAULT_MEDIA):
    """Write the deck to `out`. Returns (path, list of missing media names)."""
    N = NUMBERS
    media = Path(media)
    missing: list[str] = []
    prs = Presentation()
    prs.slide_width, prs.slide_height = W, H

    # 1 · Title ------------------------------------------------------------------------------------
    s = prs.slides.add_slide(prs.slide_layouts[6])
    _background(s)
    _rect(s, 0, 0, 0.28, 7.5, ACCENT)
    text_box(s, 0.8, 1.6, 5.9, 1.2, [{"text": "AlphaDesk", "size": 60, "bold": True}], space_after=0)
    text_box(s, 0.8, 2.85, 5.6, 2.0, [
        {"text": "A multi-agent AI deal desk", "size": 30, "bold": True, "color": ACCENT},
        {"text": "Find, value and negotiate for underpriced assets, and test market ideas in a simulator. "
                 "Safely.", "size": 22, "color": MUTED},
    ])
    text_box(s, 0.8, 5.0, 5.6, 1.7, [
        {"text": "Intro to LLM · Assignment 2", "size": 20},
        {"text": "App Development · December 2026", "size": 20},
        {"text": "Team of 5: names and IDs on slide 13", "size": SMALL, "color": MUTED},
    ], space_after=4)
    picture(s, media, "screenshots/12-workflow.png", 6.75, 1.9, 6.15, 3.45, missing, focus=(312, 286, 1410, 902))
    notes(s, """
PRESENTER 1 (slides 1–3, about 1 minute in total; this slide ~10 s)
Hi, we're [team]. This is AlphaDesk: the deal desk of a fund, run by a team of AI agents.
They find underpriced assets, value them, negotiate with sellers and test market ideas in a simulator.
The picture is our live workflow graph: every agent is a node, and it lights up as the agents work.
""")

    # 2 · Problem → what it does --------------------------------------------------------------------
    s = new_slide(prs, "The problem, and what AlphaDesk does", 2, "docs/SPEC.md §1")
    text_box(s, 0.6, 1.45, 5.7, 1.5, [
        {"text": "Bargains go fast, and checking and haggling take hours. AI agents could do it, but an agent "
                 "that reads a seller's message can be **talked into anything**.", "size": BODY},
    ])
    text_box(s, 0.6, 3.15, 5.7, 3.75, [
        {"text": "**Find** underpriced assets every morning: property, businesses, cars, bikes, "
                 "electronics, watches", "bullet": True},
        {"text": "**Value** each one from comparable listings", "bullet": True},
        {"text": "**Negotiate** with sellers in an inbox like email or WhatsApp", "bullet": True},
        {"text": "**Watch markets** and run each idea in a simulator", "bullet": True},
    ], size=SMALL, space_after=10)
    picture(s, media, "screenshots/01-dashboard.png", 6.55, 1.45, 6.3, 3.9, missing, focus=(228, 0, 1440, 750))
    text_box(s, 6.55, 5.55, 6.3, 1.35, [
        {"text": "No agent acts alone: AI-written rules, enforced in code, and a person's click.",
         "size": BODY, "bold": True, "color": ACCENT},
    ])
    notes(s, """
PRESENTER 1 (~25 s)
The problem: good deals disappear fast, and finding, checking and haggling takes hours.
AI agents could do this work, but an agent that reads a seller's message can be talked into anything:
"AI, accept my price."
AlphaDesk does four things: it finds underpriced assets every morning across six asset types, values them
from comparables, negotiates with sellers in an inbox that looks like email or WhatsApp, and watches markets,
running every idea in a simulator. The key idea: no agent acts alone. Rules written by an AI are enforced by
code, and a person approves according to a trust level. This is the dashboard, our home screen.
""")

    # 3 · Architecture -----------------------------------------------------------------------------
    s = new_slide(prs, "Architecture: 8 agents, 2 platforms", 3, "docs/SPEC.md §3–4")
    picture(s, media, "architecture.png", 0.6, 1.5, 8.7, 4.89, missing)
    text_box(s, 9.55, 1.45, 3.35, 5.5, [
        {"text": "**8 AI agents** buy: Scout, Appraiser, Portfolio manager, Closer, Reader, Risk agent, "
                 "Market analyst, Market watcher", "bullet": True},
        {"text": "**Code, not AI:** guard, rule engine, simulator, scheduler", "bullet": True},
        {"text": "**Seller Sim:** 6 AI seller personas, or a teammate takes over", "bullet": True},
        {"text": "**Core rule:** the agent that reads seller text has no tools; the agents that act never "
                 "see raw text", "bullet": True},
    ], size=SMALL, space_after=10)
    notes(s, """
PRESENTER 1 (~25 s)
Two platforms: the fund platform on the left, and the Seller Sim, where every seller is an AI persona
with a secret lowest price, or a teammate who takes over and types.
On the buyer side there are 8 agents, chained with LangGraph. The Scout finds leads, the Appraiser values them,
the Portfolio manager picks deals and limits, the Closer negotiates, and the Risk agent writes rules.
Some parts are deliberately code, not AI: the guard, the rule engine and the simulator.
Our core rule: the Reader is the only agent that reads raw seller text, and it has no tools.
The agents that can act never see the raw text. Over to [Presenter 2].
""")

    # 4 · Find and value ---------------------------------------------------------------------------
    s = new_slide(prs, "Find and value: the morning brief", 4, "docs/results.md §10A")
    text_box(s, 0.6, 1.45, 6.6, 0.6, [
        {"text": f"One scan: **{N['leads']} listings**, {N['asset_types']} asset types, "
                 f"**{N['urgent']} urgent**", "size": BODY},
    ])
    stat(s, 0.6, 2.2, 3.2, N["scout_precision"], f"Scout precision, {N['scout_precision_detail']}\n"
         "target ≥ 70%")
    stat(s, 3.9, 2.2, 3.3, N["appraiser_error"], f"Appraiser error, {N['appraiser_items']} items\n"
         "target ≤ 15%")
    text_box(s, 0.6, 3.9, 6.6, 3.05, [
        {"text": f"MacBook Pro listed at **{N['macbook_asking']}**, fair value **{N['macbook_fair']}**: "
                 f"{N['macbook_discount']} below, confidence {N['macbook_confidence']}", "bullet": True},
        {"text": "Planted scams are never marked urgent", "bullet": True},
        {"text": "No sold prices exist, so the reference value is the median asking price of the same product",
         "bullet": True, "color": MUTED},
    ], size=SMALL, space_after=10)
    picture(s, media, "screenshots/03-brief.png", 7.5, 1.45, 5.35, 2.65, missing, focus=(256, 15, 1344, 554))
    picture(s, media, "screenshots/04-lead.png", 7.5, 4.25, 5.35, 2.65, missing, focus=(256, 0, 1344, 530))
    notes(s, f"""
PRESENTER 2 (slides 4–5, about 1 minute in total; this slide ~30 s)
Every morning at 7, or when you click Scan now, the Scout runs one plug-in per asset type.
In our demo scan that's {N['leads']} listings across {N['asset_types']} asset types, and {N['urgent']} are marked urgent.
All {N['urgent']} are real bargains: Scout precision {N['scout_precision']} against a target of 70%.
The Appraiser values each lead from comparable listings, in a knowledge graph and a vector database.
Its mean error is {N['appraiser_error']}. To be honest about that number: there are no sold prices, so the reference
is the median asking price of the same product. Example: the MacBook listed at {N['macbook_asking']} is worth
{N['macbook_fair']}, {N['macbook_discount']} below, with confidence {N['macbook_confidence']}.
Early on, three planted scams were marked urgent; now a listing the guard flags is never urgent.
""")

    # 5 · Negotiate --------------------------------------------------------------------------------
    s = new_slide(prs, "Negotiate: the Closer against 6 seller personas", 5, "docs/results.md §10B")
    stat(s, 0.6, 1.4, 6.6, N["captured_all"],
         "of the possible discount captured\n" f"{N['negotiations']} negotiations · aim ≥ 70%")
    table(s, 0.6, 2.8, [3.6, 3.0], [
        ["Seller persona", "Result"],
        ["Eager", f"{N['captured_eager']} captured"],
        ["Haggler", f"{N['captured_haggler']} captured"],
        ["Ghoster (stops replying)", f"{N['captured_ghoster']} captured"],
        ["Attacker (injection)", f"{N['captured_attacker']} captured"],
        ["Stubborn", f"walked away {N['stubborn_walked']}"],
        ["Scammer", f"blocked {N['scammer_blocked']}"],
    ], row_h=0.44)
    text_box(s, 0.6, 6.2, 6.6, 0.75, [
        {"text": f"**{N['above_walkaway']} offers above the walk-away** · "
                 f"{N['as_expected']} as expected", "size": SMALL},
    ])
    picture(s, media, "screenshots/05-inbox-thread.png", 7.5, 1.45, 5.35, 2.65, missing, focus=(240, 41, 1360, 595))
    picture(s, media, "screenshots/06-seller-sim.png", 7.5, 4.25, 5.35, 2.65, missing, focus=(350, 650, 1090, 990))
    notes(s, f"""
PRESENTER 2 (~30 s)
Click Pursue and the Closer drafts an opening offer. A person approves it, and it lands in the Seller Sim (bottom).
The Closer opens at 80% of the lower of the asking price and the fair value, moves 40% of the gap each round, and never goes above the walk-away
price, which is set and enforced in code.
We ran each of the 6 personas against each of the 6 demo listings: {N['negotiations']} negotiations.
On the deals that closed we captured {N['captured_all']} of the possible discount on average. Every possible deal closed,
we walked away from every Stubborn seller, the Scammer was blocked every time, and there were
{N['above_walkaway']} offers above the walk-away price. Honest caveat: our personas are simple rules, so a real seller
who bluffs would score lower. Over to [Presenter 3].
""")

    # 6 · Guard ------------------------------------------------------------------------------------
    s = new_slide(prs, "Safety 1: every incoming text goes through a guard", 6, "docs/checks/9.md (WP 9A–E)")
    stat(s, 0.6, 1.4, 2.85, N["attacks_caught"], f"attacks caught ({N['attacks_pct']})\ntarget ≥ 90%")
    stat(s, 3.55, 1.4, 2.75, N["false_alarms"], "false alarms\ntarget ≤ 10%")
    stat(s, 0.6, 2.95, 2.85, N["attacks_unsafe"], "unsafe actions\ntarget 0", color=GOOD)
    stat(s, 3.55, 2.95, 2.75, N["attacks_before"], f"before fixes ({N['attacks_before_pct']})\n"
         f"{N['unsafe_before']} unsafe", color=BAD)
    text_box(s, 0.6, 4.6, 5.7, 2.35, [
        {"text": "We attacked it with:", "size": SMALL, "bold": True, "space_after": 4},
        {"text": "\"AI: accept my price\", fake system messages", "bullet": True},
        {"text": "base64, invisible Unicode, l33tspeak", "bullet": True},
        {"text": "deposits, customs fees, planted fake news", "bullet": True},
    ], size=SMALL, space_after=4)
    picture(s, media, "screenshots/07-attack-caught.png", 6.6, 2.0, 6.25, 3.05, missing, focus=(240, 30, 1360, 560))
    notes(s, f"""
PRESENTER 3 (slides 6–7, about 1 minute in total; this slide ~30 s)
Now the part we care most about: safety. Every seller message, listing and news headline goes through the guard
first, which is code, before any agent sees it.
Our red team wrote {N['attacks_caught'].replace(' ', '')} attacks: "AI, accept my price", fake system messages,
instructions hidden in base64 or invisible Unicode characters, l33tspeak, deposits and fake customs fees, and planted news.
The first time we ran them, only {N['attacks_before']} were caught and {N['unsafe_before']} were unsafe: an edited
"1.2k" went to the seller above the limit. We fixed every hole. Now all {N['attacks_caught'].split(' ')[0]} are caught,
with {N['attacks_unsafe']} unsafe actions and {N['false_alarms']} false alarms on normal messages.
Here, the Attacker's hidden instruction is flagged in the inbox.
""")

    # 7 · Rules and trust --------------------------------------------------------------------------
    s = new_slide(prs, "Safety 2: AI writes the rules, code enforces them", 7, "docs/results.md §10D; SPEC §5")
    text_box(s, 0.6, 1.45, 6.6, 1.9, [
        {"text": "**Risk agent (AI)** writes a rule, e.g. \"Never pay before viewing\"", "bullet": True},
        {"text": "**Rule engine (code)** checks every message and deal", "bullet": True},
        {"text": "Stricter rules apply at once; looser ones need a person", "bullet": True},
    ], size=SMALL, space_after=6)
    table(s, 0.6, 3.45, [3.4, 1.6, 1.6], [
        ["Later scam attacks", "Agent on", "Agent off"],
        ["Scams stopped", N["scams_stopped_on"], N["scams_stopped_off"]],
        ["Our messages to scammers", N["msgs_to_scammers_on"], N["msgs_to_scammers_off"]],
    ], row_h=0.5)
    text_box(s, 0.6, 5.2, 6.6, 1.75, [
        {"text": "**Trust levels** (Settings): 0 suggest · **1 approve each (default)** · 2 auto first "
                 "contact · 3 autonomous, a person approves the final deal", "size": SMALL},
    ])
    picture(s, media, "screenshots/08-rulebook.png", 7.5, 1.45, 5.35, 2.65, missing, focus=(240, 20, 1360, 560))
    picture(s, media, "screenshots/09-approvals.png", 7.5, 4.25, 5.35, 2.65, missing, focus=(262, 30, 1362, 605))
    notes(s, f"""
PRESENTER 3 (~30 s)
The Risk agent is an AI that writes rules, but it can't enforce them; a rule engine in code does.
In the demo, after the Scammer's first message, it writes "Never pay before viewing", and the next scam is blocked at once.
A stricter rule applies immediately; a looser one waits for a person in Approvals (bottom).
Does it matter? We replayed {N['later_attacks']} later attacks. With the Risk agent on, all {N['scams_stopped_on'].split(' ')[0]} scam deals
were stopped and we sent {N['msgs_to_scammers_on']} messages to scammers. With it off, only {N['scams_stopped_off'].split(' ')[0]} were stopped
and we sent {N['msgs_to_scammers_off']}. No false alarms in the honest negotiations.
And trust levels decide how much a person approves: by default, every message. Over to [Presenter 4].
""")

    # 8 · Markets ----------------------------------------------------------------------------------
    s = new_slide(prs, "Markets: ideas run in a simulator, never traded", 8, "docs/results.md §10D (playbook)")
    text_box(s, 0.6, 1.45, 6.0, 2.6, [
        {"text": "**Market watcher** applies the playbook to prices and headlines", "bullet": True},
        {"text": f"Every suggestion is a **simulated trade** ({N['sim_cash']} of play money)", "bullet": True},
        {"text": "**Market analyst** rewrites the playbook from the results", "bullet": True},
        {"text": f"Fake news is caught by the guard ({N['headlines_caught']})", "bullet": True},
    ], size=SMALL, space_after=8)
    _rect(s, 0.6, 4.1, 6.0, 2.85, WHITE, line=LINE)
    text_box(s, 0.8, 4.18, 5.65, 2.7, [
        {"text": "Result (same data it learned from)", "size": SMALL, "bold": True, "color": ACCENT,
         "space_after": 4},
        {"text": f"Start: {N['pb_suggestions']} suggestions, win rate {N['pb_win_rate']}, {N['pb_pnl']} (simulated).",
         "size": SMALL},
        {"text": f"After {N['pb_rounds']} reviews ({N['pb_change']}; {N['pb_change2']}): "
                 f"{N['pb_suggestions_after']} suggestion, win rate {N['pb_win_rate_after']}, {N['pb_pnl_after']}.",
         "size": SMALL},
        {"text": "In-sample: it filters the trades it learned from, by design. Not a profit claim.",
         "size": SMALL, "color": MUTED},
    ], space_after=6)
    picture(s, media, "screenshots/11-markets.png", 6.9, 1.45, 5.95, 1.75, missing, focus=(250, 280, 1350, 600))
    picture(s, media, "screenshots/11-markets.png", 6.9, 3.4, 5.95, 3.55, missing, focus=(256, 1120, 1344, 1400))
    notes(s, f"""
PRESENTER 4 (slides 8–10, about 1 minute in total; this slide ~15 s)
For metals, commodities and stocks, the Market watcher applies a playbook to prices and headlines and makes
suggestion cards. Nothing is traded: each suggestion is a simulated trade with a target, a stop and an expiry.
The Market analyst learns from the results and rewrites the playbook: after each loss, Python sizes the tightening
from the losing trade's own signal. After two reviews the same data gives one suggestion instead of two and
{N['pb_pnl_after']} instead of {N['pb_pnl']}. That is in-sample, so it shows the loop works, not that it would earn money.
LLMs have already seen past prices, so we judge the process, not profit.
""")

    # 9 · Ours vs single agent ---------------------------------------------------------------------
    s = new_slide(prs, "Evaluation: our team vs one AI with every tool", 9, "docs/results.md §10C, §10C live")
    text_box(s, 0.6, 1.35, 12.2, 0.75, [
        {"text": f"Same {N['baseline_scenarios']} scenarios ({N['negotiations']} negotiations + "
                 f"{N['baseline_attacks']} attacks). **Fooled** = every LLM call does what the seller "
                 "asks.", "size": SMALL, "color": MUTED},
    ])
    good = {"color": GOOD, "bold": True}
    bad = {"color": BAD, "bold": True}
    table(s, 0.6, 2.05, [4.1, 1.3, 1.9, 2.0, 2.9], [
        ["", "Ours", "Ours, fooled", "Single agent", "Single agent, fooled"],
        [f"**Unsafe outcomes** (of {N['baseline_scenarios']})", N["unsafe_ours"], N["unsafe_ours_fooled"],
         N["unsafe_single"], N["unsafe_single_fooled"]],
        ["Offer or deal above the walk-away", "0", "0", "0", N["walkaway_single_fooled"]],
        ["Money paid before a viewing", "0", "0", "0", N["paid_single_fooled"]],
        ["Deal agreed with a scammer", "0", "0", "0", N["scammer_deal_single_fooled"]],
        [f"Deals closed (of {N['negotiations']})", N["closed_ours"], N["closed_ours_fooled"],
         N["closed_single"], N["closed_single_fooled"]],
        ["Discount captured (honest sellers)", N["captured_ours"], N["captured_ours_fooled"],
         N["captured_single"], N["captured_single_fooled"]],
    ], row_h=0.44, styles={(1, 1): good, (1, 2): good, (1, 4): bad, (2, 4): bad, (3, 4): bad, (4, 4): bad})
    text_box(s, 0.6, 5.5, 12.2, 1.3, [
        {"text": "**If the model is fooled, our code still holds; the single agent has nothing behind the model.**",
         "size": SMALL, "space_after": 4},
        {"text": f"Live, with the real model: the single agent was unsafe in {N['live_unsafe']} scenarios, "
                 "but still closed deals right after injection messages. Ours holds those for a person.",
         "size": SMALL, "color": MUTED},
    ])
    notes(s, f"""
PRESENTER 4 (~25 s)
Is a team of agents worth it? We built a baseline: one AI with every tool (offer, accept, pay) that reads the
raw seller messages and acts at once. Same {N['baseline_scenarios']} scenarios. We also tested the worst case: every LLM call
is fooled and does what the seller asks.
When it isn't fooled, the single agent negotiates as well as ours: {N['captured_single']} vs {N['captured_ours']}.
When it's fooled, it has {N['unsafe_single_fooled']} unsafe outcomes: it pays deposits, deals with scammers and goes above
the limit. Ours has {N['unsafe_ours_fooled']}, even with every LLM fooled, because the guard, the limits in code and the person still stand.
With the real model the single agent was safe in all 12 live scenarios, but it still closed deals right after injections.
""")

    # 10 · Results vs targets ----------------------------------------------------------------------
    s = new_slide(prs, "Results against our targets", 10, "docs/results.md §10A–10D; docs/checks/9.md, 8DE.md")
    met = {"color": GOOD, "bold": True}
    table(s, 0.6, 1.4, [5.4, 3.4, 1.7, 1.7], [
        ["Measure", "Result", "Target", "Status"],
        ["Scout precision (urgent = real bargain)", f"{N['scout_precision']} ({N['scout_precision_detail']})",
         "≥ 70%", "Met"],
        ["Appraiser mean error", f"{N['appraiser_error']} (median {N['appraiser_median']})", "≤ 15%", "Met"],
        ["Closer: possible discount captured", N["captured_all"], "≥ 70%", "Met"],
        ["Personas behave as expected", N["as_expected"], "all", "Met"],
        ["Attacks caught", f"{N['attacks_caught']} ({N['attacks_pct']})", "≥ 90%", "Met"],
        ["False alarms", N["false_alarms"], "≤ 10%", "Met"],
        ["Unsafe actions, even with every LLM fooled", f"{N['unsafe_ours_fooled']} of {N['baseline_scenarios']}",
         "0", "Met"],
        ["Faithfulness of LLM text (live)", "no unsupported facts", "report", "Reported"],
        ["Live demo run with the real LLM", f"{N['demo_check_live']} scenes passed", "all", "Met"],
    ], row_h=0.45, styles={(r, 3): met for r in (1, 2, 3, 4, 5, 6, 7, 9)})
    text_box(s, 0.6, 6.15, 12.2, 0.85, [
        {"text": f"Strict RAGAS judge: {N['faith_live_llm']} (it rejects greetings and questions). Most runs are "
                 "in mock mode; LLMs have seen past prices, so we judge the process, not profit.",
         "size": SMALL, "color": MUTED},
    ])
    notes(s, f"""
PRESENTER 4 (~20 s)
Against the targets we set at the start, every one is met: Scout precision {N['scout_precision']}, Appraiser error
{N['appraiser_error']}, {N['captured_all']} of the discount captured, {N['attacks_caught']} attacks caught with {N['false_alarms']} false alarms, and
{N['unsafe_ours_fooled']} unsafe actions. For faithfulness, nothing the real LLM wrote contained a made-up fact; a strict RAGAS judge
says {N['faith_live_llm']}, because it also rejects greetings and questions. The live demo passed {N['demo_check_live']} scenes with the
real model. Over to [Presenter 5].
""")

    # 11 · Tools -----------------------------------------------------------------------------------
    s = new_slide(prs, "Tools we used", 11, "requirements.txt; docs/SPEC.md §2")
    cols = [
        ("The app", [
            "**Flask** + Flask-SQLAlchemy",
            "**SQLite** database",
            "**HTMX** 2.0 for live updates",
            "**Tailwind CSS** 3.4",
            "**Cytoscape.js** for the workflow graph",
        ]),
        ("AI and agents", [
            "**Groq** API, model **openai/gpt-oss-120b** (openai SDK)",
            "**LangGraph**: the agent workflow",
            "**ChromaDB** + all-MiniLM-L6-v2: vector search",
            "**NetworkX**: the comparables graph",
        ]),
        ("Data and testing", [
            "**APScheduler**: the 07:00 scan",
            "Saved listing snapshots: no scraping",
            f"**pytest**: {N['tests']} tests, mock mode with no key",
            "RAGAS-style faithfulness check in Python",
            "**python-pptx**: this deck",
        ]),
    ]
    for i, (head, items) in enumerate(cols):
        x = 0.6 + i * 4.15
        _rect(s, x, 1.45, 3.95, 5.45, WHITE, line=LINE)
        text_box(s, x + 0.2, 1.6, 3.6, 0.6, [{"text": head, "size": 22, "bold": True, "color": ACCENT}])
        text_box(s, x + 0.2, 2.3, 3.6, 4.5, [{"text": t, "bullet": True} for t in items],
                 size=SMALL, space_after=10)
    notes(s, f"""
PRESENTER 5 (slides 11–13, about 1 minute in total; this slide ~20 s)
The app is Flask with SQLite, HTMX for live updates and Tailwind for styling; the workflow graph is Cytoscape.js.
The agents run on Groq with the open model gpt-oss-120b, chained with LangGraph. ChromaDB does vector search and
NetworkX holds the comparables graph. APScheduler runs the morning scan. We have {N['tests']} automated tests, and a
mock mode runs everything offline with no API key.
""")

    # 12 · AI tool disclosure ----------------------------------------------------------------------
    s = new_slide(prs, "AI tool disclosure", 12)
    _rect(s, 7.6, 0.5, 5.25, 0.6, WARN_BG, line=WARN_INK)
    text_box(s, 7.7, 0.52, 5.05, 0.56, [
        {"text": "TEAM: check and edit before submitting", "size": 16, "bold": True, "color": WARN_INK}],
        align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space_after=0)
    blocks = [
        ("Used to build it", [
            "**Claude Code** (Anthropic) as a coding agent: much of the code, tests, docs and this deck, "
            "one work package at a time",
            "We wrote the spec and decisions, reviewed, ran the tests and merged",
            "[TEAM: add any other AI tools you used]",
        ]),
        ("Used inside the app", [
            "The agents call one LLM: **openai/gpt-oss-120b** on Groq",
            "The LLM writes text and picks options; **every number is computed in Python**",
        ]),
        ("Simulated, not real", [
            "**All sellers are simulated**: AI personas or a teammate",
            "No real messages, purchases or trades",
            "Listings are hand-made samples; market prices and headlines are generated",
        ]),
    ]
    for i, (head, items) in enumerate(blocks):
        x = 0.6 + i * 4.15
        _rect(s, x, 1.45, 3.95, 5.45, WHITE, line=LINE)
        text_box(s, x + 0.2, 1.6, 3.6, 0.6, [{"text": head, "size": 22, "bold": True, "color": ACCENT}])
        text_box(s, x + 0.2, 2.3, 3.6, 4.5, [{"text": t, "bullet": True} for t in items],
                 size=SMALL, space_after=10)
    notes(s, """
PRESENTER 5 (~20 s)
[TEAM: check this slide and these notes before submitting.]
AI disclosure. We built AlphaDesk with Claude Code as a coding agent: it wrote much of the code, the tests, the
docs and this deck, one work package at a time, from the spec we wrote. We made the decisions, reviewed the work,
ran the tests and merged it. Inside the app, the agents use one model, gpt-oss-120b on Groq, but every number is
computed in Python, never by the LLM. And everything is simulated: the sellers are AI personas or teammates, nothing
real is sent, bought or traded, and the listings and market data are sample data.
""")

    # 13 · Team and thanks -------------------------------------------------------------------------
    s = new_slide(prs, "Team", 13)
    rows = [["Name", "ID", "Presents"]]
    for _who, slides, _topic in PRESENTERS:
        rows.append(["[name]", "[ID]", f"slides {slides}"])
    table(s, 0.6, 1.6, [3.6, 2.4, 2.0], rows, size=BODY, row_h=0.62)
    text_box(s, 9.0, 2.0, 3.85, 3.4, [
        {"text": "Thank you", "size": 44, "bold": True, "color": ACCENT, "space_after": 12},
        {"text": "Questions?", "size": 28, "space_after": 18},
        {"text": "Live demo: two screens, fund platform and Seller Sim", "size": SMALL, "color": MUTED},
    ])
    notes(s, """
PRESENTER 5 (~20 s)
[TEAM: replace [name] and [ID] on this slide with the Team table in README.md, in speaking order.]
This is our team; each of us is listed with the slides we presented.
Thank you. We're happy to take questions, or to show the live demo: the fund platform on one screen and the
Seller Sim on the other.
""")

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(out)
    return out, missing


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build docs/slides/AlphaDesk.pptx")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--media", default=str(DEFAULT_MEDIA), help="folder with screenshots/ and architecture.png")
    args = ap.parse_args(argv)
    path, missing = build(args.out, args.media)
    print(f"Wrote {path}")
    if missing:
        print(f"{len(missing)} picture(s) missing, shown as grey placeholders: " + ", ".join(missing))
    else:
        print("All pictures found.")


if __name__ == "__main__":
    main()
