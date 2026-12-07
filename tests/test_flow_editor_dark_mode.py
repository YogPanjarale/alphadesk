"""The Workflow node editor (static/flow_canvas.js) and dark mode (static/theme.js + static/theme.css).

The browser side is checked by hand (see docs/TEAM_NOTES.md); these tests check what the pages load and that
every colour class the templates use has a dark value, so a new template can't be unreadable in dark mode.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from alphadesk import create_app, workflow_graph as wg
from alphadesk.models import db

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "alphadesk" / "static"
TEMPLATES = ROOT / "alphadesk" / "templates"
HUES = ("red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose")


@pytest.fixture
def client():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app.test_client()


# ---------- dark mode ----------

def test_every_layout_loads_the_theme_first_and_has_the_switch(client):
    for path in ("/", "/workflow", "/settings", "/seller/"):
        page = client.get(path).get_data(as_text=True)
        theme, tailwind = page.index("theme.js"), page.index("vendor/tailwindcss")
        assert theme < tailwind, f"{path}: theme.js must run before anything paints"
        assert 'darkMode: "class"' in page and "theme.css" in page
        for choice in ("light", "dark", "system"):
            assert f'data-theme-choice="{choice}"' in page, path


def test_theme_files_are_served(client):
    for name in ("theme.js", "theme.css", "flow_canvas.js", "flow_canvas.css"):
        resp = client.get(f"/static/{name}")
        assert resp.status_code == 200, name
        resp.close()
    js = (STATIC / "theme.js").read_text(encoding="utf-8")
    assert "alphadesk-theme" in js and "prefers-color-scheme: dark" in js and "alphadesk:theme" in js


def _colour_classes():
    """Every colour utility class used by a template or one of our scripts, with its hover: prefix if any."""
    pattern = re.compile(r"(?<![\w-])((?:hover:)?(?:bg|text|border|divide)-(?:white|slate-\d+|(?:%s)-\d+)(?:/\d+)?)(?![\w-])"
                         % HUES)
    found = {}
    files = list(TEMPLATES.rglob("*.html")) + [p for p in STATIC.glob("*.js")]
    for f in files:
        for cls in pattern.findall(f.read_text(encoding="utf-8")):
            found.setdefault(cls, f.relative_to(ROOT).as_posix())
    return found


def _needs_dark_rule(cls: str) -> bool:
    """Light-only colours that would be unreadable on a dark page. Saturated fills (bg-emerald-600) and white
    text are fine in both themes."""
    base = cls.split(":")[-1].split("/")[0]
    kind, _, rest = base.partition("-")
    if rest == "white":
        return kind == "bg"
    hue, shade = rest.rsplit("-", 1)
    shade = int(shade)
    if hue == "slate":
        if kind == "text":
            return shade >= 300
        if kind == "bg":
            return shade <= 300 or shade >= 600
        return True
    if kind == "bg":
        return shade <= 300
    if kind == "text":
        return shade >= 500
    return shade <= 300  # border / divide


def test_every_light_colour_class_has_a_dark_value():
    css = (STATIC / "theme.css").read_text(encoding="utf-8")
    missing = []
    for cls, where in sorted(_colour_classes().items()):
        if not _needs_dark_rule(cls):
            continue
        escaped = "." + cls.replace(":", r"\:").replace("/", r"\/")
        if escaped not in css:
            missing.append(f"{cls} (first used in {where})")
    assert not missing, "add a dark value to alphadesk/static/theme.css for: " + ", ".join(missing)


def test_dark_rules_beat_tailwind_and_borders_follow_the_theme():
    css = (STATIC / "theme.css").read_text(encoding="utf-8")
    # html.dark .x (0,2,1) beats Tailwind's .x (0,1,0) and .hover\:x:hover (0,2,0)
    rules = [line for line in css.splitlines() if line.strip().startswith(".") and "{" in line]
    assert not [r for r in rules if not r.startswith(".theme-switch")], "every colour rule is scoped to html.dark"
    assert "--ad-line" in css
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert 'borderColor: {DEFAULT: "var(--ad-line)"}' in base


# ---------- the node editor ----------

def test_workflow_page_mounts_the_node_editor_on_a_headless_model(client):
    page = client.get("/workflow").get_data(as_text=True)
    assert "flow_canvas.js" in page and "flow_canvas.css" in page and "AlphadeskFlow.mount" in page
    assert "headless: true" in page and 'layout: {name: "preset"}' in page  # without preset every node sits at 0,0
    assert "workflow_live.js" in page and "AlphadeskLive.attach" in page    # the live view drives the same model
    assert 'id="workflow-stage"' in page and "max-w-none" in page             # full-width canvas


def test_every_node_has_an_icon(client):
    assert set(wg.ICONS) == set(wg.NODE_BY_ID), "one icon per node in workflow_graph.ICONS"
    assert set(wg.KIND_ICONS) == set(wg.KINDS)
    nodes = [n["data"] for n in client.get("/workflow/graph.json").get_json()["elements"]["nodes"]
             if n["data"].get("kind") != "lane"]
    assert nodes and all(n.get("icon") for n in nodes)


def test_live_script_leaves_a_headless_model_to_the_editor():
    js = (STATIC / "workflow_live.js").read_text(encoding="utf-8")
    assert "if (!cy.headless()) setInterval" in js       # no dash animation on a model nobody draws
    assert "alphadesk:theme" in js and "COMPACT_DARK" in js  # the dashboard graph follows the theme


def test_editor_listens_to_every_model_change():
    js = (STATIC / "flow_canvas.js").read_text(encoding="utf-8")
    for event in ('"add"', '"remove"', '"data"', '"class"', '"position"'):
        assert f"cy.on({event}" in js, event
    assert "window.AlphadeskFlow = {mount: mount}" in js


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed: syntax check skipped")
def test_scripts_parse():
    for name in ("flow_canvas.js", "theme.js", "workflow_live.js"):
        result = subprocess.run(["node", "--check", str(STATIC / name)], capture_output=True, text=True)
        assert result.returncode == 0, f"{name}: {result.stderr}"
