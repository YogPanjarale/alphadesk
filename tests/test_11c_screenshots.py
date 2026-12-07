"""WP 11C: screenshots for the slides and the architecture diagram. Done when: in the shared folder.

Checks the files the slides use are there and are real PNGs, that docs/media/README.md lists every one, that the
diagram exists as SVG, PNG and Mermaid, and that scripts/screenshots.py (not part of the app) imports and builds a
sensible browser command without starting anything. Taking the screenshots needs Chrome and ~4 minutes, so it is
not run here: `python scripts/screenshots.py`."""
import importlib.util
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "docs" / "media"
AGENTS = ["Scout", "Appraiser", "Portfolio manager", "Closer", "Reader", "Risk agent", "Market watcher",
          "Market analyst"]


@pytest.fixture(scope="module")
def shots():
    spec = importlib.util.spec_from_file_location("screenshots", ROOT / "scripts" / "screenshots.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # defines things only: nothing runs on import
    return mod


def png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a PNG"
    return struct.unpack(">II", head[16:24])


def test_scene_names_are_unique_and_cover_the_required_set(shots):
    names = [s.file for s in shots.SCENES]
    assert len(names) == len(set(names))
    assert set(shots.REQUIRED) <= set(names)
    assert shots.REQUIRED == [f"{i:02d}-{n}" for i, n in enumerate(
        ["dashboard.png", "settings.png", "brief.png", "lead.png", "inbox-thread.png", "seller-sim.png",
         "attack-caught.png", "rulebook.png", "approvals.png", "deals.png", "markets.png", "workflow.png"], 1)]


def test_every_required_screenshot_is_a_real_png(shots):
    for name in shots.REQUIRED:
        path = MEDIA / "screenshots" / name
        assert path.is_file(), f"missing {name}: run python scripts/screenshots.py"
        width, height = png_size(path)
        scene = next(s for s in shots.SCENES if s.file == name)
        assert width == scene.width * shots.SCALE and height == scene.height * shots.SCALE, name
        assert path.stat().st_size > 20_000, f"{name} looks blank"


def test_the_readme_lists_every_scene(shots):
    readme = (MEDIA / "README.md").read_text(encoding="utf-8")
    for scene in shots.SCENES:
        assert f"screenshots/{scene.file}" in readme, scene.file
    assert "python scripts/screenshots.py" in readme and "build_deck.py" in readme


def test_the_architecture_diagram_is_there_in_three_forms():
    root = ET.parse(MEDIA / "architecture.svg").getroot()
    text = " ".join(t.text or "" for t in root.iter() if t.tag.endswith("text"))
    for agent in AGENTS:
        assert agent in text, agent
    assert png_size(MEDIA / "architecture.png") == (3200, 1800)  # 1600 x 900 at 2x
    mermaid = (MEDIA / "architecture.md").read_text(encoding="utf-8")
    assert "```mermaid" in mermaid and "flowchart" in mermaid
    for agent in AGENTS:
        assert agent in mermaid, agent


def test_browser_command_is_headless_and_writes_where_asked(shots, tmp_path):
    out = tmp_path / "x.png"
    cmd = shots.chrome_command("chrome", "http://127.0.0.1:5113/", out, 900, 5000, tmp_path / "p", 1920)
    assert cmd[0] == "chrome" and cmd[-1] == "http://127.0.0.1:5113/"
    assert "--headless=new" in cmd and f"--screenshot={out}" in cmd and "--window-size=1920,900" in cmd


def test_the_script_never_touches_your_database(shots, tmp_path):
    server = shots.Server(5999, tmp_path)
    assert server.db_file.parent == tmp_path  # a temporary database, not instance/alphadesk.db
    assert server.base == "http://127.0.0.1:5999"
