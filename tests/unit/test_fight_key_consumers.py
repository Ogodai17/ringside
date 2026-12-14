"""
Everything that needs a fight's key reads the one saved with the fight.

A fight's key is given once (scraper/fight_identity.py) and saved in the data
file. If any reader worked the key out again from the names, the first
corrected spelling would send that reader to a different key than everybody
else — picks that never settle, results nobody can see. So each reader is
handed a fight whose saved key is NOT what the old formula gives for its
names, and must come back with the saved one:

  the database sync      scraper/sync_db.py rows_from_data()
  the site               mapFight() in templates/index.html (run in Node)
  guests' saved picks    resolveResults() in templates/index.html (run in Node)
  the Discord feed       scraper/discord_feed.py (fan verdicts are looked up by key)
  the history report     tests/history_replay.py

scraper/build_pages.py, generate_previews.py, odds.py and market_odds.py
never use a fight key (previews are addressed by the names in their URL), so
there is nothing to check in them beyond the last test here.
"""
import json
import re

import pytest

import discord_feed
import guest_side as guest
import history_replay
import sync_db
from guest_side import START_BALANCE, STAKE, pick
from saved import ROOT

EVENT = "ONE Friday Fights 183 & The Inner Circle 43"
SAVED = "fkept99"          # stands for a key given under an earlier spelling of a name
A, B = "Panpayak Jitmuangnon", "Lamnamoonlek TDed99"


def fight(key=SAVED, result=None, **extra):
    f = {"id": 1, "label": "Flyweight Kickboxing", "discipline": "kb", "fighter_a": {"name": A}, "fighter_b": {"name": B},
         "odds": [1.6, 2.3], "result": result, **extra}
    if key:
        f["key"] = key
    return f


def event(*fights, promotion=None, name=EVENT, **extra):
    ev = {"name": name, "date": "2026-12-18", "status": "upcoming", "fights": list(fights), **extra}
    if promotion:
        ev["promotion"] = promotion
    return ev


FORMULA = sync_db.fight_key("ONE", EVENT, A, B)


def test_the_saved_key_used_here_is_not_what_the_formula_gives():
    assert FORMULA != SAVED and FORMULA.startswith("f")


# ── database sync ───────────────────────────────────────────────────────────

@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(sync_db, "ROOT", tmp_path)

    def write(name, events, **top):
        (tmp_path / "data" / name).write_text(json.dumps({"events": events, **top}, ensure_ascii=False), encoding="utf-8")
    return write


def test_sync_sends_the_saved_key(data_dir):
    data_dir("events.json", [event(fight(), fight(key=None))])
    data_dir("ufc_events.json", [event(fight(key="fufc001"), promotion="UFC", name="UFC Fight Night")], promotion="UFC")
    rows = sync_db.rows_from_data(seen_at="2026-12-14T10:00:00Z")
    assert [r["fight_key"] for r in rows] == [SAVED, FORMULA, "fufc001"]
    assert [(r["fighter_a"], r["fighter_b"]) for r in rows] == [(A, B)] * 3     # the names are only for show


def test_sync_sends_the_saved_key_whatever_the_event_or_the_fighters_are_called_now(data_dir):
    renamed = fight()
    renamed["fighter_b"]["name"] = "Lamnamoonlek Somethingelse"
    data_dir("events.json", [event(renamed, name="A new name for the event")])
    assert [r["fight_key"] for r in sync_db.rows_from_data()] == [SAVED]


# ── the site ────────────────────────────────────────────────────────────────

def test_the_site_uses_the_saved_key():
    ev = event(fight(), fight(key=None), fight(key=""), promotion="ONE")
    assert [f["id"] for f in guest.site_view([ev])["fights"][0]] == [SAVED, FORMULA, FORMULA]


def test_the_site_and_the_sync_agree_on_every_fight_in_the_data_files(data_dir, monkeypatch):
    """The real data files as they are today (written before keys were
    saved, or after — both must agree)."""
    monkeypatch.setattr(sync_db, "ROOT", ROOT)
    rows = {(r["promotion"], r["event_name"], r["fighter_a"], r["fighter_b"]): r["fight_key"] for r in sync_db.rows_from_data()}
    events = []
    for name, promo in (("events.json", "ONE"), ("ufc_events.json", "UFC")):
        for ev in json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))["events"]:
            events.append({**ev, "promotion": ev.get("promotion") or promo})
    site = guest.site_view(events)["fights"]
    checked = 0
    for ev, fights in zip(events, site):
        for f, mapped in zip(ev["fights"], fights):
            want = rows.get((ev["promotion"], ev["name"], f["fighter_a"]["name"], f["fighter_b"]["name"]))
            if want:
                assert mapped["id"] == want
                checked += 1
    assert checked == len(rows) > 0


def test_a_guest_pick_saved_under_the_key_is_settled_after_the_names_changed():
    """The pick is found by the fight's saved key although neither the
    event nor the fighter is called what it was when the pick was made."""
    f = fight(result={"winner": "b", "method": "Decision", "round": 3})
    f["fighter_b"] = {"name": "Lamnamoonlek TDed99 (corrected)", "was": [B]}
    ev = event(f, promotion="ONE", name="Renamed event")
    picks = [{**pick("winner", B, odds=2.3), "fightId": SAVED}]          # as the browser stored it
    settled = guest.settle(ev, f, picks)
    assert [b["result"] for b in settled["bets"]] == ["won"]
    assert settled["balance"] == START_BALANCE - STAKE + int(STAKE * 2.3)


# ── Discord feed ────────────────────────────────────────────────────────────

def test_discord_feed_looks_fan_verdicts_up_by_the_saved_key():
    decision = {"winner": "a", "method": "Decision", "round": 3}
    ev = event(fight(result=decision), fight(key=None, result=decision), promotion="ONE", status="completed")
    assert discord_feed.decision_keys([ev]) == [SAVED, FORMULA]
    robbery = {"a": 3, "b": 12}                       # fans scored it for the loser
    said = discord_feed.results_embed([ev], {SAVED: robbery}, "https://pickafight.now/")["description"]
    assert said.count("robbery") == 1                 # found for the first bout, under its saved key


# ── history report ──────────────────────────────────────────────────────────

def test_history_report_follows_a_fight_by_its_saved_key():
    """A respelled fighter under one key is one fight: nothing 'vanished'."""
    respelled = fight(result={"winner": "a", "method": "Decision", "round": 3})
    respelled["fighter_b"]["name"] = "Lamnamoonlek TDet99"
    rows = history_replay.replay([
        ("t1", "ONE", {"events": [event(fight(key=None))]}),         # a file from before keys: the formula's key
        ("t2", "ONE", {"events": [event(fight(key=FORMULA))]}),      # the same fight once its key is saved
        ("t3", "ONE", {"events": [event({**respelled, "key": FORMULA})]}),
        ("t4", "ONE", {"events": []}),
    ])
    assert rows == []
    gone = history_replay.replay([("t1", "ONE", {"events": [event(fight())]}), ("t2", "ONE", {"events": []})])
    assert [r["fight_key"] for r in gone] == [SAVED]


# ── and nobody else works a key out ─────────────────────────────────────────

def calls(text, name):
    return len(re.findall(rf"(?<![\w.]){name}\(", text))


def test_the_formula_is_called_from_one_place_only():
    """A new script that needs a fight's key must use
    fight_identity.key_of() (or the "key" field), never the formula."""
    for path in sorted((ROOT / "scraper").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name != "fight_identity.py":
            assert calls(text, "fight_key") == 0 and "js_hash(" not in text, f"{path.name} works a fight key out itself"
    page = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert calls(page, "fightKey") == 2                 # its definition, and mapFight's fallback for a fight with no key
    assert "f.key : fightKey(ev,f)" in page
