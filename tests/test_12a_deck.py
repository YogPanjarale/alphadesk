"""WP 12A: the slide deck builder (docs/slides/build_deck.py).

Skipped when python-pptx isn't installed (it's a tool for the slides, not an app dependency).
"""
import importlib.util
import sys
from pathlib import Path

import pytest

pptx = pytest.importorskip("pptx")

BUILDER = Path(__file__).resolve().parent.parent / "docs" / "slides" / "build_deck.py"
EXPECTED_SLIDES = 13


def _load_builder():
    spec = importlib.util.spec_from_file_location("alphadesk_build_deck", BUILDER)
    mod = importlib.util.module_from_spec(spec)
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in docs/slides
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    return mod


def _slide_texts(path):
    """One string per slide: every text frame and table cell on it."""
    texts = []
    for slide in pptx.Presentation(str(path)).slides:
        parts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if shape.has_table:
                for row in shape.table.rows:
                    parts.extend(cell.text for cell in row.cells)
        texts.append("\n".join(parts).replace(" ", " "))
    return texts


@pytest.fixture(scope="module")
def builder():
    return _load_builder()


def test_deck_builds_with_placeholders_when_screenshots_are_missing(builder, tmp_path):
    out, missing = builder.build(tmp_path / "deck.pptx", tmp_path / "no-media")
    assert out.is_file()
    texts = _slide_texts(out)
    assert len(texts) == EXPECTED_SLIDES

    everything = "\n".join(texts)
    assert "screenshot: 04-lead.png" in everything
    assert "diagram: architecture.png" in everything
    assert "screenshots/04-lead.png" in missing

    # Every slide has speaker notes.
    prs = pptx.Presentation(str(out))
    assert all(s.has_notes_slide and s.notes_slide.notes_text_frame.text.strip() for s in prs.slides)


def test_disclosure_and_team_slides(builder, tmp_path):
    out, _ = builder.build(tmp_path / "deck.pptx", tmp_path / "no-media")
    texts = _slide_texts(out)

    disclosure = [t for t in texts if "AI tool disclosure" in t]
    assert len(disclosure) == 1
    assert "TEAM: check and edit" in disclosure[0]
    assert "gpt-oss-120b" in disclosure[0]

    team = [t for t in texts if "[name]" in t]
    assert len(team) == 1
    assert team[0].count("[name]") == 5
    assert team[0].count("[ID]") == 5


def test_existing_screenshot_is_inserted_not_a_placeholder(builder, tmp_path):
    from PIL import Image

    media = tmp_path / "media"
    (media / "screenshots").mkdir(parents=True)
    Image.new("RGB", (160, 100), (200, 200, 200)).save(media / "screenshots" / "04-lead.png")

    out, missing = builder.build(tmp_path / "deck.pptx", media)
    everything = "\n".join(_slide_texts(out))
    assert "screenshot: 04-lead.png" not in everything
    assert "screenshot: 03-brief.png" in everything
    assert "screenshots/04-lead.png" not in missing

    pictures = [sh for s in pptx.Presentation(str(out)).slides for sh in s.shapes if sh.shape_type == 13]
    assert len(pictures) == 1


def test_numbers_on_the_slides_come_from_results_md(builder):
    """A few headline numbers must still be in docs/results.md (catches a stale copy)."""
    results = (BUILDER.parent.parent / "results.md").read_text(encoding="utf-8")
    n = builder.NUMBERS
    for key in ("captured_all", "appraiser_error", "unsafe_single_fooled", "msgs_to_scammers_off",
                "faith_live_llm", "pb_pnl", "pb_pnl_after", "pb_change", "faith_mock_statements"):
        assert n[key] in results, key


def test_crop_region_fits_the_box_and_stays_inside_the_picture(builder):
    crop = builder.crop_region
    # A wide focus grows downwards to the box's shape.
    assert crop(1440, 1100, (240, 0, 1360, 500), 2.0) == (240, 0, 1360, 560.0)
    # A tall focus grows sideways about its centre, kept inside the picture.
    x0, y0, x1, y1 = crop(1440, 1100, (0, 0, 400, 400), 2.0)
    assert (x0, x1, y0, y1) == (0, 800, 0, 400)
    # Near the bottom it grows upwards instead.
    assert crop(1440, 1100, (0, 900, 1440, 1100), 1440 / 300)[1:] == (800, 1440, 1100)
    # A focus that doesn't fit the picture means the whole picture.
    assert crop(160, 100, (240, 20, 1360, 520), 1.6) == (0, 0, 160, 100)
