#!/usr/bin/env python3
"""
Pick A Fight Scraper — pulls upcoming ONE Championship fight cards
from onefc.com and outputs events.json for the frontend.

Run locally:
    pip install requests beautifulsoup4
    python scraper/scrape.py

Or via GitHub Actions (see .github/workflows/scrape.yml).
"""

import json
import re
import sys
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import fight_identity
import off_card
import start_time

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

BASE = "https://www.onefc.com"
EVENTS_URL = f"{BASE}/events/"

# Country code to flag emoji mapping
COUNTRY_FLAGS = {
    "Turkey": "🇹🇷", "United Kingdom": "🇬🇧", "England": "🇬🇧",
    "United States": "🇺🇸", "Thailand": "🇹🇭", "Iran": "🇮🇷",
    "Brazil": "🇧🇷", "South Korea": "🇰🇷", "Armenia": "🇦🇲",
    "Japan": "🇯🇵", "Malaysia": "🇲🇾", "Russia": "🇷🇺",
    "China": "🇨🇳", "France": "🇫🇷", "Philippines": "🇵🇭",
    "Myanmar": "🇲🇲", "Indonesia": "🇮🇩", "New Zealand": "🇳🇿",
    "Australia": "🇦🇺", "Canada": "🇨🇦", "India": "🇮🇳",
    "Azerbaijan": "🇦🇿", "Kyrgyzstan": "🇰🇬", "Kazakhstan": "🇰🇿",
    "Uzbekistan": "🇺🇿", "Mexico": "🇲🇽", "Netherlands": "🇳🇱",
    "Belgium": "🇧🇪", "Singapore": "🇸🇬", "Cambodia": "🇰🇭",
    "Vietnam": "🇻🇳", "Morocco": "🇲🇦", "Mongolia": "🇲🇳",
}


# Addresses onefc.com answered "there is no such page" for in this run (HTTP
# 404 or 410). That is an answer; a page that merely didn't load is not.
NO_SUCH_PAGE = set()


def fetch(url: str, retries: int = 2) -> BeautifulSoup | None:
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code in (404, 410):
                NO_SUCH_PAGE.add(url)
                print(f"  [!] No such page: {url} (HTTP {r.status_code})", file=sys.stderr)
                return None
            r.raise_for_status()
            return BeautifulSoup(r.text, "html.parser")
        except Exception as e:
            if attempt < retries:
                print(f"  Retry {attempt+1} for {url}", file=sys.stderr)
                time.sleep(2)
            else:
                print(f"  [!] Failed: {url} — {e}", file=sys.stderr)
                return None


def discover_events(soup: BeautifulSoup) -> list[dict]:
    """Find upcoming event URLs from the events listing page."""
    seen = set()
    events = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/events/" not in href or href in ("/events/", "/events/#upcoming", "/events/#past"):
            continue
        if any(x in href for x in ["#", "category", "javascript"]):
            continue
        full = urljoin(BASE, href).rstrip("/") + "/"
        slug = full.rstrip("/").split("/")[-1]
        if slug and slug not in seen and full.startswith(BASE + "/events/"):
            seen.add(slug)
            events.append({"url": full, "slug": slug})
    return events


def classify_discipline(label: str) -> str:
    label_lower = label.lower()
    if "mma" in label_lower:
        return "mma"
    if "muay thai" in label_lower:
        return "mt"
    if "kickboxing" in label_lower:
        return "kb"
    if "grappling" in label_lower:
        return "grappling"
    return "unknown"


MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def _valid_date(y: int, mo: int, d: int) -> str:
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ""


def event_start_from_page(soup: BeautifulSoup) -> str:
    """The event's own start time as the page states it, e.g.
    "2026-12-04T18:30:00+07:00" — from the structured-data block
    (<script type="application/ld+json">, "@type": "Event") that onefc.com
    puts on every event page. "" when the page has none, or has several
    that disagree about the day."""
    starts = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            doc = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        docs = doc if isinstance(doc, list) else [doc]
        for d in list(docs):
            if isinstance(d, dict) and isinstance(d.get("@graph"), list):
                docs += d["@graph"]
        for d in docs:
            if not isinstance(d, dict):
                continue
            kinds = d.get("@type")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            start = d.get("startDate")
            if isinstance(start, str) and any(isinstance(k, str) and k.endswith("Event") for k in kinds):
                starts.append(start.strip())
    return starts[0] if len({s[:10] for s in starts}) == 1 else ""


def card_start_from_page(soup: BeautifulSoup, event_date: str, url: str = "") -> str:
    """When the first bout of the page starts, as a UTC time
    ("2026-12-04T11:30:00Z"), or "" when the page doesn't say.

    Two places on an event page give a time:
      * the structured-data block's "startDate" (see event_start_from_page),
        in the arena's own time zone: "2026-12-04T18:30:00+07:00";
      * the heading of each card on the page: a page like "ONE Friday Fights
        181 & The Inner Circle 41" holds two cards, each under its own
        heading with its own time (<div data-timestamp="1796391000">, seconds
        since 1970, UTC): The Inner Circle at 18:30 and ONE Friday Fights at
        20:30 Bangkok time.
    The earliest of them is the card's start: picks on every bout of the
    page close when the first one begins. A time that can't be on the
    event's day anywhere in the world is not used, and the page then counts
    as giving no time (picks close at 00:00 UTC on the day, as before)."""
    found = []
    stated = start_time.read(event_start_from_page(soup))
    if stated:
        found.append(stated)
    for tag in soup.select(".block-header .title [data-timestamp]"):
        try:
            found.append(datetime.fromtimestamp(int(tag["data-timestamp"]), timezone.utc))
        except (KeyError, ValueError, OverflowError, OSError):
            continue
    if not found or not event_date:
        return ""
    if not all(start_time.fits_the_day(t, event_date) for t in found):
        print(f"::warning title=ONE start time not used::{url or 'an event page'}: the page's start times "
              f"({', '.join(start_time.stamp(t) for t in found)}) don't all fall on its day {event_date}; "
              f"picks close at 00:00 UTC on that day instead.")
        return ""
    return start_time.stamp(min(found))


def detect_event_date(soup: BeautifulSoup, today: date | None = None) -> str:
    """Extract the event date as YYYY-MM-DD.

    NOTE: never use meta published/modified times — those are when the
    article was written/edited, not when the fights happen (this was the
    old bug that dated Oct 30 events as Sep 1).
    """
    today = today or date.today()

    # 0) The page says when the event starts, in the arena's own time zone.
    #    Its day is the event's day. The artwork vote below is a guess next to
    #    this: every page also shows other events' artwork, and for four days
    #    in November 2026 the vote dated FF181 a week early (FF180's Friday).
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?!\d)", event_start_from_page(soup))
    if m:
        iso = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            return iso

    # 1) onefc.com names event artwork like "261030-BKK-OFF176_TIC36-1800x1200px.jpg"
    #    (YYMMDD prefix). Take the most common code across og:image + <img> tags.
    codes = []
    for tag in soup.find_all(["meta", "img", "source"]):
        for attr in ("content", "src", "srcset", "data-src"):
            val = tag.get(attr) or ""
            for m in re.finditer(r"/(\d{2})(\d{2})(\d{2})-[A-Za-z]", val):
                iso = _valid_date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
                if iso:
                    codes.append(iso)
    if codes:
        return Counter(codes).most_common(1)[0][0]

    # 2) Text like "October 30, 2026" / "30 October 2026"
    text = soup.get_text(" ", strip=True)
    months_re = "|".join(MONTHS)
    m = re.search(rf"\b({months_re})\s+(\d{{1,2}}),?\s+(\d{{4}})\b", text)
    if m:
        return _valid_date(int(m.group(3)), MONTHS.index(m.group(1)) + 1, int(m.group(2)))
    m = re.search(rf"\b(\d{{1,2}})\s+({months_re})\s+(\d{{4}})\b", text)
    if m:
        return _valid_date(int(m.group(3)), MONTHS.index(m.group(2)) + 1, int(m.group(1)))

    # 3) Text like "on October 30" with no year — pick the year that puts
    #    the date closest to today.
    m = re.search(rf"\bon\s+({months_re})\s+(\d{{1,2}})\b", text)
    if m:
        mo, d = MONTHS.index(m.group(1)) + 1, int(m.group(2))
        candidates = [_valid_date(y, mo, d) for y in (today.year - 1, today.year, today.year + 1)]
        candidates = [c for c in candidates if c]
        if candidates:
            return min(candidates, key=lambda c: abs((date.fromisoformat(c) - today).days))
    return ""


def event_is_past(event_date: str, today: date | None = None, results_shown: bool = False) -> bool:
    """True once the day after the event has started — or on the day itself
    when the page already shows results.

    "Today" is the UTC day on GitHub. A Friday card in Bangkok starts at
    11:30 UTC and the extra results run is that same Friday at 18:30 UTC:
    with "the day after" alone that run could never read a result, so picks
    waited for the next day's run. results_shown must only ever come from
    the result stickers / markers on fighters' profile links (see
    parse_event), never from words found in the page text.
    """
    if not event_date:
        return False
    today = today or date.today()
    try:
        day = date.fromisoformat(event_date)
    except ValueError:
        return False
    return day < today or (day == today and results_shown)


RESULT_MARK = re.compile(r"^\s*(WIN|WINNER|DRAW|NO\s*CONTEST|NC)(?![A-Za-z])")
# What may follow a marker word in a result link: nothing, or the method
# and round ("Knockout (R2)", "TKO (R2)", "Unanimous Decision (R3)").
RESULT_REST = re.compile(
    r"^\s*$|^\s*(?:\(\s*r(?:ound)?\s*\d|(?:knockout|technical|tko|ko|submission|unanimous|split|majority|"
    r"decision|disqualification|dq|draw|no\s*contest|nc|ud|sd|md)\b)", re.I)
# Same marker with the method glued on, as get_text(strip=True) shows it:
# "WINKnockout (R2)KO (R2)", "DRAWMajority Draw (R3)"
RESULT_MARK_JOINED = re.compile(
    r"^(WIN|DRAW|NO CONTEST|NC)(?=(Knockout|Technical|TKO|KO|Submission|Unanimous|Split|"
    r"Majority|Decision|Disqualification|DQ|Draw|No Contest)\b)")


# The sticker onefc.com puts inside each fighter's photo link:
#   <a class="face face1" href=".../athletes/<slug>/"> <img> <div class="sticker is-win">…</div> </a>
# Every photo link has one; it's empty until the bout has a result. The class
# says what kind of result it is, so the wording and its case don't matter —
# the No Contest sticker reads "No Contest" / "NC" in mixed case, which the
# upper-case text markers above can't tell from a fighter's name.
# ("is-draw" is a guess by analogy: no saved page has a draw. A draw sticker
# with another class is still caught by its wording, below.)
STICKER_OUTCOME = {"is-win": "WIN", "is-draw": "DRAW", "is-no-contest": "NO CONTEST"}
# Any case is fine HERE because this is only ever matched against the text
# of a sticker, never against a link that could be a fighter's name.
STICKER_WORDS = re.compile(r"^\s*(WIN|WINNER|DRAW|NO\s*CONTEST|NC)(?![A-Za-z])", re.I)


def sticker_mark(link) -> dict | None:
    """Result marker from the sticker inside a fighter's photo link:
    {"outcome": "WIN" | "DRAW" | "NO CONTEST" | …, "text": the sticker's text}.
    None when the link has no sticker, the sticker is empty (no result yet)
    or it says something this reader doesn't know."""
    sticker = link.select_one(".sticker")
    if sticker is None:
        return None
    text = sticker.get_text(" ", strip=True)
    classes = sticker.get("class") or []
    outcome = next((o for cls, o in STICKER_OUTCOME.items() if cls in classes), None)
    if outcome is None:
        m = STICKER_WORDS.match(text)
        outcome = re.sub(r"\s+", " ", m.group(1).upper()) if m else None
    return {"outcome": outcome, "text": text} if outcome else None


def result_from_marks(fa: dict, fb: dict, marks: dict) -> dict | None:
    """Read a bout result from onefc.com's WIN/DRAW profile-link markers.

    A win also says whether the bout was stopped early ("finish"), when the
    sticker makes that knowable: a decision is not a finish, a knockout or
    submission is, and so is a disqualification — which is no method anyone
    could pick, so its method stays None and method picks are refunded."""
    ma, mb = marks.get(fa.get("_slug", "")), marks.get(fb.get("_slug", ""))
    if not ma and not mb:
        return None
    m = ma or mb
    outcome = m["outcome"].replace(" ", "")
    def kind(mark):
        o = mark["outcome"].replace(" ", "")
        return {"NC": "NOCONTEST", "WINNER": "WIN"}.get(o, o)
    if ma and mb and kind(ma) != kind(mb):
        # The two stickers disagree (a win on one side, a No Contest on the
        # other, say): no result rather than a guess. A refund or a payout
        # can't be taken back; the next run reads the page again.
        print(f"::warning title=ONE result stickers disagree::{fa.get('name')} v {fb.get('name')}: "
              f"\"{ma['text'][:40]}\" / \"{mb['text'][:40]}\" — no result written for this bout.")
        return None
    txt = m["text"].lower()
    rm = re.search(r"\(\s*r(?:ound)?\s*([1-5])\s*\)|\bround\s*([1-5])\b", txt)
    rnd = int(rm.group(1) or rm.group(2)) if rm else None
    if outcome in ("DRAW", "NOCONTEST", "NC"):
        return {"winner": "draw", "method": "Draw" if outcome == "DRAW" else "No Contest", "round": rnd}
    if ma and mb:
        return None  # both marked as winner — don't guess
    finish = None
    if re.search(r"\b(disqualification|disqualified|dq)\b", txt):
        method, finish = None, True
    elif re.search(r"\b(t?ko|knockout)\b", txt):
        method = "KO/TKO"
    elif re.search(r"\b(submission|sub)\b", txt):
        method = "Submission"
    elif re.search(r"\b(decision|ud|sd|md)\b", txt):
        method = "Decision"
    else:
        method = None
    result = {"winner": "a" if ma else "b", "method": method, "round": rnd}
    if method:
        finish = method != "Decision"
    if finish is not None:
        result["finish"] = finish
    return result


def detect_results(soup: BeautifulSoup, fights: list[dict], event_past: bool, marks: dict | None = None):
    """Annotate fights with winner/method — only for events that already happened.

    Old version matched words like "Results" in the site menu and the
    "Winner" inside fighter names (e.g. "Superbest Winnermuaythai"), which
    marked every upcoming fight as a KO win for fighter A. Now:
      - upcoming events never get results
      - a WIN/WINNER label must be its own standalone text, not a substring
      - method/round use whole-word matches
    A past fight with no clear result stays None (shown as "awaiting result").
    """
    for f in fights:
        f["result"] = None
    if not event_past:
        return

    if marks:
        for f in fights:
            f["result"] = result_from_marks(f["fighter_a"], f["fighter_b"], marks)
        return

    win_label = re.compile(r"^\s*(WIN|WINNER|WINS)\s*$", re.I)
    labels = soup.find_all(string=win_label)

    all_names = [(f["fighter_a"]["name"].lower(), f["fighter_b"]["name"].lower()) for f in fights]

    for i, f in enumerate(fights):
        name_a, name_b = all_names[i]
        other_names = [n for j, pair in enumerate(all_names) if j != i for n in pair]
        for tag in labels:
            # Walk up to the smallest block holding BOTH fighters of this
            # bout and NO fighters from other bouts.
            block, txt = tag.parent, ""
            for _ in range(5):
                if block is None:
                    break
                txt = block.get_text(" ", strip=True).lower()
                if any(n in txt for n in other_names):
                    block = None
                    break
                if name_a in txt and name_b in txt:
                    break
                block = block.parent
            if block is None or not (name_a in txt and name_b in txt):
                continue

            # Winner = fighter name nearest to the WIN label (edge to edge),
            # measured in the label's own position within this block.
            before = []
            for s in block.strings:
                if s is tag:
                    break
                before.append(s.strip())
            label_pos = len(" ".join(x for x in before if x).lower()) + 1
            def dist(name):
                p = txt.find(name)
                return min(abs(p - label_pos), abs(p + len(name) - label_pos))
            winner = "a" if dist(name_a) <= dist(name_b) else "b"

            method = "Decision"
            if re.search(r"\b(t?ko|knockout)\b", txt):
                method = "KO/TKO"
            elif re.search(r"\b(submission|sub)\b", txt):
                method = "Submission"
            elif re.search(r"\bdraw\b", txt):
                method, winner = "Draw", "draw"

            round_num = None
            rm = re.search(r"\b(?:round|rd\.?|r)\s*([1-5])\b", txt)
            if rm:
                round_num = int(rm.group(1))

            f["result"] = {"winner": winner, "method": method, "round": round_num}
            break


def _athlete_slug(href: str) -> str:
    """Profile slug of an athlete link ('' for any other link)."""
    href = (href or "").rstrip("/")
    return href.split("/")[-1].lower() if "/athletes/" in href else ""


def read_matchups(soup: BeautifulSoup) -> tuple[list[dict], dict, list[str]]:
    """The card as the page itself lays it out: one <div class="event-matchup">
    per bout, holding
      .title            the bout's own label ("Flyweight Muay Thai", "105 LBS Kickboxing")
      a.face.face1/2    the two fighters' photo links, left and right, each
                        with the result sticker inside (see sticker_mark)
      .stats            a table with the two names as plain profile links
    Returns (bouts, result marks by profile slug, problems). A name is only
    ever read from a link WITHOUT a sticker, so a result can't become a name.
    A block that links to fewer than two fighters (an opponent still to be
    announced) is not a bout yet and is left out, and so is a bout the page
    shows a second time. A block that can't be read — its fighters can't be
    named, or it links to two fighters but not through the photo links — goes
    into problems, and the caller gives the page up."""
    bouts, marks, problems = [], {}, []
    seen = set()
    for block in soup.select("div.event-matchup"):
        faces = [block.select_one("a.face.face1[href]"), block.select_one("a.face.face2[href]")]
        if not all(faces) or not all(_athlete_slug(f["href"]) for f in faces):
            # No opponent yet — or the photo links are no longer marked up
            # the way this reader knows. Two fighters in the block means the
            # second: say so, or every card would quietly stop updating.
            linked = {_athlete_slug(a["href"]) for a in block.find_all("a", href=True)} - {""}
            if len(linked) >= 2:
                problems.append(f"a bout block links to {len(linked)} fighters ({', '.join(sorted(linked)[:2])}) "
                                f"but not with the a.face.face1 / a.face.face2 photo links")
            continue
        # The same two fighters again (a featured bout repeated in the card
        # list, say) is the same bout: two bouts with one fight key can't be
        # stored. Its stickers still count, in case only the copy has them.
        who = frozenset(_athlete_slug(f["href"]) for f in faces)
        again = who in seen
        seen.add(who)
        pair = []
        for face in faces:
            slug = _athlete_slug(face["href"])
            name = ""
            for a in block.find_all("a", href=True):
                if a is face or _athlete_slug(a["href"]) != slug or a.select_one(".sticker") is not None:
                    continue
                name = a.get_text(strip=True) or (a.get("title") or "").strip()
                if len(name) > 1:
                    break
                name = ""
            if not name and not again:
                problems.append(f"no name found for {face['href']}")
            mark = sticker_mark(face)
            if mark:
                marks.setdefault(slug, mark)
            else:
                sticker = face.select_one(".sticker")
                said = sticker.get_text(" ", strip=True) if sticker else ""
                if said:
                    # Not fatal: the bout just gets no result from this page.
                    print(f"::warning title=ONE unknown result sticker::{slug}: \"{said[:60]}\" — "
                          f"scraper/scrape.py sticker_mark() doesn't know this one; the bout gets no result.")
            pair.append({"name": name, "href": face["href"], "slug": slug})
        if again:
            continue
        title = block.select_one(".title")
        label = re.sub(r"\s+", " ", title.get_text(" ", strip=True)) if title else ""
        bouts.append({"label": label, "a": pair[0], "b": pair[1]})
    return bouts, marks, problems


def read_athlete_links(soup: BeautifulSoup) -> tuple[list[dict], dict]:
    """The card from a page WITHOUT bout blocks (older layout, or a redesign):
    every athlete profile link in page order, two by two. Labels are matched
    to bouts by position, which is why read_matchups() is preferred — one
    label this misses ("105 LBS Kickboxing") shifts all the labels after it.
    Returns (bouts, result marks by profile slug)."""
    # Discipline labels — collect them in order
    disc_labels = []
    for s in soup.stripped_strings:
        s = s.strip()
        if re.match(r"^(Atom|Straw|Fly|Bantam|Feather|Light|Welter|Middle|Heavy|Women)", s):
            if any(d in s for d in ["MMA", "Muay Thai", "Kickboxing", "Grappling"]):
                disc_labels.append(s)

    # Fighter pairs — find all athlete profile links.
    # After an event, onefc.com adds a second link to the WINNER's profile
    # whose text is the result, e.g. "WIN" + "Knockout (R2)" + "KO (R2)".
    # Those are result markers, not fighters — treating them as names
    # shifted every pairing on the first real results page (FF176).
    athlete_links = []
    result_marks = {}  # profile slug -> {"outcome", "text"}
    for a in soup.find_all("a", href=True):
        href = a["href"].rstrip("/")
        # Skip the generic "/athletes" directory link
        if href.endswith("/athletes") or href == "/athletes":
            continue
        if "/athletes/" in a["href"]:
            slug = href.split("/")[-1].lower()
            # A link holding a result sticker is never a name, whatever it
            # says ("No Contest" + "NC" once became both fighters' names).
            if a.select_one(".sticker") is not None:
                mark = sticker_mark(a)
                if mark:
                    result_marks.setdefault(slug, mark)
                continue
            name = a.get_text(strip=True)
            spaced = a.get_text(" ", strip=True)
            mark = RESULT_MARK.match(spaced) or RESULT_MARK_JOINED.match(name)
            # A marker word on its own, or followed by how the bout ended
            # ("WIN TKO (R2)"), is a result. Followed by anything else it is
            # the start of a fighter's name: "NC Fairtex".
            if mark and mark.re is RESULT_MARK and not RESULT_REST.match(spaced[mark.end():]):
                mark = None
            if mark:
                result_marks.setdefault(slug, {"outcome": mark.group(1).upper(),
                                               "text": a.get_text(" ", strip=True)})
                continue
            # Skip empty, single-char, or generic nav text
            if name and len(name) > 1 and name.lower() not in ("all athletes", "athletes", "view all"):
                athlete_links.append({"name": name, "href": a["href"], "slug": slug})

    # Deduplicate by profile (same athlete linked from photo + name)
    seen = set()
    unique = []
    for al in athlete_links:
        if al["slug"] not in seen:
            seen.add(al["slug"])
            unique.append(al)

    bouts = []
    for i in range(0, len(unique) - 1, 2):
        n = i // 2
        bouts.append({"label": disc_labels[n] if n < len(disc_labels) else "",
                      "a": unique[i], "b": unique[i + 1]})
    return bouts, result_marks


# What a result sticker says when it's mistaken for a fighter's name:
# "No ContestNC", "NC", "DRAW", "WIN", or a marker word followed by a method
# with its round — "WIN TKO (R2) TKO (R2)". Deliberately NOT "starts with
# Win": Win Ko Ko, Winner Sor Sommai, Draw Jitmuangnon and NC Fairtex are
# people (or could be), and no person's name ends in "(R2)".
STICKER_AS_NAME = re.compile(
    r"^\s*(?:no\s*contest|nc)(?:[\s/]*(?:no\s*contest|nc))*\s*$"
    r"|^\s*(?:draw|wins?|winner)\s*$"
    r"|^\s*(?:no\s*contest|nc|draw|wins?|winner).*\(\s*r(?:ound)?\s*\d\s*\)", re.I)


def unreadable_names(fights: list[dict]) -> list[str]:
    """Reasons this card can't be what the page meant: a "fighter" named like
    a result sticker, or a bout between two fighters of the same name."""
    bad = []
    for f in fights:
        a, b = f["fighter_a"]["name"], f["fighter_b"]["name"]
        bad += [f'"{n}" is a result, not a fighter' for n in (a, b)
                if STICKER_AS_NAME.match(n) or RESULT_MARK_JOINED.match(n)]
        if _fighter_key(a) == _fighter_key(b):
            bad.append(f'"{a}" is listed against "{b}"')
    return bad


def parse_event(soup: BeautifulSoup, url: str) -> dict | None:
    """Parse one event page into structured JSON.

    None means "no card could be read from this page" — no bouts on it yet,
    or what was read can't be right (see unreadable_names). Callers keep the
    card they saved earlier in that case; they never write a half-read one:
    a wrong name would go up on the site, and a bout that can't be told from
    the saved one would be taken for a new fight."""

    # Title
    title_el = soup.find("title")
    raw_title = title_el.text.strip() if title_el else ""
    event_name = raw_title.split(" - ")[0].split(" on ")[0].strip()
    subtitle = ""
    if ":" in event_name:
        event_name, subtitle = event_name.split(":", 1)
        event_name = event_name.strip()
        subtitle = subtitle.strip()

    # Venue — grab first meaningful location text
    venue = ""
    for s in soup.stripped_strings:
        if any(kw in s for kw in ["Stadium", "Arena", "Buntai", "Coliseum", "Dome"]):
            if len(s) < 80:
                venue = s.strip()
                break

    # Bouts: from the page's own bout blocks when it has them, else from
    # the athlete links in page order. Never both: on a page with blocks the
    # links-in-order reader would pair fighters across bouts whenever a
    # block was left out.
    if soup.select_one("div.event-matchup"):
        bouts, result_marks, problems = read_matchups(soup)
    else:
        (bouts, result_marks), problems = read_athlete_links(soup), []
        # Every onefc.com event page has had bout blocks since at least
        # November 2026 (all saved pages in tests/_fixtures do). A page with
        # athlete links but no blocks means the layout has changed, and the
        # pairing by link order is a guess: say so on every run.
        if bouts:
            print(f"::warning title=ONE page read the old way::{url} has no bout blocks (div.event-matchup); "
                  f"its {len(bouts)} bouts were paired by the order of the fighter links. Check this card on "
                  f"the site against onefc.com — the page layout may have changed (scraper/scrape.py read_matchups).")

    # (Country/flag enrichment happens in enrich_fighters via profile pages)
    fights = []
    for i, bout in enumerate(bouts):
        fa, fb = bout["a"], bout["b"]
        label = bout["label"] or f"Bout {i+1}"
        fights.append({
            "id": i + 1,
            "label": label,
            "discipline": classify_discipline(label),
            "fighter_a": {
                "name": fa["name"],
                "country": "",
                "flag": "",
                "profile": urljoin(BASE, fa["href"]),
                "_slug": fa["slug"],
            },
            "fighter_b": {
                "name": fb["name"],
                "country": "",
                "flag": "",
                "profile": urljoin(BASE, fb["href"]),
                "_slug": fb["slug"],
            },
        })

    problems += unreadable_names(fights)
    if problems:
        print(f"::warning title=ONE page not readable::{url}: {'; '.join(problems[:4])} — the page layout may have "
              f"changed (scraper/scrape.py read_matchups). Card not updated from this page; the saved one is kept.")
        return None

    if not fights:
        return None

    # Mark main event
    if fights:
        fights[0]["main_event"] = True

    # Date first — status and results depend on it
    event_date = detect_event_date(soup)
    past = event_is_past(event_date, results_shown=bool(result_marks))
    if result_marks and not past:
        print(f"::warning title=ONE results not read::{url} shows results but is dated "
              f"{event_date or 'unknown'}, which hasn't come yet — results left for a later run.")
    detect_results(soup, fights, past, result_marks)
    for f in fights:
        f["fighter_a"].pop("_slug", None)
        f["fighter_b"].pop("_slug", None)
    # On the event's own day the card may still be going on: the results
    # that are up are read (and settled), but the card is only "completed"
    # once every bout on the page has one. "completed" is what the Discord
    # feed waits for to post a card's results, once — from a half-read card
    # it would post the prelims and never the main event, which is fought
    # last. From the next day on the date alone decides, as it always did.
    completed = past and (event_is_past(event_date) or all(f["result"] for f in fights))

    event = {
        "name": event_name,
        "subtitle": subtitle,
        "date": event_date,
        # When picks close (start_time.py). Left out when the page gives no
        # usable time: picks then close at 00:00 UTC on the day.
        "start": card_start_from_page(soup, event_date, url),
        "venue": venue,
        "url": url,
        # The last part of the page's address ("one-friday-fights-181"): how
        # this event is found again next run, whatever onefc.com calls it by then.
        "source_id": fight_identity.one_event_id(url),
        "status": "completed" if completed else "upcoming",
        "fight_count": len(fights),
        "fights": fights,
    }
    if not event["start"]:
        del event["start"]
    return event


def flag_from_code(code: str) -> str:
    """'br' -> 🇧🇷 (regional-indicator letters), '' for anything that isn't 2 letters."""
    code = (code or "").strip().upper()
    if len(code) != 2 or not code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code)


def extract_country(soup: BeautifulSoup) -> tuple[str, str]:
    """(country name, flag) from the COUNTRY field of a ONE athlete profile.

    The profile has a block like
      <div class="attr"><h5 class="title">Country</h5>
        <div class="value"><a href=".../athletes/country/br/">Brazil</a></div></div>
    Only that field is trusted. Bios mention where fighters train ("moved to
    Phuket, Thailand") and the site's language menu says "INDONESIA", so
    scanning page text gave wrong flags. No field -> ("", ""), never a guess.
    """
    for attr in soup.select(".attributes .attr, .attr"):
        title = attr.select_one(".title")
        if not title or title.get_text(strip=True).lower() not in ("country", "nationality"):
            continue
        value = attr.select_one(".value")
        if not value:
            continue
        name = value.get_text(" ", strip=True)
        link = value.select_one("a[href]")
        m = re.search(r"/country/([a-z]{2})/?", link["href"]) if link else None
        flag = flag_from_code(m.group(1)) if m else COUNTRY_FLAGS.get(name, "")
        return name, flag
    return "", ""


def parse_record(text: str) -> str:
    """Fighter record as "W-L-D" from a ONE profile page.

    onefc.com shows it as separate labels ("Wins - 11", "Losses - 5"),
    not a single string. The old "\\d-\\d-\\d" search found nothing on most
    pages and could match part of a date ("2026-10-30" -> "026-10-30").
    """
    w = re.search(r"\bWins\b\W{0,6}(\d{1,3})\b", text)
    l = re.search(r"\bLosses\b\W{0,6}(\d{1,3})\b", text)
    if w and l:
        d = re.search(r"\bDraws\b\W{0,6}(\d{1,3})\b", text)
        return f"{w.group(1)}-{l.group(1)}-{d.group(1) if d else 0}"
    # Fallback: an explicit "13-0-0 (W-L-D)" style string, never a bare date
    m = re.search(r"(?<![\d-])(\d{1,3})-(\d{1,3})-(\d{1,3})(?![\d-])\s*\(?\s*(?:W|Win)", text)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def enrich_fighters(event: dict, delay: float = 0.5):
    """Fetch each fighter's profile page to get their record and country."""
    for fight in event["fights"]:
        for side in ("fighter_a", "fighter_b"):
            fighter = fight[side]
            profile_url = fighter.get("profile", "")
            if not profile_url:
                continue

            print(f"    Enrich: {fighter['name']}...", end=" ", flush=True)
            soup = fetch(profile_url)
            if soup:
                text = soup.get_text(" ", strip=True)
                fighter["record"] = parse_record(text)
                fr = re.search(r"Finish Rate\W{0,10}(\d{1,3})\s*%", text)
                if fr:
                    fighter["finish_rate"] = int(fr.group(1))

                # Country + flag, from the profile's Country field only.
                # Older data guessed from page text (often wrong), so anything
                # not marked as coming from that field gets replaced or cleared.
                country, flag = extract_country(soup)
                if country:
                    fighter["country"], fighter["flag"], fighter["country_src"] = country, flag, "profile"
                elif fighter.get("country_src") != "profile":
                    fighter["country"], fighter["flag"] = "", ""

                status = fighter["record"] or "no record"
                if fighter["country"]:
                    status += f", {fighter['country']}"
                print(status)
            else:
                fighter["record"] = fighter.get("record", "")
                print("failed")

            time.sleep(delay)


# A finished event stays in the file for 14 days after its day, and its page
# is read again on every run for all of those days, even when every bout
# already has its result: onefc.com corrects results now and then (ONE
# Friday Fights 180), and the database settles picks again on a correction
# that comes within 14 days of the fight (settle_all in supabase/setup.sql).
# It used to be read for 4 days only, and a correction after that was lost.
# Cost: one page more per run for each finished card older than 4 days —
# usually one or two.
KEEP_FINISHED_DAYS = off_card.KEEP_DAYS
RECHECK_DAYS = KEEP_FINISHED_DAYS
CANCELLED = off_card.CANCELLED


def utc_now() -> datetime:
    """The moment of this run. Marks on bouts that have left their card are
    timed with it (scraper/off_card.py)."""
    return datetime.now(timezone.utc)


def _slug_of(fighter: dict) -> str:
    return (fighter.get("profile") or "").rstrip("/").split("/")[-1].lower()


def _fighter_key(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def merge_previous(new_ev: dict, old_ev: dict, still_listed: bool = False) -> tuple[dict, list[dict]]:
    """Bring what the saved card knows into the card just read from the page:
    each bout's fight key and which fighter is "A", fighter details (country,
    record...) and any result we already had — so a re-read never moves a
    pick to another key, never loses data and never re-fetches profiles.
    Which bout is which is decided in scraper/fight_identity.py, by the
    fighters' profile links rather than by how their names are spelled.

    Also returns the saved bouts the page no longer shows. They stay on the
    card, after the page's own bouts: a bout that is pulled is kept in the
    data file until its card leaves it (see scraper/off_card.py for what
    happens to it there — this function only keeps it).

    still_listed=False (an event that has left onefc.com's upcoming list):
      the saved event name, subtitle and venue are kept.
    still_listed=True (an event on the upcoming list): the page's name,
      subtitle and venue are used."""
    report = _merge(new_ev, old_ev, still_listed)
    return new_ev, report["unseen"]


def _merge(new_ev: dict, old_ev: dict, still_listed: bool) -> dict:
    """merge_previous(), returning fight_identity.merge_card()'s report."""
    if not still_listed:
        for k in ("name", "subtitle", "venue"):
            if old_ev.get(k):
                new_ev[k] = old_ev[k]
    # ids_follow_spelling: a ONE fighter's id is the end of the profile link,
    # and onefc.com corrects it together with the name.
    report = fight_identity.merge_card(new_ev, old_ev, ids_follow_spelling=True)
    fight_identity.say_what_changed(report, "ONE", new_ev.get("name") or "Event")
    off_card.keep_on_card(new_ev, report["unseen"])
    return report


def card_phase(event_date: str, today: date) -> str:
    """Where a card is in its life, by its day: not started (off_card.BEFORE),
    its day (DURING — betting is closed and the page changes by the hour) or
    over (OVER, from the day after). A card without a readable date counts as
    not started."""
    try:
        age = (today - date.fromisoformat(event_date or "")).days
    except (TypeError, ValueError):
        return off_card.BEFORE
    return off_card.BEFORE if age < 0 else off_card.DURING if age == 0 else off_card.OVER


def merge_read_card(parsed: dict, old: dict, still_listed: bool, phase: str, now: datetime) -> dict:
    """Everything that happens when a saved card's page was read again: the
    merge (merge_previous) and then the bookkeeping for saved bouts the page
    no longer shows — marked "off the card for now", counted, and cancelled
    once that is certain (off_card.after_reading)."""
    # Counted before merging — merging copies in results we already had
    page_total = len(parsed["fights"])
    page_with_result = sum(1 for f in parsed["fights"] if f.get("result"))
    report = _merge(parsed, old, still_listed)
    # A card whose start has passed stays closed whatever the page says now.
    start_time.settle(parsed, old, now, "ONE")
    off_card.after_reading(parsed, report, now, phase, "ONE", page_total, page_with_result, ids_follow_spelling=True)
    parsed["fight_count"] = len(parsed["fights"])
    return parsed


def mark_cancelled(missing: list[dict], saved_total: int, page_total: int, page_with_result: int) -> int:
    """A bout that's gone from a finished event's results page didn't happen.
    Only trust that when the page clearly shows results (at least half of
    its bouts have one) AND it matched most of the saved card (at most 2
    bouts or a quarter missing) — so a half-loaded or mis-read page can
    never cancel a whole card. (The rule itself lives in off_card.py, where
    the UFC scraper uses it too.)"""
    return off_card.results_page_cancels(missing, saved_total, page_total, page_with_result, "ONE")


def _fighters_of(ev: dict | None) -> set:
    """Every fighter of a card, by name and by profile link (a name may have
    been respelled): to tell whether a page still shows the card we saved."""
    return {x for f in (ev or {}).get("fights", []) for s in ("fighter_a", "fighter_b")
            for x in (_fighter_key(f[s]["name"]), _slug_of(f[s])) if x}


def shows_no_card(soup: BeautifulSoup) -> bool:
    """A page that loaded and has no fight card on it at all: no bout block
    and not one link to a fighter. (A page with bouts on it that this reader
    can't make sense of is something else: unreadable, not empty.)"""
    return not soup.select_one("div.event-matchup") and not any(
        _athlete_slug(a["href"]) for a in soup.find_all("a", href=True))


def read_unlisted_card(old: dict, today: date, now: datetime, others_read: bool = True) -> dict:
    """A saved card that hasn't started and that onefc.com's events page no
    longer lists. It is not taken off the site (it used to be): the events
    page alone doesn't say the card is off, and a card that left the file
    lost its fight keys. Its own page is asked instead.

      * The page still shows the card: nothing happened — the card is
        updated from it like a listed one (a new date included, if it was
        postponed), and the run says so.
      * onefc.com says there is no such page, or the page holds no card at
        all, or another card altogether: counted, and after enough such runs
        the card is declared cancelled (off_card.not_listed). Only in a run
        in which another card's page WAS read properly (others_read) — if no
        card page can be read at all, the trouble is with the site or with
        this reader, not with this card.
      * Anything else — the page didn't load, or it has bouts on it that
        couldn't be read: no answer. The card stays exactly as saved and
        nothing is counted, as for a listed card whose page fails."""
    url, name, day = old["url"], old.get("name"), old.get("date") or "no date"
    print(f"\n  [not on the events page] {name} ({day}) — asking its own page")
    soup = fetch(url)
    parsed = parse_event(soup, url) if soup else None
    if parsed and _fighters_of(old) & _fighters_of(parsed):
        ev = merge_read_card(parsed, old, True, card_phase(parsed.get("date"), today), now)
        print(f"::warning title=ONE card not on the events page::{ev.get('name')} ({ev.get('date') or 'no date'}) is "
              f"not on onefc.com's events page any more, but its own page ({url}) still shows the card. It stays on "
              f"the site and keeps taking picks. If the event was called off, its picks are refunded once that page "
              f"goes too, or 10 days after its date.")
        return ev
    gone = url in NO_SUCH_PAGE if soup is None else bool(parsed) or shows_no_card(soup)
    if gone and others_read:
        off_card.not_listed(old, now, "ONE", "onefc.com's events page")
    else:
        why = ("no other card's page could be read in this run either" if gone
               else "its own page didn't load" if soup is None else "its own page couldn't be read")
        print(f"::warning title=ONE card not updated::{name} ({day}) is not on onefc.com's events page any more, and "
              f"{why} — so this run can't tell whether the card is off. It is kept exactly as saved; nothing is "
              f"counted against it.")
    return old


def keep_start_on_the_saved_day(parsed: dict, old: dict, page_day: str | None = None) -> None:
    """A re-read card keeps its saved day (recheck_recent_events), but the
    page's start time was only checked against the page's OWN day. A page
    that now gives another day (moved, or wrong) would bring a start that is
    not on the card's day, and reopen picks on a card being fought.
    page_day: the day the page itself gives now (before the saved day was put
    back on the card). When it is not the saved day, the page's start is not
    used at all, even if the hour could still be on the saved day somewhere
    in the world (a page moved by just one day). The same when the start
    can't be on the saved day anywhere. Then picks close at the saved start
    or at 00:00 UTC on the saved day, whichever is earlier (closing early is
    harmless, closing late is not), and a yellow note says so in the run log."""
    stated = start_time.read(parsed.get("start"))
    if stated is None:
        return
    saved_day = str(parsed.get("date") or "")[:10]
    moved = bool(page_day) and bool(saved_day) and str(page_day)[:10] != saved_day
    if not moved and start_time.fits_the_day(stated, parsed.get("date")):
        return
    parsed.pop("start", None)
    saved = start_time.read(old.get("start"))
    midnight = start_time.day_start(parsed.get("date"))
    if saved is not None and (midnight is None or saved < midnight):
        parsed["start"] = start_time.stamp(saved)
    why = (f"the page now gives another day ({str(page_day)[:10]}) and a start ({start_time.stamp(stated)})"
           if moved else f"the page now gives a start ({start_time.stamp(stated)}) that is not on the card's day")
    print(f"::warning title=ONE start time not used::{parsed.get('name') or old.get('name')} "
          f"({parsed.get('date')}): {why}; picks close at {parsed.get('start') or '00:00 UTC on that day'} "
          f"instead. Check the date on {parsed.get('url') or old.get('url') or 'the event page'}.")


def recheck_recent_events(out_file: Path, scraped_urls: set, today: date | None = None,
                          unread_urls: set | None = None, now: datetime | None = None,
                          others_read: bool = True) -> list[dict]:
    """Every event from the previous run that the upcoming list didn't cover
    in this one. None of them is dropped before its time:

      * a finished event stays for KEEP_FINISHED_DAYS (14) after its day, so
        late results arrive and late visitors' picks still settle. Its page
        is re-read on every run for those 14 days (RECHECK_DAYS), so a
        result the page corrects reaches the file and the database;
      * an event that hasn't started and has left the upcoming list is kept
        and its own page is asked (read_unlisted_card).

    unread_urls: events that ARE on the upcoming list but whose page failed
    to load or couldn't be read this run. Their saved cards are kept as they
    are — a bad page must not take an upcoming card (and the picks on it)
    off the site.
    others_read: was any listed card's page read properly in this run? (See
    read_unlisted_card.)"""
    today = today or date.today()
    now = now or utc_now()
    unread_urls = unread_urls or set()
    # The saved events, each fight with its key (see fight_identity.stamp_saved)
    previous = fight_identity.load_saved(out_file, "ONE")
    if previous is None:
        return []
    # An event is "the same event" by the last part of its address, so a
    # trailing slash more or less can't make it be handled twice.
    scraped = {fight_identity.one_event_id(u) for u in scraped_urls}

    kept = []
    for old in previous:
        url, ev_date = old.get("url"), old.get("date") or ""
        if not url or url in scraped_urls or fight_identity.event_id(old) in scraped:
            continue
        try:
            age = (today - date.fromisoformat(ev_date)).days
        except ValueError:
            age = None  # saved without a date: the page never gave one
        if url in unread_urls and (age is None or age < 0):
            print(f"\n  [page not read, keeping saved card] {old.get('name')} ({ev_date or 'no date'})")
            print(f"::warning title=ONE card not updated::{old.get('name')}: {url} didn't load or gave no "
                  f"readable card this run — the card saved earlier is shown unchanged.")
            old.pop("unlisted", None)       # it is on the events page (again)
            kept.append(old)
            continue
        if age is None or age < 0:
            # Not started, and onefc.com's events page doesn't list it any
            # more (called off? postponed?). Kept, and its own page is asked.
            # A card declared cancelled that never had a date can't age out
            # by its date: it goes 14 days after it was declared cancelled.
            if not (age is None and off_card.cancelled_long_ago(old, now)):
                kept.append(read_unlisted_card(old, today, now, others_read))
            continue
        if age > KEEP_FINISHED_DAYS:
            continue  # too old

        print(f"\n  [re-check finished] {old.get('name')} ({ev_date})")
        soup = fetch(url)
        parsed = parse_event(soup, url) if soup else None
        # Is this still the card we saved? At least one fighter in common,
        # by name or by profile link (a name may have been respelled).
        if parsed and _fighters_of(old) & _fighters_of(parsed):
            # A saved bout the results page doesn't show is kept; from the
            # day after the event it is cancelled when the page clearly
            # shows the card's results (off_card.after_reading).
            # A finished card keeps the day it was saved with (and so its start).
            page_day = parsed.get("date")
            parsed["date"] = ev_date or parsed.get("date")
            keep_start_on_the_saved_day(parsed, old, page_day)
            ev = merge_read_card(parsed, old, False, off_card.OVER if age > 0 else off_card.DURING, now)
        else:
            # Page failed or looks totally different — keep what we had.
            print("  -> couldn't re-read the page, keeping saved card", file=sys.stderr)
            ev = old
        if age > 0:
            ev["status"] = "completed"
        ev["fight_count"] = len(ev.get("fights", []))
        n_res = sum(1 for f in ev.get("fights", []) if f.get("result"))
        print(f"  -> {n_res}/{ev['fight_count']} results")
        if age > 0 and n_res == 0:
            print(f"::warning title=ONE results missing::{ev.get('name')} finished but no results "
                  f"were found on {url} — the results reader may need updating.")
        else:
            print(f"::notice title=ONE results::{ev.get('name')}: {n_res}/{ev['fight_count']} results")
        kept.append(ev)
    return kept


def _has_started(ev: dict, today: date) -> bool:
    """Is this saved event's day here (or past)? An event saved without a
    readable date counts as not started, as in recheck_recent_events()."""
    try:
        return date.fromisoformat(ev.get("date") or "") <= today
    except (TypeError, ValueError):
        return False


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="data", help="Output directory for events.json")
    parser.add_argument("--enrich", action="store_true",
                        help="Fetch fighter profiles for win/loss records (slower)")
    parser.add_argument("--max", type=int, default=4, help="Max events to scrape")
    args = parser.parse_args()

    print("=== Pick A Fight Scraper ===")
    print(f"Fetching {EVENTS_URL}...")

    now = utc_now()
    NO_SUCH_PAGE.clear()
    listing = fetch(EVENTS_URL)
    if not listing:
        print("Could not load events page.", file=sys.stderr)
        sys.exit(1)

    event_links = discover_events(listing)
    print(f"Found {len(event_links)} event links, scraping up to {args.max}")

    # The cards as the previous run saved them. Every card read below is
    # merged with its saved self, so a bout keeps its fight key and its A/B
    # order whatever the page calls the fighters today. No saved file (the
    # very first run) or an unreadable one: every bout is simply new.
    out_file = Path(args.out) / "events.json"
    saved = fight_identity.load_saved(out_file, "ONE") or []
    keys_in_use = fight_identity.keys_in(saved) | fight_identity.keys_in(
        fight_identity.load_saved(Path(args.out) / "ufc_events.json", "UFC"))
    # Keys of cancelled bouts whose card has left a data file. They are not
    # given to another bout (fight_identity.retire_keys says why).
    retired = fight_identity.load_retired(out_file)
    retired_anywhere = {**fight_identity.load_retired(Path(args.out) / "ufc_events.json"), **retired}

    # Every event onefc.com lists right now, by the last part of its address.
    listed_now = {fight_identity.one_event_id(e["url"]) for e in event_links}
    moved = []      # saved cards found again under a new address in this run

    # A fight's key lives in the data file, with the fight. A card that left
    # the file for a run would come back as a new card, and any bout whose
    # names or corners had changed since it was first seen would come back
    # under another key, leaving its picks behind. So a card we have that
    # hasn't started is read on every run for as long as onefc.com lists it —
    # also when newly announced events have pushed it further down the list
    # than --max. Cards we don't have yet are still only taken from the top.
    to_come = {fight_identity.event_id(ev) for ev in saved if not _has_started(ev, date.today())}
    to_read = event_links[:args.max] + [e for e in event_links[args.max:]
                                        if fight_identity.one_event_id(e["url"]) in to_come]
    # A saved card that hasn't started and is not on the list under its
    # address may be on it under a NEW address, further down than --max.
    # Before such a card is treated as gone (recheck_recent_events), the rest
    # of the list is read too — only to look for it: a card found there that
    # we don't have is still not taken. (Not for a card that was already
    # declared cancelled: there is nothing left to save on it.)
    called_off = {fight_identity.event_id(ev) for ev in saved
                  if isinstance(ev.get("unlisted"), dict) and ev["unlisted"].get("cancelled")}
    only_to_look = []
    if to_come - listed_now - called_off:
        only_to_look = [e for e in event_links if e not in to_read]
        to_read = to_read + only_to_look

    results = []
    unread = set()  # listed, but the page didn't load or gave no readable card
    for ev in to_read:
        print(f"\n  [{ev['slug']}]")
        soup = fetch(ev["url"])
        if not soup:
            unread.add(ev["url"])
            continue

        parsed = parse_event(soup, ev["url"])
        if parsed:
            print(f"  -> {parsed['fight_count']} fights")

            if args.enrich and ev not in only_to_look:
                enrich_fighters(parsed)

            old = fight_identity.find_event(parsed, saved)
            if not old:
                # Not found by its address. Before taking it for a new card:
                # is it a saved card whose address onefc.com has changed?
                old = fight_identity.find_moved_event(
                    parsed, saved, listed_now | {fight_identity.event_id(m) for m in moved}, ids_follow_spelling=True)
                if old:
                    moved.append(old)
                    fight_identity.say_moved("ONE", parsed, old)
                elif ev in only_to_look:
                    print("  -> not a card we have; not taken (further down the list than --max)")
                    continue
            if old:
                # Saved bouts the page doesn't show this run stay on the card,
                # marked "off the card for now"; they are only cancelled when
                # that is certain (scraper/off_card.py).
                parsed = merge_read_card(parsed, old, True, card_phase(parsed.get("date"), date.today()), now)
            results.append(parsed)
        else:
            unread.add(ev["url"])
            print("  -> no readable card, skipping")

    # Finished events drop off onefc.com's upcoming list, so without this
    # they'd vanish the day after (before results are read) and picks on
    # them would never settle. Re-check them by their saved URL.
    # (A card found again under a new address counts as read under its old
    # one too — otherwise its saved copy would be kept next to it, and the
    # same keys would be in the file twice.)
    done_urls = {e["url"] for e in results} | {m["url"] for m in moved if m.get("url")}
    results += recheck_recent_events(out_file, done_urls, unread_urls=unread, now=now, others_read=bool(results))

    # Bouts seen for the first time get their fight key here, once. Every
    # other bout already carries the key it was given when it was first seen.
    fight_identity.give_first_keys(results, "ONE", keys_in_use, retired=retired_anywhere)

    # Safety net: never overwrite good data with an empty scrape.
    # Exit non-zero so the GitHub Actions run shows a red X.
    if not results:
        print("\n[!] Scraped 0 events — keeping previous data/events.json. "
              "The site layout may have changed.", file=sys.stderr)
        sys.exit(1)

    # Write output
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "events.json"

    output = {
        "scraped_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "onefc.com",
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

    print(f"\n✓ Wrote {len(results)} events to {out_file}")


if __name__ == "__main__":
    main()
