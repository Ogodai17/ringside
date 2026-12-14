"""
scraper/off_card.py on made-up cards: what happens, read by read, to a saved
bout the page no longer shows, and to a whole card the source no longer lists.

The same rules driven through the real scrapers with the saved pages are in
test_vanished_one.py and test_vanished_ufc.py; on the site's whole history in
test_vanished_history.py.
"""
import copy
from datetime import datetime, timedelta, timezone

import pytest

import fight_identity as fid
import off_card
from off_card import BEFORE, DURING, OVER

T0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
VOID = {"winner": "void", "method": "Cancelled", "round": None}
WON = {"winner": "a", "method": "Decision", "round": 3}


def bout(n, **extra):
    """Bout number n of a made-up card: two fighters nobody else has."""
    return {"label": "Flyweight Muay Thai", "discipline": "mt", "result": None, "key": f"fkey{n}",
            "fighter_a": {"name": f"Red Fighter {n}", "profile": f"https://www.onefc.com/athletes/red-{n}/"},
            "fighter_b": {"name": f"Blue Fighter {n}", "profile": f"https://www.onefc.com/athletes/blue-{n}/"}, **extra}


def card(numbers, **extra):
    return {"name": "ONE Test Night", "date": "2026-12-19", "url": "https://www.onefc.com/events/one-test-night/",
            "fights": [bout(n) for n in numbers], **extra}


def read(saved, shown, hours=0, phase=BEFORE, results=None):
    """One run: the page shows the bouts numbered `shown` (results: {number:
    result} the page gives). Returns (the card to save, what after_reading said)."""
    fresh = card(shown)
    for f, n in zip(fresh["fights"], shown):
        del f["key"]                                    # a page carries no keys
        f["result"] = copy.deepcopy((results or {}).get(n))
    total, with_result = len(fresh["fights"]), sum(1 for f in fresh["fights"] if f["result"])
    report = fid.merge_card(fresh, copy.deepcopy(saved), ids_follow_spelling=True)
    off_card.keep_on_card(fresh, report["unseen"])
    said = off_card.after_reading(fresh, report, T0 + timedelta(hours=hours), phase, "ONE", total, with_result, True)
    fid.give_first_keys([fresh], "ONE", fid.keys_in([saved]))
    return fresh, said


def by_key(ev):
    return {f["key"]: f for f in ev["fights"]}


# ── which reads are believed ────────────────────────────────────────────────

@pytest.mark.parametrize("seen,newly_gone,believed", [
    (13, 1, True),      # the usual case: one bout pulled
    (10, 4, True),      # the most the history has: 4 of 14, the day before ONE Friday Fights 181
    (8, 6, True),
    (7, 7, False),      # half the card at once
    (2, 7, False),      # the real misread of ONE Fight Night 48: 7 of 9
    (1, 1, True),       # early two-bout card loses one
    (2, 2, False),      # half of four
    (3, 2, True),
    (0, 1, False),      # nothing of the saved card is on the page: wrong or empty page
    (0, 0, False),
    (14, 0, True),      # nothing newly gone
])
def test_believable(seen, newly_gone, believed):
    assert off_card.believable(seen, newly_gone) is believed


# ── one bout, read by read ──────────────────────────────────────────────────

def test_the_first_read_without_a_bout_marks_it_and_cancels_nothing():
    ev, said = read(card(range(1, 11)), [1, 2, 3, 4, 5, 6, 7, 8, 9])
    gone = by_key(ev)["fkey10"]
    assert gone["missing"] == {"since": "2026-12-08T10:00:00Z", "reads": 1} and gone["result"] is None
    assert ev["fights"][-1] is gone                      # kept after the page's bouts
    assert said["believed"] and said["cancelled"] == [] and said["marked"] == [gone]
    assert not any("missing" in f for f in ev["fights"][:9])


@pytest.mark.parametrize("hours,reads_before,cancelled", [
    (2, 1, False),       # two reads two hours apart (a fight weekend): not enough time
    (19.9, 1, False),
    (20, 1, True),       # two reads, 20 hours: cancelled
    (24, 1, True),
    (24, 5, True),
])
def test_cancelled_only_after_two_reads_and_twenty_hours(hours, reads_before, cancelled):
    saved = card(range(1, 11))
    saved["fights"][9]["missing"] = {"since": "2026-12-08T10:00:00Z", "reads": reads_before}
    ev, said = read(saved, [1, 2, 3, 4, 5, 6, 7, 8, 9], hours=hours)
    gone = by_key(ev)["fkey10"]
    if cancelled:
        assert gone["result"] == VOID and gone["result"] is not off_card.CANCELLED and "missing" not in gone
        assert said["cancelled"] == [gone]
    else:
        assert gone["result"] is None and gone["missing"] == {"since": "2026-12-08T10:00:00Z", "reads": reads_before + 1}
        assert said["cancelled"] == []
    assert all(f["result"] is None and "missing" not in f for f in ev["fights"][:9])     # nobody else is touched


def test_time_alone_is_not_enough():
    """Missed once, then no run counted for three days (the scrapers were
    skipped, the page didn't load): the next read is only the second — and
    with 20 hours long past, it cancels. One read never does."""
    ev, _ = read(card(range(1, 11)), [1, 2, 3, 4, 5, 6, 7, 8, 9])
    assert by_key(ev)["fkey10"]["result"] is None        # one read, however long ago it will be
    ev, _ = read(ev, [1, 2, 3, 4, 5, 6, 7, 8, 9], hours=72)
    assert by_key(ev)["fkey10"]["result"] == VOID


def test_a_bout_that_is_back_loses_its_mark_and_nothing_happened(capsys):
    ev, _ = read(card(range(1, 11)), [1, 2, 3, 4, 5, 6, 7, 8, 9])
    ev, said = read(ev, range(1, 11), hours=24)
    back = by_key(ev)["fkey10"]
    assert "missing" not in back and back["result"] is None and said["back"] == [back] and said["cancelled"] == []
    assert "[back on the card] ONE Test Night: Red Fighter 10 v Blue Fighter 10 (key fkey10)" in capsys.readouterr().out
    # gone again later: the count starts again from nothing
    ev, _ = read(ev, [1, 2, 3, 4, 5, 6, 7, 8, 9], hours=48)
    assert by_key(ev)["fkey10"]["missing"] == {"since": "2026-12-10T10:00:00Z", "reads": 1}


def doubted(since, reads):
    """The mark of a bout that only reads which were not believed have missed."""
    return {"since": None, "reads": 0, "doubted": {"since": since, "reads": reads}}


def test_half_the_card_gone_is_not_believed_on_the_first_reads(capsys):
    """Five of ten at once: far more often a page that didn't load properly.
    Marked (no new picks), nothing counted towards cancelling, nothing
    cancelled — but the reads are counted apart, on the bouts themselves."""
    saved = card(range(1, 11))
    for n, hours in enumerate((0, 24), 1):
        saved, said = read(saved, [1, 2, 3, 4, 5], hours=hours)
        assert not said["believed"] and said["cancelled"] == []
        gone = saved["fights"][5:]
        assert [f["key"] for f in gone] == [f"fkey{n}" for n in range(6, 11)]
        assert all(f["result"] is None and f["missing"] == doubted("2026-12-08T10:00:00Z", n) for f in gone)
        assert all("missing" not in f for f in saved["fights"][:5])
        out = capsys.readouterr().out
        assert out.count("::warning title=ONE read not trusted::ONE Test Night: 5 of the 10 bouts") == 1
        assert f"Reads in a row like this so far: {n}. If the same bouts are still missing on 3 such reads in a row " \
               f"over at least 48 hours, that is believed" in out


@pytest.mark.parametrize("reads_at,cancelled_at", [
    ((0, 24, 48), 48),              # the daily run: believed, and cancelled, on the third day
    ((0, 24, 47.9, 48), 48),        # three reads, but not yet 48 hours: one more
    ((0, 2, 4, 20), None),          # a fight weekend: four reads in 20 hours are not 48 hours
    ((0, 48), None),                # 48 hours, but only two reads
    ((0, 48, 480), 480),
    ((0, 2, 4, 6, 8, 72), 72),
])
def test_the_same_bouts_missing_on_three_reads_over_48_hours_are_believed_and_cancelled(reads_at, cancelled_at, capsys):
    """Half of a small card went at once and stays gone: the card really was
    cut down. (This used to stay "off the card for now" for good, with a
    warning on every run and no refund from the scrapers.)"""
    saved = card(range(1, 5))                               # an early card: four bouts, two of them pulled together
    for hours in reads_at:
        capsys.readouterr()
        saved, said = read(saved, [1, 2], hours=hours)
        gone = [by_key(saved)["fkey3"], by_key(saved)["fkey4"]]
        if hours == cancelled_at:
            assert said["believed"] and said["cancelled"] == gone
            assert all(f["result"] == VOID and "missing" not in f for f in gone)
            out = capsys.readouterr().out
            assert out.count("::notice title=ONE bout cancelled::ONE Test Night: ") == 2
            assert f"has been off the card since 2026-12-08T10:00:00Z ({reads_at.index(hours) + 1} reads in a row)" in out
            assert "read not trusted" not in out
        else:
            assert not said["believed"] and said["cancelled"] == []
            assert all(f["result"] is None and f["missing"] == doubted("2026-12-08T10:00:00Z", reads_at.index(hours) + 1)
                       for f in gone)
        assert all(f["result"] is None and "missing" not in f for f in saved["fights"][:2])     # the two that stayed
    # and from then on it is an ordinary card with two cancelled bouts on it
    if cancelled_at is not None:
        again, said = read(saved, [1, 2], hours=cancelled_at + 24)
        assert said["believed"] and said["cancelled"] == [] and again == saved


def test_a_card_whose_every_bout_was_replaced_is_cleared_up_too():
    """Four bouts replaced by four others. The first read shows none of the
    saved card and says nothing about it. From the second read on the four
    new bouts are part of the card, and the four old ones are "half the card
    missing": counted read by read, believed on the third such read, 48 hours
    after the first of them."""
    saved, said = read(card(range(1, 5)), [5, 6, 7, 8])
    assert not said["believed"] and all(f["missing"] == {"since": None, "reads": 0} for f in saved["fights"][4:])
    saved, said = read(saved, [5, 6, 7, 8], hours=24)
    assert not said["believed"] and all(f["missing"] == doubted("2026-12-09T10:00:00Z", 1) for f in saved["fights"][4:])
    saved, said = read(saved, [5, 6, 7, 8], hours=48)
    assert not said["believed"] and said["cancelled"] == []
    saved, said = read(saved, [5, 6, 7, 8], hours=72)
    assert said["believed"] and sorted(f["key"] for f in said["cancelled"]) == ["fkey1", "fkey2", "fkey3", "fkey4"]
    assert all(f["result"] is None and "missing" not in f for f in saved["fights"][:4])         # the new card is untouched


def test_a_bout_that_was_back_in_between_starts_again_from_nothing():
    """Two reads that weren't believed, then the page is whole again: it was
    a bad page after all. Missing again later, nothing of the earlier count
    is left."""
    saved = card(range(1, 5))
    for hours in (0, 24):
        saved, _ = read(saved, [1, 2], hours=hours)
    saved, said = read(saved, [1, 2, 3, 4], hours=48)
    assert said["believed"] and len(said["back"]) == 2 and not any("missing" in f for f in saved["fights"])
    saved, said = read(saved, [1, 2], hours=72)
    assert not said["believed"] and by_key(saved)["fkey3"]["missing"] == doubted("2026-12-11T10:00:00Z", 1)
    saved, said = read(saved, [1, 2], hours=96)
    assert not said["believed"] and said["cancelled"] == []


def test_nothing_is_cancelled_while_the_read_is_still_not_believed_about_other_bouts():
    """Bouts 4, 5 and 6 have been missing long enough to be believed. On the
    read that would do it, bouts 2 and 3 are gone too — two of the three
    that were left. That read is not believed, so it decides nothing for
    anybody; the next one, with 2 and 3 back, does."""
    saved = card(range(1, 7))
    for hours in (0, 24):
        saved, _ = read(saved, [1, 2, 3], hours=hours)
    saved, said = read(saved, [1], hours=48)
    assert not said["believed"] and said["cancelled"] == []
    assert all(by_key(saved)[f"fkey{n}"]["missing"] == doubted("2026-12-08T10:00:00Z", 3) for n in (4, 5, 6))
    assert all(by_key(saved)[f"fkey{n}"]["missing"] == doubted("2026-12-10T10:00:00Z", 1) for n in (2, 3))
    saved, said = read(saved, [1, 2, 3], hours=50)
    assert said["believed"] and sorted(f["key"] for f in said["cancelled"]) == ["fkey4", "fkey5", "fkey6"]
    assert all("missing" not in by_key(saved)[f"fkey{n}"] and by_key(saved)[f"fkey{n}"]["result"] is None for n in (1, 2, 3))


def test_one_more_bout_gone_on_the_read_that_believes_the_others_starts_its_own_count():
    """3 and 4 are believed gone on the third read. Bout 2 is missing on that
    read for the first time: one bout of the two that were left is an
    ordinary pulled bout — marked, counted once, cancelled a day later."""
    saved = card(range(1, 5))
    for hours in (0, 24):
        saved, _ = read(saved, [1, 2], hours=hours)
    saved, said = read(saved, [1], hours=48)
    assert said["believed"] and sorted(f["key"] for f in said["cancelled"]) == ["fkey3", "fkey4"]
    assert by_key(saved)["fkey2"]["missing"] == {"since": "2026-12-10T10:00:00Z", "reads": 1}
    saved, said = read(saved, [1], hours=72)
    assert [f["key"] for f in said["cancelled"]] == ["fkey2"]


def test_a_page_with_none_of_the_saved_card_neither_counts_nor_forgets(capsys):
    saved = card(range(1, 5))
    for hours in (0, 24):
        saved, _ = read(saved, [1, 2], hours=hours)
    in_file = lambda ev: {f["key"]: f.get("missing") for f in ev["fights"] if f["key"] in ("fkey1", "fkey2", "fkey3", "fkey4")}
    before = in_file(saved)
    assert before["fkey3"] == doubted("2026-12-08T10:00:00Z", 2)
    capsys.readouterr()
    saved, said = read(saved, [9], hours=48)                # some other card altogether
    assert not said["believed"] and said["cancelled"] == []
    assert in_file(saved)["fkey3"] == before["fkey3"] and in_file(saved)["fkey1"] == {"since": None, "reads": 0}
    # all four are what this read is not believed about — also the two that have been missing for two days
    assert "ONE Test Night: 4 of the 4 bouts we had are not on the page — none of the saved card is there" in capsys.readouterr().out


def test_the_warning_for_a_page_with_none_of_the_saved_card_promises_no_cancelling(capsys):
    read(card([1, 2]), [3, 4])
    out = capsys.readouterr().out
    assert "::warning title=ONE read not trusted::ONE Test Night: 2 of the 2 bouts we had are not on the page — none of " \
           "the saved card is there." in out
    assert "The scrapers cancel nothing while the page shows none of the card we saved" in out
    assert "that is believed" not in out
    assert out.count("::warning ") == 1


@pytest.mark.parametrize("phase,cancelled", [(DURING, False), (OVER, True)])
def test_believed_after_all_on_fight_day_and_after_the_card(phase, cancelled):
    """The third read falls on the card's day: the bouts are believed gone
    (their count is set) but nothing is cancelled on fight day. After the
    card, a results page without them cancels them."""
    saved = card(range(1, 5))
    for hours in (0, 24):
        saved, _ = read(saved, [1, 2], hours=hours)
    results = {1: WON, 2: WON} if phase == OVER else None
    saved, said = read(saved, [1, 2], hours=48, phase=phase, results=results)
    assert said["believed"]
    gone = [by_key(saved)["fkey3"], by_key(saved)["fkey4"]]
    if cancelled:
        assert said["cancelled"] == gone and all(f["result"] == VOID for f in gone)
    else:
        assert said["cancelled"] == [] and all(f["missing"] == {"since": "2026-12-08T10:00:00Z", "reads": 3} for f in gone)


@pytest.mark.parametrize("odd", [None, "yes", 7, {}, {"reads": "2"}, {"since": "soon", "reads": 9}, {"since": None, "reads": 3},
                                 {"since": "2026-12-01T10:00:00Z", "reads": True}])
def test_an_odd_count_of_doubted_reads_in_the_file_is_read_as_none(odd):
    saved = card(range(1, 5))
    for n in (2, 3):
        saved["fights"][n]["missing"] = {"since": None, "reads": 0, "doubted": odd}
    saved, said = read(saved, [1, 2], hours=240)
    assert not said["believed"] and said["cancelled"] == []
    assert by_key(saved)["fkey3"]["missing"] == doubted("2026-12-18T10:00:00Z", 1)


def test_a_read_that_is_not_believed_does_not_count_for_bouts_already_missing_either():
    saved = card(range(1, 11))
    saved["fights"][9]["missing"] = {"since": "2026-12-08T10:00:00Z", "reads": 1}
    ev, said = read(saved, [1, 2, 3, 4], hours=24)       # 5 more of the 9 that were left: not believed
    assert not said["believed"]
    assert by_key(ev)["fkey10"]["missing"] == {"since": "2026-12-08T10:00:00Z", "reads": 1} and by_key(ev)["fkey10"]["result"] is None


def test_a_read_that_is_not_believed_cancels_nothing_even_when_a_bout_has_waited_long_enough():
    """Missed on two reads already, the first of them a day ago: the next
    read would cancel it. But the next read shows half the card gone — it
    isn't believed, so it decides nothing, for this bout either."""
    saved = card(range(1, 11))
    saved["fights"][9]["missing"] = {"since": "2026-12-08T10:00:00Z", "reads": 2}
    ev, said = read(saved, [1, 2, 3, 4], hours=24)
    assert not said["believed"] and said["cancelled"] == []
    assert by_key(ev)["fkey10"]["result"] is None
    assert by_key(ev)["fkey10"]["missing"] == {"since": "2026-12-08T10:00:00Z", "reads": 2}
    ev, said = read(ev, range(1, 10), hours=26)          # the page is whole again, bar that bout: now it counts
    assert [f["key"] for f in said["cancelled"]] == ["fkey10"]


def test_a_card_that_was_really_redrawn_is_believed_once_the_new_bouts_are_part_of_it():
    """Five of ten bouts replaced by five new ones. The first read is not
    believed. From the next one on, more of the saved card is on the page
    than off it (the five new bouts are saved by then), so reads count — and
    the five old bouts are cancelled a day after the first read that counted."""
    saved, said = read(card(range(1, 11)), [1, 2, 3, 4, 5, 11, 12, 13, 14, 15])
    assert not said["believed"]
    saved, said = read(saved, [1, 2, 3, 4, 5, 11, 12, 13, 14, 15], hours=24)
    assert said["believed"] and said["cancelled"] == []
    saved, said = read(saved, [1, 2, 3, 4, 5, 11, 12, 13, 14, 15], hours=48)
    assert sorted(f["key"] for f in said["cancelled"]) == sorted(f"fkey{n}" for n in range(6, 11))


def test_nothing_of_the_saved_card_on_the_page_is_not_believed():
    saved, said = read(card([1]), [2, 3])
    assert not said["believed"] and saved["fights"][-1]["missing"] == {"since": None, "reads": 0}


def test_a_bout_with_a_result_that_the_page_drops_is_just_kept():
    saved = card(range(1, 6))
    saved["fights"][4]["result"] = dict(WON)
    saved["fights"][4]["missing"] = {"since": "2026-12-01T10:00:00Z", "reads": 3}     # can't be: a stray mark goes
    ev, said = read(saved, [1, 2, 3, 4], hours=24)
    assert by_key(ev)["fkey5"]["result"] == WON and "missing" not in by_key(ev)["fkey5"]
    assert said["marked"] == [] and said["cancelled"] == []


@pytest.mark.parametrize("mark", [None, "yes", 7, {}, {"reads": "2"}, {"since": "soon", "reads": 9}, {"since": None, "reads": 3},
                                  {"since": "2026-12-08T10:00:00Z", "reads": True}, {"since": "2026-12-08T10:00:00Z", "reads": -4}])
def test_an_odd_mark_in_the_file_is_read_as_no_read_counted_yet(mark):
    saved = card(range(1, 11))
    saved["fights"][9]["missing"] = mark
    ev, _ = read(saved, [1, 2, 3, 4, 5, 6, 7, 8, 9], hours=24)
    assert by_key(ev)["fkey10"]["missing"] == {"since": "2026-12-09T10:00:00Z", "reads": 1}
    assert by_key(ev)["fkey10"]["result"] is None


def test_the_kept_bout_is_not_a_second_main_event():
    saved = card(range(1, 6))
    saved["fights"][0]["main_event"] = True
    fresh = card([2, 3, 4, 5])
    fresh["fights"][0]["main_event"] = True               # the page's first bout
    report = fid.merge_card(fresh, saved, True)
    off_card.keep_on_card(fresh, report["unseen"])
    assert [bool(f.get("main_event")) for f in fresh["fights"]] == [True, False, False, False, False]


# ── once the card has started ───────────────────────────────────────────────

def test_nothing_is_cancelled_between_the_start_and_the_results():
    """Fight day: a bout missing for days and on many reads is still not
    cancelled while the card is going on — the page changes by the hour."""
    saved = card(range(1, 11))
    saved["fights"][9]["missing"] = {"since": "2026-12-01T10:00:00Z", "reads": 6}
    ev, said = read(saved, [1, 2, 3, 4, 5, 6, 7, 8, 9], hours=24, phase=DURING, results={1: WON, 2: WON})
    assert said["cancelled"] == [] and by_key(ev)["fkey10"]["result"] is None
    assert by_key(ev)["fkey10"]["missing"]["reads"] == 7


def test_after_the_card_a_results_page_without_the_bout_cancels_it_at_once():
    results = {n: dict(WON) for n in range(1, 10)}
    ev, said = read(card(range(1, 11)), [1, 2, 3, 4, 5, 6, 7, 8, 9], phase=OVER, results=results)   # first time missing
    assert by_key(ev)["fkey10"]["result"] == VOID and "missing" not in by_key(ev)["fkey10"]
    assert [f["key"] for f in said["cancelled"]] == ["fkey10"]


def test_after_the_card_a_page_without_results_cancels_nothing():
    ev, said = read(card(range(1, 11)), [1, 2, 3, 4, 5, 6, 7, 8, 9], phase=OVER, results={1: WON, 2: WON})   # 2 of 9
    assert said["cancelled"] == [] and by_key(ev)["fkey10"]["missing"]["reads"] == 1


def test_after_the_card_a_bout_known_to_be_gone_still_waits_for_the_results():
    """Off the card since before it started. The card is over, but the page
    shows hardly any results yet: nothing says the bout wasn't fought."""
    saved = card(range(1, 11))
    saved["fights"][9]["missing"] = {"since": "2026-12-18T10:00:00Z", "reads": 3}
    ev, said = read(saved, range(1, 10), hours=300, phase=OVER, results={1: WON, 2: WON})   # 2 of 9
    assert said["believed"] and said["cancelled"] == [] and by_key(ev)["fkey10"]["result"] is None
    assert by_key(ev)["fkey10"]["missing"]["reads"] == 4


def test_after_the_card_bouts_already_known_to_be_gone_need_only_a_results_page():
    """Four bouts went on believed reads before the card (4 of 14 is real:
    FF181). The results page cancels all four, although four at once would
    be too many for a first sighting."""
    saved = card(range(1, 15))
    for f in saved["fights"][10:]:
        f["missing"] = {"since": "2026-12-18T10:00:00Z", "reads": 1}
    results = {n: dict(WON) for n in range(1, 11)}
    ev, said = read(saved, range(1, 11), hours=300, phase=OVER, results=results)
    assert sorted(f["key"] for f in said["cancelled"]) == ["fkey11", "fkey12", "fkey13", "fkey14"]
    assert all(f["result"] == VOID for f in ev["fights"][10:])


def test_after_the_card_too_many_missing_for_the_first_time_are_left_for_a_person(capsys):
    results = {n: dict(WON) for n in range(1, 8)}
    ev, said = read(card(range(1, 11)), range(1, 8), phase=OVER, results=results)       # 3 of 10 at once
    assert said["cancelled"] == [] and all(f["result"] is None for f in ev["fights"][7:])
    assert "::warning title=ONE bouts not cancelled::3 of 10 saved bouts" in capsys.readouterr().out


def test_after_the_card_a_read_that_is_not_believed_cancels_nothing(capsys):
    """Two of four bouts are not on the results page. Two would be few
    enough for the results rule — but half the card at once is a read that
    isn't believed, and such a read never cancels anything, at any time."""
    results = {1: dict(WON), 2: dict(WON)}
    ev, said = read(card(range(1, 5)), [1, 2], phase=OVER, results=results)
    assert not said["believed"] and said["cancelled"] == []
    assert all(f["result"] is None and f["missing"] == doubted("2026-12-08T10:00:00Z", 1) for f in ev["fights"][2:])
    assert "nothing is cancelled or refunded on this read" in capsys.readouterr().out
    # bouts an earlier read had confirmed as gone wait too
    saved = card(range(1, 6))
    saved["fights"][4]["missing"] = {"since": "2026-12-07T10:00:00Z", "reads": 1}
    ev, said = read(saved, [1, 2], hours=300, phase=OVER, results=results)
    assert said["cancelled"] == [] and by_key(ev)["fkey5"]["result"] is None


# ── a bout that was waiting for an opponent ─────────────────────────────────

@pytest.mark.parametrize("phase,hours", [(BEFORE, 24), (OVER, 300)])
def test_a_cancelled_bout_with_an_unnamed_opponent_is_kept_off_the_sites_card(phase, hours):
    """"Red Fighter 5 v TBA" leaves the card (the opponent was named: that
    is a new bout). It is cancelled like any bout — picks refunded — and
    marked so the site doesn't show "TBA — cancelled" for the rest of the
    card's life. A bout between two named fighters is shown as cancelled."""
    saved = card(range(1, 11))
    saved["fights"][4]["fighter_b"] = {"name": "TBA"}
    for f in saved["fights"][4:6]:
        f["missing"] = {"since": "2026-12-08T10:00:00Z", "reads": 1}
    shown = [1, 2, 3, 4, 7, 8, 9, 10]
    ev, said = read(saved, shown, hours=hours, phase=phase, results={n: dict(WON) for n in shown} if phase == OVER else None)
    assert sorted(f["key"] for f in said["cancelled"]) == ["fkey5", "fkey6"]
    assert by_key(ev)["fkey5"]["result"] == VOID and by_key(ev)["fkey5"]["relisted"] is True
    assert by_key(ev)["fkey6"]["result"] == VOID and "relisted" not in by_key(ev)["fkey6"]


def test_every_bout_of_a_cancelled_card_with_an_unnamed_fighter_is_kept_off_the_site_too():
    ev = card(range(1, 4), unlisted={"since": "2026-12-08T10:00:00Z", "reads": 2})
    ev["fights"][0]["fighter_a"]["name"] = "Opponent TBA"
    assert off_card.not_listed(ev, T0 + timedelta(hours=48), "UFC", "ESPN's calendar") is True
    assert [f.get("relisted") for f in ev["fights"]] == [True, None, None]


# ── a cancelled bout that comes back ────────────────────────────────────────

def test_a_cancelled_bout_that_is_back_is_a_new_bout_and_the_old_one_stays_cancelled(capsys):
    saved = card(range(1, 6))
    saved["fights"][4]["result"] = dict(VOID)             # cancelled earlier; picks refunded
    ev, said = read(saved, range(1, 6))
    new, old = ev["fights"][4], ev["fights"][5]
    assert fid.vs(new) == fid.vs(old) == "Red Fighter 5 v Blue Fighter 5"
    assert old["key"] == "fkey5" and old["result"] == VOID and old["relisted"] is True
    assert new["result"] is None and "missing" not in new and "relisted" not in new
    assert new["key"] not in ("fkey5", None) and new["key"].startswith("f")
    assert "[back after being cancelled] ONE Test Night: Red Fighter 5 v Blue Fighter 5 was cancelled (key fkey5" in capsys.readouterr().out
    # next run: the page's bout is the new one; nothing new is made, nothing changes
    again, said = read(ev, range(1, 6), hours=24)
    assert [f["key"] for f in again["fights"]] == [f["key"] for f in ev["fights"]]
    assert again["fights"][5]["result"] == VOID and again["fights"][4]["result"] is None
    assert "back after being cancelled" not in capsys.readouterr().out      # said once


def test_a_cancelled_bout_that_is_back_with_its_corners_swapped_is_listed_the_old_way_round():
    """The page now names the two fighters the other way round. The new bout
    is still listed the way the cancelled one was: the database takes "same
    card, same two names, swapped" for one bout listed twice (flipped_twin in
    supabase/setup.sql) and would copy "cancelled" onto the new bout. The
    same way round, they are two bouts — and the new one's key is worked
    out from the names that way round, not from the swapped ones."""
    saved = card(range(1, 6))
    saved["fights"][4]["result"] = dict(VOID)
    fresh = card(range(1, 6))
    for f in fresh["fights"]:
        del f["key"]
    back = fresh["fights"][4]
    back["fighter_a"], back["fighter_b"] = back["fighter_b"], back["fighter_a"]
    back["odds"] = [1.5, 2.6]
    report = fid.merge_card(fresh, copy.deepcopy(saved), ids_follow_spelling=True)
    off_card.keep_on_card(fresh, report["unseen"])
    off_card.after_reading(fresh, report, T0, BEFORE, "ONE", 5, 0, True)
    fid.give_first_keys([fresh], "ONE", fid.keys_in([saved]))
    new, old = fresh["fights"][4], fresh["fights"][5]
    assert old["key"] == "fkey5" and old["result"] == VOID and old["relisted"] is True
    assert (new["fighter_a"]["name"], new["fighter_b"]["name"]) == ("Red Fighter 5", "Blue Fighter 5") == \
           (old["fighter_a"]["name"], old["fighter_b"]["name"])
    assert new["odds"] == [2.6, 1.5] and new["result"] is None            # the odds turned with the corners
    assert new["key"] == fid.fight_key("ONE", "ONE Test Night", "Red Fighter 5", "Blue Fighter 5")
    assert new["key"] != fid.fight_key("ONE", "ONE Test Night", "Blue Fighter 5", "Red Fighter 5")
    # the next read (the page still has them swapped) keeps it that way round
    again = card(range(1, 6))
    for f in again["fights"]:
        del f["key"]
    again["fights"][4]["fighter_a"], again["fights"][4]["fighter_b"] = again["fights"][4]["fighter_b"], again["fights"][4]["fighter_a"]
    report = fid.merge_card(again, copy.deepcopy(fresh), ids_follow_spelling=True)
    off_card.keep_on_card(again, report["unseen"])
    off_card.after_reading(again, report, T0 + timedelta(hours=24), BEFORE, "ONE", 5, 0, True)
    assert [(f["key"], f["fighter_a"]["name"]) for f in again["fights"][4:]] == [(new["key"], "Red Fighter 5"), ("fkey5", "Red Fighter 5")]


def test_cancelled_twice_makes_two_cancelled_bouts_and_a_third_key():
    saved = card(range(1, 6))
    saved["fights"][4]["result"] = dict(VOID)
    ev, _ = read(saved, range(1, 6))                              # back: new bout
    second = ev["fights"][4]["key"]
    ev, _ = read(ev, range(1, 5), hours=24)                       # gone again
    ev, said = read(ev, range(1, 5), hours=48)
    assert [f["key"] for f in said["cancelled"]] == [second]
    ev, _ = read(ev, range(1, 6), hours=72)                       # and back once more
    same = [f for f in ev["fights"] if fid.vs(f) == "Red Fighter 5 v Blue Fighter 5"]
    assert len(same) == 3 and len({f["key"] for f in same}) == 3
    assert [f["result"] for f in same] == [None, VOID, VOID] and [bool(f.get("relisted")) for f in same] == [False, True, True]


# ── helpers other scripts use ───────────────────────────────────────────────

def test_is_off_and_on_the_card():
    ev = card(range(1, 5))
    ev["fights"][1]["missing"] = {"since": None, "reads": 0}
    ev["fights"][2]["result"] = dict(VOID)
    ev["fights"][3]["result"] = dict(WON)
    ev["fights"][3]["missing"] = {"since": "2026-12-08T10:00:00Z", "reads": 2}     # has a result: settled, not "off"
    assert [off_card.is_off(ev, f) for f in ev["fights"]] == [False, True, False, False]
    assert [f["key"] for f in off_card.on_the_card(ev)] == ["fkey1", "fkey4"]
    ev["unlisted"] = {"since": "2026-12-08T10:00:00Z", "reads": 1}
    assert [off_card.is_off(ev, f) for f in ev["fights"]] == [True, True, False, False]
    assert [f["key"] for f in off_card.on_the_card(ev)] == ["fkey4"]


# ── a whole card ────────────────────────────────────────────────────────────

def test_a_card_is_cancelled_after_three_reads_over_two_days_and_not_before(capsys):
    ev = card(range(1, 5))
    ev["fights"][3]["result"] = dict(WON)
    ev["fights"][2]["missing"] = {"since": "2026-12-07T10:00:00Z", "reads": 1}
    assert off_card.not_listed(ev, T0, "ONE", "onefc.com's events page") is False
    assert ev["unlisted"] == {"since": "2026-12-08T10:00:00Z", "reads": 1}
    assert capsys.readouterr().out.count("::warning title=ONE card no longer listed::ONE Test Night (2026-12-19)") == 1
    assert off_card.not_listed(ev, T0 + timedelta(hours=24), "ONE", "onefc.com's events page") is False
    assert "::warning" not in capsys.readouterr().out                                   # said once
    assert all(f["result"] is None for f in ev["fights"][:3])
    assert off_card.not_listed(ev, T0 + timedelta(hours=48), "ONE", "onefc.com's events page") is True
    assert [f["result"] for f in ev["fights"]] == [VOID, VOID, VOID, WON]                # a real result is never touched
    assert "missing" not in ev["fights"][2]
    assert ev["unlisted"] == {"since": "2026-12-08T10:00:00Z", "reads": 3, "cancelled": "2026-12-10T10:00:00Z"}
    assert "::notice title=ONE card cancelled::ONE Test Night (2026-12-19)" in capsys.readouterr().out
    # further runs: nothing more happens
    assert off_card.not_listed(ev, T0 + timedelta(hours=72), "ONE", "onefc.com's events page") is False
    assert ev["unlisted"]["cancelled"] == "2026-12-10T10:00:00Z" and ev["unlisted"]["reads"] == 4


@pytest.mark.parametrize("hours", [(2, 4), (10, 47.9), (47, 47.5)])
def test_three_reads_in_less_than_two_days_do_not_cancel_a_card(hours):
    ev = card(range(1, 5))
    off_card.not_listed(ev, T0, "UFC", "ESPN's calendar")
    for h in hours:
        assert off_card.not_listed(ev, T0 + timedelta(hours=h), "UFC", "ESPN's calendar") is False
    assert ev["unlisted"]["reads"] == 3 and all(f["result"] is None for f in ev["fights"])


def test_two_reads_do_not_cancel_a_card_however_far_apart():
    ev = card(range(1, 5))
    off_card.not_listed(ev, T0, "UFC", "ESPN's calendar")
    assert off_card.not_listed(ev, T0 + timedelta(days=9), "UFC", "ESPN's calendar") is False
    assert all(f["result"] is None for f in ev["fights"])


def test_cancelled_long_ago():
    ev = card([1])
    assert off_card.cancelled_long_ago(ev, T0) is False
    ev["unlisted"] = {"since": "2026-11-20T10:00:00Z", "reads": 3}
    assert off_card.cancelled_long_ago(ev, T0) is False
    ev["unlisted"]["cancelled"] = "2026-11-24T10:00:00Z"
    assert off_card.cancelled_long_ago(ev, T0) is True                 # 14 days to the hour
    assert off_card.cancelled_long_ago(ev, T0 - timedelta(hours=1)) is False
