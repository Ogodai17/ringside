"""tests/history_replay.py: its core replay() on made-up data-file snapshots."""
import history_replay as hr


def fight(a, b, result=None, odds=(1.8, 2.0), slugs=None):
    f = {"fighter_a": {"name": a}, "fighter_b": {"name": b}, "result": result}
    if odds:
        f["odds"] = list(odds)
    if slugs:
        f["fighter_a"]["profile"] = f"https://www.onefc.com/athletes/{slugs[0]}/"
        f["fighter_b"]["profile"] = f"https://www.onefc.com/athletes/{slugs[1]}/"
    return f


def snap(when, promo, *fights, event="ONE Friday Fights 181", date="2026-12-04"):
    return when, promo, {"events": [{"name": event, "date": date, "fights": list(fights)}]}


WIN = {"winner": "a", "method": "Decision", "round": 3}


def states(rows):
    return {(r["fighter_a"], r["fighter_b"]): r["state"] for r in rows}


def test_fight_that_disappears_without_a_result_is_reported():
    rows = hr.replay([
        snap("t1", "ONE", fight("Nongbeer", "Duisekhan"), fight("Anane", "Rhenimi")),
        snap("t2", "ONE", fight("Anane", "Rhenimi", result=WIN)),
    ])
    assert states(rows) == {("Nongbeer", "Duisekhan"): "vanished"}
    row = rows[0]
    assert (row["first_seen"], row["last_seen"], row["snapshots"]) == ("t1", "t1", 1)
    assert (row["promotion"], row["event"], row["event_date"], row["synced"]) == (
        "ONE", "ONE Friday Fights 181", "2026-12-04", True)
    assert row["fight_key"] == hr.fight_key("ONE", "ONE Friday Fights 181", "Nongbeer", "Duisekhan")


def test_fight_that_got_a_result_before_leaving_is_fine():
    rows = hr.replay([
        snap("t1", "ONE", fight("Anane", "Rhenimi")),
        snap("t2", "ONE", fight("Anane", "Rhenimi", result=WIN)),
        snap("t3", "ONE", fight("Someone", "Else", result=WIN), event="ONE Friday Fights 182", date="2026-12-11"),
    ])
    assert rows == []


def test_cancelled_and_drawn_bouts_count_as_settled():
    void = {"winner": "void", "method": "Cancelled", "round": None}
    draw = {"winner": "draw", "method": "Draw", "round": 3}
    rows = hr.replay([
        snap("t1", "ONE", fight("A", "B", result=void), fight("C", "D", result=draw), fight("E", "F", result={"winner": None})),
        snap("t2", "ONE"),
    ])
    assert states(rows) == {("E", "F"): "vanished"}


def test_still_listed_without_a_result_is_open_only_after_the_event_date():
    history = [snap("t1", "ONE", fight("No ContestNC", "No ContestNC"))]
    assert hr.replay(history) == []
    assert hr.replay(history, as_of="2026-12-04") == []
    assert states(hr.replay(history, as_of="2026-12-05")) == {("No ContestNC", "No ContestNC"): "open"}


def test_flipped_bout_points_at_its_new_listing():
    rows = hr.replay([
        snap("t1", "ONE", fight("Panpayak", "Lamnamoonlek")),
        snap("t2", "ONE", fight("Lamnamoonlek", "Panpayak", result={"winner": "b", "method": "Decision", "round": 3})),
    ])
    assert states(rows) == {("Panpayak", "Lamnamoonlek"): "vanished"}
    assert rows[0]["became"] == "Lamnamoonlek v Panpayak (settled)"


def test_respelled_bout_is_recognised_by_its_profile_links():
    slugs = ("panpayak", "lamnamoonlek-tded99")
    rows = hr.replay([
        snap("t1", "ONE", fight("Panpayak", "Lamnamoonlek TDet99", slugs=slugs)),
        snap("t2", "ONE", fight("Panpayak", "Lamnamoonlek TDed99", slugs=slugs)),
    ], as_of="2026-12-01")
    assert states(rows) == {("Panpayak", "Lamnamoonlek TDet99"): "vanished"}
    assert rows[0]["became"] == "Panpayak v Lamnamoonlek TDed99 (no result)"


def test_each_promotion_is_followed_through_its_own_file():
    """A newer ONE snapshot must not make UFC fights look vanished."""
    rows = hr.replay([
        snap("t1", "UFC", fight("Hooper", "Padilla"), event="UFC 335", date="2026-12-12"),
        snap("t1", "ONE", fight("Anane", "Rhenimi")),
        snap("t2", "ONE", fight("Anane", "Rhenimi", result=WIN)),
    ], as_of="2026-12-14")
    assert states(rows) == {("Hooper", "Padilla"): "open"}
    assert rows[0]["promotion"] == "UFC"


def test_fight_without_odds_is_marked_as_never_synced():
    rows = hr.replay([snap("t1", "ONE", fight("A", "B", odds=None)), snap("t2", "ONE")])
    assert rows[0]["synced"] is False


def test_table_lists_every_row_and_says_so_when_there_are_none():
    rows = hr.replay([snap("t1", "ONE", fight("Nongbeer", "Duisekhan")), snap("t2", "ONE")])
    text = hr.table(rows)
    assert "Nongbeer v Duisekhan" in text and "vanished" in text and rows[0]["fight_key"] in text
    assert len(text.splitlines()) == 3
    assert hr.table([]) == "No fights were left without a result."


def test_cli_exits_0_even_when_the_history_cannot_be_read(tmp_path, capsys):
    assert hr.main(["--repo", str(tmp_path)]) == 0
    assert "Could not read the data history" in capsys.readouterr().out
