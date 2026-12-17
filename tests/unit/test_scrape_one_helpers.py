"""Small pure helpers in scraper/scrape.py, on hand-written input."""
import re
from collections import Counter
from datetime import date

import pytest
from bs4 import BeautifulSoup

import scrape
import truth_one as truth
from saved import load_one_html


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


@pytest.mark.parametrize("event_date,results_shown,want", [
    ("2026-12-14", False, False),     # today, nothing on the page yet
    ("2026-12-14", True, True),       # today, the page shows results (D3: the Friday 18:30 UTC run)
    ("2026-12-13", False, True),      # yesterday is past with or without them
    ("2026-12-15", True, False),      # results can't make a future day past
    ("", True, False),
    ("not a date", True, False),
])
def test_event_is_past_on_the_day_itself(event_date, results_shown, want):
    assert scrape.event_is_past(event_date, today=date(2026, 12, 14), results_shown=results_shown) is want


# ── the event's start time, from the page's structured data ─────────────────

def ld(doc):
    import json
    return f'<script type="application/ld+json">{json.dumps(doc)}</script>'


EVENT_LD = {"@context": "https://schema.org", "@type": "Event", "name": "ONE Friday Fights 181",
            "startDate": "2026-12-04T18:30:00+07:00"}


def test_start_from_structured_data():
    page = soup(ld({"@type": "WebSite", "name": "ONE"}) + ld(EVENT_LD))
    assert scrape.event_start_from_page(page) == "2026-12-04T18:30:00+07:00"
    assert scrape.detect_event_date(page, today=date(2026, 12, 1)) == "2026-12-04"


@pytest.mark.parametrize("doc", [
    [{"@type": "Organization"}, EVENT_LD],                                # a list of blocks
    {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, EVENT_LD]},
    {**EVENT_LD, "@type": "SportsEvent"},
    {**EVENT_LD, "@type": ["Event", "SportsEvent"]},
])
def test_start_from_other_shapes_of_structured_data(doc):
    assert scrape.event_start_from_page(soup(ld(doc))) == "2026-12-04T18:30:00+07:00"


@pytest.mark.parametrize("html", [
    "",
    '<script type="application/ld+json">{not json</script>',
    '<script type="application/ld+json"></script>',
    ld({"@type": "Article", "startDate": "2026-12-04T18:30:00+07:00"}),   # not an event
    ld({"@type": "Event", "name": "no start"}),
    ld({"@type": "Event", "startDate": 20261204}),
    ld("just a string"),
    ld(EVENT_LD) + ld({**EVENT_LD, "startDate": "2026-12-11T18:30:00+07:00"}),   # two events, two days: whose page is it?
])
def test_no_usable_start_in_structured_data(html):
    assert scrape.event_start_from_page(soup(html)) == ""


def test_date_falls_back_to_artwork_when_the_stated_start_is_unusable():
    art = '<meta property="og:image" content="https://cdn.onefc.com/x/261030-BKK-OFF176-1800x1200px.jpg">'
    for start in ("TBA", "2026-13-45T00:00:00+07:00", "20261030"):
        page = soup(ld({**EVENT_LD, "startDate": start}) + art)
        assert scrape.detect_event_date(page, today=date(2026, 10, 1)) == "2026-10-30", start
    assert scrape.detect_event_date(soup(ld(EVENT_LD) + art), today=date(2026, 10, 1)) == "2026-12-04"


# ── result markers ──────────────────────────────────────────────────────────

A, B = {"_slug": "fighter-a"}, {"_slug": "fighter-b"}


def mark(text):
    return {"outcome": scrape.RESULT_MARK.match(text).group(1).upper(), "text": text}


# The text of a winner's sticker link exactly as the saved pages give it,
# with "finish" = was it stopped early (True), did it go to the judges
# (False), or can't the sticker say (no key at all)
@pytest.mark.parametrize("text,method,rnd,finish", [
    ("WIN Knockout (R1) KO (R1)", "KO/TKO", 1, True),
    ("WIN TKO (R2) TKO (R2)", "KO/TKO", 2, True),
    ("WIN Submission (R3) SUB (R3)", "Submission", 3, True),
    ("WIN Unanimous Decision (R3) UD (R3)", "Decision", 3, False),
    ("WIN Split Decision (R3) SD (R3)", "Decision", 3, False),
    ("WIN Unanimous Decision (R5) UD (R5)", "Decision", 5, False),
    ("WIN", None, None, None),
])
def test_win_sticker(text, method, rnd, finish):
    want = {"method": method, "round": rnd, **({} if finish is None else {"finish": finish})}
    assert scrape.result_from_marks(A, B, {"fighter-a": mark(text)}) == {"winner": "a", **want}
    assert scrape.result_from_marks(A, B, {"fighter-b": mark(text)}) == {"winner": "b", **want}


# Wordings no saved page shows (A5) — written the way the saved stickers
# write theirs: long form, then short form, each with the round.
@pytest.mark.parametrize("text,want", [
    ("WIN Majority Decision (R3) MD (R3)", {"method": "Decision", "round": 3, "finish": False}),
    ("WIN Technical Knockout (R4) TKO (R4)", {"method": "KO/TKO", "round": 4, "finish": True}),
    # A disqualification is a win nobody could have picked a method for:
    # method stays unknown (method picks are refunded), but it was stopped
    # early, so round and "goes the distance" picks can settle.
    ("WIN Disqualification (R2) DQ (R2)", {"method": None, "round": 2, "finish": True}),
    ("WIN DQ (R1)", {"method": None, "round": 1, "finish": True}),
    # Unknown wording: winner only, as before — nothing else is claimed.
    ("WIN Forfeit", {"method": None, "round": None}),
    ("WIN Injury (R2) INJ (R2)", {"method": None, "round": 2}),
])
def test_win_sticker_with_other_wordings(text, want):
    assert scrape.result_from_marks(A, B, {"fighter-b": mark(text)}) == {"winner": "b", **want}


def test_no_sticker_means_no_result():
    assert scrape.result_from_marks(A, B, {}) is None
    assert scrape.result_from_marks(A, B, {"someone-else": mark("WIN TKO (R2) TKO (R2)")}) is None


def test_both_marked_as_winner_is_not_guessed():
    marks = {"fighter-a": mark("WIN TKO (R2) TKO (R2)"), "fighter-b": mark("WIN TKO (R2) TKO (R2)")}
    assert scrape.result_from_marks(A, B, marks) is None


@pytest.mark.parametrize("a_text,b_text", [
    ("WIN TKO (R2) TKO (R2)", "NO CONTEST"),
    ("NO CONTEST", "WIN TKO (R2) TKO (R2)"),
    ("NC", "DRAW Majority Draw (R3) MD (R3)"),
    ("DRAW Majority Draw (R3) MD (R3)", "WIN Unanimous Decision (R3) UD (R3)"),
])
def test_stickers_that_disagree_give_no_result(a_text, b_text, capsys):
    """One side says won, the other No Contest (or draw): not a refund, not
    a payout. Nothing is written, and the run says so."""
    assert scrape.result_from_marks(A, B, {"fighter-a": mark(a_text), "fighter-b": mark(b_text)}) is None
    assert "::warning title=ONE result stickers disagree::" in capsys.readouterr().out


@pytest.mark.parametrize("a_text,b_text", [("NO CONTEST", "NC"), ("NC", "NO CONTEST NC")])
def test_two_ways_of_writing_no_contest_agree(a_text, b_text, capsys):
    marks = {"fighter-a": mark(a_text), "fighter-b": mark(b_text)}
    assert scrape.result_from_marks(A, B, marks) == {"winner": "draw", "method": "No Contest", "round": None}
    assert "disagree" not in capsys.readouterr().out


def test_draw_sticker():
    marks = {"fighter-a": mark("DRAW Majority Draw (R3) MD (R3)"), "fighter-b": mark("DRAW Majority Draw (R3) MD (R3)")}
    assert scrape.result_from_marks(A, B, marks) == {"winner": "draw", "method": "Draw", "round": 3}


@pytest.mark.parametrize("text", ["NO CONTEST", "NC", "NO CONTEST NC"])
def test_upper_case_no_contest_sticker(text):
    """Reported as a draw with method 'No Contest', which settle_all() and
    the site's own code for guests both refund (test_guest_settlement.py)."""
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


def card_page(*blocks, date_code="261204", title="ONE Friday Fights 999 - ONE Championship"):
    return soup(f"""<html><head><title>{title}</title>
        <meta property="og:image" content="https://cdn.onefc.com/x/{date_code}-BKK-OFF999-1800x1200px.jpg"></head><body>
        <a href="/athletes/">Athletes</a> <a href="/events/#past">Results</a>
        {"".join(blocks)}
        </body></html>""")


URL_999 = "https://www.onefc.com/events/one-friday-fights-999/"


def listed(ev):
    return [(f["fighter_a"]["name"], f["fighter_b"]["name"], f["result"]) for f in ev["fights"]]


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
        ("Win Ko Ko", "Saw Min Min", {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True}),
        ("Kyaw Swar Win", "Win Naing Oo", {"winner": "b", "method": "Decision", "round": 3, "finish": False}),
        ("Draw Something", "Ilyas Musaev", None),
    ]


TRICKY = [("Win Sitjaynim", "Draw Jitmuangnon"), ("NC Fairtex", "Winner Sor Sommai"),
          ("Wins Por Lakboon", "Superbest Winnermuaythai"), ("Win Win", "Draw Draw")]


@pytest.mark.parametrize("stage", ["upcoming", "finished"])
def test_fighters_named_like_result_markers_are_still_fighters(one_today, capsys, stage):
    """Recognising the mixed-case "No Contest" sticker by ignoring case in the
    text would have swallowed every one of these. The sticker is recognised
    by where it sits and by its class instead, so a name can say anything."""
    one_today("2026-12-14")
    done = stage == "finished"
    page = card_page(
        bout_block("Flyweight Muay Thai", *TRICKY[0], winner="a" if done else None),
        bout_block("Bantamweight Muay Thai", *TRICKY[1], winner="b" if done else None, how="Unanimous Decision (R3)"),
        bout_block("Strawweight Muay Thai", *TRICKY[2], winner="b" if done else None, how="Knockout (R1)"),
        bout_block("Atomweight Muay Thai", *TRICKY[3]),
        date_code="261204" if done else "261218")
    ev = scrape.parse_event(page, URL_999)
    assert [(a, b) for a, b, _ in listed(ev)] == TRICKY
    assert ev["fights"][0]["fighter_a"]["profile"] == "https://www.onefc.com/athletes/win-sitjaynim/"
    if done:
        assert ev["status"] == "completed"
        assert [r for _, _, r in listed(ev)] == [
            {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True},
            {"winner": "b", "method": "Decision", "round": 3, "finish": False},
            {"winner": "b", "method": "KO/TKO", "round": 1, "finish": True},
            None,
        ]
    else:
        assert ev["status"] == "upcoming"
        assert [r for _, _, r in listed(ev)] == [None] * 4
    assert "::warning" not in capsys.readouterr().out


def old_layout_page(pairs, *extra):
    """The older layout (no event-matchup blocks): athlete links in page
    order, a result being a second link to the winner's profile."""
    def link(name):
        return '<a href="/athletes/%s/">%s</a>' % (name.lower().replace(" ", "-"), name)
    rows = "".join(f"<p>Flyweight Muay Thai</p><div>{link(a)} vs {link(b)}</div>" for a, b in pairs)
    return card_page(rows, *extra)


def test_fighters_named_like_result_markers_on_a_page_without_bout_blocks(one_today):
    one_today("2026-12-14")
    pairs = [p for p in TRICKY if "NC Fairtex" not in p]
    won = '<a href="/athletes/draw-jitmuangnon/"><em>WIN</em> <span>TKO (R2)</span> <span>TKO (R2)</span></a>'
    ev = scrape.parse_event(old_layout_page(pairs, won), URL_999)
    assert [(a, b) for a, b, _ in listed(ev)] == pairs
    assert ev["fights"][0]["result"] == {"winner": "b", "method": "KO/TKO", "round": 2, "finish": True}
    assert [r for _, _, r in listed(ev)][1:] == [None] * 2


def test_name_starting_with_an_upper_case_marker_word_on_a_page_without_bout_blocks(one_today):
    """M1: on a page WITHOUT bout blocks a result is recognised by its text
    alone. A marker word followed by a name ("NC Fairtex") is a fighter, not a
    result; a marker word followed by how the bout ended still is a result."""
    one_today("2026-12-14")
    pairs = [("NC Fairtex", "Winner Sor Sommai"), ("Kana", "Ranma")]
    ev = scrape.parse_event(old_layout_page(pairs), URL_999)
    assert [(a, b) for a, b, _ in listed(ev)] == pairs


def test_a_page_read_the_old_way_says_so(one_today, capsys):
    one_today("2026-12-14")
    ev = scrape.parse_event(old_layout_page([("Kana", "Ranma"), ("Akane", "Ryoga")]), URL_999)
    assert [(a, b) for a, b, _ in listed(ev)] == [("Kana", "Ranma"), ("Akane", "Ryoga")]
    out = capsys.readouterr().out
    assert out.count("::warning title=ONE page read the old way::" + URL_999) == 1
    assert "2 bouts" in out


def test_a_page_with_bout_blocks_is_not_reported_as_read_the_old_way(one_today, capsys):
    one_today("2026-12-14")
    assert scrape.parse_event(soup(load_one_html("one-friday-fights-183")), URL_999)["fights"]
    assert "read the old way" not in capsys.readouterr().out


@pytest.mark.parametrize("text,is_result", [
    # result links as the older layout wrote them
    ("<em>WIN</em> <span>Knockout (R2)</span> <span>KO (R2)</span>", True),
    ("<em>WIN</em> <span>Unanimous Decision (R3)</span> <span>UD (R3)</span>", True),
    ("<em>WIN</em> <span>Submission (R1)</span>", True),
    ("<em>WIN</em> <span>TKO (R2)</span>", True),
    ("<em>WIN</em> <span>(R2)</span>", True),
    ("<em>WIN</em>", True),
    ("<em>WINNER</em>", True),
    ("<em>DRAW</em> <span>Majority Draw (R3)</span>", True),
    ("<em>NO CONTEST</em>", True),
    ("<em>NC</em>", True),
    ("WINKnockout (R2)KO (R2)", True),
    # a marker word followed by a name is a fighter
    ("NC Fairtex", False),
    ("WIN Htet", False),
    ("DRAW Jitmuangnon", False),
    ("WINNER Sor Sommai", False),
])
def test_the_fallback_reader_tells_a_result_link_from_a_name_starting_with_a_marker_word(text, is_result):
    page = soup('<p>Flyweight Muay Thai</p><div><a href="/athletes/kana/">Kana</a> vs '
                '<a href="/athletes/ranma/">Ranma</a></div>'
                f'<a href="/athletes/ranma/">{text}</a>')
    bouts, marks = scrape.read_athlete_links(page)
    assert ("ranma" in marks) is is_result
    assert [(b["a"]["name"], b["b"]["name"]) for b in bouts] == [("Kana", "Ranma")]


# ── result stickers, read from the markup ───────────────────────────────────

def face(sticker_html):
    return soup(f'<a class="face face1" href="https://www.onefc.com/athletes/x/"><img src="x.png">{sticker_html}</a>').a


@pytest.mark.parametrize("sticker,want", [
    # the three kinds on the saved pages, markup copied from them
    ('<div class="sticker is-win"><span><em>WIN</em> <span class="opacity-50">Split Decision (R3)</span> '
     '<span class="opacity-50 d-xxl-none">SD (R3)</span></span></div>',
     {"outcome": "WIN", "text": "WIN Split Decision (R3) SD (R3)"}),
    ('<div class="sticker is-no-contest"><span><em class="d-none d-sm-block">No Contest</em>'
     '<em class="d-sm-none">NC</em></span></div>', {"outcome": "NO CONTEST", "text": "No Contest NC"}),
    ('<div class="sticker"></div>', None),
    ('<div class="sticker">\n </div>', None),
    # the class decides, whatever the words or their case
    ('<div class="sticker is-win"><span><em>Win</em></span></div>', {"outcome": "WIN", "text": "Win"}),
    ('<div class="sticker is-win"><span><em>勝利</em></span></div>', {"outcome": "WIN", "text": "勝利"}),
    ('<div class="sticker is-no-contest"></div>', {"outcome": "NO CONTEST", "text": ""}),
    # not on any saved page: a draw. "is-draw" is a guess; the wording is the net under it
    ('<div class="sticker is-draw"><span><em>DRAW</em> <span>Majority Draw (R3)</span></span></div>',
     {"outcome": "DRAW", "text": "DRAW Majority Draw (R3)"}),
    ('<div class="sticker is-tie"><span><em>Draw</em> <span>Split Draw (R3)</span></span></div>',
     {"outcome": "DRAW", "text": "Draw Split Draw (R3)"}),
    ('<div class="sticker is-something-new"><span><em>no contest</em></span></div>',
     {"outcome": "NO CONTEST", "text": "no contest"}),
    ('<div class="sticker"><span><em>NC</em></span></div>', {"outcome": "NC", "text": "NC"}),
    # something this reader doesn't know: no result rather than a guess
    ('<div class="sticker is-loss"><span><em>LOSS</em></span></div>', None),
    ('<div class="sticker"><span><em>Winning streak: 5</em></span></div>', None),
    ("", None),
])
def test_sticker_mark(sticker, want):
    assert scrape.sticker_mark(face(sticker)) == want


def nc_block(label, a, b, text=("No Contest", "NC")):
    """A bout with the No Contest sticker on both fighters, as on FF181's page."""
    html = bout_block(label, a, b)
    sticker = (f'<div class="sticker is-no-contest"><span><em class="d-none d-sm-block">{text[0]}</em>'
               f'<em class="d-sm-none">{text[1]}</em></span></div>')
    assert html.count('<div class="sticker"></div>') == 2
    return html.replace('<div class="sticker"></div>', sticker)


def test_no_contest_and_draw_stickers_on_a_card(one_today, capsys):
    one_today("2026-12-14")
    draw = bout_block("Flyweight Muay Thai", "Draw Jitmuangnon", "Saw Min Min").replace(
        '<div class="sticker"></div>',
        '<div class="sticker is-draw"><span><em>DRAW</em> <span>Majority Draw (R3)</span> <span>MD (R3)</span></span></div>')
    ev = scrape.parse_event(card_page(
        nc_block("Flyweight Muay Thai", "NC Fairtex", "Win Sitjaynim"), draw,
        bout_block("Strawweight Muay Thai", "Winner Sor Sommai", "Kana", winner="a", how="Disqualification (R2)")), URL_999)
    assert listed(ev) == [
        ("NC Fairtex", "Win Sitjaynim", {"winner": "draw", "method": "No Contest", "round": None}),
        ("Draw Jitmuangnon", "Saw Min Min", {"winner": "draw", "method": "Draw", "round": 3}),
        ("Winner Sor Sommai", "Kana", {"winner": "a", "method": None, "round": 2, "finish": True}),
    ]
    assert "::warning" not in capsys.readouterr().out


def test_unknown_sticker_gives_no_result_and_says_so(one_today, capsys):
    one_today("2026-12-14")
    odd = bout_block("Flyweight Muay Thai", "Kana", "Saw Min Min").replace(
        '<div class="sticker"></div>', '<div class="sticker is-loss"><span><em>LOSS</em></span></div>', 1)
    ev = scrape.parse_event(card_page(odd, bout_block("Flyweight Muay Thai", "Ranma", "Misaki", winner="a")), URL_999)
    assert listed(ev)[0] == ("Kana", "Saw Min Min", None)
    assert listed(ev)[1][2]["winner"] == "a"
    out = capsys.readouterr().out
    assert "::warning title=ONE unknown result sticker::kana" in out and "LOSS" in out


def test_a_link_with_a_sticker_is_never_a_name_even_without_bout_blocks(one_today):
    """A2 on a page that has stickers but not the event-matchup blocks: the
    photo links come first in page order, so "No ContestNC" would be read as
    both names — unless a link holding a sticker is never a name."""
    one_today("2026-12-14")
    block = nc_block("Flyweight Muay Thai", "Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
    block2 = bout_block("Strawweight Muay Thai", "Kana", "Ranma", winner="b")
    page = card_page(block.replace("event-matchup", "bout"), block2.replace("event-matchup", "bout"))
    assert scrape.read_matchups(page) == ([], {}, [])
    ev = scrape.parse_event(page, URL_999)
    assert listed(ev) == [
        ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet", {"winner": "draw", "method": "No Contest", "round": None}),
        ("Kana", "Ranma", {"winner": "b", "method": "KO/TKO", "round": 2, "finish": True}),
    ]


# ── reading a card from its bout blocks ─────────────────────────────────────

def test_matchups_are_read_block_by_block():
    page = card_page(
        bout_block("105 LBS Kickboxing", "Misaki", "Duangdawnoi Looksaikongdin", winner="b", how="Unanimous Decision (R3)"),
        bout_block("Lightweight  MMA\n World Championship", "Taiga Orii", "Ryo Hirayama"))
    bouts, marks, problems = scrape.read_matchups(page)
    assert problems == []
    assert [(b["label"], b["a"]["name"], b["a"]["slug"], b["b"]["name"], b["b"]["slug"]) for b in bouts] == [
        ("105 LBS Kickboxing", "Misaki", "misaki", "Duangdawnoi Looksaikongdin", "duangdawnoi-looksaikongdin"),
        ("Lightweight MMA World Championship", "Taiga Orii", "taiga-orii", "Ryo Hirayama", "ryo-hirayama"),
    ]
    assert marks == {"duangdawnoi-looksaikongdin": {
        "outcome": "WIN", "text": "WIN Unanimous Decision (R3) Unanimous Decision (R3)"}}


def test_a_bout_block_is_labelled_by_its_own_title_not_by_position(one_today):
    """D1: a label the old position-based finder skipped ("105 LBS …") moved
    every later label up one bout."""
    one_today("2026-12-01")
    ev = scrape.parse_event(card_page(
        bout_block("Bantamweight Kickboxing", "Ranma", "Masahito Okuyama"),
        bout_block("105 LBS Kickboxing", "Misaki", "Duangdawnoi Looksaikongdin"),
        bout_block("Catchweight (140 LBS) Muay Thai", "Kana", "Yu Yau Pui"),
        bout_block("", "Hiroyuki", "Hyu"),
        bout_block("Lightweight MMA", "Taiga Orii", "Ryo Hirayama")), URL_999)
    assert [(f["label"], f["discipline"]) for f in ev["fights"]] == [
        ("Bantamweight Kickboxing", "kb"), ("105 LBS Kickboxing", "kb"), ("Catchweight (140 LBS) Muay Thai", "mt"),
        ("Bout 4", "unknown"), ("Lightweight MMA", "mma")]


def test_block_with_an_opponent_still_to_be_announced_is_left_out(one_today):
    one_today("2026-12-01")
    tba = """<div class="event-matchup"><div class="title">Flyweight MMA</div>
        <a class="face face1" href="https://www.onefc.com/athletes/kana/"><img src="x.png"><div class="sticker"></div></a>
        <div class="face face2"><img src="tba.png"></div>
        <div class="stats"><table><tr class="vs"><td><a href="https://www.onefc.com/athletes/kana/">Kana</a></td>
        <th>VS</th><td>TBA</td></tr></table></div></div>"""
    ev = scrape.parse_event(card_page(bout_block("Flyweight Muay Thai", "Ranma", "Misaki"), tba,
                                      bout_block("Atomweight Muay Thai", "Hiroyuki", "Hyu")), URL_999)
    assert [(a, b) for a, b, _ in listed(ev)] == [("Ranma", "Misaki"), ("Hiroyuki", "Hyu")]
    assert [f["id"] for f in ev["fights"]] == [1, 2]


def test_page_whose_bout_blocks_all_lack_an_opponent_has_no_card(one_today, capsys):
    """...rather than falling back to pairing the athlete links in page
    order, which would match the first bout's fighter with the second's."""
    one_today("2026-12-01")
    def tba(name):
        slug = name.lower()
        return f"""<div class="event-matchup"><div class="title">Flyweight MMA</div>
            <a class="face face1" href="https://www.onefc.com/athletes/{slug}/"><img src="x.png"><div class="sticker"></div></a>
            <div class="stats"><table><tr class="vs"><td><a href="https://www.onefc.com/athletes/{slug}/">{name}</a></td>
            <th>VS</th><td>TBA</td></tr></table></div></div>"""
    page = card_page(tba("Kana"), tba("Ranma"))
    assert [(b["a"]["name"], b["b"]["name"]) for b in scrape.read_athlete_links(page)[0]] == [("Kana", "Ranma")]
    assert scrape.parse_event(page, URL_999) is None
    assert "::warning" not in capsys.readouterr().out     # nothing wrong with the page: no card yet


def test_a_bout_shown_twice_on_the_page_is_one_bout(one_today, capsys):
    """A featured bout repeated in the card list, either way round. Listed
    twice it would be two bouts with one fight key, which the database
    refuses in a single upsert — the whole sync would fail."""
    import sync_db
    one_today("2026-12-01")
    main = bout_block("Flyweight Muay Thai", "Ranma", "Misaki")
    ev = scrape.parse_event(card_page(
        main, bout_block("Atomweight Muay Thai", "Kana", "Hyu"), main,
        bout_block("Flyweight Muay Thai", "Misaki", "Ranma"),
        bout_block("Strawweight Muay Thai", "Hiroyuki", "Yu Yau Pui")), URL_999)
    assert [(a, b) for a, b, _ in listed(ev)] == [("Ranma", "Misaki"), ("Kana", "Hyu"), ("Hiroyuki", "Yu Yau Pui")]
    assert [f["id"] for f in ev["fights"]] == [1, 2, 3] and ev["fight_count"] == 3
    keys = [sync_db.fight_key("ONE", ev["name"], a, b) for a, b, _ in listed(ev)]
    assert len(set(keys)) == 3
    assert "::warning" not in capsys.readouterr().out


def test_result_is_read_from_whichever_copy_of_a_repeated_bout_has_the_sticker(one_today):
    one_today("2026-12-14")
    ev = scrape.parse_event(card_page(
        bout_block("Flyweight Muay Thai", "Ranma", "Misaki"),
        bout_block("Atomweight Muay Thai", "Kana", "Hyu", winner="a"),
        bout_block("Flyweight Muay Thai", "Ranma", "Misaki", winner="b", how="Unanimous Decision (R3)")), URL_999)
    assert listed(ev) == [
        ("Ranma", "Misaki", {"winner": "b", "method": "Decision", "round": 3, "finish": False}),
        ("Kana", "Hyu", {"winner": "a", "method": "KO/TKO", "round": 2, "finish": True})]


@pytest.mark.parametrize("slug", list(truth.EVENTS))
def test_no_saved_page_shows_a_bout_twice(one_soup, slug):
    blocks = one_soup(slug).select("div.event-matchup")
    pairs = [frozenset(scrape._athlete_slug(a["href"]) for a in b.select("a.face[href]")) for b in blocks]
    assert len(pairs) == len(set(pairs)) == len(truth.BOUTS[slug])


@pytest.mark.parametrize("rename", ["both photo links", "one photo link"])
def test_bout_blocks_that_can_no_longer_be_read_are_reported_not_skipped(one_today, capsys, rename):
    """If onefc.com renames the photo links, every block would look like "no
    opponent yet" and each card would quietly stop updating (or lose the one
    bout, which on a results page reads as a cancelled bout). Two fighters
    linked in a block that can't be read is a layout change: say so."""
    one_today("2026-12-01")
    odd = bout_block("Flyweight Muay Thai", "Ranma", "Misaki").replace("face face2", "pic pic2")
    if rename == "both photo links":
        odd = odd.replace("face face1", "pic pic1")
    assert scrape.parse_event(card_page(odd, bout_block("Atomweight Muay Thai", "Kana", "Hyu")), URL_999) is None
    out = capsys.readouterr().out
    assert out.count("::warning title=ONE page not readable::") == 1
    assert "links to 2 fighters (misaki, ranma)" in out and "saved one is kept" in out


def test_name_comes_from_the_title_attribute_when_the_link_has_no_text():
    block = bout_block("Flyweight Muay Thai", "Ranma", "Misaki").replace(">Ranma</a>", "></a>")
    bouts, _, problems = scrape.read_matchups(card_page(block))
    assert (bouts[0]["a"]["name"], bouts[0]["b"]["name"], problems) == ("Ranma", "Misaki", [])


# ── the page can't be read: give it up, keep what was saved ─────────────────

@pytest.mark.parametrize("name,is_sticker", [
    ("No ContestNC", True), ("No Contest", True), ("NC", True), ("nc", True), ("No Contest NC", True),
    ("DRAW", True), ("Draw", True), ("WIN", True), ("Winner", True),
    ("WIN TKO (R2) TKO (R2)", True), ("WINKnockout (R2)KO (R2)", True), ("Draw Majority Draw (R3) MD (R3)", True),
    ("WINUnanimous Decision (R3)UD (R3)", True),
    ("Win Sitjaynim", False), ("Draw Jitmuangnon", False), ("NC Fairtex", False), ("Winner Sor Sommai", False),
    ("Win Ko Ko", False), ("Win Win", False), ("Superbest Winnermuaythai", False), ("Kana", False),
    ("Nico Carrillo", False), ("A’Keitheon Whitner", False), ("Kritngern Gigpraram7", False),
])
def test_what_counts_as_a_sticker_mistaken_for_a_name(name, is_sticker):
    fights = [{"fighter_a": {"name": name}, "fighter_b": {"name": "Saw Min Min"}}]
    assert bool(scrape.unreadable_names(fights)) is is_sticker


def test_every_name_on_the_saved_pages_is_a_name():
    fights = [{"fighter_a": {"name": b[1]}, "fighter_b": {"name": b[3]}}
              for bouts in truth.BOUTS.values() for b in bouts]
    assert len(fights) == 57 and scrape.unreadable_names(fights) == []


def test_bout_between_two_fighters_of_the_same_name_is_unreadable():
    fights = [{"fighter_a": {"name": "Kana"}, "fighter_b": {"name": " kana "}}]
    assert scrape.unreadable_names(fights) == ['"Kana" is listed against " kana "']


@pytest.mark.parametrize("why,blocks", [
    ("a sticker read as a name",
     [bout_block("Flyweight Muay Thai", "Ranma", "Misaki"),
      bout_block("Flyweight Muay Thai", "Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
      .replace(">Kumanthong Jitmuangnon</a>", ">No ContestNC</a>").replace(">Berkbarn Lookmuangpet</a>", ">No ContestNC</a>")]),
    ("one name twice",
     [bout_block("Flyweight Muay Thai", "Ranma", "Misaki").replace(">Misaki</a>", ">Ranma</a>")]),
    ("no name to be found",
     [bout_block("Flyweight Muay Thai", "Ranma", "Misaki").replace('title="Misaki">Misaki</a>', "></a>"),
      bout_block("Flyweight Muay Thai", "Kana", "Hyu")]),
])
def test_unreadable_page_gives_no_card_and_a_warning(one_today, capsys, why, blocks):
    """None, not a card with the readable bouts: a card missing a bout would
    look as if the bout had been cancelled, and a wrong name is a new fight
    key with no picks on it."""
    one_today("2026-12-14")
    assert scrape.parse_event(card_page(*blocks), URL_999) is None
    out = capsys.readouterr().out
    assert out.count("::warning title=ONE page not readable::") == 1
    assert URL_999 in out and "saved one is kept" in out


def test_page_without_any_bout_gives_no_card_and_no_warning(capsys):
    assert scrape.parse_event(card_page(), URL_999) is None
    assert capsys.readouterr().out == ""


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
