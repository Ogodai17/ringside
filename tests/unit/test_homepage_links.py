"""
The plain list of upcoming cards that scraper/build_pages.py writes into the
homepage (what search engines and visitors without JavaScript see), next to
the preview pages scraper/generate_previews.py writes.

The two must agree: the homepage may only link to a preview page that is
really written. The previews leave out bouts that are off their card for now
and cancelled bouts (scraper/off_card.py), and delete the matchup page of a
bout that went off — so the homepage has to leave them out too, or it
advertises a card that is off and links to a page that is gone.

Both builders are run in-process on a made-up data folder.
"""
import json
import re

import pytest

import build_pages
import generate_previews as gp
import off_card

VOID = {"winner": "void", "method": "Cancelled", "round": None}
MARK = {"since": "2026-12-13T10:00:00Z", "reads": 1}


def fight(a, b, **extra):
    return {"label": "Flyweight Muay Thai", "discipline": "mt", "odds": [1.8, 2.0], "result": None,
            "fighter_a": {"name": a, "record": "10-2-0", "country": "Thailand"},
            "fighter_b": {"name": b, "record": "8-3-0", "country": "Japan"}, **extra}


def card(name, day, *fights, **extra):
    return {"name": name, "subtitle": "", "date": day, "venue": "Lumpinee, Bangkok", "status": "upcoming",
            "promotion": "ONE", "fights": list(fights), **extra}


@pytest.fixture
def build(tmp_path, monkeypatch):
    """build(one_events, ufc_events) — write the data folder, then build the
    preview pages and the homepage list as the daily job does. Returns the
    homepage list (HTML) and the folder the previews were written to."""
    def go(one, ufc=()):
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / "events.json").write_text(json.dumps({"events": list(one)}), encoding="utf-8")
        (tmp_path / "data" / "ufc_events.json").write_text(json.dumps({"promotion": "UFC", "events": list(ufc)}), encoding="utf-8")
        monkeypatch.setattr("sys.argv", ["generate_previews.py", "--data", str(tmp_path / "data" / "events.json"),
                                         str(tmp_path / "data" / "ufc_events.json"), "--out", str(tmp_path / "previews")])
        gp.main()
        monkeypatch.setattr(build_pages, "ROOT", tmp_path)
        return build_pages.static_fights_html(), tmp_path
    return go


def links(html):
    return re.findall(r'href="([^"#]+)"', html)


def dead(html, folder):
    return [href for href in links(html) if not (folder / href).is_file()]


def items(html):
    return re.findall(r"<li>(.*?)</li>", html)


ON = card("ONE Friday Fights 190", "2099-01-09", fight("Aa Bb", "Cc Dd"), fight("Ee Ff", "Gg Hh"), fight("Ii Jj", "Kk Ll"))


def test_an_ordinary_card_is_listed_with_its_main_event_and_every_link_works(build):
    html, folder = build([ON])
    assert len(items(html)) == 1 and "3 bouts" in html and "Main event: " in html and "Aa Bb vs Cc Dd prediction" in html
    assert links(html) and dead(html, folder) == []


def test_a_card_that_is_off_the_schedule_is_not_advertised_and_no_link_is_dead(build):
    """A card the source no longer lists ("unlisted") takes no picks, and its
    matchup pages are not written — the homepage must not send anybody there."""
    off = card("ONE Gone Night", "2099-01-02", fight("Mm Nn", "Oo Pp"), fight("Qq Rr", "Ss Tt"), unlisted=dict(MARK))
    html, folder = build([off, ON])
    assert dead(html, folder) == []
    assert "ONE Gone Night" not in html and "Mm Nn" not in html
    assert len(items(html)) == 1 and "ONE Friday Fights 190" in html


def test_a_card_that_was_called_off_is_not_advertised_and_no_link_is_dead(build):
    """Declared cancelled: every bout void. It stays in the data file (and
    keeps its "upcoming" status) until 14 days after its date."""
    called_off = card("ONE Gone Night", "2099-01-02", fight("Mm Nn", "Oo Pp", result=dict(VOID)),
                      fight("Qq Rr", "Ss Tt", result=dict(VOID)),
                      unlisted={"since": "2026-12-10T10:00:00Z", "reads": 3, "cancelled": "2026-12-13T10:00:00Z"})
    html, folder = build([called_off, ON])
    assert dead(html, folder) == []
    assert "ONE Gone Night" not in html and len(items(html)) == 1


def test_a_matchup_page_that_existed_stays_and_the_homepage_stops_linking_to_it(build):
    """The sequence that left the dead link: the card is listed (its matchup
    pages are written), then it goes off the schedule. The homepage stops
    advertising the bout. (The page itself used to be deleted; since the
    previews keep every published address, it stays and says the bout is
    off the card for now — see test_preview_pages_stay.py.)"""
    listed = card("ONE Gone Night", "2099-01-02", fight("Mm Nn", "Oo Pp"), fight("Qq Rr", "Ss Tt"))
    html, folder = build([listed, ON])
    page = "previews/fights/" + gp.matchup_slug(listed["fights"][0]) + ".html"
    assert page in links(html) and (folder / page).is_file()
    html, folder = build([{**listed, "unlisted": dict(MARK)}, ON])
    assert "Off the card for now" in (folder / page).read_text(encoding="utf-8")
    assert page not in links(html) and dead(html, folder) == []


def test_when_the_main_event_is_off_the_card_the_next_bout_is_named_instead(build):
    """The first bout in the file is off the card for now (or cancelled): the
    previews write no matchup page for it, so the homepage names the first
    bout that IS on the card, and counts only those."""
    for gone in ({"missing": dict(MARK)}, {"result": dict(VOID)}):
        ev = card("ONE Friday Fights 191", "2099-01-16", fight("Aa Bb", "Cc Dd", **gone), fight("Ee Ff", "Gg Hh"),
                  fight("Ii Jj", "Kk Ll"))
        html, folder = build([ev])
        assert dead(html, folder) == []
        assert "Main event: " in html and "Ee Ff vs Gg Hh prediction" in html and "Aa Bb" not in html
        assert "2 bouts" in html


def test_the_homepage_links_only_to_matchup_pages_the_previews_write(build):
    """Whatever the data holds, a bout named on the homepage is one of the
    bouts generate_previews.featured_fights() writes a page for."""
    events = [ON,
              card("ONE Gone Night", "2099-01-02", fight("Mm Nn", "Oo Pp"), unlisted=dict(MARK)),
              card("ONE Friday Fights 191", "2099-01-16", fight("Uu Vv", "Ww Xx", missing=dict(MARK)), fight("Yy Zz", "Ab Cd")),
              card("ONE Friday Fights 192", "2099-01-23", fight("Ef Gh", "Ij Kl", result=dict(VOID), relisted=True),
                   fight("Ef Gh", "Ij Kl", key="fnew"))]
    html, folder = build(events)
    assert dead(html, folder) == []
    written = {"previews/fights/" + gp.matchup_slug(f) + ".html" for ev in events for f in gp.featured_fights(ev)}
    assert {href for href in links(html) if "/fights/" in href} <= written
    assert len(items(html)) == 3
    assert all(off_card.on_the_card(ev) for ev in events if ev["name"] in html)
