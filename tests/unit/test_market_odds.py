"""
scraper/market_odds.py: matching sportsbook lines to fights.

Only the pure parts — main()/fetch() call The Odds API and are not run here.
tests/market_odds_test.py (a plain script the daily workflow runs) covers the
same module end to end and is left as it is.
"""
from datetime import datetime, timezone

import pytest

import market_odds as mo
import odds


@pytest.mark.parametrize("name,want", [
    ("Waldo Cortes-Acosta", ["waldo", "cortes", "acosta"]),
    ("Uroš Medić", ["uros", "medic"]),
    ("Mateusz Rębecki", ["mateusz", "rebecki"]),
    ("A’Keitheon Whitner", ["akeitheon", "whitner"]),
    ("Denis Souza Jr.", ["denis", "souza", "jr"]),
    ("", []),
    (None, []),
])
def test_norm(name, want):
    assert mo.norm(name) == want


@pytest.mark.parametrize("a,b,same", [
    ("Uroš Medić", "Uros Medic", True),
    ("Waldo Cortes Acosta", "Waldo Cortes-Acosta", True),
    ("Charles Oliveira", "Charles 'Do Bronx' Oliveira", True),
    ("Ian Machado Garry", "Ian Garry", True),
    ("Charles Oliveira", "Charles Johnson", False),
    ("Charles Oliveira", "", False),
    ("", "", False),
])
def test_same_person(a, b, same):
    assert mo.same_person(a, b) is same


def test_same_surname_counts_as_the_same_person():
    """Loose on purpose; near() is what keeps namesakes on other cards apart."""
    assert mo.same_person("Bruno Silva", "Jose Silva") is True


@pytest.mark.parametrize("date,commence,want", [
    ("2026-12-12", "2026-12-13T02:00:00Z", True),
    ("2026-12-12", "2026-12-14T23:59:00Z", True),
    ("2026-12-12", "2026-12-15T00:00:00Z", False),
    ("2026-12-12", "2026-12-09T23:00:00Z", False),
    ("", "2026-12-13T02:00:00Z", True),
    ("2026-12-12", "", True),
    ("soon", "2026-12-13T02:00:00Z", True),
])
def test_near(date, commence, want):
    assert mo.near(date, commence) is want


def book(a, pa, b, pb, key="h2h"):
    return {"markets": [{"key": key, "outcomes": [{"name": a, "price": pa}, {"name": b, "price": pb}]}]}


def game(a="Charles Oliveira", b="Diego Lopes", when="2026-12-13T02:00:00Z", books=None):
    return {"home_team": a, "away_team": b, "commence_time": when,
            "bookmakers": books if books is not None else [book(a, 1.5, b, 2.6)]}


def card(status="upcoming", result=None):
    return {"events": [{"name": "UFC 335", "date": "2026-12-12", "status": status, "fights": [
        {"fighter_a": {"name": "Charles Oliveira"}, "fighter_b": {"name": "Diego Lopes"},
         "odds": [1.86, 1.91], "p_a": 0.507, "result": result},
        {"fighter_a": {"name": "Chase Hooper"}, "fighter_b": {"name": "Chris Padilla"},
         "odds": [1.86, 1.92], "p_a": 0.508, "result": None},
    ]}]}


def test_prices_reads_h2h_prices_for_one_fighter():
    g = game(books=[book("Charles Oliveira", 1.5, "Diego Lopes", 2.6),
                    book("Diego Lopes", 2.5, "Charles Oliveira", 1.55),
                    book("Charles Oliveira", 9.0, "Diego Lopes", 9.0, key="totals"),
                    book("Charles Oliveira", 1.0, "Diego Lopes", "2.4")])
    assert mo.prices(g, "Charles Oliveira") == [1.5, 1.55]
    assert mo.prices(g, "Diego Lopes") == [2.6, 2.5]


def test_apply_puts_the_line_on_the_matching_fight_only():
    data = card()
    assert mo.apply(data, [game()]) == (1, 2)
    priced, other = data["events"][0]["fights"]
    assert (priced["odds"], priced["odds_src"], priced["market_for"]) == (
        [1.5, 2.6], "market", ["Charles Oliveira", "Diego Lopes"])
    assert priced["p_a"] == pytest.approx((1 / 1.5) / (1 / 1.5 + 1 / 2.6), abs=0.001)
    assert other["odds"] == [1.86, 1.92] and "odds_src" not in other


def test_apply_matches_a_feed_that_lists_the_fighters_the_other_way_round():
    data = card()
    mo.apply(data, [game(a="Diego Lopes", b="Charles Oliveira",
                         books=[book("Diego Lopes", 2.6, "Charles Oliveira", 1.5)])])
    assert data["events"][0]["fights"][0]["odds"] == [1.5, 2.6]


def test_apply_takes_the_median_across_bookmakers():
    data = card()
    mo.apply(data, [game(books=[book("Charles Oliveira", 1.4, "Diego Lopes", 2.9),
                                book("Charles Oliveira", 1.5, "Diego Lopes", 2.6),
                                book("Charles Oliveira", 1.9, "Diego Lopes", 2.0)])])
    assert data["events"][0]["fights"][0]["odds"] == [1.5, 2.6]


def test_apply_leaves_completed_events_and_decided_fights_alone():
    done = card(status="completed")
    assert mo.apply(done, [game()]) == (0, 0)
    assert "odds_src" not in done["events"][0]["fights"][0]
    decided = card(result={"winner": "b"})
    assert mo.apply(decided, [game()]) == (0, 1)
    assert "odds_src" not in decided["events"][0]["fights"][0]


def test_apply_ignores_a_game_on_another_date():
    data = card()
    assert mo.apply(data, [game(when="2027-03-01T02:00:00Z")]) == (0, 2)


def test_apply_needs_a_price_for_both_fighters():
    data = card()
    one_sided = game(books=[{"markets": [{"key": "h2h", "outcomes": [{"name": "Charles Oliveira", "price": 1.5}]}]}])
    assert mo.apply(data, [one_sided]) == (0, 2)


def test_apply_never_offers_a_line_better_than_fair():
    data = card()
    mo.apply(data, [game(books=[book("Charles Oliveira", 2.1, "Diego Lopes", 2.1)])])
    oa, ob = data["events"][0]["fights"][0]["odds"]
    assert 1.0 <= 1 / oa + 1 / ob <= 1.05


def test_apply_writes_down_when_each_line_was_set():
    """odds.py reads "market_at" to take a line off again once the feed has
    stopped confirming it (see test_odds.py)."""
    data = card()
    mo.apply(data, [game()], now=datetime(2026, 12, 1, 10, 0, 5, tzinfo=timezone.utc))
    priced, other = data["events"][0]["fights"]
    assert priced["market_at"] == "2026-12-01T10:00:05Z" and "market_at" not in other
    # a later run that prices the fight again confirms the line: the time moves on
    mo.apply(data, [game()], now=datetime(2026, 12, 2, 10, 30, tzinfo=timezone.utc))
    assert priced["market_at"] == "2026-12-02T10:30:00Z"
    # ...and one that doesn't price it leaves the line and its time as they are
    mo.apply(data, [], now=datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc))
    assert (priced["odds"], priced["market_at"]) == ([1.5, 2.6], "2026-12-02T10:30:00Z")


def test_apply_dates_a_line_by_the_clock_when_no_time_is_given():
    data = card()
    before = datetime.now(timezone.utc).replace(microsecond=0)
    mo.apply(data, [game()])
    set_at = datetime.fromisoformat(data["events"][0]["fights"][0]["market_at"].replace("Z", "+00:00"))
    assert before <= set_at <= datetime.now(timezone.utc)


def test_main_says_what_happens_to_the_lines_when_none_could_be_fetched(monkeypatch, capsys):
    """It used to say "keeping record-based odds", which stopped being true
    when the scrapers began to carry a line from run to run."""
    monkeypatch.delenv("ODDS_API_KEY", raising=False)
    assert mo.main(["/nonexistent.json"]) == 0
    monkeypatch.setenv("ODDS_API_KEY", "not-a-real-key")

    def down():
        raise OSError("no answer")
    monkeypatch.setattr(mo, "fetch", down)
    assert mo.main(["/nonexistent.json"]) == 0
    said = capsys.readouterr().out
    assert "keeping record-based odds" not in said
    assert said.count(f"stays for {odds.MARKET_LINE_HOURS} hours after it was last confirmed") == 2
    assert "::warning title=Market odds::Odds API call failed (OSError)" in said
