"""scraper/odds.py: the record-based odds model."""
import json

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
