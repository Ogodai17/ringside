#!/usr/bin/env python3
"""
Bouts and cards that disappear.

A bout that leaves its card is not dropped from the data file any more: it
stays, with a mark that says where it stands. This file is what the other
scripts (the sync job, the Discord feed, the preview pages) ask about those
marks:

  "missing" on a bout    the page has stopped showing it; it is "off the card
                         for now" — nothing refunded yet, no new picks
  "unlisted" on a card   the source no longer lists the whole card; the same
                         goes for every bout on it that has no result
  result "void"          the bout was declared cancelled; picks refunded

(The scrapers do not write these marks yet; the rules for that come next.)
"""

# The result every part of the system already understands as "bout
# cancelled": the database refunds every pick on it, the site says "Bout
# cancelled — picks refunded".
CANCELLED = {"winner": "void", "method": "Cancelled", "round": None}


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
    return isinstance(fight.get("missing"), dict) or isinstance((event or {}).get("unlisted"), dict)


def on_the_card(event: dict) -> list[dict]:
    """The bouts of a card that are really on it right now: not off the card
    for now, not cancelled. (For lists of "what's on this week".)"""
    fights = event.get("fights") if isinstance(event.get("fights"), list) else []
    return [f for f in fights if isinstance(f, dict) and not is_void(f) and not is_off(event, f)]
