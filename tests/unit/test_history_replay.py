"""tests/history_replay.py: its core replay() on made-up data-file snapshots."""
import json
import shutil
import subprocess

import pytest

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


def test_a_corrected_name_with_a_corrected_profile_link_is_offered_as_a_guess():
    """onefc.com fixed 'Marats Jankovskis' and his profile link together, so
    the links don't match either. Same opponent, nearly the same name: worth
    showing, with a question mark, for a person to check."""
    rows = hr.replay([
        snap("t1", "ONE", fight("Marats Jankovskis", "Retsu Sashida", slugs=("marats-jankovskis", "retsu-sashida"))),
        snap("t2", "ONE", fight("Marat Jankovskij", "Retsu Sashida", result=WIN, slugs=("marat-jankovskij", "retsu-sashida"))),
    ])
    assert rows[0]["became"] == "Marat Jankovskij v Retsu Sashida (settled; same fighter respelled?)"
    assert rows[0]["became_key"] == hr.fight_key("ONE", "ONE Friday Fights 181", "Marat Jankovskij", "Retsu Sashida")
    assert rows[0]["became_settled"] is True


@pytest.mark.parametrize("new_a,new_b", [
    ("Anusorn Jitmuangnon", "Petsuphan Lookmuangpet"),      # opponent replaced: same gym name, another fighter
    ("Nuapayak Jitmuangnon", "Somebody Else"),              # opponent replaced
    ("Nuapayak Jitmuangnom", "Petsuphan Lookmuangpit"),     # both names changed: nothing ties it to the old bout
])
def test_an_opponent_swap_is_not_offered_as_the_same_bout(new_a, new_b):
    rows = hr.replay([
        snap("t1", "ONE", fight("Nuapayak Jitmuangnon", "Petsuphan Lookmuangpet")),
        snap("t2", "ONE", fight(new_a, new_b, result=WIN)),
    ])
    assert (rows[0]["became"], rows[0]["became_key"], rows[0]["became_settled"]) == ("", "", False)


def test_respelled_twice_then_flipped_points_at_the_listing_that_got_the_result():
    """Panpayak v Lamnamoonlek had three spellings before the flipped listing
    took the result. Each old key should point at that one, not at the next
    spelling in line."""
    slugs = ("panpayak", "lamnamoonlek-tded99")
    rows = hr.replay([
        snap("t1", "ONE", fight("Panpayak", "Lamnamoonlek Torfunfarm", slugs=slugs)),
        snap("t2", "ONE", fight("Panpayak", "Lamnamoonlek TDet99", slugs=slugs)),
        snap("t3", "ONE", fight("Panpayak", "Lamnamoonlek TDed99", slugs=slugs)),
        snap("t4", "ONE", fight("Lamnamoonlek TDed99", "Panpayak", result=WIN, slugs=slugs[::-1])),
    ])
    survivor = hr.fight_key("ONE", "ONE Friday Fights 181", "Lamnamoonlek TDed99", "Panpayak")
    assert len(rows) == 3
    assert {(r["became"], r["became_key"], r["became_settled"]) for r in rows} == {
        ("Lamnamoonlek TDed99 v Panpayak (settled)", survivor, True)}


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


# ── old commits whose data file doesn't look like today's ───────────────────

def test_snapshot_that_is_not_an_object_is_skipped():
    """...as if that commit hadn't touched the file: it must not stop the
    report, and it must not make every listed fight look vanished."""
    history = [("t1", "ONE", []), snap("t2", "ONE", fight("Anane", "Rhenimi")),
               ("t3", "ONE", "not a data file"), ("t4", "ONE", None), ("t5", "ONE", 7)]
    assert hr.replay(history) == []
    assert states(hr.replay(history, as_of="2026-12-05")) == {("Anane", "Rhenimi"): "open"}


def test_odd_values_inside_a_snapshot_are_read_as_missing():
    good = fight("Anane", "Rhenimi")
    history = [
        ("t1", "ONE", {"events": None}),
        ("t2", "ONE", {"events": {"name": "not a list"}}),
        ("t3", "ONE", {"events": [None, "x", 3, {"name": "ONE Friday Fights 181", "fights": None},
                                  {"name": "ONE Friday Fights 181", "fights": {"a": 1}}]}),
        ("t4", "ONE", {"events": [{"name": "ONE Friday Fights 181", "date": 20261204, "fights": [
            None, "x", {"fighter_a": "Anane", "fighter_b": {"name": "Rhenimi"}},
            {"fighter_a": {"name": 5}, "fighter_b": {"name": "Rhenimi"}},
            {"fighter_a": {"name": "C", "profile": 9}, "fighter_b": {"name": "D"}, "result": "a", "odds": "2"},
            {"fighter_a": {"name": "E"}, "fighter_b": {"name": "F"}, "result": ["a"], "odds": 5},
            good]}]}),
        ("t5", "ONE", {"events": [{"name": "ONE Friday Fights 181", "date": "2026-12-04", "fights": [good]}]}),
    ]
    rows = hr.replay(history, as_of="2026-12-05")
    assert states(rows) == {("C", "D"): "vanished", ("E", "F"): "vanished", ("Anane", "Rhenimi"): "open"}
    assert {(r["fighter_a"], r["synced"]) for r in rows} == {("C", False), ("E", False), ("Anane", True)}
    assert "20261204" in hr.table(rows)


def test_snapshots_with_the_same_timestamp_are_still_told_apart():
    """Commits made in the same second (or all re-stamped by a rebase) share
    a commit time; and "2026-12-04T09:00:00+07:00" is EARLIER than
    "2026-12-04T03:00:00+00:00" though it sorts after it as text."""
    rows = hr.replay([
        snap("2026-12-04T10:00:00+00:00", "ONE", fight("Nongbeer", "Duisekhan"), fight("Anane", "Rhenimi")),
        snap("2026-12-04T10:00:00+00:00", "ONE", fight("Anane", "Rhenimi", result=WIN)),
    ])
    assert states(rows) == {("Nongbeer", "Duisekhan"): "vanished"}
    rows = hr.replay([
        snap("2026-12-04T09:00:00+07:00", "ONE", fight("Panpayak", "Lamnamoonlek")),
        snap("2026-12-04T03:00:00+00:00", "ONE", fight("Lamnamoonlek", "Panpayak", result=WIN)),
    ])
    assert rows[0]["became"] == "Lamnamoonlek v Panpayak (settled)"


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_cli_reads_a_real_history_with_odd_commits(tmp_path, capsys):
    """Four commits of data/events.json: a bare list, an event with
    "fights": null, a real card, then the card with one bout gone."""
    card = [fight("Nongbeer", "Duisekhan"), fight("Anane", "Rhenimi", result=WIN)]
    versions = [[], {"events": [{"name": "ONE Friday Fights 181", "date": "2026-12-04", "fights": None}]},
                snap("", "", *card)[2], snap("", "", card[1])[2]]
    git(tmp_path, "init", "-q")
    (tmp_path / "data").mkdir()
    for n, content in enumerate(versions):
        (tmp_path / "data" / "events.json").write_text(json.dumps(content), encoding="utf-8")
        git(tmp_path, "add", "data/events.json")
        git(tmp_path, "commit", "-q", "-m", f"data {n}")
    assert [type(data) for _, _, data in hr.snapshots_from_git(tmp_path)] == [list, dict, dict, dict]
    assert hr.main(["--repo", str(tmp_path), "--as-of", "2026-12-14"]) == 0
    out = capsys.readouterr().out
    assert "Could not read" not in out
    assert "Nongbeer v Duisekhan" in out and "1 fights without a result as of 2026-12-14: 1 vanished, 0 open" in out


def data_repo(path, versions):
    """A repository with one commit of data/events.json per version."""
    git(path, "init", "-q")
    (path / "data").mkdir()
    for n, content in enumerate(versions):
        (path / "data" / "events.json").write_text(json.dumps(content), encoding="utf-8")
        git(path, "add", "data/events.json")
        git(path, "commit", "-q", "-m", f"data {n}")


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_a_shallow_clone_says_its_history_is_incomplete(tmp_path, capsys):
    """The bout was listed in the first commit and re-keyed in the second. A
    clone holding only the newest commit can't know it ever existed — which
    is how three renamed bouts were left out of the 2026-12 repair. The
    report can't show them, so it has to say that it can't."""
    card = [fight("Almabayev", "Horiguchi"), fight("Anane", "Rhenimi")]
    flipped = [fight("Horiguchi", "Almabayev"), fight("Anane", "Rhenimi")]
    full, shallow = tmp_path / "full", tmp_path / "shallow"
    full.mkdir()
    data_repo(full, [snap("", "", *card)[2], snap("", "", *flipped)[2], snap("", "", *flipped)[2] | {"scraped": 2}])
    done = subprocess.run(["git", "clone", "-q", "--depth", "1", full.as_uri(), str(shallow)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

    assert hr.history_gap(full) == ""
    assert hr.main(["--repo", str(full), "--as-of", "2026-12-01"]) == 0
    whole = capsys.readouterr().out
    assert "Almabayev v Horiguchi" in whole and "WARNING" not in whole

    assert hr.history_gap(shallow).startswith("WARNING: INCOMPLETE HISTORY")
    assert hr.main(["--repo", str(shallow), "--as-of", "2026-12-01"]) == 0
    cut = capsys.readouterr().out
    assert "Almabayev v Horiguchi" not in cut                       # the bout the clone can't see
    lines = cut.strip().splitlines()
    assert lines[0].startswith("WARNING: INCOMPLETE HISTORY") and lines[-1] == lines[0]    # said first and last
    assert "git fetch --unshallow" in lines[0]


def test_a_folder_that_is_not_a_repository_has_no_history_gap_to_report(tmp_path):
    assert hr.history_gap(tmp_path) == ""       # reading the history reports the real problem


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_until_stops_the_replay_at_a_commit(tmp_path, capsys):
    """A report pinned to a commit reads the same however many cards have
    been scraped since."""
    card = [fight("Nongbeer", "Duisekhan"), fight("Anane", "Rhenimi")]
    data_repo(tmp_path, [snap("", "", *card)[2], snap("", "", card[1])[2], snap("", "", fight("Anane", "Rhenimi", result=WIN))[2]])
    commits = subprocess.run(["git", "-C", str(tmp_path), "log", "--reverse", "--format=%H"],
                             capture_output=True, text=True).stdout.split()
    upto = lambda c: states(hr.replay(hr.snapshots_from_git(tmp_path, until=c), as_of="2026-12-01"))
    assert upto(commits[0]) == {}
    assert upto(commits[1]) == {("Nongbeer", "Duisekhan"): "vanished"}
    assert upto("HEAD") == {("Nongbeer", "Duisekhan"): "vanished"}
    assert hr.main(["--repo", str(tmp_path), "--until", commits[0], "--as-of", "2026-12-01"]) == 0
    assert "No fights were left without a result." in capsys.readouterr().out
    assert hr.main(["--repo", str(tmp_path), "--until", commits[1], "--as-of", "2026-12-01"]) == 0
    assert "Nongbeer v Duisekhan" in capsys.readouterr().out


def test_cli_exits_0_whatever_goes_wrong(monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise ZeroDivisionError("made up")
    monkeypatch.setattr(hr, "replay", broken)
    assert hr.main(["--repo", "."]) == 0
    assert "Could not read the data history: ZeroDivisionError: made up" in capsys.readouterr().out
