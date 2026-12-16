"""
The Discord feed and the preview pages, now that the data files hold more
than before:

  * every card for 14 days after its day (UFC cards used to leave after two
    newer ones had finished) — the feed must not post two weeks of old
    results, or announce a card again;
  * bouts that are off the card for now, cancelled bouts, and a cancelled
    bout next to its re-listed self (scraper/off_card.py) — none of them is
    a bout "on this week's card".

discord_feed.pick_cards() / pick_results() (the feed's selection rules) are
called in-process on event lists; the 14-day test runs the feed's main()
with Discord replaced by test_discord_feed.FakeDiscord. Nothing is posted
anywhere.
"""
import copy
from datetime import date, timedelta

import pytest

import discord_feed as feed
import generate_previews as gp
from test_discord_feed import HOOK_A, HOOK_B, discord, run, summary  # noqa: F401  (discord, run are fixtures)

VOID = {"winner": "void", "method": "Cancelled", "round": None}
TODAY = date(2026, 12, 14)


@pytest.fixture
def two_weeks(parse_one, parse_ufc):
    """Both data files as they stand on 2026-12-14 with every card of the
    last 14 days in them, read from the saved pages: two ONE cards to come,
    and five finished cards 2 to 12 days old."""
    one = [parse_one(slug, "2026-12-14") for slug in ("one-friday-fights-183", "onefightnight50", "one-friday-fights-182",
                                                     "one-friday-fights-181", "one-samurai-6")]
    ufc = [parse_ufc(key, "2026-12-14T10:00:00+00:00") for key in ("20261212", "20261205")]
    events = [{**ev, "promotion": "ONE"} for ev in one] + ufc
    assert sorted((TODAY - date.fromisoformat(e["date"])).days for e in events if e["status"] == "completed") == [2, 3, 9, 10, 12]
    return events


def names(events):
    return [feed.event_title(e) for e in events]


def test_only_this_weeks_cards_are_announced_from_a_14_day_file(two_weeks):
    cards = feed.pick_cards(two_weeks, {"posted": {}}, TODAY)
    assert names(cards) == ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"]


def test_only_fresh_results_are_posted_from_a_14_day_file(two_weeks):
    """Even with nothing remembered as posted (the state file lost), only
    the cards of the last four days are posted — not the 9, 10 and 12 day
    old ones that are in the file too."""
    results = feed.pick_results(two_weeks, {"posted": {}}, TODAY)
    assert names(results) == ["ONE Friday Fights 182 & The Inner Circle 42", "UFC 335: Oliveira vs. Lopes"]


def test_nothing_is_posted_twice_while_a_card_sits_in_the_file_for_14_days(two_weeks, run, discord):
    """Day by day until every card has left, through the feed's real run
    (main(), its memory per webhook; Discord itself is FakeDiscord): what
    was posted to a webhook once is never posted to it again, and no card
    older than four days is ever posted. A second webhook added on the
    second day gets this week's cards once, and no old results."""
    for day in range(0, 16):
        today = TODAY + timedelta(days=day)
        in_file = [e for e in two_weeks if (today - date.fromisoformat(e["date"])).days <= 14]
        run.data(one=[e for e in in_file if e["promotion"] == "ONE"], ufc=[e for e in in_file if e["promotion"] == "UFC"])
        hooks = (HOOK_A,) if day == 0 else (HOOK_A, HOOK_B)
        code, _said = run(today.isoformat(), hooks=hooks, now=f"{today.isoformat()}T10:30:00+00:00")
        assert code == 0
    this_week = ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"]
    fresh = ["ONE Friday Fights 182 & The Inner Circle 42", "UFC 335: Oliveira vs. Lopes"]
    assert summary(discord, HOOK_A) == [("cards", this_week), ("results", fresh)]
    assert summary(discord, HOOK_B) == [("cards", this_week)]
    sent = run.state()["sent"]
    assert sorted(v["title"] for k, v in sent.items() if k.startswith("card:")) == sorted(this_week)
    assert sorted(v["title"] for k, v in sent.items() if k.startswith("results:")) == sorted(fresh)


def test_a_late_result_on_an_old_card_is_not_posted(two_weeks):
    """A card kept for 14 days so a late result can arrive: when it does, on
    day 10, the players are paid — but the feed doesn't post the card again."""
    old = next(e for e in two_weeks if e["name"].startswith("ONE Friday Fights 181"))
    state = {"posted": {}}
    assert old not in feed.pick_results(two_weeks, state, TODAY)
    old["fights"][0]["result"] = {"winner": "b", "method": "Decision", "round": 3}
    assert old not in feed.pick_results(two_weeks, state, TODAY)


# ── bouts that are kept in the file but are not on the card ─────────────────

def upcoming(two_weeks):
    return copy.deepcopy(next(e for e in two_weeks if e["name"] == "ONE Fight Night 50"))


def test_the_cards_post_lists_only_bouts_that_are_on_the_card(two_weeks):
    ev = upcoming(two_weeks)
    ev["fights"][1]["missing"] = {"since": "2026-12-13T10:00:00Z", "reads": 1}      # off the card for now
    ev["fights"][2]["result"] = dict(VOID)                                         # cancelled
    text = feed.cards_embed([ev], "https://pickafight.now/")["description"]
    assert "· 7 bouts" in text
    assert "Diogo Reis" not in text and "Suablack Tor Pran49" not in text
    assert "Ricardo Bravo" in text and "Antonio Cesar" in text


def test_a_card_with_no_bout_on_it_is_not_announced(two_weeks):
    called_off = upcoming(two_weeks)
    for f in called_off["fights"]:
        f["result"] = dict(VOID)
    off_schedule = upcoming(two_weeks)
    off_schedule["unlisted"] = {"since": "2026-12-13T10:00:00Z", "reads": 1}
    assert feed.pick_cards([called_off], {"posted": {}}, TODAY) == []
    assert feed.pick_cards([off_schedule], {"posted": {}}, TODAY) == []
    assert feed.pick_cards([upcoming(two_weeks)], {"posted": {}}, TODAY) != []


def test_a_card_that_was_called_off_has_no_results_to_post(two_weeks):
    ev = upcoming(two_weeks)
    ev.update(status="completed", date="2026-12-12")
    for f in ev["fights"]:
        f["result"] = dict(VOID)
    assert feed.pick_results([ev], {"posted": {}}, TODAY) == []
    ev["fights"][0]["result"] = {"winner": "a", "method": "Decision", "round": 3}    # one bout was fought after all
    assert feed.pick_results([ev], {"posted": {}}, TODAY) == [ev]


def test_the_results_post_does_not_list_a_relisted_bout_twice(two_weeks):
    ev = upcoming(two_weeks)
    ev.update(status="completed", date="2026-12-12")
    for f in ev["fights"]:
        f["result"] = {"winner": "a", "method": "Decision", "round": 3}
    twin = copy.deepcopy(ev["fights"][0])
    twin.update(result=dict(VOID), relisted=True, key="foldkey")
    ev["fights"] = ev["fights"][:3] + [twin]
    text = feed.results_embed([ev], {}, "https://pickafight.now/")["description"]
    assert text.count("Ricardo Bravo") == 1 and "cancelled" not in text


# ── preview pages ───────────────────────────────────────────────────────────

def test_a_preview_page_says_when_a_bout_is_off_the_card_for_now():
    fight = {"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": None,
             "missing": {"since": "2026-12-13T10:00:00Z", "reads": 1}}
    assert gp.result_line(fight).strip() == '<div class="result-badge">Off the card for now</div>'
    assert gp.result_line({**fight, "result": dict(VOID)}).strip() == '<div class="result-badge">Bout cancelled</div>'
    del fight["missing"]
    assert gp.result_line(fight) == ""
    # every open bout of a card that is off the schedule says so too
    assert "Off the card for now" in gp.result_line(fight, {"unlisted": {"since": "2026-12-13T10:00:00Z", "reads": 1}})


def test_the_preview_page_of_a_card_that_is_off_the_schedule_says_so_on_every_open_bout(two_weeks):
    ev = upcoming(two_weeks)
    assert "Off the card for now" not in gp.build_preview_html(ev, 0)
    ev["unlisted"] = {"since": "2026-12-13T10:00:00Z", "reads": 1}
    assert gp.build_preview_html(ev, 0).count("Off the card for now") == 9 and gp.featured_fights(ev) == []


def test_a_preview_page_lists_a_relisted_bout_once_and_features_only_bouts_on_the_card(two_weeks):
    ev = upcoming(two_weeks)
    twin = copy.deepcopy(ev["fights"][0])
    twin.update(result=dict(VOID), relisted=True, key="foldkey")
    ev["fights"].append(twin)
    assert len(gp.shown_fights(ev)) == 9 and twin not in gp.shown_fights(ev)
    page = gp.build_preview_html(ev, 0)
    assert page.count('<div class="fight-card') == 9 and "9 Bouts" in page and "Bout cancelled" not in page
    # the main event goes off the card: the next two bouts get the matchup pages
    ev["fights"][0]["missing"] = {"since": "2026-12-13T10:00:00Z", "reads": 1}
    assert gp.featured_fights(ev) == ev["fights"][1:3]
    assert "Off the card for now" in gp.build_preview_html(ev, 0)
    # a bout cancelled without coming back is still shown, as cancelled
    ev["fights"][1]["result"] = dict(VOID)
    assert ev["fights"][1] in gp.shown_fights(ev) and gp.featured_fights(ev) == ev["fights"][2:4]
