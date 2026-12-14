"""
scraper/sync_db.py: fight keys and the rows sent to the database.

main() (which talks to Supabase) is deliberately not exercised. rows_from_data()
reads <ROOT>/data/*.json, so tests point ROOT at a temp folder.
"""
import json

import pytest

import sync_db

# Keys produced by the site's own fightKey() (templates/index.html) for real
# bouts from the fixtures, worked out once in a JavaScript engine. If
# fight_key() ever disagrees with these, every stored pick is orphaned.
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
    """Why a flipped or respelled bout loses its picks: it's a different key."""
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


@pytest.fixture
def rows(tmp_path, monkeypatch):
    """rows(one=[events], ufc=[events]) -> rows_from_data() over those files."""
    def run(one=None, ufc=None, ufc_file_promotion="UFC"):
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
        return sync_db.rows_from_data()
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
    every market on a 'draw' row, so signed-in players get their stake back;
    guests don't (bug G1, test_guest_settlement.py)."""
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
    that winner. (The thirteenth, Hooper v Padilla, had no winner: bug A4, below.)"""
    out = ufc_335_rows
    assert len(out) == 13
    assert len({r["fight_key"] for r in out}) == 13
    decided = [r for r in out if r.get("result_winner") in ("a", "b")]
    assert len(decided) == 12
    assert ("Chase Hooper", "Chris Padilla") not in [(r["fighter_a"], r["fighter_b"]) for r in decided]
    main_event = out[0]
    assert (main_event["fight_key"], main_event["rounds"], main_event["result_winner"]) == ("f20dw5b", 5, "b")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="A4: Hooper v Padilla finished with no winner, the scraper gives "
                   "it no result, so its row is sent as still open and settle_all() never refunds the picks on it")
def test_no_row_of_a_finished_card_is_left_open(ufc_335_rows):
    open_rows = [(r["fighter_a"], r["fighter_b"]) for r in ufc_335_rows if "result_winner" not in r]
    assert open_rows == []
