"""
scraper/scrape.py parse_event() against the real saved onefc.com pages.

"Today" is pinned to 2026-12-14 (the day the pages were saved) unless a test
says otherwise. Expected values come from truth_one.py, which was read off
the pages' bout blocks independently of the scraper.
"""
import pytest
from bs4 import BeautifulSoup

import scrape
import truth_one as truth
from saved import ONE_URL, load_one_html, one_html_mid_card

ALL = list(truth.BOUTS)
NC_BOUT = 5  # FF181's sixth bout, Kumanthong v Berkbarn, ended in a No Contest


def expected_result(res):
    if res is None:
        return None
    if res == truth.NC:
        return {"winner": "draw", "method": "No Contest", "round": None}
    winner, method, rnd = res
    # every win on the saved pages names its method, so "stopped early or
    # not" is known for all of them
    return {"winner": winner, "method": method, "round": rnd, "finish": method != "Decision"}


# ── event header ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", ALL)
def test_event_header(parse_one, slug):
    ev = parse_one(slug)
    want = truth.EVENTS[slug]
    assert ev["name"] == want["name"]
    assert ev["subtitle"] == ""
    assert ev["date"] == want["date"]
    assert ev["venue"] == want["venue"]
    assert ev["url"] == f"https://www.onefc.com/events/{slug}/"
    assert ev["fight_count"] == len(ev["fights"]) == len(truth.BOUTS[slug])


@pytest.mark.parametrize("slug", truth.FINISHED)
def test_finished_event_is_completed(parse_one, slug):
    assert parse_one(slug)["status"] == "completed"


@pytest.mark.parametrize("slug", truth.UPCOMING)
def test_upcoming_event_has_no_results(parse_one, slug):
    ev = parse_one(slug)
    assert ev["status"] == "upcoming"
    assert [f["result"] for f in ev["fights"]] == [None] * len(ev["fights"])


def test_day_after_the_event_it_is_completed(parse_one):
    ev = parse_one("one-friday-fights-181", today="2026-12-05")
    assert ev["status"] == "completed"
    assert ev["fights"][0]["result"] == {"winner": "a", "method": "Decision", "round": 3, "finish": False}


def test_event_dated_today_with_results_on_the_page_is_past(parse_one):
    """D3: the Friday 18:30 UTC results run happens on the event's own UTC
    day. With "past = the day after" it could never read a result."""
    ev = parse_one("one-friday-fights-181", today="2026-12-04")
    assert ev["status"] == "completed"
    assert ev["fights"][0]["result"] == {"winner": "a", "method": "Decision", "round": 3, "finish": False}
    assert sum(1 for f in ev["fights"] if f["result"]) == 13


@pytest.mark.parametrize("slug", truth.FINISHED)
def test_fight_day_run_reads_the_same_results_as_the_next_day(parse_one, slug):
    on_the_day = parse_one(slug, today=truth.EVENTS[slug]["date"])
    assert on_the_day == parse_one(slug)


def test_event_dated_today_without_results_stays_upcoming(parse_one):
    ev = parse_one("one-friday-fights-183", today="2026-12-18")
    assert ev["status"] == "upcoming"
    assert not any(f["result"] for f in ev["fights"])


def mid_card(slug, still_to_come):
    return scrape.parse_event(BeautifulSoup(one_html_mid_card(slug, still_to_come), "html.parser"),
                              ONE_URL.format(slug=slug))


def test_fight_day_run_in_the_middle_of_the_card_settles_what_is_up_but_the_card_stays_open(one_today):
    """D3's other half: a run that starts while the card is still going (the
    daily 10:00 UTC run hours late on a Friday, or the Saturday 06:00 UTC run
    for a Fight Night) sees stickers on the early bouts only. Their results
    are read; the card is not "completed" until every bout has one."""
    one_today("2026-12-11")
    ev = mid_card("one-friday-fights-182", 7)
    assert ev["status"] == "upcoming"
    assert [bool(f["result"]) for f in ev["fights"]] == [False] * 7 + [True] * 7
    assert ev["fights"][7:] == scrape.parse_event(
        BeautifulSoup(load_one_html("one-friday-fights-182"), "html.parser"), ev["url"])["fights"][7:]


@pytest.mark.parametrize("still_to_come,status", [(13, "upcoming"), (7, "upcoming"), (1, "upcoming"), (0, "completed")])
def test_card_is_completed_on_its_own_day_only_when_every_bout_has_a_result(one_today, still_to_come, status):
    one_today("2026-12-11")
    assert mid_card("one-friday-fights-182", still_to_come)["status"] == status


def test_from_the_next_day_the_date_alone_completes_the_card(one_today):
    """A bout that never gets a sticker must not keep a card open for ever."""
    one_today("2026-12-12")
    ev = mid_card("one-friday-fights-182", 1)
    assert ev["status"] == "completed" and ev["fights"][0]["result"] is None


def test_results_are_not_posted_to_discord_from_a_half_finished_card(one_today):
    """discord_feed.pick_results() posts a card's results once — as soon as
    it is "completed" and half its bouts have a result — and never again. A
    card read mid-way (7 of 14 here, main event still to come) must not be
    picked; the same card complete, on the same day, is."""
    import discord_feed
    from datetime import date
    one_today("2026-12-11")
    half = {**mid_card("one-friday-fights-182", 7), "promotion": "ONE"}
    full = {**mid_card("one-friday-fights-182", 0), "promotion": "ONE"}
    assert sum(1 for f in half["fights"] if f["result"]) * 2 >= len(half["fights"])   # enough for the feed's own rule
    assert discord_feed.pick_results([half], {"posted": []}, date(2026, 12, 11)) == []
    assert discord_feed.pick_results([full], {"posted": []}, date(2026, 12, 11)) == [full]


def test_results_on_a_page_dated_in_the_future_are_left_for_later(parse_one, capsys):
    """Stickers alone never make an event past: the day must have come.
    (A wrong date would otherwise settle a card that hasn't happened.)"""
    ev = parse_one("one-friday-fights-181", today="2026-12-03")
    assert ev["status"] == "upcoming"
    assert [f["result"] for f in ev["fights"]] == [None] * 13
    assert "::warning title=ONE results not read::" in capsys.readouterr().out


@pytest.mark.parametrize("slug", truth.UPCOMING)
def test_menu_and_names_on_an_upcoming_page_are_not_results(parse_one, slug, capsys):
    """The old bug in detect_results()' docstring: "Results" in the site menu
    and "Winner" inside a name once gave every upcoming bout a winner. An
    upcoming page shows no sticker, so even on its own day it has no result."""
    ev = parse_one(slug, today=truth.EVENTS[slug]["date"])
    assert ev["status"] == "upcoming"
    assert [f["result"] for f in ev["fights"]] == [None] * len(ev["fights"])
    assert "::warning" not in capsys.readouterr().out


# ── who fights whom ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", ALL)
def test_bout_names_and_order(parse_one, slug):
    """A is the left-hand fighter on the page, B the right-hand one; fight keys
    are built from these names in this order."""
    got = [(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in parse_one(slug)["fights"]]
    assert got == [(b[1], b[3]) for b in truth.BOUTS[slug]]


@pytest.mark.parametrize("slug", ALL)
def test_profile_links(parse_one, slug):
    got = [(f["fighter_a"]["profile"], f["fighter_b"]["profile"]) for f in parse_one(slug)["fights"]]
    assert got == [(truth.profile(b[2]), truth.profile(b[4])) for b in truth.BOUTS[slug]]


@pytest.mark.parametrize("slug", ALL)
def test_fight_shape(parse_one, slug):
    fights = parse_one(slug)["fights"]
    assert [f["id"] for f in fights] == list(range(1, len(fights) + 1))
    assert [bool(f.get("main_event")) for f in fights] == [True] + [False] * (len(fights) - 1)
    for f in fights:
        for side in ("fighter_a", "fighter_b"):
            # country/flag are filled in later from the profile page; the
            # private "_slug" helper must not leak into the data file
            assert set(f[side]) == {"name", "country", "flag", "profile"}
            assert f[side]["country"] == f[side]["flag"] == ""


def test_fighter_name_containing_winner_is_not_a_result(parse_one):
    """'Superbest Winnermuaythai' once made every bout a win for fighter A."""
    f = parse_one("one-friday-fights-183")["fights"][8]
    assert (f["fighter_a"]["name"], f["fighter_b"]["name"]) == ("Superbest Winnermuaythai", "Hiroyuki")
    assert f["result"] is None


# ── results ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", truth.FINISHED)
def test_results(parse_one, slug):
    got = [f["result"] for f in parse_one(slug)["fights"]]
    assert got == [expected_result(b[5]) for b in truth.BOUTS[slug]]


def test_every_bout_with_a_winner_on_the_page_has_a_result(parse_one):
    """...and no other bout is given a winner. (FF181's thirteenth result
    is a No Contest, below.)"""
    counts = {slug: sum(1 for f in parse_one(slug)["fights"] if (f["result"] or {}).get("winner") in ("a", "b"))
              for slug in truth.FINISHED}
    assert counts == {"one-friday-fights-181": 12, "one-friday-fights-182": 14, "one-samurai-6": 7}


def test_every_bout_on_a_finished_page_has_a_result(parse_one):
    counts = {slug: sum(1 for f in parse_one(slug)["fights"] if f["result"]) for slug in truth.FINISHED}
    assert counts == {"one-friday-fights-181": 13, "one-friday-fights-182": 14, "one-samurai-6": 7}


def test_no_contest_bout_keeps_its_fighters_and_gets_a_result(parse_one):
    """A2: the sticker reads "No Contest" / "NC" in mixed case. Read as text
    it wasn't recognised and became both fighters' names; now its class
    (sticker is-no-contest) says what it is and the names come from the
    block's own name links."""
    f = parse_one("one-friday-fights-181")["fights"][NC_BOUT]
    assert (f["fighter_a"]["name"], f["fighter_b"]["name"]) == ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
    assert (f["fighter_a"]["profile"], f["fighter_b"]["profile"]) == (
        truth.profile("kumanthong-jitmuangnon"), truth.profile("berkbarn-lookmuangpet"))
    # 'draw' is the convention for a no-winner result, 'void' the one for a
    # cancelled bout. Both are refunded — to signed-in players by
    # settle_all(), to guests by the site (test_guest_settlement.py).
    # The sticker gives no round, so there is none to store.
    assert f["result"] == {"winner": "draw", "method": "No Contest", "round": None}


@pytest.mark.parametrize("slug", ALL)
def test_no_fighter_is_named_after_a_sticker(parse_one, slug):
    ev = parse_one(slug)
    names = [f[s]["name"] for f in ev["fights"] for s in ("fighter_a", "fighter_b")]
    assert [n for n in names if "No Contest" in n] == []
    assert scrape.unreadable_names(ev["fights"]) == []
    assert len(set(names)) == len(names)            # nobody is listed twice


@pytest.mark.parametrize("slug", ALL)
def test_saved_pages_raise_no_warnings(parse_one, slug, capsys):
    parse_one(slug)
    assert "::warning" not in capsys.readouterr().out


# ── bout labels ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", ALL)
def test_labels_and_disciplines(parse_one, slug):
    """Each bout's label is its own block's .title — so a catchweight bout
    ("105 LBS Kickboxing", "102 LBS Muay Thai") has one too, and can't push
    every later bout onto its neighbour's label (L1 / D1: SAMURAI 6's
    kickboxing bout was once saved as "Lightweight MMA")."""
    got = [(f["label"], f["discipline"]) for f in parse_one(slug)["fights"]]
    assert got == [(b[0], truth.discipline(b[0])) for b in truth.BOUTS[slug]]


@pytest.mark.parametrize("slug,n,label,disc", [
    ("one-samurai-6", 5, "105 LBS Kickboxing", "kb"),
    ("one-samurai-6", 6, "Lightweight MMA", "mma"),
    ("one-friday-fights-183", 13, "102 LBS Muay Thai", "mt"),
])
def test_catchweight_bout_and_the_one_after_it(parse_one, slug, n, label, disc):
    f = parse_one(slug)["fights"][n]
    assert (f["label"], f["discipline"]) == (label, disc)


# ── the event's day ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", ALL)
def test_date_is_the_day_the_page_says_the_event_starts(one_soup, slug):
    page = one_soup(slug)
    assert scrape.event_start_from_page(page) == truth.EVENTS[slug]["start"]
    assert scrape.detect_event_date(page) == truth.EVENTS[slug]["start"][:10]


@pytest.mark.parametrize("slug", ALL)
def test_stated_start_beats_the_artwork_vote(one_soup, slug):
    """D2: the artwork vote once dated FF181 a week early (2026-11-27, in
    the data from 21 to 24 November). Here every artwork code of the page's
    own event is rewritten to another day — the date doesn't move."""
    own = truth.EVENTS[slug]["date"]
    code = own[2:4] + own[5:7] + own[8:10]
    html = str(one_soup(slug)).replace(f"/{code}-", "/261127-")
    page = BeautifulSoup(html, "html.parser")
    assert scrape.detect_event_date(page) == own
    for tag in page.find_all("script", type="application/ld+json"):
        tag.decompose()                              # ...and without it, the vote decides as before
    assert scrape.detect_event_date(page) != own
