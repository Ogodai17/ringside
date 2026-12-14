"""
What happens to a saved ONE card when its page is read again:
merge_previous(), mark_cancelled(), recheck_recent_events() and main().

Picks are stored against a key built from the event name and both fighter
names in A-then-B order, so a re-read must never rename or flip a bout
players have already picked on.

Nothing here touches the network: scrape.fetch is replaced by a function
that hands back the saved pages from tests/_fixtures/.
"""
import json

import pytest
from bs4 import BeautifulSoup

import scrape
import truth_one as truth
from saved import ONE_URL, load_one_html, one_html_mid_card


def fighter(name, slug, **extra):
    return {"name": name, "country": "", "flag": "", "profile": truth.profile(slug), **extra}


def bout(a, slug_a, b, slug_b, result=None, **extra):
    return {"label": "Flyweight Muay Thai", "discipline": "mt",
            "fighter_a": fighter(a, slug_a), "fighter_b": fighter(b, slug_b), "result": result, **extra}


def event(fights, **extra):
    for i, f in enumerate(fights, 1):
        f.setdefault("id", i)
    return {"name": "ONE Friday Fights 181 & The Inner Circle 41", "subtitle": "", "date": "2026-12-04",
            "venue": "Lumpinee Stadium, Bangkok", "url": ONE_URL.format(slug="one-friday-fights-181"),
            "status": "upcoming", "fight_count": len(fights), "fights": fights, **extra}


def pairs(ev):
    return [(f["fighter_a"]["name"], f["fighter_b"]["name"]) for f in ev["fights"]]


def saved_card(slug, **event_extra):
    """The card as the site would have saved it before fight night: the page's
    bouts with no results, plus the details a profile fetch adds."""
    fights = []
    for i, (label, a, sa, b, sb, _res) in enumerate(truth.BOUTS[slug], 1):
        fights.append({"id": i, "label": label, "discipline": truth.discipline(label),
                       "fighter_a": fighter(a, sa, record="3-1-0", country="Thailand", flag="🇹🇭", country_src="profile"),
                       "fighter_b": fighter(b, sb, record="2-2-0"),
                       "result": None, "p_a": 0.55, "odds": [1.72, 2.09]})
    fights[0]["main_event"] = True
    ev = {"name": truth.EVENTS[slug]["name"], "subtitle": "", "date": truth.EVENTS[slug]["date"],
          "venue": truth.EVENTS[slug]["venue"], "url": ONE_URL.format(slug=slug),
          "status": "upcoming", "fight_count": len(fights), "fights": fights}
    ev.update(event_extra)
    return ev


@pytest.fixture
def pages(monkeypatch):
    """pages({url: html or None}) — serve these instead of fetching; record what was asked for."""
    asked = []

    def install(by_url):
        def fake_fetch(url, retries=2):
            asked.append(url)
            html = by_url.get(url)
            return BeautifulSoup(html, "html.parser") if html else None
        monkeypatch.setattr(scrape, "fetch", fake_fetch)
        return asked
    return install


# ── merge_previous ──────────────────────────────────────────────────────────

def test_merge_keeps_fighter_details_odds_and_saved_result():
    old = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi",
                      result={"winner": "a", "method": "Decision", "round": 3}, odds=[1.41, 2.87], main_event=True)])
    old["fights"][0]["fighter_a"].update(record="5-2-0", country="France / Thailand", flag="🇫🇷", country_src="profile")
    new = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi")])
    del new["fights"][0]["id"]
    merged, missing = scrape.merge_previous(new, old)
    f = merged["fights"][0]
    assert missing == []
    assert f["fighter_a"] == old["fights"][0]["fighter_a"]
    assert f["odds"] == [1.41, 2.87] and f["id"] == 1 and f["main_event"] is True
    assert f["result"] == {"winner": "a", "method": "Decision", "round": 3}


def test_merge_keeps_saved_event_name_and_venue():
    old = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi")])
    new = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi")],
                name="ONE Friday Fights 181", venue="Lumpinee Boxing Stadium")
    merged, _ = scrape.merge_previous(new, old)
    assert merged["name"] == "ONE Friday Fights 181 & The Inner Circle 41"
    assert merged["venue"] == "Lumpinee Stadium, Bangkok"


def test_merge_flips_a_reversed_bout_back_and_swaps_the_winner():
    """Real case from FF181: the card was saved as Panpayak v Lamnamoonlek, the
    results page lists Lamnamoonlek first with Panpayak (now B) as the winner."""
    old = event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDed99", "lamnamoonlek-tded99")])
    new = event([bout("Lamnamoonlek TDed99", "lamnamoonlek-tded99", "Panpayak Jitmuangnon", "panpayak",
                      result={"winner": "b", "method": "Decision", "round": 3})])
    merged, missing = scrape.merge_previous(new, old)
    assert pairs(merged) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]
    assert merged["fights"][0]["result"] == {"winner": "a", "method": "Decision", "round": 3}
    assert merged["fights"][0]["fighter_a"]["profile"] == truth.profile("panpayak")
    assert missing == []


def test_merge_matches_by_profile_link_when_a_name_is_respelled():
    """Real case: 'Lamnamoonlek TDet99' became 'Lamnamoonlek TDed99' on the page."""
    old = event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDet99", "lamnamoonlek-tded99")])
    new = event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDed99", "lamnamoonlek-tded99")])
    merged, missing = scrape.merge_previous(new, old)
    assert pairs(merged) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDet99")]
    assert missing == []


def test_merge_matches_a_reversed_and_respelled_bout_by_profile_link():
    old = event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDet99", "lamnamoonlek-tded99")])
    new = event([bout("Lamnamoonlek TDed99", "lamnamoonlek-tded99", "Panpayak Jitmuangnon", "panpayak",
                      result={"winner": "b", "method": "Decision", "round": 3})])
    merged, _ = scrape.merge_previous(new, old)
    assert pairs(merged) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDet99")]
    assert merged["fights"][0]["result"]["winner"] == "a"


def test_merge_never_un_cancels_a_bout():
    cancelled = dict(scrape.CANCELLED)
    old = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi", result=cancelled)])
    new = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi",
                      result={"winner": "a", "method": "Decision", "round": 3})])
    merged, _ = scrape.merge_previous(new, old)
    assert merged["fights"][0]["result"] == {"winner": "void", "method": "Cancelled", "round": None}


def test_merge_keeps_saved_bouts_the_page_no_longer_shows():
    """Real case from FF181: Nongbeer v Duisekhan was on the card until two days out."""
    gone = bout("Nongbeer Sor Sakkasem", "nongbeer-sor-sakkasem", "Turar Duisekhan", "turar-duisekhan")
    old = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi"), gone])
    new = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi"),
                 bout("Ilyas Musaev", "ilyas-musaev", "Lauri Suomela", "lauri-suomela")])
    merged, missing = scrape.merge_previous(new, old)
    assert missing == [gone]
    assert pairs(merged) == [("Yonis Anane", "Abdessamie Rhenimi"), ("Ilyas Musaev", "Lauri Suomela"),
                             ("Nongbeer Sor Sakkasem", "Turar Duisekhan")]


# ── mark_cancelled ──────────────────────────────────────────────────────────

def open_bouts(n):
    return [bout(f"A{i}", f"a{i}", f"B{i}", f"b{i}") for i in range(n)]


def test_one_missing_bout_on_a_clear_results_page_is_cancelled():
    missing = open_bouts(1)
    assert scrape.mark_cancelled(missing, saved_total=13, page_total=12, page_with_result=12) == 1
    assert missing[0]["result"] == {"winner": "void", "method": "Cancelled", "round": None}
    assert missing[0]["result"] is not scrape.CANCELLED


def test_missing_bout_that_already_has_a_result_is_left_alone():
    missing = open_bouts(2)
    missing[0]["result"] = {"winner": "a", "method": "Decision", "round": 3}
    assert scrape.mark_cancelled(missing, saved_total=13, page_total=11, page_with_result=11) == 1
    assert missing[0]["result"]["winner"] == "a" and missing[1]["result"]["winner"] == "void"


@pytest.mark.parametrize("n_missing,saved_total,page_total,page_with_result", [
    (1, 13, 0, 0),     # page showed no bouts at all
    (1, 13, 12, 5),    # fewer than half the bouts have a result: page isn't a results page yet
    (0, 13, 13, 13),   # nothing missing
    (3, 10, 7, 7),     # more than 2 and more than a quarter of the card
    (4, 13, 9, 9),
    (2, 2, 5, 5),      # the whole saved card is missing: wrong page
])
def test_untrustworthy_page_cancels_nothing(n_missing, saved_total, page_total, page_with_result, capsys):
    missing = open_bouts(n_missing)
    assert scrape.mark_cancelled(missing, saved_total, page_total, page_with_result) == 0
    assert all(f["result"] is None for f in missing)


def test_two_missing_is_allowed_on_a_small_card_and_a_quarter_on_a_big_one():
    assert scrape.mark_cancelled(open_bouts(2), saved_total=7, page_total=5, page_with_result=5) == 2
    assert scrape.mark_cancelled(open_bouts(3), saved_total=14, page_total=11, page_with_result=11) == 3


def test_exactly_half_with_results_is_enough():
    assert scrape.mark_cancelled(open_bouts(1), saved_total=11, page_total=10, page_with_result=5) == 1


# ── recheck_recent_events: finished events that left the upcoming list ──────

def write_saved(tmp_path, *events):
    out = tmp_path / "events.json"
    out.write_text(json.dumps({"events": list(events)}, ensure_ascii=False), encoding="utf-8")
    return out


def test_recheck_reads_results_onto_the_saved_card(tmp_path, pages, one_today):
    slug = "one-friday-fights-182"
    saved = saved_card(slug)
    asked = pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-12")
    kept = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())
    assert asked == [saved["url"]]
    assert len(kept) == 1
    ev = kept[0]
    assert (ev["name"], ev["date"], ev["status"], ev["fight_count"]) == (saved["name"], "2026-12-11", "completed", 14)
    assert pairs(ev) == pairs(saved)
    assert [f["result"] for f in ev["fights"]] == [
        {"winner": w, "method": m, "round": r, "finish": m != "Decision"}
        for (_l, _a, _sa, _b, _sb, (w, m, r)) in truth.BOUTS[slug]]
    # details fetched earlier survive, so profiles aren't fetched again
    assert ev["fights"][0]["fighter_a"]["record"] == "3-1-0"
    assert ev["fights"][0]["fighter_a"]["country_src"] == "profile"
    assert ev["fights"][3]["odds"] == [1.72, 2.09]


def test_recheck_keeps_saved_order_and_names_when_the_results_page_differs(tmp_path, pages, one_today):
    """FF181 as it really happened: saved as 'Panpayak Jitmuangnon v Lamnamoonlek
    TDet99'; the results page shows 'Lamnamoonlek TDed99' first and Panpayak winning."""
    slug = "one-friday-fights-181"
    saved = saved_card(slug)
    f = saved["fights"][8]
    f["fighter_a"], f["fighter_b"] = f["fighter_b"], f["fighter_a"]
    f["fighter_b"]["name"] = "Lamnamoonlek TDet99"
    pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-05")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    got = ev["fights"][8]
    assert (got["fighter_a"]["name"], got["fighter_b"]["name"]) == ("Panpayak Jitmuangnon", "Lamnamoonlek TDet99")
    assert got["result"] == {"winner": "a", "method": "Decision", "round": 3, "finish": False}
    assert pairs(ev) == pairs(saved)


def test_recheck_gives_the_no_contest_bout_its_result_under_its_saved_names(tmp_path, pages, one_today):
    """A2, end to end: FF181's No Contest keeps the names (and so the fight
    key) players picked on, and gets the result that refunds them."""
    slug = "one-friday-fights-181"
    saved = saved_card(slug)
    pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-05")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert pairs(ev) == pairs(saved)
    assert ev["fight_count"] == 13 and sum(1 for f in ev["fights"] if f["result"]) == 13
    nc = ev["fights"][5]
    assert (nc["fighter_a"]["name"], nc["fighter_b"]["name"]) == ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet")
    assert nc["result"] == {"winner": "draw", "method": "No Contest", "round": None}
    assert not any(f["result"]["winner"] == "void" for f in ev["fights"])     # nothing was "cancelled"


def test_recheck_on_fight_day_reads_the_results_already_on_the_page(tmp_path, pages, one_today):
    """D3: an event that has left the upcoming list is re-read on its own
    day too. Nothing is cancelled that day (the card may still be going)."""
    slug = "one-friday-fights-182"
    saved = saved_card(slug)
    saved["fights"].append(bout("Jordan Wilson", "jordan-wilson", "Chalamkhao Sitkhunma", "chalamkhao-sitkhunma", id=15))
    pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-11")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert ev["status"] == "completed"
    assert sum(1 for f in ev["fights"] if f["result"]) == 14
    assert ev["fights"][-1]["result"] is None


def test_recheck_in_the_middle_of_the_card_keeps_it_open(tmp_path, pages, one_today):
    """The same run while the card is still going: the results that are up
    go onto the saved card, which stays "upcoming" until the rest are in."""
    slug = "one-friday-fights-182"
    saved = saved_card(slug)
    pages({saved["url"]: one_html_mid_card(slug, 7)})
    one_today("2026-12-11")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert ev["status"] == "upcoming"
    assert [bool(f["result"]) for f in ev["fights"]] == [False] * 7 + [True] * 7
    assert pairs(ev) == pairs(saved)
    # the next morning the page is complete, and so is the card
    pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-12")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, ev), scraped_urls=set())[0]
    assert ev["status"] == "completed" and all(f["result"] for f in ev["fights"])


# A results page on which the No Contest sticker has swallowed both names —
# what the reader made of FF181 before it read stickers by their markup.
def unreadable(slug):
    html = load_one_html(slug)
    for name in ("Kumanthong Jitmuangnon", "Berkbarn Lookmuangpet", "Jaradchai Maxjandee", "Sandro Bosi"):
        html = html.replace(f"{name}                            </a>", "No ContestNC</a>")
    return html


def test_recheck_keeps_the_saved_card_when_the_page_is_given_up(tmp_path, pages, one_today, capsys):
    slug = "one-friday-fights-181"
    saved = saved_card(slug)
    pages({saved["url"]: unreadable(slug)})
    one_today("2026-12-05")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert pairs(ev) == pairs(saved)                      # names as saved, not "No ContestNC"
    assert all(f["result"] is None for f in ev["fights"])  # and nothing cancelled or half-read
    assert ev["status"] == "completed" and ev["fight_count"] == 13
    out = capsys.readouterr().out
    assert "::warning title=ONE page not readable::" in out
    assert "::warning title=ONE results missing::" in out


def test_recheck_cancels_a_saved_bout_missing_from_the_results_page(tmp_path, pages, one_today):
    slug = "one-friday-fights-182"
    saved = saved_card(slug)
    # Real case: Jordan Wilson v Chalamkhao Sitkhunma was listed until two days before FF182
    saved["fights"].append(bout("Jordan Wilson", "jordan-wilson", "Chalamkhao Sitkhunma", "chalamkhao-sitkhunma", id=15))
    pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-12")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert ev["fight_count"] == 15
    assert pairs(ev)[-1] == ("Jordan Wilson", "Chalamkhao Sitkhunma")
    assert ev["fights"][-1]["result"] == {"winner": "void", "method": "Cancelled", "round": None}
    assert sum(1 for f in ev["fights"] if f["result"]["winner"] != "void") == 14


def test_recheck_keeps_the_saved_card_when_the_page_cannot_be_read(tmp_path, pages, one_today):
    saved = saved_card("one-friday-fights-182")
    pages({})
    one_today("2026-12-12")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert pairs(ev) == pairs(saved)
    assert ev["status"] == "completed"
    assert all(f["result"] is None for f in ev["fights"])


def test_recheck_keeps_the_saved_card_when_the_page_shows_other_fighters(tmp_path, pages, one_today):
    saved = saved_card("one-friday-fights-182")
    pages({saved["url"]: load_one_html("one-samurai-6")})
    one_today("2026-12-12")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    assert pairs(ev) == pairs(saved)


def test_recheck_windows(tmp_path, pages, one_today):
    """Re-read for 4 days, keep as saved until 14 days, then drop; events the
    upcoming list already covered this run are skipped."""
    listed = saved_card("onefightnight50")
    fresh = saved_card("one-friday-fights-182", status="completed")   # 3 days old on the 14th
    settled = saved_card("one-friday-fights-181", status="completed")  # 10 days old
    ancient = saved_card("one-samurai-6", status="completed", date="2026-11-29")  # 15 days old
    asked = pages({fresh["url"]: load_one_html("one-friday-fights-182")})
    one_today("2026-12-14")
    out = write_saved(tmp_path, listed, fresh, settled, ancient)
    kept = scrape.recheck_recent_events(out, scraped_urls={listed["url"]})
    assert [e["name"] for e in kept] == [fresh["name"], settled["name"]]
    assert asked == [fresh["url"]]                 # only the recent one is fetched
    assert kept[1] == settled                      # older one is passed through untouched


def test_recheck_with_no_saved_file_returns_nothing(tmp_path):
    assert scrape.recheck_recent_events(tmp_path / "events.json", scraped_urls=set()) == []
    (tmp_path / "events.json").write_text("not json", encoding="utf-8")
    assert scrape.recheck_recent_events(tmp_path / "events.json", scraped_urls=set()) == []


# ── main(): the whole run, with saved pages standing in for onefc.com ───────

LISTING = """<html><body>
<a href="/events/">Events</a>
<a href="https://www.onefc.com/events/one-friday-fights-183/">ONE Friday Fights 183</a>
<a href="https://www.onefc.com/events/onefightnight50/">ONE Fight Night 50</a>
</body></html>"""


def run_main(tmp_path, monkeypatch, pages, one_today, saved_events, today="2026-12-14"):
    by_url = {scrape.EVENTS_URL: LISTING}
    for slug in truth.BOUTS:
        by_url[ONE_URL.format(slug=slug)] = load_one_html(slug)
    asked = pages(by_url)
    one_today(today)
    if saved_events is not None:
        write_saved(tmp_path, *saved_events)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    return json.loads((tmp_path / "events.json").read_text(encoding="utf-8")), asked


def test_main_writes_listed_events_then_recent_finished_ones(tmp_path, monkeypatch, pages, one_today):
    saved = [saved_card("one-friday-fights-182"), saved_card("one-friday-fights-181", status="completed")]
    out, asked = run_main(tmp_path, monkeypatch, pages, one_today, saved)
    assert out["source"] == "onefc.com" and out["event_count"] == 4
    assert [(e["name"], e["status"], e["fight_count"]) for e in out["events"]] == [
        ("ONE Friday Fights 183 & The Inner Circle 43", "upcoming", 14),
        ("ONE Fight Night 50", "upcoming", 9),
        ("ONE Friday Fights 182 & The Inner Circle 42", "completed", 14),
        ("ONE Friday Fights 181 & The Inner Circle 41", "completed", 13),
    ]
    assert sum(1 for f in out["events"][2]["fights"] if f["result"]) == 14
    assert ONE_URL.format(slug="one-friday-fights-181") not in asked   # 10 days old: not re-read


def test_main_keeps_the_old_file_when_nothing_could_be_scraped(tmp_path, monkeypatch, pages, one_today):
    before = write_saved(tmp_path, saved_card("one-samurai-6", status="completed", date="2026-11-01")).read_text(encoding="utf-8")
    pages({scrape.EVENTS_URL: "<html><body>maintenance</body></html>"})
    one_today("2026-12-14")
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path)])
    with pytest.raises(SystemExit) as stop:
        scrape.main()
    assert stop.value.code == 1
    assert (tmp_path / "events.json").read_text(encoding="utf-8") == before


def test_main_keeps_the_saved_upcoming_card_when_its_page_is_given_up(tmp_path, monkeypatch, pages, one_today, capsys):
    """parse_event() returns None for a page it can't trust. An event still
    on the upcoming list used to be dropped from the file in that case (its
    saved card is 'still upcoming but unlisted'), taking every bout off the
    site — now the saved card stays exactly as it was."""
    saved183, saved50 = saved_card("one-friday-fights-183"), saved_card("onefightnight50")
    by_url = {scrape.EVENTS_URL: LISTING, saved183["url"]: unreadable("one-friday-fights-183"),
              saved50["url"]: load_one_html("onefightnight50")}
    asked = pages(by_url)
    one_today("2026-12-14")
    write_saved(tmp_path, saved183, saved50)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in out["events"]] == ["ONE Fight Night 50", "ONE Friday Fights 183 & The Inner Circle 43"]
    assert out["events"][1] == saved183
    assert asked.count(saved183["url"]) == 1               # not fetched a second time
    said = capsys.readouterr().out
    assert "::warning title=ONE page not readable::" in said      # why...
    assert "::warning title=ONE card not updated::ONE Friday Fights 183" in said   # ...and what was done about it


def test_main_keeps_the_saved_upcoming_card_when_its_page_does_not_load(tmp_path, monkeypatch, pages, one_today):
    saved183, saved50 = saved_card("one-friday-fights-183"), saved_card("onefightnight50")
    pages({scrape.EVENTS_URL: LISTING, saved50["url"]: load_one_html("onefightnight50")})
    one_today("2026-12-14")
    write_saved(tmp_path, saved183, saved50)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in out["events"]] == ["ONE Fight Night 50", "ONE Friday Fights 183 & The Inner Circle 43"]
    assert out["events"][1] == saved183


def test_upcoming_card_that_is_no_longer_listed_is_still_dropped(tmp_path, pages, one_today):
    """Only a card whose page was tried and failed THIS run is kept; one
    that has left the upcoming list before its date (postponed, pulled) goes,
    as before."""
    saved = saved_card("one-friday-fights-183")
    pages({})
    one_today("2026-12-14")
    out = write_saved(tmp_path, saved)
    assert scrape.recheck_recent_events(out, scraped_urls=set()) == []
    assert scrape.recheck_recent_events(out, scraped_urls=set(), unread_urls={"https://www.onefc.com/events/other/"}) == []
    assert scrape.recheck_recent_events(out, scraped_urls=set(), unread_urls={saved["url"]}) == [saved]
    assert scrape.recheck_recent_events(out, scraped_urls={saved["url"]}, unread_urls={saved["url"]}) == []


@pytest.mark.parametrize("saved_date", ["", "soon", None])
def test_unread_card_saved_without_a_date_is_kept_too(tmp_path, pages, one_today, capsys, saved_date):
    """A card whose page never gave a date has no age to judge it by. When
    its page fails this run it is kept like any other unread card — and only
    then: unlisted, it goes, as an undated card always did."""
    saved = saved_card("one-friday-fights-183", date=saved_date)
    asked = pages({})
    one_today("2026-12-14")
    out = write_saved(tmp_path, saved)
    assert scrape.recheck_recent_events(out, scraped_urls=set(), unread_urls={saved["url"]}) == [saved]
    assert "::warning title=ONE card not updated::" in capsys.readouterr().out
    assert scrape.recheck_recent_events(out, scraped_urls=set()) == []
    assert scrape.recheck_recent_events(out, scraped_urls={saved["url"]}, unread_urls={saved["url"]}) == []
    assert asked == []


def test_main_keeps_an_undated_saved_card_when_its_page_is_given_up(tmp_path, monkeypatch, pages, one_today):
    saved183 = saved_card("one-friday-fights-183", date="")
    by_url = {scrape.EVENTS_URL: LISTING, ONE_URL.format(slug="onefightnight50"): load_one_html("onefightnight50"),
              ONE_URL.format(slug="one-friday-fights-183"): unreadable("one-friday-fights-183")}
    pages(by_url)
    one_today("2026-12-14")
    write_saved(tmp_path, saved183)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert saved183 in out["events"]


def test_main_on_fight_day_reads_results_from_a_card_still_on_the_upcoming_list(tmp_path, monkeypatch, pages, one_today):
    """D3 through main(): the Friday 18:30 UTC run, FF182 still listed."""
    listing = LISTING.replace("one-friday-fights-183", "one-friday-fights-182")
    by_url = {scrape.EVENTS_URL: listing}
    for slug in truth.BOUTS:
        by_url[ONE_URL.format(slug=slug)] = load_one_html(slug)
    pages(by_url)
    one_today("2026-12-11")
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    ev = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))["events"][0]
    assert (ev["name"], ev["status"]) == ("ONE Friday Fights 182 & The Inner Circle 42", "completed")
    assert sum(1 for f in ev["fights"] if f["result"]) == 14


A1 = ("A1: main() only merges with the saved card for events that have LEFT the upcoming list "
      "(recheck_recent_events); an event still listed is written straight from the page, so a flipped "
      "or respelled bout gets a new fight key and the picks on the old key are orphaned")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A1)
def test_main_keeps_saved_order_for_an_event_still_on_the_upcoming_list(tmp_path, monkeypatch, pages, one_today):
    saved = saved_card("one-friday-fights-183")
    f = saved["fights"][0]                       # saved as Bosi v Maxjandee; page says Maxjandee v Bosi
    f["fighter_a"], f["fighter_b"] = f["fighter_b"], f["fighter_a"]
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    assert pairs(out["events"][0])[0] == ("Sandro Bosi", "Jaradchai Maxjandee")
    assert pairs(out["events"][0])[1:] == pairs(saved)[1:]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=A1)
def test_main_keeps_saved_names_for_an_event_still_on_the_upcoming_list(tmp_path, monkeypatch, pages, one_today):
    saved = saved_card("one-friday-fights-183")
    # Same athlete (same profile link), earlier spelling of the name
    saved["fights"][4]["fighter_a"]["name"] = "Sunday Boomdeksean"
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    assert pairs(out["events"][0])[4] == ("Sunday Boomdeksean", "Alex Usieto")
    assert pairs(out["events"][0]) == pairs(saved)


def test_main_first_run_without_a_saved_file(tmp_path, monkeypatch, pages, one_today):
    out, asked = run_main(tmp_path, monkeypatch, pages, one_today, saved_events=None)
    assert [e["name"] for e in out["events"]] == ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"]
    assert asked == [scrape.EVENTS_URL, ONE_URL.format(slug="one-friday-fights-183"), ONE_URL.format(slug="onefightnight50")]
    assert out["events"][0]["fights"][0]["fighter_a"] == {
        "name": "Jaradchai Maxjandee", "country": "", "flag": "",
        "profile": "https://www.onefc.com/athletes/jaradchai-maxjandee/"}
