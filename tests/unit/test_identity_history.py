"""
Stable fight keys, proved on what really happened.

Every committed version of data/events.json and data/ufc_events.json (162 of
them, September to December 2026) is replayed through the same code the
scrapers now use: the older version is "the saved card", the next one — with
no keys in it, as a page or feed has none — is "the fresh scrape", the two
are merged with fight_identity.merge_card(), new bouts get their first key,
and the result is the saved card for the step after.

Had this code been running since the site's first day, then:
  * every bout the scrapers re-keyed (the list in
    supabase/oneoff/2026-12-02-remap-renamed-bouts.sql, plus the three it
    names from before accounts existed) would have kept one key and one A/B
    order from its first listing to its result;
  * every bout whose opponent was really replaced, or that moved to another
    event, would still have got a new key — its picks belong to another fight;
  * no bout's key would ever have changed while its two fighters stayed.

Needs the repository's whole history, like test_oneoff_remap.py (same pinned
end commit, so new scrapes on main don't change what is asked here).
"""
import contextlib
import copy
import io
from collections import Counter

import pytest

import fight_identity as fid
import history_replay
import sync_db
import test_oneoff_remap as remap

FF176 = "ONE Friday Fights 176 & The Inner Circle 36"
FF179 = "ONE Friday Fights 179 & The Inner Circle 39"
FF183 = "ONE Friday Fights 183 & The Inner Circle 43"

# Renamed before accounts existed (so in no repair file), named in the remap
# file's header. Same shape as remap.PAIRS: (promotion, event, old A, old B,
# new A, new B, flipped). The two FF176 ones were a misread page: the winner's
# result sticker was taken for the other fighter's name.
BEFORE_ACCOUNTS = [
    ("UFC", "UFC Fight Night", "Jonny Parsons", "Jose Henrique", "Jonny Parsons", "José Souza", False),
    ("ONE", FF176, "WINTKO (R1)TKO (R1)", "Ethan Brockett", "Ethan Brockett", "Pedro Duarte", True),
    ("ONE", FF176, "WINTKO (R2)TKO (R2)", "Nihad Taghizade", "Nihad Taghizade", "Yumeto Mizuno", True),
]
# The same two fighters (same profile links), one listing unreadable: the
# remap file leaves it out only because the bout was a No Contest.
SAME_BOUT_MISREAD = [
    ("ONE", remap.FF181, "Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet", "No ContestNC", "No ContestNC", False),
]
SAME_BOUT = remap.PAIRS + BEFORE_ACCOUNTS + SAME_BOUT_MISREAD

# A different fight each time: (promotion, event of the old listing, old A,
# old B, event of the new listing, new A, new B). One fighter stayed and the
# other was replaced, the bout moved to another event, or a "to be announced"
# slot was filled.
DIFFERENT_BOUT = [
    ("ONE", "ONE SAMURAI 4", "Sinsamut Klinmee", "Toki Tamaru", "ONE SAMURAI 4", "Sinsamut Klinmee", "Shozo Isojima"),
    ("ONE", "ONE SAMURAI 4", "Sinsamut Klinmee", "Toki Tamaru", "ONE SAMURAI 4", "Kota Abe", "Toki Tamaru"),
    ("ONE", "ONE SAMURAI 5", "Ryujin Nasukawa", "Elmehdi El Jamari", "ONE SAMURAI 5", "Ryujin Nasukawa", "Raichi Nagai"),
    ("ONE", remap.FF178, "Yodlekpet Or Atchariya", "Kyaw Swar Win", remap.FF178, "Kyaw Swar Win", "Sherzodi Sadullo"),
    ("ONE", remap.FF178, "Superchamp Wutdychonburipraleasing", "Saiyok Kiatpraison",
     remap.FF178, "Superchamp Wutdychonburipraleasing", "Superjeng Sor Rungsak"),
    ("ONE", FF179, "Mirmehti Miriyev", "Waldimir Britez", FF179, "Mirmehti Miriyev", "Lutfullo Sohibnazarov"),
    ("ONE", remap.FF181, "Nuapayak Jitmuangnon", "Petsuphan Lookmuangpet", remap.FF181, "Anusorn Jitmuangnon", "Petsuphan Lookmuangpet"),
    ("ONE", remap.FF181, "Cherry Duangjaiphor", "Ma Zhenzhao", remap.FF181, "Cherry Duangjaiphor", "Kritpet PK Saenchai"),
    ("ONE", remap.FF182, "Jordan Wilson", "Chalamkhao Sitkhunma", remap.FF182, "Chalamkhao Sitkhunma", "Slatan Jitmuangnon"),
    ("ONE", "ONE Fight Night 50", "Selina Flores", "Kana", "ONE Fight Night 50", "Kana", "Yu Yau Pui"),
    ("ONE", FF183, "Prajanchai Pongsuphan PK", "Aliff Sor Dechapan", FF183, "Aliff Sor Dechapan", "Abdallah Ondash"),
    # moved to the next card (remap file header)
    ("ONE", remap.FF181, "Songchainoi Kiatsongrit", "Rifdean Masdor", remap.FF182, "Songchainoi Kiatsongrit", "Rifdean Masdor"),
    ("ONE", remap.FF182, "Sangarthit Looksaikongdin", "Zhao Chongyang", FF183, "Sangarthit Looksaikongdin", "Zhao Chongyang"),
    # UFC (remap file header: "Opponent replaced or bout removed")
    ("UFC", "UFC 334", "Adrian Yañez", "Juan Diaz", "UFC 334", "Juan Diaz", "Alatengheili"),
    ("UFC", "UFC Fight Night", "Israel Adesanya", "Shara Magomedov", "UFC Fight Night", "Israel Adesanya", "Roman Kopylov"),
    ("UFC", "UFC 335", "Damian Pinas", "Baisangur Susurkaev", "UFC 335", "Damian Pinas", "Chris Ewert"),
    ("UFC", "UFC Fight Night", "Austin Bashi", "Lucas Brennan", "UFC Fight Night", "Austin Bashi", "Carlos Calderon"),
    ("UFC", "UFC Fight Night", "Mantas Kondratavičius", "Wes Schultz", "UFC Fight Night", "Mantas Kondratavičius", "Andre Petroski"),
    ("UFC", "UFC Fight Night", "Gabriel Lorenço", "Alvin Hines", "UFC Fight Night", "Gabriel Lorenço", "Thomas Petersen"),
    ("UFC", "UFC 335", "TBA", "Opponent TBA", "UFC 335", "Jacqueline Cavalcanti", "Michelle Montague"),
]


def _athletes(fight, promo):
    """The two fighters of a bout as the data file itself identifies them,
    worked out here without the matcher's help: for ONE the ends of the two
    profile links, for UFC (the old files have no ids) the two names exactly
    as written. None when that isn't two different, real fighters."""
    who = []
    for side in fid.SIDES:
        fighter = fight.get(side) if isinstance(fight.get(side), dict) else {}
        if promo == "ONE":
            link = (fighter.get("profile") or "").rstrip("/")
            who.append(link.split("/")[-1].lower() if "/athletes/" in link + "/" and not link.endswith("/athletes") else "")
        else:
            name = fighter.get("name") if isinstance(fighter.get("name"), str) else ""
            who.append("" if name.strip().lower() in ("", "tba", "opponent tba") else name)
    return frozenset(who) if all(who) and who[0] != who[1] else None


def walk():
    """Replay the history as described at the top. Returns
      listing  (promotion, event name, A, B) exactly as a data file showed a
               bout -> {(key it carried, True if shown with the corners the
               other way round from how the bout is kept)}
      steps    one entry per bout carried from one version to the next:
               (file's promotion, event name, how it was matched, flipped,
               athletes before, athletes after, saved names, shown names)
      missed   bouts with the same two athletes in two consecutive versions
               of one event that were NOT carried over
      counts   totals"""
    listing, steps, missed, counts = {}, [], [], Counter()
    for path, file_promo in history_replay.FILES:
        state = None
        for _when, _promo, data in history_replay.snapshots_from_git(remap.ROOT, files=((path, file_promo),),
                                                                     until=remap.CHECKED_TO):
            if not isinstance(data, dict):
                continue
            counts["versions"] += 1
            fresh = copy.deepcopy([ev for ev in data.get("events") or [] if isinstance(ev, dict)])
            shown, turned = {}, {}
            for ev in fresh:
                ev.pop("source_id", None)
                if fid.event_id(ev):
                    ev["source_id"] = fid.event_id(ev)
                for f in ev.get("fights") or []:
                    f.pop("key", None)                                   # a page or feed carries no keys
                    shown[id(f)] = (fid._name(f.get("fighter_a")), fid._name(f.get("fighter_b")), _athletes(f, file_promo))
            taken = fid.keys_in(state)
            for ev in fresh:
                old = fid.find_event(ev, state) if state else None
                if not old:
                    continue
                counts["cards merged"] += 1
                before = {id(s): _athletes(s, file_promo) for s in old.get("fights") or []}
                report = fid.merge_card(ev, old, ids_follow_spelling=(file_promo == "ONE"))
                paired_saved = {id(s) for _f, s, _how, _flipped in report["pairs"]}
                for f, s, how, flipped in report["pairs"]:
                    turned[id(f)] = flipped
                    counts[f"matched: {how}"] += 1
                    steps.append((file_promo, ev.get("name"), how, flipped, before[id(s)], shown[id(f)][2],
                                  fid.vs(s), shown[id(f)][:2]))
                counts["new bouts on a card we had"] += len(report["new"])
                counts["saved bouts not on the fresh card"] += len(report["unseen"])
                # the check that doesn't trust the matcher: same athletes, not carried over?
                for s in old.get("fights") or []:
                    if id(s) in paired_saved or before[id(s)] is None:
                        continue
                    missed += [(ev.get("name"), fid.vs(s), shown[id(f)][:2]) for f in report["new"]
                               if shown[id(f)][2] == before[id(s)]]
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                counts["first keys given"] += fid.give_first_keys(fresh, file_promo, taken, file_promo=data.get("promotion"))
            counts["keys that had to differ from the formula"] += said.getvalue().count("::warning")
            for ev in fresh:
                promo = ev.get("promotion") or data.get("promotion") or file_promo
                for f in ev.get("fights") or []:
                    if f.get("key"):
                        a, b, _ = shown[id(f)]
                        listing.setdefault((promo, ev.get("name"), a, b), set()).add((f["key"], turned.get(id(f), False)))
            state = fresh
    return listing, steps, missed, counts


@pytest.fixture(scope="module")
def walked():
    remap.need_whole_history()
    return walk()


def one(listing, promo, event, a, b):
    """(key, turned) of a listing — which must have carried one key, one way round, all its life."""
    assert (promo, event, a, b) in listing, f"the history has no {promo} {event}: {a} v {b}"
    seen = listing[(promo, event, a, b)]
    assert len(seen) == 1, f"{a} v {b} carried more than one key or order: {seen}"
    return next(iter(seen))


@pytest.mark.parametrize("promo,event,old_a,old_b,new_a,new_b,flipped", SAME_BOUT)
def test_a_renamed_or_flipped_bout_keeps_its_key_and_its_sides(walked, promo, event, old_a, old_b, new_a, new_b, flipped):
    listing = walked[0]
    old_key, old_turned = one(listing, promo, event, old_a, old_b)
    new_key, new_turned = one(listing, promo, event, new_a, new_b)
    assert new_key == old_key
    # the bout is kept one way round throughout: a listing that shows it the
    # other way is turned back, so "a" is the same fighter in both
    assert (old_turned != new_turned) == flipped


def test_every_old_key_in_the_remap_file_would_have_been_the_surviving_key(walked):
    """The repair file moves picks from 11 old keys to 9 surviving ones. In
    the replay each of those bouts has ONE key all along — the key of its
    first listing — so there is nothing to move."""
    listing = walked[0]
    by_survivor = {}
    for promo, event, old_a, old_b, new_a, new_b, _flipped in remap.PAIRS:
        key, _ = one(listing, promo, event, old_a, old_b)
        by_survivor.setdefault((promo, event, new_a, new_b), set()).add(key)
        assert one(listing, promo, event, new_a, new_b)[0] == key
    assert len(remap.PAIRS) == 11 and len(by_survivor) == 9
    assert all(len(keys) == 1 for keys in by_survivor.values())
    # Panpayak v Lamnamoonlek (three spellings, then flipped): the key of the first listing
    first = sync_db.fight_key("ONE", remap.FF181, "Panpayak Jitmuangnon", "Lamnamoonlek Torfunfarm")
    assert first == "fgw2tid"
    assert by_survivor[("ONE", remap.FF181, "Lamnamoonlek TDed99", "Panpayak Jitmuangnon")] == {first}


@pytest.mark.parametrize("promo,old_event,old_a,old_b,new_event,new_a,new_b", DIFFERENT_BOUT)
def test_a_replaced_opponent_or_a_moved_bout_gets_a_new_key(walked, promo, old_event, old_a, old_b, new_event, new_a, new_b):
    listing = walked[0]
    assert one(listing, promo, old_event, old_a, old_b)[0] != one(listing, promo, new_event, new_a, new_b)[0]


def test_no_listing_ever_carried_two_keys_and_no_key_was_ever_two_bouts_at_once(walked):
    listing = walked[0]
    assert all(len(seen) == 1 for seen in listing.values())
    assert walked[3]["keys that had to differ from the formula"] == 0


def test_no_bout_lost_its_key_while_both_its_fighters_stayed(walked):
    """Checked without the matcher: two consecutive versions of one event
    that both hold a bout between the same two athletes (same two profile
    links for ONE, same two names for UFC) must hold it under one key."""
    _listing, steps, missed, _counts = walked
    assert missed == []
    same_athletes = [s for s in steps if s[4] is not None and s[4] == s[5]]
    assert len(same_athletes) == 7612               # carried over with both athletes unchanged


def test_a_key_only_ever_stayed_with_the_same_fighters(walked):
    """The other direction: whenever a key was carried over, the two athletes
    were the same — except where the page itself was wrong or a fighter's id
    was corrected, each of which is named here."""
    steps = walked[1]
    changed = Counter((promo, event, saved, shown) for promo, event, _how, _flipped, before, after, saved, shown in steps
                      if before is not None and after is not None and before != after)
    assert set(changed) == {
        # the profile link was corrected together with the name
        ("ONE", remap.FF177, "Marats Jankovskis v Retsu Sashida", ("Marat Jankovskij", "Retsu Sashida")),
        ("ONE", remap.FF182, "Rasul Rahimov v Moses Mokharidx", ("Rasul Rahimov", "Moses Mokhari")),
        # ESPN rewrote the name (the old UFC files have no athlete numbers)
        ("UFC", "UFC Fight Night", "Jonny Parsons v Jose Henrique", ("Jonny Parsons", "José Souza")),
    }
    assert {k: n for k, n in changed.items() if n != 1} == {}


def test_the_only_matches_made_on_a_respelled_name_are_the_three_known_ones(walked):
    respelled = [(promo, saved, shown) for promo, _event, how, _flipped, _b, _a, saved, shown in walked[1] if how == "respelled"]
    assert sorted(respelled) == [
        ("ONE", "Marats Jankovskis v Retsu Sashida", ("Marat Jankovskij", "Retsu Sashida")),
        ("ONE", "Rasul Rahimov v Moses Mokharidx", ("Rasul Rahimov", "Moses Mokhari")),
        ("UFC", "Jonny Parsons v Jose Henrique", ("Jonny Parsons", "José Souza")),
    ]


def test_the_numbers(walked):
    """The whole replay in figures. They only change if the matcher's
    behaviour changes — then look at what changed before updating them."""
    listing, steps, _missed, counts = walked
    assert dict(counts) == {
        "versions": 162,                              # 88 of events.json + 74 of ufc_events.json
        "cards merged": 754,                          # an event found again in the next version
        "matched: same": 7627,                        # both fighters the same (ids or names)
        "matched: respelled": 3,
        "matched: tba": 9,                            # UFC 335's "TBA v Opponent TBA", a week long
        "new bouts on a card we had": 200,
        "saved bouts not on the fresh card": 62,
        "first keys given": 418,                      # 397 bouts; 21 left the file and came back (same key again)
        "keys that had to differ from the formula": 0,
    }
    assert len(steps) == 7627 + 3 + 9
    # bouts some version showed with the corners the other way round from their first listing
    flipped = {(promo, saved) for promo, _event, _how, was_flipped, _b, _a, saved, _shown in steps if was_flipped}
    assert flipped == {("ONE", "Ethan Brockett v Pedro Duarte"), ("ONE", "Nihad Taghizade v Yumeto Mizuno"),
                       ("ONE", "Panpayak Jitmuangnon v Lamnamoonlek TDed99"),
                       ("UFC", "Asu Almabayev v Kyoji Horiguchi"), ("UFC", "Juan Diaz v Alatengheili"),
                       ("UFC", "Sergei Pavlovich v Alex Pereira")}
    # 397 bouts were shown under 412 different names/orders. The old scheme
    # made a key for each of the 412; the 15 extra ones are the 11 old keys of
    # the remap file, the 3 from before accounts, and the misread No Contest.
    keys = {key for seen in listing.values() for key, _turned in seen}
    assert (len(listing), len(keys)) == (412, 397)
    assert len({sync_db.fight_key(*shown) for shown in listing}) == 412
    several = {key for key in keys if sum(1 for seen in listing.values() if (key, True) in seen or (key, False) in seen) > 1}
    assert len(several) == 13 and len(listing) - len(keys) == 15 == len(remap.PAIRS) + len(BEFORE_ACCOUNTS) + len(SAME_BOUT_MISREAD)
