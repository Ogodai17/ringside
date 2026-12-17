"""
scraper/sync_db.py: fight keys and the rows sent to the database.

main() (which talks to Supabase) is deliberately not exercised. rows_from_data()
reads <ROOT>/data/*.json, so tests point ROOT at a temp folder. push_fights()
does the upsert through a `send` function, so tests hand it a recorder.
"""
import io
import json
import re
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

import sync_db

# Keys produced by the site's own fightKey() (templates/index.html) for real
# bouts from the fixtures, worked out once in a JavaScript engine. fight_key()
# gives a bout its FIRST key, and the keys of everything saved before keys
# were kept in the data files: if it ever disagrees with these, every stored
# pick is orphaned.
KNOWN_KEYS = [
    ("ONE", "ONE Friday Fights 181 & The Inner Circle 41", "Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet", "fif3fjj"),
    ("ONE", "ONE Friday Fights 181 & The Inner Circle 41", "No ContestNC", "No ContestNC", "f7uci5k"),
    ("ONE", "ONE Friday Fights 181 & The Inner Circle 41", "Panpayak Jitmuangnon", "Lamnamoonlek TDed99", "fjwhkmu"),
    ("ONE", "ONE Friday Fights 181 & The Inner Circle 41", "Lamnamoonlek TDed99", "Panpayak Jitmuangnon", "fqc937o"),
    ("ONE", "ONE Friday Fights 182 & The Inner Circle 42", "A’Keitheon Whitner", "Go Todoroki", "f78bcix"),
    ("ONE", "ONE SAMURAI 6", "Hiromi Wajima", "Mohammad Siasarani", "fu9cfdg"),
    ("UFC", "UFC 335", "Charles Oliveira", "Diego Lopes", "f20dw5b"),
    ("UFC", "UFC 335", "Chase Hooper", "Chris Padilla", "fr3bz4k"),
    ("UFC", "UFC 334", "Uroš Medić", "Kevin Holland", "folum8e"),
    ("UFC", "UFC Fight Night", "Mateusz Rębecki", "Elves Brener", "fyevjwj"),
    ("UFC", "UFC 335", "Roque Conceição", "Nilson Rojas", "fce38af"),
]


@pytest.mark.parametrize("promo,event,a,b,key", KNOWN_KEYS)
def test_fight_key_matches_the_site(promo, event, a, b, key):
    assert sync_db.fight_key(promo, event, a, b) == key


def test_fight_key_changes_when_a_bout_is_flipped_or_renamed():
    """Why a fight's key is saved with it and never worked out a second time
    (scraper/fight_identity.py): the formula gives a flipped or respelled
    bout a different key, and the picks would stay behind on the old one."""
    event = "ONE Friday Fights 181 & The Inner Circle 41"
    key = sync_db.fight_key("ONE", event, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99")
    assert key != sync_db.fight_key("ONE", event, "Lamnamoonlek TDed99", "Panpayak Jitmuangnon")
    assert key != sync_db.fight_key("ONE", event, "Panpayak Jitmuangnon", "Lamnamoonlek TDet99")
    assert key != sync_db.fight_key("UFC", event, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99")


@pytest.mark.parametrize("text,want", [
    ("", 0),
    ("a", 97),
    ("abc", 96354),
    ("hello", 99162322),
    ("polygenelubricants", 2147483648),       # hashes to the lowest int32; abs() of it, as in JS
    ("\U0001F1F9\U0001F1ED", 1705492270),     # flag emoji: hashed as UTF-16 code units, like JS
    ("Uroš Medić", 1509800793),
    ("ONE|x|\U0001F94A a|b", 427603155),
])
def test_js_hash(text, want):
    assert sync_db.js_hash(text) == want


@pytest.mark.parametrize("n,want", [(0, "0"), (35, "z"), (36, "10"), (97, "2p"), (2147483648, "zik0zk")])
def test_base36(n, want):
    assert sync_db.base36(n) == want


@pytest.mark.parametrize("given,want", [
    ("mma", "mma"), ("mt", "mt"), ("kb", "kb"), ("kickboxing", "kb"),
    ("grappling", "grappling"), ("unknown", "mma"), ("", "mma"),
])
def test_discipline(given, want):
    assert sync_db.discipline(given) == want


# ── rows_from_data ──────────────────────────────────────────────────────────

def fight(a="Tang Kai", b="Enkh-Orgil Baatarkhuu", odds=(1.59, 2.31), **extra):
    f = {"label": "Featherweight MMA", "discipline": "mma",
         "fighter_a": {"name": a}, "fighter_b": {"name": b}, "result": None}
    if odds is not None:
        f["odds"] = list(odds)
    f.update(extra)
    return f


SEEN = "2026-12-14T10:07:00Z"     # the sync run's one timestamp in these tests


@pytest.fixture
def rows(tmp_path, monkeypatch):
    """rows(one=[events], ufc=[events]) -> rows_from_data() over those files."""
    def run(one=None, ufc=None, ufc_file_promotion="UFC", seen_at=SEEN):
        data = tmp_path / "data"
        data.mkdir(exist_ok=True)
        if one is not None:
            (data / "events.json").write_text(json.dumps({"events": one}, ensure_ascii=False), encoding="utf-8")
        if ufc is not None:
            doc = {"events": ufc}
            if ufc_file_promotion:
                doc["promotion"] = ufc_file_promotion
            (data / "ufc_events.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(sync_db, "ROOT", tmp_path)
        return sync_db.rows_from_data(seen_at)
    return run


ONE_EVENT = {"name": "ONE Friday Fights 182 & The Inner Circle 42", "date": "2026-12-11"}
UFC_EVENT = {"name": "UFC 335", "date": "2026-12-12", "start": "2026-12-12T22:00:00Z", "promotion": "UFC"}


def test_no_data_files_means_no_rows(rows):
    assert rows() == []


def test_open_one_fight_row(rows):
    out = rows(one=[{**ONE_EVENT, "fights": [fight(label="Featherweight MMA World Championship")]}])
    assert out == [{
        "fight_key": sync_db.fight_key("ONE", ONE_EVENT["name"], "Tang Kai", "Enkh-Orgil Baatarkhuu"),
        "promotion": "ONE", "event_name": ONE_EVENT["name"],
        "event_date": "2026-12-11", "starts_at": "2026-12-11T00:00:00Z",   # ONE has no start time: locks at 00:00 UTC
        "fighter_a": "Tang Kai", "fighter_b": "Enkh-Orgil Baatarkhuu",
        "discipline": "mma", "rounds": 5, "odds_a": 1.59, "odds_b": 2.31,
        "last_seen_at": SEEN,
    }]


def test_open_fight_has_no_result_fields_at_all(rows):
    """Rows without a result are upserted separately so they can never blank
    out a result already stored in the database."""
    row = rows(one=[{**ONE_EVENT, "fights": [fight()]}])[0]
    assert not [k for k in row if k.startswith("result_")]


def test_ufc_row_uses_the_event_start_and_promotion(rows):
    row = rows(ufc=[{**UFC_EVENT, "fights": [fight("Charles Oliveira", "Diego Lopes", label="Lightweight (5 rds)")]}])[0]
    assert (row["promotion"], row["starts_at"], row["event_date"], row["rounds"]) == (
        "UFC", "2026-12-12T22:00:00Z", "2026-12-12", 5)
    assert row["fight_key"] == "f20dw5b"


def test_promotion_falls_back_to_the_file_then_the_default(rows):
    ev = {"name": "UFC 335", "date": "2026-12-12", "fights": [fight("Charles Oliveira", "Diego Lopes")]}
    assert rows(ufc=[ev])[0]["promotion"] == "UFC"
    assert rows(ufc=[ev], ufc_file_promotion=None)[0]["promotion"] == "UFC"
    assert rows(one=[ev], ufc=[])[0]["promotion"] == "ONE"


def test_both_files_are_read_one_first(rows):
    out = rows(one=[{**ONE_EVENT, "fights": [fight()]}],
               ufc=[{**UFC_EVENT, "fights": [fight("Charles Oliveira", "Diego Lopes")]}])
    assert [r["promotion"] for r in out] == ["ONE", "UFC"]


@pytest.mark.parametrize("date,want_date,want_start", [
    ("2026-12-11", "2026-12-11", "2026-12-11T00:00:00Z"),
    ("", None, None),
    ("December 11", None, None),
    (None, None, None),
])
def test_event_date_must_be_iso(rows, date, want_date, want_start):
    row = rows(one=[{"name": "ONE X", "date": date, "fights": [fight()]}])[0]
    assert (row["event_date"], row["starts_at"]) == (want_date, want_start)


@pytest.mark.parametrize("odds", [None, (), (1.5,), (1.5, 2.5, 3.0), (1.0, 2.5), (0, 2.5), ("1.5", "2.5"), (1.5, None)])
def test_fight_without_two_real_odds_is_not_synced(rows, odds):
    assert rows(one=[{**ONE_EVENT, "fights": [fight(odds=odds)]}]) == []


def test_fight_without_both_names_is_not_synced(rows):
    assert rows(one=[{**ONE_EVENT, "fights": [fight(a=""), fight(b=None)]}]) == []


def test_odds_are_rounded_to_cents(rows):
    row = rows(one=[{**ONE_EVENT, "fights": [fight(odds=(1.756, 2.0349))]}])[0]
    assert (row["odds_a"], row["odds_b"]) == (1.76, 2.03)


@pytest.mark.parametrize("label,want", [
    ("Featherweight MMA World Championship", 5),
    ("Lightweight (5 rds)", 5),
    ("Interim Title Bout", 5),
    ("Featherweight MMA", 3),
    ("", 3),
    (None, 3),
])
def test_rounds_from_label(rows, label, want):
    assert rows(one=[{**ONE_EVENT, "fights": [fight(label=label)]}])[0]["rounds"] == want


def result_fields(row):
    return {k: row[k] for k in row if k.startswith("result_")}


@pytest.mark.parametrize("result,want", [
    # ONE results (no "finish" field): finish is worked out from the method
    ({"winner": "a", "method": "KO/TKO", "round": 2},
     {"result_winner": "a", "result_method": "KO/TKO", "result_round": 2, "result_finish": True}),
    ({"winner": "b", "method": "Submission", "round": 3},
     {"result_winner": "b", "result_method": "Submission", "result_round": 3, "result_finish": True}),
    ({"winner": "a", "method": "Decision", "round": 3},
     {"result_winner": "a", "result_method": "Decision", "result_round": 3, "result_finish": False}),
    ({"winner": "draw", "method": "Draw", "round": 3},
     {"result_winner": "draw", "result_method": "Draw", "result_round": 3, "result_finish": False}),
    # UFC results carry "finish" themselves
    ({"winner": "b", "method": "Decision", "round": None, "finish": False},
     {"result_winner": "b", "result_method": "Decision", "result_round": None, "result_finish": False}),
    ({"winner": "b", "method": None, "round": 1, "finish": True},       # a finish of unknown type
     {"result_winner": "b", "result_method": None, "result_round": 1, "result_finish": True}),
    # ONE results now say "finish" too when the sticker makes it knowable;
    # it must agree with what the method alone would have given
    ({"winner": "a", "method": "KO/TKO", "round": 2, "finish": True},
     {"result_winner": "a", "result_method": "KO/TKO", "result_round": 2, "result_finish": True}),
    ({"winner": "a", "method": "Decision", "round": 3, "finish": False},
     {"result_winner": "a", "result_method": "Decision", "result_round": 3, "result_finish": False}),
    ({"winner": "a", "method": None, "round": 2, "finish": True},       # a disqualification
     {"result_winner": "a", "result_method": None, "result_round": 2, "result_finish": True}),
    # nobody won: 'draw' is what settle_all() refunds every market for
    ({"winner": "draw", "method": "No Contest", "round": None},          # ONE's No Contest sticker
     {"result_winner": "draw", "result_method": "No Contest", "result_round": None, "result_finish": True}),
    ({"winner": "draw", "method": "No Contest", "round": 2, "finish": True},    # UFC: Hooper v Padilla
     {"result_winner": "draw", "result_method": "No Contest", "result_round": 2, "result_finish": True}),
    ({"winner": "draw", "method": "Draw", "round": 3, "finish": False},         # UFC: Medić v Holland
     {"result_winner": "draw", "result_method": "Draw", "result_round": 3, "result_finish": False}),
    # a win with neither method nor finish known
    ({"winner": "a", "method": None, "round": None},
     {"result_winner": "a", "result_method": None, "result_round": None, "result_finish": None}),
    # cancelled bout: everything is refunded
    ({"winner": "void", "method": "Cancelled", "round": None},
     {"result_winner": "void", "result_method": None, "result_round": None, "result_finish": None}),
])
def test_result_fields(rows, result, want):
    row = rows(one=[{**ONE_EVENT, "fights": [fight(result=result)]}])[0]
    assert result_fields(row) == want


def test_method_draw_forces_a_draw_whatever_the_winner_says(rows):
    row = rows(one=[{**ONE_EVENT, "fights": [fight(result={"winner": "a", "method": "Draw", "round": 3})]}])[0]
    assert row["result_winner"] == "draw"


def test_no_contest_is_sent_as_a_draw(rows):
    """What scrape.py produces for a NO CONTEST marker. settle_all() refunds
    every market on a 'draw' row, so signed-in players get their stake back
    (guests: test_guest_settlement.py)."""
    row = rows(one=[{**ONE_EVENT, "fights": [fight(result={"winner": "draw", "method": "No Contest", "round": None})]}])[0]
    assert (row["result_winner"], row["result_method"]) == ("draw", "No Contest")


@pytest.mark.parametrize("result", [None, {}, {"winner": None}, {"winner": "c"}, {"method": "Decision"}])
def test_unusable_result_is_treated_as_open(rows, result):
    row = rows(one=[{**ONE_EVENT, "fights": [fight(result=result)]}])[0]
    assert result_fields(row) == {}


@pytest.fixture
def ufc_335_rows(rows, parse_ufc):
    """UFC 335 as scraped from the saved scoreboard, with odds added."""
    import odds
    ev = parse_ufc("20261212")
    odds.add_odds({"events": [ev]})
    return rows(ufc=[ev])


def test_rows_for_a_real_card(ufc_335_rows):
    """Every bout gets a row, and the twelve with a winner in the feed carry
    that winner. (The thirteenth, Hooper v Padilla, had no winner: below.)"""
    out = ufc_335_rows
    assert len(out) == 13
    assert len({r["fight_key"] for r in out}) == 13
    decided = [r for r in out if r.get("result_winner") in ("a", "b")]
    assert len(decided) == 12
    assert ("Chase Hooper", "Chris Padilla") not in [(r["fighter_a"], r["fighter_b"]) for r in decided]
    main_event = out[0]
    assert (main_event["fight_key"], main_event["rounds"], main_event["result_winner"]) == ("f20dw5b", 5, "b")


def test_no_row_of_a_finished_card_is_left_open(ufc_335_rows):
    """A4: Hooper v Padilla finished with no winner. Left without a result
    its row was sent as still open and the picks on it were never refunded."""
    open_rows = [(r["fighter_a"], r["fighter_b"]) for r in ufc_335_rows if "result_winner" not in r]
    assert open_rows == []


def test_ufc_bouts_without_a_winner_are_sent_as_refundable_rows(rows, parse_ufc):
    """'draw' is the result_winner settle_all() gives every stake back for
    (winner picks: "when k.w = 'draw' then 'void'"; every other market:
    "elsif k.m = 'Draw' or k.w = 'draw' then 'void'")."""
    import odds
    cards = [parse_ufc("20261212"), parse_ufc("20261114")]
    odds.add_odds({"events": cards})
    by_key = {r["fight_key"]: r for r in rows(ufc=cards)}
    assert result_fields(by_key["fr3bz4k"]) == {      # UFC 335, Chase Hooper v Chris Padilla
        "result_winner": "draw", "result_method": "No Contest", "result_round": 2, "result_finish": True}
    assert result_fields(by_key["folum8e"]) == {      # UFC 334, Uroš Medić v Kevin Holland
        "result_winner": "draw", "result_method": "Draw", "result_round": 3, "result_finish": False}
    assert [r for r in by_key.values() if "result_winner" not in r] == []


def test_ufc_finishes_are_sent_with_their_method(ufc_335_rows):
    """N1: every finish used to go out with result_method null, and
    settle_all() refunds method picks on such a row instead of settling them."""
    assert result_fields(ufc_335_rows[0]) == {         # Oliveira v Lopes
        "result_winner": "b", "result_method": "KO/TKO", "result_round": 1, "result_finish": True}
    finishes = [r for r in ufc_335_rows if r["result_finish"] is True and r["result_winner"] in ("a", "b")]
    assert len(finishes) == 6
    # ...all but Cavalcanti v Montague, which ESPN describes as a submission
    # AND a knockout: method null, so that one bout's method picks are refunded
    assert sorted(r["result_method"] or "" for r in finishes) == [""] + ["KO/TKO"] * 4 + ["Submission"]
    decisions = [r for r in ufc_335_rows if r["result_method"] == "Decision"]
    assert len(decisions) == 6 and all(r["result_finish"] is False and r["result_round"] is None for r in decisions)


def test_one_no_contest_is_sent_under_the_key_players_picked_on(rows, parse_one):
    """A2 end to end for the database: FF181 read from its saved page. The
    No Contest bout goes out under the key of its real names (fif3fjj, see
    KNOWN_KEYS) with the result that refunds, and no row carries the key of
    the sticker-as-names bout (f7uci5k)."""
    import odds
    ev = parse_one("one-friday-fights-181")
    odds.add_odds({"events": [ev]})
    out = rows(one=[ev])
    by_key = {r["fight_key"]: r for r in out}
    assert len(out) == len(by_key) == 13
    assert "f7uci5k" not in by_key
    assert (by_key["fif3fjj"]["fighter_a"], by_key["fif3fjj"]["fighter_b"]) == ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
    assert result_fields(by_key["fif3fjj"]) == {
        "result_winner": "draw", "result_method": "No Contest", "result_round": None, "result_finish": True}
    assert [r for r in out if "result_winner" not in r] == []


@pytest.mark.parametrize("slug", ["one-friday-fights-181", "one-friday-fights-182", "one-samurai-6"])
def test_explicit_finish_on_one_results_changes_nothing_that_is_sent(rows, parse_one, slug):
    """The "finish" the ONE scraper now writes is the same one this file
    worked out from the method before — on every result of the saved pages."""
    import copy
    import odds
    ev = parse_one(slug)
    odds.add_odds({"events": [ev]})
    without = copy.deepcopy(ev)
    for f in without["fights"]:
        f["result"].pop("finish", None)
    assert rows(one=[ev]) == rows(one=[without])
    assert sum(1 for f in ev["fights"] if "finish" in f["result"]) == sum(
        1 for f in ev["fights"] if f["result"]["winner"] in ("a", "b"))


# ── last_seen_at: how settle_all() knows a bout is still on its card ────────

FINISHED = {"winner": "a", "method": "KO/TKO", "round": 2}
CANCELLED = {"winner": "void", "method": "Cancelled", "round": None}


def test_every_row_carries_the_same_last_seen_at(rows):
    """Open, finished, cancelled, ONE and UFC alike: a row without the stamp
    would look 'gone' to settle_all() and get its picks refunded."""
    out = rows(one=[{**ONE_EVENT, "fights": [fight(), fight("A One", "B One", result=FINISHED),
                                             fight("C One", "D One", result=CANCELLED)]},
                    {"name": "ONE Undated", "date": "", "fights": [fight("E One", "F One")]}],
               ufc=[{**UFC_EVENT, "fights": [fight("Charles Oliveira", "Diego Lopes"),
                                             fight("A Ufc", "B Ufc", result={"winner": "draw", "method": "Draw", "round": 3})]}])
    assert len(out) == 6
    assert [r["last_seen_at"] for r in out] == [SEEN] * 6


def test_a_bout_that_is_off_its_card_is_sent_without_the_stamp(rows):
    """A bout the page no longer shows is kept in the file, marked "missing"
    (scraper/off_card.py). It is still sent — same key, names, odds — but
    with no last_seen_at at all, so the stamp in the database stays as it
    was: place_pick() then sees a bout that was not on the card in the latest
    run and takes no new picks on it. The same for every bout of a card the
    source no longer lists ("unlisted") — see the next test."""
    off = fight("C One", "D One", missing={"since": "2026-12-13T10:00:00Z", "reads": 1})
    doubted = fight("E One", "F One", missing={"since": None, "reads": 0})       # marked on a read that wasn't believed
    out = rows(one=[{**ONE_EVENT, "fights": [fight(), off, doubted]},
                    {"name": "ONE Gone Night", "date": "2026-12-30", "unlisted": {"since": "2026-12-13T10:00:00Z", "reads": 2},
                     "fights": [fight("G One", "H One"), fight("I One", "J One", result=CANCELLED)]}])
    assert [(r["fighter_a"], r.get("last_seen_at")) for r in out] == [
        ("Tang Kai", SEEN), ("C One", None), ("E One", None), ("G One", None), ("I One", None)]
    assert all("last_seen_at" not in r for r in out[1:])        # left out, not sent as null: null would erase the stored stamp
    plain = rows(one=[{**ONE_EVENT, "fights": [fight("C One", "D One")]}])[0]
    assert {k: v for k, v in plain.items() if k != "last_seen_at"} == out[1]


def test_no_row_of_a_card_that_is_off_the_schedule_is_stamped_not_even_one_with_a_result(rows):
    """A bout of the card that was cancelled earlier has its result and is
    sent with it — but without the stamp. One stamped row would tell the
    database that the card is still arriving, and its 3-day rule would
    refund the card's open bouts the moment the card starts, although the
    scrapers have not decided that the card is off
    (tests/sql/run_settlement_tests.py plays both)."""
    gone = {"name": "ONE Gone Night", "date": "2026-12-30", "unlisted": {"since": "2026-12-13T10:00:00Z", "reads": 2},
            "fights": [fight("G One", "H One"), fight("I One", "J One", result=CANCELLED),
                       fight("K One", "L One", result=FINISHED)]}
    out = rows(one=[gone, {**ONE_EVENT, "fights": [fight(result=CANCELLED)]}])
    assert [(r["fighter_a"], r.get("result_winner"), "last_seen_at" in r) for r in out] == [
        ("G One", None, False), ("I One", "void", False), ("K One", "a", False), ("Tang Kai", "void", True)]
    # the same card listed again: every row is stamped again
    del gone["unlisted"]
    assert all(r["last_seen_at"] == SEEN for r in rows(one=[gone]))


def test_a_cancelled_bout_keeps_its_stamp_whatever_marks_it_carries(rows):
    """Once a bout has a result it is settled business: sent like any other
    finished bout (a stray "missing" on it changes nothing)."""
    out = rows(one=[{**ONE_EVENT, "fights": [fight(result=CANCELLED, missing={"since": "2026-12-13T10:00:00Z", "reads": 2}),
                                             fight("A One", "B One", result=CANCELLED, relisted=True)]}])
    assert [(r["result_winner"], r["last_seen_at"]) for r in out] == [("void", SEEN), ("void", SEEN)]


def test_last_seen_at_defaults_to_now_in_utc_once_per_run(rows):
    before = datetime.now(timezone.utc).replace(microsecond=0)
    out = rows(one=[{**ONE_EVENT, "fights": [fight(), fight("A One", "B One", result=FINISHED)]}], seen_at=None)
    stamps = {r["last_seen_at"] for r in out}
    assert len(stamps) == 1                                     # one timestamp for the whole run
    stamp = stamps.pop()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp)
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert before <= when <= before + timedelta(seconds=30)


def test_rows_for_a_real_card_are_all_stamped(ufc_335_rows):
    assert {r.get("last_seen_at") for r in ufc_335_rows} == {SEEN}


# ── push_fights ─────────────────────────────────────────────────────────────

class Recorder:
    """Stands in for sync_db.call: remembers what would have been sent."""

    def __init__(self, refuse=None):
        self.sent, self.refuse = [], refuse

    def __call__(self, url, key, path, body, prefer=None):
        self.sent.append({"url": url, "key": key, "path": path, "body": body, "prefer": prefer})
        if self.refuse:
            self.refuse(body)


def http_error(code: int, text: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://db.example/rest/v1/fights", code, "error", {}, io.BytesIO(text.encode()))


@pytest.fixture
def mixed_rows(rows):
    return rows(one=[{**ONE_EVENT, "fights": [fight(), fight("A One", "B One", result=FINISHED),
                                             fight("C One", "D One"), fight("E One", "F One", result=CANCELLED)]}])


def test_push_fights_sends_open_rows_first_and_both_batches_stamped(mixed_rows):
    send = Recorder()
    assert sync_db.push_fights("https://db.example", "secret", mixed_rows, send=send) == 2
    assert [(c["path"], c["prefer"]) for c in send.sent] == [
        ("/rest/v1/fights?on_conflict=fight_key", "resolution=merge-duplicates,return=minimal")] * 2
    open_batch, result_batch = (c["body"] for c in send.sent)
    # Rows without a result go first and carry no result_* keys at all, so
    # they can never blank out a result already stored.
    assert [r["fighter_a"] for r in open_batch] == ["Tang Kai", "C One"]
    assert not [k for r in open_batch for k in r if k.startswith("result_")]
    assert [r["result_winner"] for r in result_batch] == ["a", "void"]
    assert [r["last_seen_at"] for r in open_batch + result_batch] == [SEEN] * 4
    # the API refuses a batch whose rows don't all have the same keys
    for batch in (open_batch, result_batch):
        assert len({frozenset(r) for r in batch}) == 1


def test_push_fights_sends_bouts_that_are_off_the_card_in_a_batch_of_their_own(rows):
    """Rows without the stamp can't share a batch with rows that have it (the
    API refuses mixed columns). They go after the open bouts that are on
    their cards and before the results."""
    mixed = rows(one=[{**ONE_EVENT, "fights": [fight(), fight("A One", "B One", result=FINISHED),
                                              fight("C One", "D One", missing={"since": "2026-12-13T10:00:00Z", "reads": 1})]}])
    send = Recorder()
    assert sync_db.push_fights("https://db.example", "secret", mixed, send=send) == 1
    on_card, off, results = (c["body"] for c in send.sent)
    assert [r["fighter_a"] for r in on_card] == ["Tang Kai"] and on_card[0]["last_seen_at"] == SEEN
    assert [r["fighter_a"] for r in off] == ["C One"] and "last_seen_at" not in off[0]
    assert not [k for k in off[0] if k.startswith("result_")]
    assert [r["result_winner"] for r in results] == ["a"]
    assert all(c["prefer"] == "resolution=merge-duplicates,return=minimal" for c in send.sent)


def test_push_fights_sends_results_of_a_card_that_is_off_the_schedule_in_a_batch_of_their_own(rows):
    """They carry no stamp, the other results do — and the API refuses a
    batch whose rows don't all have the same columns. They go last, and
    count as results sent."""
    mixed = rows(one=[{**ONE_EVENT, "fights": [fight(), fight("A One", "B One", result=FINISHED)]},
                      {"name": "ONE Gone Night", "date": "2026-12-30", "unlisted": {"since": "2026-12-13T10:00:00Z", "reads": 2},
                       "fights": [fight("G One", "H One"), fight("I One", "J One", result=CANCELLED)]}])
    send = Recorder()
    assert sync_db.push_fights("https://db.example", "secret", mixed, send=send) == 2
    assert [[r["fighter_a"] for r in c["body"]] for c in send.sent] == [["Tang Kai"], ["G One"], ["A One"], ["I One"]]
    last = send.sent[3]["body"][0]
    assert last["result_winner"] == "void" and "last_seen_at" not in last
    for c in send.sent:
        assert len({frozenset(r) for r in c["body"]}) == 1      # one set of columns per batch

    # a database from before the column: everything is sent again without it, in two batches
    def refuse(body):
        if any("last_seen_at" in r for r in body):
            raise http_error(400, NO_COLUMN)
    send = Recorder(refuse)
    assert sync_db.push_fights("https://db.example", "secret", mixed, send=send) == 2
    assert [sorted(r["fighter_a"] for r in c["body"]) for c in send.sent[1:]] == [["G One", "Tang Kai"], ["A One", "I One"]]
    for c in send.sent[1:]:
        assert len({frozenset(r) for r in c["body"]}) == 1 and "last_seen_at" not in c["body"][0]


def test_push_fights_on_a_database_without_the_column_still_sends_the_off_card_bouts(rows, capsys):
    mixed = rows(one=[{**ONE_EVENT, "fights": [fight(), fight("A One", "B One", result=FINISHED),
                                              fight("C One", "D One", missing={"since": "2026-12-13T10:00:00Z", "reads": 1})]}])

    def refuse(body):
        if any("last_seen_at" in r for r in body):
            raise http_error(400, NO_COLUMN)
    send = Recorder(refuse)
    assert sync_db.push_fights("https://db.example", "secret", mixed, send=send) == 1
    resent = [r["fighter_a"] for c in send.sent[1:] for r in c["body"]]
    assert sorted(resent) == ["A One", "C One", "Tang Kai"]
    assert not any("last_seen_at" in r for c in send.sent[1:] for r in c["body"])
    for c in send.sent[1:]:
        assert len({frozenset(r) for r in c["body"]}) == 1      # one set of columns per batch
    assert "::warning title=Database setup is out of date::" in capsys.readouterr().out


def test_push_fights_skips_an_empty_batch(rows):
    send = Recorder()
    only_open = rows(one=[{**ONE_EVENT, "fights": [fight()]}])
    assert sync_db.push_fights("https://db.example", "secret", only_open, send=send) == 0
    assert len(send.sent) == 1
    assert sync_db.push_fights("https://db.example", "secret", [], send=send) == 0
    assert len(send.sent) == 1


# What the API answers when a row names a column the table doesn't have.
NO_COLUMN = json.dumps({"code": "PGRST204", "details": None, "hint": None,
                        "message": "Could not find the 'last_seen_at' column of 'fights' in the schema cache"})


def test_push_fights_still_syncs_a_database_without_the_column(mixed_rows, capsys):
    """The site code can go live before the owner pastes the new setup.sql.
    Results and settlement must keep working; only the stamp is dropped."""
    def refuse(body):
        if any("last_seen_at" in r for r in body):
            raise http_error(400, NO_COLUMN)
    send = Recorder(refuse)
    assert sync_db.push_fights("https://db.example", "secret", mixed_rows, send=send) == 2
    assert len(send.sent) == 3                                  # the refused batch, then both batches again
    resent_open, resent_results = send.sent[1]["body"], send.sent[2]["body"]
    strip = lambda r: {k: v for k, v in r.items() if k != "last_seen_at"}
    assert resent_open == [strip(r) for r in mixed_rows if "result_winner" not in r]
    assert resent_results == [strip(r) for r in mixed_rows if "result_winner" in r]
    assert all("last_seen_at" in r for r in mixed_rows)         # the caller's rows are not altered
    warning = capsys.readouterr().out
    assert "::warning title=Database setup is out of date::" in warning
    # This note is what sends the owner to the SQL editor, so it has to give
    # the order: the one-off repair first, setup.sql after. The other way
    # round, the new settle_all() refunds picks the repair was meant to move.
    assert (warning.index("FIRST") < warning.index("supabase/oneoff/2026-12-01-count-stranded-picks.sql")
            < warning.index("supabase/oneoff/2026-12-02-remap-renamed-bouts.sql")
            < warning.index("THEN") < warning.index("supabase/setup.sql"))
    assert warning.count("\n") == 1                             # one line, or GitHub cuts the annotation short


@pytest.mark.parametrize("error", [
    http_error(400, '{"code":"PGRST102","message":"All object keys must match"}'),
    http_error(401, '{"message":"Invalid API key"}'),
    http_error(500, "last_seen_at"),
])
def test_push_fights_does_not_hide_any_other_error(mixed_rows, error):
    def refuse(body):
        raise error
    send = Recorder(refuse)
    with pytest.raises(urllib.error.HTTPError) as caught:
        sync_db.push_fights("https://db.example", "secret", mixed_rows, send=send)
    assert caught.value is error
    assert len(send.sent) == 1                                  # no second attempt


# ── is the database on the current setup.sql? ──────────────────────────────

def test_a_current_database_says_nothing(capsys):
    asked = []
    assert sync_db.check_setup("https://db.example", "secret", fetch=lambda u, k, p: asked.append(p) or []) is True
    assert asked == ["/rest/v1/fights?select=last_seen_at&limit=1", "/rest/v1/fights?select=result_changed_at&limit=1"]
    assert capsys.readouterr().out == ""


def test_a_database_without_corrections_gets_a_warning_and_nothing_else_stops(capsys):
    """The API's answer when a column doesn't exist (PostgREST, 400)."""
    def old_database(url, key, path):
        if "result_changed_at" in path:                           # last_seen_at is there
            raise http_error(400, '{"code":"42703","message":"column fights.result_changed_at does not exist"}')
    assert sync_db.check_setup("https://db.example", "secret", fetch=old_database) is False
    out = capsys.readouterr().out
    assert out.startswith("::warning title=Database setup is out of date::")
    assert "NOT settled again" in out and "supabase/setup.sql" in out


def test_a_database_from_before_the_safety_net_gets_only_the_note_with_the_order(mixed_rows, capsys):
    """Without last_seen_at the database is older still: push_fights() has
    said to run the one-off repair files FIRST and paste setup.sql after.
    check_setup() must not add a second note saying "just paste" — pasting
    first refunds picks the repair was meant to move."""
    def refuse(body):
        if any("last_seen_at" in r for r in body):
            raise http_error(400, NO_COLUMN)

    def oldest_database(url, key, path):
        column = path.split("select=")[1].split("&")[0]
        raise http_error(400, '{"code":"42703","message":"column fights.%s does not exist"}' % column)
    sync_db.push_fights("https://db.example", "secret", mixed_rows, send=Recorder(refuse))
    assert sync_db.check_setup("https://db.example", "secret", fetch=oldest_database) is False
    out = capsys.readouterr().out
    assert out.count("::warning") == 1
    assert "FIRST run supabase/oneoff/2026-12-01-count-stranded-picks.sql" in out
    assert "NOT settled again" not in out


@pytest.mark.parametrize("trouble", [http_error(500, "boom"), http_error(401, "no"),
                                     urllib.error.URLError("down"), TimeoutError()])
def test_a_check_that_fails_for_another_reason_says_nothing(capsys, trouble):
    def broken(url, key, path):
        raise trouble
    assert sync_db.check_setup("https://db.example", "secret", fetch=broken) is None
    assert capsys.readouterr().out == ""


# ── the whole sync run (main) against a fake database ──────────────────────

def run_sync(monkeypatch, rows, *, has_last_seen_at, has_result_changed_at):
    """sync_db.main() as the workflow runs it, with the database replaced:
    a database that has (or lacks) the two columns newer setup.sql files add."""
    missing = [c for c, has in (("last_seen_at", has_last_seen_at), ("result_changed_at", has_result_changed_at))
               if not has]
    monkeypatch.setattr(sync_db.site_config, "load", lambda: {"database_url": "https://db.example"})
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "secret")
    monkeypatch.setattr(sync_db, "rows_from_data", lambda: rows)
    settled = []

    def call(url, key, path, body, prefer=None):
        if path == "/rest/v1/rpc/settle_all":
            settled.append(path)
            return 3
        if any(c in r for r in body for c in missing):
            raise http_error(400, NO_COLUMN)
        return None

    def get(url, key, path):
        for c in missing:
            if c in path:
                raise http_error(400, '{"code":"42703","message":"column fights.%s does not exist"}' % c)
        return []
    push_fights, check_setup = sync_db.push_fights, sync_db.check_setup
    monkeypatch.setattr(sync_db, "call", call)
    monkeypatch.setattr(sync_db, "push_fights", lambda u, k, r: push_fights(u, k, r, send=call))
    monkeypatch.setattr(sync_db, "check_setup", lambda u, k: check_setup(u, k, fetch=get))
    sync_db.main()
    assert settled == ["/rest/v1/rpc/settle_all"]


def test_the_sync_run_warns_when_the_database_cannot_settle_corrections(mixed_rows, monkeypatch, capsys):
    """The owner's only reminder to paste setup.sql: it has to come from the
    real run, not only from check_setup() called on its own."""
    run_sync(monkeypatch, mixed_rows, has_last_seen_at=True, has_result_changed_at=False)
    out = capsys.readouterr().out
    assert out.count("::warning title=Database setup is out of date::") == 1
    assert "NOT settled again" in out
    assert "::notice title=Database sync::" in out


def test_the_sync_run_on_a_current_database_has_no_warning(mixed_rows, monkeypatch, capsys):
    run_sync(monkeypatch, mixed_rows, has_last_seen_at=True, has_result_changed_at=True)
    out = capsys.readouterr().out
    assert "::warning" not in out and "::notice title=Database sync::" in out


def test_the_sync_run_on_a_database_from_before_the_safety_net_gives_only_the_ordered_note(
        mixed_rows, monkeypatch, capsys):
    run_sync(monkeypatch, mixed_rows, has_last_seen_at=False, has_result_changed_at=False)
    out = capsys.readouterr().out
    assert out.count("::warning") == 1
    assert "FIRST run supabase/oneoff/2026-12-01-count-stranded-picks.sql" in out


def test_the_sync_sends_no_column_an_older_database_lacks(mixed_rows):
    """Corrections need nothing from the sync job: every column it writes
    existed before this version (the trigger in setup.sql stamps the rest)."""
    sent = {k for r in mixed_rows for k in r}
    assert sent <= {"fight_key", "promotion", "event_name", "event_date", "starts_at", "fighter_a", "fighter_b",
                    "discipline", "rounds", "odds_a", "odds_b", "result_winner", "result_method", "result_round",
                    "result_finish", "last_seen_at"}
