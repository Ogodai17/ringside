#!/usr/bin/env python3
"""
Generate static fight preview pages from events.json.
Each event gets its own SEO-friendly HTML page with fight analysis,
odds breakdowns, and prediction context; the main and co-main of each
upcoming card get a matchup page of their own. Also writes the list of
previews (previews/index.html) and sitemap.xml.

A page keeps the address it was first published under, and is never
deleted: the addresses, and a copy of each finished card, are remembered in
data/preview_pages.json (see "page addresses that never change" below and
main()). No network: everything comes from the data files.

Run: python scraper/generate_previews.py --data data/events.json data/ufc_events.json --out previews
"""

import hashlib
import html as html_mod
import json
import re
import sys
from pathlib import Path

import fight_identity
import off_card
import site_config

CFG = site_config.load()
BASE = CFG["site_url"]
GA_HEAD = site_config.analytics_head(CFG)
SOCIAL_IMAGE = site_config.social_image_tags(CFG)

# Discipline display names
DISC_LABELS = {
    "mma": "MMA",
    "mt": "Muay Thai",
    "kb": "Kickboxing",
    "grappling": "Grappling",
    "unknown": "Combat Sports",
}

AFF_STYLE = "display:inline-flex;align-items:center;gap:6px;border:1px solid var(--gold);border-radius:6px;padding:6px 14px;font-size:11px;font-weight:600;color:var(--gold);text-decoration:none;font-family:'Space Grotesk',sans-serif;letter-spacing:0.03em;transition:background .15s,color .15s"
AFF_HTML = (
    f'<div style="text-align:center;margin:10px 0">{site_config.affiliate_link(CFG, AFF_STYLE)}</div>'
    if CFG["affiliate_url"] else ""
)


PAGE_CSS = """<style>
:root {
  --bg: #0a0a0c; --surface: #141418; --surface-raised: #1c1c22;
  --border: #2a2a34; --text: #e8e6e3; --text-dim: #8a8a96;
  --text-muted: #5a5a66; --accent: #c8362e; --gold: #d4a843;
  --green: #3cb860;
}
@media (prefers-color-scheme: light) {
  :root:not([data-theme="dark"]) {
    --bg: #f2f0ed; --surface: #fff; --surface-raised: #f7f6f4;
    --border: #d8d6d2; --text: #1a1a1e; --text-dim: #6a6a72;
    --text-muted: #9a9aa2; --accent: #b82e27; --gold: #b08a2e;
    --green: #2a8a45;
  }
}
* { margin:0; padding:0; box-sizing:border-box; }
body { background:var(--bg); color:var(--text); font-family:'Inter',system-ui,sans-serif; line-height:1.7; min-height:100vh; }
h1,h2,h3 { font-family:'Space Grotesk',system-ui,sans-serif; }
.page { max-width:800px; margin:0 auto; padding:0 16px; }
.page-header { padding:20px 0; border-bottom:1px solid var(--border); margin-bottom:32px; }
.page-header a { color:var(--accent); text-decoration:none; font-family:'Space Grotesk',system-ui,sans-serif; font-weight:700; font-size:20px; }
h1 { font-size:26px; margin:0 0 8px; }
.event-meta { margin-bottom:24px; }
.event-date { color:var(--gold); font-size:14px; margin-bottom:4px; }
.event-venue { color:var(--text-muted); font-size:13px; }
.status-badge { display:inline-block; font-size:11px; font-weight:600; padding:3px 10px; border-radius:20px; text-transform:uppercase; letter-spacing:0.05em; }
.status-upcoming { background:rgba(74,143,231,0.15); color:#4a8fe7; }
.status-completed { background:var(--green); color:#fff; opacity:0.8; }
.status-cancelled { background:rgba(200,54,46,0.15); color:var(--accent); }
.status-off { background:var(--surface-raised); color:var(--text-dim); }
.cta-banner { background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:20px; margin:24px 0; text-align:center; }
.cta-banner a { color:var(--accent); font-weight:600; text-decoration:none; font-size:16px; }
.cta-banner p { color:var(--text-dim); font-size:13px; margin-top:6px; }
.fight-card { background:var(--surface); border:1px solid var(--border); border-radius:12px; padding:20px; margin-bottom:20px; }
.fight-completed { opacity:0.85; }
.fight-header { display:flex; align-items:center; gap:8px; margin-bottom:10px; }
.disc-badge { font-size:11px; font-weight:600; padding:3px 8px; border-radius:4px; text-transform:uppercase; }
.disc-mma { background:rgba(200,54,46,0.15); color:var(--accent); }
.disc-mt { background:rgba(212,168,67,0.15); color:var(--gold); }
.disc-kb { background:rgba(74,143,231,0.15); color:#4a8fe7; }
.disc-grappling { background:rgba(60,184,96,0.15); color:var(--green); }
.main-event-tag { font-size:10px; font-weight:700; color:var(--gold); text-transform:uppercase; letter-spacing:0.08em; }
h3 { font-size:15px; margin-bottom:14px; color:var(--text-dim); font-weight:400; }
.matchup { display:flex; align-items:center; justify-content:center; gap:16px; margin-bottom:14px; flex-wrap:wrap; }
.fighter { display:flex; flex-direction:column; align-items:center; gap:4px; min-width:120px; }
.fighter-name { font-family:'Space Grotesk',system-ui,sans-serif; font-weight:600; font-size:16px; }
.record { color:var(--text-muted); font-size:12px; }
.odds { color:var(--gold); font-weight:600; font-size:14px; }
.flag { font-size:20px; }
.vs { color:var(--text-muted); font-weight:700; font-size:12px; letter-spacing:0.1em; }
.result-badge { background:var(--gold); color:#000; font-weight:600; font-size:13px; padding:6px 14px; border-radius:6px; text-align:center; margin-bottom:12px; }
.analysis { border-top:1px solid var(--border); padding-top:14px; }
.analysis p { color:var(--text-dim); font-size:14px; margin-bottom:10px; }
.pick-note { font-style:italic; color:var(--text-muted); font-size:13px; }
.pick-note a { color:var(--accent); }
.footer { border-top:1px solid var(--border); margin-top:48px; padding:24px 0; text-align:center; color:var(--text-muted); font-size:13px; }
.footer a { color:var(--accent); text-decoration:none; }
</style>
<style>
.stat-table { width:100%; border-collapse:collapse; margin:8px 0 16px; font-size:14px; }
.stat-table th, .stat-table td { padding:8px 6px; border-bottom:1px solid var(--border); text-align:center; }
.stat-table th { color:var(--text-muted); font-weight:500; font-size:12px; text-transform:uppercase; letter-spacing:.05em; }
.stat-table td:first-child, .stat-table th:first-child { text-align:left; color:var(--text-dim); }
.prob-bar { display:flex; height:10px; border-radius:6px; overflow:hidden; margin:6px 0 4px; background:var(--surface-raised); }
.prob-a { background:var(--accent); } .prob-b { background:var(--gold); }
.prob-labels { display:flex; justify-content:space-between; font-size:12px; color:var(--text-muted); }
.more-link { display:inline-block; margin-top:6px; font-size:13px; color:var(--accent); text-decoration:none; font-weight:600; }
.related a { display:block; padding:8px 0; color:var(--text); text-decoration:none; border-bottom:1px solid var(--border); font-size:14px; }
</style>"""


def h(v) -> str:
    """Escape scraped text for HTML."""
    return html_mod.escape(str(v if v is not None else ""), quote=True)


def safe_jsonld(obj) -> str:
    """JSON for a <script> tag: raw values (no HTML entities), but '<' escaped."""
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")


def parse_rec(rec: str):
    m = re.match(r"^\s*(\d+)-(\d+)(?:-(\d+))?", rec or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None


def fight_odds(fight: dict):
    o = fight.get("odds")
    if isinstance(o, list) and len(o) == 2 and all(isinstance(x, (int, float)) and x > 1 for x in o):
        return o[0], o[1]
    return gen_odds(fight["fighter_a"]["name"], fight["fighter_b"]["name"])


def win_chance(fight: dict) -> float:
    p = fight.get("p_a")
    if isinstance(p, (int, float)) and 0 < p < 1:
        return float(p)
    oa, ob = fight_odds(fight)
    return (1 / oa) / ((1 / oa) + (1 / ob))


def favorite_phrase(p: float) -> str:
    edge = max(p, 1 - p)
    if edge < 0.55:
        return "a near coin flip"
    if edge < 0.65:
        return "a slight favorite"
    if edge < 0.78:
        return "a clear favorite"
    return "a heavy favorite"


def analysis_paragraphs(fight: dict) -> list[str]:
    """Fact-based analysis from the data we actually have — no invented
    fighting styles. Returns already-escaped HTML paragraphs."""
    fa, fb = fight["fighter_a"], fight["fighter_b"]
    na, nb = h(fa["name"]), h(fb["name"])
    ra, rb = parse_rec(fa.get("record", "")), parse_rec(fb.get("record", ""))
    out = []

    def describe(name, r):
        if not r:
            return f"{name}'s pro record wasn't available"
        w, l, d = r
        n = w + l + d
        if l == 0 and w > 0:
            return f"{name} is unbeaten at {w}-{l}" + (f"-{d}" if d else "") + f" across {n} pro fights"
        pct = round(100 * w / n) if n else 0
        return f"{name} is {w}-{l}" + (f"-{d}" if d else "") + f", winning {pct}% of {n} pro fights"

    out.append(f"{describe(na, ra)}; {describe(nb, rb)}.")
    if ra and rb:
        gap = sum(ra) - sum(rb)
        if abs(gap) >= 8:
            more, less = (na, nb) if gap > 0 else (nb, na)
            out.append(f"Experience is a real gap here: {more} has {abs(gap)} more pro fights than {less}.")
    fr = [(n_, f_.get("finish_rate")) for n_, f_ in ((na, fa), (nb, fb)) if isinstance(f_.get("finish_rate"), int)]
    if fr:
        out.append(" ".join(f"{n_} finishes {r_}% of their wins." for n_, r_ in fr))

    p = win_chance(fight)
    oa, ob = fight_odds(fight)
    fav, fav_p, fav_o = (na, p, oa) if p >= 0.5 else (nb, 1 - p, ob)
    if not (ra or rb):
        out.append("With no records on file for either fighter, Pick A Fight prices this as close to even.")
    else:
        phrase = favorite_phrase(p)
        lead = (f"Pick A Fight's record-based model calls this {phrase}, leaning {fav}"
                if phrase == "a near coin flip" else
                f"Pick A Fight's record-based model makes {fav} {phrase}")
        out.append(f"{lead} ({round(fav_p * 100)}% to win, odds {fav_o:.2f}). It only looks at records — "
                   f"opposition quality, styles, layoffs and weight cuts aren't in it, which is where upsets come from.")
    return out


def prob_bar(fight: dict) -> str:
    p = win_chance(fight)
    a, b = round(p * 100), 100 - round(p * 100)
    na, nb = h(fight["fighter_a"]["name"]), h(fight["fighter_b"]["name"])
    return (f'<div class="prob-bar" role="img" aria-label="{na} {a}% vs {nb} {b}%">'
            f'<div class="prob-a" style="width:{a}%"></div><div class="prob-b" style="width:{b}%"></div></div>'
            f'<div class="prob-labels"><span>{na} {a}%</span><span>{nb} {b}%</span></div>')


def matchup_slug(fight: dict) -> str:
    return slugify(f"{fight['fighter_a']['name']} vs {fight['fighter_b']['name']} prediction")


def featured_fights(event: dict) -> list[dict]:
    """Main + co-main of upcoming events get their own matchup page."""
    if event.get("status") == "completed":
        return []
    # Only bouts that are on the card right now: not cancelled ones, and not
    # ones that are off the card for now (scraper/off_card.py).
    return [f for f in off_card.on_the_card(event)[:2] if f.get("fighter_a", {}).get("name") and f.get("fighter_b", {}).get("name")]


def shown_fights(event: dict) -> list[dict]:
    """The bouts a preview page lists. A cancelled bout that was listed again
    is on the card as a new bout; its cancelled twin ("relisted") is kept in
    the data file for the refunds only and isn't shown a second time."""
    return [f for f in event.get("fights", []) if not (off_card.is_void(f) and f.get("relisted"))]


def slugify(text: str) -> str:
    import hashlib
    import unicodedata
    folded = unicodedata.normalize("NFKD", text)
    s = folded.encode("ascii", "ignore").decode("ascii")  # Procházka -> Prochazka
    s = s.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    # A name mostly in letters that have no plain-English spelling here
    # (Thai, Arabic, Japanese...) would lose most of them: two such cards
    # would get the same page, and a card named only in them a page called
    # ".html". Such a name gets a short fixed code made from the whole name
    # added on. Every other name keeps the page address it always had: names
    # in plain letters, with accents (Procházka), and names where only a few
    # letters drop out (Błachowicz -> bachowicz, Søren -> sren, Weiß -> wei),
    # because a changed address breaks links already shared.
    lost = sum(1 for c in folded if ord(c) > 127 and c.isalnum())
    kept = sum(1 for c in s if c.isalnum())
    if not s or lost > kept:
        code = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
        s = f"{s}-{code}" if s else f"card-{code}"
    return s


# ── page addresses that never change ───────────────────────────────────────
#
# A page's address used to be worked out again on every run from the card's
# title (and a matchup page's from the two fighters' names). So when a card
# was renamed — "UFC Fight Night: Adesanya vs Magomedov" became "...Adesanya
# vs Kopylov" when the opponent changed — it got a new address, and every
# link already shared (Discord posts, search results) led to "page not
# found". Two cards with the same title also shared one page.
#
# Now a page gets its address ONCE, the first time it is written, and the
# address is remembered in data/preview_pages.json (PAGES_FILE). From then on
# the card keeps it, whatever it is renamed to. The card is recognised by
# where it comes from (its onefc.com page, its ESPN event number), a bout by
# its saved fight key (scraper/fight_identity.py). A new card whose address
# is already taken by another card gets the address with its date added.

PAGES_FILE = "preview_pages.json"
PAGES_HELP = ("Written by scraper/generate_previews.py on every run - do not edit by hand. The address of every "
              "preview page ever written, so a card keeps its page when it is renamed. 'events' is filed under "
              "where the card comes from (one:<onefc.com page> or espn:<ESPN event number>), 'fights' under the "
              "bout's fight key. More in SETUP.md under 'Preview pages'.")

# While PAGES_FILE is damaged it is never written (see load_pages). The
# copies of cards that finish meanwhile are kept in this file instead, so
# that a card which also leaves the data before the file is restored still
# has its results page afterwards. The first run after the restore takes
# them over into PAGES_FILE and deletes this file.
HELD_FILE = "preview_pages_held.json"
HELD_HELP = ("Written by scraper/generate_previews.py only while preview_pages.json is damaged - do not edit by "
             "hand. Copies of the cards that finished meanwhile, filed like the 'events' of preview_pages.json. "
             "The first run after preview_pages.json is restored takes them over and deletes this file.")

# What the previews step tells the daily workflow (its "result") when the
# page memory is damaged, so the run's last step turns the run red.
MEMORY_DAMAGED = "memory-unreadable"

# The two kinds of address an event's link can have. Both are written out
# in full on purpose: an address in any other shape is NOT guessed at (see
# event_source).
ESPN_EVENT_LINK = re.compile(r"^https?://(?:[a-z0-9-]+\.)*espn\.com/mma/fightcenter/_/id/(\d+)(?=$|[/?#])", re.I)
ONE_EVENT_LINK = re.compile(r"^https?://(?:[a-z0-9-]+\.)*onefc\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?events/"
                            r"([a-z0-9][a-z0-9-]*)/?(?=$|[?#])", re.I)


def event_title(ev: dict) -> str:
    name, sub = ev.get("name", "Event"), ev.get("subtitle", "")
    return f"{name}: {sub}" if sub else name


def event_slug(ev: dict) -> str:
    return slugify(event_title(ev))


def event_source(ev: dict) -> str:
    """A name for the event that stays the same when its title changes: where
    it comes from. ONE gives every event its own page on onefc.com, ESPN
    gives every UFC event a number; both keep them when the event is renamed
    or its headline bout changes. (The Discord feed files what it posted
    under the same name.)

    Looked for in this order:
      0. The id the card was first saved under, when the source has since
         moved it ("first_source_id"): a moved card stays the same event.
      1. ESPN's own number for a UFC event, when the scraper saved it with
         the event ("source_id"). Then the link does not matter at all.
      2. The number in an ESPN fight-centre link, .../mma/fightcenter/_/id/
         <number> (ESPN writes it with and without "/league/ufc" on the end).
      3. The page name in a onefc.com link, .../events/<page name>/.
      4. Anything else — no link, or a link written in a way never seen
         before: the event's title and day.

    Step 4 is deliberately not clever. A link in an unknown shape might be
    the same for every event (a general "fight centre" page, say). Filing
    events under such a link would make every later event look like the
    same one. Title and day can at worst treat a renamed event as a new one;
    they can never mix two events up."""
    promotion = str(ev.get("promotion") or "").upper()
    # A card the source moved to a new address or number keeps the one it
    # was first saved under (scraper/fight_identity.keep_first_id): it is
    # still the same event.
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


def bout_key(ev: dict, fight: dict) -> str:
    """The bout's saved fight key (never worked out again from the names
    when the data file has one)."""
    return fight_identity.key_of(str(ev.get("promotion") or "ONE"), ev.get("name", "Event"), fight)


def load_pages(path) -> dict:
    """The remembered page addresses (PAGES_FILE). Missing: none yet.

    A file that is there but can't be read (damaged by a hand edit, say) is
    never written over: it holds addresses and copies of finished cards that
    exist nowhere else. This returns an empty memory marked "unreadable",
    and every run says so with a yellow warning until the file is fixed.
    While it is marked, main() writes no page at all and leaves the pages
    that are there, the list of previews, the sitemap and the file itself
    exactly as they are; the homepage and the Discord feed link every card
    to the list of all previews (see link_page). No address is worked out
    from a title meanwhile: without the memory that address can be another
    card's page (an older card with the same title), and a page written
    under it would be wrong for good."""
    empty = {"events": {}, "fights": {}}
    path = Path(path)
    if not path.exists():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        for part in ("events", "fights"):
            if not isinstance(data.get(part, {}), dict):
                raise ValueError(f'"{part}" is not a JSON object')
        for part in ("events", "fights"):
            for key, entry in (data.get(part) or {}).items():
                problem = _entry_problem(part, entry)
                if problem:
                    raise ValueError(f'the entry "{key}" under "{part}" {problem}')
    except (OSError, ValueError) as e:
        print(f"::warning title=Preview page memory unreadable::{path.name} could not be read ({e}). It is left "
              f"as it is, and so are the preview pages already published, the list of previews and the sitemap, "
              f"until it is fixed: restore it from the last commit where it was fine (see SETUP.md). Meanwhile "
              f"no preview page is written, and the homepage and Discord link the list of all previews.")
        return {**empty, "unreadable": True}
    return {part: {str(k): v for k, v in (data.get(part) or {}).items()} for part in ("events", "fights")}


def _entry_problem(part: str, entry) -> str:
    """What is wrong with one entry of the memory file ("" if nothing).

    Every entry is checked, and one bad entry makes the whole file count as
    unreadable. Quietly leaving the bad entry out would give its card a new
    address from its title, and the next save would forget for good the one
    it was published under."""
    if not isinstance(entry, dict):
        return "is not a JSON object"
    page = entry.get("page")
    if not isinstance(page, str) or not _safe_page(page):
        # (this also keeps the script from ever writing outside previews/)
        return f"has no page name this script could have written ({page!r})"
    for field in ("title", "date", "left", "event"):
        if field in entry and not isinstance(entry[field], str):
            return f'has a "{field}" that is not text'
    if part == "events" and "last" in entry:
        problem = _copy_problem(entry["last"])
        if problem:
            return f"has a copy of the finished card that {problem}"
    return ""


def _copy_problem(last) -> str:
    """What is wrong with the copy of a finished card ("last", made by
    snapshot()) — "" if it has the shape the page builder needs."""
    if not isinstance(last, dict):
        return "is not a JSON object"
    for field in ("name", "subtitle", "date", "start", "venue", "status", "promotion", "url"):
        if last.get(field) is not None and not isinstance(last[field], str):
            return f'has a "{field}" that is not text'
    fights = last.get("fights")
    if not isinstance(fights, list):
        return "has no list of bouts"
    for n, f in enumerate(fights, 1):
        if not isinstance(f, dict):
            return f"has a bout {n} that is not a JSON object"
        if f.get("key") is not None and not isinstance(f["key"], str):
            return f"has a bout {n} whose key is not text"
        if f.get("result") is not None and not isinstance(f["result"], dict):
            return f"has a bout {n} whose result is not a JSON object"
        for side in ("fighter_a", "fighter_b"):
            fighter = f.get(side)
            if not isinstance(fighter, dict) or not isinstance(fighter.get("name"), str):
                return f"has a bout {n} without a fighter's name"
    return ""


def load_held(path) -> dict:
    """The copies kept in HELD_FILE: {event source: copy of the finished
    card}. Missing: none. Damaged: none, with a warning (the file is only a
    helper; the last good version is in its history on GitHub)."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        got = data.get("events") if isinstance(data, dict) else None
        if not isinstance(got, dict):
            raise ValueError('no "events" object')
        for src, last in got.items():
            problem = _copy_problem(last)
            if problem:
                raise ValueError(f'the copy of "{src}" {problem}')
        return {str(k): v for k, v in got.items()}
    except (OSError, ValueError) as e:
        print(f"::warning title=Preview copies unreadable::{path.name} could not be read ({e}) and is set aside. "
              f"A card that finished while preview_pages.json was damaged, and has left the data since, may "
              f"lose its results page. Its last good version is in the file's history on GitHub.")
        return {"unreadable": True}


def save_held(path, held: dict) -> None:
    path = Path(path)
    text = json.dumps({"_help": HELD_HELP, "events": held}, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def tell_workflow(result: str) -> None:
    """Hand `result` to GitHub Actions as this step's "result" (the same
    way scraper/git_save.py does). Anywhere else nothing is written."""
    import os
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"result={result}\n")
    except OSError as e:
        print(f"::warning title=Could not report the previews' result::{e}")


def _safe_page(page: str) -> bool:
    """A page name this script could have written: letters, digits and
    dashes, ".html", in previews/ or previews/fights/. (Anything else in the
    memory file makes it count as unreadable, so it can never make the
    script write outside previews/.)"""
    return bool(re.fullmatch(r"(fights/)?[a-z0-9][a-z0-9-]*\.html", page)) and page != "index.html"


def _free_page(base: str, day: str, ident: str, taken: dict, folder: str = "") -> str:
    """The first of base.html, base-<day>.html, base-<code>.html that no
    other card or bout has."""
    code = hashlib.sha1(ident.encode("utf-8")).hexdigest()[:8]
    day = re.sub(r"[^0-9-]", "", str(day or ""))[:10]
    for name in (base, f"{base}-{day}" if day else None, f"{base}-{code}"):
        if not name:
            continue
        page = f"{folder}{name}.html"
        if _safe_page(page) and taken.get(page, ident) == ident:
            return page
    return f"{folder}{base}-{code}-{len(taken)}.html"


def _plan_order(ev: dict):
    return (str(ev.get("date") or "9999"), event_source(ev))


def plan_pages(events: list[dict], memory: dict) -> dict:
    """Where every page of these cards goes: {"events": {event_source: page},
    "fights": {fight key: page}}. Remembered addresses are kept as they are;
    only a card or bout seen for the first time gets a new one (from its
    title, as before). Pure: the memory itself is not changed, so the page
    builder and the Discord feed can ask too and get the same answer."""
    ev_pages = {k: v["page"] for k, v in memory.get("events", {}).items()}
    fi_pages = {k: v["page"] for k, v in memory.get("fights", {}).items()}
    taken = {page: ("event", k) for k, page in ev_pages.items()}
    taken.update({page: ("fight", k) for k, page in fi_pages.items()})
    for ev in sorted(events, key=_plan_order):
        src = event_source(ev)
        if src not in ev_pages:
            page = _free_page(event_slug(ev), ev.get("date"), str(("event", src)),
                              {p: str(o) for p, o in taken.items()})
            ev_pages[src] = page
            taken[page] = ("event", src)
        for f in featured_fights(ev):
            key = bout_key(ev, f)
            if key in fi_pages:
                continue
            page = _free_page(matchup_slug(f), ev.get("date"), str(("fight", key)),
                              {p: str(o) for p, o in taken.items()}, folder="fights/")
            fi_pages[key] = page
            taken[page] = ("fight", key)
    return {"events": ev_pages, "fights": fi_pages}


def save_pages(path, memory: dict) -> None:
    """Write the page-address memory (only when it changed, sorted, so the
    daily commit shows real changes only)."""
    path = Path(path)
    text = json.dumps({"_help": PAGES_HELP, "events": memory["events"], "fights": memory["fights"]},
                      ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def link_page(ev: dict, memory: dict) -> str:
    """The page a link to this card should go to (inside previews/): its
    own page, or — while the memory is unreadable — the list of all
    previews, which is always there (see load_pages)."""
    return "index.html" if memory.get("unreadable") else page_of(ev, memory)


def page_of(ev: dict, memory: dict | None = None) -> str:
    """The file name of a card's preview page (inside previews/): the
    remembered one, or — for a card this script has not written yet — the one
    its title gives it."""
    memory = memory if memory is not None else {"events": {}, "fights": {}}
    return plan_pages([ev], memory)["events"][event_source(ev)]


def hash_name(s: str) -> int:
    h = 0
    for c in s:
        h = ((h << 5) - h) + ord(c)
        h &= 0xFFFFFFFF
    return h


def gen_odds(a: str, b: str):
    seed = (hash_name(a) ^ hash_name(b)) % 100
    fav = 1.20 + (seed % 40) / 100
    dog = round(4.5 - fav * 1.05, 2)
    if seed % 2 == 0:
        return round(fav, 2), dog
    return dog, round(fav, 2)


def fmt_date(d: str) -> str:
    try:
        from datetime import date as _d
        return _d.fromisoformat(d).strftime("%a, %b %-d, %Y")
    except Exception:
        return d or ""


# Where a card is, in the words the site already uses for it
CARD_STATES = {"upcoming": "Upcoming", "completed": "Completed", "cancelled": "Cancelled",
               "off": "Off the schedule for now"}
EVENT_SCHEDULED = "https://schema.org/EventScheduled"
EVENT_CANCELLED = "https://schema.org/EventCancelled"
PROMOTION_NAMES = {"UFC": "UFC", "ONE": "ONE Championship"}


def card_state(event: dict) -> str:
    """"completed", "cancelled" (called off, or every bout on it cancelled),
    "off" (the source no longer lists it — scraper/off_card.py) or
    "upcoming". A called-off card keeps the status "upcoming" in the data
    file; its page must not say so."""
    if event.get("status") == "completed":
        return "completed"
    fights = [f for f in shown_fights(event) if isinstance(f, dict)]
    unlisted = event.get("unlisted") if isinstance(event.get("unlisted"), dict) else {}
    if unlisted.get("cancelled") or (fights and all(off_card.is_void(f) for f in fights)):
        return "cancelled"
    if off_card.is_unlisted(event):
        return "off"
    return "upcoming"


# The sport, spelled out, for search engines ("MMA" is how the pages show it)
SPORT_NAMES = {"mma": "Mixed Martial Arts", "mt": "Muay Thai", "kb": "Kickboxing", "grappling": "Grappling"}


def _sport(fights: list) -> str | list:
    names = []
    for f in fights:
        label = SPORT_NAMES.get(f.get("discipline"), SPORT_NAMES["mma"])
        if label not in names:
            names.append(label)
    names = names or [SPORT_NAMES["mma"]]
    return names[0] if len(names) == 1 else names


def _jsonld_common(event: dict, ld: dict, cancelled: bool) -> dict:
    """What a card's page and its matchup pages say alike: when, where, who
    runs it and whether it still takes place."""
    if event.get("start") or event.get("date"):
        ld["startDate"] = event.get("start") or event["date"]
    ld["eventStatus"] = EVENT_CANCELLED if cancelled else EVENT_SCHEDULED
    ld["eventAttendanceMode"] = "https://schema.org/OfflineEventAttendanceMode"
    if event.get("venue"):
        ld["location"] = {"@type": "Place", "name": event["venue"], "address": event["venue"]}
    promo = str(event.get("promotion") or "")
    if promo:
        ld["organizer"] = {"@type": "Organization", "name": PROMOTION_NAMES.get(promo.upper(), promo)}
    ld["image"] = f"{BASE}assets/og.png"
    return ld


def build_jsonld(event: dict, title_full: str, url: str, fights: list, desc: str = "") -> str:
    """JSON-LD SportsEvent for search engines (raw values, script-safe)."""
    on = off_card.on_the_card({**event, "fights": fights})
    ld = {
        "@context": "https://schema.org",
        "@type": "SportsEvent",
        "name": title_full,
        "url": url,
        "sport": _sport(on or fights),
    }
    if desc:
        ld["description"] = desc
    performers = [{"@type": "Person", "name": f[s_]["name"]} for f in on[:5] for s_ in ("fighter_a", "fighter_b")]
    if performers:
        ld["performer"] = performers
    _jsonld_common(event, ld, card_state(event) == "cancelled")
    return safe_jsonld(ld)


def page_head(title: str, desc: str, url: str, jsonld: str, og_type: str = "article") -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
{GA_HEAD}
<title>{title}</title>
<meta name="description" content="{desc}">
<link rel="canonical" href="{url}">
<meta property="og:type" content="{og_type}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:url" content="{url}">
<meta property="og:site_name" content="Pick A Fight">
{SOCIAL_IMAGE}
<script type="application/ld+json">{jsonld}</script>
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
{PAGE_CSS}
</head>"""


def page_footer(prefix: str) -> str:
    return f"""
  <div class="footer">
    <a href="{prefix}index.html">Pick A Fight</a> · <a href="{prefix}previews/index.html">All previews</a> · <a href="{prefix}about.html">About</a> · <a href="{prefix}privacy.html">Privacy</a> · <a href="{prefix}contact.html">Contact</a>
  </div>
</div>
</body>
</html>"""


def fighter_block(f: dict, odds: float) -> str:
    return f"""<div class="fighter">
          <span class="flag">{h(f.get('flag', ''))}</span>
          <span class="fighter-name">{h(f['name'])}</span>
          <span class="record">{h(f.get('record', '') or 'record n/a')}</span>
          <span class="odds">{odds:.2f}</span>
        </div>"""


def result_line(fight: dict, event: dict | None = None) -> str:
    r = fight.get("result")
    if not r:
        # Kept in the data file although the source no longer shows the bout
        # (or, given the event, its whole card)
        if off_card.is_off(event or {}, fight):
            return '\n      <div class="result-badge">Off the card for now</div>'
        return ""
    if r.get("winner") == "void":
        return '\n      <div class="result-badge">Bout cancelled</div>'
    rnd = f" (Round {int(r['round'])})" if r.get("round") else ""
    if r.get("winner") not in ("a", "b"):
        # Nobody won. The scrapers write a draw and a No Contest both as
        # winner 'draw' and tell them apart by the method; picks on either
        # are refunded. ("Draw wins via No Contest" is what this used to say.)
        what = "No Contest" if r.get("method") == "No Contest" else "Draw"
        return f'\n      <div class="result-badge">Result: {what}{rnd} — picks refunded</div>'
    fa, fb = fight["fighter_a"], fight["fighter_b"]
    who = h(fa["name"]) if r.get("winner") == "a" else h(fb["name"])
    how = h(r.get("method") or "finish")
    return f'\n      <div class="result-badge">Result: {who} wins via {how}{rnd}</div>'


def build_preview_html(event: dict, idx: int, page: str | None = None, fight_pages: dict | None = None) -> str:
    """The card's preview page. page: its file name in previews/ (from
    plan_pages; by default the one its title gives it). fight_pages: {fight
    key: file name} of the bouts that have a matchup page of their own."""
    name, subtitle = event.get("name", "Event"), event.get("subtitle", "")
    status = card_state(event)
    fights = shown_fights(event)
    title_full = f"{name}: {subtitle}" if subtitle else name
    page = page or f"{slugify(title_full)}.html"
    url = f"{BASE}previews/{page}"
    plain_desc = f"{title_full} predictions: odds, records and a breakdown for all {len(fights)} bouts. Free picks — winner, method, round."
    desc = h(plain_desc)
    jsonld = build_jsonld(event, title_full, url, fights, plain_desc)
    if fight_pages is None:
        fight_pages = {bout_key(event, f): f"fights/{matchup_slug(f)}.html" for f in featured_fights(event)}

    cards = []
    for fi, fight in enumerate(fights):
        fa, fb = fight["fighter_a"], fight["fighter_b"]
        disc = fight.get("discipline", "mma")
        disc = disc if disc in DISC_LABELS else "mma"
        oa, ob = fight_odds(fight)
        main_tag = '<span class="main-event-tag">Main Event</span>' if fight.get("main_event") else ""
        fpage = fight_pages.get(bout_key(event, fight))
        more = (f'<a class="more-link" href="{h(fpage)}">Full {h(fa["name"])} vs {h(fb["name"])} breakdown &rarr;</a>'
                if fpage else "")
        cards.append(f"""
    <div class="fight-card {'fight-completed' if fight.get('result') else ''}">
      <div class="fight-header">
        <span class="disc-badge disc-{disc}">{DISC_LABELS[disc]}</span>
        {main_tag}
      </div>
      <h3>{h(fight.get('label') or f'Bout {fi+1}')}</h3>
      <div class="matchup">
        {fighter_block(fa, oa)}
        <span class="vs">VS</span>
        {fighter_block(fb, ob)}
      </div>{result_line(fight, event)}
      {prob_bar(fight)}
      {AFF_HTML}
      <div class="analysis">
        {''.join(f'<p>{p_}</p>' for p_ in analysis_paragraphs(fight))}
        {more}
      </div>
    </div>""")

    meta_date = f'<p class="event-date">{h(fmt_date(event.get("date", "")))}</p>' if event.get("date") else ""
    meta_venue = f'<p class="event-venue">{h(event.get("venue", ""))}</p>' if event.get("venue") else ""
    return page_head(f"{h(title_full)} Predictions &amp; Odds | Pick A Fight", desc, url, jsonld) + f"""
<body>
<div class="page">
  <div class="page-header"><a href="../index.html">Pick A Fight</a></div>

  <h1>{h(title_full)}</h1>
  <div class="event-meta">
    {meta_date}
    {meta_venue}
    <span class="status-badge status-{status}">{CARD_STATES[status]}</span>
  </div>

  <div class="cta-banner">
    <a href="../index.html">Make Your Predictions on Pick A Fight &rarr;</a>
    <p>Free to play — pick winners, methods, and rounds with fake money.</p>
  </div>

  <h2 style="font-size:20px;margin-bottom:20px;">{len(fights)} Bout{'s' if len(fights) != 1 else ''} — Full Card Breakdown</h2>
  {''.join(cards)}

  <div class="cta-banner">
    <a href="../index.html">Ready to make your picks? Play on Pick A Fight &rarr;</a>
    <p>5,000 Chang starting balance. No real money. Just bragging rights.</p>
  </div>
""" + page_footer("../")


def build_matchup_html(event: dict, fight: dict, event_file: str, page: str | None = None) -> str:
    """Dedicated '<A> vs <B> prediction' page — what people search fight week.
    page: its file name inside previews/ ("fights/....html", from
    plan_pages; by default the one the fighters' names give it)."""
    fa, fb = fight["fighter_a"], fight["fighter_b"]
    name, subtitle = event.get("name", "Event"), event.get("subtitle", "")
    ev_title = f"{name}: {subtitle}" if subtitle else name
    vs = f"{fa['name']} vs {fb['name']}"
    page = page or f"fights/{matchup_slug(fight)}.html"
    url = f"{BASE}previews/{page}"
    oa, ob = fight_odds(fight)
    p = win_chance(fight)
    when = fmt_date(event.get("date", ""))
    desc = h(f"{vs} prediction and odds for {ev_title}" + (f" ({when})" if when else "") +
             f". Records, win chances and a free pick'em on Pick A Fight.")
    ld = {
        "@context": "https://schema.org", "@type": "SportsEvent",
        "name": f"{vs} — {ev_title}", "url": url, "sport": _sport([fight]),
        "description": f"{vs} prediction and odds for {ev_title}" + (f" ({when})" if when else "") + ".",
        "competitor": [{"@type": "Person", "name": fa["name"]}, {"@type": "Person", "name": fb["name"]}],
        "superEvent": {"@type": "SportsEvent", "name": ev_title, "url": f"{BASE}previews/{event_file}"},
    }
    _jsonld_common(event, ld, off_card.is_void(fight) or card_state(event) == "cancelled")

    def row(label, a, b):
        return f"<tr><td>{label}</td><td>{a}</td><td>{b}</td></tr>"
    ra, rb = parse_rec(fa.get("record", "")), parse_rec(fb.get("record", ""))
    def pct(r): return f"{round(100 * r[0] / sum(r))}%" if r and sum(r) else "—"
    rows = [
        row("Record", h(fa.get("record") or "—"), h(fb.get("record") or "—")),
        row("Win rate", pct(ra), pct(rb)),
        row("Pro fights", sum(ra) if ra else "—", sum(rb) if rb else "—"),
        row("Country", h(fa.get("country") or "—"), h(fb.get("country") or "—")),
        row("Pick A Fight odds", f"{oa:.2f}", f"{ob:.2f}"),
        row("Win chance", f"{round(p * 100)}%", f"{100 - round(p * 100)}%"),
    ]
    if any(isinstance(x.get("finish_rate"), int) for x in (fa, fb)):
        rows.insert(3, row("Finish rate", f"{fa['finish_rate']}%" if isinstance(fa.get("finish_rate"), int) else "—",
                           f"{fb['finish_rate']}%" if isinstance(fb.get("finish_rate"), int) else "—"))
    # (a cancelled bout that was listed again is on the card as a new bout;
    # its cancelled twin is not listed a second time — see shown_fights)
    others = [f for f in shown_fights(event) if f is not fight][:6]
    related = "".join(f'<a href="../{event_file}">{h(o["fighter_a"]["name"])} vs {h(o["fighter_b"]["name"])} <span style="color:var(--text-muted)">· {h(o.get("label",""))}</span></a>' for o in others)
    tag = "Main Event" if fight.get("main_event") else "Co-Main Event"

    return page_head(f"{h(vs)} Prediction &amp; Odds | Pick A Fight", desc, url, safe_jsonld(ld)) + f"""
<body>
<div class="page">
  <div class="page-header"><a href="../../index.html">Pick A Fight</a></div>

  <h1>{h(vs)} Prediction</h1>
  <div class="event-meta">
    <p class="event-date">{tag} · <a href="../{event_file}" style="color:inherit">{h(ev_title)}</a></p>
    <p class="event-venue">{h(when)}{' · ' + h(event.get('venue')) if event.get('venue') else ''}</p>
  </div>

  <div class="fight-card">
    <h3>{h(fight.get('label', ''))}</h3>
    <div class="matchup">
      {fighter_block(fa, oa)}
      <span class="vs">VS</span>
      {fighter_block(fb, ob)}
    </div>{result_line(fight, event)}
    {prob_bar(fight)}
    <table class="stat-table"><thead><tr><th></th><th>{h(fa['name'])}</th><th>{h(fb['name'])}</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
    <div class="analysis">
      {''.join(f'<p>{p_}</p>' for p_ in analysis_paragraphs(fight))}
    </div>
    {AFF_HTML}
  </div>

  <div class="cta-banner">
    <a href="../../index.html">Make your {h(vs)} pick on Pick A Fight &rarr;</a>
    <p>Free pick'em with fake money — winner, method, round. No sign-up.</p>
  </div>

  <h2 style="font-size:18px;margin:28px 0 8px;">More from {h(ev_title)}</h2>
  <div class="related">{related}</div>
""" + page_footer("../../")


def bouts_text(n) -> str:
    return "" if n is None else f"{int(n)} bouts · "


def listing_order(events: list[dict]) -> list[dict]:
    """The order the previews go through the cards in: upcoming first
    (soonest first), then completed (most recent first)."""
    upcoming = sorted([e for e in events if e.get("status") != "completed"], key=lambda e: e.get("date") or "9999")
    done = sorted([e for e in events if e.get("status") == "completed"], key=lambda e: e.get("date") or "", reverse=True)
    return upcoming + done


def first_listings(events: list[dict]) -> list[dict]:
    """The cards the previews build a page for, in listing_order: a card
    that is in the data files twice under the same source counts once (the
    first time; main() warns about the other)."""
    seen, out = set(), []
    for ev in listing_order(events):
        src = event_source(ev)
        if src not in seen:
            seen.add(src)
            out.append(ev)
    return out


def _today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date()


def is_final(event: dict) -> bool:
    """Is there nothing more to come for this card: it is over, or every
    bout on it has a result (a cancelled bout counts)?"""
    fights = [f for f in event.get("fights", []) if isinstance(f, dict)]
    return event.get("status") == "completed" or (bool(fights) and all(f.get("result") for f in fights))


_EVENT_FIELDS = ("name", "subtitle", "date", "start", "venue", "status", "promotion", "url", "source_id",
                 "first_source_id", "unlisted")
_FIGHT_FIELDS = ("label", "discipline", "main_event", "odds", "p_a", "result", "missing", "relisted")
_FIGHTER_FIELDS = ("name", "record", "country", "flag", "finish_rate")


def snapshot(event: dict) -> dict:
    """What the pages of a finished card need, to build them again after
    the card has left the data file — and nothing else (the copy is kept in
    data/preview_pages.json for good)."""
    out = {k: event[k] for k in _EVENT_FIELDS if k in event}
    out["fights"] = []
    for f in event.get("fights", []):
        if not isinstance(f, dict):
            continue
        g = {k: f[k] for k in _FIGHT_FIELDS if k in f}
        g["key"] = bout_key(event, f)
        for side in ("fighter_a", "fighter_b"):
            g[side] = {k: v for k, v in (f.get(side) or {}).items() if k in _FIGHTER_FIELDS}
        out["fights"].append(g)
    return out


def left_for_good(entry: dict, today) -> bool:
    """A card that is no longer in the data files, and either its date is
    more than off_card.KEEP_DAYS days ago (the scrapers drop a card then on
    purpose), or it has been gone that long ("left": the day this script
    first missed it)."""
    from datetime import date, timedelta
    for field in ("date", "left"):
        try:
            day = date.fromisoformat(str(entry.get(field) or "")[:10])
        except ValueError:
            continue
        if today > day + timedelta(days=off_card.KEEP_DAYS):
            return True
    return False


def moved_html(title: str, target: str) -> str:
    """A tiny page that sends the visitor on to the list of all previews
    (`target`: its path from this page). Search engines treat it as a
    permanent move."""
    t = h(title)
    href = h(target)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{t} | Pick A Fight</title>
<meta http-equiv="refresh" content="0; url={href}">
<link rel="canonical" href="{h(BASE)}previews/">
</head>
<body>
<p>{t} is no longer on the schedule. <a href="{href}">See all fight previews on Pick A Fight</a>.</p>
</body>
</html>
"""


def main():
    import argparse
    parser = argparse.ArgumentParser()
    # Pass ALL data files in one run. (Running once per promotion made the
    # second run overwrite the sitemap + preview index with only its own events.)
    parser.add_argument("--data", nargs="+", default=["data/events.json", "data/ufc_events.json"])
    parser.add_argument("--out", default="previews")
    parser.add_argument("--pages", default=None,
                        help=f"the page-address memory (default: data/{PAGES_FILE} next to the --out folder)")
    args = parser.parse_args()

    events = []
    for data_file in args.data:
        data_path = Path(data_file)
        if not data_path.exists():
            print(f"  (skipping missing {data_path})", file=sys.stderr)
            continue
        with open(data_path, encoding="utf-8") as f:
            data = json.load(f)
        for ev in data.get("events", []):
            ev.setdefault("promotion", data.get("promotion", "ONE"))
            events.append(ev)

    events = listing_order(events)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not events:
        print("No events in any data file — leaving existing previews alone.", file=sys.stderr)
        sys.exit(1)

    print(f"Generating previews for {len(events)} events...")

    pages_path = Path(args.pages) if args.pages else out_dir.resolve().parent / "data" / PAGES_FILE
    memory = load_pages(pages_path)
    # The memory file is damaged: write no page and leave everything that
    # is there alone (see load_pages).
    frozen = bool(memory.get("unreadable"))
    held_path = pages_path.parent / HELD_FILE
    if frozen:
        tell_workflow(MEMORY_DAMAGED)
    else:
        # The memory is fine (again): take over the copies kept while it was
        # damaged, for cards that have a page (the file is deleted at the end).
        for src, last in load_held(held_path).items():
            if isinstance(last, dict) and src in memory["events"]:
                memory["events"][src] = {**memory["events"][src], "last": last}
    plan = plan_pages(events, memory)
    remembered = {"events": dict(memory["events"]), "fights": dict(memory["fights"])}

    # Also build an index page linking all previews
    index_links = []
    matchup_links = []
    matchup_pages = []          # every matchup page written this run, for the sitemap
    written = set()
    (out_dir / "fights").mkdir(exist_ok=True)

    def write(page: str, text: str) -> None:
        written.add(page)
        path = out_dir / page
        if frozen:
            return
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")

    def render(event: dict, src: str, filename: str) -> None:
        """The card's page and the matchup page of every bout that has one:
        the main and co-main of an upcoming card, and every bout that ever
        had one — it stays, and shows the result, or that the bout was
        cancelled, once there is one."""
        fight_pages = {}
        for fight in event.get("fights", []):
            key = bout_key(event, fight)
            if key in plan["fights"] and key not in fight_pages:
                fight_pages[key] = plan["fights"][key]
        write(filename, build_preview_html(event, 0, page=filename, fight_pages=fight_pages))
        for fight in event.get("fights", []):
            key = bout_key(event, fight)
            mpage = fight_pages.get(key)
            if not mpage or mpage in written:
                continue
            remembered["fights"][key] = {"page": mpage, "event": src,
                                         "title": f"{fight['fighter_a']['name']} vs {fight['fighter_b']['name']}"}
            write(mpage, build_matchup_html(event, fight, filename, page=mpage))
            matchup_pages.append(mpage)

    present = set()
    for event in events:
        title_full = event_title(event)
        src = event_source(event)
        if src in present:
            print(f"::warning title=Card listed twice::{title_full} ({event.get('date') or 'no date'}) is in the data "
                  f"files twice under the same source ({src}); its preview page shows the first one.")
            continue
        present.add(src)
        filename = plan["events"][src]
        entry = {"page": filename, "title": title_full, "date": str(event.get("date") or "")}
        if is_final(event):
            # Kept so the page can still be built after the card leaves the
            # data file (14 days after its date).
            entry["last"] = snapshot(event)
        remembered["events"][src] = entry
        render(event, src, filename)

        fight_count = len(shown_fights(event))
        status = card_state(event)
        # The main and co-main of upcoming cards are featured on the index
        for fight in featured_fights(event):
            matchup_links.append({"filename": plan["fights"][bout_key(event, fight)],
                                  "title": f"{fight['fighter_a']['name']} vs {fight['fighter_b']['name']}",
                                  "event": title_full, "date": event.get("date", "")})
        index_links.append({
            "title": title_full,
            "filename": filename,
            "fights": fight_count,
            "status": status,
            "date": event.get("date", ""),
        })
        print(f"  -> {filename} ({fight_count} fights)")

    # Cards that have left the data files (14 days after their date). Their
    # pages were published, so they stay: built from the copy kept when the
    # card was over. A card that left before it was over has no such copy.
    today = _today()
    for src, entry in sorted(memory["events"].items()):
        if src in present:
            continue
        last = entry.get("last")
        if last is not None:
            event = dict(last)
            try:
                render(event, src, entry["page"])
            except Exception as e:  # noqa: BLE001 — never stop the daily save over one old page
                # load_pages checked the copy's shape, so this should never
                # happen; if it does, the page stays exactly as it is and the
                # run carries on (the data is saved after this step).
                print(f"::warning title=Preview page not rebuilt::{entry.get('title') or src}: its page "
                      f"{entry['page']} could not be built from the copy kept of the finished card "
                      f"({type(e).__name__}: {e}). The page is left exactly as it is.")
                if (out_dir / entry["page"]).is_file():
                    index_links.append({"title": entry.get("title") or "Fight card", "filename": entry["page"],
                                        "fights": None, "status": "completed", "date": entry.get("date", "")})
                continue
            index_links.append({"title": event_title(event), "filename": entry["page"],
                                "fights": len(shown_fights(event)), "status": card_state(event),
                                "date": event.get("date", "")})
            continue
        if left_for_good(entry, today):
            # Not over, and gone from the data for good: there is nothing true
            # left to show, so the page sends visitors to the list of previews.
            write(entry["page"], moved_html(entry.get("title") or "Fight card", "index.html"))
            for key, fe in sorted(memory["fights"].items()):
                if fe.get("event") == src and fe["page"] not in written:
                    write(fe["page"], moved_html(fe.get("title") or "Fight preview", "../index.html"))
            continue
        # Left early: probably a passing hiccup at the source. The page is
        # left exactly as it is until the card is back or its time is over.
        if not entry.get("left"):
            remembered["events"][src] = {**entry, "left": today.isoformat()}
            print(f"::warning title=Preview page left as it was::{entry.get('title') or src} is no longer in the data "
                  f"files before it was over. Its preview page is left unchanged; if the card is not back "
                  f"{off_card.KEEP_DAYS} days after its date (or, without a date, {off_card.KEEP_DAYS} days from now), "
                  f"the page sends visitors on to the list of all previews.")
        if (out_dir / entry["page"]).is_file():
            index_links.append({"title": entry.get("title") or "Fight card", "filename": entry["page"], "fights": None,
                                "status": "upcoming", "date": entry.get("date", "")})

    if frozen:
        # Keep the copies of finished cards where a damaged memory cannot
        # lose them (see HELD_FILE). A damaged file of copies is left alone.
        held = load_held(held_path)
        if not held.get("unreadable"):
            held.update({src: e["last"] for src, e in remembered["events"].items() if "last" in e})
            if held:
                save_held(held_path, held)

    # Matchup pages of bouts that are no longer in their card's data (rare):
    # left exactly as they are, and still listed in the sitemap.
    for key, fe in sorted(memory["fights"].items()):
        if fe["page"] not in written and (out_dir / fe["page"]).is_file():
            matchup_pages.append(fe["page"])

    if frozen:
        # No page was written: list only the pages that are there.
        index_links = [l for l in index_links if (out_dir / l["filename"]).is_file()]
        matchup_links = [m for m in matchup_links if (out_dir / m["filename"]).is_file()]
        matchup_pages = [m for m in matchup_pages if (out_dir / m).is_file()]

    # Upcoming first (soonest first), then completed (most recent first)
    # (a called-off card is listed with the cards that are over)
    later = ("upcoming", "off")
    index_links = (sorted([l for l in index_links if l["status"] in later], key=lambda l: l["date"] or "9999")
                   + sorted([l for l in index_links if l["status"] not in later], key=lambda l: l["date"] or "",
                            reverse=True))

    # Generate preview index
    links_html = "\n".join(
        f'    <a href="{l["filename"]}" class="preview-link">'
        f'<span class="preview-title">{h(l["title"])}</span>'
        f'<span class="preview-meta">{bouts_text(l["fights"])}{h(CARD_STATES.get(l["status"], str(l["status"]).title()))}'
        f'{" · " + h(fmt_date(l["date"])) if l["date"] else ""}</span></a>'
        for l in index_links
    )
    if matchup_links:
        links_html = ('  <h2 style="font-size:18px;margin:8px 0 12px;">Featured matchups</h2>\n' + "\n".join(
            f'    <a href="{m["filename"]}" class="preview-link"><span class="preview-title">{h(m["title"])} prediction</span>'
            f'<span class="preview-meta">{h(m["event"])}{" · " + h(fmt_date(m["date"])) if m["date"] else ""}</span></a>'
            for m in matchup_links) + '\n  <h2 style="font-size:18px;margin:28px 0 12px;">All events</h2>\n' + links_html)

    index_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
{GA_HEAD}
{SOCIAL_IMAGE}
<title>Fight Previews — Pick A Fight</title>
<meta name="description" content="Fight predictions and analysis for upcoming UFC and ONE Championship events. Free picks and breakdowns for every bout.">
<link rel="canonical" href="{BASE}previews/">
<meta property="og:type" content="website">
<meta property="og:title" content="Fight Previews — Pick A Fight">
<meta property="og:description" content="Fight predictions and analysis for upcoming UFC and ONE Championship events. Free picks and breakdowns for every bout.">
<meta property="og:url" content="{BASE}previews/">
<meta property="og:site_name" content="Pick A Fight">
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root {{
  --bg: #0a0a0c; --surface: #141418; --surface-raised: #1c1c22;
  --border: #2a2a34; --text: #e8e6e3; --text-dim: #8a8a96;
  --text-muted: #5a5a66; --accent: #c8362e; --gold: #d4a843;
}}
@media (prefers-color-scheme: light) {{
  :root:not([data-theme="dark"]) {{
    --bg: #f2f0ed; --surface: #fff; --surface-raised: #f7f6f4;
    --border: #d8d6d2; --text: #1a1a1e; --text-dim: #6a6a72;
    --text-muted: #9a9aa2; --accent: #b82e27; --gold: #b08a2e;
  }}
}}
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ background:var(--bg); color:var(--text); font-family:'Inter',system-ui,sans-serif; line-height:1.7; }}
h1 {{ font-family:'Space Grotesk',system-ui,sans-serif; }}
.page {{ max-width:720px; margin:0 auto; padding:0 16px; }}
.page-header {{ padding:20px 0; border-bottom:1px solid var(--border); margin-bottom:32px; }}
.page-header a {{ color:var(--accent); text-decoration:none; font-family:'Space Grotesk',system-ui,sans-serif; font-weight:700; font-size:20px; }}
h1 {{ font-size:28px; margin:0 0 8px; }}
.tagline {{ color:var(--gold); font-size:16px; margin-bottom:32px; font-family:'Space Grotesk',system-ui,sans-serif; }}
.preview-link {{ display:block; background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:16px 20px; margin-bottom:12px; text-decoration:none; transition:border-color 0.15s; }}
.preview-link:hover {{ border-color:var(--accent); }}
.preview-title {{ display:block; font-family:'Space Grotesk',system-ui,sans-serif; font-weight:600; font-size:16px; color:var(--text); margin-bottom:4px; }}
.preview-meta {{ display:block; font-size:13px; color:var(--text-muted); }}
.footer {{ border-top:1px solid var(--border); margin-top:48px; padding:24px 0; text-align:center; color:var(--text-muted); font-size:13px; }}
.footer a {{ color:var(--accent); text-decoration:none; }}
</style>
</head>
<body>
<div class="page">
  <div class="page-header"><a href="../index.html">Pick A Fight</a></div>

  <h1>Fight Previews</h1>
  <p class="tagline">Analysis and predictions for every bout.</p>

  <div class="preview-list">
{links_html}
  </div>

  <div class="footer">
    <a href="../index.html">Pick A Fight</a> · <a href="../about.html">About</a> · <a href="../privacy.html">Privacy</a> · <a href="../contact.html">Contact</a>
  </div>
</div>
</body>
</html>"""

    sitemap_path = out_dir.parent / "sitemap.xml"
    if frozen:
        # Without the memory, the list of previews and the sitemap would lose
        # every page this run does not know; they stay as they are, and so
        # does the damaged file, until a person has restored it. (Only if
        # one of them is not there at all is it written, naming just the
        # pages that are there.)
        print(f"Preview page memory unreadable: wrote no preview page; left "
              f"{out_dir.name}/index.html, sitemap.xml and {pages_path.name} as they are.")
        if (out_dir / "index.html").exists() and sitemap_path.exists():
            return

    if not (frozen and (out_dir / "index.html").exists()):
        with open(out_dir / "index.html", "w", encoding="utf-8") as f:
            f.write(index_html)

    # Pages are never deleted: an address that was published keeps working
    # (see plan_pages). A page this script does not know (one written before
    # the memory was kept, or by hand) is left alone too, and stays in the
    # sitemap like every other page that is there — unless it only sends
    # visitors on elsewhere.
    known = written | {e["page"] for e in remembered["events"].values()} | {f["page"] for f in remembered["fights"].values()}
    unknown = sorted(rel for rel in (p.relative_to(out_dir).as_posix()
                                     for p in list(out_dir.glob("*.html")) + list((out_dir / "fights").glob("*.html")))
                     if rel not in known and rel != "index.html")
    if unknown:
        print(f"  left alone (not written by this script): {', '.join(unknown)}")
        matchup_pages += [rel for rel in unknown
                          if 'http-equiv="refresh"' not in (out_dir / rel).read_text(encoding="utf-8", errors="replace")]

    # Regenerate sitemap.xml with all preview URLs
    static_pages = [
        ("", "daily", "1.0"),
        ("about.html", "monthly", "0.6"),
        ("privacy.html", "monthly", "0.4"),
        ("contact.html", "monthly", "0.5"),
        # the address the list of previews names as its own (its canonical)
        ("previews/", "weekly", "0.8"),
    ]
    sitemap_urls = []
    base = BASE
    for path, freq, pri in static_pages:
        sitemap_urls.append(
            f"  <url>\n    <loc>{base}{path}</loc>\n"
            f"    <changefreq>{freq}</changefreq>\n"
            f"    <priority>{pri}</priority>\n  </url>"
        )
    for link in index_links:
        sitemap_urls.append(
            f"  <url>\n    <loc>{base}previews/{link['filename']}</loc>\n"
            f"    <changefreq>weekly</changefreq>\n"
            f"    <priority>0.7</priority>\n  </url>"
        )
    for m in matchup_pages:
        sitemap_urls.append(
            f"  <url>\n    <loc>{base}previews/{m}</loc>\n"
            f"    <changefreq>daily</changefreq>\n"
            f"    <priority>0.8</priority>\n  </url>"
        )
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(sitemap_urls) + "\n</urlset>\n"
    )
    if frozen and sitemap_path.exists():
        return
    with open(sitemap_path, "w", encoding="utf-8") as f:
        f.write(sitemap_xml)
    print(f"✓ Updated sitemap.xml with {len(sitemap_urls)} URLs")
    if frozen:
        return

    save_pages(pages_path, remembered)
    if held_path.exists():
        held_path.unlink()          # taken over above (or set aside if damaged)
    print(f"\n✓ Generated {len(index_links)} event pages, {len(matchup_links)} matchup pages + index in {out_dir}/")


if __name__ == "__main__":
    main()
