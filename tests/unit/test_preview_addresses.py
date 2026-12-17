"""
Preview pages keep the address they were first published under.

A page's address used to come from the card's title (a matchup page's from
the two fighters' names) on every run. A renamed card — the opponent in the
headline changed, ONE added a subtitle — got a new address and the old one,
already shared on Discord and found by search engines, led to "page not
found". Two cards with the same title wrote the same page.

scraper/generate_previews.py now remembers every address in
data/preview_pages.json; the homepage list (scraper/build_pages.py) and the
Discord feed use the same addresses. Everything runs in-process on a made-up
data folder.
"""
import json
import re

import pytest

import build_pages
import discord_feed as feed
import generate_previews as gp
from saved import ROOT

ESPN = "https://www.espn.com/mma/fightcenter/_/id/{}/league/ufc"


def fight(a, b, key, **extra):
    return {"label": "Middleweight", "discipline": "mma", "odds": [1.8, 2.0], "result": None, "key": key,
            "fighter_a": {"name": a, "record": "20-3-0", "country": "USA"},
            "fighter_b": {"name": b, "record": "15-4-0", "country": "Brazil"}, **extra}


def ufc(num, subtitle, day, *fights, **extra):
    return {"name": "UFC Fight Night", "subtitle": subtitle, "date": day, "venue": "UFC APEX, Las Vegas",
            "status": "upcoming", "promotion": "UFC", "url": ESPN.format(num), "fights": list(fights), **extra}


MAIN = fight("Israel Adesanya", "Sharabutdin Magomedov", "fmain")
CO = fight("Jamahal Hill", "Khalil Rountree", "fco")
CARD = ufc(600062700, "Adesanya vs Magomedov", "2099-12-05", MAIN, CO, fight("Aa Bb", "Cc Dd", "fthird"))
RENAMED = ufc(600062700, "Adesanya vs Kopylov", "2099-12-05",
              fight("Israel Adesanya", "Roman Kopylov", "fnewmain"), CO,
              {**MAIN, "missing": {"since": "2099-12-01T10:00:00Z", "reads": 1}}, fight("Aa Bb", "Cc Dd", "fthird"))


@pytest.fixture
def site(tmp_path, monkeypatch):
    """site(ufc_events) — write the data folder and build the previews and
    the homepage list the way the daily job does. Returns the homepage list."""
    monkeypatch.setattr(build_pages, "ROOT", tmp_path)
    monkeypatch.setattr(feed, "ROOT", tmp_path)

    def go(events, one=()):
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / "events.json").write_text(json.dumps({"events": list(one)}), encoding="utf-8")
        (tmp_path / "data" / "ufc_events.json").write_text(
            json.dumps({"promotion": "UFC", "events": list(events)}), encoding="utf-8")
        homepage = build_pages.static_fights_html()          # the job builds the pages first…
        monkeypatch.setattr("sys.argv", ["generate_previews.py", "--data", str(tmp_path / "data" / "events.json"),
                                         str(tmp_path / "data" / "ufc_events.json"), "--out", str(tmp_path / "previews")])
        gp.main()                                            # …then the previews
        return homepage
    go.root = tmp_path
    return go


def pages(root):
    return sorted(p.relative_to(root / "previews").as_posix() for p in (root / "previews").rglob("*.html"))


def test_a_renamed_card_keeps_its_page_address(site):
    site([CARD])
    first = "ufc-fight-night-adesanya-vs-magomedov.html"
    assert first in pages(site.root)
    homepage = site([RENAMED])
    page = (site.root / "previews" / first).read_text(encoding="utf-8")
    assert "Adesanya vs Kopylov" in page and f'<link rel="canonical" href="{gp.BASE}previews/{first}">' in page
    assert "ufc-fight-night-adesanya-vs-kopylov.html" not in pages(site.root)
    assert f'href="previews/{first}"' in homepage
    # the next run, with the homepage built from the memory, agrees too
    assert f'href="previews/{first}"' in site([RENAMED])


def test_a_matchup_page_keeps_its_address_when_a_name_is_respelled(site):
    site([CARD])
    page = "fights/israel-adesanya-vs-sharabutdin-magomedov-prediction.html"
    assert page in pages(site.root)
    respelled = ufc(600062700, "Adesanya vs Magomedov", "2099-12-05",
                    {**MAIN, "fighter_b": {**MAIN["fighter_b"], "name": "Shara Magomedov"}}, CO)
    homepage = site([respelled])
    assert "fights/israel-adesanya-vs-shara-magomedov-prediction.html" not in pages(site.root)
    assert "Shara Magomedov" in (site.root / "previews" / page).read_text(encoding="utf-8")
    assert f'href="previews/{page}"' in site([respelled]) and f'href="previews/{page}"' in homepage


def test_two_cards_with_the_same_title_get_a_page_each(site):
    """Two "UFC Fight Night" cards without a headline yet: one page each, and
    the first keeps the plain address."""
    a = ufc(600070001, "", "2099-11-01", fight("Ee Ff", "Gg Hh", "fa1"))
    b = ufc(600070002, "", "2099-11-08", fight("Ii Jj", "Kk Ll", "fb1"))
    homepage = site([a, b])
    assert {"ufc-fight-night.html", "ufc-fight-night-2099-11-08.html"} <= set(pages(site.root))
    assert "Ee Ff" in (site.root / "previews" / "ufc-fight-night.html").read_text(encoding="utf-8")
    assert "Ii Jj" in (site.root / "previews" / "ufc-fight-night-2099-11-08.html").read_text(encoding="utf-8")
    links = re.findall(r'href="previews/(ufc-[^"/]+\.html)"', homepage)
    assert links == ["ufc-fight-night.html", "ufc-fight-night-2099-11-08.html"]


def test_discord_posts_link_to_the_address_the_card_was_published_under(site):
    site([CARD])
    site([RENAMED])
    events = feed.load_events()
    cards = feed.cards_embed(events, gp.BASE)["description"]
    assert f"({gp.BASE}previews/ufc-fight-night-adesanya-vs-magomedov.html)" in cards
    done = [{**events[0], "status": "completed",
             "fights": [{**f, "result": {"winner": "a", "method": "KO/TKO", "round": 1}} for f in events[0]["fights"]]}]
    results = feed.results_embed(done, {}, gp.BASE)["description"]
    assert f"({gp.BASE}previews/ufc-fight-night-adesanya-vs-magomedov.html)" in results


def test_the_memory_names_every_page_by_where_its_card_comes_from(site):
    site([CARD])
    memory = json.loads((site.root / "data" / gp.PAGES_FILE).read_text(encoding="utf-8"))
    assert memory["events"]["espn:600062700"]["page"] == "ufc-fight-night-adesanya-vs-magomedov.html"
    assert memory["fights"]["fmain"]["page"] == "fights/israel-adesanya-vs-sharabutdin-magomedov-prediction.html"
    assert memory["fights"]["fmain"]["event"] == "espn:600062700"
    text = (site.root / "data" / gp.PAGES_FILE).read_text(encoding="utf-8")
    site([CARD])
    assert (site.root / "data" / gp.PAGES_FILE).read_text(encoding="utf-8") == text   # nothing new: unchanged


def test_an_unreadable_memory_writes_no_page_links_the_list_and_warns(site, capsys):
    """No address is worked out from a title while the memory is damaged:
    it could be another card's page. The homepage links the list of all
    previews (which is written if it is not there at all)."""
    (site.root / "data").mkdir()
    (site.root / "data" / gp.PAGES_FILE).write_text("{not json", encoding="utf-8")
    homepage = site([CARD])
    assert "Preview page memory unreadable" in capsys.readouterr().out
    assert pages(site.root) == ["index.html"]
    assert set(re.findall(r'href="previews/([^"]+)"', homepage)) == {"index.html"}
    assert "previews/ufc-" not in (site.root / "sitemap.xml").read_text(encoding="utf-8")


def test_an_unreadable_memory_is_never_written_over_and_published_pages_stay(site, capsys):
    """A damaged memory file (a hand edit left a stray comma) holds the only
    record of every address and of every finished card's copy. The run must
    not write over it, nor touch a page, the list of previews or the sitemap
    that are already there; it says so on every run until the file is
    restored, and the next run after that carries on as if nothing happened."""
    site([CARD])
    first = "ufc-fight-night-adesanya-vs-magomedov.html"
    memory_file = site.root / "data" / gp.PAGES_FILE
    good = memory_file.read_text(encoding="utf-8")
    damaged = good.rstrip()[:-1] + ",}\n"
    memory_file.write_text(damaged, encoding="utf-8")
    before = {p: (site.root / "previews" / p).read_bytes() for p in pages(site.root)}
    index = (site.root / "previews" / "index.html").read_bytes()
    sitemap = (site.root / "sitemap.xml").read_bytes()
    capsys.readouterr()

    new_card = ufc(600062800, "Hill vs Ankalaev", "2099-12-12", fight("Jamahal Hill", "Magomed Ankalaev", "fnew"))
    for _ in range(2):                                   # it says so on every run, not only the first
        homepage = site([RENAMED, new_card])
        assert "Preview page memory unreadable" in capsys.readouterr().out
        assert memory_file.read_text(encoding="utf-8") == damaged
        for p, text in before.items():
            assert (site.root / "previews" / p).read_bytes() == text, p
        assert (site.root / "previews" / "index.html").read_bytes() == index
        assert (site.root / "sitemap.xml").read_bytes() == sitemap
        # no page is written, not even for a card with none yet; the
        # homepage links every card to the list of previews, which is there
        assert set(pages(site.root)) == set(before) | {"index.html"}
        assert set(re.findall(r'href="previews/([^"]+)"', homepage)) == {"index.html"}

    memory_file.write_text(good, encoding="utf-8")       # a person restores it from the last good commit
    homepage = site([RENAMED, new_card])
    assert "Preview page memory unreadable" not in capsys.readouterr().out
    assert "Adesanya vs Kopylov" in (site.root / "previews" / first).read_text(encoding="utf-8")
    assert json.loads(memory_file.read_text(encoding="utf-8"))["events"]["espn:600062700"]["page"] == first
    assert f'href="previews/{first}"' in site([RENAMED, new_card])
    assert "ufc-fight-night-hill-vs-ankalaev.html" in pages(site.root)     # the new card gets its page now


@pytest.mark.parametrize("part", ["events", "fights"])
def test_a_memory_whose_parts_are_damaged_counts_as_unreadable(tmp_path, capsys, part):
    path = tmp_path / gp.PAGES_FILE
    path.write_text(json.dumps({"events": {}, "fights": {}, part: ["damaged"]}), encoding="utf-8")
    assert gp.load_pages(path).get("unreadable")
    assert "Preview page memory unreadable" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["../index.html", "/etc/x.html", "fights/../../x.html", "index.html", "A B.html", "x.htm"])
def test_the_memory_can_never_send_a_page_outside_the_previews_folder(tmp_path, bad):
    path = tmp_path / gp.PAGES_FILE
    path.write_text(json.dumps({"events": {"espn:600062700": {"page": bad}}, "fights": {"fmain": {"page": bad}}}),
                    encoding="utf-8")
    plan = gp.plan_pages([CARD], gp.load_pages(path))
    assert plan["events"]["espn:600062700"] == "ufc-fight-night-adesanya-vs-magomedov.html"
    assert plan["fights"]["fmain"] == "fights/israel-adesanya-vs-sharabutdin-magomedov-prediction.html"


def test_with_no_memory_yet_every_page_keeps_the_address_it_has_today():
    """The first run of this code: no memory file. Every card and featured
    bout in today's data files gets exactly the address it already has."""
    events = []
    for name, promo in (("events.json", "ONE"), ("ufc_events.json", "UFC")):
        data = json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))
        events += [{**ev, "promotion": ev.get("promotion") or data.get("promotion", promo)} for ev in data["events"]]
    plan = gp.plan_pages(events, {"events": {}, "fights": {}})
    for ev in events:
        assert plan["events"][gp.event_source(ev)] == gp.slugify(gp.event_title(ev)) + ".html"
        for f in gp.featured_fights(ev):
            assert plan["fights"][gp.bout_key(ev, f)] == f"fights/{gp.matchup_slug(f)}.html"
