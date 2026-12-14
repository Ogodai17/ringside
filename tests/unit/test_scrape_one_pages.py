"""
scraper/scrape.py parse_event() against the real saved onefc.com pages.

"Today" is pinned to 2026-12-14 (the day the pages were saved) unless a test
says otherwise. Expected values come from truth_one.py, which was read off
the pages' bout blocks independently of the scraper.

Tests marked xfail(strict=True) describe what the scraper SHOULD do for a
known bug; the fix for that bug removes the marker.
"""
import pytest

import truth_one as truth

ALL = list(truth.BOUTS)
NC_BOUT = 5  # FF181's sixth bout, Kumanthong v Berkbarn, ended in a No Contest


def expected_result(res):
    if res is None:
        return None
    if res == truth.NC:
        return {"winner": "draw", "method": "No Contest", "round": None}
    winner, method, rnd = res
    return {"winner": winner, "method": method, "round": rnd}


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
    assert ev["fights"][0]["result"] == {"winner": "a", "method": "Decision", "round": 3}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="D3: event_is_past() uses date < today, so on fight day a page that "
                   "already shows WIN stickers is still 'upcoming' and every result is dropped")
def test_event_dated_today_with_results_on_the_page_is_past(parse_one):
    ev = parse_one("one-friday-fights-181", today="2026-12-04")
    assert ev["status"] == "completed"
    assert ev["fights"][0]["result"] == {"winner": "a", "method": "Decision", "round": 3}
    assert sum(1 for f in ev["fights"] if f["result"]) >= 12


def test_event_dated_today_without_results_stays_upcoming(parse_one):
    ev = parse_one("one-friday-fights-183", today="2026-12-18")
    assert ev["status"] == "upcoming"
    assert not any(f["result"] for f in ev["fights"])


# ── who fights whom ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", ALL)
def test_bout_names_and_order(parse_one, slug):
    """A is the left-hand fighter on the page, B the right-hand one; fight keys
    are built from these names in this order."""
    got = [(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in parse_one(slug)["fights"]]
    want = [(b[1], b[3]) for b in truth.BOUTS[slug]]
    if slug == "one-friday-fights-181":  # the No Contest bout is bug A2, tested below
        got, want = got[:NC_BOUT] + got[NC_BOUT + 1:], want[:NC_BOUT] + want[NC_BOUT + 1:]
    assert got == want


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
    want = [expected_result(b[5]) for b in truth.BOUTS[slug]]
    if slug == "one-friday-fights-181":
        got, want = got[:NC_BOUT] + got[NC_BOUT + 1:], want[:NC_BOUT] + want[NC_BOUT + 1:]
    assert got == want


def test_every_bout_with_a_winner_on_the_page_has_a_result(parse_one):
    """...and no other bout is given a winner. (FF181's thirteenth bout was
    a No Contest; what it should get is bug A2, below.)"""
    counts = {slug: sum(1 for f in parse_one(slug)["fights"] if (f["result"] or {}).get("winner") in ("a", "b"))
              for slug in truth.FINISHED}
    assert counts == {"one-friday-fights-181": 12, "one-friday-fights-182": 14, "one-samurai-6": 7}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="A2: the No Contest bout on FF181 gets no result at all")
def test_every_bout_on_a_finished_page_has_a_result(parse_one):
    counts = {slug: sum(1 for f in parse_one(slug)["fights"] if f["result"]) for slug in truth.FINISHED}
    assert counts == {"one-friday-fights-181": 13, "one-friday-fights-182": 14, "one-samurai-6": 7}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="A2: the 'No Contest' sticker is mixed case, RESULT_MARK only matches "
                   "upper case, so the sticker text becomes both fighters' names and the bout gets no result")
def test_no_contest_bout_keeps_its_fighters_and_gets_a_result(parse_one):
    f = parse_one("one-friday-fights-181")["fights"][NC_BOUT]
    assert (f["fighter_a"]["name"], f["fighter_b"]["name"]) == ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
    assert f["result"] is not None
    # 'draw' is today's convention for a NO CONTEST marker, 'void' the one
    # for a cancelled bout. settle_all() refunds signed-in players for
    # either; guests only for 'void' (bug G1) — whether guests get their
    # stake back for this bout is tested in test_guest_settlement.py.
    assert f["result"]["winner"] in ("draw", "void")
    assert f["result"]["method"] == "No Contest"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="A2: no fighter on a results page may be named after a result sticker")
def test_no_fighter_is_named_after_a_sticker(parse_one):
    names = [f[s]["name"] for f in parse_one("one-friday-fights-181")["fights"] for s in ("fighter_a", "fighter_b")]
    assert [n for n in names if "No Contest" in n] == []


# ── bout labels ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("slug", ["one-friday-fights-181", "one-friday-fights-182", "onefightnight50"])
def test_labels_and_disciplines(parse_one, slug):
    got = [(f["label"], f["discipline"]) for f in parse_one(slug)["fights"]]
    assert got == [(b[0], truth.discipline(b[0])) for b in truth.BOUTS[slug]]


@pytest.mark.parametrize("slug,first_catchweight", [("one-samurai-6", 5), ("one-friday-fights-183", 13)])
def test_labels_before_a_catchweight_bout(parse_one, slug, first_catchweight):
    """Labels are matched to bouts by position; they're right up to the first
    catchweight bout ("105 LBS Kickboxing"), which the label finder skips."""
    got = [(f["label"], f["discipline"]) for f in parse_one(slug)["fights"]][:first_catchweight]
    assert got == [(b[0], truth.discipline(b[0])) for b in truth.BOUTS[slug]][:first_catchweight]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="L1 (found while building the harness, not in the original bug list): "
                   "labels are paired with bouts by position and a catchweight label ('105 LBS Kickboxing') "
                   "isn't recognised, so every later bout takes the next bout's label and discipline")
@pytest.mark.parametrize("slug", ["one-samurai-6", "one-friday-fights-183"])
def test_catchweight_bout_keeps_labels_aligned(parse_one, slug):
    got = [(f["label"], f["discipline"]) for f in parse_one(slug)["fights"]]
    assert got == [(b[0], truth.discipline(b[0])) for b in truth.BOUTS[slug]]
