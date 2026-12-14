"""
The readers against the site's own saved data.

Fight keys are built from the event name and both fighters' names, in order.
So a reader that names or orders a bout differently from what is already in
data/events.json strands every pick made on it. These tests read the saved
onefc.com pages (tests/_fixtures) and compare bout by bout with the data
file as it stood when the pages were saved — a fixed commit, read with
`git show`, so the comparison doesn't move as new cards are scraped.

Where the two differ, the saved data was wrong; each such bout is named
below with the page (truth_one.py) as the referee.

The last tests look at data/events.json in the working tree: the one bout
that was repaired by hand, and that no fighter in it is named after a result
sticker.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import scrape
import sync_db
import truth_one as truth

ROOT = Path(__file__).resolve().parents[2]
# main's newest data commit on the day the pages were saved (2026-12-14 01:28 UTC)
SAVED_AT = "25660194dad6f1f87e6facb40cd712a66bb179aa"
# The last data commit before the Friday 18:30 UTC run of 2026-12-04 turned
# FF181's No Contest bout into "No ContestNC v No ContestNC" (commit 307e24c)
LAST_GOOD = "f14cbb4515862b7c98c520a10c3da3a02314464a"
FF181 = "ONE Friday Fights 181 & The Inner Circle 41"
NC_KEY = "fif3fjj"          # Kumanthong Jitmuangnon v Berkbarn Lookmuangpet, as players picked it
STICKER_KEY = "f7uci5k"     # "No ContestNC v No ContestNC"


def events_at(commit):
    """{event url: event} from data/events.json as committed in `commit`."""
    problem = None
    if shutil.which("git") is None:
        problem = "git is not installed"
    else:
        shown = subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:data/events.json"], capture_output=True)
        if shown.returncode != 0:
            problem = f"commit {commit[:7]} is not in this clone (shallow clone? git fetch --unshallow)"
    if problem:
        if os.environ.get("CI"):
            pytest.fail(f"{problem} — the Tests workflow checks out the whole history")
        pytest.skip(problem)
    return {e["url"]: e for e in json.loads(shown.stdout.decode("utf-8"))["events"]}


def key(event_name, fight):
    return sync_db.fight_key("ONE", event_name, fight["fighter_a"]["name"], fight["fighter_b"]["name"])


def without_finish(result):
    return {k: v for k, v in result.items() if k != "finish"} if result else result


@pytest.mark.parametrize("slug", ["one-friday-fights-181", "one-friday-fights-182", "one-samurai-6", "onefightnight50"])
def test_page_reads_to_the_saved_card(parse_one, slug):
    """Same event name, day, venue, bouts in the same order with the same
    fight keys and profile links, and the same results (the reader now adds
    "finish" to a win; nothing else about a result changed)."""
    ev = parse_one(slug)
    saved = events_at(SAVED_AT)[ev["url"]]
    assert (ev["name"], ev["date"], ev["venue"], ev["status"]) == (saved["name"], saved["date"], saved["venue"], saved["status"])
    assert len(ev["fights"]) == len(saved["fights"])
    for i, (got, old) in enumerate(zip(ev["fights"], saved["fights"])):
        assert (got["fighter_a"]["profile"], got["fighter_b"]["profile"]) == (
            old["fighter_a"]["profile"], old["fighter_b"]["profile"]), i
        if (slug, i) == ("one-friday-fights-181", 5):
            continue                                    # the corrupted bout, next test
        assert key(ev["name"], got) == key(saved["name"], old), i
        assert without_finish(got["result"]) == old["result"], i
        assert got["id"] == old["id"] and bool(got.get("main_event")) == bool(old.get("main_event"))


def test_no_contest_bout_reads_to_the_key_it_had_before_it_was_corrupted(parse_one):
    ev = parse_one("one-friday-fights-181")
    got = ev["fights"][5]
    saved = events_at(SAVED_AT)[ev["url"]]["fights"][5]
    assert (saved["fighter_a"]["name"], saved["fighter_b"]["name"], saved["result"]) == ("No ContestNC", "No ContestNC", None)
    assert key(FF181, saved) == STICKER_KEY
    before = next(f for f in events_at(LAST_GOOD)[ev["url"]]["fights"]
                  if f["fighter_a"]["profile"] == got["fighter_a"]["profile"])
    assert (got["fighter_a"]["name"], got["fighter_b"]["name"]) == (before["fighter_a"]["name"], before["fighter_b"]["name"])
    assert (got["fighter_a"]["profile"], got["fighter_b"]["profile"]) == (
        before["fighter_a"]["profile"], before["fighter_b"]["profile"])
    assert key(ev["name"], got) == key(FF181, before) == NC_KEY
    assert got["result"] == {"winner": "draw", "method": "No Contest", "round": None}


@pytest.mark.parametrize("slug", ["one-friday-fights-181", "one-friday-fights-182", "onefightnight50"])
def test_labels_agree_with_the_saved_card(parse_one, slug):
    ev = parse_one(slug)
    saved = events_at(SAVED_AT)[ev["url"]]
    assert [(f["label"], f["discipline"]) for f in ev["fights"]] == [(f["label"], f["discipline"]) for f in saved["fights"]]


def test_labels_the_saved_data_had_wrong():
    """D1 / L1, as it reached the data file: labels were matched to bouts by
    position and "105 LBS Kickboxing" wasn't recognised as one, so SAMURAI 6's
    kickboxing bout was saved under the NEXT bout's label and the last bout
    under none; FF183's catchweight bout likewise. The page is the referee."""
    saved = events_at(SAVED_AT)
    samurai = saved["https://www.onefc.com/events/one-samurai-6/"]["fights"]
    assert [(f["label"], f["discipline"]) for f in samurai[5:]] == [("Lightweight MMA", "mma"), ("Bout 7", "unknown")]
    assert [b[0] for b in truth.BOUTS["one-samurai-6"][5:]] == ["105 LBS Kickboxing", "Lightweight MMA"]
    assert [(f["label"], f["discipline"]) for f in samurai[:5]] == [
        (b[0], truth.discipline(b[0])) for b in truth.BOUTS["one-samurai-6"][:5]]
    ff183 = saved["https://www.onefc.com/events/one-friday-fights-183/"]["fights"]
    assert (ff183[-1]["fighter_a"]["name"], ff183[-1]["label"]) == ("Olivia Bahsous", "Bout 5")
    assert truth.BOUTS["one-friday-fights-183"][-1][:2] == ("102 LBS Muay Thai", "Olivia Bahsous")


def test_bouts_saved_for_the_upcoming_card_keep_their_keys(parse_one):
    """FF183 had 5 bouts announced when the data was saved and 14 when the
    page was; the five are on the page under the same names and order."""
    ev = parse_one("one-friday-fights-183")
    saved = events_at(SAVED_AT)[ev["url"]]
    assert (ev["name"], ev["date"], ev["status"]) == (saved["name"], saved["date"], "upcoming")
    assert len(saved["fights"]) == 5 and len(ev["fights"]) == 14
    assert {key(saved["name"], f) for f in saved["fights"]} <= {key(ev["name"], f) for f in ev["fights"]}


# ── data/ as it is in the working tree ──────────────────────────────────────

def data_file(name):
    return json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))


def test_no_fighter_in_the_one_data_file_is_named_after_a_result():
    """What parse_event() now refuses to write must not be in the file
    already. (ONE only: the UFC feed can list a bout as "TBA" v "TBA".)"""
    for ev in data_file("events.json")["events"]:
        assert scrape.unreadable_names(ev["fights"]) == [], ev["name"]


def test_repaired_no_contest_bout_in_the_data_file():
    """The one hand repair: FF181's sixth bout has its fighters back — the
    key players picked on — and the No Contest result that refunds them.
    (FF181 leaves the data file 14 days after the event; nothing to check then.)"""
    ev = next((e for e in data_file("events.json")["events"] if e["name"] == FF181), None)
    if ev is None:
        pytest.skip("FF181 is no longer in data/events.json")
    bout = ev["fights"][5]
    assert (bout["fighter_a"]["name"], bout["fighter_b"]["name"]) == ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
    assert key(ev["name"], bout) == NC_KEY
    assert bout["result"] == {"winner": "draw", "method": "No Contest", "round": None}
    assert STICKER_KEY not in {key(ev["name"], f) for f in ev["fights"]}
    assert all(f["result"] for f in ev["fights"])        # no bout of the card is left waiting


def test_repair_put_back_exactly_what_was_there_before():
    ev = next((e for e in data_file("events.json")["events"] if e["name"] == FF181), None)
    if ev is None:
        pytest.skip("FF181 is no longer in data/events.json")
    now = ev["fights"][5]
    before = next(f for f in events_at(LAST_GOOD)[ev["url"]]["fights"] if f["fighter_a"]["name"] == "Kumanthong Jitmuangnon")
    assert before["result"] is None
    for side in ("fighter_a", "fighter_b"):
        for field in ("name", "country", "flag", "profile", "record", "country_src"):
            assert now[side][field] == before[side][field], (side, field)
    assert (now["id"], now["label"], now["discipline"], now["odds"], now["p_a"]) == (
        before["id"], before["label"], before["discipline"], before["odds"], before["p_a"])
    # ...and the odds model gives the restored names these same odds, so the
    # next run's scraper/odds.py leaves the bout as it is
    import odds
    doc = {"events": [json.loads(json.dumps(ev))]}
    odds.add_odds(doc)
    assert doc["events"][0]["fights"][5] == now


def test_repaired_bout_is_synced_as_a_refund(monkeypatch):
    if not any(e["name"] == FF181 for e in data_file("events.json")["events"]):
        pytest.skip("FF181 is no longer in data/events.json")
    monkeypatch.setattr(sync_db, "ROOT", ROOT)
    rows = {r["fight_key"]: r for r in sync_db.rows_from_data("2026-12-14T10:07:00Z")}
    assert STICKER_KEY not in rows
    assert (rows[NC_KEY]["result_winner"], rows[NC_KEY]["result_method"]) == ("draw", "No Contest")
    assert (rows[NC_KEY]["odds_a"], rows[NC_KEY]["odds_b"]) == (1.75, 2.04)
