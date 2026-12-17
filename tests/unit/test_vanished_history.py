"""
Bouts that disappear, proved on what really happened.

Every committed version of data/events.json and data/ufc_events.json is
replayed, oldest first, as if it were what the scraper read at the time of
that commit — the same replay as test_identity_history.py, now with the new
bookkeeping for saved bouts a card stops showing (scraper/off_card.py): kept,
marked, counted, and declared cancelled only by the rules there. A card that
is in no version for a while is kept as saved, as the scrapers now keep it.

Had this code been running since the site's first day, it would have
declared 47 bouts cancelled. Each of them is checked against the real
history: its key must be one that really did vanish without ever getting a
result (the "vanished" lines of `python tests/history_replay.py`), and no
later version may show the same two fighters on the same card with a result.
A bout the code would have refunded although it was fought would show up
here.

Needs the repository's whole history (same pinned end commit as
test_identity_history.py, so new scrapes on main don't change what is asked).
"""
import contextlib
import copy
import io
import json
from collections import Counter
from datetime import date, datetime, timezone

import pytest

import fight_identity as fid
import history_replay
import off_card
import scrape
import scrape_ufc
import test_oneoff_remap as remap
from test_identity_history import _athletes

REAL_RESULT = ("a", "b", "draw")


def _phase(promo, ev, now):
    """Where the card was in its life at the time of the commit, worked out
    the way each scraper does."""
    if promo == "UFC" and ev.get("start"):
        return scrape_ufc.card_phase(ev.get("start"), now)
    return scrape.card_phase(ev.get("date") if isinstance(ev.get("date"), str) else "", now.date())


def walk():
    """Replay the history. Returns
      cancelled  one entry per bout declared cancelled: {"when", "promo",
                 "event", "event_id", "phase", "bout", "key", "athletes"}
      back       bouts that were off the card and came back before that
      relisted   log lines about cancelled bouts that came back afterwards
      doubted    (when, promo, event, bouts gone, bouts found) for every read
                 that was not believed
      sizes      per file: most events and bouts in one real version, and in
                 one version as the replay keeps it"""
    cancelled, back, relisted, doubted, sizes = [], [], [], [], {}
    for path, promo in history_replay.FILES:
        state, size = [], Counter()
        for when, _promo, data in history_replay.snapshots_from_git(remap.ROOT, files=((path, promo),), until=remap.CHECKED_TO):
            if not isinstance(data, dict):
                continue
            now = datetime.fromisoformat(when).astimezone(timezone.utc)
            fresh = copy.deepcopy([ev for ev in data.get("events") or [] if isinstance(ev, dict)])
            size["real events"] = max(size["real events"], len(fresh))
            size["real bouts"] = max(size["real bouts"], sum(len(ev.get("fights") or []) for ev in fresh))
            size["real bytes"] = max(size["real bytes"], len(json.dumps(data, indent=2, ensure_ascii=False).encode()))
            for ev in fresh:
                ev.pop("source_id", None)
                if fid.event_id(ev):
                    ev["source_id"] = fid.event_id(ev)
                for f in ev.get("fights") or []:
                    f.pop("key", None)                               # a page or feed carries no keys
            taken = fid.keys_in(state)
            read = set()
            for ev in fresh:
                old = fid.find_event(ev, state)
                if not old:
                    continue
                read.add(id(old))
                fights = [f for f in ev.get("fights") or [] if isinstance(f, dict)]
                total, with_result = len(fights), sum(1 for f in fights if f.get("result"))
                phase = _phase(promo, ev, now)
                said = io.StringIO()
                with contextlib.redirect_stdout(said):
                    report = fid.merge_card(ev, old, ids_follow_spelling=(promo == "ONE"))
                    off_card.keep_on_card(ev, report["unseen"])
                    did = off_card.after_reading(ev, report, now, phase, promo, total, with_result, promo == "ONE")
                cancelled += [{"when": when, "promo": promo, "event": ev.get("name"), "event_id": fid.event_id(ev),
                               "phase": phase, "bout": fid.vs(s), "key": s.get("key"), "athletes": _athletes(s, promo)}
                              for s in did["cancelled"]]
                back += [(when, promo, ev.get("name"), fid.vs(f)) for f in did["back"]]
                relisted += [line.strip() for line in said.getvalue().splitlines() if "back after being cancelled" in line]
                if "read not trusted" in said.getvalue():
                    doubted.append((when[:10], promo, ev.get("name"), len([s for s in report["unseen"] if not s.get("result")]),
                                    len(report["pairs"])))
            # A card that is in no version for a while (the old scrapers
            # dropped cards the new ones keep) stays as saved for 14 days —
            # after its day, or after it was last seen if it has no day.
            for old in state:
                if id(old) in read:
                    old.pop("_last_seen", None)
                    continue
                old.setdefault("_last_seen", when)
                try:
                    past = (now.date() - date.fromisoformat(old.get("date") or "")).days > off_card.KEEP_DAYS
                except (TypeError, ValueError):
                    past = (now - datetime.fromisoformat(old["_last_seen"]).astimezone(timezone.utc)).days > off_card.KEEP_DAYS
                if not past:
                    fresh.append(old)
            with contextlib.redirect_stdout(io.StringIO()):
                fid.give_first_keys(fresh, promo, taken, file_promo=data.get("promotion"))
            size["kept events"] = max(size["kept events"], len(fresh))
            size["kept bouts"] = max(size["kept bouts"], sum(len(ev.get("fights") or []) for ev in fresh))
            kept = [{k: v for k, v in ev.items() if k != "_last_seen"} for ev in fresh]
            size["kept bytes"] = max(size["kept bytes"], len(json.dumps({**data, "events": kept}, indent=2, ensure_ascii=False).encode()))
            state = fresh
        sizes[promo] = dict(size)
    return cancelled, back, relisted, doubted, sizes


@pytest.fixture(scope="module")
def walked():
    remap.need_whole_history()
    return walk()


@pytest.fixture(scope="module")
def real():
    """What really happened: every key of the real history that vanished
    without a result, and every result a pair of fighters ever had on a card."""
    remap.need_whole_history()
    snapshots = list(history_replay.snapshots_from_git(remap.ROOT, until=remap.CHECKED_TO))
    vanished = {r["fight_key"] for r in history_replay.replay(snapshots) if r["state"] == "vanished"}
    listings = {}       # (file's promotion, event id, athletes) -> {(key the real file used, result winner or None)}
    for _when, file_promo, data in snapshots:
        if not isinstance(data, dict):
            continue
        for ev in data.get("events") or []:
            if not isinstance(ev, dict):
                continue
            promo = ev.get("promotion") or data.get("promotion") or file_promo
            for f in ev.get("fights") or []:
                a, b = fid._name(f.get("fighter_a")), fid._name(f.get("fighter_b"))
                key = f.get("key") or fid.fight_key(promo, ev.get("name") or "Event", a, b)
                winner = f["result"].get("winner") if isinstance(f.get("result"), dict) else None
                listings.setdefault((file_promo, fid.event_id(ev), _athletes(f, file_promo)), set()).add((key, winner))
    return vanished, listings


def test_every_bout_the_replay_declares_cancelled_really_vanished_without_a_result(walked, real):
    """The check the brief asks for: none of them is a bout that later got a
    real result under the same identity (the same two fighters on the same
    card), and each one's key is among the keys that really vanished."""
    cancelled = walked[0]
    vanished, listings = real
    assert len(cancelled) == 47
    assert len(vanished) == 170
    unnamed = 0
    for c in cancelled:
        if c["athletes"] is None:
            # a misread listing from the site's first weeks ("All Athletes v …",
            # a result sticker taken for a name) or "TBA v Opponent TBA":
            # nobody the history could follow, and nothing to settle
            unnamed += 1
            continue
        seen = listings[(c["promo"], c["event_id"], c["athletes"])]
        assert not [w for _key, w in seen if w in REAL_RESULT], f"{c['bout']} ({c['event']}) was fought: {seen}"
        assert {key for key, _w in seen} <= vanished, f"{c['bout']}: {seen}"
        assert c["key"] in vanished, c
    assert unnamed == 3


def test_which_bouts_and_by_which_rule(walked):
    """47 in all. 16 of the ONE ones are not bouts anybody could have seen
    fought: pairings the old page reader made up in October (ONE Fight Night
    49 on the 26th, the results page of ONE Friday Fights 176 on the 30th),
    replaced by the real card a day or two later. The other 31 are bouts
    that were announced and pulled."""
    cancelled = walked[0]
    made_up = [c for c in cancelled if c["event"].startswith(("ONE Fight Night 49", "ONE Friday Fights 176"))]
    assert len(made_up) == 16
    by_rule = Counter((c["promo"], c["phase"]) for c in cancelled)
    assert by_rule == {
        ("ONE", "before"): 15,      # off the card on two reads at least 20 hours apart, before the card
        ("ONE", "over"): 19,        # pulled in fight week: not on the results page the day after
        ("UFC", "before"): 12,
        ("UFC", "over"): 1,         # Adesanya v Magomedov, replaced the day before
    }
    assert len({c["key"] for c in cancelled}) == 47                  # no bout twice
    named = {(c["promo"], c["event"].split(" & ")[0], c["bout"], c["phase"]) for c in cancelled}
    for case in [
        # single bouts pulled days ahead
        ("ONE", "ONE SAMURAI 5", "Ryujin Nasukawa v Elmehdi El Jamari", "before"),
        ("ONE", "ONE Fight Night 50", "Selina Flores v Kana", "before"),
        ("UFC", "UFC 334", "Nazim Sadykhov v Jefferson Nascimento", "before"),
        ("UFC", "UFC 335", "Joe Pyfer v Bo Nickal", "before"),
        # moved to the next card: cancelled on the old one (and a new bout on the new one)
        ("ONE", "ONE Friday Fights 181", "Songchainoi Kiatsongrit v Rifdean Masdor", "before"),
        ("ONE", "ONE Friday Fights 182", "Sangarthit Looksaikongdin v Zhao Chongyang", "before"),
        # pulled on fight week: left to the results
        ("ONE", "ONE Friday Fights 182", "Jordan Wilson v Chalamkhao Sitkhunma", "over"),
        ("ONE", "ONE Friday Fights 180", "Nuatoranee Jitmuangnon v Yodchanachai Tor Pitakchai", "over"),
        ("UFC", "UFC Fight Night", "Israel Adesanya v Shara Magomedov", "over"),
        # four at once, the day before ONE Friday Fights 181 — believed, and right
        ("ONE", "ONE Friday Fights 181", "Nongbeer Sor Sakkasem v Turar Duisekhan", "over"),
        ("ONE", "ONE Friday Fights 181", "Nuapayak Jitmuangnon v Petsuphan Lookmuangpet", "over"),
        ("ONE", "ONE Friday Fights 181", "Gabriel Pereira v Yuya Shibata", "over"),
        ("ONE", "ONE Friday Fights 181", "Cherry Duangjaiphor v Ma Zhenzhao", "over"),
    ]:
        assert case in named, case


def test_a_moved_bout_is_cancelled_on_the_old_card_and_fought_on_the_new_one(walked, real):
    """Songchainoi v Rifdean Masdor (FF181 -> FF182) and Sangarthit v Zhao
    Chongyang (FF182 -> FF183): the replay cancels the bout on the card it
    left. On the card it moved to it is another bout — the first one was
    fought there, and the result has nothing to do with the cancelled key."""
    cancelled = {(c["event_id"], c["bout"]): c for c in walked[0]}
    _vanished, listings = real
    gone = cancelled[("one-friday-fights-181", "Songchainoi Kiatsongrit v Rifdean Masdor")]
    there = listings[("ONE", "one-friday-fights-182", gone["athletes"])]
    assert {w for _key, w in there} & set(REAL_RESULT) and gone["key"] not in {key for key, _w in there}
    gone = cancelled[("one-friday-fights-182", "Sangarthit Looksaikongdin v Zhao Chongyang")]
    there = listings[("ONE", "one-friday-fights-183", gone["athletes"])]
    assert there and gone["key"] not in {key for key, _w in there}


def test_no_bout_was_ever_off_a_card_and_back_and_none_came_back_after_being_cancelled(walked):
    """The history has no bout that left a card that stayed in the file and
    returned to it: the cases the waiting is there for (a page that was read
    wrongly once) are made in test_vanished_one.py and test_vanished_ufc.py."""
    _cancelled, back, relisted, _doubted, _sizes = walked
    assert back == [] and relisted == []


def test_the_reads_that_were_not_believed_are_the_misreads_of_the_first_weeks(walked):
    """Seven reads, all from before the page reader was rebuilt: cards whose
    every pairing changed from one day to the next. Nothing since."""
    doubted = walked[3]
    assert [(when, promo, event.split(" & ")[0], gone, found) for when, promo, event, gone, found in doubted] == [
        ("2026-09-21", "ONE", "ONE Friday Fights 172", 1, 0),
        ("2026-09-28", "ONE", "ONE Friday Fights 173", 1, 0),
        ("2026-10-01", "ONE", "ONE Fight Night 48", 7, 2),
        ("2026-10-05", "ONE", "ONE Friday Fights 174", 2, 0),
        ("2026-10-12", "ONE", "ONE Friday Fights 175", 3, 0),
        ("2026-10-26", "ONE", "ONE Friday Fights 177", 1, 0),
        ("2026-10-26", "ONE", "ONE Fight Night 49", 8, 0),
    ]


def test_keeping_cards_and_bouts_does_not_blow_the_files_up(walked):
    """The most a data file ever held, as it really was and as it would have
    been with every card kept 14 days and every pulled bout kept on its card."""
    sizes = walked[4]
    assert sizes == SIZES
    for promo in ("ONE", "UFC"):
        assert sizes[promo]["kept bytes"] < 2 * sizes[promo]["real bytes"]


# 7 events at most in either file, where the real files held 7 (ONE) and 6
# (UFC); a fifth more bouts and bytes at the worst moment.
SIZES = {
    "ONE": {"real events": 7, "real bouts": 70, "real bytes": 66872, "kept events": 7, "kept bouts": 93, "kept bytes": 80063},
    "UFC": {"real events": 6, "real bouts": 76, "real bytes": 55481, "kept events": 7, "kept bouts": 86, "kept bytes": 68588},
}
