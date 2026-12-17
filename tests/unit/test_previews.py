"""
How a preview page words a bout's result: generate_previews.result_line().
(The pages themselves are rebuilt by the daily workflow, not by the tests.)
"""
import json

import pytest

import generate_previews as gp
from saved import ROOT

A, B = "Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet"


def line(result, a=A, b=B):
    return gp.result_line({"fighter_a": {"name": a}, "fighter_b": {"name": b}, "result": result}).strip()


def badge(text):
    return f'<div class="result-badge">{text}</div>'


@pytest.mark.parametrize("result,text", [
    ({"winner": "a", "method": "KO/TKO", "round": 2, "finish": True}, f"Result: {A} wins via KO/TKO (Round 2)"),
    ({"winner": "b", "method": "Decision", "round": 3, "finish": False}, f"Result: {B} wins via Decision (Round 3)"),
    ({"winner": "b", "method": "Decision", "round": None, "finish": False}, f"Result: {B} wins via Decision"),
    ({"winner": "a", "method": None, "round": 1, "finish": True}, f"Result: {A} wins via finish (Round 1)"),
    ({"winner": "void", "method": "Cancelled", "round": None}, "Bout cancelled"),
])
def test_results_with_a_winner_and_cancelled_bouts_read_as_before(result, text):
    assert line(result) == badge(text)


@pytest.mark.parametrize("result,text", [
    # the three real bouts nobody won, as the scrapers report them
    ({"winner": "draw", "method": "No Contest", "round": None}, "Result: No Contest — picks refunded"),
    ({"winner": "draw", "method": "No Contest", "round": 2, "finish": True}, "Result: No Contest (Round 2) — picks refunded"),
    ({"winner": "draw", "method": "Draw", "round": 3, "finish": False}, "Result: Draw (Round 3) — picks refunded"),
    ({"winner": "draw", "method": None, "round": None}, "Result: Draw — picks refunded"),
])
def test_a_bout_nobody_won_is_not_worded_as_a_win(result, text):
    """It used to read "Result: Draw wins via No Contest"."""
    assert line(result) == badge(text)
    assert "wins" not in line(result)


def test_no_result_no_line():
    assert line(None) == ""


def test_names_are_escaped():
    assert "&lt;b&gt;" in line({"winner": "a", "method": "Decision", "round": 3}, a="<b>")


@pytest.mark.parametrize("data_file", ["events.json", "ufc_events.json"])
def test_no_result_in_the_data_files_is_worded_as_a_draw_winning(data_file):
    for ev in json.loads((ROOT / "data" / data_file).read_text(encoding="utf-8"))["events"]:
        for fight in ev["fights"]:
            assert "Draw wins" not in gp.result_line(fight)
