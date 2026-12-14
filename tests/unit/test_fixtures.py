"""
The fixtures themselves: that the trimmed onefc.com pages are what
tests/_fixtures/README.md says they are, and that the hand-checked tables in
truth_one.py / truth_ufc.py agree with the saved pages.

The bout reader below is test code only. It reads the page's own bout
blocks (<div class="event-matchup">), which is what the tables were made
from — scraper/scrape.py is not involved.
"""
import json
import re
import socket

import pytest
from bs4 import BeautifulSoup, Comment

import truth_one
import truth_ufc
from saved import FIXTURES, ROOT, load_espn, load_one_html

ONE_PAGES = list(truth_one.BOUTS)


def soup(slug):
    return BeautifulSoup(load_one_html(slug), "html.parser")


def method_of(sticker_text: str) -> str:
    low = sticker_text.lower()
    if "knockout" in low or "tko" in low:
        return "KO/TKO"
    if "submission" in low:
        return "Submission"
    if "decision" in low:
        return "Decision"
    raise AssertionError(f"unknown result text {sticker_text!r}")


def bouts_on_page(slug):
    out = []
    for block in soup(slug).select("div.event-matchup"):
        faces = [block.select_one("a.face.face1"), block.select_one("a.face.face2")]
        slugs = [f["href"].rstrip("/").split("/")[-1] for f in faces]
        names = [block.select_one(f".stats a[href='{f['href']}']").get_text(" ", strip=True) for f in faces]
        result = None
        for side, face in zip("ab", faces):
            sticker = face.select_one(".sticker")
            text = sticker.get_text(" ", strip=True)
            if "is-win" in sticker["class"]:
                assert result is None, "two winners"
                result = (side, method_of(text), int(re.search(r"\(R(\d)\)", text).group(1)))
            elif "is-no-contest" in sticker["class"]:
                result = truth_one.NC
            else:
                assert sticker["class"] == ["sticker"] and text == ""
        out.append((block.select_one(".title").get_text(" ", strip=True), names[0], slugs[0], names[1], slugs[1], result))
    return out


@pytest.mark.parametrize("slug", ONE_PAGES)
def test_truth_table_matches_the_page(slug):
    assert bouts_on_page(slug) == truth_one.BOUTS[slug]


@pytest.mark.parametrize("slug", ONE_PAGES)
def test_page_states_its_start_time(slug):
    events = []
    for tag in soup(slug).find_all("script", type="application/ld+json"):
        doc = json.loads(tag.string)
        if doc.get("@type") == "Event":
            events.append(doc)
    assert len(events) == 1
    assert events[0]["startDate"] == truth_one.EVENTS[slug]["start"]
    assert events[0]["startDate"][:10] == truth_one.EVENTS[slug]["date"]


@pytest.mark.parametrize("slug", ONE_PAGES)
def test_page_was_trimmed_as_documented(slug):
    page = soup(slug)
    scripts = page.find_all("script")
    assert scripts and all(s.get("type") == "application/ld+json" for s in scripts)
    for name in ("style", "svg", "noscript"):
        assert page.find_all(name) == [], name
    assert page.find_all(string=lambda s: isinstance(s, Comment)) == []


@pytest.mark.parametrize("slug", ONE_PAGES)
def test_templates_were_kept(slug):
    """html.parser reads into <template>, so what's inside is part of what a
    parser sees on the live page: the menu's upcoming-events strip (other
    events' artwork and links) and, in finished bout blocks, Instagram embeds."""
    page = soup(slug)
    strip = page.find_all("template", id="events-upcoming")
    assert len(strip) == 1
    assert [a["href"] for a in strip[0].find_all("a")] == [
        "https://www.onefc.com/events/one-friday-fights-183/", "https://www.onefc.com/events/onefightnight50/"]
    assert len(strip[0].find_all("img")) == 2
    embeds = [t for t in page.find_all("template") if t.get("id") != "events-upcoming"]
    assert len(embeds) == EMBEDS[slug]
    for t in embeds:
        assert t["id"].startswith("matchup-") and t.find_parent("div", class_="event-matchup") is not None
        links = [a["href"] for a in t.find_all("a")]
        assert links and all(h.startswith("https://www.instagram.com/") for h in links)


# Instagram embeds (<template id="matchup-…">) per page: one in most finished bout blocks
EMBEDS = {"one-friday-fights-181": 11, "one-friday-fights-182": 12, "one-samurai-6": 6,
          "one-friday-fights-183": 0, "onefightnight50": 0}


def test_saved_pages_are_not_published_with_the_site():
    """pickafight.now is GitHub Pages built from the repo root by Jekyll, so
    every file in the repo is served unless Jekyll leaves it out — which it
    does for folders starting with an underscore. A copy of an onefc.com page
    (with its sign-up form) must never be served from our domain."""
    assert FIXTURES.name.startswith("_")
    # .nojekyll switches Jekyll off, and then underscore folders are published too
    assert not (ROOT / ".nojekyll").exists()
    # an "include:" line in a Jekyll config is the other way to publish them
    for cfg in ("_config.yml", "_config.yaml", "_config.toml"):
        assert not (ROOT / cfg).exists() or "_fixtures" not in (ROOT / cfg).read_text(encoding="utf-8")
    in_published_folders = [p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("*.htm*")
                            if not any(part.startswith(("_", ".")) for part in p.relative_to(ROOT).parts[:-1])]
    assert in_published_folders == []


def test_fixture_sizes_stay_small():
    """A guard against committing an untrimmed page by accident."""
    for path in FIXTURES.glob("one_*.html"):
        assert path.stat().st_size < 200_000, path.name


def test_no_contest_sticker_markup():
    """The exact markup bug A2 is about: mixed-case text, both fighters marked."""
    block = soup("one-friday-fights-181").select("div.event-matchup")[5]
    stickers = block.select("a.face .sticker")
    assert [s["class"] for s in stickers] == [["sticker", "is-no-contest"]] * 2
    assert [s.get_text(" ", strip=True) for s in stickers] == ["No Contest NC"] * 2
    assert [a.get_text("", strip=True) for a in block.select("a.face")] == ["No ContestNC"] * 2


# ── ESPN ────────────────────────────────────────────────────────────────────

def bouts_in_feed(key):
    out = []
    for comp in load_espn(key)["events"][0]["competitions"]:
        a, b = sorted(comp["competitors"], key=lambda c: c["order"])
        winner = "a" if a.get("winner") else "b" if b.get("winner") else None
        how = [d["type"]["text"][len("Unofficial Winner "):] for d in comp["details"]
               if d["type"]["text"].startswith("Unofficial Winner ")]
        out.append((comp["id"], comp["startDate"], comp["type"]["abbreviation"], comp["format"]["regulation"]["periods"],
                    a["athlete"]["displayName"], b["athlete"]["displayName"], winner,
                    comp["status"]["period"], int(comp["status"]["clock"]), how))
    return out


@pytest.mark.parametrize("key", list(truth_ufc.BOUTS))
def test_ufc_truth_table_matches_the_feed(key):
    assert bouts_in_feed(key) == truth_ufc.BOUTS[key]
    ev = load_espn(key)["events"][0]
    assert ev["id"] == truth_ufc.EVENTS[key]["id"]
    assert ev["status"]["type"]["completed"] is True


def test_espn_keeps_only_ten_detail_lines_per_bout():
    """So the line saying how a bout ended can be missing (401933604), and
    the list is newest-first only roughly — don't rely on position."""
    for key in truth_ufc.BOUTS:
        for comp in load_espn(key)["events"][0]["competitions"]:
            assert len(comp["details"]) == 10, comp["id"]
            assert set(comp["details"][0]) == {"id", "type"}


def test_scoreboard_for_a_day_without_a_card_has_no_events():
    assert load_espn("20261219")["events"] == []


def test_calendar_has_no_card_after_ufc_335():
    cal = load_espn("calendar")["leagues"][0]["calendar"]
    assert max(c["startDate"] for c in cal) == "2026-12-13T01:00Z"


# ── the safety net ──────────────────────────────────────────────────────────

def test_unit_tests_cannot_reach_the_network():
    with pytest.raises(RuntimeError, match="must not use the network"):
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    sock = socket.socket()
    try:
        with pytest.raises(RuntimeError, match="must not use the network"):
            sock.connect(("127.0.0.1", 9))
    finally:
        sock.close()
