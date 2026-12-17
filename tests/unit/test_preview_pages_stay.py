"""
Preview pages that were published stay published.

Before, scraper/generate_previews.py deleted
  * a card's matchup pages the moment the card was over (or the bout was
    cancelled or went off the card), and
  * a card's own page when the card left the data file, 14 days after its
    date,
so every link to them — Discord posts, search results, shared links — ended
on "page not found", and the sitemap lost them.

Now a page stays: it keeps being built while its card is in the data files
(showing the result, or that the bout was cancelled), and after that from a
copy of the finished card kept in data/preview_pages.json. Everything runs
in-process on a made-up data folder.
"""
import json
from datetime import date
from xml.etree import ElementTree as etree

import pytest

import generate_previews as gp

ESPN = "https://www.espn.com/mma/fightcenter/_/id/{}/league/ufc"
WIN = {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True}
VOID = {"winner": "void", "method": "Cancelled", "round": None}
MISSING = {"since": "2026-12-13T10:00:00Z", "reads": 1}


def fight(a, b, key, **extra):
    return {"label": "Lightweight", "discipline": "mma", "odds": [1.8, 2.0], "result": None, "key": key,
            "fighter_a": {"name": a, "record": "20-3-0", "country": "USA", "profile": "https://x/a"},
            "fighter_b": {"name": b, "record": "15-4-0", "country": "Brazil", "profile": "https://x/b"}, **extra}


def card(num, day, *fights, **extra):
    return {"name": f"UFC {num}", "subtitle": "Aa vs Cc", "date": day, "venue": "T-Mobile Arena, Las Vegas, USA",
            "status": "upcoming", "promotion": "UFC", "url": ESPN.format(num), "fights": list(fights), **extra}


def finished(ev):
    return {**ev, "status": "completed", "fights": [{**f, "result": f.get("result") or dict(WIN)} for f in ev["fights"]]}


UP = card(600001, "2026-12-12", fight("Aa Bb", "Cc Dd", "fmain"), fight("Ee Ff", "Gg Hh", "fco"),
          fight("Ii Jj", "Kk Ll", "fthird"))
EVENT_PAGE = "ufc-600001-aa-vs-cc.html"
MAIN_PAGE = "fights/aa-bb-vs-cc-dd-prediction.html"
CO_PAGE = "fights/ee-ff-vs-gg-hh-prediction.html"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """site(events, today=…) — one daily run of the previews on this data."""
    def go(events, today=date(2026, 12, 1)):
        monkeypatch.setattr(gp, "_today", lambda: today)
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / "events.json").write_text(json.dumps({"events": []}), encoding="utf-8")
        (tmp_path / "data" / "ufc_events.json").write_text(
            json.dumps({"promotion": "UFC", "events": list(events)}), encoding="utf-8")
        monkeypatch.setattr("sys.argv", ["generate_previews.py", "--data", str(tmp_path / "data" / "events.json"),
                                         str(tmp_path / "data" / "ufc_events.json"), "--out", str(tmp_path / "previews")])
        gp.main()
    go.root = tmp_path
    go.page = lambda name: (tmp_path / "previews" / name).read_text(encoding="utf-8")
    go.exists = lambda name: (tmp_path / "previews" / name).is_file()
    return go


def sitemap(root):
    locs = [e.text for e in etree.parse(str(root / "sitemap.xml")).iter(
        "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert len(locs) == len(set(locs)), "the sitemap names a page twice"
    return [loc[len(gp.BASE):] for loc in locs]


def in_sitemap(root, page):
    return f"previews/{page}" in sitemap(root)


def test_the_matchup_pages_stay_when_the_card_is_over_and_show_the_result(site):
    site([UP])
    assert site.exists(MAIN_PAGE) and site.exists(CO_PAGE)
    site([finished(UP)], today=date(2026, 12, 13))
    for page in (MAIN_PAGE, CO_PAGE):
        assert site.exists(page) and in_sitemap(site.root, page)
        assert "wins via KO/TKO (Round 2)" in site.page(page)
    assert f'href="{MAIN_PAGE}"' in site.page(EVENT_PAGE)      # the card's page still links to it


def test_the_matchup_page_of_a_cancelled_bout_stays_and_says_so(site):
    site([UP])
    pulled = {**UP, "fights": [{**UP["fights"][0], "result": dict(VOID)}] + UP["fights"][1:]}
    site([pulled])
    assert "Bout cancelled" in site.page(MAIN_PAGE)
    # the next bout on the card is featured now and gets a page of its own
    assert site.exists("fights/ii-jj-vs-kk-ll-prediction.html")


def test_the_matchup_page_of_a_bout_off_the_card_for_now_stays_and_says_so(site):
    site([UP])
    site([{**UP, "fights": [{**UP["fights"][0], "missing": dict(MISSING)}] + UP["fights"][1:]}])
    assert "Off the card for now" in site.page(MAIN_PAGE)


def test_a_finished_card_keeps_its_pages_after_it_leaves_the_data_file(site):
    site([UP])
    site([finished(UP)], today=date(2026, 12, 13))
    before = {p: site.page(p) for p in (EVENT_PAGE, MAIN_PAGE, CO_PAGE)}
    memory = json.loads((site.root / "data" / gp.PAGES_FILE).read_text(encoding="utf-8"))
    kept = memory["events"]["espn:600001"]["last"]
    assert kept["status"] == "completed" and "profile" not in kept["fights"][0]["fighter_a"]
    later = card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))
    site([later], today=date(2026, 12, 27))                     # 15 days on: UFC 600001 has left the file
    for page, text in before.items():
        assert site.page(page) == text, f"{page} changed after its card left the data file"
        assert in_sitemap(site.root, page)
    assert f'href="{EVENT_PAGE}"' in site.page("index.html")
    site([later], today=date(2027, 6, 1))                       # and months later
    assert site.page(EVENT_PAGE) == before[EVENT_PAGE]


def test_a_card_that_left_early_is_left_exactly_as_it_was(site, capsys):
    """Gone from the data before it was over and before its 14 days: most
    likely a passing hiccup. Nothing is changed, and a warning says so."""
    site([UP])
    before = site.page(EVENT_PAGE), site.page(MAIN_PAGE)
    site([card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))], today=date(2026, 12, 5))
    assert (site.page(EVENT_PAGE), site.page(MAIN_PAGE)) == before
    assert "Preview page left as it was" in capsys.readouterr().out
    assert in_sitemap(site.root, EVENT_PAGE)
    site([card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))], today=date(2026, 12, 6))
    assert "Preview page left as it was" not in capsys.readouterr().out      # said once, not every run
    site([UP, card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))], today=date(2026, 12, 7))  # back
    assert "Preview page left as it was" not in capsys.readouterr().out and site.page(EVENT_PAGE) == before[0]


def test_a_card_without_a_date_that_left_counts_as_gone_14_days_after_it_left(site):
    site([{**UP, "date": ""}], today=date(2026, 12, 1))
    other = card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))
    site([other], today=date(2026, 12, 2))
    site([other], today=date(2026, 12, 16))
    assert "http-equiv" not in site.page("ufc-600001-aa-vs-cc.html")
    site([other], today=date(2026, 12, 17))
    assert "http-equiv" in site.page("ufc-600001-aa-vs-cc.html")


def test_a_card_gone_for_good_before_it_was_over_sends_visitors_to_the_previews_list(site):
    """Never finished (no copy kept) and its date is more than 14 days ago:
    there is nothing true left to show. The page becomes a small page that
    sends visitors on to the list of previews, and leaves the sitemap."""
    site([UP])
    site([card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))], today=date(2026, 12, 27))
    for page, target in ((EVENT_PAGE, "index.html"), (MAIN_PAGE, "../index.html")):
        text = site.page(page)
        assert f'<meta http-equiv="refresh" content="0; url={target}">' in text
        assert f'<link rel="canonical" href="{gp.BASE}previews/">' in text
        assert not in_sitemap(site.root, page)
    assert EVENT_PAGE not in site.page("index.html")


def test_a_page_this_script_did_not_write_is_left_alone(site):
    (site.root / "previews" / "fights").mkdir(parents=True)
    (site.root / "previews" / "hand-made.html").write_text("<p>mine</p>", encoding="utf-8")
    (site.root / "previews" / "fights" / "old-prediction.html").write_text("<p>old</p>", encoding="utf-8")
    site([UP])
    assert site.page("hand-made.html") == "<p>mine</p>" and site.page("fights/old-prediction.html") == "<p>old</p>"
    assert in_sitemap(site.root, "hand-made.html") and in_sitemap(site.root, "fights/old-prediction.html")


def test_every_page_in_the_sitemap_exists_through_a_cards_whole_life(site):
    never_over = card(600003, "2026-12-03", fight("Qq Rr", "Ss Tt", "fq"), fight("Uu Vv", "Ww Xx", "fu"))
    days = [([UP, never_over], date(2026, 12, 1)),
            ([{**UP, "fights": [{**UP["fights"][0], "result": dict(VOID)}] + UP["fights"][1:]}], date(2026, 12, 5)),
            ([finished(UP)], date(2026, 12, 13)),
            ([], date(2026, 12, 27))]
    for events, today in days:
        if events:
            site(events, today=today)
        else:
            site([card(600002, "2027-01-09", fight("Mm Nn", "Oo Pp", "fnext"))], today=today)
        for loc in sitemap(site.root):
            path = site.root / (loc + "index.html" if loc.endswith("/") or loc == "" else loc)
            assert path.is_file() or loc in ("", "about.html", "privacy.html", "contact.html"), loc
        # and the other way round, as the daily site test (tests/stress.py) checks it: every
        # preview page is in the sitemap, except the small pages that send visitors on
        for f in (site.root / "previews").rglob("*.html"):
            rel = f.relative_to(site.root / "previews").as_posix()
            if rel != "index.html" and 'http-equiv="refresh"' not in f.read_text(encoding="utf-8"):
                assert in_sitemap(site.root, rel), rel
