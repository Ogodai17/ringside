"""
What a visitor who is NOT signed in gets for their picks: resolveResults() in
templates/index.html, run as written (see guest_side.py; needs Node).

Picks are settled in two places. Signed-in picks: settle_all() in
supabase/setup.sql, which gives the stake back on every market when the
result's winner is 'void' OR 'draw'. Guest picks: the site's own code in the
browser, which has to do the same — a guest's pick is settled once, in their
own browser, and can't be settled again afterwards. (Until the scrapers
started reporting draws and No Contests it gave the stake back only for
'void': bug G1.)

Each pick below stakes 100 from a balance of 5000.
"""
import json

import pytest

import scrape_ufc
import guest_side as guest
from guest_side import START_BALANCE, STAKE, pick
from saved import ROOT, load_espn

A, B = "Tang Kai", "Enkh-Orgil Baatarkhuu"
LOST_ALL = START_BALANCE - 10 * STAKE        # every_market() makes ten picks


def card(result, promotion="ONE", label="Featherweight MMA", odds=(1.59, 2.31)):
    fight = {"label": label, "discipline": "mma", "fighter_a": {"name": A}, "fighter_b": {"name": B},
             "odds": list(odds), "result": result}
    event = {"name": "ONE Friday Fights 182 & The Inner Circle 42", "promotion": promotion, "fights": [fight]}
    return event, fight


def settle_all_markets(result, **card_extra):
    event, fight = card(result, **card_extra)
    settled = guest.settle(event, fight, guest.every_market(fight))
    return guest.outcomes(settled), settled["balance"]


# ── results with a winner: how each market settles today ────────────────────

def test_knockout_in_round_two():
    got, balance = settle_all_markets({"winner": "a", "method": "KO/TKO", "round": 2})
    assert got == {
        ("winner", A): "won", ("winner", B): "lost",
        ("method", "KO/TKO"): "won", ("method", "Submission"): "lost", ("method", "Decision"): "lost",
        ("round", "Rd 1"): "lost", ("round", "Rd 2"): "won", ("round", "Rd 3"): "lost",
        ("distance", "Goes the distance"): "lost", ("distance", "Doesn't go the distance"): "won",
    }
    assert balance == LOST_ALL + 4 * 200       # four winning picks at odds 2.0


def test_decision():
    got, _ = settle_all_markets({"winner": "b", "method": "Decision", "round": 3})
    assert got == {
        ("winner", A): "lost", ("winner", B): "won",
        ("method", "KO/TKO"): "lost", ("method", "Submission"): "lost", ("method", "Decision"): "won",
        ("round", "Rd 1"): "lost", ("round", "Rd 2"): "lost", ("round", "Rd 3"): "lost",
        ("distance", "Goes the distance"): "won", ("distance", "Doesn't go the distance"): "lost",
    }


def test_ufc_decision_has_no_round_and_says_it_was_not_a_finish():
    got, _ = settle_all_markets({"winner": "a", "method": "Decision", "round": None, "finish": False}, promotion="UFC")
    assert got[("winner", A)] == "won" and got[("method", "Decision")] == "won"
    assert got[("distance", "Goes the distance")] == "won"
    assert [got[("round", f"Rd {n}")] for n in (1, 2, 3)] == ["lost"] * 3


def test_ufc_finish_of_unknown_type_refunds_method_picks_only():
    """What scrape_ufc.py writes for a finish whose method ESPN doesn't name
    (every finish, before N1 was fixed) and scrape.py for a disqualification:
    the round is known, KO or submission is not."""
    got, balance = settle_all_markets({"winner": "b", "method": None, "round": 1, "finish": True}, promotion="UFC")
    assert got == {
        ("winner", A): "lost", ("winner", B): "won",
        ("method", "KO/TKO"): "void", ("method", "Submission"): "void", ("method", "Decision"): "void",
        ("round", "Rd 1"): "won", ("round", "Rd 2"): "lost", ("round", "Rd 3"): "lost",
        ("distance", "Goes the distance"): "lost", ("distance", "Doesn't go the distance"): "won",
    }
    assert balance == LOST_ALL + 3 * 200 + 3 * STAKE


def test_winner_known_but_nothing_else_settles_winner_picks_only():
    got, _ = settle_all_markets({"winner": "a", "method": None, "round": None})
    assert got[("winner", A)] == "won" and got[("winner", B)] == "lost"
    assert {v for (market, _), v in got.items() if market != "winner"} == {"pending"}


def test_a_win_pays_stake_times_odds_rounded_down():
    event, fight = card({"winner": "a", "method": "Decision", "round": 3})
    settled = guest.settle(event, fight, [pick("winner", A, odds=1.59), pick("winner", B, odds=2.31)])
    assert [(b["result"], b["payout"]) for b in settled["bets"]] == [("won", 159), ("lost", 0)]
    assert settled["balance"] == START_BALANCE - 2 * STAKE + 159


# ── no result, cancelled, signed in ─────────────────────────────────────────

def test_bout_without_a_result_stays_pending():
    got, balance = settle_all_markets(None)
    assert set(got.values()) == {"pending"} and balance == LOST_ALL


def test_cancelled_bout_gives_every_stake_back():
    """winner 'void' is what scrape.mark_cancelled() writes for a bout that
    never happened — the one no-winner result both settlement paths refund."""
    got, balance = settle_all_markets({"winner": "void", "method": "Cancelled", "round": None})
    assert set(got.values()) == {"void"} and balance == START_BALANCE


def test_signed_in_visitors_are_left_to_the_server():
    event, fight = card({"winner": "a", "method": "KO/TKO", "round": 2})
    settled = guest.settle(event, fight, guest.every_market(fight), signed_in=True)
    assert set(guest.outcomes(settled).values()) == {"pending"}


# ── G1: a draw or a No Contest must give guests their stake back too ────────

# G1 as it was: resolveResults() refunded only winner 'void'. For winner 'draw'
# — which is how the scrapers report both a draw and a No Contest — it marked
# winner picks lost, and when the method was 'No Contest' or the bout was
# flagged as a finish it paid "Doesn't go the distance" / the round as a win.

DRAWN = {
    "ONE draw sticker": {"winner": "draw", "method": "Draw", "round": 3},
    "ONE NO CONTEST marker": {"winner": "draw", "method": "No Contest", "round": None},
    "UFC draw": {"winner": "draw", "method": "Draw", "round": 3, "finish": False},
    "UFC no contest": {"winner": "draw", "method": "No Contest", "round": 2, "finish": True},
    "stopped early with no winner": {"winner": "draw", "method": None, "round": 2, "finish": True},
    "went the distance with no winner": {"winner": "draw", "method": None, "round": None, "finish": False},
}


def test_drawn_shapes_are_what_the_scrapers_write(parse_one, parse_ufc):
    """The first four DRAWN shapes are how the scrapers report a draw / No
    Contest (winner 'draw' plus the method) — the ones for the three real
    no-winner bouts in the saved pages exactly; the last two are shapes a
    scraper could have written instead."""
    import scrape
    assert parse_one("one-friday-fights-181")["fights"][5]["result"] == DRAWN["ONE NO CONTEST marker"]
    ufc = {(f["fighter_a"]["name"], f["fighter_b"]["name"]): f["result"]
           for key in ("20261114", "20261212") for f in parse_ufc(key)["fights"]}
    assert ufc[("Uroš Medić", "Kevin Holland")] == DRAWN["UFC draw"]
    assert ufc[("Chase Hooper", "Chris Padilla")] == DRAWN["UFC no contest"]

    def said(result):
        return result["winner"], result["method"]
    a, b = {"_slug": "a"}, {"_slug": "b"}
    for text, shape in (("DRAW Majority Draw (R3) MD (R3)", "ONE draw sticker"), ("NO CONTEST NC", "ONE NO CONTEST marker")):
        mark = {"outcome": scrape.RESULT_MARK.match(text).group(1), "text": text}
        assert said(scrape.result_from_marks(a, b, {"a": mark, "b": mark})) == said(DRAWN[shape])
    comp = next(c for c in load_espn("20261114")["events"][0]["competitions"] if c["id"] == "401922640")
    comp["status"]["result"] = {"name": "Draw", "displayName": "Draw"}
    assert said(scrape_ufc.parse_bout(comp, 1)["result"]) == said(DRAWN["UFC draw"])


@pytest.mark.parametrize("shape", list(DRAWN))
def test_draw_or_no_contest_gives_guests_every_stake_back(shape):
    got, balance = settle_all_markets(DRAWN[shape])
    assert set(got.values()) == {"void"}
    assert balance == START_BALANCE


# ── the real no-winner bouts in the saved pages, start to finish ────────────
# scraper output -> the site's settlement. The scrapers report all three as
# winner 'draw' (A2 / A4), which settle_all() refunds for signed-in players
# and resolveResults() for guests.

def refunded_in_full(event, fight):
    settled = guest.settle(event, fight, guest.every_market(fight))
    return set(guest.outcomes(settled).values()) == {"void"} and settled["balance"] == START_BALANCE


def test_guest_picks_on_the_ff181_no_contest_are_refunded(parse_one):
    event = parse_one("one-friday-fights-181")
    assert refunded_in_full(event, event["fights"][5])


@pytest.mark.parametrize("data_file,promotion", [("events.json", "ONE"), ("ufc_events.json", "UFC")])
def test_every_no_winner_result_in_the_data_files_refunds_guests(data_file, promotion):
    """The data files are published as they are committed, and a guest's
    browser settles against them the moment the site loads. So whatever
    no-winner result sits in data/ right now has to give every stake back
    with the site's code as it is in this same commit. (When this was
    written that was FF181's No Contest, restored by hand in the change that
    taught the scrapers to report one; the files move on with every scrape,
    so no bout is named here.)"""
    events = json.loads((ROOT / "data" / data_file).read_text(encoding="utf-8"))["events"]
    for ev in events:
        for fight in ev["fights"]:
            if (fight.get("result") or {}).get("winner") in ("draw", "void"):
                assert refunded_in_full({**ev, "promotion": ev.get("promotion") or promotion}, fight), (
                    ev["name"], fight["fighter_a"]["name"], fight["result"])


@pytest.mark.parametrize("card_key,a,b", [
    ("20261212", "Chase Hooper", "Chris Padilla"),       # stopped in round 2, no winner
    ("20261114", "Uroš Medić", "Kevin Holland"),         # three full rounds, no winner
])
def test_guest_picks_on_a_ufc_bout_with_no_winner_are_refunded(parse_ufc, card_key, a, b):
    event = parse_ufc(card_key)
    fight = next(f for f in event["fights"] if (f["fighter_a"]["name"], f["fighter_b"]["name"]) == (a, b))
    assert refunded_in_full(event, fight)


def test_guest_picks_on_a_real_card_settle_against_the_scraped_result(parse_ufc):
    """The whole path on a bout that did have a winner: Oliveira v Lopes,
    UFC 335, Lopes by knockout in round 1. Method picks are settled, not
    refunded, now that the scraper reads the method (N1)."""
    event = parse_ufc("20261212")
    fight = event["fights"][0]
    assert (fight["fighter_a"]["name"], fight["fighter_b"]["name"]) == ("Charles Oliveira", "Diego Lopes")
    got = guest.outcomes(guest.settle(event, fight, guest.every_market(fight)))
    assert got[("winner", "Diego Lopes")] == "won" and got[("winner", "Charles Oliveira")] == "lost"
    assert got[("round", "Rd 1")] == "won" and got[("distance", "Doesn't go the distance")] == "won"
    assert (got[("method", "KO/TKO")], got[("method", "Submission")], got[("method", "Decision")]) == ("won", "lost", "lost")


@pytest.mark.parametrize("slug", ["one-friday-fights-181", "one-friday-fights-182", "one-samurai-6"])
def test_explicit_finish_on_one_results_settles_guests_exactly_as_before(parse_one, slug):
    """The ONE scraper now writes "finish" next to the method. For every
    result on the saved pages the site's own code settles all ten markets
    the same with the field as without it."""
    event = parse_one(slug)
    for fight in event["fights"]:
        if fight["result"]["winner"] not in ("a", "b"):
            continue
        assert fight["result"]["finish"] is (fight["result"]["method"] != "Decision")
        before = dict(fight, result={k: v for k, v in fight["result"].items() if k != "finish"})
        with_field = guest.settle(event, fight, guest.every_market(fight))
        without = guest.settle(event, before, guest.every_market(before))
        assert guest.outcomes(with_field) == guest.outcomes(without)
        assert with_field["balance"] == without["balance"]


def test_one_disqualification_settles_like_a_finish_of_unknown_type():
    """What scrape.py writes for a "WIN Disqualification (R2)" sticker:
    stopped early, no method anyone could have picked."""
    got, balance = settle_all_markets({"winner": "a", "method": None, "round": 2, "finish": True})
    assert got == {
        ("winner", A): "won", ("winner", B): "lost",
        ("method", "KO/TKO"): "void", ("method", "Submission"): "void", ("method", "Decision"): "void",
        ("round", "Rd 1"): "lost", ("round", "Rd 2"): "won", ("round", "Rd 3"): "lost",
        ("distance", "Goes the distance"): "lost", ("distance", "Doesn't go the distance"): "won",
    }
    assert balance == LOST_ALL + 3 * 200 + 3 * STAKE


# ── the helper itself ───────────────────────────────────────────────────────

# ── a winner pick stays on its fighter when the name on screen changes ──────
# A guest's winner pick is saved in the browser as the fighter's NAME as it
# was shown that day. The data files now show the page's current spelling
# and list the earlier ones in "was", and new picks also remember the side.

RESPELLED = "Enkh-Orgil Baatarkhuu"
EARLIER = "Enkh Orgil Bataarkhuu"


def respelled_card(winner):
    event, fight = card({"winner": winner, "method": "Decision", "round": 3})
    fight["fighter_b"] = {"name": RESPELLED, "was": [EARLIER]}
    return event, fight


@pytest.mark.parametrize("winner,want", [("b", "won"), ("a", "lost")])
def test_a_pick_made_under_an_earlier_spelling_is_still_a_pick_on_that_fighter(winner, want):
    event, fight = respelled_card(winner)
    settled = guest.settle(event, fight, [pick("winner", EARLIER, odds=2.31)])
    assert [b["result"] for b in settled["bets"]] == [want]
    assert settled["balance"] == START_BALANCE - STAKE + (int(STAKE * 2.31) if want == "won" else 0)


def test_a_pick_under_the_current_spelling_settles_as_always():
    event, fight = respelled_card("b")
    got = guest.outcomes(guest.settle(event, fight, [pick("winner", RESPELLED), pick("winner", A)]))
    assert got == {("winner", RESPELLED): "won", ("winner", A): "lost"}


def test_a_new_pick_remembers_its_side_and_needs_no_name_at_all():
    event, fight = card({"winner": "b", "method": "Decision", "round": 3})
    picks = [{**pick("winner", "a name from long ago"), "side": "b"}, {**pick("winner", "another old name"), "side": "a"}]
    settled = guest.settle(event, fight, picks)
    assert [b["result"] for b in settled["bets"]] == ["won", "lost"]


def test_a_winner_pick_on_a_name_nobody_has_is_left_open_not_called_lost():
    """Before, any name that wasn't the winner's lost. A name that is neither
    fighter's (in any spelling we know) can't be judged: the stake stays put."""
    event, fight = respelled_card("b")
    settled = guest.settle(event, fight, [pick("winner", "Somebody Else"), pick("method", "Decision")])
    assert guest.outcomes(settled) == {("winner", "Somebody Else"): "pending", ("method", "Decision"): "won"}


def test_the_site_marks_which_side_a_new_winner_pick_is_on():
    source = guest.TEMPLATE.read_text(encoding="utf-8")
    assert "side:side==='A'?'a':'b'" in guest.js_function("selectWinner", source)


def test_moving_a_guest_pick_to_an_account_keeps_it_on_its_fighter():
    """toServerPick() turns a guest's pick into what the database stores
    ('a' or 'b'). It used to send 'b' for any name that wasn't A's."""
    event, fight = respelled_card(None)
    fight["result"] = None
    key = guest.sync_db.key_of("ONE", event["name"], fight)
    bets = [{**pick("winner", name), "fightId": key} for name in (A, RESPELLED, EARLIER, "Somebody Else")]
    bets.append({**pick("winner", "an old name"), "fightId": key, "side": "a"})
    sent = guest.site_view([event], bets)["server"]
    assert sent == [{"market": "winner", "selection": "a"}, {"market": "winner", "selection": "b"},
                    {"market": "winner", "selection": "b"}, None, {"market": "winner", "selection": "a"}]


def test_site_functions_are_found_in_the_template():
    source = guest.TEMPLATE.read_text(encoding="utf-8")
    for name in guest.FUNCTIONS:
        text = guest.js_function(name, source)
        assert text.startswith(f"function {name}(") and text.endswith("}")
    # the rules moved out of resolveResults() into judgeBet(), which the
    # first settlement and a correction share
    assert "r.winner==='void'" in guest.js_function("judgeBet", source)
    assert "judgeBet(" in guest.js_function("resolveResults", source) and "judgeBet(" in guest.js_function("correctBet", source)
    assert "resolveResults" not in guest.js_function("payoutFor", source)
