#!/usr/bin/env python3
"""
When a card starts.

Picks on a card close at its start ("start" in the data file, a UTC time
like "2026-12-04T11:30:00Z"). The same moment is sent to the database
(starts_at, scraper/sync_db.py), where it also decides when scorecards
open, the 14 days in which a corrected result still settles picks again,
and the 10-day safety net that refunds bouts that never got a result
(supabase/setup.sql). A card saved with a day but no start time is treated
everywhere as starting at 00:00 UTC on that day.

Closing a few hours early is harmless. Closing late is not: people could
pick a bout that has already begun. So the start the source states is used
(onefc.com's event page, ESPN's feed), with three rules on top, in
settle() below:

  * Once a card's start has passed, a later read never moves it: the card
    stays closed, and nothing in the database moves with it. (A card the
    source moves to another DAY is the exception: that is a postponement,
    and the new day is used.)
  * A source that gives no start time means the 00:00 UTC rule again.
  * A saved start that moves by more than MOVE_WARN_HOURS prints a yellow
    note in the run log, so a wrong time is noticed.

No network in here. The clock is always handed in (`now`), never read.
"""

from datetime import datetime, timedelta, timezone

MOVE_WARN_HOURS = 3


def stamp(moment: datetime) -> str:
    """A moment as the data files write it: 2026-12-04T11:30:00Z"""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read(text) -> datetime | None:
    """A saved or stated moment; None when it can't be read or has no time
    zone (a time without one could be anywhere in a 26-hour range)."""
    if not isinstance(text, str) or "T" not in text:
        return None
    try:
        t = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def day_start(day) -> datetime | None:
    """00:00 UTC on a day "YYYY-MM-DD" — what the site and the database use
    for a card saved without a start time."""
    try:
        return datetime.fromisoformat(str(day or "")[:10]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def effective(ev: dict) -> datetime | None:
    """When the site and the database close picks on this card."""
    return read(ev.get("start")) or day_start(ev.get("date"))


def fits_the_day(moment: datetime, day) -> bool:
    """Can this moment be on the event's day somewhere in the world? The day
    is the local day at the arena, and local time is between 12 hours behind
    UTC and 14 hours ahead of it."""
    d = day_start(day)
    return d is not None and d - timedelta(hours=14) <= moment <= d + timedelta(hours=36)


def settle(fresh: dict, saved: dict | None, now: datetime, promotion: str) -> None:
    """Decide the start of a card just read (fresh, changed in place) from
    the start the source stated in this read (fresh["start"], may be absent)
    and the card as it was saved (None for a card seen for the first time)."""
    stated = read(fresh.get("start"))
    if fresh.get("start") is not None and stated is None:
        fresh.pop("start", None)
    if saved is None:
        return
    was = effective(saved)
    same_day = str(saved.get("date") or "")[:10] == str(fresh.get("date") or "")[:10]
    if was is not None and was <= now and same_day:
        # Already closed: stays closed, at the moment it closed.
        if saved.get("start"):
            fresh["start"] = saved["start"]
        else:
            fresh.pop("start", None)
        return
    old = read(saved.get("start"))
    if old is None or not same_day:
        return          # first start time for this card, or a new day: nothing to compare
    new = stated or day_start(fresh.get("date"))
    if new is not None and abs((new - old).total_seconds()) > MOVE_WARN_HOURS * 3600:
        name = fresh.get("name") or saved.get("name") or "Event"
        how = "the source" if stated else "the 00:00 UTC rule (the source gave no start time this run)"
        print(f"::warning title={promotion} start time moved::{name} ({fresh.get('date')}): picks now close at "
              f"{stamp(new)} instead of {stamp(old)}, as {how} says. Check the time on the source's page: a start "
              f"that is too late lets people pick a bout that has already begun.")
