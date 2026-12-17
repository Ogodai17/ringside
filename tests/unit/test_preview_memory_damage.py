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


MAIN = fight("John Smith", "Bob Jones", "kmain")
CARD = ufc(111, "Smith vs Jones", "2026-12-20", MAIN, fight("Al Bee", "Cy Dee", "kco"))
RENAMED = ufc(111, "Smith vs Brown", "2026-12-20", fight("John Smith", "Bob Brown", "knew"), MAIN,
              fight("Al Bee", "Cy Dee", "kco"))
CARD_PAGE = "ufc-fight-night-smith-vs-jones.html"


def damage(site, change):
    """Change the memory file the way a hand edit might, and return what
    it then says."""
    data = json.loads(site.memory.read_text(encoding="utf-8"))
    change(data)
    text = json.dumps(data, indent=1)
    site.memory.write_text(text, encoding="utf-8")
    return text


@pytest.mark.parametrize("change", [
    pytest.param(lambda d: d["events"]["espn:111"].update(page="UFC-fight-night-smith-vs-jones.html"), id="bad page"),
    pytest.param(lambda d: d["events"].update({"espn:111": CARD_PAGE}), id="entry not an object"),
    pytest.param(lambda d: d["events"]["espn:111"].pop("page"), id="page gone"),
    pytest.param(lambda d: d["fights"]["kmain"].update(page=7), id="matchup page not text"),
    pytest.param(lambda d: d["fights"]["kmain"].update(event=["espn:111"]), id="matchup card not text"),
])
def test_one_damaged_entry_makes_the_whole_memory_unreadable_and_it_is_not_written_over(site, capsys, change):
    """Dropping just the damaged entry would give the card a new address
    from its title and save that for good: the one it was published under
    would be lost."""
    site([CARD])
    damaged = damage(site, change)
    capsys.readouterr()
    site([RENAMED])
    out = capsys.readouterr().out
    assert "Preview page memory unreadable" in out
    assert site.memory.read_text(encoding="utf-8") == damaged
    assert "ufc-fight-night-smith-vs-brown.html" not in pages(site.root)


def test_the_warning_names_the_damaged_entry(tmp_path, capsys):
    path = tmp_path / gp.PAGES_FILE
    path.write_text(json.dumps({"events": {"espn:111": {"page": "Bad Name.html"}}, "fights": {}}), encoding="utf-8")
    assert gp.load_pages(path).get("unreadable")
    assert "espn:111" in capsys.readouterr().out


GONE = ufc(999, "Gone vs Away", "2026-11-01", fight("Old One", "Old Two", "kold"))


@pytest.mark.parametrize("last", [
    pytest.param({"fights": [1]}, id="a bout that is a number"),
    pytest.param({"fights": [{"key": "z"}]}, id="a bout with no fighters"),
    pytest.param({"fights": [{"key": "z", "fighter_a": {"name": "A"}, "fighter_b": "B"}]}, id="a fighter that is text"),
    pytest.param({"fights": [{"key": "z", "fighter_a": {"name": "A"}, "fighter_b": {"name": None}}]}, id="no name"),
    pytest.param({"fights": "none"}, id="bouts not a list"),
    pytest.param(["fights"], id="not an object"),
    pytest.param({"name": 5, "fights": []}, id="card name a number"),
])
def test_a_damaged_copy_of_a_finished_card_counts_as_unreadable_and_never_stops_the_run(site, capsys, last):
    """The copy is only read when the card has left the data. Before, a bad
    one crashed the previews step, and with it the daily save of the data,
    the database sync and Discord, on every run."""
    site([finished(GONE)], today=date(2026, 11, 2))
    site([CARD], today=date(2026, 12, 17))               # the card has left the data
    damaged = damage(site, lambda d: d["events"]["espn:999"].update(last=last))
    capsys.readouterr()
    site([CARD], today=date(2026, 12, 18))               # no crash
    assert "Preview page memory unreadable" in capsys.readouterr().out
    assert site.memory.read_text(encoding="utf-8") == damaged


def test_a_finished_card_whose_page_cannot_be_built_is_left_as_it_is(site, capsys, monkeypatch):
    """A second guard: whatever goes wrong building the page of a card that
    has left the data, the run carries on (the daily save comes after it)
    and that page stays exactly as it is."""
    site([finished(GONE)], today=date(2026, 11, 2))
    gone_page = "ufc-fight-night-gone-vs-away.html"
    before = site.page(gone_page)
    real = gp.build_preview_html

    def broken(event, *a, **k):
        if event.get("subtitle") == "Gone vs Away":
            raise KeyError("fighter_a")
        return real(event, *a, **k)
    monkeypatch.setattr(gp, "build_preview_html", broken)
    capsys.readouterr()
    site([CARD], today=date(2026, 12, 17))
    out = capsys.readouterr().out
    assert "Preview page not rebuilt" in out and "Gone vs Away" in out
    assert site.page(gone_page) == before
    assert json.loads(site.memory.read_text(encoding="utf-8"))["events"]["espn:999"]["last"]["fights"]
    sitemap = (site.root / "sitemap.xml").read_text(encoding="utf-8")
    assert f"previews/{gone_page}<" in sitemap


def test_while_the_memory_is_unreadable_a_rematch_is_never_linked_to_the_old_cards_page(site, capsys):
    """C1 finishes and leaves the data; its rematch C2 has the same title
    and gets the address with its date. With the memory damaged, the title
    address would be C1's finished page: the homepage and Discord must link
    the list of all previews instead, and no page is written or changed."""
    c1 = ufc(111, "Smith vs Jones", "2026-11-20", MAIN)
    c2 = ufc(333, "Smith vs Jones", "2027-02-14", fight("John Smith", "Bob Jones", "krematch"))
    site([finished(c1)], today=date(2026, 11, 21))
    site([c2], today=date(2026, 12, 17))                 # C1 has left the data
    assert "ufc-fight-night-smith-vs-jones-2027-02-14.html" in pages(site.root)
    site.memory.write_text(site.memory.read_text(encoding="utf-8") + "x", encoding="utf-8")
    before = {p: site.page(p) for p in pages(site.root)}
    capsys.readouterr()

    homepage = site([c2], today=date(2026, 12, 18))
    assert "Preview page memory unreadable" in capsys.readouterr().out
    assert set(preview_links(homepage)) == {"index.html"}
    assert {p: site.page(p) for p in pages(site.root)} == before
    events = feed.load_events()
    cards = feed.cards_embed(events, gp.BASE)["description"]
    assert f"({gp.BASE}previews/index.html)" in cards and "smith-vs-jones" not in cards
    done = [finished(events[0])]
    assert f"({gp.BASE}previews/index.html)" in feed.results_embed(done, {}, gp.BASE)["description"]


def test_a_card_renamed_while_the_memory_is_unreadable_gets_no_second_page(site, capsys):
    """Before, the frozen run wrote a page under the new title, which after
    the restore was never updated again and stayed in the sitemap."""
    site([CARD])
    good = site.memory.read_text(encoding="utf-8")
    site.memory.write_text(good + "x", encoding="utf-8")
    before = pages(site.root)
    homepage = site([RENAMED])
    assert pages(site.root) == before
    assert set(preview_links(homepage)) == {"index.html"}
    site.memory.write_text(good, encoding="utf-8")       # restored
    homepage = site([RENAMED])
    assert "ufc-fight-night-smith-vs-brown.html" not in pages(site.root)
    assert f'href="previews/{CARD_PAGE}"' in homepage and "Smith vs Brown" in site.page(CARD_PAGE)


OTHER = ufc(444, "Other vs Card", "2027-03-01", fight("Zed One", "Zed Two", "kother"))


def test_a_card_that_finishes_and_leaves_while_the_memory_is_damaged_keeps_its_results_page(site, capsys):
    """A damaged memory is never written, so before, the copy of a card that
    finished meanwhile was never kept. If the card also left the data before
    the file was restored (two weeks after its date), the first run after
    the restore turned its page into one that sends visitors on, and the
    results were never shown. A run with the memory damaged now keeps the
    copies of finished cards in a file of their own, and the first run after
    the restore takes them over."""
    site([CARD, OTHER], today=date(2026, 12, 15))
    good = site.memory.read_text(encoding="utf-8")
    site.memory.write_text(good + "x", encoding="utf-8")              # damaged on 17 December
    site([CARD, OTHER], today=date(2026, 12, 17))
    held = site.root / "data" / gp.HELD_FILE
    assert not held.exists()                                           # nothing finished yet
    site([finished(CARD), OTHER], today=date(2026, 12, 21))           # the card is over
    assert held.exists()
    site([OTHER], today=date(2027, 1, 5))                              # and has left the data
    assert held.exists()
    assert site.memory.read_text(encoding="utf-8") == good + "x"
    assert "Upcoming" in site.page(CARD_PAGE)                          # nothing written meanwhile

    site.memory.write_text(good, encoding="utf-8")                     # restored on 6 January
    capsys.readouterr()
    site([OTHER], today=date(2027, 1, 6))
    page = site.page(CARD_PAGE)
    assert 'http-equiv="refresh"' not in page
    assert "wins via KO/TKO (Round 2)" in site.page("fights/john-smith-vs-bob-jones-prediction.html")
    assert json.loads(site.memory.read_text(encoding="utf-8"))["events"]["espn:111"]["last"]["fights"]
    assert not held.exists()                                           # taken over, so it goes
    sitemap = (site.root / "sitemap.xml").read_text(encoding="utf-8")
    assert f"previews/{CARD_PAGE}<" in sitemap
    site([OTHER], today=date(2027, 1, 7))                              # and stays so
    assert 'http-equiv="refresh"' not in site.page(CARD_PAGE)


def test_a_normal_run_keeps_no_separate_copies(site):
    site([finished(CARD), OTHER], today=date(2026, 12, 21))
    assert not (site.root / "data" / gp.HELD_FILE).exists()


def test_a_damaged_file_of_copies_is_set_aside_with_a_warning(site, capsys):
    site([CARD, OTHER], today=date(2026, 12, 15))
    held = site.root / "data" / gp.HELD_FILE
    held.write_text("{oops", encoding="utf-8")
    capsys.readouterr()
    site([CARD, OTHER], today=date(2026, 12, 16))
    out = capsys.readouterr().out
    assert gp.HELD_FILE in out and "::warning" in out
    assert not held.exists()


def test_the_run_tells_the_workflow_that_the_memory_is_damaged(site, monkeypatch, tmp_path):
    """So the last step of the daily run can turn it red (GitHub emails the
    owner); a yellow note alone is easy to miss for two weeks."""
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    site([CARD])
    assert not out.exists() or "memory-unreadable" not in out.read_text(encoding="utf-8")
    site.memory.write_text("{", encoding="utf-8")
    site([CARD])
    assert f"result={gp.MEMORY_DAMAGED}\n" in out.read_text(encoding="utf-8")
