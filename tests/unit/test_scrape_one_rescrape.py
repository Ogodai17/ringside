"""
What happens to a saved ONE card when its page is read again:
merge_previous(), mark_cancelled(), recheck_recent_events() and main().

Picks are stored against a bout's fight key, and a winner pick says "a" or
"b". So a re-read must never give a bout players have already picked on
another key, or turn its two fighters round. The key is given once and saved
with the bout (scraper/fight_identity.py); the names on screen follow the
page, with the earlier spellings remembered in "was".

Nothing here touches the network: scrape.fetch is replaced by a function
that hands back the saved pages from tests/_fixtures/.
"""
import json

import pytest
from bs4 import BeautifulSoup

import scrape
import sync_db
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


def first_keys(ev):
    """The key each bout of a card gets the first time it is seen: the old
    formula on the names as they stand — what the database holds for a card
    saved before keys were kept in the file."""
    return [sync_db.fight_key("ONE", ev["name"], a, b) for a, b in pairs(ev)]


def keys(ev):
    return [f.get("key") for f in ev["fights"]]


def stamped(ev):
    """A card saved before keys were kept, as the first run with keys hands it
    on when it changes nothing else: every bout with its key (from the saved
    names) and the event with its source id (the end of its address)."""
    ev = json.loads(json.dumps(ev))
    ev["source_id"] = ev["url"].rstrip("/").split("/")[-1]
    for f, key in zip(ev["fights"], first_keys(ev)):
        f["key"] = key
    return ev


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


NO_SUCH_PAGE = 404      # what pages() serves for an address onefc.com says doesn't exist


@pytest.fixture
def pages(monkeypatch):
    """pages({url: html, None or NO_SUCH_PAGE}) — serve these instead of
    fetching; record what was asked for. None (or no entry) is a page that
    doesn't load; NO_SUCH_PAGE is onefc.com answering "404, no such page"."""
    asked = []

    def install(by_url):
        gone = set()

        def fake_fetch(url, retries=2):
            asked.append(url)
            html = by_url.get(url)
            if html == NO_SUCH_PAGE:
                gone.add(url)
                return None
            return BeautifulSoup(html, "html.parser") if html else None
        monkeypatch.setattr(scrape, "fetch", fake_fetch)
        monkeypatch.setattr(scrape, "NO_SUCH_PAGE", gone)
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
    """Real case: 'Lamnamoonlek TDet99' became 'Lamnamoonlek TDed99' on the
    page. Same bout, same key; the page's spelling is shown, and the earlier
    one is remembered for visitors whose pick was saved under it."""
    old = stamped(event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDet99", "lamnamoonlek-tded99")]))
    new = event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDed99", "lamnamoonlek-tded99")])
    merged, missing = scrape.merge_previous(new, old)
    assert missing == []
    assert keys(merged) == keys(old) == first_keys(old)           # the key of the OLD spelling
    assert pairs(merged) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]
    assert merged["fights"][0]["fighter_b"]["was"] == ["Lamnamoonlek TDet99"]
    assert "was" not in merged["fights"][0]["fighter_a"]


def test_merge_matches_a_reversed_and_respelled_bout_by_profile_link():
    old = stamped(event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDet99", "lamnamoonlek-tded99")]))
    new = event([bout("Lamnamoonlek TDed99", "lamnamoonlek-tded99", "Panpayak Jitmuangnon", "panpayak",
                      result={"winner": "b", "method": "Decision", "round": 3})])
    merged, _ = scrape.merge_previous(new, old)
    assert keys(merged) == keys(old)
    assert pairs(merged) == [("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")]     # saved order, page's spelling
    assert merged["fights"][0]["fighter_b"]["was"] == ["Lamnamoonlek TDet99"]
    assert merged["fights"][0]["result"]["winner"] == "a"


def test_merge_remembers_every_earlier_spelling_and_drops_one_that_is_current_again():
    """Real case: Lamnamoonlek was 'Torfunfarm', then 'TDet99', then 'TDed99'."""
    old = stamped(event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek Torfunfarm", "lamnamoonlek-tded99")]))
    for spelling in ("Lamnamoonlek TDet99", "Lamnamoonlek TDed99"):
        old, _ = scrape.merge_previous(event([bout("Panpayak Jitmuangnon", "panpayak", spelling, "lamnamoonlek-tded99")]), old)
    assert old["fights"][0]["fighter_b"]["was"] == ["Lamnamoonlek Torfunfarm", "Lamnamoonlek TDet99"]
    assert keys(old) == [sync_db.fight_key("ONE", old["name"], "Panpayak Jitmuangnon", "Lamnamoonlek Torfunfarm")]
    back, _ = scrape.merge_previous(event([bout("Panpayak Jitmuangnon", "panpayak", "Lamnamoonlek TDet99", "lamnamoonlek-tded99")]), old)
    assert back["fights"][0]["fighter_b"]["was"] == ["Lamnamoonlek Torfunfarm", "Lamnamoonlek TDed99"]


def test_merge_gives_a_bout_with_a_replaced_opponent_no_saved_key():
    """Real case from FF179: Miriyev's opponent Britez was replaced by
    Sohibnazarov. A different fight: the picks on the old one must not move
    to it. It gets its own key later (fight_identity.give_first_keys)."""
    gone = bout("Mirmehti Miriyev", "mirmehti-miriyev", "Waldimir Britez", "waldimir-britez")
    old = stamped(event([gone]))
    new = event([bout("Mirmehti Miriyev", "mirmehti-miriyev", "Lutfullo Sohibnazarov", "lutfullo-sohibnazarov")])
    merged, missing = scrape.merge_previous(new, old)
    assert [f["fighter_b"]["name"] for f in missing] == ["Waldimir Britez"]
    assert "key" not in merged["fights"][0]
    assert merged["fights"][1]["key"] == first_keys(old)[0]        # the saved bout, kept as it was


def test_merge_never_un_cancels_a_bout():
    """A cancelled bout stays cancelled, under its key: its picks were
    refunded. If the page shows the same two fighters again, that is a new
    bout (it gets its own key later) — the cancelled one is kept after it,
    untouched, and is not given the page's result."""
    cancelled = dict(scrape.CANCELLED)
    old = stamped(event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi", result=cancelled)]))
    new = event([bout("Yonis Anane", "yonis-anane", "Abdessamie Rhenimi", "abdessamie-rhenimi",
                      result={"winner": "a", "method": "Decision", "round": 3})])
    merged, missing = scrape.merge_previous(new, old)
    assert pairs(merged) == [("Yonis Anane", "Abdessamie Rhenimi")] * 2
    assert keys(merged) == [None, keys(old)[0]]
    assert merged["fights"][0]["result"] == {"winner": "a", "method": "Decision", "round": 3}
    assert merged["fights"][1]["result"] == {"winner": "void", "method": "Cancelled", "round": None}
    assert missing == [old["fights"][0]]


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

def truth_result(slug, index):
    """(winner, method, round) the saved page shows for the bout at this place on the card."""
    _label, _a, _sa, _b, _sb, res = truth.BOUTS[slug][index]
    return res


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


def test_recheck_keeps_saved_order_and_key_when_the_results_page_differs(tmp_path, pages, one_today):
    """FF181 as it really happened: saved as 'Panpayak Jitmuangnon v Lamnamoonlek
    TDet99'; the results page shows 'Lamnamoonlek TDed99' first and Panpayak winning.
    The bout stays Panpayak-first under the key it always had, so a pick on
    "a" is still a pick on Panpayak; the spelling shown is the page's."""
    slug = "one-friday-fights-181"
    saved = saved_card(slug)
    f = saved["fights"][8]
    f["fighter_a"], f["fighter_b"] = f["fighter_b"], f["fighter_a"]
    f["fighter_b"]["name"] = "Lamnamoonlek TDet99"
    pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-05")
    ev = scrape.recheck_recent_events(write_saved(tmp_path, saved), scraped_urls=set())[0]
    got = ev["fights"][8]
    assert (got["fighter_a"]["name"], got["fighter_b"]["name"]) == ("Panpayak Jitmuangnon", "Lamnamoonlek TDed99")
    assert got["fighter_b"]["was"] == ["Lamnamoonlek TDet99"]
    assert got["result"] == {"winner": "a", "method": "Decision", "round": 3, "finish": False}
    assert keys(ev) == first_keys(saved)                       # every bout under the key it was saved with
    assert pairs(ev)[:8] + pairs(ev)[9:] == pairs(saved)[:8] + pairs(saved)[9:]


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


def with_results(ev):
    """The same card with every bout decided."""
    for f in ev["fights"]:
        f["result"] = {"winner": "a", "method": "Decision", "round": 3}
    return ev


def test_recheck_windows(tmp_path, pages, one_today):
    """Every finished card is read again on every run for 14 days — also
    once every bout has its result, so a result the page corrects still
    reaches the file (it used to be 4 days); then it is dropped. Events the
    upcoming list already covered this run are skipped."""
    listed = saved_card("onefightnight50")
    fresh = saved_card("one-friday-fights-182", status="completed")   # 3 days old on the 14th
    settled = with_results(saved_card("one-friday-fights-181", status="completed"))  # 10 days old
    ancient = saved_card("one-samurai-6", status="completed", date="2026-11-29")  # 15 days old
    asked = pages({fresh["url"]: load_one_html("one-friday-fights-182"),
                   settled["url"]: load_one_html("one-friday-fights-181")})
    one_today("2026-12-14")
    out = write_saved(tmp_path, listed, fresh, settled, ancient)
    kept = scrape.recheck_recent_events(out, scraped_urls={listed["url"]})
    assert [e["name"] for e in kept] == [fresh["name"], settled["name"]]
    assert asked == [fresh["url"], settled["url"]]  # both recent ones are read; the 15-day-old one is not
    assert keys(kept[1]) == keys(stamped(settled))  # each bout keeps its key


def test_recheck_keeps_reading_an_older_card_while_a_bout_has_no_result(tmp_path, pages, one_today):
    """FF181 ten days on, one bout still without a result (a late result, or
    one the page corrected): its page is read again and the result arrives.
    The card is read again on the next run too (14 days in all)."""
    slug = "one-friday-fights-181"
    saved = with_results(saved_card(slug, status="completed"))
    saved["fights"][4]["result"] = None
    asked = pages({saved["url"]: load_one_html(slug)})
    one_today("2026-12-14")
    out = write_saved(tmp_path, saved)
    ev = scrape.recheck_recent_events(out, scraped_urls=set())[0]
    assert asked == [saved["url"]]
    got = ev["fights"][4]["result"]
    assert (got["winner"], got["method"], got["round"]) == truth_result(slug, 4)
    assert keys(ev) == keys(stamped(saved))
    out.write_text(json.dumps({"events": [ev]}), encoding="utf-8")
    assert scrape.recheck_recent_events(out, scraped_urls=set()) == [ev]
    assert asked == [saved["url"]] * 2


def test_a_result_the_page_corrects_on_day_ten_reaches_the_file(tmp_path, pages, one_today, capsys):
    """The FF180 case, on FF181: the saved file says one fighter won, the
    page now says the other. The page's result replaces the saved one, and
    the run's log names the bout and both results so the owner can tell
    players (Discord does not post it again)."""
    slug = "one-friday-fights-181"
    pages({ONE_URL.format(slug=slug): load_one_html(slug)})
    one_today("2026-12-14")
    out = write_saved(tmp_path, saved_card(slug, status="completed"))
    saved = scrape.recheck_recent_events(out, scraped_urls=set())[0]      # every result as the page has it
    real = truth_result(slug, 4)
    saved["fights"][4]["result"]["winner"] = "b" if real[0] == "a" else "a"
    out.write_text(json.dumps({"events": [saved]}), encoding="utf-8")
    capsys.readouterr()
    ev = scrape.recheck_recent_events(out, scraped_urls=set())[0]
    got = ev["fights"][4]["result"]
    assert (got["winner"], got["method"], got["round"]) == real
    out = capsys.readouterr().out
    notice = [line for line in out.splitlines() if line.startswith("::notice title=ONE result corrected::")]
    assert len(notice) == 1 and ev["fights"][4]["key"] in notice[0]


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
    saved = [saved_card("one-friday-fights-182"), with_results(saved_card("one-friday-fights-181", status="completed"))]
    out, asked = run_main(tmp_path, monkeypatch, pages, one_today, saved)
    assert out["source"] == "onefc.com" and out["event_count"] == 4
    assert [(e["name"], e["status"], e["fight_count"]) for e in out["events"]] == [
        ("ONE Friday Fights 183 & The Inner Circle 43", "upcoming", 14),
        ("ONE Fight Night 50", "upcoming", 9),
        ("ONE Friday Fights 182 & The Inner Circle 42", "completed", 14),
        ("ONE Friday Fights 181 & The Inner Circle 41", "completed", 13),
    ]
    assert sum(1 for f in out["events"][2]["fights"] if f["result"]) == 14
    assert ONE_URL.format(slug="one-friday-fights-181") in asked       # 10 days old, every result in: still read (14 days)
    # every bout in the file has a key, and no two share one (the database
    # takes the whole file in one go and refuses a key that comes twice)
    all_keys = [k for e in out["events"] for k in keys(e)]
    assert all(all_keys) and len(set(all_keys)) == len(all_keys) == 50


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
    assert out["events"][1] == stamped(saved183)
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
    assert out["events"][1] == stamped(saved183)


def test_upcoming_card_that_is_no_longer_listed_is_kept(tmp_path, pages, one_today):
    """A card that has left the upcoming list before its date (postponed?
    pulled?) used to go from the file at once, and its fight keys with it.
    Now it stays: its own page is asked, and when onefc.com says there is no
    such page either the card is marked "unlisted" — and counted, see
    test_vanished_one.py. When its page just doesn't load, nothing at all is
    held against it. A card whose page was tried and failed THIS run while
    it is listed is kept exactly as saved, as before."""
    saved = saved_card("one-friday-fights-183")
    asked = pages({saved["url"]: NO_SUCH_PAGE})
    one_today("2026-12-14")
    out = write_saved(tmp_path, saved)
    unlisted = {**stamped(saved), "unlisted": {"since": "2026-12-14T10:00:00Z", "reads": 1}}
    assert scrape.recheck_recent_events(out, scraped_urls=set()) == [unlisted]
    assert asked == [saved["url"]]
    assert scrape.recheck_recent_events(out, scraped_urls=set(), unread_urls={"https://www.onefc.com/events/other/"}) == [unlisted]
    assert scrape.recheck_recent_events(out, scraped_urls=set(), unread_urls={saved["url"]}) == [stamped(saved)]
    assert scrape.recheck_recent_events(out, scraped_urls={saved["url"]}, unread_urls={saved["url"]}) == []
    pages({})                                              # its page doesn't load
    assert scrape.recheck_recent_events(out, scraped_urls=set()) == [stamped(saved)]


@pytest.mark.parametrize("saved_date", ["", "soon", None])
def test_unread_card_saved_without_a_date_is_kept_too(tmp_path, pages, one_today, capsys, saved_date):
    """A card whose page never gave a date has no age to judge it by. When
    its page fails this run it is kept like any other unread card. Unlisted,
    it is treated as a card that hasn't started: kept, and its own page asked."""
    saved = saved_card("one-friday-fights-183", date=saved_date)
    asked = pages({saved["url"]: NO_SUCH_PAGE})
    one_today("2026-12-14")
    out = write_saved(tmp_path, saved)
    assert scrape.recheck_recent_events(out, scraped_urls=set(), unread_urls={saved["url"]}) == [stamped(saved)]
    assert "::warning title=ONE card not updated::" in capsys.readouterr().out
    assert asked == []
    assert scrape.recheck_recent_events(out, scraped_urls=set()) == [
        {**stamped(saved), "unlisted": {"since": "2026-12-14T10:00:00Z", "reads": 1}}]
    assert scrape.recheck_recent_events(out, scraped_urls={saved["url"]}, unread_urls={saved["url"]}) == []
    assert asked == [saved["url"]]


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
    assert stamped(saved183) in out["events"]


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


# ── A1: an event still on the upcoming list is merged with its saved card ───
# main() used to merge only events that had LEFT the upcoming list; a listed
# event was written straight from the page, so a flipped or respelled bout
# got a new fight key and the picks on the old key were orphaned.

def test_main_keeps_saved_order_for_an_event_still_on_the_upcoming_list(tmp_path, monkeypatch, pages, one_today):
    saved = saved_card("one-friday-fights-183")
    f = saved["fights"][0]                       # saved as Bosi v Maxjandee; page says Maxjandee v Bosi
    f["fighter_a"], f["fighter_b"] = f["fighter_b"], f["fighter_a"]
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    assert pairs(out["events"][0])[0] == ("Sandro Bosi", "Jaradchai Maxjandee")
    assert pairs(out["events"][0])[1:] == pairs(saved)[1:]
    assert keys(out["events"][0]) == first_keys(saved)


def test_main_keeps_the_fight_key_when_a_name_is_respelled_on_an_event_still_on_the_upcoming_list(
        tmp_path, monkeypatch, pages, one_today):
    saved = saved_card("one-friday-fights-183")
    # Same athlete (same profile link), earlier spelling of the name
    saved["fights"][4]["fighter_a"]["name"] = "Sunday Boomdeksean"
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    card = out["events"][0]
    # The key is the one the bout had under the earlier spelling — the one
    # the picks are on — and no other bout's key moved either.
    assert keys(card) == first_keys(saved)
    assert card["fights"][4]["key"] == sync_db.fight_key("ONE", saved["name"], "Sunday Boomdeksean", "Alex Usieto")
    # The page's spelling is what is shown now; the earlier one is remembered.
    assert card["fights"][4]["fighter_a"]["name"] == truth.BOUTS["one-friday-fights-183"][4][1] != "Sunday Boomdeksean"
    assert card["fights"][4]["fighter_a"]["was"] == ["Sunday Boomdeksean"]
    assert pairs(card)[:4] + pairs(card)[5:] == pairs(saved)[:4] + pairs(saved)[5:]


def test_main_keeps_details_odds_and_a_saved_result_for_an_event_still_on_the_upcoming_list(
        tmp_path, monkeypatch, pages, one_today):
    saved = saved_card("one-friday-fights-183")
    saved["fights"][2]["result"] = dict(scrape.CANCELLED)          # called off earlier; picks refunded
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    card = out["events"][0]
    assert card["fights"][0]["fighter_a"]["record"] == "3-1-0"      # no --enrich in this run: kept from the saved card
    assert card["fights"][3]["odds"] == [1.72, 2.09]
    # The cancelled bout stays cancelled under its key, after the page's
    # bouts. The page shows its two fighters again: that is a new bout with
    # a key of its own, open for picks, and the old one is marked so the
    # site doesn't list both (the refunds on it stand).
    old_key = keys(stamped(saved))[2]
    assert len(card["fights"]) == 15 and pairs(card)[14] == pairs(card)[2] == pairs(saved)[2]
    assert card["fights"][14]["result"] == {"winner": "void", "method": "Cancelled", "round": None}
    assert card["fights"][14]["key"] == old_key and card["fights"][14]["relisted"] is True
    assert card["fights"][2]["result"] is None and "relisted" not in card["fights"][2]
    assert card["fights"][2]["key"] == sync_db.fight_key("ONE", card["name"], *pairs(card)[2], again=2) != old_key
    assert [bool(f.get("main_event")) for f in card["fights"]] == [True] + [False] * 14


def test_main_keeps_a_bout_on_a_listed_card_when_the_page_no_longer_shows_it(tmp_path, monkeypatch, pages, one_today, capsys):
    """A bout that leaves a card that is still on the upcoming list used to
    be left out of the file. Now it stays, after the page's bouts, under its
    key, marked "missing" — off the card for now, not cancelled (what happens
    next is in test_vanished_one.py). The run's log names it."""
    saved = saved_card("one-friday-fights-183")
    saved["fights"].append(bout("Jordan Wilson", "jordan-wilson", "Chalamkhao Sitkhunma", "chalamkhao-sitkhunma", id=15))
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    card = out["events"][0]
    assert pairs(card) == pairs(saved) and keys(card) == keys(stamped(saved))
    assert card["fights"][14]["missing"] == {"since": "2026-12-14T10:00:00Z", "reads": 1}
    assert card["fights"][14]["result"] is None and card["fight_count"] == 15
    assert not any("missing" in f for f in card["fights"][:14])
    said = capsys.readouterr().out
    assert "[off the card for now] ONE Friday Fights 183 & The Inner Circle 43: Jordan Wilson v Chalamkhao Sitkhunma" in said
    assert "::warning" not in said and "::notice title=ONE bout" not in said


def test_main_gives_an_event_renamed_by_the_site_its_new_name_and_its_old_keys(tmp_path, monkeypatch, pages, one_today):
    """onefc.com adds "& The Inner Circle 43" to a Friday Fights card some
    days after listing it. The address stays, so it is the same event: the
    new name is shown and every bout keeps the key it got under the old one."""
    saved = saved_card("one-friday-fights-183", name="ONE Friday Fights 183")
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, [saved])
    card = out["events"][0]
    assert card["name"] == "ONE Friday Fights 183 & The Inner Circle 43"
    assert card["source_id"] == "one-friday-fights-183"
    assert keys(card) == first_keys(saved)
    assert keys(card) != first_keys(card)


def test_main_gives_new_bouts_the_key_the_formula_always_gave(tmp_path, monkeypatch, pages, one_today):
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, saved_events=None)
    for ev in out["events"]:
        assert keys(ev) == first_keys(ev)
    assert [ev["source_id"] for ev in out["events"]] == ["one-friday-fights-183", "onefightnight50"]


def test_main_twice_changes_nothing_the_second_time(tmp_path, monkeypatch, pages, one_today):
    first, _ = run_main(tmp_path, monkeypatch, pages, one_today, saved_events=None)
    second, _ = run_main(tmp_path, monkeypatch, pages, one_today, saved_events=None)
    assert second["events"] == first["events"]


def test_main_first_run_without_a_saved_file(tmp_path, monkeypatch, pages, one_today):
    out, asked = run_main(tmp_path, monkeypatch, pages, one_today, saved_events=None)
    assert [e["name"] for e in out["events"]] == ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"]
    assert asked == [scrape.EVENTS_URL, ONE_URL.format(slug="one-friday-fights-183"), ONE_URL.format(slug="onefightnight50")]
    assert out["events"][0]["fights"][0]["fighter_a"] == {
        "name": "Jaradchai Maxjandee", "country": "", "flag": "",
        "profile": "https://www.onefc.com/athletes/jaradchai-maxjandee/"}


def test_a_key_already_used_in_the_ufc_file_is_not_given_to_a_one_bout(tmp_path, monkeypatch, pages, one_today, capsys):
    """Both scrapers look at BOTH data files before giving a new key (the
    database keeps ONE and UFC fights in one table, so a key must not be in
    use twice across the two). The mirror image of the UFC test
    test_a_key_already_used_in_the_one_file_is_not_given_to_a_ufc_bout."""
    main_event = truth.BOUTS["onefightnight50"][0]
    taken = sync_db.fight_key("ONE", "ONE Fight Night 50", main_event[1], main_event[3])
    (tmp_path / "ufc_events.json").write_text(json.dumps({"promotion": "UFC", "events": [{"name": "UFC 335", "fights": [
        {"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "key": taken}]}]}), encoding="utf-8")
    out, _ = run_main(tmp_path, monkeypatch, pages, one_today, saved_events=None)
    card = out["events"][1]
    assert card["name"] == "ONE Fight Night 50" and pairs(card)[0] == (main_event[1], main_event[3])
    assert card["fights"][0]["key"] == sync_db.fight_key("ONE", "ONE Fight Night 50", main_event[1], main_event[3], again=2) != taken
    assert keys(card)[1:] == first_keys(card)[1:]                 # every other bout: the usual key
    assert capsys.readouterr().out.count("::warning title=ONE fight key already in use::") == 1


# ── an event whose address changes ──────────────────────────────────────────
# onefc.com's addresses are irregular ("onefightnight50" next to
# "one-friday-fights-183"), and an event is recognised by the last part of
# its address. If that is ever tidied up, the card must not be taken for a
# new one: every bout would get a second key and leave its picks behind.

NEW_FN50 = "https://www.onefc.com/events/one-fight-night-50/"


def run_with_fn50_at_a_new_address(tmp_path, monkeypatch, pages, one_today, saved_events, today):
    by_url = {scrape.EVENTS_URL: LISTING.replace("/events/onefightnight50/", "/events/one-fight-night-50/"),
              ONE_URL.format(slug="one-friday-fights-183"): load_one_html("one-friday-fights-183"),
              NEW_FN50: load_one_html("onefightnight50")}
    asked = pages(by_url)
    one_today(today)
    write_saved(tmp_path, *saved_events)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    return json.loads((tmp_path / "events.json").read_text(encoding="utf-8")), asked


def fn50_saved_a_little_differently():
    """FN50 as saved some days ago: one bout with its corners the other way
    round and one name spelled differently, so the keys in the file are NOT
    what the formula would give for the page as it reads today."""
    saved = saved_card("onefightnight50")
    f = saved["fights"][1]
    f["fighter_a"], f["fighter_b"] = f["fighter_b"], f["fighter_a"]
    saved["fights"][2]["fighter_b"]["name"] += "x"
    return stamped(saved)


@pytest.mark.parametrize("today", ["2026-12-14", "2026-12-19", "2026-12-20"])     # before, on and after its day
def test_a_card_whose_address_changes_keeps_every_key(tmp_path, monkeypatch, pages, one_today, capsys, today):
    saved50 = fn50_saved_a_little_differently()
    out, asked = run_with_fn50_at_a_new_address(tmp_path, monkeypatch, pages, one_today,
                                                [stamped(saved_card("one-friday-fights-183")), saved50], today)
    fn50 = [e for e in out["events"] if e["name"] == "ONE Fight Night 50"]
    assert len(fn50) == 1                                           # once, not the old copy next to the new one
    card = fn50[0]
    assert (card["url"], card["source_id"]) == (NEW_FN50, "one-fight-night-50")
    assert keys(card) == keys(saved50) != first_keys(card)
    assert pairs(card)[1] == pairs(saved50)[1]                      # the swapped bout stays the way it was saved
    assert card["fights"][2]["fighter_b"]["was"] == [saved50["fights"][2]["fighter_b"]["name"]]
    all_keys = [k for e in out["events"] for k in keys(e)]
    assert len(set(all_keys)) == len(all_keys)                      # no key twice: the database refuses that
    assert saved50["url"] not in asked                              # the old address is not asked for again
    said = capsys.readouterr().out
    assert "fight key already in use" not in said
    assert said.count("::warning title=ONE card found under a new address::ONE Fight Night 50") == 1
    assert saved50["url"] in said and NEW_FN50 in said

    # the next run finds it by its new address, like any other card, and says nothing
    again, _ = run_with_fn50_at_a_new_address(tmp_path, monkeypatch, pages, one_today, out["events"], today)
    assert again["events"] == out["events"]
    assert "::warning" not in capsys.readouterr().out


def test_a_card_at_a_new_address_that_cannot_be_matched_is_new_and_the_log_says_what_to_do(
        tmp_path, monkeypatch, pages, one_today, capsys):
    """Same name but another day in the saved file: not surely the same
    card, so nothing is taken over. Its bouts then find their usual keys in
    use and get second ones — the warning has to say this may be the same
    card at a new address, because then the picks need moving by hand."""
    saved50 = stamped(saved_card("onefightnight50", date="2026-12-26"))
    out, _ = run_with_fn50_at_a_new_address(tmp_path, monkeypatch, pages, one_today, [saved50], "2026-12-14")
    card = next(e for e in out["events"] if e["name"] == "ONE Fight Night 50")
    assert not set(keys(card)) & set(keys(saved50))
    said = capsys.readouterr().out
    assert "card found under a new address" not in said
    assert said.count("::warning title=ONE fight key already in use::") == 9
    assert "SETUP.md" in said


# ── a card we have stays in the file for as long as onefc.com lists it ──────
# A fight's key is saved with the fight, in the data file. A card that left
# the file for one run came back as a new card: any bout whose names or
# corners had changed since it was first seen came back under another key.

def test_a_saved_card_is_still_read_when_it_is_listed_further_down_than_max(tmp_path, monkeypatch, pages, one_today, capsys):
    """--max says how many events are taken from the top of the list. A card
    we already have must not fall out of the file because newly announced
    events have pushed it below that line."""
    saved50 = fn50_saved_a_little_differently()
    by_url = {scrape.EVENTS_URL: LISTING}                       # FF183 first, FN50 second
    for slug in truth.BOUTS:
        by_url[ONE_URL.format(slug=slug)] = load_one_html(slug)
    asked = pages(by_url)
    one_today("2026-12-14")
    write_saved(tmp_path, saved50)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "1"])
    scrape.main()
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in out["events"]] == ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"]
    assert asked == [scrape.EVENTS_URL, ONE_URL.format(slug="one-friday-fights-183"), ONE_URL.format(slug="onefightnight50")]
    assert keys(out["events"][1]) == keys(saved50) != first_keys(out["events"][1])
    assert "::warning" not in capsys.readouterr().out


def test_a_card_we_do_not_have_yet_is_only_taken_from_the_top_of_the_list(tmp_path, monkeypatch, pages, one_today):
    """The line for NEW cards is unchanged — and so is the one for a card
    whose day has come: that one is looked after by the re-check."""
    by_url = {scrape.EVENTS_URL: LISTING}
    for slug in truth.BOUTS:
        by_url[ONE_URL.format(slug=slug)] = load_one_html(slug)
    asked = pages(by_url)
    one_today("2026-12-14")
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "1"])
    scrape.main()
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in out["events"]] == ["ONE Friday Fights 183 & The Inner Circle 43"]
    assert ONE_URL.format(slug="onefightnight50") not in asked

    # FN50's day, with FN50 saved: read once, and by the re-check — which,
    # unlike the read of an upcoming card, keeps a saved bout the page no
    # longer shows (its picks are settled or refunded from there).
    one_today("2026-12-19")
    saved50 = saved_card("onefightnight50")
    saved50["fights"].append(bout("Jordan Wilson", "jordan-wilson", "Chalamkhao Sitkhunma", "chalamkhao-sitkhunma", id=10))
    write_saved(tmp_path, stamped(saved50))
    del asked[:]
    scrape.main()
    assert asked.count(ONE_URL.format(slug="onefightnight50")) == 1
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in out["events"]].count("ONE Fight Night 50") == 1
    fn50 = next(e for e in out["events"] if e["name"] == "ONE Fight Night 50")
    assert pairs(fn50)[-1] == ("Jordan Wilson", "Chalamkhao Sitkhunma") and fn50["fight_count"] == 10


def test_a_card_that_is_no_longer_listed_stays_and_the_log_says_so_once(tmp_path, monkeypatch, pages, one_today, capsys):
    """A card that hasn't started and has left onefc.com's list — and whose
    own page is gone too — used to go from the site. Now it stays
    in the file with every key, marked "unlisted" (no new picks), and the
    run says so with a yellow note: once, not on every run after."""
    listing_without_fn50 = LISTING.replace('<a href="https://www.onefc.com/events/onefightnight50/">ONE Fight Night 50</a>', "")
    pages({scrape.EVENTS_URL: listing_without_fn50, ONE_URL.format(slug="onefightnight50"): NO_SUCH_PAGE,
           ONE_URL.format(slug="one-friday-fights-183"): load_one_html("one-friday-fights-183")})
    one_today("2026-12-14")
    write_saved(tmp_path, saved_card("one-friday-fights-183"), saved_card("onefightnight50"))
    monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path), "--max", "4"])
    scrape.main()
    out = json.loads((tmp_path / "events.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in out["events"]] == ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"]
    fn50 = out["events"][1]
    assert fn50["unlisted"] == {"since": "2026-12-14T10:00:00Z", "reads": 1}
    assert keys(fn50) == keys(stamped(saved_card("onefightnight50"))) and all(f["result"] is None for f in fn50["fights"])
    assert capsys.readouterr().out.count("::warning title=ONE card no longer listed::ONE Fight Night 50 (2026-12-19)") == 1
    scrape.main()
    assert "::warning" not in capsys.readouterr().out             # said once, not on every run after
