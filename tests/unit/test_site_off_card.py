"""
What the site (templates/index.html) does with a bout that is kept in the
data file but is not on its card right now — "missing", or its whole card
"unlisted" — and with a cancelled bout that was listed again ("relisted").
See scraper/off_card.py for what those marks mean.

The site's own functions are cut out of the template and run in Node as they
are (guest_side.py); no browser.
"""
import guest_side
from guest_side import STAKE, START_BALANCE

VOID = {"winner": "void", "method": "Cancelled", "round": None}


def fight(a, b, **extra):
    return {"label": "Flyweight Muay Thai", "discipline": "mt", "fighter_a": {"name": a}, "fighter_b": {"name": b},
            "odds": [1.8, 2.0], "result": None, **extra}


def event(*fights, **extra):
    return {"name": "ONE Test Night", "promotion": "ONE", "date": "2099-01-01", "status": "upcoming", "fights": list(fights), **extra}


MARK = {"since": "2026-12-13T10:00:00Z", "reads": 1}


def test_which_bouts_the_site_treats_as_off_the_card_and_which_it_hides():
    ev = event(fight("A", "B"),
               fight("C", "D", missing=MARK),
               fight("E", "F", missing={"since": None, "reads": 0}),             # marked on a read that wasn't believed
               fight("G", "H", result=dict(VOID)),                               # cancelled: shown as cancelled
               fight("G", "H", key="fnew"),                                      # ...and open again as a new bout
               fight("I", "J", result=dict(VOID), relisted=True),                # cancelled and listed again: hidden
               fight("K", "L", result={"winner": "a", "method": "Decision", "round": 3}, missing=MARK, relisted=True))
    view = guest_side.site_view([ev])["fights"][0]
    assert [f["off"] for f in view] == [False, True, True, False, False, False, False]
    assert [f["hidden"] for f in view] == [False, False, False, False, False, True, False]


def test_every_open_bout_of_a_card_that_is_off_the_schedule_is_off():
    ev = event(fight("A", "B"), fight("C", "D", result=dict(VOID)), unlisted={"since": "2026-12-13T10:00:00Z", "reads": 2})
    view = guest_side.site_view([ev])["fights"][0]
    assert [f["off"] for f in view] == [True, False]


def test_a_guests_pick_on_a_bout_that_is_off_the_card_waits_and_is_refunded_if_it_is_cancelled():
    off = fight("C", "D", missing=MARK)
    ev = event(fight("A", "B"), off)
    waiting = guest_side.settle(ev, off, guest_side.every_market(off))
    assert set(guest_side.outcomes(waiting).values()) == {"pending"}
    assert waiting["balance"] == START_BALANCE - STAKE * len(waiting["bets"])    # nothing back yet
    off["result"] = dict(VOID)
    del off["missing"]
    refunded = guest_side.settle(ev, off, guest_side.every_market(off))
    assert set(guest_side.outcomes(refunded).values()) == {"void"} and refunded["balance"] == START_BALANCE


def test_a_guests_pick_on_a_cancelled_bout_is_refunded_although_the_site_no_longer_lists_it():
    old = fight("G", "H", result=dict(VOID), relisted=True, key="fold")
    new = fight("G", "H", key="fnew")
    ev = event(new, old)
    settled = guest_side.settle(ev, old, [guest_side.pick("winner", "G")])
    assert guest_side.outcomes(settled) == {("winner", "G"): "void"} and settled["balance"] == START_BALANCE
    # ...and a pick on the new bout is its own, untouched by the old one's refund
    assert guest_side.outcomes(guest_side.settle(ev, new, [guest_side.pick("winner", "G")])) == {("winner", "G"): "pending"}


# ── a whole card that is off the schedule ───────────────────────────────────

_TAB_DRIVER = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const els = {};
const document = { getElementById: id => (els[id] ??= {innerHTML: ''}) };
const AFFILIATE_URL = '', DB = null;
let activeEventIdx = 0, events = [];
function fanBadge(){ return ''; } function scorecardHtml(){ return ''; } function takesHtml(){ return ''; }
function loadCommunity(){} function loadTakes(){}
%s
events = input.events.map((ev, i) => mapEvent(ev, i));
const out = [];
for (let i = 0; i < events.length; i++) {
  switchEvent(i);
  out.push({says: events[i].offSchedule, header: els['eventHeader'].innerHTML});
}
process.stdout.write(JSON.stringify({events: out, tabs: els['eventPicker'].innerHTML.split('<div class="event-tab').slice(1)}));
"""


def test_the_event_tab_and_the_card_header_say_when_a_card_is_off_the_schedule_or_cancelled():
    """Otherwise a visitor sees a card full of greyed-out bouts and nothing
    that says why."""
    listed = event(fight("A", "B"))
    off = event(fight("C", "D"), name="ONE Gone Night", unlisted={"since": "2026-12-13T10:00:00Z", "reads": 2})
    called_off = event(fight("E", "F", result=dict(VOID)), name="ONE Called Off",
                       unlisted={"since": "2026-12-10T10:00:00Z", "reads": 3, "cancelled": "2026-12-13T10:00:00Z"})
    source = guest_side.TEMPLATE.read_text(encoding="utf-8")
    names = ("esc", "hashName", "genOdds", "fightKey", "pickSide", "mapFight", "mapEvent", "fmtDate", "eventLocked",
             "discClass", "discLabel", "renderEventPicker", "switchEvent", "renderFights")
    got = guest_side.run_node(_TAB_DRIVER % "\n".join(guest_side.js_function(name, source) for name in names),
                              {"events": [listed, off, called_off]})
    assert [e["says"] for e in got["events"]] == ["", "off the schedule for now", "cancelled"]
    tabs, headers = got["tabs"], [e["header"] for e in got["events"]]
    assert len(tabs) == 3
    for where in (tabs, headers):
        assert "off the schedule" not in where[0] and "cancelled" not in where[0]
        assert " · off the schedule for now" in where[1]
        assert " · cancelled" in where[2] and "off the schedule" not in where[2]


# ── placing a pick ──────────────────────────────────────────────────────────

_PLACE_DRIVER = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let user = null, balance = 5000, bets = [], events = [], selectedPick = null, said = [], slipOpened = 0;
function save(){} function updateBal(){} function checkUBI(){} function renderFights(){}
function closeBetSlip(){ selectedPick = null; }
function openBetSlip(){ slipOpened++; }
function showToast(m){ said.push(m); }
function readStake(){ return 100; }
%s
events = input.events.map(ev => ({fights: ev.fights.map(f => mapFight(f, ev))}));
const out = {};
for (const id of input.ids) {
  // 1. tapping the fighter's button
  selectedPick = null; slipOpened = 0;
  selectWinner(id, 'A');
  const tapped = slipOpened;
  selectedPick = null; selectMarket(id, 'method', 'Decision', 1.9);
  const tappedMarket = slipOpened - tapped;
  // 2. a slip that was already open when the page's data changed under it
  const f = findFight(id); const before = bets.length; said = [];
  selectedPick = {fightId: id, type: 'winner', pick: f.a.name, side: 'a', odds: f.oddsA, label: 'x'};
  placeBet();
  out[id] = {tapped, tappedMarket, placed: bets.length - before, said};
}
process.stdout.write(JSON.stringify({out, balance}));
"""


def place(ev, ids):
    source = guest_side.TEMPLATE.read_text(encoding="utf-8")
    names = ("payoutFor", "esc", "unesc", "hashName", "genOdds", "fightKey", "pickSide", "mapFight", "findFight", "eventLocked",
             "selectWinner", "selectMarket", "placeBet")
    script = _PLACE_DRIVER % "\n".join(guest_side.js_function(name, source) for name in names)
    return guest_side.run_node(script, {"events": [ev], "ids": ids})


def test_a_visitor_cannot_put_a_pick_on_a_bout_that_is_off_the_card():
    """Not by tapping (the buttons do nothing), and not through a pick slip
    that was open before the bout went off the card. A bout that is on the
    card takes the pick as always."""
    ev = event(fight("A", "B", key="fon"), fight("C", "D", key="foff", missing=MARK), fight("E", "F", key="fvoid", result=dict(VOID)))
    got = place(ev, ["fon", "foff", "fvoid"])
    assert got["out"]["fon"] == {"tapped": 1, "tappedMarket": 1, "placed": 1, "said": ["Placed 100 Chang on A"]}
    assert got["out"]["foff"] == {"tapped": 0, "tappedMarket": 0, "placed": 0, "said": ["This bout is off the card for now"]}
    assert got["out"]["fvoid"]["placed"] == 0 and got["out"]["fvoid"]["said"] == ["Betting is closed for this fight"]
    assert got["balance"] == 4900


def test_the_page_draws_off_the_card_bouts_closed_and_leaves_hidden_ones_out():
    """The drawing itself needs a browser; this pins the three places in it
    that decide: the list skips hidden bouts, an off-the-card bout gets its
    own badge, and its buttons are disabled like a finished bout's."""
    source = guest_side.js_function("renderFights", guest_side.TEMPLATE.read_text(encoding="utf-8"))
    assert "ev.fights.filter(f=>!f.hidden).map(f=>{" in source
    assert "const off = f.off && !done, closed = done || off;" in source
    assert "Off the card for now — no new picks" in source
    assert source.count("${closed?'disabled':''}") == 2 and "${done?'disabled':''}" not in source
    assert "Bout cancelled — picks refunded" in source
