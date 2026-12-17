#!/usr/bin/env python3
"""
Which fight is which.

Every pick is stored against a fight's KEY, a short code like "fqc937o".
The key used to be worked out again on every run from the event's name and
the two fighters' names as the page showed them that day — so each time
onefc.com corrected a spelling, or ESPN listed the two corners the other way
round, the fight got a new key and every pick on the old one was stranded.

Now a fight gets its key ONCE, the first time it is seen, and the key is
saved with the fight in the data file ("key"). From then on the key is read
from the file, never worked out again. This file is the one place that

  * works out a brand-new fight's first key (the same formula as before, so
    everything that already exists keeps its key),
  * decides whether a bout on a freshly read card is a bout we already have
    (by who is fighting — the fighters' ids at the source — not by how the
    names are spelled or which corner is listed first), and
  * carries what we already knew about a bout (its key, which corner is "A",
    its result, a sportsbook line) over to the freshly read card.

Words used below
  fresh   the card as it was read from onefc.com / ESPN in this run
  saved   the card as it stands in data/events.json / data/ufc_events.json
          from the previous run
  source id   what the source itself calls a thing: for an event the last
          part of its onefc.com address ("one-friday-fights-181") or ESPN's
          event number; for a fighter the last part of the onefc.com profile
          address or ESPN's athlete number; for a UFC bout ESPN's bout number

No network in here, and nothing here reads the clock.
"""

import difflib
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

SIDES = ("fighter_a", "fighter_b")


# ── the key formula (unchanged since the site went live) ────────────────────

def js_hash(s: str) -> int:
    """Port of the site's hashName(): Java-style 31x hash over UTF-16 code units, int32 wrap."""
    h = 0
    data = s.encode("utf-16-le")
    for i in range(0, len(data), 2):
        c = data[i] | (data[i + 1] << 8)
        h = ((h << 5) - h + c) & 0xFFFFFFFF
    if h >= 0x80000000:
        h -= 0x100000000
    return abs(h)


def base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if n == 0:
        return "0"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out


def fight_key(promotion: str, event_name: str, a: str, b: str, again: int = 1) -> str:
    """A fight's FIRST key: 'f' + the hash of "promotion|event name|fighter A|fighter B".

    Only for a fight that has no key yet. Anything that wants the key of a
    fight in the data files must use key_of() instead.

    again: 2, 3, … when the plain key is already taken by a different fight
    (see give_first_keys) — the same text with "|2", "|3", … on the end."""
    text = f"{promotion}|{event_name}|{a}|{b}"
    if again > 1:
        text += f"|{again}"
    return "f" + base36(js_hash(text))


def _name(fighter) -> str:
    name = fighter.get("name") if isinstance(fighter, dict) else None
    return name if isinstance(name, str) else ""


def key_of(promotion: str, event_name: str, fight: dict) -> str:
    """The key of a fight from a data file: the saved one. Only a fight from
    a file written before keys were saved has none, and gets what the old
    formula gives for the names in the file."""
    return fight.get("key") or fight_key(promotion, event_name, _name(fight.get("fighter_a")),
                                         _name(fight.get("fighter_b")))


# ── source ids ──────────────────────────────────────────────────────────────

def one_event_id(url: str) -> str:
    """'one-friday-fights-181' from https://www.onefc.com/events/one-friday-fights-181/"""
    m = re.search(r"/events/([^/?#]+)", url or "")
    return m.group(1).lower() if m else ""


def espn_event_id(url: str) -> str:
    """'600061401' from https://www.espn.com/mma/fightcenter/_/id/600061401/league/ufc
    (ESPN writes this address with and without the "/league/ufc" ending)."""
    m = re.search(r"/id/(\d+)", url or "")
    return m.group(1) if m else ""


def event_id(ev: dict) -> str:
    """An event's source id: the saved one, or — for a file written before
    ids were saved — read from the event's saved address."""
    if ev.get("source_id"):
        return str(ev["source_id"])
    url = ev.get("url") if isinstance(ev.get("url"), str) else ""
    return one_event_id(url) if "/events/" in url else espn_event_id(url)


def fighter_id(fighter: dict) -> str:
    """A fighter's source id: ESPN's athlete number when the file has it
    ("source_id"), else the last part of the onefc.com profile address
    (https://www.onefc.com/athletes/panpayak/ -> "panpayak"). "" when there
    is neither — then only the name can say who it is."""
    if not isinstance(fighter, dict):
        return ""
    if fighter.get("source_id"):
        return str(fighter["source_id"]).lower()
    profile = fighter.get("profile") if isinstance(fighter.get("profile"), str) else ""
    m = re.search(r"/athletes/([^/?#]+)", profile)
    return m.group(1).lower() if m else ""


# ── names ───────────────────────────────────────────────────────────────────

def norm_name(name: str) -> str:
    """A name without accents, capitals or punctuation: 'José  Souza' -> 'jose souza'.
    An apostrophe of any kind joins what it stands between (O'Malley, O’Malley -> omalley)."""
    plain = re.sub(r"['’‘`´]", "", name or "")
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", plain)
    return " ".join(words) if words else re.sub(r"\s+", " ", (name or "").strip().casefold())


# What the feeds write where a fighter hasn't been announced. Such a "name"
# says nothing about who will fight, so it never makes two bouts the same.
_PLACEHOLDERS = {"", "tba", "tbd", "opponent tba", "opponent tbd", "to be announced", "to be determined"}


def is_placeholder(name: str) -> bool:
    return norm_name(name) in _PLACEHOLDERS


RESPELLED_WORD = 0.8    # how alike two words must be to pass for one word spelled two ways
RESPELLED_MIN = 8       # letters a name needs before one changed letter can pass for a respelling


def names_close(a: str, b: str) -> bool:
    """True when b reads like a (already normalised) written a little
    differently: the same number of words, and each word nearly the same —
    'marats jankovskis' / 'marat jankovskij', 'moses mokharidx' / 'moses
    mokhari'. Deliberately word by word: many Thai fighters carry their gym's
    name ('Nuapayak Jitmuangnon', 'Anusorn Jitmuangnon'), so two different
    people can share most of the letters of their full names. And never for
    a short name: 'Ranma' and 'Kanma', one letter apart, are as likely two
    people as one."""
    wa, wb = a.split(), b.split()
    if not wa or not wb or a == b or min(len("".join(wa)), len("".join(wb))) < RESPELLED_MIN:
        return False
    alike = lambda x, y: difflib.SequenceMatcher(None, x, y).ratio()
    if len(wa) == len(wb):
        return all(alike(x, y) >= RESPELLED_WORD for x, y in zip(wa, wb))
    return alike("".join(wa), "".join(wb)) >= 0.9      # 'sit khuntab' / 'sitkhuntab'


# ── is this bout one we already have? ───────────────────────────────────────

class _Corner:
    """What is known about one fighter of one bout."""

    def __init__(self, fighter):
        fighter = fighter if isinstance(fighter, dict) else {}
        raw = _name(fighter)
        self.tba = is_placeholder(raw)
        self.name = norm_name(raw)
        self.id = "" if self.tba else fighter_id(fighter)
        self.record = str(fighter.get("record") or "").strip()
        self.country = str(fighter.get("country") or "").strip().lower()


class _Bout:
    def __init__(self, fight):
        self.fight = fight
        self.a, self.b = _Corner(fight.get("fighter_a")), _Corner(fight.get("fighter_b"))
        self.id = str(fight.get("source_id") or "")
        self.tba = self.a.tba or self.b.tba


def _same_person(x: _Corner, y: _Corner) -> bool:
    """Sure: the same id at the source, or the very same name."""
    if x.tba or y.tba:
        return False
    if x.id and y.id and x.id == y.id:
        return True
    return bool(x.name) and x.name == y.name


def _maybe_respelled(now: _Corner, was: _Corner, ids_follow_spelling: bool) -> bool:
    """Not sure, but plausible: the same person under a corrected name.
    `now` is the fighter as freshly read, `was` the saved one.

    ids_follow_spelling: True for ONE, where a fighter's id is the last part
    of the profile address and is corrected together with the name
    (moses-mokharidx -> moses-mokhari). False for ESPN, whose athlete numbers
    never change: two different numbers are two different people."""
    if now.tba or was.tba or not now.name or not was.name:
        return False
    if now.id and was.id and now.id != was.id and not ids_follow_spelling:
        return False
    if now.country and was.country and now.country != was.country:
        return False
    if names_close(now.name, was.name):
        return True
    # A UFC file saved before ids were kept has only names. ESPN once renamed
    # "Jose Henrique" to "José Souza" (the same man: same record, country and
    # opponent). Accept that much and no more:
    #   * only for a saved fighter without an id — that is, only on the first
    #     run after ids started being saved. Once we hold ESPN's number for
    #     him, the number decides;
    #   * the FIRST name is the same. A shared surname is not enough: "Jean
    #     Silva" replaced by "Bruno Silva" is another fight;
    #   * the same record and country, both actually known.
    if not ids_follow_spelling and not was.id:
        first_now, first_was = now.name.split()[0], was.name.split()[0]
        return (len(first_now) >= 3 and first_now == first_was
                and now.record != "" and now.record == was.record and now.country != "" and now.country == was.country)
    return False


def _way_round(f: _Bout, s: _Bout, a_test, b_test=None):
    """False when f and s are the same bout listed the same way round, True
    when listed with the corners swapped, None when not the same bout.
    a_test must hold for one pair of corners and b_test for the other."""
    b_test = b_test or a_test
    if a_test(f.a, s.a) and b_test(f.b, s.b) or b_test(f.a, s.a) and a_test(f.b, s.b):
        return False
    if a_test(f.a, s.b) and b_test(f.b, s.a) or b_test(f.a, s.b) and a_test(f.b, s.a):
        return True
    return None


def match_bouts(fresh: list[dict], saved: list[dict], ids_follow_spelling: bool):
    """Pair each freshly read bout with the saved bout it is, within ONE event.

    Returns (pairs, unseen):
      pairs   one (fresh fight, saved fight, how, flipped) per fresh bout that
              is a bout we already have. flipped = the page now lists the
              corners the other way round. how is
                "same"       both fighters are the same people — the same ids
                             at the source or the very same names
                "respelled"  one fighter is the same, and the other has
                             nearly the same name: taken as the same person
                             under a corrected spelling
                "tba"        a bout with a fighter still to be announced,
                             found again by the fighter who is named, or
                             (nobody named) by ESPN's bout number
      unseen  saved bouts that are on no fresh bout: gone from the card (or
              one of their fighters was replaced, which makes a new bout).

    A fresh bout in no pair is new. The rules lean towards "new": a bout
    wrongly taken for a saved one would hand its picks to the wrong fight,
    while a bout wrongly taken for new only gets its stakes refunded.
      * One fighter the same and the other replaced by somebody else is a
        NEW bout — the picks were made on a different fight.
      * A name is only ever compared within this one event, so a rematch on
        a later card can't be mistaken for the first fight.
      * ESPN's bout number alone proves nothing (the same slot can be given
        to a new matchup); the fighters have to agree as well. It only
        decides between bouts that can't be told apart otherwise.
    """
    F, S = [_Bout(f) for f in fresh], [_Bout(s) for s in saved]
    taken, pairs = set(), {}          # positions in S already paired; position in F -> (position in S, how, flipped)

    def free():
        return [j for j in range(len(S)) if j not in taken]

    def claim(i, j, how, flipped):
        taken.add(j)
        pairs[i] = (j, how, flipped)

    # 1. Both fighters surely the same. If the page somehow has several
    #    candidates, the one with the same bout number wins, then the first.
    for i, f in enumerate(F):
        if f.tba:
            continue
        found = [(j, _way_round(f, S[j], _same_person)) for j in free() if not S[j].tba]
        found = [(j, w) for j, w in found if w is not None]
        if found:
            found.sort(key=lambda jw: not (f.id and f.id == S[jw[0]].id))
            claim(i, found[0][0], "same", found[0][1])

    # 2. A fighter still to be announced.
    #    "Jacqueline Cavalcanti v TBA": the fighter who IS named says which
    #    bout it is, whatever number ESPN gives the slot today — as long as
    #    only one such bout is on each card.
    #    "TBA v Opponent TBA" can be on a card more than once and the names
    #    say nothing: the bout number has to match — or, against a file
    #    saved before bout numbers were kept, there has to be exactly one
    #    such bout on each side.
    #    Either way the same bout number wins when it is there.
    def tba_alike(x, y):
        return x.name == y.name if (x.tba or y.tba) else _same_person(x, y)

    for i, f in enumerate(F):
        if not f.tba:
            continue
        found = [(j, _way_round(f, S[j], tba_alike)) for j in free() if S[j].tba]
        found = [(j, w) for j, w in found if w is not None]
        by_number = [(j, w) for j, w in found if f.id and f.id == S[j].id]
        if by_number:
            claim(i, by_number[0][0], "tba", by_number[0][1])
            continue
        twins = [k for k, g in enumerate(F) if k != i and g.tba and k not in pairs
                 and _way_round(f, g, tba_alike) is not None]
        if len(found) != 1 or twins:
            continue
        j, w = found[0]
        somebody_named = not (f.a.tba and f.b.tba)
        if somebody_named or not (f.id and S[j].id):
            claim(i, j, "tba", w)

    # 3. One fighter surely the same, the other plausibly the same person
    #    respelled — and only when nothing else on either card could be meant.
    def respelled(f, s):
        return _way_round(f, s, _same_person, lambda x, y: _maybe_respelled(x, y, ids_follow_spelling))

    left_f = [i for i, f in enumerate(F) if i not in pairs and not f.tba]
    left_s = [j for j in free() if not S[j].tba]
    could = {(i, j): w for i in left_f for j in left_s if (w := respelled(F[i], S[j])) is not None}
    for (i, j), w in could.items():
        if sum(1 for (i2, j2) in could if i2 == i) == 1 and sum(1 for (i2, j2) in could if j2 == j) == 1:
            claim(i, j, "respelled", w)

    out = [(F[i].fight, S[j].fight, how, flipped) for i, (j, how, flipped) in sorted(pairs.items())]
    return out, [S[j].fight for j in free()]


# ── carrying a saved bout over to the fresh card ────────────────────────────

def mirror(fight: dict) -> dict:
    """Swap the two corners of a bout in place, with everything that says
    "A" or "B": the fighters, who won, the odds pair, A's win chance and the
    names a sportsbook line was taken for."""
    for k in [k for k in fight if k.endswith("_a") and k[:-2] + "_b" in fight]:
        other = k[:-2] + "_b"
        fight[k], fight[other] = fight[other], fight[k]
    r = fight.get("result")
    if isinstance(r, dict) and r.get("winner") in ("a", "b"):
        fight["result"] = {**r, "winner": "b" if r["winner"] == "a" else "a"}
    for k in ("odds", "market_for"):
        if isinstance(fight.get(k), list) and len(fight[k]) == 2:
            fight[k] = fight[k][::-1]
    if isinstance(fight.get("p_a"), (int, float)) and not isinstance(fight["p_a"], bool):
        fight["p_a"] = round(1 - fight["p_a"], 3)
    return fight


_ODDS_FIELDS = ("odds", "p_a", "odds_src", "market_for", "market_at")


def _carry(f: dict, s: dict, keep_main_event: bool) -> None:
    """Give fresh bout f (already turned to the saved way round) everything
    the saved bout s knows that the fresh read doesn't."""
    for side in SIDES:
        ff, sf = f.get(side), s.get(side)
        if not isinstance(ff, dict) or not isinstance(sf, dict):
            continue
        # The name on screen follows the page. Earlier spellings are kept in
        # "was": a visitor who isn't signed in has their pick saved in the
        # browser under the name it had when they made it, and the site
        # needs to know that name still means this fighter.
        for k, v in sf.items():
            if k != "was" and (k not in ff or not ff[k]):
                ff[k] = v
        earlier = [n for n in (sf.get("was") or []) + [sf.get("name")] if n and n != ff.get("name")]
        if earlier:
            ff["was"] = list(dict.fromkeys(earlier))
        else:
            ff.pop("was", None)

    if s.get("key"):
        f["key"] = s["key"]

    # A sportsbook line (set once a day by scraper/market_odds.py) is carried
    # over with its bout: picks were made at it. "market_for" is how
    # scraper/odds.py recognises the line as still belonging to these two
    # fighters, so it follows the names as they are shown now. "market_at"
    # (when the line was set) goes along unchanged: odds.py reads it to take
    # a line off again that the odds feed has stopped confirming.
    odds = s.get("odds")
    if f.get("odds_src") != "market" and s.get("odds_src") == "market" and isinstance(odds, list) and len(odds) == 2:
        for k in _ODDS_FIELDS:
            f.pop(k, None)
        f["odds"], f["odds_src"] = list(odds), "market"
        for k in ("p_a", "market_at"):
            if k in s:
                f[k] = s[k]
        f["market_for"] = [_name(f.get("fighter_a")), _name(f.get("fighter_b"))]
    elif "odds" not in f:
        for k in ("odds", "p_a"):
            if k in s:
                f[k] = s[k]

    # ("missing" is the mark of a bout the page had stopped showing — see
    # scraper/off_card.py. This bout is on the page, so the mark is not kept.)
    for k, v in s.items():
        if k in SIDES or k in _ODDS_FIELDS or k in ("key", "result", "main_event", "missing"):
            continue
        if k not in f:
            f[k] = v
    if keep_main_event and s.get("main_event") and "main_event" not in f:
        f["main_event"] = s["main_event"]

    # A result we already had is never replaced by "no result", and a
    # cancelled bout stays cancelled: its picks were already refunded.
    old_r = s.get("result")
    if old_r and (old_r.get("winner") == "void" or not f.get("result")):
        f["result"] = old_r


def keep_first_id(fresh_ev: dict, saved_ev: dict) -> None:
    """Remember the id a card was FIRST saved under, when the source has
    since moved it to another one (a new onefc.com address, a new ESPN
    number — see find_moved_event). The card itself goes on under its new
    id ("source_id", which is how the next run finds it again); the first
    one is kept as "first_source_id" and never changes after that, however
    often the card moves. The Discord feed files the card under it
    (discord_feed.event_source), so a card that moves is not announced a
    second time. A card that never moved has no "first_source_id"."""
    first = _text(saved_ev.get("first_source_id")) or event_id(saved_ev)
    if first and first != event_id(fresh_ev):
        fresh_ev["first_source_id"] = first
    else:
        fresh_ev.pop("first_source_id", None)


def merge_card(fresh_ev: dict, saved_ev: dict, ids_follow_spelling: bool) -> dict:
    """Bring what the saved card knows into the freshly read card of the
    same event. Changes fresh_ev's bouts in place:

      * a bout we already have keeps its saved key and its saved A/B order
        (if the page now lists the corners the other way round, the fresh
        bout is turned back, result and all);
      * names, records, labels and the order of the card are the page's;
      * a saved result, sportsbook line and fighter details the fresh read
        lacks are kept;
      * a saved bout that was cancelled is not matched with a live bout on
        the page (see below): the page's bout is then new.

    Bouts that are new get no key here (see give_first_keys). Saved bouts
    that are not on the fresh card are NOT added back — the caller decides
    what happens to them. Returns
      {"pairs":  [(fresh fight, saved fight, how, flipped), …]  — see match_bouts,
       "new":    fresh fights that are no saved bout,
       "unseen": saved fights that are on no fresh bout,
       "renamed": [(old name, new name), …] fighters whose name changed,
       "corrected": [(fresh fight, saved result, new result), …] bouts whose
                    saved result the source has changed (see _result_changed)}"""
    keep_first_id(fresh_ev, saved_ev)
    fresh = [f for f in fresh_ev.get("fights") or [] if isinstance(f, dict)]
    saved = [s for s in saved_ev.get("fights") or [] if isinstance(s, dict)]
    # A saved bout that was cancelled is finished business: its picks were
    # refunded, and a refund can't be taken back. If the same two fighters
    # are on the page again as a live bout, that is a NEW bout — it gets its
    # own key and can take picks — and the cancelled one stays as it is. So
    # cancelled bouts are kept out of the matching, except against a bout
    # the page itself shows as cancelled (the same bout, still cancelled).
    live_saved = [s for s in saved if not _is_void(s)]
    pairs, unseen = match_bouts(fresh, live_saved, ids_follow_spelling)
    void_saved = [s for s in saved if _is_void(s)]
    if void_saved:
        paired = {id(f) for f, _s, _how, _flipped in pairs}
        more, still_void = match_bouts([f for f in fresh if id(f) not in paired and _is_void(f)], void_saved, ids_follow_spelling)
        pairs, unseen = pairs + more, unseen + still_void
        # both lists back in the order of the cards they came from
        pairs.sort(key=lambda p: next(i for i, f in enumerate(fresh) if f is p[0]))
        unseen.sort(key=lambda s: next(i for i, x in enumerate(saved) if x is s))
    page_names_main_event = any(f.get("main_event") for f in fresh)
    renamed, corrected = [], []
    for f, s, _how, flipped in pairs:
        if flipped:
            mirror(f)
        renamed += [(_name(s.get(side)), _name(f.get(side))) for side in SIDES
                    if _name(s.get(side)) and _name(f.get(side)) and _name(s.get(side)) != _name(f.get(side))]
        _carry(f, s, keep_main_event=not page_names_main_event)
        if _result_changed(s.get("result"), f.get("result")):
            corrected.append((f, s["result"], f["result"]))
    paired = {id(f) for f, _s, _how, _flipped in pairs}
    return {"pairs": pairs, "new": [f for f in fresh if id(f) not in paired], "unseen": unseen, "renamed": renamed,
            "corrected": corrected}


_RESULT_FIELDS = ("winner", "method", "round", "finish")


def _result_changed(old, new) -> bool:
    """Did a saved result (not a cancellation) give way to a different one?
    After the merge the fresh result is always what the page says — a saved
    result is only kept when the page has none, or when it was a
    cancellation (_carry) — so this is a source putting its result right."""
    if not (isinstance(old, dict) and isinstance(new, dict)) or old.get("winner") in (None, "void"):
        return False
    return any(old.get(k) != new.get(k) for k in _RESULT_FIELDS)


def describe_result(fight: dict, r: dict) -> str:
    """'Efe Caliskan won by KO/TKO in round 2' — for the run's log."""
    w = r.get("winner")
    if w == "draw":
        text = r.get("method") or "draw"
    else:
        text = f"{_name(fight.get('fighter_a' if w == 'a' else 'fighter_b')) or w} won"
        text += f" by {r['method']}" if r.get("method") else " (finish type unknown)" if r.get("finish") else ""
    return text + (f" in round {r['round']}" if r.get("round") else "")


def _is_void(fight: dict) -> bool:
    r = fight.get("result")
    return isinstance(r, dict) and r.get("winner") == "void"


def vs(fight: dict) -> str:
    return f"{_name(fight.get('fighter_a')) or '?'} v {_name(fight.get('fighter_b')) or '?'}"


def say_what_changed(report: dict, promotion: str, event_name: str) -> None:
    """Print, for the run's log, what merge_card() found on one card. Routine
    things are plain lines; a match made on a nearly-identical name is a
    yellow warning on the run, because a person may want to look at it."""
    for f, s, how, flipped in report["pairs"]:
        if flipped:
            print(f"  [corners swapped on the page] {event_name}: kept as \"{vs(f)}\" so every pick stays on its fighter")
        if how == "respelled":
            print(f"::warning title={promotion} bout matched on a respelled name::{event_name}: \"{vs(s)}\" is now "
                  f"\"{vs(f)}\". One fighter is the same and the other name is nearly the same, so this is taken as "
                  f"the same bout and it keeps its key ({f.get('key')}). If they are two different people, the picks "
                  f"made before the change are on the wrong fight.")
    for old, new in report["renamed"]:
        print(f"  [name changed on the page] {event_name}: \"{old}\" is now \"{new}\" (same fight, same key)")
    # A result the source put right. The data file takes the new one; the
    # database settles the picks on it again (settle_all in setup.sql) and
    # visitors' browsers do the same for their own picks. Discord has
    # already posted the card's results and does not post again, so the
    # owner is told here, to tell players if it matters.
    for f, old_r, new_r in report.get("corrected", []):
        print(f"::notice title={promotion} result corrected::{event_name}: {vs(f)} ({f.get('key')}) was "
              f"\"{describe_result(f, old_r)}\", now \"{describe_result(f, new_r)}\". Picks already settled on it are "
              f"settled again (if that is within 14 days of the fight): winnings are taken back in this run, payouts "
              f"wait until the new result has stood for 12 hours. "
              f"Discord does not post the change — tell players if it matters.")
    # One fighter stays and the other is replaced: say so, it explains a new key.
    for s in report["unseen"]:
        for f in report["new"]:
            if _way_round(_Bout(f), _Bout(s), _same_person, lambda x, y: True) is not None:
                print(f"  [opponent changed] {event_name}: \"{vs(s)}\" is gone and \"{vs(f)}\" is new — "
                      f"a different bout, with its own key")


# ── reading the saved file, and giving keys ─────────────────────────────────

def _fights(ev) -> list[dict]:
    fights = ev.get("fights") if isinstance(ev, dict) else None
    return [f for f in fights if isinstance(f, dict)] if isinstance(fights, list) else []


def stamp_saved(data: dict, default_promo: str) -> list[dict]:
    """The events of a saved data file, with what files from before this
    change don't have yet written in: each event's source id (read from its
    saved address) and each fight's key — worked out from the SAVED event
    name and the SAVED fighter names, which is exactly the key the database
    and visitors' browsers already hold for it. Fights that have a key are
    left alone."""
    events = [ev for ev in (data.get("events") or []) if isinstance(ev, dict)]
    for ev in events:
        if not ev.get("source_id") and event_id(ev):
            ev["source_id"] = event_id(ev)
        promo = ev.get("promotion") or data.get("promotion") or default_promo
        for f in _fights(ev):
            a, b = _name(f.get("fighter_a")), _name(f.get("fighter_b"))
            if not f.get("key") and a and b:
                f["key"] = fight_key(promo, ev.get("name") or "Event", a, b)
    return events


def load_saved(path: Path, default_promo: str) -> list[dict] | None:
    """The saved events of a data file (see stamp_saved). None when there is
    no such file or it can't be read — the scrapers then carry on as on a
    first run."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return stamp_saved(data, default_promo)


def keys_in(events) -> set:
    return {f["key"] for ev in events or [] for f in _fights(ev) if f.get("key")}


# ── keys that must not be given out again ───────────────────────────────────
#
# A cancelled bout keeps its key in the data file for as long as its card is
# in the file, and no new bout is given a key that is in a file. But a card
# leaves the file 14 days after its day — and the database never forgets:
# the row of a cancelled bout stays "cancelled" for good, and a bout with a
# result takes no picks. If the same two fighters are booked again weeks
# later on a card with the same name (every UFC Fight Night is called "UFC
# Fight Night"), the formula would give the new bout the old key again, and
# signed-in players would be told "Betting is closed" on a bout that is open.
#
# So when a cancelled bout leaves a data file, its key is written to a small
# list in the same file — "retired_keys": {key: the day it left} — and stays
# there for RETIRED_DAYS. A key on the list counts as in use: the new bout
# gets the formula's next answer instead ("|2", see give_first_keys) and a
# fresh, open row in the database.

RETIRED_DAYS = 365      # how long the key of a cancelled bout stays on the list after its card left the file


def load_retired(path: Path) -> dict:
    """The "retired_keys" list of a data file as {key: day}. Empty when there
    is no file, no list, or something else where the list should be."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    listed = data.get("retired_keys") if isinstance(data, dict) else None
    if not isinstance(listed, dict):
        return {}
    return {key: day for key, day in listed.items() if isinstance(key, str) and key and isinstance(day, str)}


def retire_keys(saved_events, kept_events, retired: dict, today: date) -> dict:
    """The "retired_keys" list to write with a data file.

    saved_events  the file's events as the run found them
    kept_events   the events the run is about to write
    retired       the list as the run found it (load_retired)

    Every cancelled bout that was in the file and is not in it any more is
    put on the list under today's date; entries older than RETIRED_DAYS are
    dropped (an entry whose date can't be read is dated today, so it ages
    out too). A key that is in the file again is not on the list."""
    in_file = keys_in(kept_events)
    out = {}
    for key, day in retired.items():
        try:
            age = (today - date.fromisoformat(day)).days
        except ValueError:
            day, age = today.isoformat(), 0
        if age <= RETIRED_DAYS and key not in in_file:
            out[key] = day
    for ev in saved_events or []:
        for f in _fights(ev):
            key = f.get("key")
            if isinstance(key, str) and key and _is_void(f) and key not in in_file and key not in out:
                out[key] = today.isoformat()
                print(f"  [key retired] {ev.get('name') or 'Event'}: the cancelled bout {vs(f)} has left the data file; "
                      f"its key {key} is not given to another bout for {RETIRED_DAYS} days")
    return out


def find_event(fresh_ev: dict, saved_events: list[dict]) -> dict | None:
    """The saved event a freshly read one is: the same source id. Never by
    name alone — every UFC Fight Night is called "UFC Fight Night". Only when
    one of the two has no id at all (it has no address) do name and date
    together decide. (An event whose id CHANGED is found by
    find_moved_event(), below.)"""
    want = event_id(fresh_ev)
    for ev in saved_events or []:
        have = event_id(ev)
        if want and have:
            if want == have:
                return ev
        elif fresh_ev.get("name") and (ev.get("name"), ev.get("date")) == (fresh_ev.get("name"), fresh_ev.get("date")):
            return ev
    return None


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def find_moved_event(fresh_ev: dict, saved_events: list[dict], listed_now: set, ids_follow_spelling: bool) -> dict | None:
    """The saved event a freshly read one is, when find_event() found none
    because the source now has the event under ANOTHER id — onefc.com tidying
    up an address ("onefightnight50" -> "one-fight-night-50"), say.

    Without this the card would be taken for a new one while its saved copy
    still holds its keys: every bout would find its usual key "already in
    use" and get a second one, and every pick on the card would be left
    behind on the first.

    A saved event qualifies only when all of this holds:
      * its own id is not listed at the source any more (listed_now is every
        event id the source lists in this run) — an event that is still
        there under its own id is never taken over;
      * it is on the same day (when one of the two has no day: it has the
        same name instead);
      * at least half the bouts of the smaller of the two cards are the same
        bouts — both fighters surely the same people.
    And there must be exactly one such saved event; between two, no guess.
    Which bout is which is still decided bout by bout afterwards
    (merge_card), so nothing is carried over to a bout with other fighters."""
    want = event_id(fresh_ev)
    fresh = _fights(fresh_ev)
    if not want or not fresh:
        return None
    found = []
    for ev in saved_events or []:
        have, saved = event_id(ev), _fights(ev)
        if not have or have == want or have in listed_now or not saved:
            continue
        day_fresh, day_saved = _text(fresh_ev.get("date")), _text(ev.get("date"))
        if day_fresh and day_saved:
            if day_fresh != day_saved:
                continue
        elif not norm_name(_text(fresh_ev.get("name"))) or norm_name(_text(fresh_ev.get("name"))) != norm_name(_text(ev.get("name"))):
            continue
        same = sum(1 for _f, _s, how, _flipped in match_bouts(fresh, saved, ids_follow_spelling)[0] if how == "same")
        if same and 2 * same >= min(len(fresh), len(saved)):
            found.append(ev)
    return found[0] if len(found) == 1 else None


def say_moved(promotion: str, fresh_ev: dict, saved_ev: dict) -> None:
    """A yellow warning on the run: a card was recognised by its day and its
    bouts, not by its id. Nothing to do if it is right — but a person should
    get the chance to see it."""
    at = lambda ev: _text(ev.get("url")) or event_id(ev)
    print(f"::warning title={promotion} card found under a new address::{fresh_ev.get('name')}: this card was saved from "
          f"{at(saved_ev)} and is now at {at(fresh_ev)}. Same day and mostly the same bouts, so it is taken as the "
          f"same card: its bouts keep their keys and the picks on them. If it is a different card, tell the developer.")


def give_first_keys(events: list[dict], default_promo: str, taken: set, file_promo: str | None = None,
                    retired: dict | None = None) -> int:
    """Give every fight that has no key yet its first one, and return how
    many were given. `taken` is every key already in use (in both data files
    as they were saved, plus the ones given here; it is added to).
    `retired` is the keys of cancelled bouts that have left the files
    ({key: day}, see retire_keys): they count as in use as well.

    The first key is what the formula has always given for the names shown,
    so the database, saved picks and pages still open in a browser agree on
    it. If that key already belongs to a DIFFERENT fight — the same two
    fighters meeting again on another card with the same name, such as two
    "UFC Fight Night"s — the new fight must not share it (its picks would be
    settled on the other fight's result). It then gets the formula's answer
    for the same text with "|2" on the end ("|3" if that is taken too, and so
    on): always the same answer for the same situation."""
    given = 0
    for ev in events:
        promo = ev.get("promotion") or file_promo or default_promo
        name = ev.get("name") or "Event"
        for f in _fights(ev):
            a, b = _name(f.get("fighter_a")), _name(f.get("fighter_b"))
            if f.get("key") or not (a and b):
                continue
            n, key, tried = 1, fight_key(promo, name, a, b), []
            while key in taken or key in (retired or {}):
                tried.append(key)
                n += 1
                key = fight_key(promo, name, a, b, again=n)
            if tried and all(k in (retired or {}) and k not in taken for k in tried):
                # Expected, and nothing to do: the same two fighters were on
                # an earlier card of this name and that bout was cancelled.
                print(f"::notice title={promo} cancelled bout booked again::{name}: \"{a} v {b}\" was on an earlier card "
                      f"of this name and was cancelled there (key {tried[0]}, picks refunded; that card left the data "
                      f"file on {(retired or {}).get(tried[0])}). This is a new bout: it was given the key {key}, so it "
                      f"can take picks.")
            elif n > 1:
                print(f"::warning title={promo} fight key already in use::{name}: \"{a} v {b}\" is a new bout, but "
                      f"its usual key {fight_key(promo, name, a, b)} belongs to another fight. It was given {key} "
                      f"instead, so the two can't share picks or a result. (If many bouts of one card say this in "
                      f"the same run, see \"fight key already in use\" in SETUP.md: the card may have been saved "
                      f"before under another address, and its picks then need moving.)")
            f["key"] = key
            taken.add(key)
            given += 1
    return given
