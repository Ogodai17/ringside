"""
tests/stress.py, the part that failed every scheduled run from 2026-12-13 on:
"Market-line tag shows on exactly the market-priced fight — event -1, tags 0".

The check marks one upcoming fight as priced by a sportsbook and looks for
the tag on the page. It only ever looked for that fight in the UFC file, and
after UFC 335 (the last card ESPN lists for 2026) the UFC file had no
upcoming card at all — nothing was wrong with the site.

stress.py itself needs a browser, so only its helper is run here: the
function is cut out of the file by name and run on made-up data folders.
"""
import ast
import json
from datetime import date
from pathlib import Path

import pytest

from saved import ROOT

STRESS = ROOT / "tests" / "stress.py"


@pytest.fixture(scope="module")
def put_market_line():
    tree = ast.parse(STRESS.read_text(encoding="utf-8"))
    found = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "put_market_line_on_one_fight"]
    assert found, "put_market_line_on_one_fight() not found in tests/stress.py — renamed?"
    scope = {"json": json, "date": date, "Path": Path}
    exec(compile(ast.Module(body=found, type_ignores=[]), str(STRESS), "exec"), scope)
    return scope["put_market_line_on_one_fight"]


def fight(a, b, **extra):
    return {"fighter_a": {"name": a}, "fighter_b": {"name": b}, "odds": [1.9, 1.9], "result": None, **extra}


def site(tmp_path, ufc, one):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "ufc_events.json").write_text(json.dumps({"events": ufc}), encoding="utf-8")
    (tmp_path / "data" / "events.json").write_text(json.dumps({"events": one}), encoding="utf-8")
    return tmp_path


def market_fights(folder):
    out = []
    for name in ("ufc_events.json", "events.json"):
        for ev in json.loads((folder / "data" / name).read_text(encoding="utf-8"))["events"]:
            out += [(name, f["fighter_a"]["name"], f["odds"], f["market_for"]) for f in ev["fights"] if f.get("odds_src") == "market"]
    return out


DONE = {"name": "UFC 335", "date": "2026-12-12", "start": "2026-12-12T22:00:00Z", "status": "completed",
        "fights": [fight("Charles Oliveira", "Diego Lopes", result={"winner": "b"}, odds_src="market", market_for=["x", "y"])]}
NEXT_UFC = {"name": "UFC 336", "date": "2027-01-23", "start": "2027-01-24T03:00:00Z", "status": "upcoming",
            "fights": [fight("A", "B"), fight("C", "D", odds_src="market", market_for=["C", "D"])]}
NEXT_ONE = {"name": "ONE Fight Night 50", "date": "2026-12-19", "status": "upcoming", "fights": [fight("E", "F"), fight("G", "H")]}


def test_a_ufc_fight_is_marked_when_there_is_an_upcoming_ufc_card(tmp_path, put_market_line):
    folder = site(tmp_path, [DONE, NEXT_UFC], [NEXT_ONE])
    assert put_market_line(folder, today="2026-12-14") == "ufc_events.json"
    assert market_fights(folder) == [("ufc_events.json", "A", [1.75, 2.1], ["A", "B"])]     # that one and no other


def test_a_one_fight_is_marked_when_the_ufc_file_has_no_upcoming_card(tmp_path, put_market_line):
    """The data as it stood on 2026-12-13/14."""
    folder = site(tmp_path, [DONE], [NEXT_ONE])
    assert put_market_line(folder, today="2026-12-14") == "events.json"
    assert market_fights(folder) == [("events.json", "E", [1.75, 2.1], ["E", "F"])]


def test_nothing_is_marked_when_no_card_is_still_open_for_picks(tmp_path, put_market_line):
    today_card = {**NEXT_ONE, "date": "2026-12-14"}                # picks close when the event's day starts
    decided = {**NEXT_ONE, "date": "2026-12-20", "fights": [fight("E", "F", result={"winner": "a"})]}
    folder = site(tmp_path, [DONE], [today_card, decided])
    assert put_market_line(folder, today="2026-12-14") is None
    assert market_fights(folder) == []


def test_a_fight_that_is_off_its_card_is_not_the_one_marked(tmp_path, put_market_line):
    """A bout the page has stopped showing, or any bout of a card the source
    no longer lists, takes no picks and shows no tag: the next card's first
    fight is taken instead."""
    off_card_bout = {**NEXT_UFC, "fights": [fight("A", "B", missing={"since": "2026-12-13T10:00:00Z", "reads": 1}), fight("C", "D")]}
    off_schedule = {**NEXT_ONE, "name": "ONE Gone Night", "unlisted": {"since": "2026-12-13T10:00:00Z", "reads": 1}}
    folder = site(tmp_path, [DONE, off_card_bout], [off_schedule, NEXT_ONE])
    assert put_market_line(folder, today="2026-12-14") == "events.json"
    assert market_fights(folder) == [("events.json", "E", [1.75, 2.1], ["E", "F"])]


def test_it_works_on_the_data_files_in_the_repository(tmp_path, put_market_line):
    (tmp_path / "data").mkdir()
    for name in ("events.json", "ufc_events.json"):
        (tmp_path / "data" / name).write_text((ROOT / "data" / name).read_text(encoding="utf-8"), encoding="utf-8")
    where = put_market_line(tmp_path, today="2000-01-01")           # long ago: every card that isn't over counts
    upcoming = any(ev.get("status") != "completed" and ev.get("fights") and not ev["fights"][0].get("result")
                   for name in ("events.json", "ufc_events.json")
                   for ev in json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))["events"])
    assert (where is not None) == upcoming
    assert len(market_fights(tmp_path)) == (1 if upcoming else 0)


def test_the_check_is_skipped_with_a_warning_not_failed_when_nothing_can_be_marked():
    text = STRESS.read_text(encoding="utf-8")
    body = text[text.index("def t_odds(browser):"):text.index("def t_share_and_stats(browser):")]
    assert "put_market_line_on_one_fight(d)" in body
    assert 'record("WARN", "Market-line tag shows on exactly the market-priced fight"' in body
