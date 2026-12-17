#!/usr/bin/env python3
"""
Pick A Fight UFC Scraper — pulls UFC fight cards from ESPN's public data feed
(site.api.espn.com) and writes data/ufc_events.json in the same format as
the ONE scraper.

Why ESPN: ufcstats.com started serving a JavaScript "checking your browser"
page in Oct 2026, which plain requests can't get past. ESPN's feed is JSON,
so there's no HTML to break. It's an unofficial endpoint (no published
terms for this use) — if it disappears, this is the file to change.

Run: python scraper/scrape_ufc.py --out data
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import fight_identity
import off_card
import start_time

SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard"
HEADERS = {"User-Agent": "Mozilla/5.0 (Pick A Fight predictions; +https://github.com/Ogodai17/ringside)"}
EASTERN = ZoneInfo("America/New_York")  # ESPN keys UFC dates to US Eastern

COUNTRY_FLAGS = {
    "United States": "🇺🇸", "USA": "🇺🇸",
    "Brazil": "🇧🇷",
    "Russia": "🇷🇺",
    "United Kingdom": "🇬🇧", "England": "🇬🇧", "Scotland": "🇬🇧", "Wales": "🇬🇧",
    "Ireland": "🇮🇪",
    "Canada": "🇨🇦",
    "Australia": "🇦🇺",
    "New Zealand": "🇳🇿",
    "Mexico": "🇲🇽",
    "Japan": "🇯🇵",
    "South Korea": "🇰🇷",
    "China": "🇨🇳",
    "Thailand": "🇹🇭",
    "France": "🇫🇷",
    "Germany": "🇩🇪",
    "Netherlands": "🇳🇱",
    "Sweden": "🇸🇪",
    "Poland": "🇵🇱",
    "Nigeria": "🇳🇬",
    "Cameroon": "🇨🇲",
    "South Africa": "🇿🇦",
    "Jamaica": "🇯🇲",
    "Argentina": "🇦🇷",
    "Colombia": "🇨🇴",
    "Peru": "🇵🇪",
    "Ecuador": "🇪🇨",
    "Chile": "🇨🇱",
    "Cuba": "🇨🇺",
    "Dominican Republic": "🇩🇴",
    "Georgia": "🇬🇪",
    "Armenia": "🇦🇲",
    "Azerbaijan": "🇦🇿",
    "Kazakhstan": "🇰🇿",
    "Uzbekistan": "🇺🇿",
    "Kyrgyzstan": "🇰🇬",
    "Tajikistan": "🇹🇯",
    "Dagestan": "🇷🇺",
    "Czech Republic": "🇨🇿", "Czechia": "🇨🇿",
    "Italy": "🇮🇹",
    "Spain": "🇪🇸",
    "Portugal": "🇵🇹",
    "Denmark": "🇩🇰",
    "Norway": "🇳🇴",
    "Finland": "🇫🇮",
    "Switzerland": "🇨🇭",
    "Belgium": "🇧🇪",
    "Austria": "🇦🇹",
    "Romania": "🇷🇴",
    "Serbia": "🇷🇸",
    "Croatia": "🇭🇷",
    "Moldova": "🇲🇩",
    "Ukraine": "🇺🇦",
    "Belarus": "🇧🇾",
    "Lithuania": "🇱🇹",
    "Latvia": "🇱🇻",
    "Philippines": "🇵🇭",
    "Indonesia": "🇮🇩",
    "India": "🇮🇳",
    "Iran": "🇮🇷",
    "Turkey": "🇹🇷",
    "Morocco": "🇲🇦",
    "Tunisia": "🇹🇳",
    "Algeria": "🇩🇿",
    "Egypt": "🇪🇬",
    "Israel": "🇮🇱",
    "Mongolia": "🇲🇳",
    "Singapore": "🇸🇬",
    "Malaysia": "🇲🇾",
    "Myanmar": "🇲🇲",
    "Cambodia": "🇰🇭",
    "Vietnam": "🇻🇳",
    "Guyana": "🇬🇾",
    "Trinidad and Tobago": "🇹🇹",
    "Puerto Rico": "🇵🇷",
    "Guam": "🇬🇺",
    "Hawaii": "🇺🇸",
}

WEIGHT_LABELS = {"W ": "Women's "}
# Same shape scraper/scrape.py writes for a ONE bout that never happened:
# sync_db.py sends winner 'void' and settle_all() refunds every pick on it.
CANCELLED = off_card.CANCELLED


def get_json(url: str, params: dict | None = None, retries: int = 2) -> dict | None:
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if attempt < retries:
                time.sleep(2)
            else:
                print(f"  [!] Failed: {url} {params or ''} — {e}", file=sys.stderr)
    return None


def parse_iso(s: str) -> datetime:
    # ESPN uses "2026-10-24T17:00Z" (no seconds)
    s = s.replace("Z", "+00:00")
    if re.match(r".*T\d{2}:\d{2}\+", s):
        s = s.replace("+", ":00+", 1)
    return datetime.fromisoformat(s)


def event_id_from_ref(ref: str) -> str:
    m = re.search(r"/events/(\d+)", ref or "")
    return m.group(1) if m else ""


def get_calendar() -> list[dict]:
    """All UFC events this season: [{label, start (datetime), id}]."""
    data = get_json(SCOREBOARD)
    if not data:
        return []
    cal = []
    for entry in (data.get("leagues") or [{}])[0].get("calendar", []):
        label = entry.get("label", "")
        if not label.startswith("UFC"):  # skip Contender Series etc.
            continue
        try:
            start = parse_iso(entry["startDate"])
        except Exception:
            continue
        cal.append({"label": label, "start": start,
                    "id": event_id_from_ref((entry.get("event") or {}).get("$ref", ""))})
    return sorted(cal, key=lambda e: e["start"])


def look_up(cal_entry: dict) -> tuple[dict | None, bool]:
    """Fetch the scoreboard for the event's date and return (that event,
    did ESPN answer). The event is None when it wasn't found; the second
    value then tells "ESPN answered for every day asked and the event isn't
    there" (True) from "ESPN gave no answer" (False) — only the first says
    anything about the event.

    This is also how a card that is no longer on ESPN's calendar is looked
    for: the scoreboard of a day lists that day's events whether or not the
    calendar does, so a saved card's own start time and event number are
    enough to ask. (The calendar also gives each event an address of its
    own, in another format this scraper has never read; it is not used.)"""
    start = cal_entry["start"]
    tried, answered = [], True
    for d in (start.astimezone(EASTERN).date(), start.astimezone(timezone.utc).date()):
        key = d.strftime("%Y%m%d")
        if key in tried:
            continue
        tried.append(key)
        data = get_json(SCOREBOARD, {"dates": key})
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            answered = False
        for ev in (data or {}).get("events", []):
            if cal_entry["id"] and ev.get("id") == cal_entry["id"]:
                return ev, True
            if not cal_entry["id"] and ev.get("name") == cal_entry["label"]:
                return ev, True
    return None, answered


def fetch_event(cal_entry: dict) -> dict | None:
    """Fetch the scoreboard for the event's date and return that event."""
    return look_up(cal_entry)[0]


def card_phase(start: str, now: datetime, listed: str | None = None) -> str:
    """Where a card is in its life: not started (off_card.BEFORE), started
    less than 12 hours ago (DURING — betting is closed, bouts are being
    fought and the feed changes by the minute) or over (OVER). A card
    without a readable start time counts as not started.

    start  = when picks closed (it can be the first bout, up to
             EARLY_BOUT_HOURS before ESPN's time for the event)
    listed = ESPN's time for the event. The 12 hours before a card counts
             as over run from the later of the two, never from an early
             first bout: in OVER, bouts missing from the feed are cancelled
             and refunded, and that cannot be undone."""
    try:
        since = (now - parse_iso(start)).total_seconds()
    except (AttributeError, TypeError, ValueError):
        return off_card.BEFORE
    try:
        since_listed = (now - parse_iso(listed)).total_seconds() if listed else since
    except (AttributeError, TypeError, ValueError):
        since_listed = since
    over = min(since, since_listed) > 12 * 3600
    return off_card.BEFORE if since < 0 else off_card.OVER if over else off_card.DURING


def country_flag(athlete: dict) -> tuple[str, str]:
    alt = ((athlete.get("flag") or {}).get("alt") or "").strip()
    return alt, COUNTRY_FLAGS.get(alt, "")


def weight_label(comp: dict) -> str:
    label = ((comp.get("type") or {}).get("abbreviation") or "").strip()
    for short, full in WEIGHT_LABELS.items():
        if label.startswith(short):
            label = full + label[len(short):]
    return label or "Bout"


def method_from_text(text: str) -> str | None:
    """'KO/TKO' | 'Submission' | 'Decision' | 'Draw' | 'No Contest' from
    ESPN's wording, None for anything else.

    Draw and no contest are looked for FIRST: "Split Draw" and "Majority
    Draw" contain decision words, and read as a decision they'd need a
    winner nobody has — the bout would wait for a result for ever.
    A disqualification is a result with a winner but no method anyone could
    pick: None, and the clock says whether it was stopped early."""
    text = (text or "").lower()
    if re.search(r"\bno[\s-]*contest\b|\bnc\b", text):
        return "No Contest"
    if re.search(r"\bdraw\b", text):
        return "Draw"
    if re.search(r"\b(dq|disqualification|disqualified)\b", text):
        return None
    if re.search(r"\b(t?ko|knockout|kotko)\b", text) or "ko/tko" in text:
        return "KO/TKO"
    if re.search(r"\b(sub|submission)\b", text):
        return "Submission"
    if re.search(r"\b(dec|decision|unanimous|split|majority)\b", text):
        return "Decision"
    return None


def method_from_status(status: dict) -> str | None:
    """Best-effort method from whatever ESPN puts in a finished bout's status.
    (In late 2026 that is nothing: every finished bout says just "Final" —
    see method_from_details.)"""
    res = status.get("result") or {}
    return method_from_text(" ".join(str(x) for x in [
        res.get("name"), res.get("displayName"), res.get("shortDisplayName"),
        res.get("description"), (status.get("type") or {}).get("detail"),
        (status.get("type") or {}).get("shortDetail"),
    ] if x))


# ESPN's play-by-play for a bout (competition["details"]) ends with a line
# that names how it was won. Seen on the three finished cards saved in
# tests/_fixtures (40 bouts):
#   "Unofficial Winner Decision"    -> Decision
#   "Unofficial Winner Kotko"       -> KO/TKO
#   "Unofficial Winner Submission"  -> Submission
# The other lines ("Results", "Fight Over", "Round End", "Takedown",
# "Submission Attempt", "Knockdown", "Pause Reason Low Blow", …) describe the
# fight, not its result, so only lines with this prefix are read.
WINNER_DETAIL = "Unofficial Winner "


def winner_lines(comp: dict) -> list[str]:
    """What the bout's "Unofficial Winner …" lines say, without the prefix."""
    said = []
    for d in comp.get("details") or []:
        kind = d.get("type") if isinstance(d, dict) else None
        text = kind.get("text") if isinstance(kind, dict) else None
        if isinstance(text, str) and text.startswith(WINNER_DETAIL):
            said.append(text[len(WINNER_DETAIL):])
    return said


def method_from_details(comp: dict) -> str | None:
    """How the bout ended, from its "Unofficial Winner …" play-by-play line.

    This is the only place the feed says KO vs submission. ESPN keeps just
    the newest ten lines, so the line can be missing — and one saved bout has
    two that disagree (Cavalcanti v Montague, UFC 335: "Submission" and
    "Kotko"). Nothing in the feed says which of the two is right, and a
    settled pick can't be undone, so lines that disagree name no method: the
    bout is stored as a finish of unknown type (method picks get their stake
    back; winner, round and distance picks still settle) and the run says
    which bout it was."""
    said = winner_lines(comp)
    methods = {method_from_text(text) for text in said}
    if len(methods) > 1:
        print(f"::warning title=UFC method not read::bout {comp.get('id')}: ESPN names more than one way it ended "
              f"({' / '.join(said)[:80]}) — method picks on it are refunded, not settled on a guess.")
        return None
    return methods.pop() if methods else None


def _cards_won(competitors: list[dict]) -> tuple[int, int, int] | None:
    """(judges' cards fighter A is ahead on, cards B is ahead on, number of
    cards) — None when the feed has no cards for the bout, or not three each.

    Each fighter of a bout that went to the judges carries
    linescores[0].linescores = one total per judge, in the same judge order
    for both."""
    cards = []
    for c in competitors:
        total = (c.get("linescores") or [{}])[0] or {}
        cards.append([j.get("value") for j in total.get("linescores") or []])
    a, b = cards
    if len(a) < 3 or len(a) != len(b) or not all(isinstance(x, (int, float)) for x in a + b):
        return None
    return sum(1 for x, y in zip(a, b) if x > y), sum(1 for x, y in zip(a, b) if y > x), len(a)


def judges_scored_a_draw(competitors: list[dict]) -> bool:
    """True when the judges' cards are in the feed and nobody won on them.
    Only used to tell a draw from a no contest once a bout has no winner.

    A fighter needs two of three cards to win; 28-28, 28-28, 29-27
    (Medić v Holland, UFC 334) is a majority draw."""
    won = _cards_won(competitors)
    return won is not None and won[0] * 2 <= won[2] and won[1] * 2 <= won[2]


def judges_named_a_winner(competitors: list[dict]) -> bool:
    """True when the judges' cards are in the feed and one fighter is ahead
    on most of them."""
    won = _cards_won(competitors)
    return won is not None and not (won[0] * 2 <= won[2] and won[1] * 2 <= won[2])


_diag_printed = False


def parse_bout(comp: dict, idx: int, event_over: bool = False) -> dict | None:
    """One bout. event_over = the card started more than 12 hours ago, so
    nothing on it is still going on or waiting for an announcement."""
    global _diag_printed
    competitors = sorted(comp.get("competitors", []), key=lambda c: c.get("order", 0))
    if len(competitors) != 2:
        return None
    fighters = []
    for c in competitors:
        ath = c.get("athlete") or {}
        country, flag = country_flag(ath)
        record = next((r.get("summary", "") for r in c.get("records", [])
                       if r.get("type") == "total" or r.get("abbreviation") == "TOT"), "")
        fighters.append({
            "name": ath.get("displayName") or ath.get("fullName") or "TBA",
            "country": country,
            "flag": flag,
            "record": record,
            "profile": "",
        })
        # ESPN's own number for this athlete. It stays the same when ESPN
        # changes how the name is written, so it — not the name — says who
        # this is the next time the card is read (scraper/fight_identity.py).
        if c.get("id"):
            fighters[-1]["source_id"] = str(c["id"])

    status = comp.get("status") or {}
    stype = status.get("type") or {}
    result = None
    if re.search(r"CANCEL|POSTPON", str(stype.get("name") or "").upper()):
        # Called off. Once the card is over the bout can't happen on it any
        # more: refund every pick. Looked at before "completed" because ESPN
        # marks a cancelled game completed in other sports. (Written from
        # ESPN's status names there, STATUS_CANCELED / STATUS_POSTPONED — no
        # called-off UFC bout has been seen in the feed yet; ESPN usually
        # just takes the bout off the card.)
        if event_over:
            result = dict(CANCELLED)
    elif stype.get("completed") and all(c.get("winner") for c in competitors):
        # Both fighters flagged as the winner: a mistake in the feed. No
        # result until ESPN puts it right (picks wait; nothing is refunded).
        print(f"::warning title=UFC bout has two winners::bout {comp.get('id')}, {fighters[0]['name']} v "
              f"{fighters[1]['name']}: ESPN flags both fighters as the winner — no result written; picks wait.")
    elif stype.get("completed"):
        winner = next((("a", "b")[i] for i, c in enumerate(competitors) if c.get("winner")), None)
        # The play-by-play line is the one place ESPN names the method today;
        # the status text is where it used to be.
        stated = method_from_details(comp) or method_from_status(status)
        method = stated
        # The final round + clock tell us whether it went the distance
        # (last round, 5:00) or ended early, whatever else is missing.
        sched = ((comp.get("format") or {}).get("regulation") or {}).get("periods") or 3
        period = status.get("period") or 0
        clock = status.get("clock") or 0
        went_distance = period >= sched and clock >= 299
        if method is None and went_distance:
            method = "Decision"
        if method in ("KO/TKO", "Submission"):
            finish = True                      # even at 4:59 of the last round
        elif method == "Decision":
            finish = False                     # even a technical decision: it went to the judges
        else:
            finish = not went_distance if period else None

        if method in ("Draw", "No Contest"):
            # Said in so many words. 'draw' is the winner the database refunds
            # every pick for, a No Contest included.
            result = {"winner": "draw", "method": method, "round": period or None, "finish": finish}
        elif winner:
            result = {
                "winner": winner,
                "method": method,                      # None = finish of unknown type
                "round": None if method == "Decision" or not period else period,
                "finish": finish,
            }
        elif event_over and (stated or winner_lines(comp) or judges_named_a_winner(competitors)):
            # No winner flag, but the feed itself says somebody won: a
            # winner line, a method in the status, or judges' cards with one
            # fighter ahead. Both real bouts nobody won have none of these.
            # The flag is what's missing, so wait for it rather than refund
            # — a refund can't be taken back if the flag turns up later, and
            # a bout that never gets one is refunded by the database's expiry
            # sweep (fight_expired in supabase/setup.sql).
            print(f"::warning title=UFC bout has no winner::bout {comp.get('id')}, {fighters[0]['name']} v "
                  f"{fighters[1]['name']}: ESPN shows it finished and names how it was won or scored, but flags "
                  f"neither fighter as the winner — no result written; picks wait.")
        elif event_over:
            # Finished, and ESPN names no winner: nobody won, so every pick
            # gets its stake back. Only once the whole card is long over —
            # for a minute or two after the final bell a bout is "Final" with
            # no winner YET, the extra results runs happen during the card,
            # and a refund can't be taken back.
            # Level judges' cards make it a draw (Medić v Holland, UFC 334).
            # Anything else is filed as a No Contest: stopped with no winner
            # (Hooper v Padilla, UFC 335: two low-blow pauses, over at 1:28 of
            # round 2, no cards) or a result that was taken back.
            result = {"winner": "draw", "method": "Draw" if judges_scored_a_draw(competitors) else "No Contest",
                      "round": period or None, "finish": finish}
        if not _diag_printed:
            # Shows up as an annotation on the GitHub Actions run, so the
            # result format can be checked without downloading logs.
            snippet = json.dumps({"status": status, "winners": [c.get("winner") for c in competitors]})[:900]
            print(f"::notice title=ESPN finished-bout sample::{snippet}")
            _diag_printed = True

    rounds = ((comp.get("format") or {}).get("regulation") or {}).get("periods")
    bout = {
        "id": idx,
        "label": weight_label(comp) + (" (5 rds)" if rounds == 5 else ""),
        "discipline": "mma",
        "fighter_a": fighters[0],
        "fighter_b": fighters[1],
        "result": result,
    }
    if comp.get("id"):
        bout["source_id"] = str(comp["id"])     # ESPN's number for this bout
    return bout


EARLY_BOUT_HOURS = 6


def earliest_start(ev: dict, listed: datetime, comps: list[dict]) -> datetime:
    """When picks on the card close: ESPN's start for the event, or the
    start of its first bout if ESPN lists that earlier. (UFC Fight Night on
    5 December 2026: the event at 15:00 UTC, its first prelims at 14:50.)
    A bout more than EARLY_BOUT_HOURS before the event is taken for a
    mistake in the feed: that one bout's time is not used (and reported),
    the other bouts' times still are. So is a bout time without a time zone."""
    first = listed
    for c in comps:
        try:
            t = parse_iso(c.get("startDate") or c.get("date") or "")
        except (AttributeError, TypeError, ValueError):
            continue
        if t.tzinfo is None or listed.tzinfo is None:
            # A time without a time zone could be any hour of a 26-hour
            # range: it can't tell when the card starts.
            print(f"::warning title=UFC start time not used::{ev.get('name')}: a bout is listed at "
                  f"{c.get('startDate') or c.get('date')} with no time zone; that time is not used for when "
                  f"picks close.")
            continue
        if (listed - t).total_seconds() > EARLY_BOUT_HOURS * 3600:
            print(f"::warning title=UFC start time not used::{ev.get('name')}: a bout is listed at "
                  f"{t.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC, more than {EARLY_BOUT_HOURS} hours before the "
                  f"card ({listed.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC); that time is not used for when "
                  f"picks close.")
            continue
        first = min(first, t)
    return first


def parse_event(ev: dict) -> dict | None:
    comps = ev.get("competitions", [])
    # ESPN lists the card from the bottom up: early prelims first, and within
    # each part of the card the bigger bouts later, the main event last. The
    # site shows it top down (main event first, co-main second, …), so the
    # list is turned round: latest start first, and on the same start the
    # bout ESPN lists later comes first.
    comps = [c for _i, c in sorted(enumerate(comps), reverse=True,
                                   key=lambda p: (p[1].get("startDate") or p[1].get("date") or "", p[0]))]
    listed = parse_iso(ev["date"])
    start = earliest_start(ev, listed, comps)
    # "Long over" by the clock alone, not by ESPN's word: the event turns
    # "Final" the moment its last bout does, before that bout's winner is in.
    # Counted from ESPN's time for the event, NOT from an earlier first bout
    # (`start`): once a card is long over, a bout with no winner flag is
    # settled as a draw and a cancelled one is refunded, and neither can be
    # undone. Picks close early; "it's over" is only decided late.
    long_over = (datetime.now(timezone.utc) - max(start, listed)).total_seconds() > 12 * 3600
    fights = [b for i, c in enumerate(comps) if (b := parse_bout(c, i + 1, event_over=long_over))]
    if not fights:
        return None

    full = ev.get("name", "UFC Event")
    name, _, subtitle = full.partition(":")
    # Main event = the bout matching the headline names, else the top bout.
    # ESPN writes the headline both ways: "Oliveira vs. Lopes" and "Adesanya vs Kopylov".
    headline = [w.strip().lower() for w in re.split(r"\s+vs\.?\s+", subtitle.strip(), flags=re.I)]
    if len(headline) != 2 or not all(headline):
        headline = []
    main_idx = 0
    for i, f in enumerate(fights):
        a, b = f["fighter_a"]["name"].lower(), f["fighter_b"]["name"].lower()
        if len(headline) == 2 and any(headline[0] in x for x in (a, b)) and any(headline[1] in x for x in (a, b)):
            main_idx = i
            break
    fights.insert(0, fights.pop(main_idx))
    for i, f in enumerate(fights):
        f["id"] = i + 1
    fights[0]["main_event"] = True

    venue = (ev.get("venues") or [None])[0] or (comps[0].get("venue") if comps else None) or {}
    addr = venue.get("address") or {}
    place = ", ".join(x for x in [venue.get("fullName"), addr.get("city"), addr.get("country") or addr.get("state")] if x)
    # Over = ESPN says so, or it started more than 12 hours ago
    completed = bool(((ev.get("status") or {}).get("type") or {}).get("completed")) or long_over

    return {
        "name": name.strip(),
        "subtitle": subtitle.strip(),
        "date": listed.astimezone(EASTERN).date().isoformat(),
        "start": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),  # betting locks here
        "venue": place,
        "url": next((l.get("href") for l in ev.get("links", []) if l.get("href")), ""),
        # ESPN's number for this event: every Fight Night is called "UFC
        # Fight Night", so the name can't say which card this is.
        "source_id": str(ev.get("id") or ""),
        "status": "completed" if completed else "upcoming",
        "promotion": "UFC",
        "fight_count": len(fights),
        "fights": fights,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="data", help="Output directory")
    parser.add_argument("--max-upcoming", type=int, default=4)
    parser.add_argument("--max-completed", type=int, default=2)
    parser.add_argument("--enrich", action="store_true", help="(no-op; ESPN already includes records/countries)")
    args = parser.parse_args()

    print("=== Pick A Fight UFC Scraper (ESPN feed) ===")
    cal = get_calendar()
    if not cal:
        print("[!] Could not load the UFC calendar from ESPN.", file=sys.stderr)
        sys.exit(1)

    now = datetime.now(timezone.utc)
    # An event counts as "upcoming" until ~12h after its listed start
    still_to_come = [c for c in cal if (c["start"] - now).total_seconds() > -12 * 3600]
    upcoming = still_to_come[: args.max_upcoming]
    completed = [c for c in cal if (c["start"] - now).total_seconds() <= -12 * 3600][-args.max_completed:][::-1]

    # The cards as the previous run saved them. Every card read below is
    # merged with its saved self: a bout keeps its fight key and which
    # fighter is "A" even when ESPN lists the corners the other way round,
    # a result we already had is not lost, and a sportsbook line set by
    # scraper/market_odds.py on the daily run survives the runs in between.
    # No saved file, or an unreadable one: every bout is simply new.
    out_dir = Path(args.out)
    out_file = out_dir / "ufc_events.json"
    saved = fight_identity.load_saved(out_file, "UFC") or []
    keys_in_use = fight_identity.keys_in(saved) | fight_identity.keys_in(
        fight_identity.load_saved(out_dir / "events.json", "ONE"))
    # Keys of cancelled bouts whose card has left a data file. They are not
    # given to another bout (fight_identity.retire_keys says why).
    retired = fight_identity.load_retired(out_file)
    retired_anywhere = {**fight_identity.load_retired(out_dir / "events.json"), **retired}
    saved_by_id = {fight_identity.event_id(ev): ev for ev in saved if fight_identity.event_id(ev)}

    # A fight's key lives in this file, with the fight. A card that left the
    # file for a run would come back as a new card, and any bout whose names
    # or corners had changed since it was first seen would come back under
    # another key, leaving its picks behind. So a card we have stays in the
    # file until 14 days after it is over:
    #   * a card still to come is read on every run, also when newly
    #     announced cards have pushed it out of the first --max-upcoming
    #     (this is what took UFC 335 out of the file for a run in November);
    #   * a card ESPN gives no answer for in this run stays as it was saved;
    #   * a card ESPN's calendar no longer lists, and a finished card that
    #     newer ones have pushed out of the last --max-completed, stay too
    #     (see "Every saved card the list above didn't cover", below).
    # Cards we don't have yet are still only taken from the first few.
    pushed_out = [c for c in still_to_come[args.max_upcoming:] if c["id"] in saved_by_id]

    # Every event ESPN's calendar lists right now, by ESPN's event number.
    listed_now = {c["id"] for c in cal if c["id"]}
    moved = []      # saved cards found again under a new event number in this run

    results = []
    read = 0        # cards actually read from ESPN in this run

    def read_card(entry: dict) -> tuple[dict | None, bool, bool]:
        """Ask ESPN for one card and merge it with its saved self. Returns
        (the card or None, did ESPN list the event, did ESPN answer)."""
        ev, answered = look_up(entry)
        parsed = parse_event(ev) if ev else None
        if not parsed:
            return None, bool(ev), answered
        old = fight_identity.find_event(parsed, saved)
        if not old:
            # Not found by ESPN's event number. Before taking it for a
            # new card: is it a saved card that ESPN has given a new number?
            old = fight_identity.find_moved_event(
                parsed, saved, listed_now | {fight_identity.event_id(m) for m in moved}, ids_follow_spelling=False)
            if old:
                moved.append(old)
                fight_identity.say_moved("UFC", parsed, old)
        if old:
            # Counted before merging — merging copies in results we already had
            page_total = len(parsed["fights"])
            page_with_result = sum(1 for f in parsed["fights"] if f.get("result"))
            # ids_follow_spelling=False: ESPN's athlete numbers never
            # change, so two different numbers are two different people.
            report = fight_identity.merge_card(parsed, old, ids_follow_spelling=False)
            fight_identity.say_what_changed(report, "UFC", parsed["name"])
            # A card whose start has passed stays closed whatever ESPN says now.
            start_time.settle(parsed, old, now, "UFC")
            # Saved, but not in the feed this run: they stay on the card,
            # marked "off the card for now", and are only cancelled when
            # that is certain (scraper/off_card.py).
            off_card.keep_on_card(parsed, report["unseen"])
            off_card.after_reading(parsed, report, now, card_phase(parsed.get("start"), now, ev.get("date")), "UFC",
                                   page_total, page_with_result, ids_follow_spelling=False)
            parsed["fight_count"] = len(parsed["fights"])
        done = sum(1 for f in parsed["fights"] if f["result"])
        print(f"  -> {parsed['fight_count']} fights, {parsed['status']}, {done} results")
        return parsed, True, True

    for entry in upcoming + pushed_out + completed:
        print(f"\n  {entry['label']} ({entry['start'].date()})")
        parsed, found, _answered = read_card(entry)
        if not parsed:
            print("  -> no bouts listed yet, skipping" if found else "  -> not found on scoreboard, skipping")
            old = saved_by_id.get(entry["id"])
            if old:
                # We have this card and ESPN didn't give it to us this once.
                # Keep it exactly as saved; the next run reads it again.
                print("  [not read, keeping saved card]")
                print(f"::warning title=UFC card not updated::{old.get('name')} ({old.get('date')}): ESPN gave "
                      f"{'no bouts' if found else 'no answer'} for this card in this run — the card saved earlier is "
                      f"shown unchanged.")
                old.pop("unlisted", None)       # it is on ESPN's calendar (again)
                results.append(old)
            continue
        read += 1
        results.append(parsed)

    # Every saved card the list above didn't cover. None of them is dropped
    # before its time:
    #   * a finished card stays for 14 days after its start, however many
    #     newer cards have finished since (with --max-completed 2 a card used
    #     to leave after two more — UFC 334 left with Medić v Holland still
    #     without a result). It is read again on every run for those 14 days,
    #     so a late result or a corrected one reaches the file;
    #   * a card that hasn't started and is gone from ESPN's calendar is kept
    #     and looked for on the scoreboard of its day. Found there: nothing
    #     happened. ESPN answers and it is not there: counted, and after
    #     enough such runs the card is declared cancelled
    #     (off_card.not_listed). No answer from ESPN: kept exactly as saved,
    #     nothing counted. From its start time on nothing is counted either —
    #     a card is not called off by this scraper once it should be under way.
    in_the_file = {fight_identity.event_id(ev) for ev in results} | {fight_identity.event_id(m) for m in moved}
    without_number = {c["label"] for c in cal if not c["id"]}
    for old in saved:
        if fight_identity.event_id(old) in in_the_file:
            continue
        try:
            start = parse_iso(old.get("start") or "")
        except (AttributeError, TypeError, ValueError):
            continue        # saved without a readable start time: can't be looked up or aged
        title = old.get("name") or ""
        if old.get("subtitle"):
            title += f": {old['subtitle']}"
        entry = {"label": title, "start": start, "id": fight_identity.event_id(old)}
        if start <= now:
            if (now - start).total_seconds() > off_card.KEEP_DAYS * 86400:
                continue    # more than 14 days old: leaves the file
            # Read again on every run while it is in the file, also once every
            # bout has its result: ESPN corrects results now and then, and the
            # database settles picks again on a correction that comes within
            # 14 days of the fight. Usually the last --max-completed cards
            # above cover those 14 days; this costs one request more per run
            # only when there were more cards in that time.
            print(f"\n  [finished in the last 14 days, read again] {title} ({old.get('date')})")
            parsed, _found, _answered = read_card(entry)
            if parsed:
                read += 1
            results.append(parsed or old)
            continue
        if entry["id"] in listed_now or title in without_number:
            results.append(old)         # on the calendar after all (listed without its number): kept as saved
            continue
        print(f"\n  [not on ESPN's calendar] {title} ({old.get('date')}) — asking the scoreboard of its day")
        parsed, found, answered = read_card(entry)
        if parsed:
            read += 1
            results.append(parsed)
            print(f"::warning title=UFC card not on the calendar::{parsed.get('name')} ({parsed.get('date')}) is not on "
                  f"ESPN's calendar any more, but the scoreboard of its day still shows the card. It stays on the "
                  f"site and keeps taking picks. If the event was called off, its picks are refunded once the "
                  f"scoreboard drops it too, or 10 days after its date.")
        else:
            if answered and not found:
                off_card.not_listed(old, now, "UFC", "ESPN's calendar")
            else:
                print("  [no answer, keeping saved card]")
                print(f"::warning title=UFC card not updated::{title} ({old.get('date')}) is not on ESPN's calendar any "
                      f"more, and ESPN gave {'no bouts' if found else 'no answer'} for its day in this run — so this run "
                      f"can't tell whether the card is off. It is kept exactly as saved; nothing is counted against it.")
            results.append(old)

    # When ESPN gave us nothing at all, the run must still end red, and the
    # file stays untouched (cards kept as saved don't count as read).
    if not read:
        print("\n[!] Scraped 0 UFC events — keeping previous data/ufc_events.json.", file=sys.stderr)
        sys.exit(1)

    # Bouts seen for the first time get their fight key here, once. Every
    # other bout already carries the key it was given when it was first seen.
    fight_identity.give_first_keys(results, "UFC", keys_in_use, retired=retired_anywhere)

    out_dir.mkdir(parents=True, exist_ok=True)
    output = {
        "scraped_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "espn.com",
        "promotion": "UFC",
        "event_count": len(results),
        "events": results,
    }
    # Cancelled bouts that leave the file with this run: their keys are kept
    # on a list in the file, so no later bout is given one of them.
    retired = fight_identity.retire_keys(saved, results, retired, now.date())
    if retired:
        output["retired_keys"] = retired
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    print(f"\n✓ Wrote {len(results)} UFC events to {out_file}")
    print(f"::notice title=UFC scrape::{len(results)} events: " + "; ".join(
        f"{e['name']} {e['date']} {e['status']} {e['fight_count']} bouts, "
        f"{sum(1 for f in e['fights'] if f['result'])} results" for e in results))


if __name__ == "__main__":
    main()
