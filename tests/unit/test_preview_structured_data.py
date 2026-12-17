"""
What a preview page tells visitors and search engines about the state of a
card: the status badge, the list of previews, and the schema.org
SportsEvent data in the page head (read here with a real HTML parser and a
real JSON parser).

Before, a card that was called off (every bout cancelled; the data file keeps
it as "upcoming" for 14 days) or that the source no longer lists still said
"Upcoming", and its structured data said nothing about it being cancelled.
"""
import json

import pytest
from bs4 import BeautifulSoup

import generate_previews as gp

VOID = {"winner": "void", "method": "Cancelled", "round": None}
MARK = {"since": "2026-12-13T10:00:00Z", "reads": 1}


def fight(a, b, **extra):
    return {"label": "Flyweight Muay Thai", "discipline": "mt", "odds": [1.8, 2.0], "result": None,
            "fighter_a": {"name": a, "record": "10-2-0"}, "fighter_b": {"name": b, "record": "8-3-0"}, **extra}


def card(*fights, **extra):
    return {"name": "ONE Friday Fights 190", "subtitle": "", "date": "2099-01-09", "venue": "Lumpinee Stadium, Bangkok",
            "status": "upcoming", "promotion": "ONE", "url": "https://www.onefc.com/events/one-friday-fights-190/",
            "fights": list(fights) or [fight("Aa Bb", "Cc Dd"), fight("Ee Ff", "Gg Hh")], **extra}


def head(html):
    soup = BeautifulSoup(html, "html.parser")
    blocks = soup.find_all("script", type="application/ld+json")
    assert len(blocks) == 1
    return soup, json.loads(blocks[0].string)


def badge(html):
    return BeautifulSoup(html, "html.parser").select_one(".status-badge").get_text()


CALLED_OFF = card(fight("Aa Bb", "Cc Dd", result=dict(VOID)), fight("Ee Ff", "Gg Hh", result=dict(VOID)),
                  unlisted={"since": "2026-12-10T10:00:00Z", "reads": 3, "cancelled": "2026-12-13T10:00:00Z"})


@pytest.mark.parametrize("ev,words,status", [
    (card(), "Upcoming", "EventScheduled"),
    ({**card(), "status": "completed"}, "Completed", "EventScheduled"),
    (CALLED_OFF, "Cancelled", "EventCancelled"),
    (card(fight("Aa Bb", "Cc Dd", result=dict(VOID))), "Cancelled", "EventCancelled"),
    (card(unlisted=dict(MARK)), "Off the schedule for now", "EventScheduled"),
])
def test_the_page_says_where_the_card_is(ev, words, status):
    html = gp.build_preview_html(ev, 0)
    assert badge(html) == words
    assert head(html)[1]["eventStatus"] == f"https://schema.org/{status}"


def test_the_matchup_page_of_a_cancelled_bout_says_it_is_cancelled():
    ev = card(fight("Aa Bb", "Cc Dd", result=dict(VOID)), fight("Ee Ff", "Gg Hh"))
    assert head(gp.build_matchup_html(ev, ev["fights"][0], "x.html"))[1]["eventStatus"].endswith("EventCancelled")
    assert head(gp.build_matchup_html(ev, ev["fights"][1], "x.html"))[1]["eventStatus"].endswith("EventScheduled")


def test_the_list_of_previews_says_a_called_off_card_is_cancelled(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "events.json").write_text(json.dumps({"events": [CALLED_OFF]}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["gp", "--data", str(tmp_path / "data" / "events.json"), "--out", str(tmp_path / "previews")])
    gp.main()
    meta = BeautifulSoup((tmp_path / "previews" / "index.html").read_text(encoding="utf-8"), "html.parser")
    assert [m.get_text() for m in meta.select(".preview-meta")] == ["2 bouts · Cancelled · Fri, Jan 9, 2099"]


def test_the_structured_data_is_complete_and_true():
    ev = {**card(), "start": "2099-01-09T11:30:00Z"}
    _, ld = head(gp.build_preview_html(ev, 0))
    assert ld["@type"] == "SportsEvent" and ld["name"] == "ONE Friday Fights 190"
    assert ld["startDate"] == "2099-01-09T11:30:00Z"          # the real start, with its time zone
    assert ld["sport"] == "Muay Thai"                          # not "Mixed Martial Arts" for a Muay Thai card
    assert ld["location"] == {"@type": "Place", "name": "Lumpinee Stadium, Bangkok", "address": "Lumpinee Stadium, Bangkok"}
    assert ld["organizer"]["name"] == "ONE Championship" and ld["image"].endswith("assets/og.png")
    assert ld["url"] == f"{gp.BASE}previews/one-friday-fights-190.html" and ld["description"]
    assert [p["name"] for p in ld["performer"]] == ["Aa Bb", "Cc Dd", "Ee Ff", "Gg Hh"]


@pytest.mark.parametrize("disciplines,sport", [
    (["mma", "mma"], "Mixed Martial Arts"), (["kb"], "Kickboxing"), (["unknown", None], "Mixed Martial Arts"),
    (["mt", "mma", "mt"], ["Muay Thai", "Mixed Martial Arts"]),
])
def test_the_sport_is_spelled_out(disciplines, sport):
    ev = card(*[fight(f"A{i} X", f"B{i} Y", discipline=d) for i, d in enumerate(disciplines)])
    assert head(gp.build_preview_html(ev, 0))[1]["sport"] == sport
    assert head(gp.build_matchup_html(ev, ev["fights"][0], "x.html"))[1]["sport"] == (sport if isinstance(sport, str) else sport[0])


def test_cancelled_and_off_card_bouts_are_not_named_as_performers():
    ev = card(fight("Aa Bb", "Cc Dd", result=dict(VOID)), fight("Ee Ff", "Gg Hh", missing=dict(MARK)), fight("Ii Jj", "Kk Ll"))
    assert [p["name"] for p in head(gp.build_preview_html(ev, 0))[1]["performer"]] == ["Ii Jj", "Kk Ll"]


HOSTILE = ['</script><script>alert(1)</script>', 'O"Neil \\ "<!--', "สมชาย ศักดิ์ชัย", "محمد علي", "Jan Błachowicz",
           "名前 & <b>", "\u2028line\u2029sep"]


@pytest.mark.parametrize("name", HOSTILE)
def test_the_structured_data_stays_valid_whatever_the_names(name):
    ev = card(fight(name, "Cc Dd"), fight("Ee Ff", name))
    ev["venue"] = name
    for html in (gp.build_preview_html(ev, 0), gp.build_matchup_html(ev, ev["fights"][0], "x.html")):
        assert "<script>alert" not in html
        soup, ld = head(html)
        names = [p["name"] for p in ld.get("performer", ld.get("competitor", []))]
        assert name in names and ld["location"]["name"] == name
        assert soup.find("title").get_text().endswith("| Pick A Fight")    # the head still parses


def test_a_matchup_page_lists_a_relisted_bout_once_under_more_from_this_card():
    twin = fight("Ii Jj", "Kk Ll", result=dict(VOID), relisted=True)
    ev = card(fight("Aa Bb", "Cc Dd"), twin, fight("Ii Jj", "Kk Ll"))
    related = BeautifulSoup(gp.build_matchup_html(ev, ev["fights"][0], "x.html"), "html.parser").select(".related a")
    assert [a.get_text().split(" ·")[0] for a in related] == ["Ii Jj vs Kk Ll"]
