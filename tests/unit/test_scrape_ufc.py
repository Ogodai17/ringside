"""
scraper/scrape_ufc.py against the real saved ESPN scoreboards.

The clock is pinned (ufc_now) because parse_event() and main() ask what time
it is. Expected values come from truth_ufc.py, read from the JSON
independently of the scraper.

Tests marked xfail(strict=True) describe what the scraper SHOULD do for a
known bug; the fix for that bug removes the marker.
"""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

import market_odds
import odds
import off_card
import scrape_ufc as su
import sync_db
import truth_ufc as truth
from saved import load_espn

CARDS = list(truth.BOUTS)
# A result that says "no winner". settle_all() gives signed-in players their
# stake back for either spelling, and so does the site's own code for guests.
# The tests below check that the scraper REPORTED the bout — the guest side
# of these same bouts is tested in test_guest_settlement.py.
NO_WINNER = ("draw", "void")


def by_names(ev):
    return {(f["fighter_a"]["name"], f["fighter_b"]["name"]): f for f in ev["fights"]}


def competition(key, comp_id):
    return next(c for c in load_espn(key)["events"][0]["competitions"] if c["id"] == comp_id)


def as_scheduled(ev):
    """The same card as ESPN lists it BEFORE fight night: nothing started,
    no winners, no play-by-play. (No upcoming UFC card existed on the day the
    fixtures were saved, so this stands in for one.)"""
    ev = copy.deepcopy(ev)
    scheduled = {"id": "1", "name": "STATUS_SCHEDULED", "state": "pre", "completed": False,
                 "description": "Scheduled", "detail": "Scheduled", "shortDetail": "Scheduled"}
    ev["status"] = {"type": dict(scheduled)}
    for c in ev["competitions"]:
        c["status"] = {"clock": 0.0, "displayClock": "0:00", "period": 0, "type": dict(scheduled)}
        c["details"] = []
        for comp in c["competitors"]:
            comp["winner"] = False
    return ev


# ── event header ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key", CARDS)
def test_event_header(parse_ufc, key):
    ev = parse_ufc(key)
    want = truth.EVENTS[key]
    for field in ("name", "subtitle", "date", "venue", "url"):
        assert ev[field] == want[field], field
    # Picks close at ESPN's time for the event, or at its first bout if ESPN
    # lists that earlier (the Fight Night of 5 December: 15:00 and 14:50).
    first_bout = min(b[1] for b in truth.BOUTS[key]).replace("Z", ":00Z")
    assert ev["start"] == min(want["start"], first_bout)
    assert ev["source_id"] == want["id"]            # ESPN's event number: how the card is found again
    assert ev["status"] == "completed"
    assert ev["promotion"] == "UFC"
    assert ev["fight_count"] == len(ev["fights"]) == len(truth.BOUTS[key])


def test_event_date_is_the_us_eastern_day():
    ev = as_scheduled(load_espn("20261212")["events"][0])
    ev["date"] = "2026-12-13T02:00Z"        # 9pm Saturday in New York
    for c in ev["competitions"]:
        c["date"] = c["startDate"] = "2026-12-13T02:00Z"
    parsed = su.parse_event(ev)
    assert (parsed["date"], parsed["start"]) == ("2026-12-12", "2026-12-13T02:00:00Z")


def test_scheduled_event_is_upcoming_until_12_hours_after_its_start(espn_event, ufc_now):
    ev = as_scheduled(espn_event("20261212"))      # starts 2026-12-12T22:00Z
    ufc_now("2026-12-12T12:00:00+00:00")
    assert su.parse_event(copy.deepcopy(ev))["status"] == "upcoming"
    ufc_now("2026-12-13T09:59:00+00:00")
    assert su.parse_event(copy.deepcopy(ev))["status"] == "upcoming"
    ufc_now("2026-12-13T10:01:00+00:00")
    assert su.parse_event(copy.deepcopy(ev))["status"] == "completed"


def test_scheduled_event_has_no_results(espn_event, ufc_now):
    ufc_now("2026-12-12T12:00:00+00:00")
    ev = su.parse_event(as_scheduled(espn_event("20261212")))
    assert [f["result"] for f in ev["fights"]] == [None] * 13


def test_event_without_bouts_is_skipped(espn_event):
    ev = espn_event("20261212")
    ev["competitions"] = []
    assert su.parse_event(ev) is None


# ── who fights whom ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("key", CARDS)
def test_bouts_and_sides(parse_ufc, key):
    """A is ESPN's competitor with order 1, B order 2 — fight keys are built
    from the names in this order. (Position on the card is not pinned here.)"""
    got = {(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in parse_ufc(key)["fights"]}
    assert got == {(b[4], b[5]) for b in truth.BOUTS[key]}


def test_sides_follow_the_order_field_not_the_list_position():
    comp = competition("20261205", "401933604")
    assert [c["order"] for c in comp["competitors"]] == [2, 1]     # listed B first in the raw feed
    bout = su.parse_bout(comp, 1)
    assert (bout["fighter_a"]["name"], bout["fighter_b"]["name"]) == ("Pavel Andrusca", "Mehemmedeli Osmanli")
    assert bout["result"]["winner"] == "a"


@pytest.mark.parametrize("key", ["20261114", "20261212"])
def test_main_event_is_the_headline_bout(parse_ufc, key):
    first = parse_ufc(key)["fights"][0]
    assert (first["fighter_a"]["name"], first["fighter_b"]["name"]) == truth.EVENTS[key]["main_event"]


def test_main_event_when_the_headline_has_no_dot_after_vs(parse_ufc):
    """U1: ESPN titled this card 'Adesanya vs Kopylov' (no dot). The headline
    bout is still the main event, not the first main-card bout."""
    first = parse_ufc("20261205")["fights"][0]
    assert (first["fighter_a"]["name"], first["fighter_b"]["name"]) == ("Israel Adesanya", "Roman Kopylov")


@pytest.mark.parametrize("headline", ["Pavlovich vs Pereira", "Pavlovich vs. Pereira", "Pavlovich VS Pereira"])
def test_the_headline_names_the_main_event_with_or_without_the_dot(headline):
    """A headline bout that is not ESPN's last-listed one (a card whose main
    event changed late, say) is still found when there is no dot after vs."""
    ev = load_espn("20261212")["events"][0]
    ev["name"] = "UFC 335: " + headline
    first = su.parse_event(ev)["fights"][0]
    assert {first["fighter_a"]["name"], first["fighter_b"]["name"]} == {"Sergei Pavlovich", "Alex Pereira"}
    assert first["main_event"] is True


@pytest.mark.parametrize("headline", ["", "Oliveira vs. Lopes vs. Someone", "Vegas Night", "vs. Lopes"])
def test_a_headline_without_two_names_leaves_the_top_bout_as_the_main_event(headline):
    ev = load_espn("20261212")["events"][0]
    ev["name"] = "UFC 335: " + headline if headline else "UFC 335"
    first = su.parse_event(ev)["fights"][0]
    assert (first["fighter_a"]["name"], first["fighter_b"]["name"]) == ("Charles Oliveira", "Diego Lopes")


@pytest.mark.parametrize("key", CARDS)
def test_the_card_reads_top_down(parse_ufc, key):
    """ESPN lists a card from the bottom up (early prelims first, main event
    last, the bigger bouts later within each part). The site shows it top
    down: main event, then the co-main, … down to the first prelim."""
    got = [(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in parse_ufc(key)["fights"]]
    assert got == [(b[4], b[5]) for b in reversed(truth.BOUTS[key])]


@pytest.mark.parametrize("key,co_main", [("20261114", ("Amanda Nunes", "Kayla Harrison")),
                                         ("20261205", ("Yaroslav Amosov", "Ian Machado Garry")),
                                         ("20261212", ("Sergei Pavlovich", "Alex Pereira"))])
def test_the_second_bout_is_the_co_main_event(parse_ufc, key, co_main):
    second = parse_ufc(key)["fights"][1]
    assert {second["fighter_a"]["name"], second["fighter_b"]["name"]} == set(co_main)
    assert second["label"].endswith("(5 rds)")


@pytest.mark.parametrize("key", CARDS)
def test_fight_shape(parse_ufc, key):
    fights = parse_ufc(key)["fights"]
    assert [f["id"] for f in fights] == list(range(1, len(fights) + 1))
    assert [bool(f.get("main_event")) for f in fights] == [True] + [False] * (len(fights) - 1)
    for f in fights:
        assert f["discipline"] == "mma"
        for side in ("fighter_a", "fighter_b"):
            assert set(f[side]) == {"name", "country", "flag", "record", "profile", "source_id"}
    # ESPN's own numbers for each bout and each athlete, as text
    ids = {(b[4], b[5]): b[0] for b in truth.BOUTS[key]}
    assert {names: f["source_id"] for names, f in by_names({"fights": fights}).items()} == ids
    raw = {c["id"]: {x["athlete"]["displayName"]: x["id"] for x in c["competitors"]}
           for c in load_espn(key)["events"][0]["competitions"]}
    for f in fights:
        for side in ("fighter_a", "fighter_b"):
            assert f[side]["source_id"] == raw[f["source_id"]][f[side]["name"]]


@pytest.mark.parametrize("key", CARDS)
def test_labels(parse_ufc, key):
    fights = by_names(parse_ufc(key))
    assert {names: f["label"] for names, f in fights.items()} == {(b[4], b[5]): truth.label(b) for b in truth.BOUTS[key]}


def test_fighter_details_come_with_the_feed(parse_ufc):
    f = by_names(parse_ufc("20261212"))[("Charles Oliveira", "Diego Lopes")]
    assert f["fighter_a"] == {"name": "Charles Oliveira", "country": "Brazil", "flag": "🇧🇷",
                              "record": "37-12-0", "profile": "", "source_id": "2504169"}
    assert f["fighter_b"]["record"] == "29-8-0"
    assert f["label"] == "Lightweight (5 rds)"


def test_bout_without_two_fighters_is_skipped():
    comp = competition("20261212", "401913649")
    comp["competitors"] = comp["competitors"][:1]
    assert su.parse_bout(comp, 1) is None


# ── results ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key", CARDS)
def test_winners(parse_ufc, key):
    fights = by_names(parse_ufc(key))
    for b in truth.BOUTS[key]:
        if b[6] is not None:
            assert fights[(b[4], b[5])]["result"]["winner"] == b[6], b[0]


@pytest.mark.parametrize("key", CARDS)
def test_bout_that_went_the_distance_is_a_decision(parse_ufc, key):
    """Last scheduled round, 5:00 on the clock, one winner."""
    fights = by_names(parse_ufc(key))
    decisions = [b for b in truth.BOUTS[key] if b[6] and truth.went_the_distance(b)]
    assert decisions
    for b in decisions:
        assert fights[(b[4], b[5])]["result"] == {"winner": b[6], "method": "Decision", "round": None, "finish": False}, b[0]


@pytest.mark.parametrize("key", CARDS)
def test_bout_that_ended_early_is_a_finish_in_that_round(parse_ufc, key):
    fights = by_names(parse_ufc(key))
    finishes = [b for b in truth.BOUTS[key] if b[6] and not truth.went_the_distance(b)]
    assert finishes
    for b in finishes:
        r = fights[(b[4], b[5])]["result"]
        assert (r["winner"], r["round"], r["finish"]) == (b[6], b[7], True), b[0]


def test_every_bout_with_a_winner_in_the_feed_has_a_result(parse_ufc):
    """...and no bout without one is given a winner. (One bout on each of
    UFC 334 and UFC 335 has no winner in the feed; those two are below.)"""
    counts = {key: sum(1 for f in parse_ufc(key)["fights"] if (f["result"] or {}).get("winner") in ("a", "b"))
              for key in CARDS}
    assert counts == {"20261114": 12, "20261205": 14, "20261212": 12}


# ── how a bout ended (N1) ───────────────────────────────────────────────────
# ESPN states it only in competition.details ("Unofficial Winner Kotko" /
# "… Submission" / "… Decision"); status.result is absent and status.type
# says just "Final". Reading the status alone, every finish was stored with
# method None and every method pick on a finish was refunded.

def test_oliveira_v_lopes_is_a_knockout(parse_ufc):
    r = by_names(parse_ufc("20261212"))[("Charles Oliveira", "Diego Lopes")]["result"]
    assert r == {"winner": "b", "method": "KO/TKO", "round": 1, "finish": True}


@pytest.mark.parametrize("key", CARDS)
def test_every_finish_carries_its_method(parse_ufc, key):
    fights = by_names(parse_ufc(key))
    for b in truth.BOUTS[key]:
        if b[6] and not truth.went_the_distance(b):
            # 401936998 carries both 'Kotko' and 'Submission': no method, see
            # test_winner_lines_that_disagree_name_no_method below
            said = {truth.METHOD_OF_DETAIL[d] for d in b[9]}
            assert fights[(b[4], b[5])]["result"]["method"] == (said.pop() if len(said) == 1 else None), b[0]


@pytest.mark.parametrize("key", CARDS)
def test_every_result_with_a_winner_exactly(parse_ufc, key):
    """All 38 bouts with a winner, whole result: a decision has no round and
    is not a finish; a finish has its method, its round and finish True —
    the one finish the feed describes two ways has its round and no method."""
    fights = by_names(parse_ufc(key))
    for b in truth.BOUTS[key]:
        if not b[6]:
            continue
        if truth.went_the_distance(b):
            want = {"winner": b[6], "method": "Decision", "round": None, "finish": False}
        else:
            how = None if b[0] == "401936998" else truth.METHOD_OF_DETAIL[b[9][0]]
            want = {"winner": b[6], "method": how, "round": b[7], "finish": True}
        assert fights[(b[4], b[5])]["result"] == want, b[0]


WINNER_LINES = {"Unofficial Winner Decision": "Decision", "Unofficial Winner Kotko": "KO/TKO",
                "Unofficial Winner Submission": "Submission"}
OTHER_LINES = {"Takedown Attempt", "Round End", "Takedown", "Results", "Fight Over", "Round Start",
               "Submission Attempt", "Knockdown", "Reversal", "Walkout", "Staredown", "Tale of the tape",
               "Round Pause", "Pause Reason Low Blow", "Round Unpause", "Pause Reason Eye Poke"}


def test_every_kind_of_detail_line_in_the_saved_feeds_is_known():
    """The whole vocabulary of competition.details across the three finished
    cards (400 lines): three "Unofficial Winner …" lines, which name the
    method, and sixteen play-by-play lines, which must never be read as one —
    "Submission Attempt", "Knockdown" and "Results" least of all."""
    seen = {d["type"]["text"] for key in CARDS for comp in load_espn(key)["events"][0]["competitions"]
            for d in comp["details"]}
    assert seen == set(WINNER_LINES) | OTHER_LINES
    for text, method in WINNER_LINES.items():
        assert su.method_from_details({"details": [{"id": "1", "type": {"text": text}}]}) == method
    for text in OTHER_LINES:
        assert su.method_from_details({"details": [{"id": "1", "type": {"text": text}}]}) is None, text


def test_method_from_details_agrees_with_the_feed_bout_by_bout():
    for key in CARDS:
        for comp, b in zip(load_espn(key)["events"][0]["competitions"], truth.BOUTS[key]):
            assert comp["id"] == b[0]
            got = su.method_from_details(comp)
            if not b[9]:
                assert got is None, b[0]
            elif b[0] != "401936998":
                assert got == truth.METHOD_OF_DETAIL[b[9][0]], b[0]


def test_winner_lines_that_disagree_name_no_method(capsys):
    """Cavalcanti v Montague (UFC 335) has two: "Unofficial Winner
    Submission" (line 27815) and "Unofficial Winner Kotko" (27817), with
    "Results" between them. The feed doesn't say which one stands, and the
    lines before them (takedown, submission attempt, round end, fight over)
    are how the five other submissions in the saved feeds end. So neither is
    believed: a finish in round 2 of unknown type — method picks are
    refunded, the others settle — and the run names the bout."""
    comp = competition("20261212", "401936998")
    lines = [(d["id"], d["type"]["text"]) for d in sorted(comp["details"], key=lambda d: int(d["id"]))]
    assert lines[-6:] == [("27812", "Submission Attempt"), ("27813", "Round End"), ("27814", "Fight Over"),
                          ("27815", "Unofficial Winner Submission"), ("27816", "Results"),
                          ("27817", "Unofficial Winner Kotko")]
    assert su.winner_lines(comp) == ["Kotko", "Submission"]
    assert su.method_from_details(comp) is None
    comp["details"].reverse()                      # whatever order the feed lists them in
    assert su.method_from_details(comp) is None
    capsys.readouterr()
    assert su.parse_bout(comp, 1)["result"] == {"winner": "b", "method": None, "round": 2, "finish": True}
    out = capsys.readouterr().out
    assert out.count("::warning title=UFC method not read::bout 401936998") == 1
    assert "Submission" in out and "Kotko" in out


def test_only_one_bout_in_the_saved_feeds_has_winner_lines_that_disagree(capsys):
    for key in CARDS:
        for comp in load_espn(key)["events"][0]["competitions"]:
            su.method_from_details(comp)
    assert capsys.readouterr().out.count("::warning") == 1


@pytest.mark.parametrize("texts,method", [
    (["Kotko", "Submission"], None), (["Submission", "Kotko"], None),
    (["Decision", "Kotko"], None), (["Kotko", "Submission", "Kotko"], None),
    (["Kotko", "No Contest"], None), (["Decision", "Draw"], None),
    # a wording this reader doesn't know may be the one that stands
    (["Kotko", "Doctor Stoppage"], None), (["Doctor Stoppage", "Kotko"], None),
    # the same thing said twice, or in two spellings, is one method
    (["Kotko", "Kotko"], "KO/TKO"), (["Kotko", "Knockout"], "KO/TKO"),
    (["Unanimous Decision", "Decision"], "Decision"), (["Split Draw", "Draw"], "Draw"),
    (["Doctor Stoppage", "Dq"], None),
])
def test_method_from_several_winner_lines(texts, method, capsys):
    lines = [detail("Unofficial Winner " + t, str(27815 + 2 * i)) for i, t in enumerate(texts)]
    lines.insert(1, detail("Results", "27816"))
    assert su.method_from_details({"id": "1", "details": lines}) == method
    assert su.method_from_details({"id": "1", "details": lines[::-1]}) == method
    # ids don't matter either
    assert su.method_from_details({"id": "1", "details": [{"type": d["type"]} for d in lines]}) == method
    warned = "::warning title=UFC method not read::bout 1:" in capsys.readouterr().out
    assert warned is (len({su.method_from_text(t) for t in texts}) > 1)


def test_winner_lines_that_disagree_fall_back_to_the_clock_for_a_bout_that_went_the_distance():
    """Three full rounds is a decision whatever the lines say; the finish
    flag and the missing round follow from that."""
    comp = competition("20261212", "401913651")     # Moreno v Johnson: 3 rounds, 5:00
    comp["details"] = [detail("Unofficial Winner Decision", "1"), detail("Unofficial Winner Kotko", "2")]
    assert su.parse_bout(comp, 1)["result"] == {"winner": "a", "method": "Decision", "round": None, "finish": False}


def detail(text, line_id="9"):
    return {"id": line_id, "type": {"id": "0", "text": text}}


def bout_with_details(lines, comp_id="401913649", card="20261212"):
    comp = competition(card, comp_id)              # default: Oliveira v Lopes, Lopes in round 1
    comp["details"] = lines
    return su.parse_bout(comp, 1)["result"]


# Wordings the saved feeds don't show. ESPN's own spelling of these is not
# known; what matters is that none of them crashes and none is misread.
@pytest.mark.parametrize("text,method", [
    ("Unofficial Winner KO/TKO", "KO/TKO"), ("Unofficial Winner Knockout", "KO/TKO"),
    ("Unofficial Winner Technical Knockout", "KO/TKO"), ("Unofficial Winner Tko", "KO/TKO"),
    ("Unofficial Winner Sub", "Submission"), ("Unofficial Winner Technical Submission", "Submission"),
    ("Unofficial Winner Unanimous Decision", "Decision"), ("Unofficial Winner Split Decision", "Decision"),
    ("Unofficial Winner Majority Decision", "Decision"), ("Unofficial Winner Technical Decision", "Decision"),
    ("Unofficial Winner Draw", "Draw"), ("Unofficial Winner Split Draw", "Draw"),
    ("Unofficial Winner Majority Draw", "Draw"), ("Unofficial Winner Technical Draw", "Draw"),
    ("Unofficial Winner No Contest", "No Contest"), ("Unofficial Winner Nc", "No Contest"),
    ("Unofficial Winner No-Contest", "No Contest"),
    ("Unofficial Winner Dq", None), ("Unofficial Winner Disqualification", None),
    ("Unofficial Winner Doctor Stoppage", None), ("Unofficial Winner ", None), ("Unofficial Winner 42", None),
])
def test_method_from_other_winner_lines(text, method):
    assert su.method_from_details({"details": [detail(text)]}) == method


@pytest.mark.parametrize("details", [None, [], [None], [{}], [{"type": None}], [{"type": {}}], [{"type": {"text": None}}],
                                     ["Unofficial Winner Kotko"], [{"type": "Unofficial Winner Kotko"}], [{"type": {"text": 7}}]])
def test_method_from_details_survives_odd_feeds(details):
    assert su.method_from_details({"details": details} if details is not None else {}) is None


def test_winner_line_without_a_usable_id_is_still_read():
    assert su.method_from_details({"details": [{"id": None, "type": {"text": "Unofficial Winner Kotko"}},
                                               {"type": {"text": 7}}]}) == "KO/TKO"


def test_unknown_winner_line_degrades_to_the_clock():
    """Method None + finish flag, exactly what every finish got before:
    method picks are refunded, round and distance picks settle."""
    assert bout_with_details([detail("Unofficial Winner Doctor Stoppage")]) == {
        "winner": "b", "method": None, "round": 1, "finish": True}
    assert bout_with_details([]) == {"winner": "b", "method": None, "round": 1, "finish": True}
    # a disqualification has a winner and no method anyone could have picked
    assert bout_with_details([detail("Unofficial Winner Dq")]) == {
        "winner": "b", "method": None, "round": 1, "finish": True}
    # went the distance, line missing (the real 401933604): still a decision
    comp = competition("20261205", "401933604")
    assert not [d for d in comp["details"] if d["type"]["text"].startswith("Unofficial")]
    assert su.parse_bout(comp, 1)["result"] == {"winner": "a", "method": "Decision", "round": None, "finish": False}


def test_stated_method_beats_the_clock():
    # a knockout at 4:59 of the last round is not a decision...
    comp = competition("20261212", "401913651")     # Moreno v Johnson: 3 rounds, 5:00, "Decision"
    comp["details"] = [detail("Unofficial Winner Kotko")]
    assert su.parse_bout(comp, 1)["result"] == {"winner": "a", "method": "KO/TKO", "round": 3, "finish": True}
    # ...and a technical decision (stopped early, sent to the judges) is not a finish
    comp = competition("20261212", "401913649")     # Oliveira v Lopes: over at 0:58 of round 1
    comp["details"] = [detail("Unofficial Winner Technical Decision")]
    assert su.parse_bout(comp, 1)["result"] == {"winner": "b", "method": "Decision", "round": None, "finish": False}


def test_status_text_is_still_read_when_no_line_names_the_method():
    comp = competition("20261212", "401913649")
    comp["details"] = []
    comp["status"]["result"] = {"name": "Submission", "displayName": "Submission - Rear Naked Choke"}
    assert su.parse_bout(comp, 1)["result"] == {"winner": "b", "method": "Submission", "round": 1, "finish": True}


# ── finished with no winner (A4) ────────────────────────────────────────────
# A finished bout with no winner flag got result None, so its picks were
# never given back; and 'Split Draw' / 'Majority Draw' read as 'Decision'
# because the decision words were checked before 'draw'.

def test_every_bout_of_a_finished_card_has_a_result(parse_ufc):
    counts = {key: sum(1 for f in parse_ufc(key)["fights"] if f["result"]) for key in CARDS}
    assert counts == {"20261114": 13, "20261205": 14, "20261212": 13}


def test_medic_v_holland_went_the_distance_with_no_winner(parse_ufc):
    """UFC 334, bout 401922640: three full rounds, neither fighter flagged
    the winner, and the judges' cards in the feed read 28-28, 28-28, 29-27 —
    a majority draw."""
    r = by_names(parse_ufc("20261114"))[("Uroš Medić", "Kevin Holland")]["result"]
    assert r is not None
    assert r["winner"] in NO_WINNER
    assert r == {"winner": "draw", "method": "Draw", "round": 3, "finish": False}


def test_hooper_v_padilla_ended_early_with_no_winner(parse_ufc):
    """UFC 335, bout 401937587: stopped 1:28 into round 2 after two low-blow
    pauses, no winner, no judges' cards, no "Unofficial Winner" line — a No
    Contest."""
    r = by_names(parse_ufc("20261212"))[("Chase Hooper", "Chris Padilla")]["result"]
    assert r is not None
    assert r["winner"] in NO_WINNER
    assert r == {"winner": "draw", "method": "No Contest", "round": 2, "finish": True}


def test_what_the_feed_shows_for_the_two_bouts_without_a_winner():
    """The evidence the two results above rest on, straight from the feed."""
    medic = competition("20261114", "401922640")
    a, b = sorted(medic["competitors"], key=lambda c: c["order"])
    assert (a["athlete"]["displayName"], b["athlete"]["displayName"]) == ("Uroš Medić", "Kevin Holland")
    assert [[j["value"] for j in c["linescores"][0]["linescores"]] for c in (a, b)] == [[28, 28, 29], [28, 28, 27]]
    assert (medic["status"]["period"], medic["status"]["clock"]) == (3, 300)
    assert su.judges_scored_a_draw([a, b]) is True

    hooper = competition("20261212", "401937587")
    assert all("linescores" not in c and c["winner"] is False for c in hooper["competitors"])
    assert (hooper["status"]["period"], hooper["status"]["displayClock"]) == (2, "1:28")
    texts = [d["type"]["text"] for d in sorted(hooper["details"], key=lambda d: int(d["id"]))]
    assert texts[-8:] == ["Round Pause", "Pause Reason Low Blow", "Round Unpause", "Round Pause",
                          "Pause Reason Low Blow", "Round End", "Fight Over", "Results"]
    assert su.judges_scored_a_draw(sorted(hooper["competitors"], key=lambda c: c["order"])) is False


def scored(cards_a, cards_b):
    def fighter(cards):
        return {"linescores": [{"value": float(sum(cards)), "linescores": [{"value": float(c)} for c in cards]}]}
    return [fighter(cards_a), fighter(cards_b)]


@pytest.mark.parametrize("cards_a,cards_b,draw", [
    ([28, 28, 29], [28, 28, 27], True),        # majority draw (the real Medić v Holland cards)
    ([28, 28, 28], [28, 28, 28], True),        # unanimous draw
    ([29, 28, 28], [28, 29, 28], True),        # split draw
    ([29, 29, 28], [28, 28, 29], False),       # split decision
    ([29, 29, 28], [28, 28, 28], False),       # majority decision
    ([30, 30, 30], [27, 27, 27], False),
    ([47, 47, 48], [48, 48, 47], False),
    ([28, 28], [28, 28], False),               # not three cards: not trusted
    ([28, 28, 29], [28, 28], False),
    ([], [], False),
])
def test_judges_scored_a_draw(cards_a, cards_b, draw):
    assert su.judges_scored_a_draw(scored(cards_a, cards_b)) is draw


@pytest.mark.parametrize("competitors", [
    [{}, {}], [{"linescores": []}, {"linescores": None}], [{"linescores": [None]}, {"linescores": [{}]}],
    [{"linescores": [{"linescores": [{"value": "28"}] * 3}]}, {"linescores": [{"linescores": [{}] * 3}]}],
])
def test_judges_scored_a_draw_survives_odd_feeds(competitors):
    assert su.judges_scored_a_draw(competitors) is False


@pytest.mark.parametrize("cards_a,cards_b,named", [
    ([30, 30, 30], [27, 27, 27], True),
    ([29, 29, 28], [28, 28, 29], True),        # split decision
    ([29, 29, 28], [28, 28, 28], True),        # majority decision
    ([28, 28, 29], [28, 28, 27], False),       # majority draw
    ([28, 28, 28], [28, 28, 28], False),
    ([30, 30], [27, 27], False),               # not three cards: not trusted
    ([], [], False),
])
def test_judges_named_a_winner(cards_a, cards_b, named):
    assert su.judges_named_a_winner(scored(cards_a, cards_b)) is named
    assert su.judges_named_a_winner(scored(cards_b, cards_a)) is named
    assert not (named and su.judges_scored_a_draw(scored(cards_a, cards_b)))


def test_real_scorecards_name_the_same_winner_as_the_feed():
    """Every decision in the saved feeds: the fighter flagged as winner is
    ahead on at least two cards, and none of them is level."""
    checked = 0
    for key in CARDS:
        for comp in load_espn(key)["events"][0]["competitions"]:
            fighters = sorted(comp["competitors"], key=lambda c: c["order"])
            if not all(c.get("linescores") for c in fighters) or not any(c["winner"] for c in fighters):
                continue
            a, b = ([j["value"] for j in c["linescores"][0]["linescores"]] for c in fighters)
            ahead = sum(1 for x, y in zip(a, b) if x > y), sum(1 for x, y in zip(a, b) if y > x)
            assert ahead[0 if fighters[0]["winner"] else 1] >= 2, comp["id"]
            assert su.judges_scored_a_draw(fighters) is False
            assert su.judges_named_a_winner(fighters) is True
            checked += 1
    assert checked == 22


@pytest.mark.parametrize("card,comp_id", [("20261114", "401922640"), ("20261212", "401937587")])
def test_no_winner_is_only_reported_once_the_card_is_long_over(espn_event, ufc_now, card, comp_id):
    """For a minute or two after the final bell a bout is 'Final' with no
    winner yet, and the extra results runs happen during the card. A refund
    can't be taken back, so "nobody won" waits until 12 hours after the
    card's start — ESPN calling the EVENT final is not enough (it turns
    final with its last bout)."""
    ev = espn_event(card)
    assert ev["status"]["type"]["completed"] is True
    start = su.parse_iso(ev["date"])

    def result_at(hours):
        ufc_now((start + timedelta(hours=hours)).isoformat())
        parsed = su.parse_event(copy.deepcopy(ev))
        assert parsed["status"] == "completed"
        open_bouts = [f for f in parsed["fights"] if f["result"] is None]
        return len(open_bouts), sum(1 for f in parsed["fights"] if (f["result"] or {}).get("winner") == "draw")
    assert result_at(7.5) == (1, 0)        # the Sunday 05:30 UTC run of a 22:00 UTC card
    assert result_at(11.9) == (1, 0)
    assert result_at(12.1) == (0, 1)       # the next daily run
    assert su.parse_bout(competition(card, comp_id), 1)["result"] is None
    assert su.parse_bout(competition(card, comp_id), 1, event_over=True)["result"]["winner"] == "draw"


# "Nobody won" is only believed when nothing in the feed says somebody did.
# A bout whose winner flag is merely missing must wait for it: a refund
# can't be taken back when the flag turns up.

def flag_missing(comp_id="401913651", card="20261212"):
    comp = competition(card, comp_id)          # default: Moreno v Johnson, 30-27 30-27 29-28, "Decision"
    for c in comp["competitors"]:
        c["winner"] = False
    return comp


def test_no_refund_when_the_cards_and_the_winner_line_name_a_winner(capsys):
    comp = flag_missing()
    a, b = sorted(comp["competitors"], key=lambda c: c["order"])
    assert su.judges_named_a_winner([a, b]) and su.winner_lines(comp) == ["Decision"]
    assert su.parse_bout(copy.deepcopy(comp), 1)["result"] is None
    capsys.readouterr()
    assert su.parse_bout(comp, 1, event_over=True)["result"] is None
    out = capsys.readouterr().out
    assert out.count("::warning title=UFC bout has no winner::bout 401913651, Brandon Moreno v Charles Johnson") == 1


@pytest.mark.parametrize("keep", ["cards", "winner line", "status text"])
def test_any_one_sign_of_a_winner_is_enough_to_wait(capsys, keep):
    comp = flag_missing()
    if keep != "cards":
        for c in comp["competitors"]:
            c.pop("linescores")
    if keep != "winner line":
        comp["details"] = [d for d in comp["details"] if not d["type"]["text"].startswith("Unofficial")]
    if keep == "status text":
        comp["status"]["result"] = {"name": "Decision - Unanimous"}
    assert su.parse_bout(comp, 1, event_over=True)["result"] is None
    assert "::warning title=UFC bout has no winner::" in capsys.readouterr().out


@pytest.mark.parametrize("line", ["Kotko", "Submission", "Dq", "Doctor Stoppage"])
def test_stopped_bout_with_a_winner_line_and_no_flag_waits_too(capsys, line):
    comp = flag_missing("401913649")           # Oliveira v Lopes: over at 0:58 of round 1, no cards
    comp["details"] = [detail("Fight Over", "1"), detail("Unofficial Winner " + line, "2"), detail("Results", "3")]
    assert su.parse_bout(comp, 1, event_over=True)["result"] is None
    assert "::warning title=UFC bout has no winner::" in capsys.readouterr().out


def test_without_any_sign_of_a_winner_the_same_bouts_are_refunded(capsys):
    """Take the cards, the line and the status text away and what is left
    is what the feed shows for the two real bouts nobody won."""
    comp = flag_missing()
    for c in comp["competitors"]:
        c.pop("linescores")
    comp["details"] = [d for d in comp["details"] if not d["type"]["text"].startswith("Unofficial")]
    assert su.parse_bout(comp, 1, event_over=True)["result"] == {
        "winner": "draw", "method": "No Contest", "round": 3, "finish": False}
    assert "::warning" not in capsys.readouterr().out


@pytest.mark.parametrize("card,comp_id", [("20261114", "401922640"), ("20261212", "401937587")])
def test_the_real_bouts_nobody_won_show_no_sign_of_a_winner(card, comp_id, capsys):
    comp = competition(card, comp_id)
    fighters = sorted(comp["competitors"], key=lambda c: c["order"])
    assert su.winner_lines(comp) == [] and su.method_from_status(comp["status"]) is None
    assert su.judges_named_a_winner(fighters) is False
    assert su.parse_bout(comp, 1, event_over=True)["result"]["winner"] == "draw"
    assert "::warning" not in capsys.readouterr().out


def test_a_draw_or_no_contest_said_in_words_is_still_reported_without_a_flag():
    comp = flag_missing()
    comp["details"] = [detail("Unofficial Winner Majority Draw")]
    assert su.parse_bout(comp, 1, event_over=True)["result"]["method"] == "Draw"
    comp = flag_missing("401913649")
    comp["details"] = [detail("Unofficial Winner No Contest")]
    assert su.parse_bout(comp, 1, event_over=True)["result"] == {
        "winner": "draw", "method": "No Contest", "round": 1, "finish": True}


def test_winners_are_reported_at_once(espn_event, ufc_now):
    ev = espn_event("20261212")
    ufc_now("2026-12-13T05:30:00+00:00")
    parsed = su.parse_event(ev)
    assert sum(1 for f in parsed["fights"] if (f["result"] or {}).get("winner") in ("a", "b")) == 12


@pytest.mark.parametrize("text", ["Split Draw", "Majority Draw"])
def test_split_and_majority_draws_are_draws(text):
    assert su.method_from_status({"result": {"name": text}}) == "Draw"


def no_winner_bout(result_text, comp_id="401922640", card="20261114"):
    comp = competition(card, comp_id)                    # default: Medić v Holland, no winner flags
    comp["status"]["result"] = {"name": result_text, "displayName": result_text}
    return su.parse_bout(comp, 1)["result"]


@pytest.mark.parametrize("text", ["Split Draw", "Majority Draw"])
def test_bout_called_a_split_or_majority_draw_gets_a_draw_result(text):
    r = no_winner_bout(text)
    assert r is not None and r["winner"] == "draw"
    assert r == {"winner": "draw", "method": "Draw", "round": 3, "finish": False}


def test_bout_called_a_no_contest_gets_a_no_winner_result():
    r = no_winner_bout("No Contest")
    assert r is not None and r["winner"] in NO_WINNER
    assert (r["winner"], r["method"]) == ("draw", "No Contest")
    # the stopped bout: said in so many words, so no waiting for the card to end
    assert no_winner_bout("No Contest", "401937587", "20261212") == {
        "winner": "draw", "method": "No Contest", "round": 2, "finish": True}


def test_bout_called_a_plain_draw_is_a_draw():
    r = no_winner_bout("Draw")
    assert (r["winner"], r["method"]) == ("draw", "Draw")


def test_a_result_overturned_to_a_no_contest_drops_its_winner():
    comp = competition("20261212", "401913649")          # Lopes flagged as the winner
    comp["status"]["result"] = {"name": "No Contest", "description": "Overturned"}
    comp["details"] = []
    assert su.parse_bout(comp, 1)["result"]["winner"] == "draw"


# ── called off ──────────────────────────────────────────────────────────────
# No called-off bout is in the saved feeds (ESPN usually just removes it from
# the card). These statuses are ESPN's for other sports, put on a real bout.

def called_off(name, completed):
    comp = competition("20261212", "401937587")
    for c in comp["competitors"]:
        c["winner"] = False
    comp["status"] = {"clock": 0.0, "displayClock": "0:00", "period": 0,
                      "type": {"id": "5", "name": name, "state": "post", "completed": completed,
                               "description": name[7:].title(), "detail": name[7:].title()}}
    comp["details"] = []
    return comp


@pytest.mark.parametrize("name", ["STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_POSTPONED"])
@pytest.mark.parametrize("completed", [True, False])
def test_called_off_bout_is_void_once_the_card_is_over(name, completed):
    assert su.parse_bout(called_off(name, completed), 1)["result"] is None
    assert su.parse_bout(called_off(name, completed), 1, event_over=True)["result"] == {
        "winner": "void", "method": "Cancelled", "round": None}
    assert su.parse_bout(called_off(name, completed), 1, event_over=True)["result"] is not su.CANCELLED


@pytest.mark.parametrize("name", ["STATUS_SCHEDULED", "STATUS_IN_PROGRESS", "STATUS_DELAYED", "STATUS_END_PERIOD", ""])
def test_bout_that_is_not_finished_and_not_called_off_has_no_result(name):
    assert su.parse_bout(called_off(name, False), 1, event_over=True)["result"] is None


def test_called_off_bout_on_a_real_card(espn_event, ufc_now):
    ev = espn_event("20261212")
    ev["competitions"] = [called_off("STATUS_CANCELED", True) if c["id"] == "401937587" else c for c in ev["competitions"]]
    ufc_now("2026-12-13T05:30:00+00:00")
    assert by_names(su.parse_event(copy.deepcopy(ev)))[("Chase Hooper", "Chris Padilla")]["result"] is None
    ufc_now("2026-12-14T02:00:00+00:00")
    parsed = su.parse_event(ev)
    assert by_names(parsed)[("Chase Hooper", "Chris Padilla")]["result"] == {"winner": "void", "method": "Cancelled", "round": None}
    assert sum(1 for f in parsed["fights"] if f["result"]["winner"] in ("a", "b")) == 12


# ── method_from_status ──────────────────────────────────────────────────────

@pytest.mark.parametrize("status,want", [
    ({"result": {"name": "KO/TKO"}}, "KO/TKO"),
    ({"result": {"displayName": "TKO - Punches"}}, "KO/TKO"),
    ({"result": {"shortDisplayName": "KO"}}, "KO/TKO"),
    ({"result": {"name": "kotko"}}, "KO/TKO"),
    ({"result": {"description": "Submission - Rear Naked Choke"}}, "Submission"),
    ({"result": {"name": "SUB"}}, "Submission"),
    ({"result": {"name": "Decision - Unanimous"}}, "Decision"),
    ({"type": {"detail": "Final - Split Decision"}}, "Decision"),
    ({"type": {"shortDetail": "Dec"}}, "Decision"),
    ({"result": {"name": "Draw"}}, "Draw"),
    ({"result": {"name": "Decision - Split Draw"}}, "Draw"),
    ({"result": {"name": "Technical Draw"}}, "Draw"),
    ({"result": {"name": "No Contest"}}, "No Contest"),
    ({"result": {"name": "NC", "description": "Overturned"}}, "No Contest"),
    ({"result": {"name": "DQ"}}, None),
    ({"result": {"displayName": "Disqualification"}}, None),
    ({"type": {"detail": "Final", "shortDetail": "Final"}}, None),
    ({}, None),
])
def test_method_from_status(status, want):
    assert su.method_from_status(status) == want


def test_real_feed_statuses_never_name_the_method():
    """All 40 finished bouts in the fixtures: no status.result, detail 'Final'."""
    for key in CARDS:
        for comp in load_espn(key)["events"][0]["competitions"]:
            assert "result" not in comp["status"]
            assert comp["status"]["type"]["detail"] == "Final"
            assert su.method_from_status(comp["status"]) is None


# ── small helpers ───────────────────────────────────────────────────────────

def test_parse_iso():
    assert su.parse_iso("2026-10-24T17:00Z") == datetime(2026, 10, 24, 17, 0, tzinfo=timezone.utc)
    assert su.parse_iso("2026-10-24T17:00:30Z") == datetime(2026, 10, 24, 17, 0, 30, tzinfo=timezone.utc)


def test_event_id_from_ref():
    ref = "http://sports.core.api.espn.pvt/v2/sports/mma/leagues/ufc/events/600061401?lang=en&region=us"
    assert su.event_id_from_ref(ref) == "600061401"
    assert su.event_id_from_ref("") == "" and su.event_id_from_ref(None) == ""


@pytest.mark.parametrize("abbr,want", [
    ("Lightweight", "Lightweight"), ("W Bantamweight", "Women's Bantamweight"),
    ("Catch Weight", "Catch Weight"), ("", "Bout"),
])
def test_weight_label(abbr, want):
    assert su.weight_label({"type": {"abbreviation": abbr}}) == want


def test_country_flag():
    assert su.country_flag({"flag": {"alt": "Brazil"}}) == ("Brazil", "🇧🇷")
    assert su.country_flag({"flag": {"alt": "USA"}}) == ("USA", "🇺🇸")
    assert su.country_flag({}) == ("", "")


# ── calendar + fetching, with saved scoreboards standing in for ESPN ────────

@pytest.fixture
def feed(monkeypatch):
    """feed({"20261212": scoreboard, ...}) — answer get_json from these (the
    no-date call gets the saved calendar); record which dates were asked for."""
    asked = []

    def install(by_date=None, calendar="calendar"):
        by_date = by_date or {}

        def fake_get_json(url, params=None, retries=2):
            assert url == su.SCOREBOARD
            if not params:
                asked.append(None)
                return load_espn(calendar) if calendar else None
            asked.append(params["dates"])
            return copy.deepcopy(by_date.get(params["dates"]))
        monkeypatch.setattr(su, "get_json", fake_get_json)
        return asked
    return install


def test_calendar_lists_ufc_cards_only_in_date_order(feed):
    feed()
    cal = su.get_calendar()
    assert len(cal) == 42                                   # 53 entries, 11 of them not UFC cards
    assert all(c["label"].startswith("UFC") for c in cal)
    assert [c["start"] for c in cal] == sorted(c["start"] for c in cal)
    assert (cal[-1]["label"], cal[-1]["id"]) == ("UFC 335: Oliveira vs. Lopes", "600061401")
    assert cal[-1]["start"] == datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc)
    assert (cal[-2]["label"], cal[-2]["id"]) == ("UFC Fight Night: Adesanya vs Kopylov", "600062700")


def test_calendar_is_empty_when_espn_is_down(feed):
    feed(calendar=None)
    assert su.get_calendar() == []


def test_fetch_event_asks_for_the_us_eastern_day_first(feed):
    asked = feed({"20261212": load_espn("20261212")})
    entry = {"label": "UFC 335: Oliveira vs. Lopes", "id": "600061401",
             "start": datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc)}
    assert su.fetch_event(entry)["id"] == "600061401"
    assert asked == ["20261212"]


def test_fetch_event_falls_back_to_the_utc_day_then_gives_up(feed):
    asked = feed({"20261213": load_espn("20261219")})        # a scoreboard with no events
    entry = {"label": "UFC 335: Oliveira vs. Lopes", "id": "600061401",
             "start": datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc)}
    assert su.fetch_event(entry) is None
    assert asked == ["20261212", "20261213"]


def run_main(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["scrape_ufc.py", "--out", str(tmp_path)])
    su.main()
    return json.loads((tmp_path / "ufc_events.json").read_text(encoding="utf-8"))


def test_main_writes_the_two_latest_finished_cards(tmp_path, monkeypatch, feed, ufc_now):
    asked = feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)
    assert (out["source"], out["promotion"], out["event_count"]) == ("espn.com", "UFC", 2)
    assert [(e["name"], e["subtitle"], e["status"], e["fight_count"]) for e in out["events"]] == [
        ("UFC 335", "Oliveira vs. Lopes", "completed", 13),
        ("UFC Fight Night", "Adesanya vs Kopylov", "completed", 14),
    ]
    assert asked == [None, "20261212", "20261205"]


def test_main_keeps_the_old_file_when_nothing_could_be_scraped(tmp_path, monkeypatch, feed, ufc_now):
    (tmp_path / "ufc_events.json").write_text('{"events": ["previous"]}', encoding="utf-8")
    feed({})
    ufc_now("2026-12-14T10:00:00+00:00")
    monkeypatch.setattr("sys.argv", ["scrape_ufc.py", "--out", str(tmp_path)])
    with pytest.raises(SystemExit) as stop:
        su.main()
    assert stop.value.code == 1
    assert (tmp_path / "ufc_events.json").read_text(encoding="utf-8") == '{"events": ["previous"]}'


# ── B1: a re-scrape must not throw away sportsbook lines ────────────────────

# B1 was: main() wrote ufc_events.json from scratch each run, so odds_src /
# market_for (and the market odds themselves) were lost; odds.py then replaced
# the sportsbook line with record odds on every run that doesn't call The Odds
# API, including the results runs on fight night.

MARKET_FEED = [{"home_team": "Charles Oliveira", "away_team": "Diego Lopes", "commence_time": "2026-12-13T02:00:00Z",
                "bookmakers": [{"markets": [{"key": "h2h", "outcomes": [
                    {"name": "Charles Oliveira", "price": 1.5}, {"name": "Diego Lopes", "price": 2.6}]}]}]}]


def daily_run_with_market_lines(tmp_path, monkeypatch):
    """Scrape, set record odds, then put a sportsbook line on Oliveira v Lopes —
    what the 10:00 UTC run leaves in ufc_events.json."""
    data = run_main(tmp_path, monkeypatch)
    odds.add_odds(data)
    assert market_odds.apply(data, MARKET_FEED)[0] == 1
    (tmp_path / "ufc_events.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def rescrape_then_set_odds(tmp_path, monkeypatch):
    data = run_main(tmp_path, monkeypatch)
    odds.add_odds(data)
    return by_names(data["events"][0])[("Charles Oliveira", "Diego Lopes")]


def test_rescrape_of_an_upcoming_card_keeps_the_market_line(tmp_path, monkeypatch, feed, ufc_now):
    scheduled = load_espn("20261212")
    scheduled["events"][0] = as_scheduled(scheduled["events"][0])
    feed({"20261212": scheduled})
    ufc_now("2026-12-11T10:00:00+00:00")
    daily_run_with_market_lines(tmp_path, monkeypatch)
    ufc_now("2026-12-12T05:30:00+00:00")            # a later run that doesn't call The Odds API
    f = rescrape_then_set_odds(tmp_path, monkeypatch)
    assert f["result"] is None
    assert (f["odds"], f.get("odds_src"), f.get("market_for")) == (
        [1.5, 2.6], "market", ["Charles Oliveira", "Diego Lopes"])


def test_results_run_keeps_the_market_line_the_picks_were_made_at(tmp_path, monkeypatch, feed, ufc_now):
    scheduled = load_espn("20261212")
    scheduled["events"][0] = as_scheduled(scheduled["events"][0])
    feed({"20261212": scheduled})
    ufc_now("2026-12-12T10:00:00+00:00")
    daily_run_with_market_lines(tmp_path, monkeypatch)
    feed({"20261212": load_espn("20261212")})       # fight night is over, results are in
    ufc_now("2026-12-13T07:30:00+00:00")
    f = rescrape_then_set_odds(tmp_path, monkeypatch)
    assert f["result"]["winner"] == "b"
    assert (f["odds"], f.get("odds_src"), f.get("market_for")) == (
        [1.5, 2.6], "market", ["Charles Oliveira", "Diego Lopes"])


def test_a_line_the_odds_feed_stops_pricing_runs_out(tmp_path, monkeypatch, feed, ufc_now):
    """The scrapers now carry a sportsbook line from run to run, so a fight
    the odds feed stopped pricing kept its last line for good. It now goes
    back to record odds once nobody has confirmed the line for two and a
    half days — the daily run, day by day, with a feed that prices the fight
    on day 1 only."""
    feed({"20261212": scheduled_ufc335()})

    def daily(day, games):
        now = datetime(2026, 12, day, 10, 0, tzinfo=timezone.utc)
        ufc_now(now.isoformat())
        data = run_main(tmp_path, monkeypatch)
        odds.add_odds(data, now=now)
        market_odds.apply(data, games, now=now)
        (tmp_path / "ufc_events.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        f = by_names(data["events"][0])[("Charles Oliveira", "Diego Lopes")]
        return f["odds"], f.get("odds_src"), f.get("market_at")

    assert daily(1, MARKET_FEED) == ([1.5, 2.6], "market", "2026-12-01T10:00:00Z")
    assert daily(2, []) == ([1.5, 2.6], "market", "2026-12-01T10:00:00Z")      # one missed day is forgiven
    assert daily(3, []) == ([1.5, 2.6], "market", "2026-12-01T10:00:00Z")
    assert daily(4, []) == ([1.86, 1.91], None, None)                         # back to what the records give
    assert daily(5, MARKET_FEED) == ([1.5, 2.6], "market", "2026-12-05T10:00:00Z")   # priced again: the line is back


def test_first_scrape_has_no_odds_fields_at_all(tmp_path, monkeypatch, feed, ufc_now):
    """Odds are added afterwards by scraper/odds.py and scraper/market_odds.py."""
    feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)
    for ev in out["events"]:
        for f in ev["fights"]:
            assert not {"odds", "p_a", "odds_src", "market_for", "market_at"} & set(f)


# ── stable fight identity: a re-scrape never moves a bout to another key ────
# (scraper/fight_identity.py; the real history is replayed in test_identity_history.py)

PEREIRA_BOUT = "401928327"           # Alex Pereira (ESPN order 1) v Sergei Pavlovich (order 2) on UFC 335


def swap_corners(scoreboard, comp_id):
    """The same scoreboard with ESPN's "order" of one bout's two fighters swapped."""
    comp = next(c for c in scoreboard["events"][0]["competitions"] if c["id"] == comp_id)
    for c in comp["competitors"]:
        c["order"] = 3 - c["order"]
    return scoreboard


def scheduled_ufc335():
    board = load_espn("20261212")
    board["events"][0] = as_scheduled(board["events"][0])
    return board


def keys(ev):
    return {(f["fighter_a"]["name"], f["fighter_b"]["name"]): f["key"] for f in ev["fights"]}


def test_first_scrape_gives_every_bout_the_key_the_formula_always_gave(tmp_path, monkeypatch, feed, ufc_now):
    feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)
    for ev in out["events"]:
        assert keys(ev) == {names: sync_db.fight_key("UFC", ev["name"], *names) for names in keys(ev)}
    all_keys = [f["key"] for ev in out["events"] for f in ev["fights"]]
    assert len(set(all_keys)) == len(all_keys) == 27          # no key twice: the database refuses that
    assert [ev["source_id"] for ev in out["events"]] == ["600061401", "600062700"]
    assert keys(out["events"][0])[("Charles Oliveira", "Diego Lopes")] == "f20dw5b"       # as the site worked it out


def test_rescrape_changes_nothing_when_the_feed_has_not_changed(tmp_path, monkeypatch, feed, ufc_now):
    feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)
    assert run_main(tmp_path, monkeypatch)["events"] == first["events"]


def test_rescrape_keeps_key_and_sides_when_espn_swaps_the_corners(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """UFC 335 as it really happened: listed "Sergei Pavlovich v Alex Pereira"
    for 17 days, then "Alex Pereira v Sergei Pavlovich". The picks made in
    those 17 days were stranded on the old key (fqvivvk in the remap file)."""
    feed({"20261212": swap_corners(scheduled_ufc335(), PEREIRA_BOUT)})
    ufc_now("2026-12-01T10:00:00+00:00")
    before = by_names(run_main(tmp_path, monkeypatch)["events"][0])
    assert before[("Sergei Pavlovich", "Alex Pereira")]["key"] == "fqvivvk"

    feed({"20261212": load_espn("20261212")})          # corners swapped back, and the results are in
    ufc_now("2026-12-13T07:30:00+00:00")
    after = by_names(run_main(tmp_path, monkeypatch)["events"][0])
    assert ("Alex Pereira", "Sergei Pavlovich") not in after
    f = after[("Sergei Pavlovich", "Alex Pereira")]
    assert f["key"] == "fqvivvk"
    assert (f["fighter_a"]["source_id"], f["fighter_b"]["source_id"]) == ("4217395", "4705658")
    # ESPN's records and winner flag, read independently: each must land on the same MAN
    comp = competition("20261212", PEREIRA_BOUT)
    records = {c["id"]: next(r["summary"] for r in c["records"] if r.get("type") == "total" or r.get("abbreviation") == "TOT")
               for c in comp["competitors"]}
    assert records == {"4217395": "21-4-0", "4705658": "14-4-0"}
    assert (f["fighter_a"]["record"], f["fighter_b"]["record"]) == ("21-4-0", "14-4-0")
    winner_id = next(c["id"] for c in comp["competitors"] if c.get("winner"))
    assert f["fighter_" + f["result"]["winner"]]["source_id"] == winner_id
    # every other bout is untouched by the swap
    assert {n: x["key"] for n, x in after.items()} == {n: x["key"] for n, x in before.items()}
    assert "[corners swapped on the page] UFC 335" in capsys.readouterr().out


def test_a_market_line_stays_on_its_fighters_when_espn_swaps_the_corners(tmp_path, monkeypatch, feed, ufc_now):
    feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-11T10:00:00+00:00")
    data = run_main(tmp_path, monkeypatch)
    odds.add_odds(data)
    line = [{"home_team": "Alex Pereira", "away_team": "Sergei Pavlovich", "commence_time": "2026-12-13T02:00:00Z",
             "bookmakers": [{"markets": [{"key": "h2h", "outcomes": [
                 {"name": "Alex Pereira", "price": 1.4}, {"name": "Sergei Pavlovich", "price": 3.0}]}]}]}]
    assert market_odds.apply(data, line)[0] == 1
    (tmp_path / "ufc_events.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    feed({"20261212": swap_corners(scheduled_ufc335(), PEREIRA_BOUT)})
    ufc_now("2026-12-12T05:30:00+00:00")
    data = run_main(tmp_path, monkeypatch)
    odds.add_odds(data)
    f = by_names(data["events"][0])[("Alex Pereira", "Sergei Pavlovich")]       # still Pereira first
    assert (f["odds"], f["odds_src"], f["market_for"]) == ([1.4, 3.0], "market", ["Alex Pereira", "Sergei Pavlovich"])


def rename(scoreboard, athlete_id, name):
    for comp in scoreboard["events"][0]["competitions"]:
        for c in comp["competitors"]:
            if c["id"] == athlete_id:
                c["athlete"] = {**c["athlete"], "displayName": name, "fullName": name}
    return scoreboard


def test_a_name_espn_rewrites_keeps_its_key_and_its_market_line(tmp_path, monkeypatch, feed, ufc_now):
    """ESPN's athlete number says who it is; the name is only for show."""
    feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-11T10:00:00+00:00")
    daily_run_with_market_lines(tmp_path, monkeypatch)
    feed({"20261212": rename(scheduled_ufc335(), "4881999", "Diego Lópes")})
    ufc_now("2026-12-12T05:30:00+00:00")
    data = run_main(tmp_path, monkeypatch)
    odds.add_odds(data)
    f = by_names(data["events"][0])[("Charles Oliveira", "Diego Lópes")]
    assert f["key"] == "f20dw5b"                                   # the key of "Charles Oliveira v Diego Lopes"
    assert f["fighter_b"]["was"] == ["Diego Lopes"]
    assert (f["odds"], f["odds_src"], f["market_for"]) == ([1.5, 2.6], "market", ["Charles Oliveira", "Diego Lópes"])


def test_a_replaced_opponent_is_a_new_bout_with_a_new_key_and_no_market_line(tmp_path, monkeypatch, feed, ufc_now, capsys):
    feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-11T10:00:00+00:00")
    daily_run_with_market_lines(tmp_path, monkeypatch)
    replaced = scheduled_ufc335()
    comp = next(c for c in replaced["events"][0]["competitions"] if c["id"] == "401913649")   # same bout number
    lopes = next(c for c in comp["competitors"] if c["id"] == "4881999")
    lopes["id"] = "9999999"
    lopes["athlete"] = {**lopes["athlete"], "displayName": "Diego Lopez", "fullName": "Diego Lopez"}   # one letter off
    feed({"20261212": replaced})
    ufc_now("2026-12-12T05:30:00+00:00")
    data = run_main(tmp_path, monkeypatch)
    odds.add_odds(data)
    fights = by_names(data["events"][0])
    f = fights[("Charles Oliveira", "Diego Lopez")]
    assert f["key"] == sync_db.fight_key("UFC", "UFC 335", "Charles Oliveira", "Diego Lopez") != "f20dw5b"
    assert "odds_src" not in f and "market_for" not in f and "was" not in f["fighter_b"]
    # The bout that was booked before stays in the file under its key, off
    # the card for now (it is cancelled once that is certain: test_vanished_ufc.py)
    old = fights[("Charles Oliveira", "Diego Lopes")]
    assert old["key"] == "f20dw5b" and old["result"] is None
    assert old["missing"] == {"since": "2026-12-12T05:30:00Z", "reads": 1}
    assert data["events"][0]["fights"][-1] is old and "main_event" not in old
    said = capsys.readouterr().out
    assert '[opponent changed] UFC 335: "Charles Oliveira v Diego Lopes" is gone and "Charles Oliveira v Diego Lopez" is new' in said
    assert "[off the card for now] UFC 335: Charles Oliveira v Diego Lopes (key f20dw5b)" in said


def without_ids(path):
    """Rewrite a saved file the way files looked before keys and ids were saved."""
    data = json.loads(path.read_text(encoding="utf-8"))
    for ev in data["events"]:
        ev.pop("source_id", None)
        for f in ev["fights"]:
            f.pop("key", None)
            f.pop("source_id", None)
            f["fighter_a"].pop("source_id", None)
            f["fighter_b"].pop("source_id", None)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def test_first_run_on_a_file_from_before_keys_keeps_every_key_and_side(tmp_path, monkeypatch, feed, ufc_now):
    """The run right after this change goes live: the saved file has names
    only. Keys come from the SAVED names, bouts are found by name."""
    feed({"20261212": swap_corners(scheduled_ufc335(), PEREIRA_BOUT)})
    ufc_now("2026-12-11T10:00:00+00:00")
    run_main(tmp_path, monkeypatch)
    old = without_ids(tmp_path / "ufc_events.json")
    assert "key" not in old["events"][0]["fights"][0]

    feed({"20261212": load_espn("20261212")})          # corners the other way round, results in
    ufc_now("2026-12-13T07:30:00+00:00")
    after = run_main(tmp_path, monkeypatch)["events"][0]
    assert after["source_id"] == "600061401"
    assert set(keys(after)) == {(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in old["events"][0]["fights"]}
    assert keys(after) == {names: sync_db.fight_key("UFC", "UFC 335", *names) for names in keys(after)}
    assert keys(after)[("Sergei Pavlovich", "Alex Pereira")] == "fqvivvk"
    assert all(f["source_id"] and f["fighter_a"]["source_id"] and f["fighter_b"]["source_id"] for f in after["fights"])


def test_a_result_we_had_is_not_lost_when_the_feed_stops_showing_it(tmp_path, monkeypatch, feed, ufc_now):
    feed({"20261212": load_espn("20261212")})
    ufc_now("2026-12-13T12:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"][0]
    assert sum(1 for f in first["fights"] if f["result"]) == 13
    feed({"20261212": scheduled_ufc335()})             # ESPN shows the card as not started again
    again = run_main(tmp_path, monkeypatch)["events"][0]
    assert [f["result"] for f in again["fights"]] == [f["result"] for f in first["fights"]]


def test_a_card_is_found_again_by_espns_event_number_not_by_its_name(tmp_path, monkeypatch, feed, ufc_now):
    """ESPN renames a card when its headline changes ("Adesanya vs Magomedov"
    became "Adesanya vs Kopylov"), and writes its address two ways."""
    feed({"20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"][0]
    renamed = load_espn("20261205")
    renamed["events"][0]["name"] = "UFC Fight Night: Somebody vs. Somebody Else"
    renamed["events"][0]["links"][0]["href"] = "https://www.espn.com/mma/fightcenter/_/id/600062700"
    feed({"20261205": renamed})
    again = run_main(tmp_path, monkeypatch)["events"][0]
    assert again["subtitle"] == "Somebody vs. Somebody Else"
    assert [f["key"] for f in again["fights"]] == [f["key"] for f in first["fights"]]


def test_a_card_espn_gives_a_new_event_number_keeps_every_key(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """A card is recognised by ESPN's event number. Should ESPN ever list it
    under another one, it is still the same card — same day, same bouts —
    and must not come back with a second key on every bout."""
    feed({"20261212": swap_corners(scheduled_ufc335(), PEREIRA_BOUT)})
    ufc_now("2026-12-01T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"][0]
    assert by_names(first)[("Sergei Pavlovich", "Alex Pereira")]["key"] == "fqvivvk"
    capsys.readouterr()

    renumbered = scheduled_ufc335()                      # also lists Pereira first again
    renumbered["events"][0]["id"] = "600099999"
    renumbered["events"][0]["links"][0]["href"] = "https://www.espn.com/mma/fightcenter/_/id/600099999/league/ufc"
    feed({"20261212": renumbered})
    monkeypatch.setattr(su, "get_calendar", lambda: [
        {"label": "UFC 335: Oliveira vs. Lopes", "id": "600099999", "start": datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc)}])
    ufc_now("2026-12-02T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)["events"]
    assert [(e["name"], e["source_id"]) for e in out] == [("UFC 335", "600099999")]
    assert keys(out[0]) == keys(first)                   # same keys, and each bout the same way round
    said = capsys.readouterr().out
    assert "fight key already in use" not in said
    assert said.count("::warning title=UFC card found under a new address::UFC 335") == 1


def test_the_same_two_fighters_on_a_later_card_of_the_same_name_get_a_key_of_their_own(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """Every Fight Night is called "UFC Fight Night", so the formula gives a
    rematch on a later one the first fight's key — and the first fight's
    result would settle the picks on the second."""
    feed({"20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"][0]
    rematch = load_espn("20261205")
    ev = as_scheduled(rematch["events"][0])
    ev["id"], ev["date"] = "600079999", "2026-12-19T15:00Z"
    ev["links"][0]["href"] = "https://www.espn.com/mma/fightcenter/_/id/600079999/league/ufc"
    ev["competitions"] = ev["competitions"][-2:]
    for c in ev["competitions"]:
        c["date"] = c["startDate"] = "2026-12-19T15:00Z"
    rematch["events"][0] = ev
    when = datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(su, "get_calendar", lambda: [
        {"label": "UFC Fight Night: Adesanya vs Kopylov", "id": "600062700", "start": datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)},
        {"label": "UFC Fight Night: Adesanya vs Kopylov 2", "id": "600079999", "start": when}])
    feed({"20261205": load_espn("20261205"), "20261219": rematch})
    ufc_now("2026-12-15T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)["events"]
    assert [(e["source_id"], e["status"], e["fight_count"]) for e in out] == [("600079999", "upcoming", 2), ("600062700", "completed", 14)]
    old_keys = {f["key"] for f in out[1]["fights"]}
    assert old_keys == {f["key"] for f in first["fights"]}                     # the finished card keeps its keys
    for f in out[0]["fights"]:
        names = (f["fighter_a"]["name"], f["fighter_b"]["name"])
        assert f["result"] is None
        assert f["key"] not in old_keys
        assert f["key"] == sync_db.fight_key("UFC", "UFC Fight Night", *names, again=2)
    assert capsys.readouterr().out.count("::warning title=UFC fight key already in use::") == 2


def tba_bout(board, comp_id, new_id):
    """One more bout on the card with both fighters still to be announced."""
    comp = copy.deepcopy(next(c for c in board["events"][0]["competitions"] if c["id"] == comp_id))
    comp["id"] = new_id
    for c, name in zip(sorted(comp["competitors"], key=lambda c: c["order"]), ("TBA", "Opponent TBA")):
        c.pop("id", None)
        c["athlete"] = {"displayName": name}
        c["records"] = []
    board["events"][0]["competitions"].insert(0, comp)
    return board


def test_two_unannounced_bouts_on_one_card_are_never_taken_for_each_other(tmp_path, monkeypatch, feed, ufc_now):
    board = tba_bout(tba_bout(scheduled_ufc335(), "401936140", "401999001"), "401936140", "401999002")
    feed({"20261212": board})
    ufc_now("2026-12-01T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"][0]
    tba = {f["source_id"]: f["key"] for f in first["fights"] if f["fighter_a"]["name"] == "TBA"}
    assert set(tba) == {"401999001", "401999002"} and len(set(tba.values())) == 2
    plain = sync_db.fight_key("UFC", "UFC 335", "TBA", "Opponent TBA")
    assert set(tba.values()) == {plain, sync_db.fight_key("UFC", "UFC 335", "TBA", "Opponent TBA", again=2)}

    board["events"][0]["competitions"][:2] = board["events"][0]["competitions"][1::-1]     # ESPN lists them the other way
    feed({"20261212": board})
    again = run_main(tmp_path, monkeypatch)["events"][0]
    assert {f["source_id"]: f["key"] for f in again["fights"] if f["fighter_a"]["name"] == "TBA"} == tba

    # one of them is filled: that is a new bout; the other one keeps its key
    filled = tba_bout(scheduled_ufc335(), "401936140", "401999002")
    extra = copy.deepcopy(next(c for c in filled["events"][0]["competitions"] if c["id"] == "401936140"))
    extra["id"] = "401999001"
    for c, (cid, name) in zip(sorted(extra["competitors"], key=lambda c: c["order"]), (("71", "New Fighter"), ("72", "Other Newcomer"))):
        c["id"], c["athlete"] = cid, {"displayName": name}
    filled["events"][0]["competitions"].insert(0, extra)
    feed({"20261212": filled})
    last = run_main(tmp_path, monkeypatch)["events"][0]
    still = {f["source_id"]: f for f in last["fights"] if f["fighter_a"]["name"] == "TBA"}
    assert still["401999002"]["key"] == tba["401999002"] and "missing" not in still["401999002"]
    assert by_names(last)[("New Fighter", "Other Newcomer")]["key"] == sync_db.fight_key("UFC", "UFC 335", "New Fighter", "Other Newcomer")
    # the slot that was filled is kept under its own key, off the card for now
    assert still["401999001"]["key"] == tba["401999001"] and still["401999001"]["missing"]["reads"] == 1


def test_a_bout_waiting_for_an_opponent_keeps_its_key_when_espn_renumbers_it(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """"Jacqueline Cavalcanti v TBA" can hold picks. When ESPN gives the bout
    a new number it used to come back under a second key, with a warning that
    its usual key "belongs to another fight" — its own earlier self."""
    def waiting(bout_number=None):
        board = scheduled_ufc335()
        comp = board["events"][0]["competitions"][3]
        opponent = comp["competitors"][1]
        opponent["id"], opponent["athlete"] = "", {"displayName": "TBA"}
        if bout_number:
            comp["id"] = bout_number
        return board, comp["competitors"][0]["athlete"]["displayName"]

    board, who = waiting()
    feed({"20261212": board})
    ufc_now("2026-12-01T10:00:00+00:00")
    first = [f for f in run_main(tmp_path, monkeypatch)["events"][0]["fights"] if "TBA" in (f["fighter_a"]["name"], f["fighter_b"]["name"])]
    assert len(first) == 1 and who in (first[0]["fighter_a"]["name"], first[0]["fighter_b"]["name"])
    capsys.readouterr()

    feed({"20261212": waiting("401999999")[0]})
    ufc_now("2026-12-02T10:00:00+00:00")
    again = [f for f in run_main(tmp_path, monkeypatch)["events"][0]["fights"] if "TBA" in (f["fighter_a"]["name"], f["fighter_b"]["name"])]
    assert len(again) == 1 and again[0]["key"] == first[0]["key"]
    assert (again[0]["fighter_a"]["name"], again[0]["fighter_b"]["name"]) == (first[0]["fighter_a"]["name"], first[0]["fighter_b"]["name"])
    assert again[0]["source_id"] == "401999999"                   # the number follows the feed
    assert "fight key already in use" not in capsys.readouterr().out


def test_a_saved_file_that_cannot_be_read_is_treated_as_a_first_run(tmp_path, monkeypatch, feed, ufc_now):
    (tmp_path / "ufc_events.json").write_text("{ not json", encoding="utf-8")
    feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)
    assert out["event_count"] == 2 and all(f["key"] for ev in out["events"] for f in ev["fights"])


def test_a_key_already_used_in_the_one_file_is_not_given_to_a_ufc_bout(tmp_path, monkeypatch, feed, ufc_now):
    """Both scrapers look at both files before giving a new key."""
    taken = sync_db.fight_key("UFC", "UFC 335", "Charles Oliveira", "Diego Lopes")
    (tmp_path / "events.json").write_text(json.dumps({"events": [{"name": "ONE Fight Night 50", "fights": [
        {"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "key": taken}]}]}), encoding="utf-8")
    feed({"20261212": load_espn("20261212")})
    ufc_now("2026-12-14T10:00:00+00:00")
    f = by_names(run_main(tmp_path, monkeypatch)["events"][0])[("Charles Oliveira", "Diego Lopes")]
    assert f["key"] == sync_db.fight_key("UFC", "UFC 335", "Charles Oliveira", "Diego Lopes", again=2) != taken


# ── a card we have stays in the file until it is over ───────────────────────
# A fight's key is saved with the fight, in the data file. A card that left
# the file for one run came back as a new card: any bout whose names or
# corners had changed since it was first seen came back under another key.
# It really happened: UFC 335 was the fourth upcoming card until a Fight
# Night was announced ahead of it on 2026-11-08, and was out of the file for
# one run.

def cal_entry(label, event_id, *when):
    return {"label": label, "id": event_id, "start": datetime(*when, tzinfo=timezone.utc)}


UFC_335 = cal_entry("UFC 335: Oliveira vs. Lopes", "600061401", 2026, 12, 13, 1)
FIGHT_NIGHT = cal_entry("UFC Fight Night: Adesanya vs Kopylov", "600062700", 2026, 12, 5, 15)
THREE_BEFORE_IT = [cal_entry(f"UFC Fight Night: card {n}", f"70000{n}", 2026, 12, 7 + n, 23) for n in (1, 2, 3)]
JUST_ANNOUNCED = cal_entry("UFC Fight Night: just announced", "700009", 2026, 12, 7, 0)


def ufc335_changed():
    """UFC 335 as ESPN might list it some days later: Pereira's bout with the
    corners the other way round, and Lopes with an accent."""
    return rename(swap_corners(scheduled_ufc335(), PEREIRA_BOUT), "4881999", "Diego Lópes")


def keys_by_who(ev):
    """{the two ESPN athlete numbers: (key, who is "A")} — however the names are spelled."""
    return {frozenset((f["fighter_a"]["source_id"], f["fighter_b"]["source_id"])): (f["key"], f["fighter_a"]["source_id"])
            for f in ev["fights"]}


def test_a_saved_card_is_still_read_when_newer_cards_push_it_out_of_the_first_four(tmp_path, monkeypatch, feed, ufc_now):
    monkeypatch.setattr(su, "get_calendar", lambda: THREE_BEFORE_IT + [UFC_335])
    feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-01T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"]
    assert [e["source_id"] for e in first] == ["600061401"]

    # a fifth card is announced ahead of it — and ESPN changes two bouts meanwhile
    monkeypatch.setattr(su, "get_calendar", lambda: [JUST_ANNOUNCED] + THREE_BEFORE_IT + [UFC_335])
    asked = feed({"20261212": ufc335_changed()})
    ufc_now("2026-12-02T10:00:00+00:00")
    second = run_main(tmp_path, monkeypatch)["events"]
    assert "20261212" in asked
    assert [e["source_id"] for e in second] == ["600061401"]             # still in the file...
    assert keys_by_who(second[0]) == keys_by_who(first[0])              # ...every bout under its key, the same way round
    assert ("Charles Oliveira", "Diego Lópes") in by_names(second[0])   # ...and read afresh, not just kept


def test_a_card_we_do_not_have_yet_is_only_taken_from_the_first_four(tmp_path, monkeypatch, feed, ufc_now):
    """The window for NEW cards is unchanged: a fifth card nobody has saved is not fetched."""
    monkeypatch.setattr(su, "get_calendar", lambda: [JUST_ANNOUNCED] + THREE_BEFORE_IT + [UFC_335])
    asked = feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-02T10:00:00+00:00")
    with pytest.raises(SystemExit):
        run_main(tmp_path, monkeypatch)
    assert "20261212" not in asked and "20261213" not in asked


def test_a_card_espn_gives_no_answer_for_stays_as_saved_and_keeps_its_keys(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """One run in which the scoreboard for one day doesn't answer used to take
    that card out of the file; it came back the next run as a new card."""
    monkeypatch.setattr(su, "get_calendar", lambda: [FIGHT_NIGHT, UFC_335])
    feed({"20261212": scheduled_ufc335(), "20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"]
    assert [e["source_id"] for e in first] == ["600061401", "600062700"]
    capsys.readouterr()

    feed({"20261205": load_espn("20261205")})                    # nothing for the 12th this once
    ufc_now("2026-12-08T10:00:00+00:00")
    second = run_main(tmp_path, monkeypatch)["events"]
    assert second == first                                        # UFC 335 exactly as it was saved, in its place
    said = capsys.readouterr().out
    assert said.count("::warning title=UFC card not updated::UFC 335 (2026-12-12)") == 1

    feed({"20261212": ufc335_changed(), "20261205": load_espn("20261205")})     # back, and changed in the meantime
    ufc_now("2026-12-09T10:00:00+00:00")
    third = run_main(tmp_path, monkeypatch)["events"]
    assert keys_by_who(third[0]) == keys_by_who(first[0])
    assert by_names(third[0])[("Alex Pereira", "Sergei Pavlovich")]["key"] == "fklpqh2"
    assert by_names(third[0])[("Charles Oliveira", "Diego Lópes")]["key"] == "f20dw5b"
    assert "::warning" not in capsys.readouterr().out


def test_a_saved_card_stays_when_espn_lists_it_without_any_bouts(tmp_path, monkeypatch, feed, ufc_now, capsys):
    monkeypatch.setattr(su, "get_calendar", lambda: [FIGHT_NIGHT, UFC_335])
    feed({"20261212": scheduled_ufc335(), "20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"]
    emptied = scheduled_ufc335()
    emptied["events"][0]["competitions"] = []
    feed({"20261212": emptied, "20261205": load_espn("20261205")})
    assert run_main(tmp_path, monkeypatch)["events"] == first
    assert "::warning title=UFC card not updated::UFC 335" in capsys.readouterr().out


def test_a_finished_card_keeps_its_results_through_a_run_without_an_answer(tmp_path, monkeypatch, feed, ufc_now):
    """The same on fight night: the results that are in stay in."""
    monkeypatch.setattr(su, "get_calendar", lambda: [FIGHT_NIGHT, UFC_335])
    feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"]
    assert sum(1 for f in first[0]["fights"] if f["result"]) == 13
    feed({"20261205": load_espn("20261205")})
    assert run_main(tmp_path, monkeypatch)["events"] == first


def test_a_run_in_which_espn_gives_no_card_at_all_still_ends_red_and_leaves_the_file(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """Kept cards don't count as scraped: with nothing read, the run fails
    (so the owner is told) and the file is not rewritten."""
    monkeypatch.setattr(su, "get_calendar", lambda: [FIGHT_NIGHT, UFC_335])
    feed({"20261212": scheduled_ufc335(), "20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    run_main(tmp_path, monkeypatch)
    before = (tmp_path / "ufc_events.json").read_text(encoding="utf-8")
    feed({})
    with pytest.raises(SystemExit) as stop:
        run_main(tmp_path, monkeypatch)
    assert stop.value.code == 1
    assert (tmp_path / "ufc_events.json").read_text(encoding="utf-8") == before


def test_a_card_espn_no_longer_lists_at_all_stays_and_the_run_says_so(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """A card that is gone from ESPN's calendar used to go from the site at
    once, and its fight keys with it. Now it stays in the file and the
    scoreboard of its day is asked. Not there either: marked "unlisted" (no
    new picks) with a yellow note, once. (How it ends: test_vanished_ufc.py.)"""
    monkeypatch.setattr(su, "get_calendar", lambda: [FIGHT_NIGHT, UFC_335])
    feed({"20261212": scheduled_ufc335(), "20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"]
    capsys.readouterr()
    monkeypatch.setattr(su, "get_calendar", lambda: [FIGHT_NIGHT])
    asked = feed({"20261212": load_espn("20261219"), "20261205": load_espn("20261205")})   # that day: no card any more
    out = run_main(tmp_path, monkeypatch)["events"]
    assert [e["source_id"] for e in out] == ["600062700", "600061401"]
    assert "20261212" in asked
    assert out[1] == {**first[0], "unlisted": {"since": "2026-12-07T10:00:00Z", "reads": 1}}
    assert capsys.readouterr().out.count("::warning title=UFC card no longer listed::UFC 335 (2026-12-12)") == 1
    run_main(tmp_path, monkeypatch)
    assert "::warning" not in capsys.readouterr().out             # said once, not on every run after


def test_a_card_read_from_a_calendar_entry_without_a_number_is_not_reported_gone(tmp_path, monkeypatch, feed, ufc_now, capsys):
    """ESPN's calendar can list a card without its event number; the card is
    then found on the scoreboard by its name. It is in the file — the run
    must not say it was taken off."""
    without_number = cal_entry("UFC 335: Oliveira vs. Lopes", "", 2026, 12, 13, 1)
    monkeypatch.setattr(su, "get_calendar", lambda: [without_number])
    feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)["events"]
    again = run_main(tmp_path, monkeypatch)["events"]
    assert again == first and [e["source_id"] for e in again] == ["600061401"]
    assert "::warning" not in capsys.readouterr().out


# ── when picks close ────────────────────────────────────────────────────────

def test_picks_close_at_the_first_bout_when_espn_lists_it_before_the_event(parse_ufc):
    ev = parse_ufc("20261205")
    assert ev["start"] == "2026-12-05T14:50:00Z"         # ESPN: event 15:00, first prelims 14:50
    assert ev["date"] == "2026-12-05"
    assert parse_ufc("20261212")["start"] == "2026-12-12T22:00:00Z"
    assert parse_ufc("20261114")["start"] == "2026-11-14T22:00:00Z"


def test_a_bout_listed_far_before_the_card_is_not_used(capsys):
    ev = as_scheduled(load_espn("20261212")["events"][0])
    ev["competitions"][0]["date"] = ev["competitions"][0]["startDate"] = "2026-12-12T10:00Z"
    assert su.parse_event(ev)["start"] == "2026-12-12T22:00:00Z"
    assert "::warning title=UFC start time not used::" in capsys.readouterr().out


def test_a_bout_time_without_a_time_zone_is_not_used(capsys):
    """A bout time with no time zone could be any hour of a 26-hour range.
    It is not used for when picks close (and must not stop the UFC run)."""
    ev = as_scheduled(load_espn("20261212")["events"][0])
    ev["competitions"][0]["date"] = ev["competitions"][0]["startDate"] = "2026-12-12T20:00"
    assert su.parse_event(ev)["start"] == "2026-12-12T22:00:00Z"
    assert "::warning title=UFC start time not used::" in capsys.readouterr().out


def test_the_day_stays_espns_day_for_the_event():
    """A first bout just before midnight in New York doesn't move the card's day."""
    ev = as_scheduled(load_espn("20261212")["events"][0])
    ev["date"] = "2026-12-13T05:00Z"        # midnight in New York
    for c in ev["competitions"]:
        c["date"] = c["startDate"] = "2026-12-13T05:00Z"
    ev["competitions"][0]["date"] = ev["competitions"][0]["startDate"] = "2026-12-13T04:30Z"
    parsed = su.parse_event(ev)
    assert (parsed["date"], parsed["start"]) == ("2026-12-13", "2026-12-13T04:30:00Z")


def test_a_saved_card_that_has_started_keeps_its_start(tmp_path, monkeypatch, feed, ufc_now):
    """A card already under way is not opened again by a later start in the
    feed, and a card saved before the first-bout rule keeps the start the
    database already has."""
    feed({"20261205": load_espn("20261205")})
    ufc_now("2026-12-07T10:00:00+00:00")
    first = run_main(tmp_path, monkeypatch)
    assert first["events"][0]["start"] == "2026-12-05T14:50:00Z"
    path = tmp_path / "ufc_events.json"
    first["events"][0]["start"] = "2026-12-05T15:00:00Z"          # as main's data file has it
    path.write_text(json.dumps(first), encoding="utf-8")
    later = load_espn("20261205")
    later["events"][0]["date"] = "2026-12-05T19:00Z"
    for c in later["events"][0]["competitions"]:
        c["date"] = c["startDate"] = "2026-12-05T19:00Z"
    feed({"20261205": later})
    again = run_main(tmp_path, monkeypatch)
    assert again["events"][0]["start"] == "2026-12-05T15:00:00Z"
    assert keys(again["events"][0]) == keys(first["events"][0])


def test_a_saved_card_still_to_come_takes_the_new_start_and_says_so(tmp_path, monkeypatch, feed, ufc_now, capsys):
    feed({"20261212": scheduled_ufc335()})
    ufc_now("2026-12-01T10:00:00+00:00")
    assert run_main(tmp_path, monkeypatch)["events"][0]["start"] == "2026-12-12T22:00:00Z"
    capsys.readouterr()
    later = scheduled_ufc335()
    later["events"][0]["date"] = "2026-12-13T02:00Z"
    for c in later["events"][0]["competitions"]:
        c["date"] = c["startDate"] = "2026-12-13T02:00Z"
    feed({"20261212": later})
    ufc_now("2026-12-02T10:00:00+00:00")
    assert run_main(tmp_path, monkeypatch)["events"][0]["start"] == "2026-12-13T02:00:00Z"
    assert capsys.readouterr().out.count("::warning title=UFC start time moved::UFC 335") == 1


@pytest.mark.parametrize("over", [False, True])
def test_a_bout_with_both_fighters_flagged_as_winner_gets_no_result(over, capsys):
    """A feed mistake: no winner is guessed (fighter A, as it used to be), and
    nothing is refunded either. Picks wait for ESPN to put it right."""
    comp = competition("20261205", "401933604")
    for c in comp["competitors"]:
        c["winner"] = True
    bout = su.parse_bout(comp, 1, event_over=over)
    assert bout["result"] is None
    assert "::warning title=UFC bout has two winners::bout 401933604" in capsys.readouterr().out


def _early_first_bout_and_main_event_without_winner():
    """UFC 335 with one early prelim listed at 17:00, five hours before the
    event (22:00) and so inside the early-bout allowance, and the main event
    just ended: "Final", but its winner flag not set yet."""
    ev = load_espn("20261212")["events"][0]
    ev["competitions"][0]["date"] = ev["competitions"][0]["startDate"] = "2026-12-12T17:00Z"
    main = ev["competitions"][-1]
    for c in main["competitors"]:
        c["winner"] = False
    main["details"] = []
    return ev


def test_card_is_long_over_only_twelve_hours_after_espns_time_not_the_first_bout(ufc_now):
    """Picks close at the first bout (17:00), but "the card is long over" —
    after which a bout with no winner is settled as a draw, which refunds
    every pick and can't be undone — still counts from ESPN's 22:00. At 05:30
    the next morning (a scheduled run) that is 7.5 hours: the main event waits."""
    ufc_now("2026-12-13T05:30:00+00:00")
    out = su.parse_event(_early_first_bout_and_main_event_without_winner())
    assert out["start"] == "2026-12-12T17:00:00Z"
    main = next(f for f in out["fights"] if f.get("main_event"))
    assert {main["fighter_a"]["name"], main["fighter_b"]["name"]} == {"Charles Oliveira", "Diego Lopes"}
    assert main["result"] is None
    ufc_now("2026-12-13T10:30:00+00:00")        # 12.5 hours after 22:00: now it is long over
    main = next(f for f in su.parse_event(_early_first_bout_and_main_event_without_winner())["fights"]
                if f.get("main_event"))
    assert main["result"] is not None


def test_card_phase_turns_over_twelve_hours_after_espns_time_not_the_first_bout():
    at = lambda iso: datetime.fromisoformat(iso)
    start, listed = "2026-12-12T17:00:00Z", "2026-12-12T22:00Z"
    assert su.card_phase(start, at("2026-12-12T16:00:00+00:00"), listed) == off_card.BEFORE
    assert su.card_phase(start, at("2026-12-12T18:00:00+00:00"), listed) == off_card.DURING   # first bout is on
    assert su.card_phase(start, at("2026-12-13T05:30:00+00:00"), listed) == off_card.DURING
    assert su.card_phase(start, at("2026-12-13T10:30:00+00:00"), listed) == off_card.OVER
    assert su.card_phase(start, at("2026-12-13T05:30:00+00:00")) == off_card.OVER             # no event time: as before


def test_main_judges_the_phase_from_espns_time_for_the_event(tmp_path, monkeypatch, feed, ufc_now):
    """The run hands off_card ESPN's time too, so bouts missing from the feed
    are not cancelled as "over" 12 hours after an early first bout."""
    board = load_espn("20261212")
    board["events"][0] = _early_first_bout_and_main_event_without_winner()
    feed({"20261212": board})
    ufc_now("2026-12-12T10:00:00+00:00")
    run_main(tmp_path, monkeypatch)
    phases = []
    real = off_card.after_reading
    monkeypatch.setattr(off_card, "after_reading", lambda ev, report, now, phase, *a, **k:
                        phases.append(phase) or real(ev, report, now, phase, *a, **k))
    ufc_now("2026-12-13T05:30:00+00:00")
    run_main(tmp_path, monkeypatch)
    assert phases == [off_card.DURING]


def test_one_bout_listed_far_too_early_does_not_hide_the_other_early_bouts(capsys):
    """Fight Night of 5 December: first prelims at 14:50, event at 15:00.
    One bout with a wrong time (07:00, 8 hours early) is left out; picks
    still close at 14:50, not at 15:00."""
    ev = load_espn("20261205")["events"][0]
    ev["competitions"][0]["date"] = ev["competitions"][0]["startDate"] = "2026-12-05T07:00Z"
    assert su.parse_event(ev)["start"] == "2026-12-05T14:50:00Z"
    assert capsys.readouterr().out.count("::warning title=UFC start time not used::") == 1
