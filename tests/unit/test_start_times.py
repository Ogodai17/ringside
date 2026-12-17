"""
When picks on a card close: its start time ("start" in the data files).

A ONE card used to be saved with its day only, and everything (the site, the
database, the previews) closed picks at 00:00 UTC on that day — up to 11½
hours before the first bout of a Friday Fights card in Bangkok. The event
page states the real start; it is now read (scrape.card_start_from_page),
and scraper/start_time.py makes sure a card that has started stays closed.
"""
import re
from datetime import datetime, timezone

import pytest
from bs4 import BeautifulSoup

import scrape
import start_time
import sync_db
import truth_one as truth
from saved import load_one_html
from test_vanished_one import FF183, FF183_NAME, FN50, FN50_NAME, page, run  # noqa: F401  (run is a fixture)

UTC = timezone.utc


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def at(iso: str) -> datetime:
    return datetime.fromisoformat(iso).replace(tzinfo=UTC)


# ── what the page says ──────────────────────────────────────────────────────

@pytest.mark.parametrize("slug,start", [
    # 18:30 in Bangkok (UTC+7): The Inner Circle, the first of the page's two cards
    ("one-friday-fights-181", "2026-12-04T11:30:00Z"),
    ("one-friday-fights-182", "2026-12-11T11:30:00Z"),
    ("one-friday-fights-183", "2026-12-18T11:30:00Z"),
    # 17:30 in Tokyo (UTC+9)
    ("one-samurai-6", "2026-12-02T08:30:00Z"),
    # 09:00 in Bangkok, the next morning there
    ("onefightnight50", "2026-12-19T02:00:00Z"),
])
def test_the_start_is_read_from_the_page(slug, start, one_today):
    one_today("2026-12-01")
    ev = scrape.parse_event(soup(load_one_html(slug)), "https://www.onefc.com/events/%s/" % slug)
    assert ev["start"] == start
    assert ev["date"] == truth.EVENTS[slug]["date"]
    # never later than the day itself would close picks in Bangkok or Tokyo
    assert start_time.read(ev["start"]) >= start_time.day_start(ev["date"])


def test_on_a_page_with_two_cards_the_earlier_card_decides():
    """FF181's page holds The Inner Circle (18:30) and ONE Friday Fights
    (20:30). Should the page's structured data name the later one, the
    heading of the earlier card still closes picks on the whole page."""
    html = load_one_html("one-friday-fights-181").replace("2026-12-04T18:30:00+07:00", "2026-12-04T20:30:00+07:00")
    assert scrape.card_start_from_page(soup(html), "2026-12-04") == "2026-12-04T11:30:00Z"


def test_the_headings_of_the_two_cards_are_what_the_page_shows():
    page_ = soup(load_one_html("one-friday-fights-181"))
    heads = {re.sub(r"\s+", " ", h.select_one(".title").get_text(" ", strip=True)):
             [int(t["data-timestamp"]) for t in h.select("[data-timestamp]")] for h in page_.select(".block-header")}
    assert heads["ONE Friday Fights"] == [int(at("2026-12-04T13:30").timestamp())]
    assert heads["The Inner Circle"] == [int(at("2026-12-04T11:30").timestamp())]


def without_times(html: str) -> str:
    html = re.sub(r'"startDate"\s*:\s*"[^"]*"', '"startDate": ""', html)
    return re.sub(r'data-timestamp="\d+"', "", html)


def test_a_page_without_a_time_gives_no_start(one_today):
    one_today("2026-12-01")
    ev = scrape.parse_event(soup(without_times(load_one_html("one-samurai-6"))),
                            "https://www.onefc.com/events/one-samurai-6/")
    assert ev["date"] == "2026-12-02"       # from the artwork, as before
    assert "start" not in ev                # picks close at 00:00 UTC on the day, as before


@pytest.mark.parametrize("stated", ["2026-12-02T17:30:00", "2026-12-02", "soon", ""])
def test_a_time_without_a_time_zone_is_not_used(stated):
    html = load_one_html("one-samurai-6").replace("2026-12-02T17:30:00+09:00", stated)
    html = re.sub(r'data-timestamp="\d+"', "", html)
    assert scrape.card_start_from_page(soup(html), "2026-12-02") == ""


def test_a_heading_time_on_another_day_is_not_used(capsys):
    html = load_one_html("one-friday-fights-181").replace(
        'data-timestamp="1796391000"', 'data-timestamp="%d"' % int(at("2026-12-09T13:30").timestamp()))
    assert scrape.card_start_from_page(soup(html), "2026-12-04", "https://www.onefc.com/events/x/") == ""
    assert "::warning title=ONE start time not used::https://www.onefc.com/events/x/:" in capsys.readouterr().out


@pytest.mark.parametrize("with_start,starts_at", [(True, "2026-12-18T11:30:00Z"), (False, "2026-12-18T00:00:00Z")])
def test_the_database_gets_the_start(one_today, tmp_path, monkeypatch, with_start, starts_at):
    import json
    one_today("2026-12-14")
    ev = scrape.parse_event(soup(load_one_html(FF183)), "https://www.onefc.com/events/%s/" % FF183)
    if not with_start:
        ev.pop("start")
    ev["fights"][0]["odds"] = [1.5, 2.6]
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "events.json").write_text(json.dumps({"events": [ev]}), encoding="utf-8")
    monkeypatch.setattr(sync_db, "ROOT", tmp_path)
    assert [r["starts_at"] for r in sync_db.rows_from_data("2026-12-14T10:00:00Z")] == [starts_at]


# ── what happens to a saved start ───────────────────────────────────────────

def test_a_card_seen_for_the_first_time_gets_the_page_start(run):
    out = run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    assert out[FF183_NAME]["start"] == "2026-12-18T11:30:00Z"
    assert out[FN50_NAME]["start"] == "2026-12-19T02:00:00Z"


def test_a_start_that_moves_before_the_card_is_used_and_said(run, capsys):
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    capsys.readouterr()
    later = page(FN50).replace("2026-12-19T09:00:00+07:00", "2026-12-19T14:00:00+07:00")
    out = run("2026-12-09T10:00", {FF183: page(FF183), FN50: later})
    assert out[FN50_NAME]["start"] == "2026-12-19T07:00:00Z"
    said = capsys.readouterr().out
    assert said.count("::warning title=ONE start time moved::") == 1
    assert "2026-12-19T07:00:00Z instead of 2026-12-19T02:00:00Z" in said


def test_a_small_move_is_used_without_a_note(run, capsys):
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    capsys.readouterr()
    later = page(FN50).replace("2026-12-19T09:00:00+07:00", "2026-12-19T10:00:00+07:00")
    assert run("2026-12-09T10:00", {FF183: page(FF183), FN50: later})[FN50_NAME]["start"] == "2026-12-19T03:00:00Z"
    assert "start time moved" not in capsys.readouterr().out


def test_a_card_that_has_started_is_not_opened_again(run, capsys):
    """The page moves the start back after the first bout began (or simply
    gets it wrong): picks stay closed, at the moment they closed."""
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    later = page(FN50).replace("2026-12-19T09:00:00+07:00", "2026-12-19T16:00:00+07:00")
    out = run("2026-12-19T03:00", {FF183: page(FF183), FN50: later})
    assert out[FN50_NAME]["start"] == "2026-12-19T02:00:00Z"
    assert "start time moved" not in capsys.readouterr().out


def test_a_card_saved_without_a_start_whose_day_has_begun_is_not_opened_again(run, tmp_path):
    """A card saved before start times were read closed at 00:00 UTC on its
    day. Read again later that day, it stays closed: the page's 11:30 is not
    used for it."""
    import json
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    path = tmp_path / "data" / "events.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for ev in data["events"]:
        ev.pop("start", None)
    path.write_text(json.dumps(data), encoding="utf-8")
    out = run("2026-12-18T05:30", {FF183: page(FF183), FN50: page(FN50)})
    assert "start" not in out[FF183_NAME]                                # still 00:00 UTC on the 18th
    assert out[FN50_NAME]["start"] == "2026-12-19T02:00:00Z"            # its day hasn't begun: the real start


def test_a_finished_card_keeps_its_saved_start(run, tmp_path):
    import json
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    path = tmp_path / "data" / "events.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for ev in data["events"]:
        ev.pop("start", None)
    path.write_text(json.dumps(data), encoding="utf-8")
    out = run("2026-12-21T10:00", {FF183: page(FF183), FN50: page(FN50)}, listed=())
    assert "start" not in out[FF183_NAME] and "start" not in out[FN50_NAME]


def days_later(html: str, days: int) -> str:
    """The same page, every date and time on it moved on by some days."""
    html = html.replace("2026-12-18T", f"2026-12-{18 + days}T")
    return re.sub(r'data-timestamp="(\d+)"', lambda m: f'data-timestamp="{int(m.group(1)) + days * 86400}"', html)


def a_week_later(html: str) -> str:
    return days_later(html, 7)


def test_a_rechecked_card_does_not_take_a_start_from_another_day(run, capsys):
    """On fight day the card has left the events list, so it is re-read and
    keeps its saved day (18 December). Its page now says 25 December. The
    page's start was only checked against the page's own day, so without
    this check picks on a card being fought would reopen until the 25th.
    The start is not used: picks close at 00:00 UTC on the 18th, as before
    start times were read, and a yellow note says why."""
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    capsys.readouterr()
    assert "2026-12-25T18:30:00+07:00" in a_week_later(page(FF183))
    out = run("2026-12-18T10:00", {FF183: a_week_later(page(FF183)), FN50: page(FN50)}, listed=(FN50,))
    assert out[FF183_NAME]["date"] == "2026-12-18"
    assert "start" not in out[FF183_NAME]                    # 00:00 UTC on the 18th: closed already
    said = capsys.readouterr().out
    assert said.count("::warning title=ONE start time not used::" + FF183_NAME) == 1


def test_a_rechecked_card_does_not_take_a_start_from_the_next_day(run, capsys):
    """The same with a page moved by ONE day (19 December). Its start,
    11:30 UTC on the 19th, could still be on the 18th somewhere in the
    world, so the time-zone check alone lets it through, and the card would
    keep taking picks while it is being fought. The page's own day is not
    the saved day, so its start is not used."""
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    capsys.readouterr()
    moved = days_later(page(FF183), 1)
    assert "2026-12-19T18:30:00+07:00" in moved
    for when in ("2026-12-18T05:00", "2026-12-18T18:30"):
        out = run(when, {FF183: moved, FN50: page(FN50)}, listed=(FN50,))
        assert out[FF183_NAME]["date"] == "2026-12-18"
        assert "start" not in out[FF183_NAME]                # 00:00 UTC on the 18th: closed already
        said = capsys.readouterr().out
        assert said.count("::warning title=ONE start time not used::" + FF183_NAME) == 1


def test_a_listed_card_moved_to_another_day_takes_the_new_day_and_time(run, capsys):
    """SETUP.md says the "keep the saved day" rule is only for a card that
    has left onefc.com's events list. A card still on the list whose page
    moves to another day is taken as postponed: it gets the new day and the
    new start, with no note, even on its old day."""
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    run("2026-12-18T05:00", {FF183: page(FF183), FN50: page(FN50)})
    capsys.readouterr()
    out = run("2026-12-18T18:30", {FF183: days_later(page(FF183), 1), FN50: page(FN50)})
    assert out[FF183_NAME]["date"] == "2026-12-19"
    assert out[FF183_NAME]["start"] == "2026-12-19T11:30:00Z"
    assert "ONE start time not used" not in capsys.readouterr().out


def test_a_rechecked_card_keeps_a_saved_start_from_before_midnight(run, tmp_path):
    """The same, for a card whose saved start is before 00:00 UTC on its day
    (an evening card far east of London): the earlier of the two is kept."""
    import json
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    path = tmp_path / "data" / "events.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for ev in data["events"]:
        if ev["name"] == FF183_NAME:
            ev["start"] = "2026-12-17T23:00:00Z"
    path.write_text(json.dumps(data), encoding="utf-8")
    out = run("2026-12-18T10:00", {FF183: a_week_later(page(FF183)), FN50: page(FN50)}, listed=(FN50,))
    assert out[FF183_NAME]["start"] == "2026-12-17T23:00:00Z"


@pytest.mark.parametrize("saved_start,stated,want", [
    ("2026-12-18T11:30:00Z", "2026-12-25T11:30:00Z", None),                     # off the day: 00:00 UTC rule
    ("2026-12-17T23:00:00Z", "2026-12-25T11:30:00Z", "2026-12-17T23:00:00Z"),   # saved start is earlier still
    (None, "2026-12-25T11:30:00Z", None),
    ("2026-12-18T11:30:00Z", "2026-12-18T13:30:00Z", "2026-12-18T13:30:00Z"),   # on the day: the page's start
    ("2026-12-18T11:30:00Z", None, None),
    # the page moved one day on: its start could still be on the 18th
    # somewhere in the world, but the page itself says the 19th
    ("2026-12-18T11:30:00Z", "2026-12-19T11:30:00Z", None),
    ("2026-12-17T23:00:00Z", "2026-12-19T11:30:00Z", "2026-12-17T23:00:00Z"),
    (None, "2026-12-19T11:30:00Z", None),
    # ... or one day back: closes at 00:00 UTC on the saved day, not earlier
    ("2026-12-18T11:30:00Z", "2026-12-17T11:30:00Z", None),
])
def test_keep_start_on_the_saved_day(saved_start, stated, want, capsys):
    page_day = stated[:10] if stated else "2026-12-18"
    parsed = {"name": "X", "date": "2026-12-18", **({"start": stated} if stated else {})}
    scrape.keep_start_on_the_saved_day(parsed, {"date": "2026-12-18", "start": saved_start}, page_day)
    assert parsed.get("start") == want
    noted = "::warning title=ONE start time not used::X (2026-12-18)" in capsys.readouterr().out
    assert noted == (stated is not None and not stated.startswith("2026-12-18"))


def test_a_rechecked_card_whose_page_keeps_the_day_keeps_the_page_start(run):
    run("2026-12-08T10:00", {FF183: page(FF183), FN50: page(FN50)})
    out = run("2026-12-18T10:00", {FF183: page(FF183), FN50: page(FN50)}, listed=(FN50,))
    assert out[FF183_NAME]["start"] == "2026-12-18T11:30:00Z"


# ── the rules on their own ──────────────────────────────────────────────────

def test_settle_rules():
    saved = {"name": "X", "date": "2026-12-18", "start": "2026-12-18T11:30:00Z"}
    # not started: the new statement wins
    fresh = {"date": "2026-12-18", "start": "2026-12-18T12:30:00Z"}
    start_time.settle(fresh, saved, at("2026-12-17T10:00"), "ONE")
    assert fresh["start"] == "2026-12-18T12:30:00Z"
    # no statement: the 00:00 UTC rule
    fresh = {"date": "2026-12-18"}
    start_time.settle(fresh, saved, at("2026-12-17T10:00"), "ONE")
    assert "start" not in fresh
    # started: frozen, whatever is stated, also when nothing is
    for stated in ("2026-12-18T20:30:00Z", "2026-12-18T09:00:00Z", None):
        fresh = {"date": "2026-12-18", **({"start": stated} if stated else {})}
        start_time.settle(fresh, saved, at("2026-12-18T11:31"), "ONE")
        assert fresh["start"] == "2026-12-18T11:30:00Z"
    # a new day is a postponement: the new start, even once the old one has passed
    fresh = {"date": "2026-12-25", "start": "2026-12-25T11:30:00Z"}
    start_time.settle(fresh, saved, at("2026-12-18T12:00"), "ONE")
    assert fresh["start"] == "2026-12-25T11:30:00Z"
    # an unreadable statement counts as none
    fresh = {"date": "2026-12-18", "start": "tonight"}
    start_time.settle(fresh, None, at("2026-12-17T10:00"), "ONE")
    assert "start" not in fresh


@pytest.mark.parametrize("moment,fits", [
    ("2026-12-03T10:00", True),     # 00:00 on the 4th at UTC+14
    ("2026-12-03T09:59", False),
    ("2026-12-05T12:00", True),     # 24:00 on the 4th at UTC-12
    ("2026-12-05T12:01", False),
])
def test_what_can_be_on_the_day(moment, fits):
    assert start_time.fits_the_day(at(moment), "2026-12-04") is fits
