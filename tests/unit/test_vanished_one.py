"""
Bouts and cards that disappear, ONE Championship: whole runs of
scraper/scrape.py, one after another, with the saved pages standing in for
onefc.com. A bout is "pulled" by cutting its block out of a copy of the saved
page; putting the page back plays a glitch that passed.

The rules themselves are in scraper/off_card.py (tested on made-up cards in
test_off_card.py). What these tests pin is what ends up in data/events.json
after each run, and what the sync job and the site make of it.
"""
import json
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

import guest_side
import odds
import scrape
import sync_db
import truth_one as truth
from saved import ONE_URL, load_one_html, one_html_mid_card

FF182, FF183, FN50 = "one-friday-fights-182", "one-friday-fights-183", "onefightnight50"
FF183_NAME, FN50_NAME = truth.EVENTS[FF183]["name"], truth.EVENTS[FN50]["name"]
VOID = {"winner": "void", "method": "Cancelled", "round": None}
# Heavyweight Kickboxing on FF183: the bout these tests pull
MERCERA = ("Jeremy Mercera", "Karim El Omrani")


def page(slug, without=()):
    """The saved page, minus every bout that has one of these fighters (profile slugs)."""
    soup = BeautifulSoup(load_one_html(slug), "html.parser")
    for block in soup.select("div.event-matchup"):
        if {scrape._athlete_slug(a["href"]) for a in block.select("a.face[href]")} & set(without):
            block.decompose()
    return str(soup)


def listing(*slugs):
    return "<html><body>" + "".join(f'<a href="https://www.onefc.com/events/{s}/">{s}</a>' for s in slugs) + "</body></html>"


GONE = 404      # served for an address onefc.com says doesn't exist ("404, no such page")
NO_CARD = "<html><head><title>Events - ONE Championship</title></head><body><h1>Upcoming events</h1></body></html>"
NOT_READABLE = "<html><head><title>ONE Friday Fights 183 - ONE Championship</title></head><body>" \
               "<div class='event-matchup'><a href='/athletes/a/'>A</a><a href='/athletes/b/'>B</a></div></body></html>"


@pytest.fixture
def run(tmp_path, monkeypatch, one_today):
    """run(when, {slug: html, None or GONE}, listed=[slugs]) — one whole run
    of the ONE scraper at that moment. None is a page that doesn't load, GONE
    one onefc.com says doesn't exist. Returns the events the run wrote, by
    name; a run that stops (events page down) returns None and leaves the
    file alone. run.asked lists the addresses the last run asked for."""
    def go(when, served, listed=(FF183, FN50), most=4, args=()):
        by_url = {scrape.EVENTS_URL: listing(*listed) if listed is not None else None}
        by_url.update({ONE_URL.format(slug=slug): html for slug, html in served.items()})
        go.asked = []

        def fake_fetch(url, retries=2):
            go.asked.append(url)
            if by_url.get(url) == GONE:
                scrape.NO_SUCH_PAGE.add(url)       # what the real fetch() does on a 404
                return None
            return BeautifulSoup(by_url[url], "html.parser") if by_url.get(url) else None
        monkeypatch.setattr(scrape, "fetch", fake_fetch)
        one_today(when)
        monkeypatch.setattr("sys.argv", ["scrape.py", "--out", str(tmp_path / "data"), "--max", str(most), *args])
        try:
            scrape.main()
        except SystemExit:
            return None
        return {e["name"]: e for e in saved_file(tmp_path)["events"]}
    return go


def saved_file(tmp_path):
    return json.loads((tmp_path / "data" / "events.json").read_text(encoding="utf-8"))


def bout_of(ev, names):
    found = [f for f in ev["fights"] if (f["fighter_a"]["name"], f["fighter_b"]["name"]) == names]
    assert len(found) == 1, f"{names}: {len(found)} bouts"
    return found[0]


def plain(fight):
    """A bout without its "id" — its place on the card, which follows the page."""
    return {k: v for k, v in fight.items() if k != "id"}


def others(ev, names):
    return [plain(f) for f in ev["fights"] if (f["fighter_a"]["name"], f["fighter_b"]["name"]) != names]


FULL = {FF183: page(FF183), FN50: page(FN50)}
PULLED = {FF183: page(FF183, without=["jeremy-mercera"]), FN50: page(FN50)}


# ── one bout ────────────────────────────────────────────────────────────────

def test_one_read_without_a_bout_voids_nothing(run, capsys):
    first = run("2026-12-08T10:00", FULL)
    key = bout_of(first[FF183_NAME], MERCERA)["key"]
    out = run("2026-12-09T10:00", PULLED)
    card = out[FF183_NAME]
    gone = bout_of(card, MERCERA)
    assert gone["key"] == key and gone["result"] is None
    assert gone["missing"] == {"since": "2026-12-09T10:00:00Z", "reads": 1}
    assert card["fights"][-1] == gone and len(card["fights"]) == 14 and card["fight_count"] == 14
    assert others(card, MERCERA) == others(first[FF183_NAME], MERCERA)      # the 13 others exactly as they were
    assert out[FN50_NAME] == first[FN50_NAME]
    said = capsys.readouterr().out
    assert f"[off the card for now] {FF183_NAME}: Jeremy Mercera v Karim El Omrani (key {key})" in said
    assert "cancelled" not in said.split("[off the card for now]")[1]


def test_two_reads_two_hours_apart_void_nothing(run):
    """A fight weekend: runs at 05:30 and 07:30 on Sunday. Two reads, but the
    page may simply be wrong all morning."""
    run("2026-12-12T10:00", FULL)
    run("2026-12-13T05:30", PULLED)
    out = run("2026-12-13T07:30", PULLED)
    gone = bout_of(out[FF183_NAME], MERCERA)
    assert gone["result"] is None and gone["missing"] == {"since": "2026-12-13T05:30:00Z", "reads": 2}
    out = run("2026-12-13T10:00", PULLED)                   # the daily run the same morning: still not 20 hours
    assert bout_of(out[FF183_NAME], MERCERA)["result"] is None
    assert bout_of(out[FF183_NAME], MERCERA)["missing"]["reads"] == 3


def test_two_reads_a_day_apart_void_exactly_that_bout(run, capsys):
    first = run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", PULLED)
    capsys.readouterr()
    out = run("2026-12-10T10:00", PULLED)
    card = out[FF183_NAME]
    gone = bout_of(card, MERCERA)
    assert gone["result"] == VOID and "missing" not in gone
    assert gone["key"] == bout_of(first[FF183_NAME], MERCERA)["key"]
    assert others(card, MERCERA) == others(first[FF183_NAME], MERCERA)      # nobody else was touched
    assert all(f["result"] is None for f in others(card, MERCERA))
    assert out[FN50_NAME] == first[FN50_NAME]
    said = capsys.readouterr().out
    assert said.count("::notice title=ONE bout cancelled::") == 1
    assert f"{FF183_NAME}: Jeremy Mercera v Karim El Omrani (key {gone['key']}) has been off the card since " \
           f"2026-12-09T10:00:00Z (2 reads in a row) — marked cancelled, picks refunded." in said
    # and it stays: cancelled, in the file, on every run until the card leaves the file
    again = run("2026-12-11T10:00", PULLED)
    assert again[FF183_NAME] == card
    assert "::notice title=ONE bout cancelled::" not in capsys.readouterr().out


def test_a_bout_that_reappears_before_it_is_cancelled_is_as_it_was(run, capsys):
    first = run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", PULLED)
    out = run("2026-12-10T10:00", FULL)                     # a day later it is back: the read on the 9th was wrong
    back = bout_of(out[FF183_NAME], MERCERA)
    assert "missing" not in back and back["result"] is None
    assert back == bout_of(first[FF183_NAME], MERCERA)
    assert [f["key"] for f in out[FF183_NAME]["fights"]] == [f["key"] for f in first[FF183_NAME]["fights"]]   # in its old place
    assert "[back on the card]" in capsys.readouterr().out
    # gone again from the 11th: counted from nothing
    out = run("2026-12-11T10:00", PULLED)
    assert bout_of(out[FF183_NAME], MERCERA)["missing"] == {"since": "2026-12-11T10:00:00Z", "reads": 1}


def test_half_the_card_gone_is_not_believed_at_first(run, capsys):
    """A page that suddenly shows 7 of 14 bouts is a page that didn't load
    properly far more often than a card that lost half its bouts. The seven
    are marked (no new picks) and nothing is cancelled: not on the first
    read, not on four reads within two days. Those reads are counted apart
    ("doubted"). When the page is whole again, nothing happened."""
    seven = [truth.BOUTS[FF183][i][2] for i in range(7, 14)]         # one fighter of each of the last seven bouts
    half = {FF183: page(FF183, without=seven), FN50: page(FN50)}
    first = run("2026-12-08T10:00", FULL)
    for n, when in enumerate(("2026-12-09T10:00", "2026-12-09T12:00", "2026-12-10T10:00", "2026-12-11T09:00"), 1):
        capsys.readouterr()
        out = run(when, half)
        card = out[FF183_NAME]
        assert [f["key"] for f in card["fights"]] == [f["key"] for f in first[FF183_NAME]["fights"]]
        assert all(f["result"] is None for f in card["fights"])
        assert [f.get("missing") for f in card["fights"]] == [None] * 7 + [
            {"since": None, "reads": 0, "doubted": {"since": "2026-12-09T10:00:00Z", "reads": n}}] * 7
        said = capsys.readouterr().out
        assert said.count(f"::warning title=ONE read not trusted::{FF183_NAME}: 7 of the 14 bouts") == 1
        assert "cancelled, picks refunded" not in said
    # the page is whole again: all marks go
    out = run("2026-12-11T10:00", FULL)
    assert out[FF183_NAME] == first[FF183_NAME]
    # half gone again later: the count starts from nothing
    out = run("2026-12-12T10:00", half)
    assert out[FF183_NAME]["fights"][-1]["missing"]["doubted"] == {"since": "2026-12-12T10:00:00Z", "reads": 1}


def test_half_the_card_gone_for_good_is_cancelled_on_the_third_read_two_days_on(run, capsys, tmp_path, monkeypatch):
    """The same seven bouts missing on three reads in a row over 48 hours:
    the card really was cut down. They are cancelled then — exactly those
    seven; the seven that stayed are as they were. (Before, they stayed "off
    the card for now" until two weeks after the card, with a warning on
    every run, and a visitor's pick on them was never refunded.)"""
    seven = [truth.BOUTS[FF183][i][2] for i in range(7, 14)]
    half = {FF183: page(FF183, without=seven), FN50: page(FN50)}
    first = run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", half)
    out = run("2026-12-10T10:00", half)
    assert all(f["result"] is None for f in out[FF183_NAME]["fights"])
    capsys.readouterr()
    out = run("2026-12-11T10:00", half)
    card = out[FF183_NAME]
    assert [f["key"] for f in card["fights"]] == [f["key"] for f in first[FF183_NAME]["fights"]]
    assert [plain(f) for f in card["fights"][:7]] == [plain(f) for f in first[FF183_NAME]["fights"][:7]]
    assert all(f["result"] == VOID and "missing" not in f for f in card["fights"][7:])
    said = capsys.readouterr().out
    assert said.count("::notice title=ONE bout cancelled::") == 7 and "read not trusted" not in said
    assert "has been off the card since 2026-12-09T10:00:00Z (3 reads in a row)" in said
    assert out[FN50_NAME] == first[FN50_NAME]
    # nothing more happens on later runs
    capsys.readouterr()
    again = run("2026-12-12T10:00", half)
    assert again[FF183_NAME] == out[FF183_NAME] and "::warning" not in capsys.readouterr().out
    # and the sync job sends them as cancelled, so signed-in picks are refunded at the next sync
    odds.main([str(tmp_path / "data" / "events.json")])
    monkeypatch.setattr(sync_db, "ROOT", tmp_path)
    rows = {r["fight_key"]: r for r in sync_db.rows_from_data("2026-12-12T10:07:00Z")}
    assert [rows[f["key"]].get("result_winner") for f in card["fights"]] == [None] * 7 + ["void"] * 7


@pytest.mark.parametrize("bad_page", [None, NOT_READABLE, "<html><body>maintenance</body></html>"])
def test_a_page_that_does_not_load_or_cannot_be_read_counts_nothing(run, bad_page, capsys):
    run("2026-12-08T10:00", FULL)
    marked = run("2026-12-09T10:00", PULLED)
    for when in ("2026-12-10T10:00", "2026-12-11T10:00", "2026-12-12T10:00"):
        out = run(when, {FF183: bad_page, FN50: page(FN50)})
        assert out[FF183_NAME] == marked[FF183_NAME]        # the card exactly as saved: one read counted, as before
        assert "::warning title=ONE card not updated::" in capsys.readouterr().out
    assert bout_of(out[FF183_NAME], MERCERA)["missing"] == {"since": "2026-12-09T10:00:00Z", "reads": 1}
    # the next read that works is the second one that misses the bout — days after the first
    out = run("2026-12-13T10:00", PULLED)
    assert bout_of(out[FF183_NAME], MERCERA)["result"] == VOID


def test_a_run_that_cannot_load_the_events_page_changes_nothing(run, tmp_path):
    run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", PULLED)
    before = (tmp_path / "data" / "events.json").read_text(encoding="utf-8")
    assert run("2026-12-10T10:00", PULLED, listed=None) is None
    assert (tmp_path / "data" / "events.json").read_text(encoding="utf-8") == before


def test_a_bout_whose_opponent_is_replaced_is_cancelled_and_the_new_bout_is_its_own(run):
    """Mercera's opponent is swapped: the old bout goes the way of any pulled
    bout, the new one has another key and no mark. Picks don't move across."""
    first = run("2026-12-08T10:00", FULL)
    swapped = page(FF183).replace("karim-el-omrani", "somebody-else").replace("Karim El Omrani", "Somebody Else")
    run("2026-12-09T10:00", {FF183: swapped, FN50: page(FN50)})
    out = run("2026-12-10T10:00", {FF183: swapped, FN50: page(FN50)})
    old, new = bout_of(out[FF183_NAME], MERCERA), bout_of(out[FF183_NAME], ("Jeremy Mercera", "Somebody Else"))
    assert old["result"] == VOID and old["key"] == bout_of(first[FF183_NAME], MERCERA)["key"]
    assert new["result"] is None and "missing" not in new and new["key"] != old["key"]


# ── what the sync job and the site make of it ───────────────────────────────

def rows(tmp_path, monkeypatch, seen_at="2026-12-10T10:07:00Z"):
    """The rows the sync job would send after this run. Odds are set first,
    as in the workflow — on a copy, so the scraper's own file stays as the
    scraper wrote it."""
    data = saved_file(tmp_path)
    odds.add_odds(data)
    copy = tmp_path / "as_synced" / "data"
    copy.mkdir(parents=True, exist_ok=True)
    (copy / "events.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sync_db, "ROOT", tmp_path / "as_synced")
    return {r["fight_key"]: r for r in sync_db.rows_from_data(seen_at)}


def test_while_a_bout_is_off_the_card_it_takes_no_picks_anywhere(run, tmp_path, monkeypatch):
    run("2026-12-08T10:00", FULL)
    out = run("2026-12-09T10:00", PULLED)
    key = bout_of(out[FF183_NAME], MERCERA)["key"]
    sent = rows(tmp_path, monkeypatch)
    assert len(sent) == 23                                   # still sent: 14 + 9
    assert "last_seen_at" not in sent[key] and "result_winner" not in sent[key]     # ...but not as "on the card"
    assert all(r["last_seen_at"] == "2026-12-10T10:07:00Z" for k, r in sent.items() if k != key)
    # the site: off the card for now, for a visitor who isn't signed in too
    view = guest_side.site_view(saved_file(tmp_path)["events"])["fights"][0]
    assert [f["id"] for f in view if f["off"]] == [key]
    assert all(f["result"] is None for f in view)


def test_a_cancelled_bout_is_sent_as_void_and_refunds_a_guest(run, tmp_path, monkeypatch):
    run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", PULLED)
    out = run("2026-12-10T10:00", PULLED)
    gone = bout_of(out[FF183_NAME], MERCERA)
    sent = rows(tmp_path, monkeypatch)[gone["key"]]
    assert sent["result_winner"] == "void" and sent["last_seen_at"] == "2026-12-10T10:07:00Z"
    settled = guest_side.settle(out[FF183_NAME], gone, guest_side.every_market(gone))
    assert set(guest_side.outcomes(settled).values()) == {"void"}
    assert settled["balance"] == guest_side.START_BALANCE           # every stake back


def test_a_cancelled_bout_that_comes_back_is_a_new_bout_that_takes_picks(run, tmp_path, monkeypatch, capsys):
    """Cancelled on the 10th, refunded — final. On the 12th onefc.com lists
    the bout again. It is on the card as a NEW bout: its own key, open, no
    mark; the cancelled one keeps its key and its "cancelled" and is only
    hidden on the site. Nothing is ever settled twice on one key."""
    first = run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", PULLED)
    cancelled = run("2026-12-10T10:00", PULLED)
    old_key = bout_of(cancelled[FF183_NAME], MERCERA)["key"]
    capsys.readouterr()
    out = run("2026-12-12T10:00", FULL)
    both = [f for f in out[FF183_NAME]["fights"] if (f["fighter_a"]["name"], f["fighter_b"]["name"]) == MERCERA]
    new, old = both
    assert plain(old) == {**plain(bout_of(cancelled[FF183_NAME], MERCERA)), "relisted": True}
    assert new["result"] is None and "missing" not in new and "relisted" not in new
    assert new["key"] == sync_db.fight_key("ONE", FF183_NAME, *MERCERA, again=2) != old_key
    assert out[FF183_NAME]["fights"].index(new) == first[FF183_NAME]["fights"].index(bout_of(first[FF183_NAME], MERCERA))
    said = capsys.readouterr().out
    assert "[back after being cancelled]" in said and "::warning title=ONE fight key already in use::" in said
    # database rows: the old key stays void, the new one is open and on the card
    sent = rows(tmp_path, monkeypatch)
    assert sent[old_key]["result_winner"] == "void"
    assert "result_winner" not in sent[new["key"]] and sent[new["key"]]["last_seen_at"] == "2026-12-10T10:07:00Z"
    assert len(sent) == 24 and len({r["fight_key"] for r in sent.values()}) == 24
    # the site lists the bout once — the new one — and can still refund a guest's pick on the old key
    view = guest_side.site_view(saved_file(tmp_path)["events"])["fights"][0]
    shown = [f for f in view if not f["hidden"]]
    assert [f["id"] for f in shown if f["a"]["name"] == "Jeremy Mercera"] == [new["key"]]
    assert not any(f["off"] for f in shown) and len(shown) == 14
    settled = guest_side.settle(out[FF183_NAME], old, guest_side.every_market(old))
    assert set(guest_side.outcomes(settled).values()) == {"void"}
    # the run after: nothing new, nothing changed
    again = run("2026-12-13T10:00", FULL)
    assert again[FF183_NAME] == out[FF183_NAME]
    assert "::warning" not in capsys.readouterr().out


# ── a bout that moves to another card ───────────────────────────────────────

def test_a_bout_that_moves_to_the_next_card_is_cancelled_on_the_old_one_and_new_on_the_new_one(run):
    """Real case: Sangarthit Looksaikongdin v Zhao Chongyang was on ONE Friday
    Fights 182 and moved to 183 a week before. On 182 it is cancelled after
    the usual wait (its picks refunded); on 183 it is a bout of its own."""
    moved = ("Sangarthit Looksaikongdin", "Zhao Chongyang")
    ff182_name = truth.EVENTS[FF182]["name"]
    before_the_card = one_html_mid_card(FF182, still_to_come=14)       # FF182's page as it was before fight night
    # 182 as first saved: with the bout on it (taken from 183's page, where it is today)
    with_the_bout = BeautifulSoup(before_the_card, "html.parser")
    block = next(b for b in BeautifulSoup(load_one_html(FF183), "html.parser").select("div.event-matchup")
                 if "sangarthit-looksaikongdin" in str(b))
    with_the_bout.select("div.event-matchup")[-1].insert_after(block)
    first = run("2026-12-03T10:00", {FF182: str(with_the_bout), FF183: page(FF183, without=["zhao-chongyang"])},
                listed=(FF182, FF183))
    on_182 = bout_of(first[ff182_name], moved)
    assert len(first[ff182_name]["fights"]) == 15 and not [f for f in first[FF183_NAME]["fights"] if f["fighter_b"]["name"] == "Zhao Chongyang"]

    served = {FF182: before_the_card, FF183: page(FF183)}
    out = run("2026-12-04T10:00", served, listed=(FF182, FF183))
    assert bout_of(out[ff182_name], moved)["missing"]["reads"] == 1 and bout_of(out[ff182_name], moved)["result"] is None
    on_183 = bout_of(out[FF183_NAME], moved)
    assert on_183["result"] is None and "missing" not in on_183
    assert on_183["key"] == sync_db.fight_key("ONE", FF183_NAME, *moved) != on_182["key"]

    out = run("2026-12-05T10:00", served, listed=(FF182, FF183))
    assert bout_of(out[ff182_name], moved) == {**on_182, "result": VOID}
    assert bout_of(out[FF183_NAME], moved) == on_183                    # untouched by what happened on 182


# ── fight day and after ─────────────────────────────────────────────────────

def test_a_bout_pulled_on_fight_week_is_cancelled_by_the_results_not_by_the_clock(run, capsys):
    """Real case: Jordan Wilson v Chalamkhao Sitkhunma left ONE Friday Fights
    182 the night before. Missing on the 10th and on fight day — two reads,
    more than 20 hours — but the card has started: nothing is cancelled
    while it is going on. The day after, the results page doesn't have the
    bout: cancelled then."""
    pulled = ("Jordan Wilson", "Chalamkhao Sitkhunma")
    name = truth.EVENTS[FF182]["name"]
    before = BeautifulSoup(one_html_mid_card(FF182, still_to_come=14), "html.parser")
    extra = BeautifulSoup(str(before.select("div.event-matchup")[-1]), "html.parser")
    html = str(extra)
    last = truth.BOUTS[FF182][-1]
    html = html.replace(last[2], "jordan-wilson").replace(last[4], "chalamkhao-sitkhunma").replace(last[1], pulled[0]).replace(last[3], pulled[1])
    with_it = BeautifulSoup(str(before), "html.parser")
    with_it.select("div.event-matchup")[-1].insert_after(BeautifulSoup(html, "html.parser"))
    first = run("2026-12-09T10:00", {FF182: str(with_it)}, listed=(FF182,))
    assert len(first[name]["fights"]) == 15
    key = bout_of(first[name], pulled)["key"]

    out = run("2026-12-10T18:00", {FF182: str(before)}, listed=(FF182,))             # the evening before
    assert bout_of(out[name], pulled)["missing"] == {"since": "2026-12-10T18:00:00Z", "reads": 1}
    out = run("2026-12-11T10:00", {FF182: str(before)}, listed=(FF182,))             # fight day, before the first bell
    out = run("2026-12-11T18:30", {FF182: one_html_mid_card(FF182, still_to_come=5)}, listed=(FF182,))   # mid-card, 24.5 hours on
    gone = bout_of(out[name], pulled)
    assert gone["result"] is None and gone["missing"] == {"since": "2026-12-10T18:00:00Z", "reads": 3}
    assert "cancelled, picks refunded" not in capsys.readouterr().out

    out = run("2026-12-12T10:00", {FF182: load_one_html(FF182)}, listed=())            # the day after: off the list, results in
    gone = bout_of(out[name], pulled)
    assert gone["result"] == VOID and gone["key"] == key and "missing" not in gone
    assert sum(1 for f in out[name]["fights"] if f["result"] and f["result"]["winner"] != "void") == 14
    assert f"::notice title=ONE bouts cancelled::{name}: 1 bout(s) not on the results page" in capsys.readouterr().out


# ── a whole card that leaves the events page ────────────────────────────────

def test_a_card_off_the_events_page_whose_own_page_is_still_there_just_stays(run, capsys):
    first = run("2026-12-08T10:00", FULL)
    capsys.readouterr()
    for when in ("2026-12-09T10:00", "2026-12-10T10:00", "2026-12-11T10:00", "2026-12-12T10:00"):
        out = run(when, FULL, listed=(FF183,))
        assert out[FN50_NAME] == first[FN50_NAME] and "unlisted" not in out[FN50_NAME]
        assert capsys.readouterr().out.count(f"::warning title=ONE card not on the events page::{FN50_NAME} (2026-12-19)") == 1


def test_a_card_that_is_gone_everywhere_is_kept_then_cancelled_after_three_runs_over_two_days(run, capsys, tmp_path, monkeypatch):
    first = run("2026-12-08T10:00", FULL)
    gone = {FF183: page(FF183), FN50: GONE}
    out = run("2026-12-09T10:00", gone, listed=(FF183,))
    assert out[FN50_NAME] == {**first[FN50_NAME], "unlisted": {"since": "2026-12-09T10:00:00Z", "reads": 1}}
    # no new picks meanwhile: none of its bouts is sent as "on the card", and the site shows them off
    sent = rows(tmp_path, monkeypatch)
    assert [k for k, r in sent.items() if "last_seen_at" not in r] == [f["key"] for f in first[FN50_NAME]["fights"]]
    view = guest_side.site_view(saved_file(tmp_path)["events"])["fights"]
    assert all(f["off"] for f in view[1]) and not any(f["off"] for f in view[0])

    out = run("2026-12-10T10:00", gone, listed=(FF183,))
    assert out[FN50_NAME]["unlisted"] == {"since": "2026-12-09T10:00:00Z", "reads": 2}
    out = run("2026-12-10T12:00", gone, listed=(FF183,))                # a third run, but only 26 hours on
    assert out[FN50_NAME]["unlisted"]["reads"] == 3 and all(f["result"] is None for f in out[FN50_NAME]["fights"])
    capsys.readouterr()
    out = run("2026-12-11T10:00", gone, listed=(FF183,))                # 48 hours
    card = out[FN50_NAME]
    assert [f["result"] for f in card["fights"]] == [VOID] * 9
    assert [f["key"] for f in card["fights"]] == [f["key"] for f in first[FN50_NAME]["fights"]]
    assert card["unlisted"] == {"since": "2026-12-09T10:00:00Z", "reads": 4, "cancelled": "2026-12-11T10:00:00Z"}
    assert out[FF183_NAME] == first[FF183_NAME]                         # the other card is not touched
    said = capsys.readouterr().out
    assert said.count(f"::notice title=ONE card cancelled::{FN50_NAME} (2026-12-19)") == 1 and "::warning" not in said
    # once it is cancelled, the rest of the events page is no longer read to look for it
    run("2026-12-12T10:00", {**gone, "one-samurai-6": load_one_html("one-samurai-6")}, listed=(FF183, "one-samurai-6"), most=1)
    assert ONE_URL.format(slug="one-samurai-6") not in run.asked
    # it stays in the file, cancelled, until 14 days after its day
    assert run("2026-12-20T10:00", {FF183: None}, listed=())[FN50_NAME]["fights"] == card["fights"]
    assert FN50_NAME in run("2027-01-02T10:00", {}, listed=(FF183,))
    assert FN50_NAME not in (run("2027-01-03T10:00", {FF183: page(FF183)}, listed=(FF183,)) or {})


class _Answer:
    def __init__(self, status):
        self.status_code, self.text = status, "<html><body>x</body></html>"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise scrape.requests.HTTPError(f"{self.status_code} Server Error")


@pytest.mark.parametrize("status,gone,tries", [(404, True, 1), (410, True, 1), (500, False, 3), (403, False, 3), (200, False, 1)])
def test_fetch_tells_no_such_page_from_a_page_that_did_not_load(monkeypatch, status, gone, tries):
    """"No such page" (404, 410) is an answer: noted, and not asked again.
    Any other failure is no answer: tried three times, noted nowhere."""
    url, asked = ONE_URL.format(slug=FN50), []
    monkeypatch.setattr(scrape, "NO_SUCH_PAGE", set())
    monkeypatch.setattr(scrape, "time", SimpleNamespace(sleep=lambda seconds: None))      # the pause between tries
    monkeypatch.setattr(scrape.requests, "get", lambda u, **kw: asked.append(u) or _Answer(status))
    soup = scrape.fetch(url)
    assert (soup is not None) == (status == 200)
    assert (url in scrape.NO_SUCH_PAGE) == gone and len(asked) == tries


@pytest.mark.parametrize("answer", [None, NOT_READABLE])
def test_a_card_off_the_events_page_whose_own_page_gives_no_answer_is_not_counted(run, answer, capsys):
    """The page doesn't load, or it has bouts on it that can't be read: that
    says nothing about the card. It stays exactly as saved — still taking
    picks — however many runs it lasts, and each run says so."""
    first = run("2026-12-08T10:00", FULL)
    for when in ("2026-12-09T10:00", "2026-12-10T10:00", "2026-12-11T10:00", "2026-12-12T10:00", "2026-12-13T10:00"):
        capsys.readouterr()
        out = run(when, {FF183: page(FF183), FN50: answer}, listed=(FF183,))
        assert out[FN50_NAME] == first[FN50_NAME]
        said = capsys.readouterr().out
        assert said.count(f"::warning title=ONE card not updated::{FN50_NAME} (2026-12-19) is not on onefc.com's events page") == 1
        assert "no longer listed" not in said and "cancelled" not in said
    # ...and a run without an answer neither adds to a count that has begun nor ends it
    gone = {FF183: page(FF183), FN50: GONE}
    run("2026-12-14T10:00", gone, listed=(FF183,))
    out = run("2026-12-15T10:00", {FF183: page(FF183), FN50: answer}, listed=(FF183,))
    assert out[FN50_NAME]["unlisted"] == {"since": "2026-12-14T10:00:00Z", "reads": 1}
    out = run("2026-12-16T10:00", gone, listed=(FF183,))
    assert out[FN50_NAME]["unlisted"] == {"since": "2026-12-14T10:00:00Z", "reads": 2}
    assert all(f["result"] is None for f in out[FN50_NAME]["fights"])


@pytest.mark.parametrize("answer", [NO_CARD, "another card"])
def test_a_page_that_loads_without_the_card_counts_like_a_page_that_is_gone(run, answer):
    """onefc.com may answer for a removed event with some other page instead
    of "no such page": one with no card on it at all, or another event's."""
    first = run("2026-12-08T10:00", FULL)
    served = {FF183: page(FF183), FN50: page(FF182) if answer == "another card" else answer}
    out = run("2026-12-09T10:00", served, listed=(FF183,))
    assert out[FN50_NAME] == {**first[FN50_NAME], "unlisted": {"since": "2026-12-09T10:00:00Z", "reads": 1}}


def test_a_gone_page_is_not_counted_in_a_run_that_could_read_no_other_card(run, capsys):
    """If no card page at all can be read in a run, the trouble is with
    onefc.com or with the page reader — not with this one card."""
    first = run("2026-12-08T10:00", FULL)
    for when in ("2026-12-09T10:00", "2026-12-10T10:00", "2026-12-11T10:00", "2026-12-12T10:00"):
        capsys.readouterr()
        out = run(when, {FF183: None, FN50: GONE}, listed=(FF183,))
        assert out[FN50_NAME] == first[FN50_NAME] and out[FF183_NAME] == first[FF183_NAME]
        assert "no other card's page could be read in this run either" in capsys.readouterr().out


def test_a_card_that_moved_to_a_new_address_further_down_the_list_is_found_not_counted(run, capsys):
    """Only the first --max events of the list are read for new cards. A
    saved card that is gone from its address may be further down under a new
    one — so before it is treated as gone, the rest of the list is read to
    look for it. Found: same card, same keys, new address. A card down there
    that we don't have is still not taken."""
    first = run("2026-12-08T10:00", FULL)
    served = {FF183: page(FF183), FN50: GONE, "one-fight-night-50-bangkok": page(FN50), "one-samurai-6": load_one_html("one-samurai-6")}
    out = run("2026-12-09T10:00", served, listed=(FF183, "one-samurai-6", "one-fight-night-50-bangkok"), most=1)
    assert sorted(out) == sorted([FF183_NAME, FN50_NAME])              # ONE SAMURAI 6 was looked at, not taken
    moved = out[FN50_NAME]
    assert moved["url"] == ONE_URL.format(slug="one-fight-night-50-bangkok") and "unlisted" not in moved
    assert [f["key"] for f in moved["fights"]] == [f["key"] for f in first[FN50_NAME]["fights"]]
    assert ONE_URL.format(slug="one-samurai-6") in run.asked and ONE_URL.format(slug=FN50) not in run.asked
    assert "::warning title=ONE card found under a new address::" in capsys.readouterr().out
    # with every saved card on the list, nothing beyond --max is read
    run("2026-12-10T10:00", served, listed=(FF183, "one-samurai-6", "one-fight-night-50-bangkok"), most=1)
    assert ONE_URL.format(slug="one-samurai-6") not in run.asked


def test_a_card_that_is_listed_again_before_it_was_cancelled_is_as_it_was(run):
    first = run("2026-12-08T10:00", FULL)
    gone = {FF183: page(FF183), FN50: GONE}
    run("2026-12-09T10:00", gone, listed=(FF183,))
    run("2026-12-10T10:00", gone, listed=(FF183,))
    out = run("2026-12-11T10:00", FULL)                                 # the third day: it is back
    assert out[FN50_NAME] == first[FN50_NAME] and "unlisted" not in out[FN50_NAME]
    # away again: counted from nothing
    out = run("2026-12-12T10:00", gone, listed=(FF183,))
    assert out[FN50_NAME]["unlisted"] == {"since": "2026-12-12T10:00:00Z", "reads": 1}


def test_a_card_whose_own_page_comes_back_is_no_longer_counted(run):
    first = run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", {FF183: page(FF183), FN50: GONE}, listed=(FF183,))
    out = run("2026-12-10T10:00", FULL, listed=(FF183,))                # still not on the events page, but its page is back
    assert out[FN50_NAME] == first[FN50_NAME]


def test_a_cancelled_card_that_is_listed_again_comes_back_as_new_bouts(run, capsys):
    first = run("2026-12-08T10:00", FULL)
    gone = {FF183: page(FF183), FN50: GONE}
    for when in ("2026-12-09T10:00", "2026-12-10T10:00", "2026-12-11T10:00"):
        run(when, gone, listed=(FF183,))
    out = run("2026-12-12T10:00", FULL)
    card = out[FN50_NAME]
    assert "unlisted" not in card and len(card["fights"]) == 18
    new, old = card["fights"][:9], card["fights"][9:]
    assert [f["key"] for f in old] == [f["key"] for f in first[FN50_NAME]["fights"]]
    assert all(f["result"] == VOID and f["relisted"] is True for f in old)
    assert all(f["result"] is None and "relisted" not in f for f in new)
    assert not {f["key"] for f in new} & {f["key"] for f in old} and len({f["key"] for f in new}) == 9


def test_a_postponed_card_keeps_its_bouts_and_just_changes_its_date(run):
    """Same address, new date: the same card. Every bout keeps its key."""
    first = run("2026-12-08T10:00", FULL)
    later = page(FN50).replace("2026-12-19T09:00:00+07:00", "2027-01-09T09:00:00+07:00")
    out = run("2026-12-09T10:00", {FF183: page(FF183), FN50: later})
    assert out[FN50_NAME]["date"] == "2027-01-09"
    # (the start, 09:00 in Bangkok, moves with the day)
    moved = {**first[FN50_NAME], "date": "2027-01-09", "start": "2027-01-09T02:00:00Z"}
    assert out[FN50_NAME] == moved
    # also when the events page has dropped it meanwhile and only its own page says so
    out = run("2026-12-10T10:00", {FF183: page(FF183), FN50: later}, listed=(FF183,))
    assert out[FN50_NAME] == moved


# ── the key of a cancelled bout, once its card has left the file ────────────

def test_the_key_of_a_cancelled_bout_is_kept_on_a_list_when_its_card_leaves_the_file(run, tmp_path, capsys):
    """The database keeps the row of a cancelled bout as "cancelled" for
    good. So that no later bout is ever given the same key (it could not be
    picked on), the key stays in the data file on a list after the card has
    gone — only for cancelled bouts, and with the day the card left."""
    run("2026-12-08T10:00", FULL)
    run("2026-12-09T10:00", PULLED)
    out = run("2026-12-10T10:00", PULLED)
    gone = bout_of(out[FF183_NAME], MERCERA)
    assert gone["result"] == VOID and "retired_keys" not in saved_file(tmp_path)
    # 1 January: the card (18 December) is over and still in the file, its 14th day. 2 January: it leaves.
    assert FF183_NAME in run("2027-01-01T10:00", {FN50: page(FN50)}, listed=(FN50,))
    assert "retired_keys" not in saved_file(tmp_path)
    capsys.readouterr()
    out = run("2027-01-02T10:00", {FN50: page(FN50)}, listed=(FN50,))
    assert FF183_NAME not in out
    assert saved_file(tmp_path)["retired_keys"] == {gone["key"]: "2027-01-02"}
    assert f"[key retired] {FF183_NAME}: the cancelled bout Jeremy Mercera v Karim El Omrani has left the data file" in capsys.readouterr().out
    # it stays on the list on later runs, and the odds step doesn't lose it
    run("2027-01-03T10:00", {FN50: page(FN50)}, listed=(FN50,))
    odds.main([str(tmp_path / "data" / "events.json")])
    assert saved_file(tmp_path)["retired_keys"] == {gone["key"]: "2027-01-02"}


def test_a_key_retired_in_the_ufc_file_is_not_given_to_a_one_bout_either(run, tmp_path, capsys):
    """Both scrapers look at both files' lists, as they do for the keys that
    are in use."""
    a, b = MERCERA
    usual = sync_db.fight_key("ONE", FF183_NAME, a, b)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "ufc_events.json").write_text(json.dumps({"events": [], "retired_keys": {usual: "2026-11-30"}}), encoding="utf-8")
    out = run("2026-12-08T10:00", FULL)
    assert bout_of(out[FF183_NAME], MERCERA)["key"] == sync_db.fight_key("ONE", FF183_NAME, a, b, again=2)
    assert "::notice title=ONE cancelled bout booked again::" in capsys.readouterr().out
    assert "retired_keys" not in saved_file(tmp_path)                  # the ONE file's own list is only its own
    assert json.loads((tmp_path / "data" / "ufc_events.json").read_text(encoding="utf-8"))["retired_keys"] == {usual: "2026-11-30"}


# ── small rules of the whole-card bookkeeping that nothing else pins ────────

def test_a_card_that_is_listed_again_loses_its_mark_even_when_its_page_cannot_be_read(run, capsys):
    """Off the schedule on one run; on the next it is on the events page
    again, but its own page doesn't load. It is on the schedule — the mark
    goes, and the card is otherwise exactly as saved. (With the mark left
    on, the card would stay "off the schedule" and closed for picks until a
    run could read its page.)"""
    first = run("2026-12-08T10:00", FULL)
    out = run("2026-12-09T10:00", {FF183: page(FF183), FN50: GONE}, listed=(FF183,))
    assert out[FN50_NAME]["unlisted"] == {"since": "2026-12-09T10:00:00Z", "reads": 1}
    capsys.readouterr()
    out = run("2026-12-10T10:00", {FF183: page(FF183), FN50: None})          # listed again, page down
    assert out[FN50_NAME] == first[FN50_NAME] and "unlisted" not in out[FN50_NAME]
    assert f"::warning title=ONE card not updated::{FN50_NAME}" in capsys.readouterr().out


def test_a_card_off_the_events_page_takes_its_name_and_venue_from_its_own_page(run, tmp_path):
    """Its own page still shows the card, so the card is updated from that
    page like a listed one — the venue it names today, not the one saved."""
    first = run("2026-12-08T10:00", FULL)
    data = saved_file(tmp_path)
    next(e for e in data["events"] if e["name"] == FN50_NAME)["venue"] = "Some Other Hall, Elsewhere"
    (tmp_path / "data" / "events.json").write_text(json.dumps(data), encoding="utf-8")
    out = run("2026-12-09T10:00", FULL, listed=(FF183,))
    assert out[FN50_NAME]["venue"] == truth.EVENTS[FN50]["venue"] == first[FN50_NAME]["venue"]


def test_a_cancelled_card_without_a_date_leaves_the_file_14_days_after_it_was_called_off(tmp_path, monkeypatch, one_today):
    """A card with a date leaves the file 14 days after that date. One that
    never had a date can't: it goes 14 days after it was declared cancelled
    (otherwise it would sit in the file for good)."""
    url = ONE_URL.format(slug="one-undated-night")
    undated = {"name": "ONE Undated Night", "date": "", "url": url, "status": "upcoming",
               "unlisted": {"since": "2026-12-01T10:00:00Z", "reads": 3, "cancelled": "2026-12-03T10:00:00Z"},
               "fights": [{"key": "fgone1", "result": dict(VOID), "fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}}]}
    out_file = tmp_path / "events.json"
    out_file.write_text(json.dumps({"events": [undated]}), encoding="utf-8")

    def gone(asked, retries=2):
        scrape.NO_SUCH_PAGE.add(asked)
        return None
    monkeypatch.setattr(scrape, "fetch", gone)
    at = lambda day: scrape.datetime.fromisoformat(day + "T10:00:00+00:00")
    one_today("2026-12-16")
    kept = scrape.recheck_recent_events(out_file, set(), now=at("2026-12-16"))             # 13 days on: still there
    assert [e["name"] for e in kept] == ["ONE Undated Night"]
    assert kept[0]["unlisted"]["cancelled"] == "2026-12-03T10:00:00Z" and kept[0]["fights"][0]["result"] == VOID
    one_today("2026-12-17")
    assert scrape.recheck_recent_events(out_file, set(), now=at("2026-12-17")) == []       # 14 days on: gone
    # a cancelled card WITH a date is not touched by this rule: it stays until 14 days after that date
    dated = {**undated, "date": "2026-12-30"}
    out_file.write_text(json.dumps({"events": [dated]}), encoding="utf-8")
    assert [e["name"] for e in scrape.recheck_recent_events(out_file, set(), now=at("2026-12-17"))] == ["ONE Undated Night"]


def test_a_card_read_only_to_look_for_a_moved_one_costs_no_profile_fetches(run, monkeypatch):
    """A saved card is missing from the events page, so the cards further
    down the list than --max are read too — only to see whether one of them
    is the missing card under a new address. One that isn't ours is not
    taken, so with --enrich none of its fighters' profile pages is fetched
    (some 25 requests for nothing, on every run)."""
    import time as real_time
    quiet = SimpleNamespace(sleep=lambda seconds: None, strftime=real_time.strftime, gmtime=real_time.gmtime)
    run("2026-12-08T10:00", FULL)
    monkeypatch.setattr(scrape, "time", quiet)                                # --enrich pauses between profile pages
    out = run("2026-12-09T10:00", {FF183: page(FF183), FF182: page(FF182), FN50: GONE}, listed=(FF183, FF182), most=1,
              args=("--enrich",))
    assert ONE_URL.format(slug=FF182) in run.asked and truth.EVENTS[FF182]["name"] not in out      # read, and not taken
    profiles = lambda slug: {a["href"] for a in BeautifulSoup(page(slug), "html.parser").select("div.event-matchup a.face[href]")}
    only_on_182 = profiles(FF182) - profiles(FF183)
    assert len(only_on_182) > 10
    assert profiles(FF183) & set(run.asked)                                   # the card we do take is enriched
    assert not only_on_182 & set(run.asked)
