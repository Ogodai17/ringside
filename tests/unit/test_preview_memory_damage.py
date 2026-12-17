"""
What the preview pages do when something is wrong with what they rely on.

data/preview_pages.json ("the memory") holds the address of every preview
page ever published and a copy of every finished card. When it is damaged
(a hand edit, say) the daily run must not guess: a guessed address can send
the homepage or a Discord post to another card's page for good, and a
memory written over loses addresses that exist nowhere else.

Everything runs in-process on a made-up data folder, the way
tests/unit/test_preview_addresses.py does.
"""
import json
import re
from datetime import date

import pytest

import build_pages
import discord_feed as feed
import generate_previews as gp

ESPN = "https://www.espn.com/mma/fightcenter/_/id/{}/league/ufc"
WIN = {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True}


def fight(a, b, key, **extra):
    return {"label": "Middleweight", "discipline": "mma", "odds": [1.8, 2.0], "result": None, "key": key,
            "fighter_a": {"name": a, "record": "20-3-0", "country": "USA"},
            "fighter_b": {"name": b, "record": "15-4-0", "country": "Brazil"}, **extra}


def ufc(num, subtitle, day, *fights, **extra):
    return {"name": "UFC Fight Night", "subtitle": subtitle, "date": day, "venue": "UFC APEX, Las Vegas",
            "status": "upcoming", "promotion": "UFC", "url": ESPN.format(num), "fights": list(fights), **extra}


def finished(ev):
    return {**ev, "status": "completed", "fights": [{**f, "result": dict(WIN)} for f in ev["fights"]]}


@pytest.fixture
def site(tmp_path, monkeypatch):
    """site(ufc_events, today=…) — build the homepage list, then the
    previews, the way the daily job does. Returns the homepage list."""
    monkeypatch.setattr(build_pages, "ROOT", tmp_path)
    monkeypatch.setattr(feed, "ROOT", tmp_path)

    def go(events, today=date(2026, 12, 17)):
        monkeypatch.setattr(gp, "_today", lambda: today)
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / "events.json").write_text(json.dumps({"events": []}), encoding="utf-8")
        (tmp_path / "data" / "ufc_events.json").write_text(
            json.dumps({"promotion": "UFC", "events": list(events)}), encoding="utf-8")
        homepage = build_pages.static_fights_html()
        monkeypatch.setattr("sys.argv", ["generate_previews.py", "--data", str(tmp_path / "data" / "events.json"),
                                         str(tmp_path / "data" / "ufc_events.json"), "--out", str(tmp_path / "previews")])
        gp.main()
        return homepage
    go.root = tmp_path
    go.memory = tmp_path / "data" / gp.PAGES_FILE
    go.page = lambda name: (tmp_path / "previews" / name).read_text(encoding="utf-8")
    return go


def pages(root):
    return sorted(p.relative_to(root / "previews").as_posix() for p in (root / "previews").rglob("*.html"))


def preview_links(html):
    return re.findall(r'href="previews/([^"]+)"', html)


def test_a_card_listed_twice_gets_no_homepage_link_to_a_page_that_is_never_written(site):
    """Two listings under the same source: the previews show the first one
    only, so the homepage must not link the second one's main event."""
    first = ufc(111, "One vs Two", "2026-12-20", fight("Tim One", "Sam Two", "k1"))
    second = ufc(111, "Two vs Six", "2026-12-20", fight("Tim Two", "Sam Six", "k2"))
    homepage = site([first, second])
    links = preview_links(homepage)
    assert links and all(link in pages(site.root) + ["index.html"] for link in links), links
    assert "fights/tim-two-vs-sam-six-prediction.html" not in links
