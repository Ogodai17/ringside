"""
A guest's saved pick when the result it was settled on is corrected later:
correctBet() in templates/index.html, run as written in Node (guest_side.py).

The same rules as for signed-in picks (settle_all in supabase/setup.sql):
within 14 days of the card's start the pick is settled again on the new
result with the same rules (judgeBet); the balance moves by the new payout
minus what the pick has really paid, never below 0; a cancelled bout and a
result that lost something it knew change nothing. Unlike the database
there is no 12-hour wait: a guest's balance lives in their own browser and
the data file changes a few times a day at most.

Each pick stakes 100 at odds 2.0.
"""
import copy

import pytest

import guest_side as guest
import sync_db
from guest_side import STAKE, pick

A, B = "Efe Caliskan", "Fuga Onodera"
DAY = "2026-12-10"
SOON = "2026-12-12T10:00:00Z"            # two days after the card

RESULTS = {
    "KO in round 2":          {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True},
    "submission in round 1":  {"winner": "b", "method": "Submission", "round": 1, "finish": True},
    "decision (ONE)":         {"winner": "b", "method": "Decision", "round": 3},
    "decision (UFC)":         {"winner": "a", "method": "Decision", "finish": False},
    "finish of unknown type": {"winner": "b", "method": None, "round": 1, "finish": True},
    "draw":                   {"winner": "draw", "method": "Draw", "round": 3},
    "no contest":             {"winner": "draw", "method": "No Contest", "round": 2},
}


def event(result, day=DAY):
    fight = {"label": "Flyweight Muay Thai", "discipline": "mma", "fighter_a": {"name": A},
             "fighter_b": {"name": B}, "odds": [2.0, 2.0], "result": copy.deepcopy(result)}
    return {"name": "ONE Friday Fights 180", "promotion": "ONE", "date": day, "fights": [fight]}


def new_bets(ev):
    fight = ev["fights"][0]
    key = sync_db.key_of("ONE", ev["name"], fight)
    return [{**p, "fightId": key, "label": f"{A} vs {B}", "stake": STAKE, "result": "pending"}
            for p in guest.every_market(fight)]


def first_visit(result, balance=4000, now=SOON):
    ev = event(result)
    return guest.visit([ev], new_bets(ev), balance, now)


def again(state, result, now=SOON, balance=None):
    return guest.visit([event(result)], state["bets"], state["balance"] if balance is None else balance, now)


def view(state):
    return [(b["result"], b["payout"]) for b in state["bets"]]


@pytest.mark.parametrize("first,then", [(a, b) for a in RESULTS for b in RESULTS if a != b])
def test_a_corrected_result_leaves_every_pick_as_if_it_had_come_first(first, then):
    settled = first_visit(RESULTS[first])
    corrected = again(settled, RESULTS[then])
    if then == "finish of unknown type":
        # the method it knew is gone: a hiccup, not a correction
        assert view(corrected) == view(settled) and corrected["balance"] == settled["balance"]
        return
    straight = first_visit(RESULTS[then])
    assert view(corrected) == view(straight)
    assert corrected["balance"] == straight["balance"]
    assert all(b["paid"] == b["payout"] for b in corrected["bets"])
    # and the next visit changes nothing
    assert again(corrected, RESULTS[then]) == corrected


def test_the_ff180_winner_swap():
    settled = first_visit({"winner": "b", "method": "KO/TKO", "round": 2})
    assert view(settled)[:2] == [("lost", 0), ("won", 200)]
    corrected = again(settled, {"winner": "a", "method": "KO/TKO", "round": 2})
    assert view(corrected)[:2] == [("won", 200), ("lost", 0)]
    assert corrected["balance"] == settled["balance"]          # one pick won 200, the other gave 200 back
    assert all("corrected" in b for b in corrected["bets"][:2])
    assert "corrected" not in corrected["bets"][2]              # the KO pick was right either way


def test_winnings_already_spent_are_taken_back_down_to_zero_and_a_flip_never_pays_twice():
    a_wins, b_wins = {"winner": "a", "method": "Decision", "round": 3}, {"winner": "b", "method": "Decision", "round": 3}
    ev = event(a_wins)
    settled = guest.visit([ev], new_bets(ev)[:1], 0, SOON)          # one pick: Caliskan to win
    assert settled["balance"] == 200
    lost = again(settled, b_wins, balance=50)                        # 150 of it spent on other picks
    assert lost["balance"] == 0
    assert (lost["bets"][0]["result"], lost["bets"][0]["paid"]) == ("lost", 150)   # 50 of its 200 taken back
    back = again(lost, a_wins)
    assert back["balance"] == 50 and back["bets"][0]["paid"] == 200  # only what was really taken
    again_lost = again(back, b_wins)
    assert again_lost["balance"] == 0 and again_lost["bets"][0]["paid"] == 150


def test_a_pick_refunded_because_the_bout_was_cancelled_stays_refunded():
    cancelled = {"winner": "void", "method": "Cancelled"}
    settled = first_visit(cancelled)
    assert set(view(settled)) == {("void", STAKE)}
    assert again(settled, RESULTS["KO in round 2"]) == settled


def test_a_real_result_that_becomes_a_cancellation_changes_nothing():
    settled = first_visit(RESULTS["KO in round 2"])
    assert again(settled, {"winner": "void", "method": "Cancelled"}) == settled


@pytest.mark.parametrize("now,corrected", [("2026-12-23T23:00:00Z", True),     # 13 days 23 hours after the start
                                           ("2026-12-24T01:00:00Z", False)])   # 14 days 1 hour after
def test_only_within_14_days_of_the_card(now, corrected):
    settled = first_visit(RESULTS["decision (ONE)"])
    after = again(settled, RESULTS["KO in round 2"], now=now)
    assert (after != settled) is corrected


def test_a_card_without_a_date_is_never_corrected():
    ev = event(RESULTS["decision (ONE)"], day=None)
    settled = guest.visit([ev], new_bets(ev), 4000, SOON)
    ev2 = event(RESULTS["KO in round 2"], day=None)
    assert guest.visit([ev2], settled["bets"], settled["balance"], SOON) == settled


@pytest.mark.parametrize("then", [{"winner": "a"}, {"winner": "a", "method": "KO/TKO", "finish": True},
                                  {"winner": "b", "round": 2, "finish": True}])
def test_something_known_that_goes_missing_changes_nothing(then):
    settled = first_visit(RESULTS["KO in round 2"])
    assert again(settled, then) == settled


# ── picks saved before picks remembered their result ────────────────────────

def legacy(state):
    """The same picks as the site saved them before this version."""
    old = copy.deepcopy(state)
    for b in old["bets"]:
        b.pop("judged", None)
        b.pop("paid", None)
    return old


def test_an_old_pick_that_agrees_with_the_result_only_remembers_it():
    settled = first_visit(RESULTS["KO in round 2"])
    after = again(legacy(settled), RESULTS["KO in round 2"])
    assert view(after) == view(settled) and after["balance"] == settled["balance"]
    assert all(b["judged"] for b in after["bets"])


def test_an_old_refund_on_an_unknown_method_is_settled_when_the_method_comes():
    """UFC wrote 'a finish in round 1' without the method; the method picks
    were refunded. The result-reading change fills the method in later."""
    settled = first_visit(RESULTS["finish of unknown type"])
    assert [r for r, _ in view(settled)[2:5]] == ["void"] * 3
    after = again(legacy(settled), {**RESULTS["finish of unknown type"], "method": "Submission"})
    assert view(after)[2:5] == [("lost", 0), ("won", 200), ("lost", 0)]
    assert after["balance"] == settled["balance"] - 3 * STAKE + 200


def test_an_old_pick_on_a_winner_since_corrected_is_settled_again():
    settled = first_visit({"winner": "b", "method": "KO/TKO", "round": 2, "finish": True})
    after = again(legacy(settled), {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True})
    assert view(after)[:2] == [("won", 200), ("lost", 0)]


def test_an_old_method_pick_whose_method_is_no_longer_known_is_left_alone():
    settled = first_visit(RESULTS["KO in round 2"])
    after = again(legacy(settled), {"winner": "a", "round": 2, "finish": True})
    assert view(after)[2:5] == view(settled)[2:5] and after["balance"] == settled["balance"]


def test_an_old_pick_on_a_bout_now_cancelled_is_left_alone():
    settled = first_visit(RESULTS["KO in round 2"])
    after = again(legacy(settled), {"winner": "void", "method": "Cancelled"})
    assert view(after) == view(settled) and after["balance"] == settled["balance"]


def test_a_rematch_under_the_same_key_is_not_a_correction():
    """The same two fighters again on a later card with the same name: the
    site gives the rematch the same key. Its result must not settle the
    pick from the first fight again (the database does the same:
    settled_on_this_fight in supabase/setup.sql)."""
    settled = first_visit(RESULTS["KO in round 2"])                         # a wins
    rematch = guest.visit([event(RESULTS["submission in round 1"], day="2027-01-20")], settled["bets"],
                          settled["balance"], "2027-01-21T10:00:00Z")      # b wins the rematch
    assert view(rematch) == view(settled) and rematch["balance"] == settled["balance"]


def test_a_pick_remembers_when_it_was_first_settled():
    settled = first_visit(RESULTS["KO in round 2"])
    assert {b["settled"] for b in settled["bets"]} == {1797069600000}       # SOON
    corrected = again(settled, RESULTS["submission in round 1"], now="2026-12-13T10:00:00Z")
    assert {b["settled"] for b in corrected["bets"]} == {1797069600000}
    assert view(corrected) == view(first_visit(RESULTS["submission in round 1"]))
