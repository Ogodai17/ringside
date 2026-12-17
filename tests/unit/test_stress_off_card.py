"""
tests/stress.py (the browser check of the built site, run at the end of every
scheduled run) against data that holds bouts and cards that are off.

Since bouts that disappear are kept in the data files (scraper/off_card.py),
a correct file can hold
  * a cancelled bout that is on the card again as a new bout — the cancelled
    one is kept for the refunds but the site doesn't draw it ("hidden");
  * a bout that is off its card for now, or a whole card that is off the
    schedule or called off: drawn, but nothing on it takes a pick.
The site check used to count "every fight in the data = one fight drawn" and
to take "the first card that hasn't started" as a card one can pick on. With
such data it failed, the run turned red and the owner got an email, although
nothing was wrong with the site.

stress.py itself needs a browser. The JavaScript its checks share is kept in
it as named text; here that text is run as it is, in Node, on the site's own
functions (cut out of templates/index.html) with a small stand-in for the
page that understands exactly the two things the text asks of it.
"""
import ast
import json

import pytest

import guest_side
from saved import ROOT

STRESS = ROOT / "tests" / "stress.py"
VOID = {"winner": "void", "method": "Cancelled", "round": None}
MARK = {"since": "2026-12-13T10:00:00Z", "reads": 1}


def stress_text(name):
    """The value of a module-level `NAME = "..."` in tests/stress.py."""
    for node in ast.parse(STRESS.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise LookupError(f"{name} not found in tests/stress.py — renamed?")


def stress_function(name):
    text = STRESS.read_text(encoding="utf-8")
    start = text.index(f"\ndef {name}(")
    end = text.find("\ndef ", start + 1)
    return text[start:end if end > 0 else len(text)]


_DRIVER = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const els = {};
// What the page shows, read back from the HTML renderFights() wrote: one
// entry per fight card, with whether it is drawn as finished and how many of
// its two winner buttons can be tapped.
function cards(){
  const html = (els['fight-cards'] || {}).innerHTML || '';
  const found = html.split('<div class="fight-card ').slice(1).map(chunk => {
    const card = {
      completed: /fight-completed/.test(chunk.slice(0, chunk.indexOf('"'))),
      id: (chunk.match(/^[^>]*id="([^"]*)"/) || [])[1],
      open: [...chunk.matchAll(/<button class="odd-btn"([^>]*)>/g)].filter(m => !/disabled/.test(m[1])).length,
    };
    card.closest = sel => { if (sel !== '.fight-card') throw new Error('stand-in page: unknown selector ' + sel); return card; };
    return card;
  });
  return input.lose_a_card ? found.slice(1) : found;
}
const document = {
  getElementById: id => (els[id] ??= {innerHTML: ''}),
  querySelectorAll: sel => {
    if (sel !== '.fight-card') throw new Error('stand-in page: unknown selector ' + sel);
    return cards(); },
  querySelector: sel => {
    if (sel !== '.fight-card:not(.fight-completed) .odd-btn:not([disabled])') throw new Error('stand-in page: unknown selector ' + sel);
    return cards().find(c => !c.completed && c.open) || null; },
};
const AFFILIATE_URL = '', DB = null;
let activeEventIdx = 0, events = [];
function fanBadge(){ return ''; } function scorecardHtml(){ return ''; } function takesHtml(){ return ''; }
function loadCommunity(){} function loadTakes(){}
%s
events = input.events.map((ev, i) => mapEvent(ev, i));
const out = {};
for (const [name, text] of Object.entries(input.run)) { out[name] = eval('(' + text + ')')(); out[name + '_tab'] = activeEventIdx; }
process.stdout.write(JSON.stringify(out));
"""
_SITE_FUNCTIONS = ("esc", "hashName", "genOdds", "fightKey", "pickSide", "mapFight", "mapEvent", "fmtDate", "eventLocked",
                   "discClass", "discLabel", "renderEventPicker", "switchEvent", "renderFights")


def on_the_page(events, lose_a_card=False, **run):
    """Run the named texts from stress.py on these data-file events."""
    source = guest_side.TEMPLATE.read_text(encoding="utf-8")
    script = _DRIVER % "\n".join(guest_side.js_function(name, source) for name in _SITE_FUNCTIONS)
    return guest_side.run_node(script, {"events": events, "lose_a_card": lose_a_card,
                                        "run": {name: stress_text(text) for name, text in run.items()}})


def fight(a, b, key, **extra):
    return {"label": "Flyweight Muay Thai", "discipline": "mt", "fighter_a": {"name": a}, "fighter_b": {"name": b},
            "odds": [1.8, 2.0], "result": None, "key": key, **extra}


def event(name, *fights, **extra):
    return {"name": name, "promotion": "ONE", "date": "2099-01-01", "status": "upcoming", "fights": list(fights), **extra}


OFF_SCHEDULE = event("ONE Gone Night", fight("A", "B", "f1"), fight("C", "D", "f2"), fight("C2", "D2", "f2b"), unlisted=dict(MARK))
CALLED_OFF = event("ONE Called Off", fight("A", "B", "f1", result=dict(VOID)), fight("C", "D", "f2", result=dict(VOID)),
                   unlisted={"since": "2026-12-10T10:00:00Z", "reads": 3, "cancelled": "2026-12-13T10:00:00Z"})
# "X v TBA" was cancelled when the opponent was named: the new bout is on the
# card, the old one is kept for the refunds and not drawn
OPPONENT_NAMED = event("ONE Next Night", fight("E", "F", "f3"), fight("X", "Y", "f5"),
                       fight("X", "TBA", "f4", result=dict(VOID), relisted=True))
FINISHED = event("ONE Last Night", fight("G", "H", "f6", result={"winner": "a", "method": "Decision", "round": None}),
                 date="2020-01-01", status="completed")


# ── "Every event tab renders all its fights" ────────────────────────────────

def test_a_hidden_bout_is_not_counted_as_a_fight_the_tab_should_draw():
    got = on_the_page([OFF_SCHEDULE, OPPONENT_NAMED, FINISHED], count="TABS_THAT_DRAW_THE_WRONG_NUMBER_JS")
    assert got["count"] == []


def test_the_count_still_notices_a_tab_that_draws_too_few_fights():
    got = on_the_page([OPPONENT_NAMED, FINISHED], lose_a_card=True, count="TABS_THAT_DRAW_THE_WRONG_NUMBER_JS")
    assert got["count"] == ["ONE Next Night: 1/2", "ONE Last Night: 0/1"]


def test_the_count_is_right_on_the_data_files_in_the_repository():
    events = [ev for name in ("events.json", "ufc_events.json")
              for ev in json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))["events"]]
    assert on_the_page(events, count="TABS_THAT_DRAW_THE_WRONG_NUMBER_JS")["count"] == []


# ── choosing a fight to put a pick on ───────────────────────────────────────

@pytest.mark.parametrize("first", [OFF_SCHEDULE, CALLED_OFF], ids=["off the schedule", "called off"])
def test_the_first_open_fight_is_not_looked_for_on_a_card_that_takes_no_picks(first):
    """The next card to come is off the schedule (or was called off; it
    keeps the status "upcoming" until its day): nothing on it can be picked.
    The fight to pick on is on the card after it."""
    got = on_the_page([first, OPPONENT_NAMED, FINISHED], open="FIRST_OPEN_FIGHT_JS")
    assert got["open"] == {"ev": 1, "id": "f3"} and got["open_tab"] == 1        # and its tab is the one left open


def test_the_first_open_fight_skips_a_bout_that_is_off_its_card_or_cancelled():
    ev = event("ONE Next Night", fight("A", "B", "f1", missing=dict(MARK)), fight("C", "D", "f2", result=dict(VOID)),
               fight("E", "F", "f3"))
    assert on_the_page([FINISHED, ev], open="FIRST_OPEN_FIGHT_JS")["open"] == {"ev": 1, "id": "f3"}


def test_no_open_fight_anywhere_is_answered_with_nothing_not_with_a_crash():
    got = on_the_page([OFF_SCHEDULE, CALLED_OFF, FINISHED], open="FIRST_OPEN_FIGHT_JS", two="TWO_OPEN_FIGHTS_JS")
    assert got["open"] is None and got["two"] is None


def test_two_open_fights_are_two_that_take_picks_on_one_card():
    """For the check that places a guest pick and then a signed-in pick: the
    first card with five bouts is off the schedule, the second has only one
    open bout left, the third has two between bouts that take none."""
    one_left = event("ONE Thin Night", fight("A", "B", "f7"), fight("C", "D", "f8", missing=dict(MARK)))
    third = event("ONE Third Night", fight("I", "J", "f9", result=dict(VOID)), fight("K", "L", "f10"),
                  fight("M", "N", "f11", missing=dict(MARK)), fight("O", "P", "f12"),
                  fight("O", "TBA", "f13", result=dict(VOID), relisted=True))
    got = on_the_page([OFF_SCHEDULE, one_left, third, FINISHED], two="TWO_OPEN_FIGHTS_JS")
    assert got["two"] == ["f10", "f12"] and got["two_tab"] == 2


def test_two_open_fights_are_the_first_two_of_an_ordinary_card():
    assert on_the_page([FINISHED, OPPONENT_NAMED], two="TWO_OPEN_FIGHTS_JS")["two"] == ["f3", "f5"]


# ── the checks really use these texts ───────────────────────────────────────

def test_the_site_checks_use_the_shared_texts_and_not_the_first_card_or_the_first_fight():
    assert "pg.js(TABS_THAT_DRAW_THE_WRONG_NUMBER_JS)" in stress_function("t_load_and_render")
    assert "pg.js(FIRST_OPEN_FIGHT_JS)" in stress_function("first_open_fight")
    for check, text in (("t_share_and_stats", "FIRST_OPEN_FIGHT_JS"), ("t_hot_takes", "FIRST_OPEN_FIGHT_JS"),
                        ("t_accounts", "TWO_OPEN_FIGHTS_JS")):
        body = stress_function(check)
        assert f"p.evaluate({text})" in body, check
        # the old ways of choosing: the first card that hasn't started, its first fight, any button on the page
        assert "findIndex(e=>!eventLocked(e))" not in body and ".fights[0].id" not in body, check
        assert "document.querySelector('.fight-card .odd-btn:not([disabled])')" not in body, check
    assert "events[i].fights.length" not in STRESS.read_text(encoding="utf-8")
    # t_accounts needs two open fights on one card, and says so, so that a card
    # with a single open bout is a skipped check (WARN), not a FAIL
    assert "open_fight(p.evaluate(TWO_OPEN_FIGHTS_JS), need=2)" in stress_function("t_accounts")
