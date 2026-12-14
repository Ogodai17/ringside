"""Small pure helpers in scraper/scrape.py, on hand-written input."""
import re
from collections import Counter
from datetime import date

import pytest
from bs4 import BeautifulSoup

import scrape
import truth_one as truth


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


# ── detect_event_date ───────────────────────────────────────────────────────

def artwork_dates(page):
    """(tag name, date) for every YYMMDD artwork code on the page, in page
    order — counted here separately from detect_event_date()."""
    out = []
    for tag in page.find_all(["meta", "img", "source"]):
        for attr in ("content", "src", "srcset", "data-src"):
            for yy, mm, dd in re.findall(r"/(\d{2})(\d{2})(\d{2})-[A-Za-z]", tag.get(attr) or ""):
                out.append((tag.name, f"20{yy}-{mm}-{dd}"))
    return out


@pytest.mark.parametrize("slug", list(truth.EVENTS))
def test_date_from_saved_page(one_soup, slug):
    """Every saved page also shows artwork for OTHER events (the "upcoming
    events" strip in the menu), so the date is the most common artwork code,
    not the first one and not the only one."""
    got = scrape.detect_event_date(one_soup(slug), today=date(2026, 12, 14))
    assert got == truth.EVENTS[slug]["date"]
    # ...and it agrees with the local start date in the page's ld+json block
    assert got == truth.EVENTS[slug]["start"][:10]


@pytest.mark.parametrize("slug", list(truth.EVENTS))
def test_saved_page_carries_other_events_artwork(one_soup, slug):
    """What makes the date hard on a real page — if the saved pages lose
    this, test_date_from_saved_page stops testing the vote."""
    own = truth.EVENTS[slug]["date"]
    counts = Counter(d for _, d in artwork_dates(one_soup(slug)))
    assert counts == truth.ARTWORK_DATES[slug]
    others = {d: n for d, n in counts.items() if d != own}
    assert others and all(d in ("2026-12-18", "2026-12-19") for d in others)
    assert counts[own] > max(others.values())            # the vote is won...
    if slug in truth.FINISHED:
        assert counts[own] - sum(others.values()) == 2    # ...but only just, on a finished event's page


@pytest.mark.parametrize("slug", list(truth.EVENTS))
def test_first_artwork_image_belongs_to_the_next_upcoming_event(one_soup, slug):
    """The first <img> with a date code is the menu's next upcoming event
    (FF183, 2026-12-18) — taking it would give four of these five pages the
    wrong date."""
    codes = artwork_dates(one_soup(slug))
    assert next(d for tag, d in codes if tag == "img") == "2026-12-18"
    assert codes[0] == ("meta", truth.EVENTS[slug]["date"])      # og:image comes first and is the page's own
    assert scrape.detect_event_date(one_soup(slug), today=date(2026, 12, 14)) == truth.EVENTS[slug]["date"]


def test_date_from_artwork_code_beats_page_text():
    html = """<meta property="og:image" content="https://cdn.onefc.com/x/261030-BKK-OFF176_TIC36-1800x1200px.jpg">
              <img src="https://cdn.onefc.com/x/261030-BKK-OFF176-poster.jpg">
              <img src="https://cdn.onefc.com/x/261107-BKK-OFF177-poster.jpg">
              <p>Published September 1, 2026</p>"""
    assert scrape.detect_event_date(soup(html), today=date(2026, 10, 1)) == "2026-10-30"


def test_date_ignores_article_published_time():
    html = '<meta property="article:published_time" content="2026-09-01T10:00:00+00:00"><p>No date here</p>'
    assert scrape.detect_event_date(soup(html), today=date(2026, 10, 1)) == ""


def test_date_ignores_impossible_artwork_code():
    html = '<img src="https://cdn.onefc.com/x/269945-BKK-poster.jpg"><p>Live on October 30, 2026</p>'
    assert scrape.detect_event_date(soup(html), today=date(2026, 10, 1)) == "2026-10-30"


@pytest.mark.parametrize("text,want", [
    ("Live from Bangkok on October 30, 2026 in primetime", "2026-10-30"),
    ("Live from Bangkok, 30 October 2026", "2026-10-30"),
    ("October 30 2026", "2026-10-30"),
    ("Nothing to see", ""),
    ("February 30, 2026", ""),
])
def test_date_from_text(text, want):
    assert scrape.detect_event_date(soup(f"<p>{text}</p>"), today=date(2026, 10, 1)) == want


@pytest.mark.parametrize("today,want", [
    (date(2026, 10, 1), "2026-10-30"),
    (date(2026, 12, 20), "2026-10-30"),
    (date(2027, 6, 1), "2027-10-30"),
    (date(2026, 1, 5), "2025-10-30"),
])
def test_date_without_year_picks_the_nearest_year(today, want):
    assert scrape.detect_event_date(soup("<p>returns on October 30 with a stacked card</p>"), today=today) == want


# ── event_is_past ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("event_date,want", [
    ("2026-12-13", True),
    ("2026-12-04", True),
    ("2026-12-15", False),
    ("2027-01-16", False),
    ("", False),
    ("not a date", False),
])
def test_event_is_past(event_date, want):
    assert scrape.event_is_past(event_date, today=date(2026, 12, 14)) is want


def test_event_is_past_reads_the_clock_when_no_day_is_given(one_today):
    one_today("2026-12-14")
    assert scrape.event_is_past("2026-12-13") is True
    assert scrape.event_is_past("2026-12-15") is False


# ── result markers ──────────────────────────────────────────────────────────

A, B = {"_slug": "fighter-a"}, {"_slug": "fighter-b"}


def mark(text):
    return {"outcome": scrape.RESULT_MARK.match(text).group(1).upper(), "text": text}


# The text of a winner's sticker link exactly as the saved pages give it
@pytest.mark.parametrize("text,method,rnd", [
    ("WIN Knockout (R1) KO (R1)", "KO/TKO", 1),
    ("WIN TKO (R2) TKO (R2)", "KO/TKO", 2),
    ("WIN Submission (R3) SUB (R3)", "Submission", 3),
    ("WIN Unanimous Decision (R3) UD (R3)", "Decision", 3),
    ("WIN Split Decision (R3) SD (R3)", "Decision", 3),
    ("WIN Unanimous Decision (R5) UD (R5)", "Decision", 5),
    ("WIN", None, None),
])
def test_win_sticker(text, method, rnd):
    assert scrape.result_from_marks(A, B, {"fighter-a": mark(text)}) == {"winner": "a", "method": method, "round": rnd}
    assert scrape.result_from_marks(A, B, {"fighter-b": mark(text)}) == {"winner": "b", "method": method, "round": rnd}


def test_no_sticker_means_no_result():
    assert scrape.result_from_marks(A, B, {}) is None
    assert scrape.result_from_marks(A, B, {"someone-else": mark("WIN TKO (R2) TKO (R2)")}) is None


def test_both_marked_as_winner_is_not_guessed():
    marks = {"fighter-a": mark("WIN TKO (R2) TKO (R2)"), "fighter-b": mark("WIN TKO (R2) TKO (R2)")}
    assert scrape.result_from_marks(A, B, marks) is None


def test_draw_sticker():
    marks = {"fighter-a": mark("DRAW Majority Draw (R3) MD (R3)"), "fighter-b": mark("DRAW Majority Draw (R3) MD (R3)")}
    assert scrape.result_from_marks(A, B, marks) == {"winner": "draw", "method": "Draw", "round": 3}


@pytest.mark.parametrize("text", ["NO CONTEST", "NC", "NO CONTEST NC"])
def test_upper_case_no_contest_sticker(text):
    """Reported as a draw with method 'No Contest'. Only settle_all() refunds
    that; the site's own code for guests does not (bug G1, test_guest_settlement.py)."""
    marks = {"fighter-a": mark(text), "fighter-b": mark(text)}
    assert scrape.result_from_marks(A, B, marks) == {"winner": "draw", "method": "No Contest", "round": None}


@pytest.mark.parametrize("text,is_mark", [
    ("WIN Knockout (R2) KO (R2)", True),
    ("WINNER", True),
    ("DRAW", True),
    ("NC", True),
    ("Winnermuaythai", False),
    ("WINSTON", False),
    ("Superbest Winnermuaythai", False),
    ("Nico Carrillo", False),
    # A name can START with a marker word. Stickers are upper case, names are
    # not — so the marker must not be matched whatever its case (the cheap
    # way to recognise the mixed-case "No Contest" sticker, bug A2).
    ("Win Ko Ko", False),
    ("Win Naing Oo", False),
    ("Winner Sitkhunma", False),
    ("Draw Something", False),
    ("", False),
])
def test_result_mark_pattern(text, is_mark):
    assert bool(scrape.RESULT_MARK.match(text)) is is_mark


@pytest.mark.parametrize("text,is_mark", [
    ("WINKnockout (R2)KO (R2)", True),
    ("WINUnanimous Decision (R3)UD (R3)", True),
    ("DRAWMajority Draw (R3)", True),
    ("WINSTON CHURCHILL", False),
])
def test_result_mark_glued_to_method(text, is_mark):
    assert bool(scrape.RESULT_MARK_JOINED.match(text)) is is_mark


# ── a card with fighters called Win ─────────────────────────────────────────

def bout_block(label, a, b, winner=None, how="TKO (R2)"):
    """One bout laid out like the live page (compare tests/_fixtures): a photo
    link per fighter with the result sticker inside it, then the two names."""
    def url(name):
        return "https://www.onefc.com/athletes/%s/" % name.lower().replace(" ", "-")

    def face(n, name, won):
        sticker = (f'<div class="sticker is-win"><span><em>WIN</em> <span>{how}</span> <span>{how}</span></span></div>'
                   if won else '<div class="sticker"></div>')
        return f'<a class="face face{n}" href="{url(name)}"><img src="x.png"> {sticker}</a>'
    return f"""<div class="event-matchup"><div class="title">{label}</div>
        {face(1, a, winner == "a")} {face(2, b, winner == "b")}
        <div class="stats"><table><tr class="vs">
          <td><a href="{url(a)}" title="{a}">{a}</a></td><th>VS</th><td><a href="{url(b)}" title="{b}">{b}</a></td>
        </tr></table></div></div>"""


def test_fighter_whose_first_name_is_win_is_not_a_result_marker(one_today):
    """Burmese fighters called Win are regulars on Friday Fights cards. If
    "Win Ko Ko" were read as a WIN sticker he'd vanish from the card and every
    later bout would be paired off by one — new fight keys for the whole card."""
    one_today("2026-12-14")
    page = soup(f"""<html><head><title>ONE Friday Fights 999 - ONE Championship</title>
        <meta property="og:image" content="https://cdn.onefc.com/x/261204-BKK-OFF999-1800x1200px.jpg"></head><body>
        {bout_block("Flyweight Muay Thai", "Win Ko Ko", "Saw Min Min", winner="a")}
        {bout_block("Strawweight Muay Thai", "Kyaw Swar Win", "Win Naing Oo", winner="b", how="Unanimous Decision (R3)")}
        {bout_block("Bantamweight Muay Thai", "Draw Something", "Ilyas Musaev")}
        </body></html>""")
    ev = scrape.parse_event(page, "https://www.onefc.com/events/one-friday-fights-999/")
    assert ev["status"] == "completed"
    assert [(f["fighter_a"]["name"], f["fighter_b"]["name"], f["result"]) for f in ev["fights"]] == [
        ("Win Ko Ko", "Saw Min Min", {"winner": "a", "method": "KO/TKO", "round": 2}),
        ("Kyaw Swar Win", "Win Naing Oo", {"winner": "b", "method": "Decision", "round": 3}),
        ("Draw Something", "Ilyas Musaev", None),
    ]


# ── bout labels ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("label,want", [
    ("Featherweight MMA World Championship", "mma"),
    ("Strawweight Muay Thai", "mt"),
    ("Bantamweight Kickboxing", "kb"),
    ("Flyweight Submission Grappling World Championship", "grappling"),
    ("105 LBS Kickboxing", "kb"),
    ("Bout 7", "unknown"),
])
def test_classify_discipline(label, want):
    assert scrape.classify_discipline(label) == want


# ── events listing ──────────────────────────────────────────────────────────

def test_discover_events():
    listing = soup("""
        <a href="/events/">Events</a> <a href="/events/#upcoming">Upcoming</a>
        <a href="https://www.onefc.com/events/one-friday-fights-183/">FF183</a>
        <a href="/events/one-friday-fights-183/">FF183 again</a>
        <a href="/events/onefightnight50">FN50</a>
        <a href="/events/category/one-friday-fights/">Category</a>
        <a href="/events/one-samurai-7/#tickets">Tickets</a>
        <a href="/athletes/nico-carrillo/">Nico</a>
        <a href="https://example.com/events/other/">Elsewhere</a>""")
    assert scrape.discover_events(listing) == [
        {"url": "https://www.onefc.com/events/one-friday-fights-183/", "slug": "one-friday-fights-183"},
        {"url": "https://www.onefc.com/events/onefightnight50/", "slug": "onefightnight50"},
    ]


# ── athlete profile fields ──────────────────────────────────────────────────
# (No profile page is saved in tests/_fixtures; this markup follows the
# description in extract_country()'s own docstring.)

PROFILE = """<div class="attributes">
  <div class="attr"><h5 class="title">Height</h5><div class="value">172 CM</div></div>
  <div class="attr"><h5 class="title">Country</h5>
    <div class="value">{value}</div></div>
</div>
<p>He moved to Phuket, Thailand to train. INDONESIA</p>"""


def test_country_from_profile_field():
    page = soup(PROFILE.format(value='<a href="https://www.onefc.com/athletes/country/br/">Brazil</a>'))
    assert scrape.extract_country(page) == ("Brazil", "\U0001F1E7\U0001F1F7")


def test_country_flag_from_name_when_link_has_no_code():
    assert scrape.extract_country(soup(PROFILE.format(value="Thailand"))) == ("Thailand", "\U0001F1F9\U0001F1ED")


def test_unknown_country_has_no_flag():
    assert scrape.extract_country(soup(PROFILE.format(value="Atlantis"))) == ("Atlantis", "")


def test_no_country_field_is_never_guessed_from_the_bio():
    page = soup('<div class="attr"><h5 class="title">Height</h5><div class="value">172 CM</div></div>'
                "<p>Trains in Phuket, Thailand</p>")
    assert scrape.extract_country(page) == ("", "")


@pytest.mark.parametrize("code,want", [
    ("br", "\U0001F1E7\U0001F1F7"), ("TH", "\U0001F1F9\U0001F1ED"), ("", ""), ("bra", ""), ("b1", ""), (None, ""),
])
def test_flag_from_code(code, want):
    assert scrape.flag_from_code(code) == want


@pytest.mark.parametrize("text,want", [
    ("Wins - 11 Losses - 5", "11-5-0"),
    ("Wins 11 Losses 5 Draws 1", "11-5-1"),
    ("Wins: 3 | Losses: 0", "3-0-0"),
    ("Record 13-0-0 (W-L-D)", "13-0-0"),
    ("Event date 2026-10-30, Wins - 2", ""),
    ("Fights on 2026-10-30", ""),
    ("", ""),
])
def test_parse_record(text, want):
    assert scrape.parse_record(text) == want
