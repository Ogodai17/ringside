"""
Discord feed — posts upcoming cards and settled results to Discord.

Feed only: it never takes picks from Discord. Its job is to put the week's
fights (and the robbery meter after decisions) in front of MMA servers with
a link back to the site.

Runs inside the daily GitHub Actions job once the fresh data has been saved
and picks have been settled, so it only ever reads the repo's own data
files. Posting goes through Discord *webhooks* — a server admin makes one in
Server Settings → Integrations → Webhooks and you paste the URL into the
DISCORD_WEBHOOKS repository secret (one per line or comma-separated). No bot
application or hosting needed.

What gets posted (a webhook gets at most one message of each kind per run,
so a run never spams):
  • "This week's cards" — every event starting within WINDOW_DAYS that
    hasn't been announced yet: date, venue, headline bouts with odds, and
    links to the preview page and the pick page.
  • "Results" — every event that has finished and has results in the data:
    winners, method and round for the main card. If the scorecard database
    is configured, decisions get the fan verdict: "Fans say robbery · 72%".

What has been posted is remembered in data/discord_feed_state.json, which
the workflow commits. The memory is kept per webhook:

  • If one server's webhook fails, only that webhook gets the post again on
    the next run. The ones that already have it never get it twice.
  • An event is remembered by where it comes from (its onefc.com page, its
    ESPN event number), not by its title, so renaming an event neither posts
    it twice nor hides the next event with the same name. Only an event
    whose link is missing or written in a way the feed does not know is
    remembered by its title and day (see event_source).
  • A webhook is written down only as a 12-character fingerprint (see
    webhook_fingerprint), never as its address: the file is public.
  • A webhook you add later gets this week's cards on its first run (one
    message), but no results from before it was added.
  • A webhook you remove from the secret is simply forgotten.
  • Entries older than 90 days are dropped.

When the run goes red (exit code 1):
  • a post reached no webhook at all this run, or
  • one webhook has failed FAILED_RUNS_BEFORE_RED runs in a row (it was
    probably deleted on the Discord side and needs replacing), or
  • the memory file can't be read (nothing is posted then, rather than
    posting everything again).
One webhook missing one post stays green with a yellow warning: it is
retried on the next run by itself.

Usage:
  python scraper/discord_feed.py                # post (needs DISCORD_WEBHOOKS)
  python scraper/discord_feed.py --dry-run      # print what would be posted
  python scraper/discord_feed.py --today 2026-10-31   # pretend it's that day
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))

import off_card  # noqa: E402  (which bouts are really on a card right now)
import site_config  # noqa: E402
from generate_previews import slugify  # noqa: E402
from fight_identity import key_of  # noqa: E402  (a fight's saved key; never worked out from names here)

DATA_FILES = (("events.json", "ONE"), ("ufc_events.json", "UFC"))
STATE_PATH = ROOT / "data" / "discord_feed_state.json"

WINDOW_DAYS = 7          # announce cards starting within this many days
RESULTS_MAX_AGE_DAYS = 4 # post results only for events this recent
MAX_BOUTS_CARD = 6       # bouts listed per event in the cards post
MAX_BOUTS_RESULTS = 6    # bouts listed per event in the results post
FAN_MIN = 10             # fan cards needed before calling a robbery (same as the site)
ROBBERY_SHARE = 0.6      # share of fans backing the loser = robbery (same as the site)
SPLIT_SHARE = 0.4        # 40–60% = split room

KEEP_DAYS = 90               # forget what was posted longer ago than this
RESCHEDULE_SLACK_DAYS = 14   # an announced card may be moved this much later and still be "the same card"
FAILED_RUNS_BEFORE_RED = 3   # one webhook failing this many runs in a row turns the run red
# Discord answers "slow down" (HTTP 429) with how long to wait. A wait this
# short is honoured on the spot; anything longer is left for the next run, so
# the job never sits waiting. RATE_LIMIT_BUDGET caps all waits in one run.
RATE_LIMIT_MAX_WAIT = 5.0
RATE_LIMIT_BUDGET = 15.0
TIMEOUT = 20                 # seconds per request to a webhook

ABOUT = ("Memory of the Discord feed (scraper/discord_feed.py), so nothing is posted twice. 'sent' lists every "
         "announcement and the webhooks that have it; 'everyone' marks one posted before the memory was kept per "
         "webhook (that began at 'per_webhook_since'; a webhook added later still gets such a card if it has not "
         "started). A webhook appears only as a fingerprint, never as its address. 'posted' is the older list by "
         "event title, kept until its entries are 90 days old. To post something again, delete its entry from "
         "'sent' (and from 'posted' if it is there too). More in SETUP.md under 'Discord feed'.")

USERNAME = "Pick A Fight"
COLOR_CARDS = 0xE8403C   # site red
COLOR_RESULTS = 0x2E7D32


# ---------- data ----------

def load_events() -> list[dict]:
    events = []
    for name, default_promo in DATA_FILES:
        p = ROOT / "data" / name
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for ev in data.get("events", []):
            ev = dict(ev)
            ev["promotion"] = ev.get("promotion") or data.get("promotion") or default_promo
            events.append(ev)
    return events


def event_title(ev: dict) -> str:
    name, sub = ev.get("name", "Event"), ev.get("subtitle", "")
    return f"{name}: {sub}" if sub else name


def event_slug(ev: dict) -> str:
    return slugify(event_title(ev))


def event_day(ev: dict) -> date | None:
    try:
        return date.fromisoformat(ev.get("date", "")[:10])
    except ValueError:
        return None


# The two kinds of address the feed knows an event by. Both are written out
# in full on purpose: an address in any other shape is NOT guessed at (see
# event_source).
ESPN_EVENT_LINK = re.compile(r"^https?://(?:[a-z0-9-]+\.)*espn\.com/mma/fightcenter/_/id/(\d+)(?=$|[/?#])", re.I)
ONE_EVENT_LINK = re.compile(r"^https?://(?:[a-z0-9-]+\.)*onefc\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?events/"
                            r"([a-z0-9][a-z0-9-]*)/?(?=$|[?#])", re.I)


def event_source(ev: dict) -> str:
    """A name for the event that stays the same when its title changes: where
    it comes from. ONE gives every event its own page on onefc.com, ESPN
    gives every UFC event a number; both keep them when the event is renamed
    or its headline bout changes.

    Looked for in this order:
      0. The id the card was first saved under, when the source has since
         moved it ("first_source_id"): a moved card stays the same event.
      1. ESPN's own number for a UFC event, when the scraper saved it with
         the event ("source_id"). Then the link does not matter at all.
      2. The number in an ESPN fight-centre link, .../mma/fightcenter/_/id/
         <number> (ESPN writes it with and without "/league/ufc" on the end).
      3. The page name in a onefc.com link, .../events/<page name>/.
      4. Anything else — no link, or a link written in a way this feed has
         never seen: the event's title and day.

    Step 4 is deliberately not clever. A link in an unknown shape might be
    the same for every event (a general "fight centre" page, say). Filing
    events under such a link would make every later event look "already
    posted", and the feed would go quiet without any error. Title and day
    can at worst post a renamed event once more; they can never hide one."""
    promotion = str(ev.get("promotion") or "").upper()
    # A card the source moved to a new address or number keeps the one it
    # was first saved under (scraper/fight_identity.keep_first_id): it is
    # still the same event, already announced under that name.
    first = ev.get("first_source_id")
    first = str(first).strip().lower() if isinstance(first, (str, int)) else ""
    if promotion == "UFC" and first.isdigit():
        return "espn:" + first
    if promotion == "ONE" and re.fullmatch(r"[a-z0-9][a-z0-9-]*", first):
        return "one:" + first
    saved = ev.get("source_id")
    if promotion == "UFC" and isinstance(saved, (str, int)) and str(saved).strip().isdigit():
        return "espn:" + str(saved).strip()
    url = ev.get("url")
    url = url.strip() if isinstance(url, str) else ""
    m = ESPN_EVENT_LINK.match(url)
    if m:
        return "espn:" + m.group(1)
    m = ONE_EVENT_LINK.match(url)
    if m:
        return "one:" + m.group(1).lower()
    return f"title:{event_slug(ev)}@{str(ev.get('date') or '')[:10]}"


def item_key(kind: str, ev: dict) -> str:
    """kind is "card" or "results"."""
    return f"{kind}:{event_source(ev)}"


# ---------- memory (data/discord_feed_state.json) ----------
#
# {
#   "sent":     {"results:espn:600061401": {"title": "UFC 335: …", "at": "<first delivered>",
#                                           "to": {"<webhook fingerprint>": "<when>"}},
#                "card:one:onefightnight50": {"title": …, "at": …, "everyone": true}},
#   "webhooks": {"<fingerprint>": {"first_seen": "<when>", "failed_runs": 0}},
#   "per_webhook_since": "<when this feed first ran>",   ← webhooks first seen later are "added later"
#   "posted":   {"card:<title slug>": "<when>"}     ← the old list; read, never added to
# }

class StateUnreadable(Exception):
    pass


def empty_state() -> dict:
    return {"_about": ABOUT, "version": 2, "posted": {}, "sent": {}, "webhooks": {}}


def load_state() -> tuple[dict, bool]:
    """The memory file, in today's shape whatever shape it was saved in, and
    whether it was still the old feed's file (a plain list by event title,
    no 'sent' part yet) — see honour_old_list for why that matters.

    Raises StateUnreadable if the file is there but can't be understood.
    Treating that as "nothing was ever posted" would post a week of cards
    and results all over again."""
    state = empty_state()
    if not STATE_PATH.exists():
        return state, False
    try:
        saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        raise StateUnreadable(str(e)) from e
    if not isinstance(saved, dict) or not all(isinstance(saved.get(k, {}), dict) for k in ("posted", "sent", "webhooks")):
        raise StateUnreadable("it is not laid out the way this feed writes it")
    if not all(isinstance(v, dict) for k in ("sent", "webhooks") for v in saved.get(k, {}).values()):
        raise StateUnreadable("an entry under 'sent' or 'webhooks' is not laid out the way this feed writes it")
    from_old_feed = "sent" not in saved
    state.update(saved)
    state["_about"], state["version"] = ABOUT, 2
    for k in ("posted", "sent", "webhooks"):
        state[k] = dict(state.get(k) or {})
    return state, from_old_feed


def state_text(state: dict) -> str:
    return json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def save_state(state: dict) -> None:
    """Written to a second file and swapped in, so the job being stopped
    half-way can never leave half a file behind."""
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
    tmp.write_text(state_text(state), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def old_entry_fits(kind: str, ev: dict, stamp: str, moved_later: bool = True) -> bool:
    """Could this line of the old by-title list be about this event?

    Titles repeat ("UFC Fight Night"), so the dates have to agree as well: a
    card was announced at most WINDOW_DAYS before the event, results within
    RESULTS_MAX_AGE_DAYS after it. With `moved_later`, a card line may also
    be up to RESCHEDULE_SLACK_DAYS older than that: the event was announced
    and then moved to a later day. If a date can't be read, believe the
    list: posting twice is the mistake this guards against."""
    d = event_day(ev)
    try:
        posted = date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return True
    if not d:
        return True
    days_before_event = (d - posted).days
    if kind == "card":
        return -1 <= days_before_event <= WINDOW_DAYS + (RESCHEDULE_SLACK_DAYS if moved_later else 0)
    return -(RESULTS_MAX_AGE_DAYS + 2) <= days_before_event <= 1


def old_entry(state: dict, kind: str, ev: dict, moved_later: bool = False) -> str | None:
    """When the old by-title list says this was posted, else None."""
    old = state.get("posted")
    if not isinstance(old, dict):
        return None
    stamp = old.get(f"{kind}:{event_slug(ev)}")
    return stamp if isinstance(stamp, str) and old_entry_fits(kind, ev, stamp, moved_later) else None


def honour_old_list(state: dict, events: list[dict], today: date, first_run: bool) -> None:
    """Before the memory was kept per webhook, the file was a plain list of
    "card:<event title>" lines. Whatever that list says was posted is copied
    into the new memory as sent to everyone — under the event's source, so a
    later rename can't bring it back. Nothing already posted is posted again.

    How far a line is believed depends on when it is read:

      * On the first run with the old file (`first_run`), a card line also
        counts for an event that was announced and then moved up to two
        weeks later — but only for an event that has started or is due for
        its announcement today. Those are the events the old feed can
        really have announced.
      * An event further in the future is left alone. The old feed never
        announced anything more than a week ahead, so a line with its title
        is about an earlier event of the same name ("UFC Fight Night" is
        every Fight Night's title until its headliner is known). Marking it
        as sent now would keep its real announcement from ever going out.
      * On every later run the dates have to fit exactly: by then everything
        the old feed announced has its own entry from the first run."""
    for ev in events:
        d = event_day(ev)
        not_far_off = d is None or (d - today).days <= WINDOW_DAYS
        for kind in ("card", "results"):
            key = item_key(kind, ev)
            if key in state["sent"]:
                continue
            stamp = old_entry(state, kind, ev, moved_later=first_run and not_far_off)
            if stamp:
                state["sent"][key] = {"title": event_title(ev), "at": stamp, "everyone": True}


def posted_anywhere(state: dict, kind: str, ev: dict) -> bool:
    sent = state.get("sent")
    return (isinstance(sent, dict) and item_key(kind, ev) in sent) or old_entry(state, kind, ev) is not None


def owed(state: dict, kind: str, ev: dict, fingerprint: str) -> bool:
    """Does this webhook still have to get this card / these results?"""
    rec = state["sent"].get(item_key(kind, ev))
    if rec is None:
        return old_entry(state, kind, ev) is None      # never posted anywhere
    if fingerprint in rec.get("to", {}):
        return False
    first_seen = (state["webhooks"].get(fingerprint) or {}).get("first_seen", "")
    if rec.get("everyone"):
        # Posted by the old feed, to every webhook there was. A webhook that
        # was already here when this feed took over has it. One added after
        # that does not, and a card that hasn't started is still news to it.
        since = state.get("per_webhook_since")
        return kind == "card" and isinstance(since, str) and bool(since) and first_seen > since
    if kind == "card":
        return True       # a card that hasn't started is still news, also to a webhook added since
    # Results: only for a webhook that was already here when they first went
    # out (it failed then). One added afterwards doesn't get old results.
    return bool(first_seen) and first_seen <= rec.get("at", "")


def remember(state: dict, kind: str, ev: dict, fingerprint: str, stamp: str) -> None:
    rec = state["sent"].setdefault(item_key(kind, ev), {"at": stamp, "to": {}})
    rec["title"] = event_title(ev)
    rec.setdefault("to", {})[fingerprint] = stamp


def forget_old_entries(state: dict, now: datetime) -> None:
    """Keep the file from growing forever: drop what is older than KEEP_DAYS."""
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat(timespec="seconds")
    state["posted"] = {k: v for k, v in state["posted"].items() if not isinstance(v, str) or v >= cutoff}
    state["sent"] = {k: v for k, v in state["sent"].items() if str(v.get("at", "")) >= cutoff}


# ---------- formatting ----------

def fmt_date(d: date | None) -> str:
    return d.strftime("%a %b %-d") if d else "TBA"


def bout_line(f: dict, with_odds: bool = True) -> str:
    """⭐ 🇹🇭 **A** (1.80) vs **B** (1.98) 🇹🇭 · *Bantamweight Muay Thai*

    Each fighter's odds sit right after their name, so nobody has to work out
    which number belongs to whom.
    """
    a, b = f.get("fighter_a", {}), f.get("fighter_b", {})
    odds = f.get("odds") or []
    show = with_odds and len(odds) == 2
    left = f"**{a.get('name', '?')}**" + (f" ({odds[0]:.2f})" if show else "")
    right = f"**{b.get('name', '?')}**" + (f" ({odds[1]:.2f})" if show else "")
    line = f"{a.get('flag', '')} {left} vs {right} {b.get('flag', '')}".strip()
    label = f.get("label")
    if label:
        line += f" · *{label}*"
    if f.get("main_event"):
        line = "⭐ " + line
    return line


def result_line(f: dict, verdict: dict | None) -> str:
    r = f.get("result") or {}
    a, b = f.get("fighter_a", {}), f.get("fighter_b", {})
    w = r.get("winner")
    if w == "a":
        who, loser = a.get("name", "?"), b.get("name", "?")
    elif w == "b":
        who, loser = b.get("name", "?"), a.get("name", "?")
    elif w == "void":
        return f"❌ {a.get('name', '?')} vs {b.get('name', '?')} — cancelled · picks refunded"
    else:
        what = "no contest" if "contest" in (r.get("method") or "").lower() else "draw"
        return f"🤝 {a.get('name', '?')} vs {b.get('name', '?')} — {what}"
    how = r.get("method") or ("finish" if r.get("finish") else "decision")
    rnd = f" R{int(r['round'])}" if r.get("round") else ""
    line = f"✅ **{who}** def. {loser} — {how}{rnd}"
    tag = robbery_tag(f, verdict)
    if tag:
        line += f"\n   {tag}"
    return line


def robbery_tag(f: dict, verdict: dict | None) -> str:
    """Mirror of the site's robbery(): decisions only, FAN_MIN cards, loser share."""
    r = f.get("result") or {}
    if not verdict or r.get("method") != "Decision" or r.get("winner") not in ("a", "b"):
        return ""
    n = sum(verdict.values())
    if n < FAN_MIN:
        return ""
    loser = "b" if r["winner"] == "a" else "a"
    share = verdict.get(loser, 0) / n
    name = (f["fighter_b"] if loser == "b" else f["fighter_a"]).get("name", "the other guy")
    if share >= ROBBERY_SHARE:
        return f"🚨 **Fans say robbery** · {share:.0%} of {n} scorecards had {name} winning"
    if share >= SPLIT_SHARE:
        return f"⚖️ Split room · {share:.0%} of {n} scorecards had {name} winning"
    return f"👍 Fans agree · {1 - share:.0%} of {n} scorecards"


def cards_embed(events: list[dict], site_url: str) -> dict:
    parts = []
    for ev in events:
        d = event_day(ev)
        slug = event_slug(ev)
        # Only bouts that are on the card: not the ones kept in the data file
        # after they were cancelled or while they are off the card for now.
        fights = off_card.on_the_card(ev)
        head = f"**{event_title(ev)}**\n{fmt_date(d)} · {ev.get('venue') or ev['promotion']} · {len(fights)} bouts"
        bouts = [bout_line(f) for f in fights[:MAX_BOUTS_CARD]]
        if len(fights) > MAX_BOUTS_CARD:
            bouts.append(f"…and {len(fights) - MAX_BOUTS_CARD} more")
        links = f"[Preview]({site_url}previews/{slug}.html) · [Pick this card]({site_url})"
        parts.append(head + "\n" + "\n".join(bouts) + "\n" + links)
    desc = "\n\n".join(parts)
    return {
        "title": "This week's fight cards",
        "url": site_url,
        "color": COLOR_CARDS,
        "description": clamp(desc, 4000),
        "footer": {"text": "Odds are decimal, from fighter records. Fake money, free to play. Start a league with your server."},
    }


def results_embed(events: list[dict], verdicts: dict[str, dict], site_url: str) -> dict:
    parts = []
    for ev in events:
        # (a cancelled bout that was listed again is on the card as a new
        # bout; its cancelled twin — "relisted" — isn't reported a second time)
        fights = [f for f in ev.get("fights", []) if f.get("result") and not f.get("relisted")]
        fights.sort(key=lambda f: (f["result"].get("winner") == "void"))  # cancelled bouts last
        head = f"**{event_title(ev)}** — results"
        lines = []
        for f in fights[:MAX_BOUTS_RESULTS]:
            lines.append(result_line(f, verdicts.get(key_of(ev["promotion"], ev.get("name", "Event"), f))))
        if len(fights) > MAX_BOUTS_RESULTS:
            lines.append(f"…and {len(fights) - MAX_BOUTS_RESULTS} more on the site")
        links = f"[Full card + People's Scorecard]({site_url}previews/{event_slug(ev)}.html)"
        parts.append(head + "\n" + "\n".join(lines) + "\n" + links)
    desc = "\n\n".join(parts)
    return {
        "title": "Results are in",
        "url": site_url,
        "color": COLOR_RESULTS,
        "description": clamp(desc, 4000),
        "footer": {"text": "Picks settled. Think the judges got one wrong? Score it on the People's Scorecard."},
    }


def clamp(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------- selection ----------

def one_per_source(events: list[dict]) -> list[dict]:
    """The same event listed twice is still one announcement.

    "The same event" means the same source AND the same title and day. Two
    listings that share a source but differ in title or day should not
    happen — but if they ever do, they may be two different events, and
    leaving one out would hide it without a trace. So both are kept and a
    yellow warning says so."""
    first: dict[str, tuple] = {}
    out = []
    for ev in events:
        src, what = event_source(ev), (event_title(ev), str(ev.get("date") or "")[:10])
        if src not in first:
            first[src] = what
        elif first[src] == what:
            continue                                   # listed twice: one announcement
        else:
            print(f"::warning title=Two events look like one to the Discord feed::\"{first[src][0]}\" "
                  f"({first[src][1]}) and \"{what[0]}\" ({what[1]}) both come from the same source ({src}). "
                  f"Both are posted rather than risk leaving one out. If they really are two different events, "
                  f"the feed can no longer tell this source's events apart — ask for help.")
        out.append(ev)
    return out


def due_cards(events: list[dict], today: date) -> list[dict]:
    """Cards worth announcing today, whether or not anyone has them yet."""
    out = []
    for ev in events:
        if ev.get("status") == "completed":
            continue
        d = event_day(ev)
        if not d or d < today or (d - today).days > WINDOW_DAYS:
            continue
        # Nothing to announce on a card with no bout on it right now: every
        # bout cancelled, or the whole card off the schedule (off_card.py).
        if not off_card.on_the_card(ev):
            continue
        out.append(ev)
    out.sort(key=lambda e: (e.get("date", ""), e.get("name", "")))
    return one_per_source(out)


def due_results(events: list[dict], today: date) -> list[dict]:
    """Results worth posting today, whether or not anyone has them yet."""
    out = []
    for ev in events:
        fights = ev.get("fights", [])
        if ev.get("status") != "completed" or not fights:
            continue
        d = event_day(ev)
        # Only fresh results: the first run after switching the feed on
        # shouldn't dump a month of old cards into the channel.
        if not d or (today - d).days > RESULTS_MAX_AGE_DAYS:
            continue
        with_result = sum(1 for f in fights if f.get("result"))
        # Wait until most of the card has settled so one early result doesn't post a half card.
        if with_result < max(1, len(fights) // 2):
            continue
        # A card on which nothing was fought (called off: every bout
        # cancelled) has no results to post.
        if not any(f.get("result") and not off_card.is_void(f) for f in fights):
            continue
        out.append(ev)
    out.sort(key=lambda e: (e.get("date", ""), e.get("name", "")))
    return one_per_source(out)


def pick_cards(events: list[dict], state: dict, today: date) -> list[dict]:
    """Cards due today that have not been posted anywhere yet."""
    return [ev for ev in due_cards(events, today) if not posted_anywhere(state, "card", ev)]


def pick_results(events: list[dict], state: dict, today: date) -> list[dict]:
    """Results due today that have not been posted anywhere yet."""
    return [ev for ev in due_results(events, today) if not posted_anywhere(state, "results", ev)]


def plan(state: dict, hooks: list["Hook"], cards: list[dict], results: list[dict]) -> list[tuple[str, list[dict], list["Hook"]]]:
    """Who gets what: [(kind, events, webhooks)].

    Webhooks that need the same events share one message. A webhook that
    missed something last run gets a message with just what it missed."""
    out = []
    for kind, due in (("card", cards), ("results", results)):
        groups: dict[tuple, list[Hook]] = {}
        for h in hooks:
            need = tuple(i for i, ev in enumerate(due) if owed(state, kind, ev, h.fingerprint))
            if need:
                groups.setdefault(need, []).append(h)
        for need, group in groups.items():
            out.append((kind, [due[i] for i in need], group))
    return out


# ---------- fan verdicts (optional, needs the scorecard database) ----------

def decision_keys(events: list[dict]) -> list[str]:
    """Fight keys of the bouts that went to a decision — the ones fans may
    have scored. The key is the one saved with the fight in the data file."""
    return [key_of(ev["promotion"], ev.get("name", "Event"), f)
            for ev in events for f in ev.get("fights", [])
            if (f.get("result") or {}).get("method") == "Decision"]


def fetch_verdicts(events: list[dict], cfg: dict) -> dict[str, dict]:
    """{fight_key: {"a": n, "b": n, "draw": n}} from fan_verdicts(); {} if no database."""
    try:
        api = site_config.db_api(cfg)
    except SystemExit:
        api = None
    if not api:
        return {}
    keys = decision_keys(events)
    out: dict[str, dict] = {}
    for i in range(0, len(keys), 100):
        chunk = keys[i:i + 100]
        h = {"apikey": api["key"], "Content-Type": "application/json"}
        if api["key"].startswith("eyJ"):
            h["Authorization"] = "Bearer " + api["key"]
        req = urllib.request.Request(api["url"] + "/rest/v1/rpc/fan_verdicts", method="POST",
                                     data=json.dumps({"p_fights": chunk}).encode(), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
            print(f"fan verdicts unavailable ({e}); posting results without the robbery meter")
            return {}
        for row in rows:
            out.setdefault(row["fight_key"], {})[row["winner"]] = int(row["n"])
    return out


# ---------- posting ----------

class Hook(NamedTuple):
    number: int          # which entry of the DISCORD_WEBHOOKS secret (1 = first), for messages
    url: str             # secret — never print or save it
    fingerprint: str     # safe to print and save


def webhook_fingerprint(url: str) -> str:
    """Twelve characters that stand for a webhook in the public memory file.

    A webhook address is a password: anyone who has it can post to that
    channel. The fingerprint is the first 12 characters of a SHA-256 hash of
    the address's secret part. It is safe to publish because it only works
    one way: the same address always gives the same fingerprint, but nobody
    can work the address back out of it. The only attack is to try addresses
    until one matches, and a Discord webhook's token is about 68 random
    characters — there are far too many to try. Twelve characters also keep
    far too little to rebuild a token from: a guess that happened to match
    the fingerprint would almost certainly still be the wrong token, and
    Discord would refuse it.

    The number and the token are taken from the address when it looks like a
    Discord one, so the same webhook written as discord.com or
    discordapp.com is one webhook, not two."""
    url = url.strip()
    m = re.search(r"/webhooks/(\d+)/([\w-]+)", url)
    if m:
        thread = re.search(r"[?&]thread_id=(\d+)", url)     # same webhook, another forum thread = another place
        what = f"{m.group(1)}/{m.group(2)}" + (f"#{thread.group(1)}" if thread else "")
    else:
        what = url.rstrip("/")
    return hashlib.sha256(("pickafight discord feed|" + what).encode("utf-8")).hexdigest()[:12]


def webhooks_from_env() -> list[Hook]:
    raw = os.environ.get("DISCORD_WEBHOOKS", "")
    entries = [u.strip() for part in raw.splitlines() for u in part.split(",") if u.strip()]
    hooks, seen = [], set()
    for number, url in enumerate(entries, 1):
        # Real webhooks are https; plain http is only accepted for a test
        # server on this same computer (the name must end right there, so
        # "http://127.0.0.1.example.com" does not pass for local).
        if not (url.startswith("https://") or re.match(r"http://(127\.0\.0\.1|localhost)(?=[:/]|$)", url)):
            # Say which entry, never what it says: it may be most of a real address.
            print(f"::warning title=Discord webhook ignored::Entry {number} of the DISCORD_WEBHOOKS secret does not "
                  f"start with https:// so it was ignored. Copy the webhook URL from Discord again.")
            continue
        fp = webhook_fingerprint(url)
        if fp in seen:
            print(f"Entry {number} of DISCORD_WEBHOOKS is the same webhook as an earlier entry — used once.")
            continue
        seen.add(fp)
        hooks.append(Hook(number, url, fp))
    return hooks


def redact(url: str) -> str:
    """A webhook for the log: where it points, and its fingerprint. Never the
    part after the host — that is the secret."""
    scheme, sep, rest = url.strip().partition("://")
    host = re.split(r"[/?#]", rest, maxsplit=1)[0].split("@")[-1]
    # Only show something that really looks like a host name ("discord.com",
    # "127.0.0.1:8000"); a mangled address could have the secret anywhere.
    if not sep or not re.fullmatch(r"[A-Za-z0-9-]{1,40}(\.[A-Za-z0-9-]{1,40}){1,4}(:\d{1,5})?|localhost(:\d{1,5})?", host):
        return f"(address hidden) [{webhook_fingerprint(url)}]"
    return f"{scheme[:8]}://{host}/… [{webhook_fingerprint(url)}]"


def scrub(text, webhook: str) -> str:
    """Error text with every piece of the webhook's address taken out. Some
    errors quote the address they failed on."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text)
    tail = webhook.split("://", 1)[-1].partition("/")[2]
    pieces = {webhook, tail, *(s for s in re.split(r"[/?#&=\s]+", tail) if len(s) >= 6)}
    for piece in sorted((p for p in pieces if p), key=len, reverse=True):
        text = text.replace(piece, "…")
    return " ".join(text.split())[:200]


_waited = {"left": RATE_LIMIT_BUDGET}     # seconds of rate-limit waiting still allowed in this run


def asked_to_wait(err: urllib.error.HTTPError, body: bytes) -> float | None:
    """Seconds Discord wants us to wait after a 429, if it said."""
    for name in ("Retry-After", "X-RateLimit-Reset-After"):
        try:
            return max(0.0, float(err.headers.get(name)))
        except (TypeError, ValueError, AttributeError):
            pass
    try:
        return max(0.0, float(json.loads(body.decode("utf-8", "replace"))["retry_after"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def deliver(webhook: str, embed: dict, site_url: str) -> str | None:
    """Send one message to one webhook. Returns None when Discord took it,
    otherwise a few words on why not (with nothing secret in them).

    It never raises: whatever goes wrong with one webhook — a mistyped
    address, a deleted webhook, Discord being down — is that webhook's
    failed delivery and nothing more. The others still get their post and
    the memory is still saved.

    "Slow down" (HTTP 429): Discord says how long to wait. Up to
    RATE_LIMIT_MAX_WAIT seconds the wait is honoured here and the message
    sent again (twice at most); a longer wait is left for the next run."""
    try:
        payload = json.dumps({
            "username": USERNAME,
            "avatar_url": f"{site_url}assets/icon-512.png",
            "embeds": [embed],
            "allowed_mentions": {"parse": []},
        }).encode()
        for attempt in (1, 2, 3):
            try:
                req = urllib.request.Request(webhook, method="POST", data=payload,
                                             headers={"Content-Type": "application/json", "User-Agent": "PickAFightFeed/1.0"})
                with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                    return None if 200 <= resp.status < 300 else f"HTTP {resp.status}"
            except urllib.error.HTTPError as e:
                body = e.read()[:300]
                if e.code != 429:
                    return f"HTTP {e.code} {scrub(body, webhook)}".strip()
                wait = asked_to_wait(e, body)
                if attempt == 3 or wait is None or wait > RATE_LIMIT_MAX_WAIT or wait > _waited["left"]:
                    asked = "it did not say for how long" if wait is None else f"it asked for {wait:.0f} s"
                    return f"HTTP 429, Discord says slow down ({asked}) — left for the next run"
                _waited["left"] -= wait
                print(f"webhook {redact(webhook)}: Discord says slow down; waiting {wait:.1f} s and sending again")
                time.sleep(wait + 0.1)
        return "HTTP 429, Discord says slow down — left for the next run"
    except Exception as e:  # noqa: BLE001 — anything at all is this webhook's failure, not the run's
        return f"{type(e).__name__}: {scrub(e, webhook)}".rstrip(": ")


def post(webhook: str, embed: dict, site_url: str) -> bool:
    """True if Discord took the message. Never raises (see deliver)."""
    problem = deliver(webhook, embed, site_url)
    if problem:
        print(f"webhook {redact(webhook)} did not take the post: {problem}")
    return problem is None


# ---------- main ----------

KIND_NAME = {"card": "cards", "results": "results"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the posts instead of sending; state untouched")
    ap.add_argument("--today", help="YYYY-MM-DD to use as today (testing)")
    ap.add_argument("--state", help="path to the state file (testing)")
    args = ap.parse_args(argv)

    global STATE_PATH
    if args.state:
        STATE_PATH = Path(args.state)

    now = datetime.now(timezone.utc)
    today = date.fromisoformat(args.today) if args.today else now.date()
    stamp = now.isoformat(timespec="seconds")
    cfg = site_config.load()
    site_url = cfg["site_url"]
    events = load_events()
    try:
        state, first_run = load_state()
    except StateUnreadable as e:
        print(f"::error title=Discord feed memory unreadable::{STATE_PATH.name} can't be read ({e}). Nothing was "
              f"posted, because without the memory everything from this week would be posted again. If the file "
              f"was edited by hand, undo that edit (on GitHub: open the file, then History); it must stay valid JSON.")
        return 1
    honour_old_list(state, events, today, first_run)
    # When this feed first ran. What the old feed posted before that went to
    # "everyone"; a webhook first seen after this moment was not among them.
    if not isinstance(state.get("per_webhook_since"), str) or not state["per_webhook_since"]:
        state["per_webhook_since"] = stamp

    cards, results = due_cards(events, today), due_results(events, today)
    hooks = webhooks_from_env()

    if args.dry_run:
        if hooks:
            for h in hooks:
                state["webhooks"].setdefault(h.fingerprint, {"first_seen": stamp, "failed_runs": 0})
            deliveries = plan(state, hooks, cards, results)
        else:   # no webhooks to hand: show what is new to everybody
            new = {kind: [ev for ev in due if not posted_anywhere(state, kind, ev)]
                   for kind, due in (("card", cards), ("results", results))}
            deliveries = [(kind, evs, []) for kind, evs in new.items() if evs]
        if not deliveries:
            print(f"nothing new to post for {today}")
        for kind, evs, group in deliveries:
            embed = cards_embed(evs, site_url) if kind == "card" else results_embed(evs, fetch_verdicts(evs, cfg), site_url)
            to = (" → webhook " + ", ".join(str(h.number) for h in group)) if group else ""
            print(f"--- {KIND_NAME[kind]} ({len(evs)} events){to} ---")
            print(embed["title"])
            print(embed["description"])
            print(embed["footer"]["text"])
        return 0

    if not hooks:
        print("DISCORD_WEBHOOKS not set — skipping (state untouched, so nothing is lost)")
        return 0

    # The webhooks in the secret right now. One seen for the first time is
    # noted with the time, so it isn't sent results from before it was added;
    # one that has gone from the secret is forgotten.
    known = state["webhooks"]
    state["webhooks"] = {h.fingerprint: known.get(h.fingerprint) or {"first_seen": stamp, "failed_runs": 0} for h in hooks}
    for h in hooks:
        if h.fingerprint not in known:
            print(f"webhook {h.number} [{h.fingerprint}] is new here: from now on it gets everything. From before "
                  f"this run it gets only the cards that have not started yet, no old results.")

    deliveries = plan(state, hooks, cards, results)
    if not deliveries:
        print(f"nothing new to post for {today}")

    # Each event once, however many webhooks need its results.
    need_verdicts = list({id(ev): ev for kind, evs, _ in deliveries if kind == "results" for ev in evs}.values())
    verdicts = fetch_verdicts(need_verdicts, cfg) if need_verdicts else {}

    _waited["left"] = RATE_LIMIT_BUDGET
    tried: dict[str, Hook] = {}
    problems: dict[str, str] = {}
    for kind, evs, group in deliveries:
        embed = cards_embed(evs, site_url) if kind == "card" else results_embed(evs, verdicts, site_url)
        delivered = 0
        for h in group:
            tried[h.fingerprint] = h
            problem = deliver(h.url, embed, site_url)
            if problem is None:
                delivered += 1
                for ev in evs:
                    remember(state, kind, ev, h.fingerprint, stamp)
            else:
                problems[h.fingerprint] = problem
                print(f"webhook {h.number} [{h.fingerprint}] did not take the {KIND_NAME[kind]} post: {problem}")
        print(f"{KIND_NAME[kind]} ({len(evs)} events): delivered to {delivered}/{len(group)} webhooks")

    red = False
    # A post that reached nobody at all.
    nobody = sorted({f"{KIND_NAME[kind]} for {event_title(ev)}" for kind, evs, _ in deliveries for ev in evs
                     if item_key(kind, ev) not in state["sent"]})
    if nobody:
        red = True
        print(f"::error title=Discord post reached nobody::No webhook took: {'; '.join(nobody)[:400]}. Nothing is "
              f"marked as posted, so the next run tries again.")
    # One webhook that keeps failing.
    for fp, h in tried.items():
        entry = state["webhooks"][fp]
        if fp not in problems:
            entry["failed_runs"] = 0
            continue
        entry["failed_runs"] = int(entry.get("failed_runs", 0)) + 1
        if entry["failed_runs"] >= FAILED_RUNS_BEFORE_RED:
            red = True
            print(f"::error title=Discord webhook keeps failing::Entry {h.number} of the DISCORD_WEBHOOKS secret "
                  f"[{fp}] has failed {entry['failed_runs']} runs in a row (last problem: {problems[fp]}). If that "
                  f"server deleted its webhook, take that line out of the secret or paste a new webhook URL in its place.")
        else:
            print(f"::warning title=Discord webhook failed::Entry {h.number} of the DISCORD_WEBHOOKS secret [{fp}] "
                  f"did not take a post ({problems[fp]}). Only that webhook is tried again next run; the others are "
                  f"not sent anything twice. Failed runs in a row: {entry['failed_runs']} "
                  f"(the run turns red at {FAILED_RUNS_BEFORE_RED}).")

    forget_old_entries(state, now)
    # Only write the file when it would actually change, so a run with
    # nothing to post doesn't make a commit.
    on_disk = STATE_PATH.read_text(encoding="utf-8") if STATE_PATH.exists() else None
    if state_text(state) != on_disk:
        save_state(state)
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
