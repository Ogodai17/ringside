"""
Bouts and cards that disappear, UFC: whole runs of scraper/scrape_ufc.py, one
after another, with the saved ESPN scoreboards standing in for the feed. A
bout is "pulled" by taking its competition out of a copy of the scoreboard;
putting it back plays a glitch that passed.

The rules themselves are in scraper/off_card.py (tested on made-up cards in
test_off_card.py); the same sequences for ONE are in test_vanished_one.py.
"""
import copy
import json
from datetime import datetime, timezone

import pytest

import odds
import scrape_ufc as su
import sync_db
from saved import load_espn
from test_scrape_ufc import as_scheduled

VOID = {"winner": "void", "method": "Cancelled", "round": None}
UFC335, FIGHT_NIGHT = "600061401", "600062700"          # ESPN's event numbers
PULLED = "401938970"                                    # ESPN's number of the bout these tests pull from UFC 335
NO_CARD = load_espn("20261219")                         # what ESPN answers for a day without a card: "events": []


def cal_entry(label, event_id, *when):
    return {"label": label, "id": event_id, "start": datetime(*when, tzinfo=timezone.utc)}


CAL_335 = cal_entry("UFC 335: Oliveira vs. Lopes", UFC335, 2026, 12, 13, 1)
CAL_FN = cal_entry("UFC Fight Night: Adesanya vs Kopylov", FIGHT_NIGHT, 2026, 12, 5, 15)


def board(key="20261212", scheduled=True, without=()):
    """The saved scoreboard of that day; scheduled=True as ESPN showed it
    before fight night; without = bout numbers to leave out."""
    b = load_espn(key)
    if scheduled:
        b["events"][0] = as_scheduled(b["events"][0])
    b["events"][0]["competitions"] = [c for c in b["events"][0]["competitions"] if c["id"] not in without]
    return b


@pytest.fixture
def run(tmp_path, monkeypatch, ufc_now):
    """run(when, {date: scoreboard}, calendar=[entries]) — one whole run of
    the UFC scraper at that moment (UTC). A date that isn't given gets no
    answer from "ESPN". Returns the events written, by ESPN's event number;
    None when the run stopped without writing. run.asked lists the dates
    asked for in the latest run."""
    def go(when, boards, calendar=(CAL_335,), args=()):
        go.asked = []

        def fake_get_json(url, params=None, retries=2):
            go.asked.append(params["dates"])
            return copy.deepcopy(boards.get(params["dates"]))
        monkeypatch.setattr(su, "get_calendar", lambda: list(calendar))
        monkeypatch.setattr(su, "get_json", fake_get_json)
        ufc_now(when + ":00+00:00")
        monkeypatch.setattr("sys.argv", ["scrape_ufc.py", "--out", str(tmp_path), *args])
        try:
            su.main()
        except SystemExit:
            return None
        return {e["source_id"]: e for e in json.loads((tmp_path / "ufc_events.json").read_text(encoding="utf-8"))["events"]}
    return go


def bout(ev, number=PULLED):
    found = [f for f in ev["fights"] if f.get("source_id") == number]
    assert len(found) == 1, f"bout {number}: {len(found)} in the file"
    return found[0]


def plain(fight):
    """A bout without its "id" — its place on the card, which follows the feed."""
    return {k: v for k, v in fight.items() if k != "id"}


def others(ev, number=PULLED):
    return [plain(f) for f in ev["fights"] if f.get("source_id") != number]


FULL = {"20261212": board()}
GONE = {"20261212": board(without=[PULLED])}


# ── one bout ────────────────────────────────────────────────────────────────

def test_one_read_without_a_bout_voids_nothing(run, capsys):
    first = run("2026-12-01T10:00", FULL)[UFC335]
    out = run("2026-12-02T10:00", GONE)[UFC335]
    gone = bout(out)
    assert gone["key"] == bout(first)["key"] and gone["result"] is None
    assert gone["missing"] == {"since": "2026-12-02T10:00:00Z", "reads": 1}
    assert out["fights"][-1] == gone and len(out["fights"]) == 13 and out["fight_count"] == 13
    assert others(out) == others(first)
    assert f"[off the card for now] UFC 335: {gone['fighter_a']['name']} v {gone['fighter_b']['name']} (key {gone['key']})" \
        in capsys.readouterr().out


def test_two_reads_two_hours_apart_void_nothing(run):
    """The two Sunday-morning runs after a fight night, 05:30 and 07:30."""
    run("2026-12-05T10:00", FULL)
    run("2026-12-06T05:30", GONE)
    out = run("2026-12-06T07:30", GONE)[UFC335]
    assert bout(out)["result"] is None and bout(out)["missing"] == {"since": "2026-12-06T05:30:00Z", "reads": 2}
    out = run("2026-12-06T10:00", GONE)[UFC335]
    assert bout(out)["result"] is None and bout(out)["missing"]["reads"] == 3


def test_two_reads_a_day_apart_void_exactly_that_bout(run, capsys):
    first = run("2026-12-01T10:00", FULL)[UFC335]
    run("2026-12-02T10:00", GONE)
    capsys.readouterr()
    out = run("2026-12-03T10:00", GONE)[UFC335]
    gone = bout(out)
    assert gone["result"] == VOID and "missing" not in gone and gone["key"] == bout(first)["key"]
    assert others(out) == others(first) and all(f["result"] is None for f in others(out))
    said = capsys.readouterr().out
    assert said.count("::notice title=UFC bout cancelled::UFC 335: ") == 1
    assert "has been off the card since 2026-12-02T10:00:00Z (2 reads in a row)" in said
    again = run("2026-12-04T10:00", GONE)[UFC335]
    assert again == out                                         # it stays in the file, cancelled
    assert "::notice title=UFC bout cancelled::" not in capsys.readouterr().out


def test_a_bout_that_reappears_before_it_is_cancelled_is_as_it_was(run, capsys):
    first = run("2026-12-01T10:00", FULL)[UFC335]
    run("2026-12-02T10:00", GONE)
    out = run("2026-12-03T10:00", FULL)[UFC335]
    assert out == first
    assert "[back on the card] UFC 335:" in capsys.readouterr().out
    out = run("2026-12-04T10:00", GONE)[UFC335]
    assert bout(out)["missing"] == {"since": "2026-12-04T10:00:00Z", "reads": 1}


def test_half_the_card_gone_is_not_believed_at_first(run, capsys):
    """ESPN's answer suddenly holds 6 of 13 bouts: more likely a broken
    answer than seven bouts called off at once. Marked, nothing cancelled —
    not on the first read and not on three reads within a day. When the
    answer is whole again, nothing happened."""
    first = run("2026-12-01T10:00", FULL)[UFC335]
    seven = [c["id"] for c in board()["events"][0]["competitions"]][:7]
    for n, when in enumerate(("2026-12-02T10:00", "2026-12-03T05:30", "2026-12-03T07:30"), 1):
        capsys.readouterr()
        out = run(when, {"20261212": board(without=seven)})[UFC335]
        assert {f["key"] for f in out["fights"]} == {f["key"] for f in first["fights"]}
        assert all(f["result"] is None for f in out["fights"])
        marked = [f for f in out["fights"] if "missing" in f]
        assert {f["source_id"] for f in marked} == set(seven)
        assert all(f["missing"] == {"since": None, "reads": 0, "doubted": {"since": "2026-12-02T10:00:00Z", "reads": n}}
                   for f in marked)
        said = capsys.readouterr().out
        assert said.count("::warning title=UFC read not trusted::UFC 335: 7 of the 13 bouts") == 1
        assert "cancelled, picks refunded" not in said
    assert {f["key"]: plain(f) for f in run("2026-12-03T10:00", FULL)[UFC335]["fights"]} == {f["key"]: plain(f) for f in first["fights"]}


def test_half_of_a_small_card_gone_for_good_is_cancelled_on_the_third_read_two_days_on(run, capsys):
    """A card announced with four bouts loses two of them together, and they
    stay away. Half at once is not believed on a single read — but the same
    two missing on three reads in a row over 48 hours is, and they are
    cancelled then. (Before, they were never cancelled: 29 daily reads, 29
    warnings, and the bouts "off the card for now" to the end.)"""
    ids = [c["id"] for c in board()["events"][0]["competitions"]]
    four, two = {"20261212": board(without=ids[4:])}, {"20261212": board(without=ids[2:])}
    first = run("2026-11-01T10:00", four)[UFC335]
    assert len(first["fights"]) == 4
    run("2026-11-02T10:00", two)
    out = run("2026-11-03T10:00", two)[UFC335]
    assert all(f["result"] is None for f in out["fights"])
    assert [f.get("missing", {}).get("doubted") for f in out["fights"]] == [None, None] + [{"since": "2026-11-02T10:00:00Z", "reads": 2}] * 2
    capsys.readouterr()
    out = run("2026-11-04T10:00", two)[UFC335]
    assert {f["key"] for f in out["fights"]} == {f["key"] for f in first["fights"]}
    assert [f["result"] for f in out["fights"]] == [None, None, VOID, VOID]
    assert not any("missing" in f for f in out["fights"])
    said = capsys.readouterr().out
    assert said.count("::notice title=UFC bout cancelled::UFC 335: ") == 2 and "read not trusted" not in said
    # and every later run is quiet
    for when in ("2026-11-05T10:00", "2026-11-20T10:00"):
        capsys.readouterr()
        assert run(when, two)[UFC335] == out
        assert "::warning" not in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["nothing", "no bouts"])
def test_a_run_without_an_answer_for_the_card_counts_nothing(run, answer, capsys):
    emptied = board()
    emptied["events"][0]["competitions"] = []
    bad = {} if answer == "nothing" else {"20261212": emptied}
    cal = (CAL_FN, CAL_335)
    fn = {"20261205": board("20261205", scheduled=False)}
    run("2026-12-07T10:00", {**FULL, **fn}, cal)
    marked = run("2026-12-08T10:00", {**GONE, **fn}, cal)[UFC335]
    for when in ("2026-12-09T10:00", "2026-12-10T10:00"):
        out = run(when, {**bad, **fn}, cal)[UFC335]
        assert out == marked                                    # exactly as saved: one read counted, as before
        assert "::warning title=UFC card not updated::UFC 335" in capsys.readouterr().out
    out = run("2026-12-11T10:00", {**GONE, **fn}, cal)[UFC335]  # the second read that misses it, three days after the first
    assert bout(out)["result"] == VOID


def test_a_cancelled_bout_that_comes_back_is_a_new_bout_that_takes_picks(run, capsys, tmp_path, monkeypatch):
    first = run("2026-12-01T10:00", FULL)[UFC335]
    run("2026-12-02T10:00", GONE)
    cancelled = run("2026-12-03T10:00", GONE)[UFC335]
    capsys.readouterr()
    out = run("2026-12-05T10:00", FULL)[UFC335]
    new, old = [f for f in out["fights"] if f.get("source_id") == PULLED]
    assert plain(old) == {**plain(bout(cancelled)), "relisted": True} and old["result"] == VOID
    assert new["result"] is None and "missing" not in new and "relisted" not in new
    names = (new["fighter_a"]["name"], new["fighter_b"]["name"])
    assert new["key"] == sync_db.fight_key("UFC", "UFC 335", *names, again=2) != old["key"] == bout(first)["key"]
    assert "[back after being cancelled] UFC 335:" in capsys.readouterr().out
    # the run after changes nothing and gives no third key
    assert run("2026-12-06T10:00", FULL)[UFC335] == out
    # what goes to the database: the old key void, the new one open and on the card
    import odds
    data = json.loads((tmp_path / "ufc_events.json").read_text(encoding="utf-8"))
    odds.add_odds(data)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "ufc_events.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(sync_db, "ROOT", tmp_path)
    sent = {r["fight_key"]: r for r in sync_db.rows_from_data("2026-12-06T10:07:00Z")}
    assert len(sent) == 14 and sent[old["key"]]["result_winner"] == "void"
    assert "result_winner" not in sent[new["key"]] and sent[new["key"]]["last_seen_at"] == "2026-12-06T10:07:00Z"


# ── fight night and after ───────────────────────────────────────────────────

def test_a_bout_pulled_on_fight_day_is_cancelled_by_the_results_not_by_the_clock(run, capsys):
    """Off the card on the morning of the 12th. The card starts at 22:00 UTC.
    At 05:30 and 07:30 the next morning the bout has been missing for three
    reads and more than 20 hours — but the card started less than 12 hours
    ago and the feed is still moving: nothing is cancelled. Once the card is
    over and the feed shows its results without the bout: cancelled."""
    first = run("2026-12-11T10:00", FULL)[UFC335]
    run("2026-12-12T10:00", GONE)
    finished = {"20261212": board(scheduled=False, without=[PULLED])}
    run("2026-12-13T05:30", finished)
    out = run("2026-12-13T07:30", finished)[UFC335]
    assert bout(out)["result"] is None and bout(out)["missing"] == {"since": "2026-12-12T10:00:00Z", "reads": 3}
    assert "cancelled, picks refunded" not in capsys.readouterr().out
    out = run("2026-12-13T10:30", finished)[UFC335]                     # 12.5 hours after the start
    assert bout(out)["result"] == VOID and bout(out)["key"] == bout(first)["key"]
    assert sum(1 for f in out["fights"] if f["result"] and f["result"]["winner"] != "void") == 12
    assert "::notice title=UFC bouts cancelled::UFC 335: 1 bout(s) not on the results page" in capsys.readouterr().out


def test_a_bout_first_missed_after_the_card_is_cancelled_when_the_results_are_in(run):
    """Never seen missing before the card (the last run before it still had
    the bout): the finished card's results without it are enough."""
    run("2026-12-12T10:00", FULL)
    out = run("2026-12-13T10:30", {"20261212": board(scheduled=False, without=[PULLED])})[UFC335]
    assert bout(out)["result"] == VOID


def test_a_finished_feed_that_lacks_a_third_of_the_card_cancels_nothing(run, capsys):
    run("2026-12-12T10:00", FULL)
    four = [c["id"] for c in board()["events"][0]["competitions"]][:4]
    out = run("2026-12-13T10:30", {"20261212": board(scheduled=False, without=four)})[UFC335]
    assert all(f["result"] is None and f["missing"]["reads"] == 1 for f in out["fights"] if f["source_id"] in four)
    assert "::warning title=UFC bouts not cancelled::4 of 13 saved bouts" in capsys.readouterr().out


# ── 14 days in the file ─────────────────────────────────────────────────────

FN_DONE = {"20261205": board("20261205", scheduled=False)}


def test_a_finished_card_stays_14_days_however_many_newer_cards_have_finished(run):
    """With room for one finished card only (--max-completed 1), the Fight
    Night of the 5th used to leave the file as soon as UFC 335 was over."""
    only_one = ("--max-completed", "1")
    cal = (CAL_FN, CAL_335)
    first = run("2026-12-07T10:00", {**FULL, **FN_DONE}, cal, only_one)
    assert list(first) == [UFC335, FIGHT_NIGHT]
    over = {"20261212": board(scheduled=False)}
    out = run("2026-12-14T10:00", {**over, **FN_DONE}, cal, only_one)
    assert list(out) == [UFC335, FIGHT_NIGHT] and out[FIGHT_NIGHT] == first[FIGHT_NIGHT]
    assert "20261205" in run.asked                              # read again although every bout has its result (14 days)
    # The card's start is its first prelims, 14:50 UTC (ESPN lists the event at 15:00)
    assert first[FIGHT_NIGHT]["start"] == "2026-12-05T14:50:00Z"
    assert list(run("2026-12-19T14:49", {**over, **FN_DONE}, cal, only_one)) == [UFC335, FIGHT_NIGHT]   # 14 days less a minute
    assert list(run("2026-12-19T14:51", {**over, **FN_DONE}, cal, only_one)) == [UFC335]


def test_a_finished_card_is_read_again_while_a_bout_has_no_result(run):
    only_one = ("--max-completed", "1")
    cal = (CAL_FN, CAL_335)
    late = board("20261205", scheduled=False)
    comp = late["events"][0]["competitions"][3]
    comp["status"]["type"] = {"id": "1", "name": "STATUS_SCHEDULED", "state": "pre", "completed": False}   # no result yet
    for c in comp["competitors"]:
        c["winner"] = False
    first = run("2026-12-07T10:00", {**FULL, "20261205": late}, cal, only_one)
    waiting = bout(first[FIGHT_NIGHT], comp["id"])
    assert waiting["result"] is None and sum(1 for f in first[FIGHT_NIGHT]["fights"] if f["result"]) == 13
    over = {"20261212": board(scheduled=False)}
    out = run("2026-12-14T10:00", {**over, "20261205": late}, cal, only_one)        # 335 is the one finished card in the window
    assert "20261205" in run.asked and bout(out[FIGHT_NIGHT], comp["id"])["result"] is None
    out = run("2026-12-15T10:00", {**over, **FN_DONE}, cal, only_one)               # the late result arrives
    got = bout(out[FIGHT_NIGHT], comp["id"])
    assert got["result"]["winner"] in ("a", "b") and got["key"] == waiting["key"]
    run("2026-12-16T10:00", {**over, **FN_DONE}, cal, only_one)
    assert "20261205" in run.asked                              # complete now, and still read: a result may yet be corrected


def test_a_result_espn_corrects_on_day_ten_reaches_the_file(run, capsys):
    """Ten days after the Fight Night, beyond --max-completed, ESPN swaps a
    winner. The card is read again, the file takes ESPN's result, and the
    run's log says which bout and both results (Discord does not post it)."""
    only_one = ("--max-completed", "1")
    cal = (CAL_FN, CAL_335)
    first = run("2026-12-07T10:00", {**FULL, **FN_DONE}, cal, only_one)
    fixed = board("20261205", scheduled=False)
    comp = fixed["events"][0]["competitions"][3]
    for c in comp["competitors"]:
        c["winner"] = not c["winner"]
    before = bout(first[FIGHT_NIGHT], comp["id"])["result"]["winner"]
    capsys.readouterr()
    out = run("2026-12-15T10:00", {"20261212": board(scheduled=False), "20261205": fixed}, cal, only_one)
    got = bout(out[FIGHT_NIGHT], comp["id"])
    assert got["result"]["winner"] == {"a": "b", "b": "a"}[before]
    assert got["key"] == bout(first[FIGHT_NIGHT], comp["id"])["key"]
    notes = [line for line in capsys.readouterr().out.splitlines() if line.startswith("::notice title=UFC result corrected::")]
    assert len(notes) == 1 and got["key"] in notes[0]


def test_a_finished_card_that_is_gone_from_espns_calendar_stays_14_days_too(run):
    """January: ESPN's calendar turns to the new season and no longer lists
    December's cards. They are in the file by their own saved start time."""
    first = run("2026-12-07T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    over = {"20261212": board(scheduled=False)}
    out = run("2026-12-14T10:00", over, (CAL_335,))
    assert out[FIGHT_NIGHT] == first[FIGHT_NIGHT]
    assert FIGHT_NIGHT not in run("2026-12-20T10:00", over, (CAL_335,))


def test_a_finished_card_no_run_can_read_is_kept_as_saved(run):
    late = board("20261205", scheduled=False)
    late["events"][0]["competitions"][3]["status"]["type"] = {"name": "STATUS_SCHEDULED", "completed": False}
    first = run("2026-12-07T10:00", {**FULL, "20261205": late}, (CAL_FN, CAL_335))
    out = run("2026-12-14T10:00", {"20261212": board(scheduled=False)}, (CAL_335,))  # no answer for the 5th
    assert out[FIGHT_NIGHT] == first[FIGHT_NIGHT]


# ── a whole card that leaves ESPN's calendar ────────────────────────────────

def test_a_card_off_the_calendar_that_the_scoreboard_still_shows_just_stays(run, capsys):
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    capsys.readouterr()
    for when in ("2026-12-02T10:00", "2026-12-03T10:00", "2026-12-04T10:00", "2026-12-05T10:00"):
        out = run(when, {**FULL, **FN_DONE}, (CAL_FN,))
        assert out[UFC335] == first[UFC335] and "unlisted" not in out[UFC335]
        assert capsys.readouterr().out.count("::warning title=UFC card not on the calendar::UFC 335 (2026-12-12)") == 1


def test_a_card_that_is_gone_everywhere_is_kept_then_cancelled_after_three_runs_over_two_days(run, capsys):
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    gone = {"20261212": NO_CARD, **FN_DONE}
    out = run("2026-12-02T10:00", gone, (CAL_FN,))
    assert out[UFC335] == {**first[UFC335], "unlisted": {"since": "2026-12-02T10:00:00Z", "reads": 1}}
    out = run("2026-12-03T10:00", gone, (CAL_FN,))
    assert out[UFC335]["unlisted"]["reads"] == 2 and all(f["result"] is None for f in out[UFC335]["fights"])
    out = run("2026-12-03T12:00", gone, (CAL_FN,))                      # a third run, 26 hours on: too soon
    assert out[UFC335]["unlisted"]["reads"] == 3 and all(f["result"] is None for f in out[UFC335]["fights"])
    capsys.readouterr()
    out = run("2026-12-04T10:00", gone, (CAL_FN,))
    assert [f["result"] for f in out[UFC335]["fights"]] == [VOID] * 13
    assert [f["key"] for f in out[UFC335]["fights"]] == [f["key"] for f in first[UFC335]["fights"]]
    assert out[UFC335]["unlisted"] == {"since": "2026-12-02T10:00:00Z", "reads": 4, "cancelled": "2026-12-04T10:00:00Z"}
    assert out[FIGHT_NIGHT] == first[FIGHT_NIGHT]
    said = capsys.readouterr().out
    assert said.count("::notice title=UFC card cancelled::UFC 335 (2026-12-12)") == 1 and "::warning" not in said
    # kept, cancelled, until 14 days after its day
    assert run("2026-12-20T10:00", gone, (CAL_FN,))[UFC335]["fights"] == out[UFC335]["fights"]
    assert UFC335 not in run("2026-12-27T10:00", gone, (CAL_FN,))


def test_no_answer_from_espn_does_not_count_against_a_card_off_the_calendar(run, capsys):
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    for when in ("2026-12-02T10:00", "2026-12-03T10:00", "2026-12-04T10:00", "2026-12-05T10:00"):
        capsys.readouterr()
        out = run(when, FN_DONE, (CAL_FN,))                              # the scoreboard of the 12th doesn't answer
        assert out[UFC335] == first[UFC335]
        said = capsys.readouterr().out
        assert said.count("::warning title=UFC card not updated::UFC 335: Oliveira vs. Lopes (2026-12-12) is not on ESPN's calendar") == 1
        assert "no longer listed" not in said
    # ...and a run without an answer neither adds to a count that has begun nor ends it
    gone = {"20261212": NO_CARD, **FN_DONE}
    run("2026-12-06T10:00", gone, (CAL_FN,))
    out = run("2026-12-07T10:00", FN_DONE, (CAL_FN,))
    assert out[UFC335]["unlisted"] == {"since": "2026-12-06T10:00:00Z", "reads": 1}
    out = run("2026-12-08T10:00", gone, (CAL_FN,))
    assert out[UFC335]["unlisted"] == {"since": "2026-12-06T10:00:00Z", "reads": 2}


def test_a_card_is_not_called_off_once_its_start_time_has_come(run, capsys):
    """Off the calendar and the scoreboard since two days before, on two
    runs. The third run comes when the card should be under way (it starts
    at 22:00 UTC on the 12th) and later ones after it: nothing more is
    counted and nothing is cancelled — what is still open then is refunded
    by the database, 10 days after the date."""
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    gone = {"20261212": NO_CARD, "20261213": NO_CARD, **FN_DONE}
    run("2026-12-10T21:00", gone, (CAL_FN,))
    run("2026-12-11T21:00", gone, (CAL_FN,))
    capsys.readouterr()
    for when in ("2026-12-12T22:30", "2026-12-13T05:30", "2026-12-14T10:00", "2026-12-20T10:00"):
        out = run(when, gone, (CAL_FN,))
        assert out[UFC335]["unlisted"] == {"since": "2026-12-10T21:00:00Z", "reads": 2}
        assert out[UFC335]["fights"] == first[UFC335]["fights"]
    assert "cancelled" not in capsys.readouterr().out


def test_a_card_that_is_back_on_the_calendar_before_it_was_cancelled_is_as_it_was(run):
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    gone = {"20261212": NO_CARD, **FN_DONE}
    run("2026-12-02T10:00", gone, (CAL_FN,))
    run("2026-12-03T10:00", gone, (CAL_FN,))
    out = run("2026-12-04T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    assert out[UFC335] == first[UFC335]
    out = run("2026-12-05T10:00", gone, (CAL_FN,))
    assert out[UFC335]["unlisted"] == {"since": "2026-12-05T10:00:00Z", "reads": 1}


def test_a_cancelled_card_that_is_listed_again_comes_back_as_new_bouts(run):
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    gone = {"20261212": NO_CARD, **FN_DONE}
    for when in ("2026-12-02T10:00", "2026-12-03T10:00", "2026-12-04T10:00"):
        run(when, gone, (CAL_FN,))
    out = run("2026-12-05T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))[UFC335]
    assert "unlisted" not in out and len(out["fights"]) == 26
    new, old = out["fights"][:13], out["fights"][13:]
    assert [f["key"] for f in old] == [f["key"] for f in first[UFC335]["fights"]]
    assert all(f["result"] == VOID and f["relisted"] is True for f in old)
    assert all(f["result"] is None and "relisted" not in f for f in new)
    assert len({f["key"] for f in new} | {f["key"] for f in old}) == 26


def test_a_postponed_card_keeps_its_bouts_and_just_changes_its_date(run):
    """ESPN moves UFC 335 a week on and keeps its event number: the same
    card. Every bout keeps its key and its side; only date and start change."""
    first = run("2026-12-01T10:00", FULL)[UFC335]
    later = board()
    later["events"][0]["date"] = "2026-12-19T22:00Z"
    moved = cal_entry("UFC 335: Oliveira vs. Lopes", UFC335, 2026, 12, 20, 1)
    out = run("2026-12-02T10:00", {"20261219": later}, (moved,))[UFC335]
    assert (out["date"], out["start"]) == ("2026-12-19", "2026-12-19T22:00:00Z")
    assert out == {**first, "date": "2026-12-19", "start": "2026-12-19T22:00:00Z"}


# ── a cancelled bout that is booked again after its card has left the file ──

NEXT_FN = "600069999"       # a later card, also called "UFC Fight Night"


def later_fight_night(*bout_numbers, rename=()):
    """ESPN's answer for a Fight Night on 6 February 2027 holding these bouts
    of the 5 December one. rename: bout numbers whose fighters are given
    other names and numbers (so the card has a bout that is nobody's rematch)."""
    b = board("20261205")
    ev = b["events"][0]
    ev["id"], ev["date"], ev["name"] = NEXT_FN, "2027-02-07T00:00Z", "UFC Fight Night: Somebody vs. Somebody Else"
    ev["links"] = [{"href": f"https://www.espn.com/mma/fightcenter/_/id/{NEXT_FN}/league/ufc"}]
    ev["competitions"] = [c for c in ev["competitions"] if c["id"] in bout_numbers]
    for c in ev["competitions"]:
        c["date"] = c["startDate"] = "2027-02-07T00:00Z"
        if c["id"] in rename:
            for n, who in enumerate(c["competitors"]):
                who["id"] = f"99900{n}"
                who["athlete"] = {**who["athlete"], "displayName": f"Somebody {n}", "fullName": f"Somebody {n}"}
    return {"20270206": b, "20270207": b}


CAL_NEXT_FN = cal_entry("UFC Fight Night: Somebody vs. Somebody Else", NEXT_FN, 2027, 2, 7, 0)


def whole_file(tmp_path):
    return json.loads((tmp_path / "ufc_events.json").read_text(encoding="utf-8"))


def test_a_pulled_bout_booked_again_on_a_later_card_of_the_same_name_gets_a_key_of_its_own(run, tmp_path, monkeypatch, capsys):
    """A bout is pulled from "UFC Fight Night" (5 December) and cancelled:
    its picks are refunded, and its row in the database says "cancelled" for
    good. The card leaves the data file 14 days after its date. In January
    the same two fighters are booked on another card that is also called
    "UFC Fight Night". The formula would give that bout the old key again —
    and signed-in players would be told "Betting is closed" on it, because
    the database still holds the cancelled row under that key.

    The cancelled bout's key is kept on a list in the file when its card
    leaves, and the new bout gets a key of its own."""
    ids = [c["id"] for c in board("20261205")["events"][0]["competitions"]]
    pulled, other = ids[5], ids[0]
    full, gone = {"20261205": board("20261205")}, {"20261205": board("20261205", without=[pulled])}
    run("2026-11-25T10:00", full, (CAL_FN,))
    run("2026-11-26T10:00", gone, (CAL_FN,))
    out = run("2026-11-27T10:00", gone, (CAL_FN,))[FIGHT_NIGHT]
    old = bout(out, pulled)
    assert old["result"] == VOID and "retired_keys" not in whole_file(tmp_path)      # in the file: nothing to remember yet
    a, b = old["fighter_a"]["name"], old["fighter_b"]["name"]
    assert old["key"] == sync_db.fight_key("UFC", "UFC Fight Night", a, b)

    # 10 January: the December card has left the file; the new card is in it, without the bout so far
    capsys.readouterr()
    out = run("2027-01-10T10:00", later_fight_night(other, rename=[other]), (CAL_NEXT_FN,))
    assert list(out) == [NEXT_FN]
    assert whole_file(tmp_path)["retired_keys"] == {old["key"]: "2027-01-10"}
    assert f"[key retired] UFC Fight Night: the cancelled bout {a} v {b} has left the data file" in capsys.readouterr().out

    # 20 January: the bout is on the new card
    capsys.readouterr()
    out = run("2027-01-20T10:00", later_fight_night(other, pulled, rename=[other]), (CAL_NEXT_FN,))
    again = bout(out[NEXT_FN], pulled)
    assert (again["fighter_a"]["name"], again["fighter_b"]["name"]) == (a, b) and again["result"] is None
    assert again["key"] != old["key"]
    assert again["key"] == sync_db.fight_key("UFC", "UFC Fight Night", a, b, again=2)
    said = capsys.readouterr().out
    assert said.count("::notice title=UFC cancelled bout booked again::UFC Fight Night: ") == 1
    assert f"(key {old['key']}, picks refunded; that card left the data file on 2027-01-10)" in said
    assert "fight key already in use" not in said and "::warning" not in said
    assert whole_file(tmp_path)["retired_keys"] == {old["key"]: "2027-01-10"}         # the list stays

    # what the sync job sends for it: an open bout under the new key — nothing under the old one
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "ufc_events.json").write_text((tmp_path / "ufc_events.json").read_text(encoding="utf-8"), encoding="utf-8")
    odds.main([str(tmp_path / "data" / "ufc_events.json")])
    assert whole_file(tmp_path / "data")["retired_keys"] == {old["key"]: "2027-01-10"}     # the odds step keeps the list
    monkeypatch.setattr(sync_db, "ROOT", tmp_path)
    rows = {r["fight_key"]: r for r in sync_db.rows_from_data("2027-01-20T10:07:00Z")}
    assert old["key"] not in rows
    assert "result_winner" not in rows[again["key"]] and rows[again["key"]]["last_seen_at"] == "2027-01-20T10:07:00Z"

    # the next run keeps both: the bout its key, the list its entry
    out = run("2027-01-21T10:00", later_fight_night(other, pulled, rename=[other]), (CAL_NEXT_FN,))
    assert bout(out[NEXT_FN], pulled)["key"] == again["key"]
    assert whole_file(tmp_path)["retired_keys"] == {old["key"]: "2027-01-10"}


def test_only_cancelled_bouts_are_remembered_when_a_card_leaves_the_file(run, tmp_path):
    """The keys of bouts that were fought are not put on the list."""
    ids = [c["id"] for c in board("20261205")["events"][0]["competitions"]]
    run("2026-11-25T10:00", {"20261205": board("20261205")}, (CAL_FN,))
    run("2026-12-07T10:00", FN_DONE, (CAL_FN,))                      # fought, every bout has its result
    out = run("2027-01-10T10:00", later_fight_night(ids[0], rename=[ids[0]]), (CAL_NEXT_FN,))
    assert list(out) == [NEXT_FN] and "retired_keys" not in whole_file(tmp_path)


def test_a_key_retired_in_the_one_file_is_not_given_to_a_ufc_bout_either(run, tmp_path, capsys):
    """Both scrapers look at both files' lists, as they do for the keys that
    are in use."""
    first = run("2026-12-01T10:00", FULL)[UFC335]
    f = first["fights"][3]
    a, b = f["fighter_a"]["name"], f["fighter_b"]["name"]
    assert f["key"] == sync_db.fight_key("UFC", "UFC 335", a, b)
    (tmp_path / "ufc_events.json").unlink()
    (tmp_path / "events.json").write_text(json.dumps({"events": [], "retired_keys": {f["key"]: "2026-11-30"}}), encoding="utf-8")
    capsys.readouterr()
    out = run("2026-12-01T10:00", FULL)[UFC335]
    assert out["fights"][3]["key"] == sync_db.fight_key("UFC", "UFC 335", a, b, again=2)
    assert [x["key"] for i, x in enumerate(out["fights"]) if i != 3] == [x["key"] for i, x in enumerate(first["fights"]) if i != 3]
    assert "::notice title=UFC cancelled bout booked again::" in capsys.readouterr().out
    assert "retired_keys" not in whole_file(tmp_path)


# ── small rules of the whole-card bookkeeping that nothing else pins ────────

def test_a_card_that_is_back_on_the_calendar_loses_its_mark_even_when_espn_gives_no_answer_for_it(run, capsys):
    """Off the calendar and the scoreboard on one run; on the next it is on
    the calendar again, but ESPN doesn't answer for its day. It is on the
    schedule — the mark goes, and the card is otherwise exactly as saved."""
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    out = run("2026-12-02T10:00", {"20261212": NO_CARD, **FN_DONE}, (CAL_FN,))
    assert out[UFC335]["unlisted"] == {"since": "2026-12-02T10:00:00Z", "reads": 1}
    capsys.readouterr()
    out = run("2026-12-03T10:00", FN_DONE, (CAL_FN, CAL_335))             # listed again; no answer for the 12th
    assert out[UFC335] == first[UFC335] and "unlisted" not in out[UFC335]
    assert "::warning title=UFC card not updated::UFC 335" in capsys.readouterr().out


def test_a_card_the_calendar_lists_without_its_number_is_not_taken_for_gone(run, capsys):
    """ESPN's calendar sometimes lists an event without its number. Such an
    entry can't be matched with the saved card by number — but the card IS
    on the calendar, by its title. When the scoreboard then doesn't show it
    on this run, that is not "the card is gone": it is kept as saved and
    nothing is counted against it."""
    first = run("2026-12-01T10:00", {**FULL, **FN_DONE}, (CAL_FN, CAL_335))
    without_number = {**CAL_335, "id": None}
    capsys.readouterr()
    out = run("2026-12-02T10:00", {"20261212": NO_CARD, **FN_DONE}, (CAL_FN, without_number))
    assert out[UFC335] == first[UFC335] and "unlisted" not in out[UFC335]
    said = capsys.readouterr().out
    assert "no longer listed" not in said and "not on ESPN's calendar" not in said


def test_a_run_that_could_only_read_a_kept_finished_card_still_writes_the_file(run):
    """The calendar's own cards give no answer in this run. A finished card
    that is kept because one bout still has no result IS read, and its late
    result arrives: that counts as a card read, so the file is written. (A
    run that read nothing at all stops red and leaves the file alone.)"""
    late = board("20261205", scheduled=False)
    comp = late["events"][0]["competitions"][3]
    comp["status"]["type"] = {"name": "STATUS_SCHEDULED", "completed": False}
    for c in comp["competitors"]:
        c["winner"] = False
    first = run("2026-12-07T10:00", {**FULL, "20261205": late}, (CAL_FN, CAL_335))
    assert bout(first[FIGHT_NIGHT], comp["id"])["result"] is None
    january = cal_entry("UFC 336: Somebody vs. Somebody Else", "600070001", 2027, 1, 24, 3)
    out = run("2026-12-15T10:00", FN_DONE, (january,))                    # nothing for January's card yet, nor for UFC 335
    assert out is not None, "the run stopped without writing although it read a card"
    assert bout(out[FIGHT_NIGHT], comp["id"])["result"]["winner"] in ("a", "b")
    assert out[UFC335] == first[UFC335]
    # and with nothing read at all, the run does stop and the file stays
    assert run("2026-12-16T10:00", {}, (january,)) is None
