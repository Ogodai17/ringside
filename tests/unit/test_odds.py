"""scraper/odds.py: the record-based odds model, and how long a sportsbook line is kept."""
import json
from datetime import datetime, timezone

import pytest

import odds


@pytest.mark.parametrize("text,want", [
    ("10-2-0", (10, 2, 0)),
    ("37-12-0", (37, 12, 0)),
    ("10-2", (10, 2, 0)),
    (" 18-9-1 (1 NC)", (18, 9, 1)),
    ("", None),
    (None, None),
    ("no record", None),
])
def test_parse_record(text, want):
    assert odds.parse_record(text) == want


def test_equal_records_are_a_coin_flip():
    assert odds.win_probability("10-2-0", "10-2-0") == pytest.approx(0.5)


def test_better_record_is_the_favourite():
    assert odds.win_probability("15-1-0", "8-8-0") > 0.5 > odds.win_probability("8-8-0", "15-1-0")


@pytest.mark.parametrize("a,b", [("15-1-0", "8-8-0"), ("37-12-0", "29-8-0"), ("3-0-0", "20-5-1")])
def test_the_two_sides_add_up_to_one(a, b):
    assert odds.win_probability(a, b) + odds.win_probability(b, a) == pytest.approx(1.0)


def test_small_records_are_pulled_toward_even():
    assert odds.win_probability("2-0-0", "0-2-0") < odds.win_probability("20-0-0", "0-20-0")


def test_probability_is_clamped():
    assert odds.win_probability("40-0-0", "0-40-0") == odds.P_MAX == 0.88
    assert odds.win_probability("0-40-0", "40-0-0") == odds.P_MIN == 0.12


def test_one_unknown_record_halves_the_gap():
    full = odds.win_probability("20-2-0", "5-5-0")
    half = odds.win_probability("20-2-0", "")
    assert 0.5 < half < full
    assert odds.win_probability("", "20-2-0") == pytest.approx(1 - half)


def test_two_unknown_records_get_a_small_steady_nudge():
    p = odds.win_probability("", "", "Olivia Bahsous", "Rabiatul Yunus")
    assert 0.42 <= p <= 0.58
    assert p == odds.win_probability("", "", "Olivia Bahsous", "Rabiatul Yunus")
    assert p != odds.win_probability("", "", "Jeremy Mercera", "Karim El Omrani")


@pytest.mark.parametrize("p,want", [(0.5, 1.89), (0.88, 1.07), (0.12, 7.86), (0.999, 1.01)])
def test_decimal_odds_include_the_margin(p, want):
    assert odds.decimal_odds(p) == want


def card(*fights):
    return {"events": [{"name": "UFC 335", "fights": list(fights)}]}


def bout(a, rec_a, b, rec_b, **extra):
    return {"fighter_a": {"name": a, "record": rec_a}, "fighter_b": {"name": b, "record": rec_b}, **extra}


def test_add_odds_sets_odds_and_win_chance_on_every_fight():
    data = card(bout("Charles Oliveira", "37-12-0", "Diego Lopes", "29-8-0"),
                bout("Chase Hooper", "17-5-1", "Chris Padilla", "18-6-1"))
    assert odds.add_odds(data) == 2
    first, second = data["events"][0]["fights"]
    # the same numbers the live data file carries for these two bouts
    assert first["odds"] == [1.86, 1.91] and second["odds"] == [1.86, 1.92]
    assert 0 < first["p_a"] < 1
    for f in (first, second):
        assert 1 / f["odds"][0] + 1 / f["odds"][1] == pytest.approx(odds.MARGIN, abs=0.01)


def test_add_odds_is_stable_when_run_again():
    data = card(bout("Charles Oliveira", "37-12-0", "Diego Lopes", "29-8-0"))
    odds.add_odds(data)
    before = json.dumps(data, sort_keys=True)
    odds.add_odds(data)
    assert json.dumps(data, sort_keys=True) == before


def test_add_odds_keeps_a_market_line_for_the_same_matchup():
    data = card(bout("Charles Oliveira", "37-12-0", "Diego Lopes", "29-8-0", odds=[1.5, 2.6], p_a=0.634,
                     odds_src="market", market_for=["Charles Oliveira", "Diego Lopes"]))
    assert odds.add_odds(data) == 1
    f = data["events"][0]["fights"][0]
    assert (f["odds"], f["p_a"], f["odds_src"]) == ([1.5, 2.6], 0.634, "market")


def test_add_odds_drops_a_market_line_when_the_opponent_changes():
    data = card(bout("Charles Oliveira", "37-12-0", "Late Replacement", "9-3-0", odds=[1.5, 2.6], p_a=0.634,
                     odds_src="market", market_for=["Charles Oliveira", "Diego Lopes"]))
    odds.add_odds(data)
    f = data["events"][0]["fights"][0]
    assert "odds_src" not in f and "market_for" not in f
    assert f["odds"] != [1.5, 2.6]


# ── a sportsbook line nobody has confirmed lately runs out ─────────────────
# scraper/market_odds.py writes down when it set a line ("market_at"). The
# scrapers carry a line from run to run, so without an age limit a line the
# odds feed has stopped pricing would stay on the fight for good, shown as a
# "market line" at a price no sportsbook offers any more.

def market_card(market_at=None, start="2026-12-13T01:00:00Z", status="upcoming", result=None):
    f = bout("Charles Oliveira", "37-12-0", "Diego Lopes", "29-8-0", odds=[1.5, 2.6], p_a=0.634,
             odds_src="market", market_for=["Charles Oliveira", "Diego Lopes"], result=result)
    if market_at is not None:
        f["market_at"] = market_at
    return {"events": [{"name": "UFC 335", "date": start[:10], "start": start, "status": status, "fights": [f]}]}


def at(iso):
    return datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("now", ["2026-12-01T10:00:00", "2026-12-02T12:30:00", "2026-12-03T21:59:00"])
def test_a_market_line_confirmed_in_the_last_two_and_a_half_days_stays(now):
    """One missed daily refresh (a late run, the odds feed down for a day) is forgiven."""
    data = market_card(market_at="2026-12-01T10:00:00Z")
    odds.add_odds(data, now=at(now))
    f = data["events"][0]["fights"][0]
    assert (f["odds"], f["odds_src"], f["market_at"]) == ([1.5, 2.6], "market", "2026-12-01T10:00:00Z")


def test_a_market_line_nobody_confirmed_for_longer_goes_back_to_record_odds():
    data = market_card(market_at="2026-12-01T10:00:00Z")
    assert odds.MARKET_LINE_HOURS == 60
    odds.add_odds(data, now=at("2026-12-03T22:01:00"))
    f = data["events"][0]["fights"][0]
    assert f["odds"] == [1.86, 1.91]                             # what the two records give
    assert not {"odds_src", "market_for", "market_at"} & set(f)


@pytest.mark.parametrize("closed", [
    {"result": {"winner": "b", "method": "KO/TKO", "round": 2}},     # decided
    {"status": "completed"},                                         # the card is over
    {"start": "2026-12-05T01:00:00Z"},                               # started: picks are closed
])
def test_an_old_market_line_stays_on_a_bout_that_takes_no_more_picks(closed):
    """It is the price the picks were made at; nobody can pick at it now."""
    data = market_card(market_at="2026-12-01T10:00:00Z", **closed)
    odds.add_odds(data, now=at("2026-12-08T10:00:00"))
    f = data["events"][0]["fights"][0]
    assert (f["odds"], f["odds_src"], f["market_at"]) == ([1.5, 2.6], "market", "2026-12-01T10:00:00Z")


@pytest.mark.parametrize("market_at", [None, "", "yesterday", 5])
def test_a_market_line_without_a_readable_date_is_dated_when_it_is_first_seen(market_at):
    """A line set before lines were dated gets the full time from now on —
    it isn't dropped on the spot, and it doesn't stay for ever either."""
    data = market_card(market_at=market_at)
    odds.add_odds(data, now=at("2026-12-01T10:00:00"))
    f = data["events"][0]["fights"][0]
    assert (f["odds"], f["odds_src"], f["market_at"]) == ([1.5, 2.6], "market", "2026-12-01T10:00:00Z")
    odds.add_odds(data, now=at("2026-12-05T10:00:00"))
    assert "odds_src" not in f and f["odds"] == [1.86, 1.91]


def test_an_event_with_only_a_date_closes_when_that_day_starts():
    data = market_card(market_at="2026-12-01T10:00:00Z")
    del data["events"][0]["start"]
    data["events"][0]["date"] = "2026-12-08"
    odds.add_odds(data, now=at("2026-12-08T00:00:01"))             # the day has begun: line stays
    assert data["events"][0]["fights"][0]["odds_src"] == "market"
    again = market_card(market_at="2026-12-01T10:00:00Z")
    del again["events"][0]["start"]
    again["events"][0]["date"] = "2026-12-08"
    odds.add_odds(again, now=at("2026-12-07T23:59:00"))            # still open the evening before: line has run out
    assert "odds_src" not in again["events"][0]["fights"][0]


def test_add_odds_drops_a_market_tag_without_usable_odds():
    data = card(bout("Charles Oliveira", "37-12-0", "Diego Lopes", "29-8-0",
                     odds_src="market", market_for=["Charles Oliveira", "Diego Lopes"]))
    odds.add_odds(data)
    f = data["events"][0]["fights"][0]
    assert "odds_src" not in f and f["odds"] == [1.86, 1.91]


def test_main_rewrites_the_file_and_skips_a_missing_one(tmp_path, capsys):
    path = tmp_path / "ufc_events.json"
    path.write_text(json.dumps(card(bout("Charles Oliveira", "37-12-0", "Diego Lopes", "29-8-0")),
                               ensure_ascii=False), encoding="utf-8")
    odds.main([str(path), str(tmp_path / "missing.json")])
    assert json.loads(path.read_text(encoding="utf-8"))["events"][0]["fights"][0]["odds"] == [1.86, 1.91]
    assert "skip missing" in capsys.readouterr().out
