"""
The Discord feed's own test (tests/discord_feed_test.py), which the daily job
runs before it posts anything: when that test fails, nothing is posted in
that run.

It takes a "today" from the data — the day after a finished card — and
expects a results post for that day. A ONE card that was called off (every
bout cancelled, scraper/off_card.py) is marked "completed" the day after its
date like any other, and the feed posts no results for it. With such a card
as the latest finished one the self-test failed, the run turned red and
Discord got nothing, although the feed was right.

The self-test itself starts a small web server and runs the feed as a
program; only the function that chooses the day is run here, together with
the feed's own selection (in-process, nothing is posted).
"""
from datetime import date

import discord_feed as feed
import discord_feed_test as self_test
from saved import ROOT

VOID = {"winner": "void", "method": "Cancelled", "round": None}
WON = {"winner": "a", "method": "Decision", "round": 3}


def fight(a, b, result=None):
    return {"fighter_a": {"name": a}, "fighter_b": {"name": b}, "odds": [1.8, 2.0], "result": result}


def card(name, day, status, *fights, **extra):
    return {"name": name, "promotion": "ONE", "date": day, "status": status, "fights": list(fights), **extra}


FOUGHT = card("ONE Friday Fights 190", "2027-01-08", "completed", fight("A", "B", WON), fight("C", "D", WON))
CALLED_OFF = card("ONE SAMURAI 7", "2027-01-16", "completed", fight("E", "F", VOID), fight("G", "H", VOID),
                  unlisted={"since": "2026-12-14T10:00:00Z", "reads": 3, "cancelled": "2026-12-17T10:00:00Z"})
TO_COME = card("ONE Friday Fights 192", "2027-01-22", "upcoming", fight("I", "J"))


def test_the_day_after_a_called_off_card_has_no_results_to_post():
    """What went wrong: the latest "completed" card is the one that was
    called off. The feed is right to post nothing for it."""
    events = [FOUGHT, CALLED_OFF, TO_COME]
    assert feed.pick_results(events, {"posted": {}}, date(2027, 1, 17)) == []


def test_the_self_test_takes_the_day_after_the_latest_card_that_was_fought():
    events = [FOUGHT, CALLED_OFF, TO_COME]
    today = self_test.day_to_test(events)
    assert today == date(2027, 1, 9)
    assert feed.pick_results(events, {"posted": {}}, today) == [FOUGHT]


def test_a_fought_card_after_the_called_off_one_is_the_one_taken():
    later = card("ONE Friday Fights 191", "2027-01-17", "completed", fight("K", "L", WON), fight("M", "N", VOID))
    assert self_test.day_to_test([FOUGHT, CALLED_OFF, later, TO_COME]) == date(2027, 1, 18)


def test_with_no_fought_card_at_all_the_latest_finished_card_is_taken_as_before():
    assert self_test.day_to_test([CALLED_OFF, TO_COME]) == date(2027, 1, 17)


def test_on_the_data_files_in_the_repository_the_chosen_day_has_results_to_post(monkeypatch):
    monkeypatch.setattr(feed, "ROOT", ROOT)
    events = feed.load_events()
    today = self_test.day_to_test(events)
    assert feed.pick_results(events, {"posted": {}}, today)


def test_the_self_test_uses_it():
    text = (ROOT / "tests" / "discord_feed_test.py").read_text(encoding="utf-8")
    assert "today = day_to_test(events).isoformat()" in text
    assert "max(feed.event_day(e) for e in completed)" not in text
