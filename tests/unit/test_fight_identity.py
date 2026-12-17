"""
scraper/fight_identity.py: a fight's key is given once and never worked out
again, and a bout on a freshly read card is recognised by WHO is fighting,
not by how the names are spelled or which corner is listed first.

The cases are the ones the data history really holds (see
test_identity_history.py for the whole history) plus the ones that would do
the most damage if they went wrong: a bout taken for another one hands its
picks to the wrong fight.
"""
import copy
import json

import pytest

import fight_identity as fid
import sync_db

EVENT = "ONE Friday Fights 181 & The Inner Circle 41"


def one(name, slug, **extra):
    return {"name": name, "country": "", "flag": "", "profile": f"https://www.onefc.com/athletes/{slug}/", **extra}


def ufc(name, athlete_id=None, **extra):
    f = {"name": name, "country": "", "flag": "", "record": "", "profile": "", **extra}
    if athlete_id:
        f["source_id"] = athlete_id
    return f


def bout(a, b, **extra):
    return {"label": "Flyweight Muay Thai", "discipline": "mt", "fighter_a": a, "fighter_b": b, "result": None, **extra}


def card(*fights, name=EVENT, **extra):
    return {"name": name, "date": "2026-12-04", "url": "https://www.onefc.com/events/one-friday-fights-181/",
            "fights": [copy.deepcopy(f) for f in fights], **extra}


def saved_card(*fights, promo="ONE", **extra):
    """A card as a data file holds it: every bout with its key."""
    return fid.stamp_saved({"events": [card(*fights, **extra)]}, promo)[0]


def names(ev):
    return [(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in ev["fights"]]


def how(fresh, saved, ids_follow_spelling=True):
    """[(fresh names, saved names, how, flipped)] and the unseen saved names."""
    pairs, unseen = fid.match_bouts(fresh["fights"], saved["fights"], ids_follow_spelling)
    return ([(fid.vs(f), fid.vs(s), h, flipped) for f, s, h, flipped in pairs], [fid.vs(s) for s in unseen])


PANPAYAK = one("Panpayak Jitmuangnon", "panpayak")
LAMNAMOONLEK = one("Lamnamoonlek TDed99", "lamnamoonlek-tded99")


# ── the key ─────────────────────────────────────────────────────────────────

def test_the_formula_still_gives_the_keys_the_database_holds():
    """Keys from supabase/oneoff/2026-12-02-remap-renamed-bouts.sql, typed in
    there by hand from the live data."""
    assert fid.fight_key("ONE", EVENT, "Lamnamoonlek TDed99", "Panpayak Jitmuangnon") == "fqc937o"
    assert fid.fight_key("UFC", "UFC 335", "Alex Pereira", "Sergei Pavlovich") == "fklpqh2"
    assert fid.fight_key("UFC", "UFC Fight Night", "Kyoji Horiguchi", "Asu Almabayev") == "fjozjz"
    assert sync_db.fight_key is fid.fight_key and sync_db.js_hash is fid.js_hash


def test_key_of_reads_the_saved_key_and_never_looks_at_the_names():
    f = bout(PANPAYAK, LAMNAMOONLEK, key="fsaved1")
    assert fid.key_of("ONE", EVENT, f) == "fsaved1"
    assert fid.key_of("UFC", "Some other event", f) == "fsaved1"


def test_key_of_falls_back_to_the_formula_only_for_a_fight_without_a_key():
    f = bout(PANPAYAK, LAMNAMOONLEK)
    assert fid.key_of("ONE", EVENT, f) == fid.fight_key("ONE", EVENT, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99")
    assert fid.key_of("ONE", EVENT, {**f, "key": ""}) == fid.key_of("ONE", EVENT, f)


def test_saved_fights_without_a_key_are_stamped_from_their_saved_names():
    data = {"promotion": "UFC", "events": [
        {"name": "UFC 335", "url": "https://www.espn.com/mma/fightcenter/_/id/600061401",
         "fights": [bout(ufc("Sergei Pavlovich"), ufc("Alex Pereira")), bout(ufc("TBA"), ufc(""))]},
        {"name": "ONE Fight Night 50", "promotion": "ONE", "url": "https://www.onefc.com/events/onefightnight50/",
         "fights": [bout(PANPAYAK, LAMNAMOONLEK, key="fkeptasis")]}]}
    events = fid.stamp_saved(data, "ONE")
    assert [ev["source_id"] for ev in events] == ["600061401", "onefightnight50"]
    assert events[0]["fights"][0]["key"] == "fqvivvk"          # the key the database has for it (see the remap file)
    assert "key" not in events[0]["fights"][1]                 # no two names: never sent to the database
    assert events[1]["fights"][0]["key"] == "fkeptasis"        # a key that is there is never touched


def test_load_saved_is_none_when_there_is_no_readable_file(tmp_path):
    assert fid.load_saved(tmp_path / "events.json", "ONE") is None
    (tmp_path / "events.json").write_text("not json", encoding="utf-8")
    assert fid.load_saved(tmp_path / "events.json", "ONE") is None
    (tmp_path / "events.json").write_text('["a list"]', encoding="utf-8")
    assert fid.load_saved(tmp_path / "events.json", "ONE") is None
    (tmp_path / "events.json").write_text(json.dumps({"events": [card(bout(PANPAYAK, LAMNAMOONLEK))]}), encoding="utf-8")
    assert fid.keys_in(fid.load_saved(tmp_path / "events.json", "ONE")) == {
        fid.fight_key("ONE", EVENT, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99")}
    assert fid.keys_in(None) == set()


def test_a_new_bout_gets_the_key_the_formula_always_gave():
    ev = card(bout(PANPAYAK, LAMNAMOONLEK), bout(one("A", "a"), one("B", "b"), key="fhasone"))
    taken = {"fhasone"}
    assert fid.give_first_keys([ev], "ONE", taken) == 1
    assert ev["fights"][0]["key"] == fid.fight_key("ONE", EVENT, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99")
    assert ev["fights"][1]["key"] == "fhasone"
    assert taken == {"fhasone", ev["fights"][0]["key"]}


def test_a_new_bout_whose_key_belongs_to_another_fight_gets_a_different_one(capsys):
    """Two "UFC Fight Night"s, the same two fighters on both: the formula
    gives both bouts one key, and the second would be settled on the first
    one's result."""
    first = {"name": "UFC Fight Night", "promotion": "UFC", "fights": [bout(ufc("Asu Almabayev", "1"), ufc("Kyoji Horiguchi", "2"))]}
    taken = set()
    fid.give_first_keys([first], "UFC", taken)
    rematch = copy.deepcopy(first)
    del rematch["fights"][0]["key"]
    fid.give_first_keys([rematch], "UFC", taken)
    k1, k2 = first["fights"][0]["key"], rematch["fights"][0]["key"]
    assert k1 == "fq03oqp" and k2 != k1
    assert k2 == fid.fight_key("UFC", "UFC Fight Night", "Asu Almabayev", "Kyoji Horiguchi", again=2)
    assert "::warning title=UFC fight key already in use::" in capsys.readouterr().out
    # always the same answer for the same situation, and a third one differs again
    third = copy.deepcopy(first)
    del third["fights"][0]["key"]
    fid.give_first_keys([third], "UFC", taken)
    assert third["fights"][0]["key"] == fid.fight_key("UFC", "UFC Fight Night", "Asu Almabayev", "Kyoji Horiguchi", again=3)
    assert len({k1, k2, third["fights"][0]["key"]}) == 3


# ── keys of cancelled bouts whose card has left the file ────────────────────

VOID = {"winner": "void", "method": "Cancelled", "round": None}
FN = "UFC Fight Night"


def fight_night(*fights):
    return {"name": FN, "promotion": "UFC", "date": "2026-12-05", "source_id": "600062700", "fights": list(fights)}


def test_a_cancelled_bout_that_leaves_the_file_has_its_key_retired(capsys):
    from datetime import date
    saved = [fight_night(bout(ufc("A A", "1"), ufc("B B", "2"), key="fvoid", result=dict(VOID)),
                         bout(ufc("C C", "3"), ufc("D D", "4"), key="fwon", result={"winner": "a", "method": "Decision"}),
                         bout(ufc("E E", "5"), ufc("F F", "6"), key="fopen"),
                         bout(ufc("G G", "7"), ufc("H H", "8"), key="", result=dict(VOID)))]
    # still in the file: nothing is retired
    assert fid.retire_keys(saved, saved, {}, date(2026, 12, 19)) == {}
    # the card has left: the cancelled bout's key goes on the list — not the keys of bouts that were fought or still open
    assert fid.retire_keys(saved, [], {}, date(2026, 12, 20)) == {"fvoid": "2026-12-20"}
    assert "[key retired] UFC Fight Night: the cancelled bout A A v B B has left the data file; its key fvoid" in capsys.readouterr().out
    # what was on the list stays, with the day it was put there
    assert fid.retire_keys(saved, [], {"fold": "2026-11-01"}, date(2026, 12, 20)) == {"fold": "2026-11-01", "fvoid": "2026-12-20"}
    capsys.readouterr()
    assert fid.retire_keys([], [], {"fvoid": "2026-12-20"}, date(2027, 3, 1)) == {"fvoid": "2026-12-20"}
    assert "[key retired]" not in capsys.readouterr().out          # said once, when it happens


def test_a_retired_key_is_dropped_after_a_year_and_when_it_is_in_the_file_again():
    from datetime import date
    listed = {"fa": "2026-12-20", "fb": "2026-06-01", "fodd": "some day"}
    assert fid.retire_keys([], [], listed, date(2027, 12, 20)) == {"fa": "2026-12-20", "fodd": "2027-12-20"}
    assert fid.retire_keys([], [], listed, date(2027, 12, 21)) == {"fodd": "2027-12-21"}       # 366 days: gone
    assert fid.RETIRED_DAYS == 365
    # a key that is in the file is in use anyway; it is not listed twice
    back = [fight_night(bout(ufc("A A", "1"), ufc("B B", "2"), key="fa", result=dict(VOID)))]
    assert fid.retire_keys(back, back, {"fa": "2026-12-20"}, date(2027, 1, 1)) == {}


@pytest.mark.parametrize("content,want", [
    ('{"events": [], "retired_keys": {"fa": "2026-12-20", "fb": "2027-01-03"}}', {"fa": "2026-12-20", "fb": "2027-01-03"}),
    ('{"events": []}', {}),
    ('{"events": [], "retired_keys": ["fa"]}', {}),
    ('{"events": [], "retired_keys": "fa"}', {}),
    ('{"events": [], "retired_keys": {"fa": 7, "": "2026-12-20", "fb": "2026-12-20", "fc": null}}', {"fb": "2026-12-20"}),
    ('["not", "a", "data", "file"]', {}),
    ('{"events": [', {}),
    (None, {}),
])
def test_the_list_of_retired_keys_is_read_from_a_data_file_whatever_is_in_it(tmp_path, content, want):
    path = tmp_path / "ufc_events.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert fid.load_retired(path) == want


def test_a_new_bout_is_not_given_a_retired_key(capsys):
    """The same two fighters, the same corners, a card of the same name —
    weeks after the first bout was cancelled and its card left the file.
    The formula's first answer is the retired key, so the bout gets the
    second, and the run says why in a blue note (nothing to do)."""
    old_key = fid.fight_key("UFC", FN, "Asu Almabayev", "Kyoji Horiguchi")
    rebooked = fight_night(bout(ufc("Asu Almabayev", "1"), ufc("Kyoji Horiguchi", "2")), bout(ufc("C C", "3"), ufc("D D", "4")))
    taken = set()
    assert fid.give_first_keys([rebooked], "UFC", taken, retired={old_key: "2027-01-10"}) == 2
    new_key = rebooked["fights"][0]["key"]
    assert new_key == fid.fight_key("UFC", FN, "Asu Almabayev", "Kyoji Horiguchi", again=2) != old_key
    assert rebooked["fights"][1]["key"] == fid.fight_key("UFC", FN, "C C", "D D")              # nobody else is touched
    assert taken == {new_key, rebooked["fights"][1]["key"]}
    said = capsys.readouterr().out
    assert said.count("::notice title=UFC cancelled bout booked again::UFC Fight Night: \"Asu Almabayev v Kyoji Horiguchi\"") == 1
    assert f"(key {old_key}, picks refunded; that card left the data file on 2027-01-10)" in said and new_key in said
    assert "::warning" not in said
    # without the list the bout would get the old key back — the row the database still holds as cancelled
    again = fight_night(bout(ufc("Asu Almabayev", "1"), ufc("Kyoji Horiguchi", "2")))
    fid.give_first_keys([again], "UFC", set())
    assert again["fights"][0]["key"] == old_key


def test_a_key_in_a_file_and_a_retired_key_both_in_the_way_give_the_third_answer_and_the_warning(capsys):
    """The first answer is retired, the second belongs to a bout that is in
    a file right now: that one is the case a person should see."""
    k1 = fid.fight_key("UFC", FN, "Asu Almabayev", "Kyoji Horiguchi")
    k2 = fid.fight_key("UFC", FN, "Asu Almabayev", "Kyoji Horiguchi", again=2)
    third = fight_night(bout(ufc("Asu Almabayev", "1"), ufc("Kyoji Horiguchi", "2")))
    fid.give_first_keys([third], "UFC", {k2}, retired={k1: "2027-01-10"})
    assert third["fights"][0]["key"] == fid.fight_key("UFC", FN, "Asu Almabayev", "Kyoji Horiguchi", again=3)
    said = capsys.readouterr().out
    assert "::warning title=UFC fight key already in use::" in said and "cancelled bout booked again" not in said


# ── source ids ──────────────────────────────────────────────────────────────

def test_event_ids():
    assert fid.one_event_id("https://www.onefc.com/events/one-friday-fights-181/") == "one-friday-fights-181"
    assert fid.one_event_id("https://www.onefc.com/events/ONE-Samurai-6") == "one-samurai-6"
    assert fid.espn_event_id("https://www.espn.com/mma/fightcenter/_/id/600061401/league/ufc") == "600061401"
    assert fid.espn_event_id("https://www.espn.com/mma/fightcenter/_/id/600061401") == "600061401"   # ESPN writes both
    assert fid.event_id({"source_id": 600061401, "url": "https://www.espn.com/x/_/id/5"}) == "600061401"
    assert fid.event_id({"url": ""}) == "" and fid.event_id({}) == ""


def test_fighter_ids():
    assert fid.fighter_id(PANPAYAK) == "panpayak"
    assert fid.fighter_id(ufc("Alex Pereira", "4705658")) == "4705658"
    assert fid.fighter_id(ufc("Alex Pereira")) == ""
    # the "All Athletes" link once read as a fighter: the directory page is nobody's profile
    assert fid.fighter_id({"name": "All Athletes", "profile": "https://www.onefc.com/athletes/"}) == ""


def test_an_event_is_found_by_its_id_not_its_name():
    old = [{"name": "UFC Fight Night", "date": "2026-11-21", "url": "https://www.espn.com/mma/fightcenter/_/id/600061665/league/ufc"},
           {"name": "UFC Fight Night", "date": "2026-12-05", "url": "https://www.espn.com/mma/fightcenter/_/id/600062700"}]
    assert fid.find_event({"name": "UFC Fight Night", "source_id": "600062700"}, old) is old[1]
    assert fid.find_event({"name": "UFC Fight Night: renamed", "source_id": "600061665"}, old) is old[0]
    assert fid.find_event({"name": "UFC Fight Night", "date": "2026-12-05", "source_id": "600099999"}, old) is None
    # only an event with no id at all (it has no address) is found by name AND date
    assert fid.find_event({"name": "UFC Fight Night", "date": "2026-12-05"}, old) is old[1]
    assert fid.find_event({"name": "UFC Fight Night", "date": "2026-12-19"}, old) is None
    assert fid.find_event({"name": "UFC 335", "source_id": "1"}, None) is None


# An event whose id at the source changes (onefc.com gives it a tidier
# address) is found by no id. Left at that, it would be a new event, and each
# of its bouts would find its usual key "already in use" — by its own saved
# self — and be given a second one, leaving every pick on the card behind.

NEW_ADDRESS = "https://www.onefc.com/events/one-friday-fights-181-inner-circle-41/"
THREE_BOUTS = (bout(PANPAYAK, LAMNAMOONLEK), bout(one("Rak Erawan", "rak-erawan"), one("Kongsuk Fairtex", "kongsuk-fairtex")),
               bout(one("Ilyas Musaev", "ilyas-musaev"), one("Lauri Suomela", "lauri-suomela")))


def test_an_event_under_a_new_address_is_found_by_its_day_and_its_bouts():
    old = saved_card(*THREE_BOUTS)
    fresh = card(*THREE_BOUTS, url=NEW_ADDRESS, name="ONE Friday Fights 181")      # renamed as well: the name isn't needed
    assert fid.find_event(fresh, [old]) is None
    assert fid.find_moved_event(fresh, [old], listed_now=set(), ids_follow_spelling=True) is old
    # half of the smaller card is enough (cards change a little every day), with the corners either way round
    changed = card(bout(LAMNAMOONLEK, PANPAYAK), bout(one("A", "a"), one("B", "b")), bout(one("C", "c"), one("D", "d")),
                   bout(one("E", "e"), one("F", "f")), url=NEW_ADDRESS)
    assert fid.find_moved_event(changed, [saved_card(*THREE_BOUTS[:2])], set(), True) is not None


def test_an_event_that_is_still_listed_under_its_own_address_is_never_taken_over():
    """Two cards on one day sharing bouts would be a mistake at the source;
    the saved one is still there, so the new one is simply new."""
    old = saved_card(*THREE_BOUTS)
    fresh = card(*THREE_BOUTS, url=NEW_ADDRESS)
    assert fid.find_moved_event(fresh, [old], listed_now={"one-friday-fights-181"}, ids_follow_spelling=True) is None


def test_an_event_on_another_day_is_not_the_same_event_under_a_new_address():
    """A rematch card, or the next "UFC Fight Night": same names, later day."""
    old = saved_card(*THREE_BOUTS)
    later = card(*THREE_BOUTS, url=NEW_ADDRESS, date="2026-12-11")
    assert fid.find_moved_event(later, [old], set(), True) is None
    # with no day on one of them, the event's name has to be the same instead
    undated = card(*THREE_BOUTS, url=NEW_ADDRESS, date="")
    assert fid.find_moved_event(undated, [old], set(), True) is old
    assert fid.find_moved_event({**undated, "name": "ONE Fight Night 50"}, [old], set(), True) is None


def test_an_event_with_mostly_other_bouts_is_not_the_same_event_under_a_new_address():
    old = saved_card(*THREE_BOUTS)
    other = card(THREE_BOUTS[0], bout(one("A", "a"), one("B", "b")), bout(one("C", "c"), one("D", "d")), url=NEW_ADDRESS)
    assert fid.find_moved_event(other, [old], set(), True) is None
    # a fighter in common is not a bout in common
    reshuffled = card(bout(PANPAYAK, one("Rak Erawan", "rak-erawan")), bout(LAMNAMOONLEK, one("Ilyas Musaev", "ilyas-musaev")), url=NEW_ADDRESS)
    assert fid.find_moved_event(reshuffled, [old], set(), True) is None
    # and bouts with nobody announced say nothing about which card this is
    tba = bout(ufc("TBA"), ufc("Opponent TBA"), source_id="401")
    assert fid.find_moved_event(card(tba, url=NEW_ADDRESS), [saved_card(tba)], set(), False) is None


def test_no_guess_between_two_saved_events_it_could_be():
    old, twin = saved_card(*THREE_BOUTS), saved_card(*THREE_BOUTS, url="https://www.onefc.com/events/somewhere-else/")
    assert fid.find_moved_event(card(*THREE_BOUTS, url=NEW_ADDRESS), [old, twin], set(), True) is None


def test_only_an_event_with_an_id_of_its_own_can_have_moved():
    old = saved_card(*THREE_BOUTS)
    assert fid.find_moved_event(card(*THREE_BOUTS, url=""), [old], set(), True) is None        # no address: find_event's job
    assert fid.find_moved_event(card(*THREE_BOUTS), [old], set(), True) is None                # the same address: not moved
    assert fid.find_moved_event(card(*THREE_BOUTS, url=NEW_ADDRESS), None, set(), True) is None


# ── names ───────────────────────────────────────────────────────────────────

def test_norm_name():
    assert fid.norm_name("José  Souza") == "jose souza"
    assert fid.norm_name("A’Keitheon Whitner") == fid.norm_name("A'Keitheon Whitner") == "akeitheon whitner"
    assert fid.norm_name("Mateusz Rębecki") == "mateusz rebecki"
    assert fid.norm_name("อนุสรณ์") != ""                     # nothing left in plain letters: kept as it is


@pytest.mark.parametrize("a,b", [
    ("marats jankovskis", "marat jankovskij"),      # ONE FF177
    ("moses mokharidx", "moses mokhari"),           # ONE FF182
    ("lamnamoonlek tdet99", "lamnamoonlek tded99"),
    ("nattakorn kesorn", "natakorn kesorn"),
    ("singharat sit khuntab", "singharat sitkhuntab"),
])
def test_names_that_read_like_one_name_respelled(a, b):
    assert fid.names_close(a, b) and fid.names_close(b, a)


@pytest.mark.parametrize("a,b", [
    ("nuapayak jitmuangnon", "anusorn jitmuangnon"),        # two fighters of one gym (ONE FF181, a real swap)
    ("kumanthong jitmuangnon", "kumanngern jitmuangnon"),
    ("petmuangsri tded99", "petsangwan tded99"),
    ("saiyok kiatpraison", "superjeng sor rungsak"),
    ("shara magomedov", "roman kopylov"),
    ("wang junguang", "wang junliang"),
    ("jose henrique", "jose souza"),                         # the same man, but not a respelling
    ("panpayak jitmuangnon", "panpayak jitmuangnon"),        # the same name is not "respelled"
    ("", "panpayak"),
    ("ranma", "kanma"), ("kaito", "kaido"), ("yuto ito", "yuta ito"),   # too short to tell a respelling from a namesake
])
def test_names_that_do_not(a, b):
    assert not fid.names_close(a, b)


def test_odd_values_in_a_saved_file_are_read_as_nothing_known():
    assert fid.event_id({"url": 5}) == "" and fid.fighter_id({"profile": ["x"]}) == "" and fid.fighter_id(None) == ""
    saved = fid.stamp_saved({"events": [card(bout({"name": "A", "record": 3, "country": None}, {"name": "B"})), "junk"]}, "ONE")
    assert len(saved) == 1 and saved[0]["fights"][0]["key"]
    assert how(card(bout(one("A", "a"), one("B", "b"))), saved[0])[0][0][2] == "same"


def test_placeholders():
    for name in ("TBA", "tbd", "Opponent TBA", "To Be Announced", "", None):
        assert fid.is_placeholder(name)
    assert not fid.is_placeholder("Tba Kelasport")


# ── which bout is which ─────────────────────────────────────────────────────

def test_the_same_two_profile_links_are_the_same_bout_whatever_the_names_say():
    """ONE FF181: 'Lamnamoonlek Torfunfarm' -> 'TDet99' -> 'TDed99', one link throughout."""
    saved = saved_card(bout(PANPAYAK, one("Lamnamoonlek Torfunfarm", "lamnamoonlek-tded99")))
    fresh = card(bout(PANPAYAK, LAMNAMOONLEK))
    assert how(fresh, saved) == ([("Panpayak Jitmuangnon v Lamnamoonlek TDed99",
                                   "Panpayak Jitmuangnon v Lamnamoonlek Torfunfarm", "same", False)], [])


def test_corners_swapped_is_the_same_bout_and_says_so():
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK))
    fresh = card(bout(LAMNAMOONLEK, PANPAYAK))
    assert how(fresh, saved)[0][0][2:] == ("same", True)


def test_a_misread_name_with_the_right_links_is_still_the_same_bout():
    """ONE FF181's No Contest: both names once came out as the sticker's text."""
    saved = saved_card(bout(one("Kumanthong Jitmuangnon", "kumanthong-jitmuangnon"), one("Berkbarn Lookmuangpet", "berkbarn-lookmuangpet")))
    fresh = card(bout(one("No ContestNC", "kumanthong-jitmuangnon"), one("No ContestNC", "berkbarn-lookmuangpet")))
    assert how(fresh, saved)[0][0][2:] == ("same", False)


def test_the_same_names_are_the_same_bout_when_a_file_has_no_ids():
    """A UFC file saved before ids were kept, against a feed that has them."""
    saved = saved_card(bout(ufc("Sergei Pavlovich"), ufc("Alex Pereira")), promo="UFC", name="UFC 335")
    fresh = card(bout(ufc("Alex Pereira", "4705658"), ufc("Sergei Pavlovich", "4217395")), name="UFC 335")
    assert how(fresh, saved, ids_follow_spelling=False)[0][0][2:] == ("same", True)


def test_accents_and_capitals_do_not_make_a_new_name():
    saved = saved_card(bout(ufc("Uros Medic"), ufc("KEVIN HOLLAND")), promo="UFC")
    fresh = card(bout(ufc("Uroš Medić", "1"), ufc("Kevin Holland", "2")))
    assert how(fresh, saved, ids_follow_spelling=False)[0][0][2:] == ("same", False)


def test_one_fighter_the_same_and_the_other_respelled_with_a_corrected_link():
    """ONE FF177 and FF182: the name and the profile link were corrected together."""
    saved = saved_card(bout(one("Marats Jankovskis", "marats-jankovskis", country="Latvia"), one("Retsu Sashida", "retsu-sashida")),
                       bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokharidx", "moses-mokharidx")))
    fresh = card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokhari", "moses-mokhari")),
                 bout(one("Marat Jankovskij", "marat-jankovskij", country="Latvia"), one("Retsu Sashida", "retsu-sashida")))
    assert how(fresh, saved) == ([
        ("Rasul Rahimov v Moses Mokhari", "Rasul Rahimov v Moses Mokharidx", "respelled", False),
        ("Marat Jankovskij v Retsu Sashida", "Marats Jankovskis v Retsu Sashida", "respelled", False)], [])


def test_a_respelled_and_swapped_bout():
    saved = saved_card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokharidx", "moses-mokharidx")))
    fresh = card(bout(one("Moses Mokhari", "moses-mokhari"), one("Rasul Rahimov", "rasul-rahimov")))
    assert how(fresh, saved)[0][0][2:] == ("respelled", True)


@pytest.mark.parametrize("was,now", [
    # real opponent changes, each with one fighter staying
    (("Mirmehti Miriyev", "mirmehti-miriyev", "Waldimir Britez", "waldimir-britez"),
     ("Mirmehti Miriyev", "mirmehti-miriyev", "Lutfullo Sohibnazarov", "lutfullo-sohibnazarov")),
    (("Nuapayak Jitmuangnon", "nuapayak-jitmuangnon", "Petsuphan Lookmuangpet", "petsuphan-lookmuangpet"),
     ("Anusorn Jitmuangnon", "anusorn-jitmuangnon", "Petsuphan Lookmuangpet", "petsuphan-lookmuangpet")),
    (("Selina Flores", "selina-flores", "Kana", "kana"), ("Kana", "kana", "Yu Yau Pui", "yu-yau-pui")),
    (("Jordan Wilson", "jordan-wilson", "Chalamkhao Sitkhunma", "chalamkhao-sitkhunma"),
     ("Chalamkhao Sitkhunma", "chalamkhao-sitkhunma", "Slatan Jitmuangnon", "slatan-jitmuangnon")),
])
def test_a_replaced_opponent_makes_a_new_bout(was, now):
    saved = saved_card(bout(one(was[0], was[1]), one(was[2], was[3])))
    fresh = card(bout(one(now[0], now[1]), one(now[2], now[3])))
    assert how(fresh, saved) == ([], [f"{was[0]} v {was[2]}"])


def test_a_replaced_opponent_in_the_same_espn_slot_makes_a_new_bout():
    """UFC Fight Night 2026-12-05: Adesanya's opponent Magomedov was replaced
    by Kopylov. Even if ESPN keeps the bout's number, it is another fight."""
    saved = saved_card(bout(ufc("Israel Adesanya", "4285679"), ufc("Shara Magomedov", "5088187"), source_id="401933600"), promo="UFC")
    fresh = card(bout(ufc("Israel Adesanya", "4285679"), ufc("Roman Kopylov", "4040928"), source_id="401933600"))
    assert how(fresh, saved, ids_follow_spelling=False) == ([], ["Israel Adesanya v Shara Magomedov"])


def test_espn_athlete_numbers_that_differ_are_two_people_however_alike_the_names():
    saved = saved_card(bout(ufc("Israel Adesanya", "1"), ufc("Marats Jankovskis", "20")), promo="UFC")
    fresh = card(bout(ufc("Israel Adesanya", "1"), ufc("Marat Jankovskij", "21")))
    assert how(fresh, saved, ids_follow_spelling=False) == ([], ["Israel Adesanya v Marats Jankovskis"])
    # ...while ONE's ids are part of the profile link and are corrected with the name
    assert how(fresh, saved, ids_follow_spelling=True)[0][0][2] == "respelled"


def test_the_same_espn_numbers_are_the_same_bout_whatever_the_name_says_now():
    saved = saved_card(bout(ufc("Jonny Parsons", "11"), ufc("Jose Henrique", "12")), promo="UFC")
    fresh = card(bout(ufc("Jonny Parsons", "11"), ufc("José Souza", "12")))
    assert how(fresh, saved, ids_follow_spelling=False)[0][0][2:] == ("same", False)


def test_a_name_espn_rewrote_is_recognised_in_a_file_without_ids_by_record_and_country():
    """UFC Fight Night 2026-11-07, before the site went live: 'Jose Henrique'
    became 'José Souza' — same record, same country, same opponent."""
    saved = saved_card(bout(ufc("Jonny Parsons", record="9-3-0", country="USA"),
                            ufc("Jose Henrique", record="9-1-0", country="Brazil")), promo="UFC")
    fresh = card(bout(ufc("Jonny Parsons", "11", record="9-3-0", country="USA"),
                      ufc("José Souza", "12", record="9-1-0", country="Brazil")))
    assert how(fresh, saved, ids_follow_spelling=False)[0][0][2:] == ("respelled", False)
    # a different record, or no record at all, is not enough
    for record in ("9-2-0", ""):
        other = copy.deepcopy(fresh)
        other["fights"][0]["fighter_b"]["record"] = record
        if not record:
            saved2 = copy.deepcopy(saved)
            saved2["fights"][0]["fighter_b"]["record"] = ""
        else:
            saved2 = saved
        assert how(other, saved2, ids_follow_spelling=False)[0] == []
    # and never for ONE, where a shared word is usually the gym's name
    assert how(fresh, saved, ids_follow_spelling=True)[0] == []


def test_a_shared_surname_with_the_same_record_and_country_is_not_a_renamed_fighter():
    """The rule above is for ONE fighter ESPN renamed. An opponent replaced by
    a namesake ("Jean Silva" out, "Bruno Silva" in — Silva is the commonest
    surname on a UFC card) is a different fight even when record and country
    happen to agree: only the FIRST name staying the same counts."""
    saved = saved_card(bout(ufc("Jon Jones", record="28-1-0", country="USA"),
                            ufc("Jean Silva", record="10-2-0", country="Brazil")), promo="UFC")
    fresh = card(bout(ufc("Jon Jones", "1", record="28-1-0", country="USA"),
                      ufc("Bruno Silva", "2", record="10-2-0", country="Brazil")))
    assert how(fresh, saved, ids_follow_spelling=False) == ([], ["Jon Jones v Jean Silva"])


def test_the_record_and_country_rule_is_only_for_a_file_saved_without_ids():
    """Once the saved fighter has ESPN's athlete number, the number says who
    he is. A fresh fighter who comes without a number is then somebody we
    can't recognise — never "the same man, renamed"."""
    saved = saved_card(bout(ufc("Jonny Parsons", "11", record="9-3-0", country="USA"),
                            ufc("Jose Henrique", "12", record="9-1-0", country="Brazil")), promo="UFC")
    fresh = card(bout(ufc("Jonny Parsons", "11", record="9-3-0", country="USA"),
                      ufc("José Souza", record="9-1-0", country="Brazil")))
    assert how(fresh, saved, ids_follow_spelling=False) == ([], ["Jonny Parsons v Jose Henrique"])
    # ...and a nearly identical name is still a respelling, number or not
    close = card(bout(ufc("Jonny Parsons", "11", record="9-3-0", country="USA"),
                      ufc("José Henriques", record="9-1-0", country="Brazil")))
    assert how(close, saved, ids_follow_spelling=False)[0][0][2] == "respelled"


def test_a_respelling_is_not_accepted_when_the_country_is_another():
    saved = saved_card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokharidx", "moses-mokharidx", country="South Africa")))
    fresh = card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokhari", "moses-mokhari", country="Kenya")))
    assert how(fresh, saved)[0] == []


def test_a_respelling_is_not_accepted_when_two_bouts_could_be_meant():
    """Never a guess between candidates: both stay unmatched and get new keys."""
    saved = saved_card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokharidx", "moses-mokharidx")))
    fresh = card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokhari", "moses-mokhari")),
                 bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokharid", "moses-mokharid")))
    assert how(fresh, saved) == ([], ["Rasul Rahimov v Moses Mokharidx"])


def test_both_fighters_changed_is_a_new_bout():
    saved = saved_card(bout(one("Marats Jankovskis", "marats-jankovskis"), one("Moses Mokharidx", "moses-mokharidx")))
    fresh = card(bout(one("Marat Jankovskij", "marat-jankovskij"), one("Moses Mokhari", "moses-mokhari")))
    assert how(fresh, saved)[0] == []


def test_a_saved_bout_is_never_given_to_two_fresh_bouts():
    """A page that shows a bout twice: the second copy is a bout of its own."""
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK))
    fresh = card(bout(PANPAYAK, LAMNAMOONLEK), bout(LAMNAMOONLEK, PANPAYAK))
    pairs, unseen = how(fresh, saved)
    assert len(pairs) == 1 and pairs[0][3] is False and unseen == []


def test_placeholders_are_only_matched_by_espns_bout_number():
    """'TBA v Opponent TBA' can be on a card twice; the names say nothing."""
    tba = lambda number: bout(ufc("TBA"), ufc("Opponent TBA"), source_id=number)
    saved = saved_card(tba("401"), tba("402"), promo="UFC")
    fresh = card(tba("402"), tba("403"), tba("401"))
    pairs, unseen = fid.match_bouts(fresh["fights"], saved["fights"], False)
    assert [(f["source_id"], s["source_id"], h) for f, s, h, _ in pairs] == [("402", "402", "tba"), ("401", "401", "tba")]
    assert unseen == []


def test_a_placeholder_bout_is_not_the_bout_its_fighters_are_announced_for():
    saved = saved_card(bout(ufc("TBA"), ufc("Opponent TBA"), source_id="401"), promo="UFC")
    fresh = card(bout(ufc("Jacqueline Cavalcanti", "1"), ufc("Michelle Montague", "2"), source_id="401"))
    assert how(fresh, saved, False) == ([], ["TBA v Opponent TBA"])
    half = saved_card(bout(ufc("Damian Pinas", "5"), ufc("TBA"), source_id="401"), promo="UFC")
    assert how(card(bout(ufc("Damian Pinas", "5"), ufc("Chris Ewert", "6"), source_id="401")), half, False)[0] == []


def test_a_single_placeholder_bout_in_a_file_without_bout_numbers_is_found_again():
    saved = saved_card(bout(ufc("TBA"), ufc("Opponent TBA")), promo="UFC")
    fresh = card(bout(ufc("TBA"), ufc("Opponent TBA"), source_id="401"))
    assert how(fresh, saved, False)[0][0][2] == "tba"
    two = card(bout(ufc("TBA"), ufc("Opponent TBA"), source_id="401"), bout(ufc("TBA"), ufc("Opponent TBA"), source_id="402"))
    assert how(two, saved, False) == ([], ["TBA v Opponent TBA"])        # which of the two? nobody can say


def test_a_bout_with_one_fighter_announced_is_found_again_by_that_fighter():
    """"Jacqueline Cavalcanti v TBA": the named fighter says which bout it is,
    so it stays the same bout when ESPN gives the slot a new number — and
    when it lists the two corners the other way round."""
    saved = saved_card(bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401936998"), promo="UFC")
    renumbered = card(bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401999999"))
    assert how(renumbered, saved, False) == ([("Jacqueline Cavalcanti v TBA", "Jacqueline Cavalcanti v TBA", "tba", False)], [])
    turned = card(bout(ufc("TBA"), ufc("Jacqueline Cavalcanti", "4379258"), source_id="401999999"))
    assert how(turned, saved, False)[0][0][2:] == ("tba", True)
    # a file saved before ids were kept: the same name is the same fighter
    old_file = saved_card(bout(ufc("Jacqueline Cavalcanti"), ufc("TBA")), promo="UFC")
    assert how(renumbered, old_file, False)[0][0][2:] == ("tba", False)


def test_a_bout_with_one_fighter_announced_is_not_found_by_another_fighter_or_a_guess():
    saved = saved_card(bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401936998"), promo="UFC")
    # somebody else waiting for an opponent, even in the same numbered slot
    other = card(bout(ufc("Michelle Montague", "5"), ufc("TBA"), source_id="401936998"))
    assert how(other, saved, False) == ([], ["Jacqueline Cavalcanti v TBA"])
    # the feed shows her twice under new numbers: which one? nobody can say
    twice = card(bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401999998"),
                 bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401999999"))
    assert how(twice, saved, False) == ([], ["Jacqueline Cavalcanti v TBA"])
    # ...unless one of the two still has the saved number
    one_kept = card(bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401999998"),
                    bout(ufc("Jacqueline Cavalcanti", "4379258"), ufc("TBA"), source_id="401936998"))
    pairs, unseen = fid.match_bouts(one_kept["fights"], saved["fights"], False)
    assert [(f["source_id"], h) for f, _s, h, _ in pairs] == [("401936998", "tba")] and unseen == []


def test_a_bout_with_nobody_announced_is_still_only_found_by_its_number():
    """"TBA v Opponent TBA" under a new number may be the old slot or a new
    one; with no fighter to go by, it is taken as new."""
    saved = saved_card(bout(ufc("TBA"), ufc("Opponent TBA"), source_id="401"), promo="UFC")
    fresh = card(bout(ufc("TBA"), ufc("Opponent TBA"), source_id="402"))
    assert how(fresh, saved, False) == ([], ["TBA v Opponent TBA"])


# ── mirror ──────────────────────────────────────────────────────────────────

def test_mirror_turns_everything_that_says_a_or_b():
    f = bout(PANPAYAK, LAMNAMOONLEK, result={"winner": "a", "method": "Decision", "round": 3},
             odds=[1.5, 2.6], p_a=0.634, odds_src="market", market_for=["Panpayak Jitmuangnon", "Lamnamoonlek TDed99"])
    before = copy.deepcopy(f)
    fid.mirror(f)
    assert (f["fighter_a"], f["fighter_b"]) == (before["fighter_b"], before["fighter_a"])
    assert f["result"] == {"winner": "b", "method": "Decision", "round": 3}
    assert (f["odds"], f["p_a"], f["market_for"]) == ([2.6, 1.5], 0.366, ["Lamnamoonlek TDed99", "Panpayak Jitmuangnon"])
    assert fid.mirror(f) == before                               # and back again


@pytest.mark.parametrize("result", [None, {"winner": "draw", "method": "Draw", "round": 3},
                                    {"winner": "void", "method": "Cancelled", "round": None}])
def test_mirror_leaves_a_result_without_a_side_alone(result):
    f = bout(PANPAYAK, LAMNAMOONLEK, result=result)
    assert fid.mirror(f)["result"] == result


def test_mirror_does_not_change_a_result_shared_with_another_bout():
    shared = {"winner": "a", "method": "Decision", "round": 3}
    f = bout(PANPAYAK, LAMNAMOONLEK, result=shared)
    fid.mirror(f)
    assert shared["winner"] == "a" and f["result"]["winner"] == "b"


# ── merge_card ──────────────────────────────────────────────────────────────

def test_merge_keeps_the_saved_key_and_side_and_shows_the_fresh_names():
    saved = saved_card(bout(one("Panpayak Jitmuangnon", "panpayak", record="8-5-0"),
                            one("Lamnamoonlek TDet99", "lamnamoonlek-tded99", record="4-2-0"), odds=[1.6, 2.3], p_a=0.59))
    key = saved["fights"][0]["key"]
    fresh = card(bout(one("Lamnamoonlek TDed99", "lamnamoonlek-tded99", record="4-3-0"), one("Panpayak Jitmuangnon", "panpayak", record="9-5-0"),
                      result={"winner": "b", "method": "Decision", "round": 3}, id=9, label="Flyweight Kickboxing"))
    report = fid.merge_card(fresh, saved, True)
    f = fresh["fights"][0]
    assert f["key"] == key == fid.fight_key("ONE", EVENT, "Panpayak Jitmuangnon", "Lamnamoonlek TDet99")
    assert names(fresh) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]
    assert (f["fighter_a"]["record"], f["fighter_b"]["record"]) == ("9-5-0", "4-3-0")     # the page's, each on its fighter
    assert f["fighter_b"]["was"] == ["Lamnamoonlek TDet99"] and "was" not in f["fighter_a"]
    assert f["result"] == {"winner": "a", "method": "Decision", "round": 3}
    assert (f["odds"], f["p_a"]) == ([1.6, 2.3], 0.59)                                    # saved, already A-then-B
    assert (f["id"], f["label"]) == (9, "Flyweight Kickboxing")
    assert report["renamed"] == [("Lamnamoonlek TDet99", "Lamnamoonlek TDed99")]
    assert report["new"] == [] and report["unseen"] == []


def test_merge_reports_new_and_unseen_bouts_and_adds_neither():
    gone = bout(one("Nongbeer Sor Sakkasem", "nongbeer-sor-sakkasem"), one("Turar Duisekhan", "turar-duisekhan"))
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK), gone)
    new = bout(one("Ilyas Musaev", "ilyas-musaev"), one("Lauri Suomela", "lauri-suomela"))
    fresh = card(new, bout(PANPAYAK, LAMNAMOONLEK))
    report = fid.merge_card(fresh, saved, True)
    assert [fid.vs(f) for f in report["new"]] == ["Ilyas Musaev v Lauri Suomela"]
    assert report["unseen"] == [saved["fights"][1]]
    assert names(fresh) == [("Ilyas Musaev", "Lauri Suomela"), ("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]
    assert "key" not in fresh["fights"][0] and fresh["fights"][1]["key"] == saved["fights"][0]["key"]


@pytest.mark.parametrize("saved_result,fresh_result,want", [
    ({"winner": "a", "method": "Decision", "round": 3}, None, {"winner": "a", "method": "Decision", "round": 3}),
    ({"winner": "void", "method": "Cancelled", "round": None}, {"winner": "void", "method": "Cancelled", "round": None},
     {"winner": "void", "method": "Cancelled", "round": None}),
    ({"winner": "draw", "method": "No Contest", "round": 2}, {"winner": "b", "method": "KO/TKO", "round": 2},
     {"winner": "b", "method": "KO/TKO", "round": 2}),
    (None, {"winner": "b", "method": "KO/TKO", "round": 2}, {"winner": "b", "method": "KO/TKO", "round": 2}),
    (None, None, None),
])
def test_merge_result_rules(saved_result, fresh_result, want):
    """A saved result is never replaced by "no result"; a bout the source
    itself shows as cancelled stays the cancelled bout we had; otherwise the
    page's result is the result."""
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK, result=saved_result))
    fresh = card(bout(PANPAYAK, LAMNAMOONLEK, result=fresh_result))
    fid.merge_card(fresh, saved, True)
    assert fresh["fights"][0]["result"] == want
    assert fresh["fights"][0]["key"] == saved["fights"][0]["key"]


CANCELLED = {"winner": "void", "method": "Cancelled", "round": None}
ANANE = one("Yonis Anane", "yonis-anane")
RHENIMI = one("Abdessamie Rhenimi", "abdessamie-rhenimi")


@pytest.mark.parametrize("fresh_result", [None, {"winner": "a", "method": "KO/TKO", "round": 1}])
def test_a_cancelled_bout_is_never_matched_with_a_live_bout_on_the_page(fresh_result):
    """A cancelled bout's picks were refunded, and that can't be taken back.
    The same two fighters on the page again — open for picks, or with a real
    result — are a NEW bout: nothing of the cancelled one is carried over to
    it (no key, no "cancelled"), and the cancelled one is reported as not on
    the page, unchanged, so the caller keeps it."""
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK, result=dict(CANCELLED)), bout(ANANE, RHENIMI))
    fresh = card(bout(PANPAYAK, LAMNAMOONLEK, result=fresh_result), bout(ANANE, RHENIMI))
    report = fid.merge_card(fresh, saved, True)
    back = fresh["fights"][0]
    assert "key" not in back and back["result"] == fresh_result
    assert report["new"] == [back] and len(report["unseen"]) == 1 and report["unseen"][0] is saved["fights"][0]
    assert saved["fights"][0]["result"] == CANCELLED
    assert [fid.vs(f) for f, _s, _how, _flipped in report["pairs"]] == ["Yonis Anane v Abdessamie Rhenimi"]


def test_the_bout_that_came_back_after_a_cancellation_is_matched_with_itself_from_then_on():
    """Next run the file holds both: the cancelled bout and the new one with
    its own key. The page's bout is the new one — also when the cancelled one
    comes first in the file — so it is not given a third key."""
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK, result=dict(CANCELLED)), bout(PANPAYAK, LAMNAMOONLEK))
    new_key = saved["fights"][1]["key"] = "fnewkey"
    fresh = card(bout(LAMNAMOONLEK, PANPAYAK))
    report = fid.merge_card(fresh, saved, True)
    assert fresh["fights"][0]["key"] == new_key and fresh["fights"][0]["result"] is None
    assert names(fresh) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]      # kept the saved way round
    assert report["new"] == [] and len(report["unseen"]) == 1 and report["unseen"][0] is saved["fights"][0]


def test_the_mark_of_a_bout_that_was_off_the_card_is_not_carried_to_the_bout_on_the_page():
    """"missing" says the page had stopped showing a bout (off_card.py). A
    bout that is matched is on the page, so the mark stays behind."""
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK))
    saved["fights"][0]["missing"] = {"since": "2026-12-08T10:00:00Z", "reads": 1}
    fresh = card(bout(PANPAYAK, LAMNAMOONLEK))
    fid.merge_card(fresh, saved, True)
    assert fresh["fights"][0]["key"] == saved["fights"][0]["key"] and "missing" not in fresh["fights"][0]


def test_merge_keeps_a_saved_result_on_its_fighter_when_the_page_swaps_the_corners():
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK, result={"winner": "a", "method": "Decision", "round": 3}))
    fresh = card(bout(LAMNAMOONLEK, PANPAYAK))
    fid.merge_card(fresh, saved, True)
    assert names(fresh) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]
    assert fresh["fights"][0]["result"]["winner"] == "a"


def test_merge_keeps_a_sportsbook_line_and_points_it_at_the_names_shown_now():
    """odds.py keeps a market line only while market_for names the two
    fighters as they are listed — so it has to follow a respelled name."""
    saved = saved_card(bout(ufc("Jonny Parsons", "11"), ufc("Jose Henrique", "12"), odds=[1.5, 2.6], p_a=0.634,
                            odds_src="market", market_for=["Jonny Parsons", "Jose Henrique"],
                            market_at="2026-12-01T10:00:00Z"), promo="UFC")
    fresh = card(bout(ufc("José Souza", "12"), ufc("Jonny Parsons", "11")))
    fid.merge_card(fresh, saved, False)
    f = fresh["fights"][0]
    assert (f["odds"], f["p_a"], f["odds_src"]) == ([1.5, 2.6], 0.634, "market")
    assert f["market_for"] == ["Jonny Parsons", "José Souza"] == [f["fighter_a"]["name"], f["fighter_b"]["name"]]
    # when the line was set goes along unchanged: odds.py counts its age from it
    assert f["market_at"] == "2026-12-01T10:00:00Z"


def test_merge_does_not_date_a_line_that_was_saved_without_a_date():
    saved = saved_card(bout(ufc("Jonny Parsons", "11"), ufc("Jose Henrique", "12"), odds=[1.5, 2.6], p_a=0.634,
                            odds_src="market", market_for=["Jonny Parsons", "Jose Henrique"]), promo="UFC")
    fresh = card(bout(ufc("Jonny Parsons", "11"), ufc("Jose Henrique", "12")))
    fid.merge_card(fresh, saved, False)
    assert fresh["fights"][0]["odds_src"] == "market" and "market_at" not in fresh["fights"][0]


def test_merge_keeps_anything_else_that_was_saved_with_the_bout():
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK, note="kept for a later run", source_id="401"))
    fresh = card(bout(PANPAYAK, LAMNAMOONLEK))
    fid.merge_card(fresh, saved, True)
    assert fresh["fights"][0]["note"] == "kept for a later run" and fresh["fights"][0]["source_id"] == "401"


def test_merge_never_makes_a_second_main_event():
    saved = saved_card(bout(PANPAYAK, LAMNAMOONLEK, main_event=True), bout(one("A", "a"), one("B", "b")))
    fresh = card(bout(one("A", "a"), one("B", "b"), main_event=True), bout(PANPAYAK, LAMNAMOONLEK))
    fid.merge_card(fresh, saved, True)
    assert [bool(f.get("main_event")) for f in fresh["fights"]] == [True, False]


def test_what_changed_is_said_in_the_log(capsys):
    saved = saved_card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokharidx", "moses-mokharidx")),
                       bout(PANPAYAK, LAMNAMOONLEK),
                       bout(one("Mirmehti Miriyev", "mirmehti-miriyev"), one("Waldimir Britez", "waldimir-britez")))
    fresh = card(bout(one("Rasul Rahimov", "rasul-rahimov"), one("Moses Mokhari", "moses-mokhari")),
                 bout(LAMNAMOONLEK, PANPAYAK),
                 bout(one("Mirmehti Miriyev", "mirmehti-miriyev"), one("Lutfullo Sohibnazarov", "lutfullo-sohibnazarov")))
    fid.say_what_changed(fid.merge_card(fresh, saved, True), "ONE", EVENT)
    out = capsys.readouterr().out
    assert "::warning title=ONE bout matched on a respelled name::" in out and "Moses Mokharidx" in out
    assert out.count("::warning") == 1                           # only the guess is a warning
    assert '[corners swapped on the page]' in out and '"Panpayak Jitmuangnon v Lamnamoonlek TDed99"' in out
    assert '[name changed on the page]' in out and '"Moses Mokharidx" is now "Moses Mokhari"' in out
    assert '[opponent changed]' in out and "Lutfullo Sohibnazarov" in out


# ── a result the source corrects ────────────────────────────────────────────

CALISKAN, ONODERA = one("Efe Caliskan", "efe-caliskan"), one("Fuga Onodera", "fuga-onodera")


@pytest.mark.parametrize("saved_r,fresh_r,reported", [
    ({"winner": "b", "method": "KO/TKO", "round": 2}, {"winner": "a", "method": "KO/TKO", "round": 2}, True),
    ({"winner": "a", "method": None, "round": 2, "finish": True}, {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True}, True),
    ({"winner": "a", "method": "KO/TKO", "round": 2}, {"winner": "draw", "method": "No Contest", "round": 2}, True),
    ({"winner": "a", "method": "KO/TKO", "round": 2}, {"winner": "a", "method": "KO/TKO", "round": 2}, False),
    ({"winner": "a", "method": "KO/TKO", "round": 2}, None, False),                       # page lost it: saved one kept
    ({"winner": "void", "method": "Cancelled"}, {"winner": "a", "method": "KO/TKO", "round": 1}, False),   # cancelled stays
    (None, {"winner": "a", "method": "KO/TKO", "round": 1}, False),                       # a first result is no correction
])
def test_merge_reports_a_result_the_source_changed(saved_r, fresh_r, reported):
    saved = saved_card(bout(CALISKAN, ONODERA, result=saved_r))
    fresh = card(bout(CALISKAN, ONODERA, result=fresh_r))
    report = fid.merge_card(fresh, saved, ids_follow_spelling=True)
    if reported:
        assert report["corrected"] == [(fresh["fights"][0], saved_r, fresh_r)]
        assert fresh["fights"][0]["result"] == fresh_r
    else:
        assert report["corrected"] == []


def test_a_correction_on_a_bout_listed_the_other_way_round_is_compared_corner_for_corner():
    """The page swapped the corners AND the result says the other fighter:
    mirrored back, it is the same result — nothing was corrected."""
    saved = saved_card(bout(CALISKAN, ONODERA, result={"winner": "a", "method": "KO/TKO", "round": 2}))
    fresh = card(bout(ONODERA, CALISKAN, result={"winner": "b", "method": "KO/TKO", "round": 2}))
    assert fid.merge_card(fresh, saved, ids_follow_spelling=True)["corrected"] == []


def test_the_run_log_names_the_bout_and_both_results(capsys):
    saved = saved_card(bout(CALISKAN, ONODERA, result={"winner": "b", "method": "KO/TKO", "round": 2}))
    fresh = card(bout(CALISKAN, ONODERA, result={"winner": "a", "method": "KO/TKO", "round": 2}))
    fid.say_what_changed(fid.merge_card(fresh, saved, ids_follow_spelling=True), "ONE", EVENT)
    out = capsys.readouterr().out
    assert out.startswith(f"::notice title=ONE result corrected::{EVENT}: Efe Caliskan v Fuga Onodera (")
    assert '"Fuga Onodera won by KO/TKO in round 2", now "Efe Caliskan won by KO/TKO in round 2"' in out


@pytest.mark.parametrize("r,text", [
    ({"winner": "a", "method": "Decision"}, "Efe Caliskan won by Decision"),
    ({"winner": "b", "method": None, "round": 1, "finish": True}, "Fuga Onodera won (finish type unknown) in round 1"),
    ({"winner": "draw", "method": "No Contest", "round": 2}, "No Contest in round 2"),
    ({"winner": "draw"}, "draw"),
])
def test_describe_result(r, text):
    assert fid.describe_result(bout(CALISKAN, ONODERA), r) == text
