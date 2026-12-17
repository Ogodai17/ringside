#!/usr/bin/env python3
"""
Bouts and cards that disappear.

When a bout is pulled from a card, onefc.com and ESPN simply stop showing
it. The scrapers used to stop writing it too, and the picks on it waited for
the database's slow safety net (refunded days after the card). And one bad
read of a page — half of it missing, say — must never be taken for "these
bouts are off".

So a saved bout that a card no longer shows is KEPT in the data file and
handled in steps:

  1. Marked "missing" the first time a read of its card doesn't show it:
         "missing": {"since": "2026-12-08T10:00:00Z", "reads": 1}
     since = the first read that counted, reads = how many reads in a row
     have counted. While a bout is marked, it takes no new picks: the site
     shows it as "off the card for now", and the sync job stops telling the
     database it is on the card (scraper/sync_db.py), so the database turns
     picks away too. Nothing is refunded yet.
  2. If the bout is on the card again on a later read, the mark is removed
     and nothing happened.
  3. Declared cancelled — result {"winner": "void", "method": "Cancelled"},
     which refunds every pick — only when
       * the card has not started, the bout was missing on at least
         MISSING_READS reads in a row, and at least MISSING_HOURS hours have
         passed since the first of them (on fight weekends two runs can be
         two hours apart, so counting reads is not enough); or
       * the card is over, its page shows the results, and the bout is not
         among them: it was not fought.
     Between the card's start and its results nothing is cancelled: on fight
     day the pages change by the hour.
     And never on a read that is hard to believe (see below).
  A refund can't be taken back, so every rule here leans towards waiting.

What counts as a read
  Only a run in which the card's page (ONE) or ESPN's answer for it (UFC)
  was actually loaded and gave a readable card. A run that skips the
  scrapers, a page that didn't load and a page that couldn't be read count
  for nothing. A read is also not counted when it is hard to believe — see
  believable() — but the bouts it doesn't show are still marked, so nobody
  can put new picks on them while it is unclear.

A read that is hard to believe, again and again
  Half a card gone at once is usually a page that didn't load properly —
  once. The same bouts missing read after read is something else: the card
  really was cut down or rebuilt (early cards have two to four bouts, and
  losing two of four is "half"). So the reads that were not believed are
  counted too, on each bout, apart from the reads that were:
         "missing": {"since": null, "reads": 0,
                     "doubted": {"since": "2026-12-08T10:00:00Z", "reads": 2}}
  When a bout has been missing on DOUBT_READS such reads in a row over at
  least DOUBT_HOURS hours — the same patience as for a whole card that
  disappears — its absence is believed after all: those reads become its
  count, and the rules of step 3 apply to it like to any other bout. Only
  for a page that shows at least one bout of the saved card; a page with
  none of it says nothing about that card, however often it is read.

A cancelled bout that comes back
  Its picks were refunded and that is final. The bout on the page is then a
  NEW bout with a key of its own (scraper/fight_identity.py keeps cancelled
  bouts out of the matching); the cancelled one stays in the file, marked
  "relisted" so the site doesn't show both. If it comes back only after
  its card has left the file, its key is still not given out again
  (retire_keys in scraper/fight_identity.py).

Whole cards
  A card that hasn't started and that the source no longer lists is kept
  too, and looked up directly (ONE: its own page; UFC: ESPN's scoreboard for
  its day). Found there: nothing changes. The source answers and the card
  is not there: the card is marked "unlisted": {"since": …, "reads": n},
  takes no new picks, and is declared cancelled (every open bout void)
  after EVENT_READS such reads in a row spanning at least EVENT_HOURS hours
  — more than a single bout needs, because a whole card's worth of refunds
  is at stake. No answer (the page didn't load, ESPN didn't reply) counts
  for nothing, and nothing is counted once the card should have started.

No network in here. The clock is always handed in (`now`), never read.
"""

from datetime import datetime, timezone

import fight_identity

# The result every part of the system already understands as "bout
# cancelled": the database refunds every pick on it, the site says "Bout
# cancelled — picks refunded".
CANCELLED = {"winner": "void", "method": "Cancelled", "round": None}

MISSING_READS = 2     # reads in a row that must miss a bout before it is cancelled…
MISSING_HOURS = 20    # …and hours that must have passed since the first of them
EVENT_READS = 3       # the same for a whole card that is no longer listed anywhere
EVENT_HOURS = 48
DOUBT_READS = EVENT_READS   # reads in a row that were NOT believed (half a card gone at once) before the
DOUBT_HOURS = EVENT_HOURS   # same bouts being missing is believed after all, and the hours they must span
KEEP_DAYS = 14        # a card stays in the data file this long after its day

# Where a card is in its life when it is read
BEFORE, DURING, OVER = "before", "during", "over"


# ── small helpers ───────────────────────────────────────────────────────────

def stamp(now: datetime) -> str:
    """A moment as it is written in the data files: 2026-12-08T10:00:00Z"""
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(text) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(text or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _hours(since, now: datetime) -> float:
    """Hours from a saved moment to now; 0 when the saved moment can't be read."""
    t = _when(since) if isinstance(since, str) else None
    return (now - t).total_seconds() / 3600 if t else 0.0


def _mark(thing: dict, name: str) -> dict:
    """The "missing" / "unlisted" mark of a bout / card as {"since", "reads"},
    whatever is in the file (nothing, or something odd, is a mark of 0 reads)."""
    return _count(thing.get(name))


def _doubt(fight: dict) -> dict:
    """How often in a row a bout was missing on a read that was not believed,
    as {"since", "reads"} — kept inside its "missing" mark as "doubted"."""
    m = fight.get("missing")
    return _count(m.get("doubted") if isinstance(m, dict) else None)


def _count(m) -> dict:
    """A saved count as {"since", "reads"}, whatever is in the file."""
    m = m if isinstance(m, dict) else {}
    reads = m.get("reads")
    reads = reads if isinstance(reads, int) and not isinstance(reads, bool) and reads > 0 else 0
    since = m.get("since") if isinstance(m.get("since"), str) and _when(m.get("since")) else None
    # the two go together: no counted read without its time, no time without a counted read
    return {"since": since, "reads": reads} if since and reads else {"since": None, "reads": 0}


def is_void(fight: dict) -> bool:
    """Has this bout been cancelled (its picks refunded)?"""
    r = fight.get("result") if isinstance(fight, dict) else None
    return isinstance(r, dict) and r.get("winner") == "void"


def is_off(event: dict, fight: dict) -> bool:
    """Is this bout "off the card for now": kept in the file, but not shown
    by the source at the moment (or its whole card isn't)? Such a bout takes
    no new picks. A bout with a result is never "off" — it is settled."""
    if not isinstance(fight, dict) or fight.get("result"):
        return False
    return isinstance(fight.get("missing"), dict) or is_unlisted(event)


def is_unlisted(event: dict) -> bool:
    """Is this whole card off the schedule: kept in the file, but the source
    doesn't list it at the moment (or it was declared cancelled)?"""
    return isinstance((event or {}).get("unlisted"), dict)


def on_the_card(event: dict) -> list[dict]:
    """The bouts of a card that are really on it right now: not off the card
    for now, not cancelled. (For lists of "what's on this week".)"""
    fights = event.get("fights") if isinstance(event.get("fights"), list) else []
    return [f for f in fights if isinstance(f, dict) and not is_void(f) and not is_off(event, f)]


def cancel(fight: dict) -> None:
    """Declare a bout cancelled: every pick on it is refunded. A bout that
    was still waiting for an opponent to be named ("Jane Doe v TBA") is also
    marked "relisted", which keeps it off the site's card: when the opponent
    is named, that is a new bout further up the card, and "TBA — cancelled"
    under it would only confuse. (Its picks are refunded all the same.)"""
    fight["result"] = dict(CANCELLED)
    fight.pop("missing", None)
    names = [(fight.get(side) or {}).get("name") or "" for side in ("fighter_a", "fighter_b")]
    if any(fight_identity.is_placeholder(n) for n in names):
        fight["relisted"] = True


def keep_on_card(event: dict, unseen: list[dict]) -> None:
    """Put the saved bouts the page no longer shows at the end of the freshly
    read card, so they stay in the data file. The page names the main event;
    a kept bout is never a second one. The page's bouts are numbered 1, 2, 3…
    down the card ("id"); the kept ones carry on from there."""
    fights = event.setdefault("fights", [])
    if any(f.get("main_event") for f in fights if isinstance(f, dict)):
        for s in unseen:
            s.pop("main_event", None)
    for n, s in enumerate(unseen, len(fights) + 1):
        s["id"] = n
    fights.extend(unseen)


# ── one read of one card ────────────────────────────────────────────────────

def believable(seen: int, newly_gone: int) -> bool:
    """Can this read of a card be believed about the bouts it doesn't show?

    seen        saved bouts found on the page again
    newly_gone  saved bouts without a result that the page doesn't show and
                that no earlier read has confirmed as gone (nor enough reads
                in a row that were not believed — see after_reading)

    Not when none of the saved card is on the page (a wrong or empty page),
    and not when two or more bouts — half or more of what was on the card —
    went at once. Real cards lose one bout at a time, now and then a few (4
    of 14 the day before ONE Friday Fights 181 is the most in the site's
    history); a page that suddenly lacks half its card is far more often a
    page that didn't load or was read wrongly (7 of 9 and 7 of 14 in the
    history, both misreads). A single bout leaving a two-bout card is
    believed: early cards are that small."""
    if seen < 1:
        return False
    return not (newly_gone >= 2 and 2 * newly_gone >= seen + newly_gone)


def results_page_cancels(missing: list[dict], saved_total: int, page_total: int, page_with_result: int,
                         promo: str = "ONE") -> int:
    """A bout that's gone from a finished card's results didn't happen.
    Only trust that when the page clearly shows results (at least half of
    its bouts have one) AND it matched most of the saved card (at most 2
    bouts or a quarter missing) — so a half-loaded or mis-read page can
    never cancel a whole card. Returns how many bouts were cancelled."""
    if not page_total or page_with_result * 2 < page_total:
        return 0
    if not missing or len(missing) >= saved_total or len(missing) > max(2, saved_total // 4):
        if missing:
            print(f"::warning title={promo} bouts not cancelled::{len(missing)} of {saved_total} saved bouts "
                  f"weren't found on the results page — too many to trust; left open for a human to check.")
        return 0
    n = 0
    for f in missing:
        if not f.get("result"):
            cancel(f)
            n += 1
    return n


def after_reading(event: dict, report: dict, now: datetime, phase: str, promo: str,
                  page_total: int, page_with_result: int, ids_follow_spelling: bool) -> dict:
    """What happens to the saved bouts a successfully read card doesn't show.
    Call it once per card per run, after fight_identity.merge_card() and
    after the unseen bouts were put back on the card (keep_on_card).

    event             the freshly read card, already merged with its saved self
    report            what merge_card() returned for it
    phase             BEFORE (the card hasn't started), DURING (started, not
                      over yet) or OVER
    page_total        bouts the page itself showed, and how many of those
    page_with_result  had a result — counted before merging

    Marks, counts and cancels as described at the top of this file (the
    bouts in report["unseen"] are changed in place). Returns
      {"believed": was this read counted,
       "marked": bouts now off the card for now,
       "cancelled": bouts declared cancelled in this read,
       "back": bouts that were off the card and are on it again}"""
    name = event.get("name") or "Event"
    vs = fight_identity.vs

    back = [f for f, s, _how, _flipped in report["pairs"] if isinstance(s.get("missing"), dict) and not s.get("result")]
    for f in back:
        print(f"  [back on the card] {name}: {vs(f)} (key {f.get('key')}) is on the page again and takes picks again")

    unseen = [s for s in report["unseen"] if isinstance(s, dict)]
    for s in unseen:
        if s.get("result"):
            s.pop("missing", None)      # settled bouts are just kept; nothing to count
    gone = [s for s in unseen if not s.get("result")]
    known_gone = [s for s in gone if _mark(s, "missing")["reads"] >= 1]     # an earlier read counted already
    newly_gone = [s for s in gone if _mark(s, "missing")["reads"] < 1]
    seen = len(report["pairs"])
    # Bouts that reads which were not believed have missed often enough and
    # long enough, this read included: their absence is believed after all,
    # so they no longer count as "newly gone" (see the top of this file).
    doubt = {id(s): _doubt(s) for s in newly_gone}
    long_gone = [s for s in newly_gone if seen >= 1 and doubt[id(s)]["reads"] + 1 >= DOUBT_READS
                 and _hours(doubt[id(s)]["since"], now) >= DOUBT_HOURS]
    newly_gone = [s for s in newly_gone if not any(s is x for x in long_gone)]
    believed = believable(seen, len(newly_gone))

    if gone and not believed:
        # the bouts this read is not believed about, and how often that has happened to them (this read included)
        times = max(doubt[id(s)]["reads"] for s in newly_gone) + 1 if newly_gone and seen >= 1 else 0
        print(f"::warning title={promo} read not trusted::{name}: {len(newly_gone)} of the {seen + len(newly_gone)} "
              f"bouts we had are not on the page — "
              f"{'none of the saved card is there' if seen < 1 else 'too many at once to be believed'}. They are "
              f"shown as \"off the card for now\" and take no new picks; nothing is cancelled or refunded on this "
              f"read. " + (
                  f"The scrapers cancel nothing while the page shows none of the card we saved; the picks on these "
                  f"bouts are refunded by the database after the card. If this note comes again for this card, the "
                  f"page reader needs a look (see \"When a bout is pulled\" in SETUP.md)." if seen < 1 else
                  f"Reads in a row like this so far: {times}. If the same bouts are still missing on {DOUBT_READS} "
                  f"such reads in a row over at least {DOUBT_HOURS} hours, that is believed, and they are cancelled "
                  f"like any other pulled bout (see \"When a bout is pulled\" in SETUP.md)."))

    for s in gone:
        m = _mark(s, "missing")
        if believed and any(s is x for x in long_gone):
            # believed after all: the reads that were not believed become its count
            d = doubt[id(s)]
            m = {"since": d["since"], "reads": d["reads"] + 1}
            print(f"  [missing long enough to be believed] {name}: {vs(s)} (key {s.get('key')}) has not been on the page "
                  f"since {m['since']} ({m['reads']} reads in a row)")
        elif believed:
            m = {"since": m["since"] or stamp(now), "reads": m["reads"] + 1}
        elif id(s) in doubt and seen >= 1:
            # not believed: counted apart, on the bouts it is not believed about
            d = doubt[id(s)]
            m["doubted"] = {"since": d["since"] or stamp(now), "reads": d["reads"] + 1}
        elif id(s) in doubt and doubt[id(s)]["reads"]:
            m["doubted"] = doubt[id(s)]         # a page with none of the saved card: nothing counted, nothing forgotten
        if "missing" not in s:
            print(f"  [off the card for now] {name}: {vs(s)} (key {s.get('key')}) is not on the page — kept, no new picks")
        s["missing"] = m
    if believed:
        known_gone = known_gone + long_gone

    cancelled = []
    if phase == BEFORE and believed:
        # Not started: gone on enough reads in a row, over enough hours.
        for s in gone:
            m = s["missing"]
            if m["reads"] >= MISSING_READS and _hours(m["since"], now) >= MISSING_HOURS:
                cancel(s)
                cancelled.append(s)
                print(f"::notice title={promo} bout cancelled::{name}: {vs(s)} (key {s.get('key')}) has been off the "
                      f"card since {m['since']} ({m['reads']} reads in a row) — marked cancelled, picks refunded.")
    elif phase == OVER and believed:
        # The card is over. A results page that doesn't have the bout says it
        # wasn't fought. Bouts an earlier read already confirmed as gone need
        # only that; bouts missed for the first time here are held to the
        # stricter count in results_page_cancels().
        shows_results = bool(page_total) and page_with_result * 2 >= page_total
        before = [s for s in newly_gone if not s.get("result")]
        results_page_cancels(newly_gone, seen + len(newly_gone), page_total, page_with_result, promo)
        cancelled += [s for s in before if s.get("result")]
        if shows_results:
            for s in known_gone:
                cancel(s)
                cancelled.append(s)
        if cancelled:
            print(f"::notice title={promo} bouts cancelled::{name}: {len(cancelled)} bout(s) not on the "
                  f"results page — marked cancelled, picks refunded")

    # A cancelled bout whose two fighters are on the page again: the page's
    # bout is a new one (it gets its own key); the cancelled one is only kept
    # for the record and for visitors' refunds, and the site hides it.
    # The new bout is listed the same way round as the cancelled one, even if
    # the page has swapped the corners since. The database takes "same card,
    # same two names, the other way round" for ONE bout listed twice and
    # would copy "cancelled" over to the new bout (flipped_twin in
    # supabase/setup.sql); the same way round, it sees two separate bouts.
    kept = {id(s) for s in unseen}
    live = [f for f in event.get("fights") or [] if isinstance(f, dict) and not is_void(f) and id(f) not in kept]
    new = {id(f) for f in report["new"]}
    for s in unseen:
        if is_void(s):
            again = [(f, flipped) for f, _s, how, flipped in fight_identity.match_bouts(live, [s], ids_follow_spelling)[0]
                     if how == "same"]
            for f, flipped in again:
                if flipped and id(f) in new:
                    fight_identity.mirror(f)
            if again and not s.get("relisted"):
                s["relisted"] = True
                print(f"  [back after being cancelled] {name}: {vs(again[0][0])} was cancelled (key {s.get('key')}, picks "
                      f"refunded — that stays) and is on the page again: listed as a new bout with its own key")

    return {"believed": believed, "marked": [s for s in gone if not s.get("result")], "cancelled": cancelled, "back": back}


# ── a whole card the source no longer lists ─────────────────────────────────

def not_listed(event: dict, now: datetime, promo: str, source: str) -> bool:
    """One more read on which a saved card that hasn't started was neither on
    the source's list nor to be found directly. Counts it on the card
    ("unlisted"), and after EVENT_READS such reads in a row over at least
    EVENT_HOURS hours declares the card cancelled: every bout without a
    result becomes void. Returns True when that happened in this call."""
    name, day = event.get("name") or "Event", event.get("date") or "no date"
    old = event.get("unlisted") if isinstance(event.get("unlisted"), dict) else {}
    m = _mark(event, "unlisted")
    m = {"since": m["since"] or stamp(now), "reads": m["reads"] + 1}
    if isinstance(old.get("cancelled"), str):
        m["cancelled"] = old["cancelled"]
    event["unlisted"] = m
    if m["reads"] == 1:
        print(f"::warning title={promo} card no longer listed::{name} ({day}) is not on {source} any more and could not "
              f"be found there directly either. It stays on the site, marked \"off the schedule for now\", and takes "
              f"no new picks. If it stays away for {EVENT_READS} runs over {EVENT_HOURS} hours it is declared "
              f"cancelled and its picks are refunded; if it is listed again before that, nothing happened.")
    if "cancelled" in m or m["reads"] < EVENT_READS or _hours(m["since"], now) < EVENT_HOURS:
        return False
    n = 0
    for f in event.get("fights") or []:
        if isinstance(f, dict) and not f.get("result"):
            cancel(f)
            n += 1
    m["cancelled"] = stamp(now)
    print(f"::notice title={promo} card cancelled::{name} ({day}) has not been on {source} since {m['since']} "
          f"({m['reads']} runs in a row) — declared cancelled: {n} bout(s) marked cancelled, picks refunded.")
    return True


def cancelled_long_ago(event: dict, now: datetime) -> bool:
    """A card that was declared cancelled KEEP_DAYS or more ago. (A cancelled
    card with a date leaves the file KEEP_DAYS after that date like any
    other; this is for one that never had a date.)"""
    m = event.get("unlisted") if isinstance(event.get("unlisted"), dict) else {}
    return isinstance(m.get("cancelled"), str) and _hours(m["cancelled"], now) >= KEEP_DAYS * 24
