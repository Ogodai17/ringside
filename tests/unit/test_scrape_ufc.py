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
from datetime import datetime, timezone

import pytest

import market_odds
import odds
import scrape_ufc as su
import truth_ufc as truth
from saved import load_espn

CARDS = list(truth.BOUTS)
# A result that says "no winner". settle_all() gives signed-in players their
# stake back for either spelling; the site's own code for guests does so only
# for 'void' (bug G1, test_guest_settlement.py). So the tests below check that
# the scraper REPORTED the bout, not that every player was refunded — the
# guest side of these same bouts is tested in test_guest_settlement.py.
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
    for field in ("name", "subtitle", "date", "start", "venue", "url"):
        assert ev[field] == want[field], field
    assert ev["status"] == "completed"
    assert ev["promotion"] == "UFC"
    assert ev["fight_count"] == len(ev["fights"]) == len(truth.BOUTS[key])


def test_event_date_is_the_us_eastern_day():
    ev = as_scheduled(load_espn("20261212")["events"][0])
    ev["date"] = "2026-12-13T02:00Z"        # 9pm Saturday in New York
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


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="U1 (found while building the harness, not in the original bug list): "
                   "the headline is split on ' vs. ' only; ESPN titled this card 'Adesanya vs Kopylov' (no dot), "
                   "so the first main-card bout (Tuchalov v Cutelaba) is flagged as the main event")
def test_main_event_when_the_headline_has_no_dot_after_vs(parse_ufc):
    first = parse_ufc("20261205")["fights"][0]
    assert (first["fighter_a"]["name"], first["fighter_b"]["name"]) == ("Israel Adesanya", "Roman Kopylov")


@pytest.mark.parametrize("key", CARDS)
def test_fight_shape(parse_ufc, key):
    fights = parse_ufc(key)["fights"]
    assert [f["id"] for f in fights] == list(range(1, len(fights) + 1))
    assert [bool(f.get("main_event")) for f in fights] == [True] + [False] * (len(fights) - 1)
    for f in fights:
        assert f["discipline"] == "mma"
        for side in ("fighter_a", "fighter_b"):
            assert set(f[side]) == {"name", "country", "flag", "record", "profile"}


@pytest.mark.parametrize("key", CARDS)
def test_labels(parse_ufc, key):
    fights = by_names(parse_ufc(key))
    assert {names: f["label"] for names, f in fights.items()} == {(b[4], b[5]): truth.label(b) for b in truth.BOUTS[key]}


def test_fighter_details_come_with_the_feed(parse_ufc):
    f = by_names(parse_ufc("20261212"))[("Charles Oliveira", "Diego Lopes")]
    assert f["fighter_a"] == {"name": "Charles Oliveira", "country": "Brazil", "flag": "🇧🇷",
                              "record": "37-12-0", "profile": ""}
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
    UFC 334 and UFC 335 has no winner in the feed; what those two should get
    is bug A4, below.)"""
    counts = {key: sum(1 for f in parse_ufc(key)["fights"] if (f["result"] or {}).get("winner") in ("a", "b"))
              for key in CARDS}
    assert counts == {"20261114": 12, "20261205": 14, "20261212": 12}


N1 = ("N1: ESPN states how a bout ended only in competition.details ('Unofficial Winner Kotko' / "
      "'Unofficial Winner Submission'); method_from_status() reads status.result and status.type, "
      "which say just 'Final', so every finish is stored with method None")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=N1)
def test_oliveira_v_lopes_is_a_knockout(parse_ufc):
    r = by_names(parse_ufc("20261212"))[("Charles Oliveira", "Diego Lopes")]["result"]
    assert r == {"winner": "b", "method": "KO/TKO", "round": 1, "finish": True}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=N1)
@pytest.mark.parametrize("key", CARDS)
def test_every_finish_carries_its_method(parse_ufc, key):
    fights = by_names(parse_ufc(key))
    for b in truth.BOUTS[key]:
        if b[6] and not truth.went_the_distance(b):
            # 401936998 carries both 'Kotko' and 'Submission'; either is accepted here
            allowed = {truth.METHOD_OF_DETAIL[d] for d in b[9]}
            assert fights[(b[4], b[5])]["result"]["method"] in allowed, b[0]


A4 = ("A4: a finished bout with no winner flag (draw or no contest) gets result None, so its picks "
      "are never refunded; and 'Split Draw' / 'Majority Draw' read as 'Decision' because the "
      "decision words are checked before 'draw'")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A4)
def test_every_bout_of_a_finished_card_has_a_result(parse_ufc):
    counts = {key: sum(1 for f in parse_ufc(key)["fights"] if f["result"]) for key in CARDS}
    assert counts == {"20261114": 13, "20261205": 14, "20261212": 13}


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A4)
def test_medic_v_holland_went_the_distance_with_no_winner(parse_ufc):
    """UFC 334, bout 401922640: three full rounds, neither fighter flagged the winner — a draw."""
    r = by_names(parse_ufc("20261114"))[("Uroš Medić", "Kevin Holland")]["result"]
    assert r is not None
    assert r["winner"] in NO_WINNER


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A4)
def test_hooper_v_padilla_ended_early_with_no_winner(parse_ufc):
    """UFC 335, bout 401937587: stopped 1:28 into round 2 after two low-blow pauses, no winner."""
    r = by_names(parse_ufc("20261212"))[("Chase Hooper", "Chris Padilla")]["result"]
    assert r is not None
    assert r["winner"] in NO_WINNER


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A4)
@pytest.mark.parametrize("text", ["Split Draw", "Majority Draw"])
def test_split_and_majority_draws_are_draws(text):
    assert su.method_from_status({"result": {"name": text}}) == "Draw"


def no_winner_bout(result_text):
    comp = competition("20261114", "401922640")          # Medić v Holland, no winner flags
    comp["status"]["result"] = {"name": result_text, "displayName": result_text}
    return su.parse_bout(comp, 1)["result"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A4)
@pytest.mark.parametrize("text", ["Split Draw", "Majority Draw"])
def test_bout_called_a_split_or_majority_draw_gets_a_draw_result(text):
    r = no_winner_bout(text)
    assert r is not None and r["winner"] == "draw"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A4)
def test_bout_called_a_no_contest_gets_a_no_winner_result():
    r = no_winner_bout("No Contest")
    assert r is not None and r["winner"] in NO_WINNER


def test_bout_called_a_plain_draw_is_a_draw():
    r = no_winner_bout("Draw")
    assert (r["winner"], r["method"]) == ("draw", "Draw")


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

B1 = ("B1: main() writes ufc_events.json from scratch each run, so odds_src/market_for (and the "
      "market odds themselves) are lost; odds.py then replaces the sportsbook line with record odds "
      "on every run that doesn't call The Odds API, including the results runs on fight night")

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


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=B1)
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


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=B1)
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


def test_first_scrape_has_no_odds_fields_at_all(tmp_path, monkeypatch, feed, ufc_now):
    """Odds are added afterwards by scraper/odds.py and scraper/market_odds.py."""
    feed({"20261212": load_espn("20261212"), "20261205": load_espn("20261205")})
    ufc_now("2026-12-14T10:00:00+00:00")
    out = run_main(tmp_path, monkeypatch)
    for ev in out["events"]:
        for f in ev["fights"]:
            assert not {"odds", "p_a", "odds_src", "market_for"} & set(f)
