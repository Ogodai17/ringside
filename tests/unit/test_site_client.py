"""
What players see and can break on the site's own page (templates/index.html),
run in Node on the page's own functions (cut out by name, as guest_side.py
does), plus the pages scraper/generate_previews.py and build_pages.py write.

  * Text from outside — fighter and event names, venues, results and fight
    keys from the data files; usernames, league names and hot takes typed by
    other players — is only ever shown as text. A name like O'Malley, or one
    holding <img onerror=…>, neither breaks a button nor runs as code.
    Buttons built from data carry what they do in data-* attributes, read by
    one listener (ACTIONS in the page), never in onclick="…" code.
  * A signed-in player's picks are all read, newest first (not only the
    first 500, which left a busy player's open picks off the page).
  * A slow answer for the player who just signed out is not drawn for the
    next one; a placed pick is reported placed even when re-reading fails.
  * The daily top-up banner counts days the way the server does.
  * No hot take on a bout that is off its card.
  * tests/stress.py reports "no fight takes picks right now" as a warning,
    but as a failure when the data files hold fights that should take picks.
"""
import ast
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import build_pages
import generate_previews as gp
import guest_side
from saved import ROOT

SOURCE = guest_side.TEMPLATE.read_text(encoding="utf-8")

# Things that would run if any of them reached the page as HTML
EVIL = "<img src=x onerror=\"globalThis.__pwned=1\">"
EVIL_KEY = "f1'\"><img src=x onerror=globalThis.__pwned=1>"
NAME_A = "Sean O'Malley " + EVIL
NAME_B = "محمد \"The Hammer\" </div><script>globalThis.__pwned=2</script>"


def js(*names):
    """The page's functions by name; an `async function` is cut out the same way."""
    out = []
    for n in names:
        if f"\nasync function {n}(" in SOURCE:
            out.append("async " + guest_side.js_function(n, SOURCE.replace(f"\nasync function {n}(", f"\nfunction {n}(")))
        else:
            out.append(guest_side.js_function(n, SOURCE))
    return "\n".join(out)


def actions_block():
    start = SOURCE.index("const ACTIONS = {")
    return SOURCE[start:SOURCE.index("\n};", start) + 3]


class Tags(HTMLParser):
    """Every tag and attribute in a piece of HTML, as a browser would read it."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


SAFE_TAGS = {"div", "span", "button", "a", "svg", "path", "h2", "h4", "br", "strong", "b", "p", "textarea"}


def assert_only_text(html, keys=()):
    """Nothing in `html` is a tag or handler that came from the data: only
    the page's own tags, only its own constant onclick="…" texts, and every
    data-fight/id is one of the given keys, read back exactly."""
    tags = Tags(html).tags
    assert tags, "nothing drawn"
    for tag, attrs in tags:
        assert tag in SAFE_TAGS, (tag, attrs)
        for name, value in attrs.items():
            if name.startswith("on"):
                assert f'{name}="{value}"' in SOURCE or f"{name}=\"{value}\"" in SOURCE.replace("\\'", "'"), \
                    f"{tag} {name}={value!r} is not one of the page's own handlers"
            assert "__pwned" not in name
        if "data-fight" in attrs:
            assert attrs["data-fight"] in keys, attrs
    assert "__pwned" not in "".join(t for t, _ in tags)


# ── the fight list ──────────────────────────────────────────────────────────

_RENDER = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const els = {};
const document = { getElementById: id => (els[id] ??= {innerHTML: ''}), activeElement: null,
                   querySelector: () => null };
const AFFILIATE_URL = 'https://example.com/?a="b"', DB = {url: 'x', key: 'y'}, SCORE_API = DB;
let activeEventIdx = 0, events = [], user = input.user, sb = null;
const takesCache = input.takes, takesOpen = new Set(input.open), takeSide = {}, openCards = new Set(input.open),
      cards = {}, community = {}, FAN_MIN = 10;
const ROUND_PICKS = [['a108','10-8'],['a109','10-9'],['even','10-10'],['b109','10-9'],['b108','10-8']];
const VERDICT_PICKS = [['a3','Dominant'],['a2','Clear'],['a1','Close'],['b1','Close'],['b2','Clear'],['b3','Dominant']];
const isWholeFight = ev => ev.promotion==='ONE';
function loadCommunity(){} function loadTakes(){}
%s
events = input.events.map((ev, i) => mapEvent(ev, i));
const out = [];
for (let i = 0; i < events.length; i++) {
  switchEvent(i);
  out.push(els['eventPicker'].innerHTML + els['eventHeader'].innerHTML + els['fight-cards'].innerHTML);
}
process.stdout.write(JSON.stringify({html: out, ids: events.map(e => e.fights.map(f => f.id))}));
"""
_RENDER_FUNCTIONS = ("esc", "unesc", "hashName", "genOdds", "fightKey", "pickSide", "mapFight", "mapEvent", "fmtDate",
                     "eventLocked", "discClass", "discLabel", "renderEventPicker", "switchEvent", "renderFights",
                     "fanShare", "robbery", "fanBadge", "roundsToScore", "lastName", "myTotals", "pickBtn",
                     "communityRound", "scorecardHtml", "takesHtml")


def hostile_events():
    upcoming = {"name": "ONE " + EVIL + " O'Night", "subtitle": "\u200f" + "علي ضد محمد", "date": "2099-01-01",
                "venue": EVIL, "status": "upcoming", "promotion": "ONE", "fights": [
                    {"key": EVIL_KEY, "label": "Main </div>" + EVIL, "discipline": "mma", "odds": [1.5, 2.5],
                     "fighter_a": {"name": NAME_A, "record": EVIL, "flag": EVIL},
                     "fighter_b": {"name": NAME_B, "record": "1-0", "flag": ""}, "result": None},
                    {"key": "fok", "label": "Flyweight", "discipline": "mt", "odds": [1.5, 2.5],
                     "fighter_a": {"name": "A" * 300}, "fighter_b": {"name": "B"}, "result": None}]}
    done = {"name": "UFC " + EVIL, "date": "2020-01-01", "status": "completed", "promotion": "UFC" + EVIL,
            "venue": "x", "fights": [
                {"key": "fk2'x", "label": "Bout", "discipline": "mma", "odds": [1.5, 2.5],
                 "fighter_a": {"name": NAME_A}, "fighter_b": {"name": NAME_B},
                 "result": {"winner": "a", "method": EVIL, "round": "2" + EVIL}}]}
    return [upcoming, done]


def render(user=None, takes=None, open_all=True):
    events = hostile_events()
    keys = [f["key"] for ev in events for f in ev["fights"]]
    return guest_side.run_node(_RENDER % js(*_RENDER_FUNCTIONS), {
        "events": events, "user": user, "takes": takes or {}, "open": keys if open_all else []}), keys


def test_names_results_and_keys_from_the_data_files_are_only_text():
    got, keys = render()
    assert [i for ids in got["ids"] for i in ids] == keys          # the saved keys, unchanged
    for html in got["html"]:
        assert_only_text(html, keys)
    # and the names are there, as text
    page = "".join(got["html"])
    assert "Sean O&#39;Malley" in page or "Sean O'Malley" in page
    assert "&lt;img src=x" in page and "&lt;script&gt;" in page


def test_hot_takes_and_usernames_typed_by_other_players_are_only_text():
    takes = {EVIL_KEY: [{"id": 7, "fight_key": EVIL_KEY, "username": EVIL, "side": "a", "body": EVIL + "'\"",
                         "status": "open\" onmouseover=\"globalThis.__pwned=3", "votes": 2, "voted": False, "mine": False},
                        {"id": "8);globalThis.__pwned=4;(", "fight_key": EVIL_KEY, "username": "Me", "side": "b",
                         "body": "</textarea>" + EVIL, "status": "open", "votes": 0, "voted": False, "mine": True}]}
    got, keys = render(user={"id": "u1"}, takes=takes)
    for html in got["html"]:
        assert_only_text(html, keys)
    first = got["html"][0]
    assert first.count("&lt;img src=x") >= 3                       # username, take, own take in the edit box
    assert 'data-take="8"' not in first and 'data-take="NaN"' in first   # a take id is only ever a number


def test_every_button_drawn_from_data_runs_through_the_one_listener():
    """No onclick="…" in the page is built from data (a ${…} inside it), and
    every data-act the page draws has its entry in ACTIONS."""
    for handler in re.findall(r'on[a-z]+="([^"]*)"', SOURCE):
        assert "${" not in handler, handler
    for handler in re.findall(r"on[a-z]+=\\?'([^']*)'", SOURCE):
        assert "${" not in handler, handler
    drawn = set(re.findall(r'data-act="([A-Za-z]+)"', SOURCE))
    known = set(re.findall(r"^\s+([A-Za-z]+): d=>", actions_block(), re.M))
    assert drawn and drawn <= known, drawn - known


_LISTENER = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const listeners = {};
const document = { addEventListener: (t, f) => (listeners[t] = listeners[t] || []).push(f),
                   getElementById: () => ({ addEventListener(){} }) };
let activeLeague = null, leaguePeriod = 'week';
const calls = [];
for (const name of ['switchEvent','toggleFight','selectWinner','selectMarket','toggleCard','scorePick','toggleTakes',
                    'pickTakeSide','postTake','voteTake','deleteTake','reportTake','renderLeagues','shareInvite','leaveLeague'])
  globalThis[name] = (...a) => calls.push([name, ...a]);
function loadEvents(){ return { then(){} }; }
%s
// a click on an element inside a fight row that has its own data-act: only the innermost runs
function el(dataset, parent, tag) { return { dataset, tagName: tag || 'BUTTON', disabled: false,
  closest(sel){ let x = this; while (x && !(x.dataset && x.dataset.act)) x = x.parent; return x || null; }, parent }; }
for (const [ds, inRow] of input.clicks) {
  const row = el({act: 'fight', fight: 'frow'}, null, 'DIV');
  const target = el(ds, inRow ? row : null);
  for (const f of listeners.click) f({ target });
}
process.stdout.write(JSON.stringify({calls, activeLeague, leaguePeriod}));
"""


def test_the_listener_hands_each_button_its_own_data_back():
    """What a button says in data-* is what the function gets: a key with a
    quote in it, "Doesn't go the distance", the odds as a number."""
    start = SOURCE.index("const ACTIONS = {")
    end = SOURCE.index("loadEvents().then", start)
    clicks = [
        ({"act": "win", "fight": EVIL_KEY, "side": "B"}, True),
        ({"act": "market", "fight": "fk2'x", "market": "distance", "pick": "Doesn't go the distance", "odds": "1.9"}, True),
        ({"act": "score", "fight": "f9", "round": "0", "val": "a2"}, False),
        ({"act": "vote", "take": "12", "up": "1"}, False),
        ({"act": "vote", "take": "12", "up": ""}, False),
        ({"act": "league", "league": "L'1"}, False),
        ({"act": "period", "period": "all"}, False),
        ({"act": "nothing-we-know"}, True),
    ]
    got = guest_side.run_node(_LISTENER % SOURCE[start:end], {"clicks": clicks})
    assert got["calls"] == [
        ["selectWinner", EVIL_KEY, "B"],
        ["selectMarket", "fk2'x", "distance", "Doesn't go the distance", 1.9],
        ["scorePick", "f9", 0, "a2"],
        ["voteTake", 12, True], ["voteTake", 12, False],
        ["renderLeagues"], ["renderLeagues"],
    ]                                  # and an act the page doesn't know does nothing
    assert got["activeLeague"] == "L'1" and got["leaguePeriod"] == "all"


# ── leagues ─────────────────────────────────────────────────────────────────

_LEAGUES = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const els = {};
const document = { getElementById: id => (els[id] ??= {innerHTML: ''}) };
const localStorage = { getItem(){ return null; } };
let user = {id: 'u1'}, profile = {username: 'Me'}, myLeagues = [], activeLeague = null, leaguePeriod = 'week';
async function rpc(name){ return name === 'my_leagues' ? input.leagues : input.table; }
%s
(async () => { await renderLeagues(); await new Promise(r => setTimeout(r, 0));
  process.stdout.write(JSON.stringify({panel: els['leagues-panel'].innerHTML, table: els['lg-table'].innerHTML})); })();
"""


def test_league_names_typed_by_players_are_only_text():
    leagues = [{"league_id": "L1'\"x", "name": EVIL + "'", "code": "ABC234", "members": 2},
               {"league_id": "L2", "name": "</button>" + EVIL, "code": "\"><b>", "members": 1}]
    table = [{"username": EVIL, "profit": 10, "won": 1, "settled": 2}]
    got = guest_side.run_node(_LEAGUES % js("esc", "renderLeagues", "loadLeagueTable"),
                              {"leagues": leagues, "table": table})
    for part in (got["panel"], got["table"]):
        for tag, attrs in Tags(part).tags:
            assert tag in SAFE_TAGS | {"input"}, tag
            assert not any(k.startswith("on") and "${" in v for k, v in attrs.items())
    tags = Tags(got["panel"]).tags
    assert [a["data-league"] for t, a in tags if a.get("data-act") == "league"] == ["L1'\"x", "L2"]
    assert [a["data-code"] for t, a in tags if a.get("data-act") == "invite"] == ["ABC234"]
    assert "&lt;img" in got["panel"] and "&lt;img" in got["table"]


# ── a signed-in player's picks ──────────────────────────────────────────────

_ACCOUNT = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let user = {id: 'u1'}, profile = null, balance = 0, lastUBIClaim = null, bets = [], events = [];
const asked = [];
const rows = input.rows;   // what the database holds, oldest first
const sb = { from(){ const q = { order(c, o){ asked.push(['order', c, o.ascending]); return q; },
  select(){ return q; },
  range(a, b){ asked.push(['range', a, b]); if (input.switchTo !== undefined) user = input.switchTo;
    if (input.insertAfterPage !== undefined && a === (input.insertAfterPage + 1) * 500)   // placed from another device
      rows.push({...rows[rows.length - 1], id: rows.length + 1, created_at: '2099-01-01T00:00:00Z'});
    return Promise.resolve({data: rows.slice().reverse().slice(a, b + 1), error: null}); } }; return q; } };
async function rpc(){ return [{username: 'Me', balance: 1234, last_topup: '2026-12-16'}]; }
%s
refreshAccount().then(() => process.stdout.write(JSON.stringify({n: bets.length, first: bets[0] && bets[0].time,
  last: bets.length && bets[bets.length - 1].time, open: bets.filter(b => b.result === 'pending').length,
  balance, lastUBIClaim, asked})));
"""


def picks(n, open_last=3):
    return [{"id": i + 1, "fight_key": "f1", "market": "method", "selection": "Decision", "odds": 1.9, "stake": 5,
             "status": "pending" if i >= n - open_last else "lost", "payout": 0,
             "created_at": f"2026-01-01T00:00:00Z" if False else f"2026-{1 + i // 10000:02d}-01T00:{(i // 60) % 60:02d}:{i % 60:02d}Z"}
            for i in range(n)]


def account(rows, **extra):
    page_size = re.search(r"^const PICK_PAGE=.*$", SOURCE, re.M).group(0)   # the page's own numbers
    return guest_side.run_node(_ACCOUNT % (page_size + "\n" + js("payoutFor", "findFight", "serverBetToLocal", "refreshAccount")),
                               {"rows": rows, **extra})


def test_a_player_with_more_than_500_picks_sees_all_of_them_and_the_open_ones():
    got = account(picks(1203))
    assert got["n"] == 1203 and got["open"] == 3
    assert got["first"] < got["last"]                               # oldest first, as the page always had them
    assert [a for a in got["asked"] if a[0] == "range"] == [["range", 0, 499], ["range", 500, 999], ["range", 1000, 1499]]
    assert ["order", "created_at", False] in got["asked"]           # newest first: the open ones come in the first page
    assert got["balance"] == 1234


def test_a_pick_placed_elsewhere_while_the_picks_are_read_is_not_counted_twice():
    got = account(picks(1200, open_last=0), insertAfterPage=0)
    assert got["n"] == 1200                     # the new one comes on the next refresh; none twice


def test_a_small_account_is_read_in_one_go():
    got = account(picks(7))
    assert got["n"] == 7 and [a for a in got["asked"] if a[0] == "range"] == [["range", 0, 499]]


def test_picks_that_arrive_after_the_player_signed_out_are_not_drawn():
    got = account(picks(5), switchTo=None)
    assert got["n"] == 0 and got["balance"] == 0 and got["lastUBIClaim"] is None


# ── signing out, or switching player, while the account loads ───────────────

_SESSION = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let user = null, profile = null, balance = 5000, lastUBIClaim = null, guestStash = null, pwPendingName = null;
let bets = input.bets || [{fightId: 'f1', type: 'method', pick: 'Decision', odds: 1.9, stake: 100, result: 'pending', resolved: false}];
let events = [{fights: [{id: 'f1', a: {name: 'A'}, b: {name: 'B'}}, {id: 'f2', a: {name: 'C'}, b: {name: 'D'}}]}];
const opened = [], said = [], placed = [], renamed = [], store = {};
const localStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; } };
const takesLoaded = {}, takesCache = {}, takeSide = {};
const document = { getElementById: () => ({style: {display: 'none'}}) };
const accounts = input.accounts || {A: {username: null, balance: 777}, B: {username: 'Bob_22', balance: 50}};
const wait = ms => new Promise(r => setTimeout(r, ms));
let asWho = null;     // the account the database answers for: whoever's token the client holds now
async function rpc(name, args){
  const who = asWho;
  if (name === 'my_account') { await wait(input.slow); return [{...accounts[who], last_topup: null}]; }
  if (name === 'set_username') { renamed.push([who, args.p_name]); return null; }
  if (name === 'place_pick') { if (!who) throw new Error('not signed in');   // sent with the token of the moment
    await wait(input.slowPlace || 0); placed.push([who, args.p_fight]); return [{balance: 0}]; }
  return null;
}
const sb = { from(){ const q = { order(){ return q; }, select(){ return q; },
  range(){ return Promise.resolve({data: [], error: null}); } }; return q; } };
function openModal(id){ opened.push(id); } function closeModal(){}
function showToast(m){ said.push(m); } function renderAuth(){} function updateBal(){} function checkUBI(){} function renderFights(){}
function renderLeagues(){} function renderMyBets(){} function renderStats(){}
function eventLocked(){ return false; }
function loadState(){ const s = JSON.parse(store['ringside_state'] || 'null'); if (s) { balance = s.balance; bets = s.bets; } }
const isPasswordUser = () => false;
let carrying = null;
%s
const signIn = name => { asWho = name; return onSession({user: {id: name, email: name + '@x'}}); };
const signOut = () => { asWho = null; return onSession(null); };
(async () => {
  const runs = [];
  for (const [when, step] of input.steps) { await wait(when); runs.push(step[0] === 'in' ? signIn(step[1]) : signOut()); }
  await Promise.all(runs); await wait(input.slow + 50);
  process.stdout.write(JSON.stringify({opened, said, placed, renamed, user: user && user.id, username: profile && profile.username,
    balance, bets: bets.length, saved: JSON.parse(store['ringside_state'] || 'null')}));
})();
"""


def session(steps, slow=80, **extra):
    return guest_side.run_node(_SESSION % js("payoutFor", "findFight", "pickSide", "toServerPick", "serverBetToLocal",
                                             "refreshAccount", "carryOverGuestPicks", "moveGuestPicks",
                                             "joinPendingLeague", "onSession")
                               + "\n" + re.search(r"^const PICK_PAGE=.*$", SOURCE, re.M).group(0),
                               {"steps": steps, "slow": slow, **extra})


def test_a_player_who_signs_out_while_the_account_loads_gets_no_fight_name_sheet():
    got = session([[0, ["in", "A"]], [20, ["out"]]])
    assert got["opened"] == [] and got["user"] is None and got["username"] is None
    assert got["balance"] == 5000 and got["bets"] == 1                 # the guest's own money and pick, not A's
    assert got["said"] == [] and got["placed"] == []


def test_switching_to_a_named_player_while_the_first_loads_keeps_his_name():
    got = session([[0, ["in", "A"]], [10, ["out"]], [10, ["in", "B"]]])
    assert got["opened"] == [] and got["renamed"] == []                # Bob_22 is not asked to pick a name again
    assert got["user"] == "B" and got["username"] == "Bob_22" and got["balance"] == 50


def test_a_new_player_with_no_name_is_still_asked_for_one():
    got = session([[0, ["in", "A"]]])
    assert got["opened"] == ["usernameModal"] and got["user"] == "A"


def test_signing_out_while_guest_picks_move_keeps_each_pick_in_one_place():
    """A's account took the guest's open pick; the guest, back on the page,
    gets the stake back instead of keeping the same pick a second time."""
    got = session([[0, ["in", "A"]], [110, ["out"]]], slow=20, slowPlace=150)
    assert got["placed"] == [["A", "f1"]] and got["user"] is None
    assert got["bets"] == 0 and got["balance"] == 5100
    assert got["saved"]["balance"] == 5100 and got["saved"]["bets"] == []


def _two_guest_picks():
    return [{"fightId": "f1", "type": "method", "pick": "Decision", "odds": 1.9, "stake": 100, "result": "pending", "resolved": False},
            {"fightId": "f2", "type": "method", "pick": "KO/TKO", "odds": 2.5, "stake": 100, "result": "pending", "resolved": False}]


def test_signing_out_and_back_in_while_a_pick_moves_moves_it_once():
    """The second sign-in waits for the first move to finish: the pick lands
    on the account once and its stake comes back to the guest once."""
    got = session([[0, ["in", "A"]], [60, ["out"]], [0, ["in", "A"]]], slow=20, slowPlace=150)
    assert got["placed"] == [["A", "f1"]] and got["user"] == "A"
    assert got["saved"]["balance"] == 5100 and got["saved"]["bets"] == []


def test_switching_player_while_picks_move_gives_each_pick_to_one_account():
    """A pick already on its way stays with A; the picks still waiting move
    to B through B's own move, which tells B about them."""
    accounts = {"A": {"username": "Al_1", "balance": 777}, "B": {"username": "Bob_22", "balance": 500}}
    got = session([[0, ["in", "A"]], [60, ["out"]], [0, ["in", "B"]]], slow=20, slowPlace=150,
                  bets=_two_guest_picks(), accounts=accounts)
    assert got["placed"] == [["A", "f1"], ["B", "f2"]] and got["user"] == "B"
    assert got["saved"]["balance"] == 5200 and got["saved"]["bets"] == []        # 200 staked, 200 back
    assert got["said"] == ["Moved 1 open pick to your account"]


# ── placing a pick when signed in ───────────────────────────────────────────

_PLACE = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let user = {id: 'u1'}, balance = 1000, bets = [], events = [], placing = false, said = [], closed = 0, refreshed = 0;
let selectedPick = {fightId: 'f1', type: 'method', pick: 'Decision', odds: 1.9, label: 'A &amp; B'};
const btn = {disabled: false};
const document = { getElementById: () => btn };
function closeBetSlip(){ closed++; selectedPick = null; } function updateBal(){} function checkUBI(){} function updatePayout(){}
function showToast(m){ said.push(m); }
function findFight(){ return {a: {name: 'A'}, b: {name: 'B'}}; }
async function rpc(name){ if (input.fail === 'place') throw new Error('Betting is closed for this fight');
  return [{pick_id: 1, balance: 900, odds: 1.9}]; }
async function refreshAccount(){ refreshed++; if (input.fail === 'refresh') throw new Error('network'); }
%s
(async () => { const first = placeBetServer(100); const second = placeBetServer(100); await first; await second;
  process.stdout.write(JSON.stringify({said, closed, refreshed, balance, placing})); })();
"""


@pytest.mark.parametrize("fail,said,balance,closed", [
    (None, ["Placed 100 Chang on Decision"], 900, 1),
    ("refresh", ["Placed 100 Chang on Decision — reload to see it in My Picks"], 900, 1),
    ("place", ["Betting is closed for this fight"], 1000, 0),
])
def test_a_placed_pick_is_reported_placed_and_a_double_tap_places_one(fail, said, balance, closed):
    got = guest_side.run_node(_PLACE % js("unesc", "pickSide", "toServerPick", "placeBetServer"), {"fail": fail})
    assert got["said"] == said and got["balance"] == balance and got["closed"] == closed and got["placing"] is False


# ── the daily top-up banner ─────────────────────────────────────────────────

_UBI = r"""
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const RealDate = Date;
globalThis.Date = class extends RealDate { constructor(...a){ super(...(a.length ? a : [input.now])); } static now(){ return new RealDate(input.now).getTime(); } };
const banner = {style: {}};
const document = { getElementById: () => banner };
let user = input.user, balance = 100, lastUBIClaim = input.last;
%s
checkUBI(); process.stdout.write(JSON.stringify(banner.style.display));
"""


@pytest.mark.parametrize("now,last,shown", [
    # the server's day is the UTC day: claimed "today" in UTC is claimed,
    # whatever the clock on the player's device says
    ("2026-12-16T23:30:00Z", "2026-12-16", "none"),
    ("2026-12-17T00:30:00Z", "2026-12-16", "block"),
    ("2026-12-17T00:30:00Z", None, "block"),
])
def test_the_top_up_banner_of_a_signed_in_player_follows_the_servers_day(now, last, shown):
    got = guest_side.run_node(_UBI % js("checkUBI"), {"now": now, "last": last, "user": {"id": "u1"}})
    assert got == shown


def test_a_guest_top_up_still_counts_days_on_the_device_as_before():
    import subprocess
    script = _UBI % js("checkUBI")
    tz_env = {"TZ": "America/Los_Angeles", "PATH": __import__("os").environ.get("PATH", "")}
    # 8pm in Los Angeles on the 16th is the 17th in UTC; a guest who claimed
    # on the 16th (device day) is not offered another one yet
    done = subprocess.run([guest_side.node(), "-e", script], capture_output=True, text=True, env=tz_env,
                          input=json.dumps({"now": "2026-12-17T04:00:00Z", "last": "Wed Dec 16 2026", "user": None}))
    assert json.loads(done.stdout) == "none", done.stderr


# ── hot takes on a bout that is off its card ────────────────────────────────

def test_no_new_hot_take_on_a_bout_that_is_off_its_card():
    events = [{"name": "ONE Next", "date": "2099-01-01", "status": "upcoming", "promotion": "ONE", "fights": [
        {"key": "foff", "label": "x", "fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": None,
         "missing": {"since": "2026-12-13T10:00:00Z", "reads": 1}},
        {"key": "fon", "label": "x", "fighter_a": {"name": "C"}, "fighter_b": {"name": "D"}, "result": None}]}]
    got = guest_side.run_node(_RENDER % js(*_RENDER_FUNCTIONS), {"events": events, "user": {"id": "u1"}, "takes": {},
                                                                 "open": ["foff", "fon"]})
    html = got["html"][0]
    off, on = html.split('id="tk-fon"')
    assert "Off the card for now — no new takes." in off and 'data-act="postTake"' not in off.split('id="tk-foff"')[1]
    assert 'data-act="postTake" data-fight="fon"' in on
    assert "const f=findFight(id); if(f && f.off){ showToast('This bout is off the card for now'); return; }" in \
        js("postTake")


# ── guests' saved picks ─────────────────────────────────────────────────────

def test_guest_picks_saved_by_the_page_still_settle():
    """The page saves a winner pick with the name as it showed it (escaped
    once: "&" as "&amp;", an apostrophe as it is). esc() is unchanged, so
    those saved picks still find their fighter."""
    a, b = "Sean O'Malley & Co", "Petr <Yan>"
    ev = {"name": "UFC 999", "promotion": "UFC", "date": "2020-01-01", "status": "completed", "fights": [
        {"key": "fsaved", "label": "x", "fighter_a": {"name": a}, "fighter_b": {"name": b},
         "result": {"winner": "a", "method": "Decision", "round": None}}]}
    old_pick = {"type": "winner", "pick": "Sean O'Malley &amp; Co", "odds": 2.0}      # as saved, with no "side"
    settled = guest_side.settle(ev, ev["fights"][0], [old_pick, {"type": "winner", "pick": "Petr &lt;Yan&gt;", "odds": 2.0}])
    assert [x["result"] for x in settled["bets"]] == ["won", "lost"]
    assert guest_side.js_function("esc", SOURCE) == (
        "function esc(v){ return String(v??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;'); }")


# ── the pages written by the scrapers' page builders ───────────────────────

def test_preview_pages_and_the_homepage_list_show_hostile_names_only_as_text(tmp_path, monkeypatch):
    ev = {"name": "ONE " + EVIL, "subtitle": "x\"y", "date": "2099-01-01", "venue": EVIL, "status": "upcoming<b>",
          "promotion": "ONE", "fights": [
              {"label": EVIL, "discipline": "mt", "odds": [1.8, 2.0], "result": None, "main_event": True,
               "fighter_a": {"name": NAME_A, "record": EVIL, "country": EVIL, "flag": EVIL},
               "fighter_b": {"name": NAME_B, "record": "1-0"}}]}
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "events.json").write_text(json.dumps({"events": [ev]}), encoding="utf-8")
    (tmp_path / "data" / "ufc_events.json").write_text(json.dumps({"events": []}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["generate_previews.py", "--data", str(tmp_path / "data" / "events.json"),
                                     str(tmp_path / "data" / "ufc_events.json"), "--out", str(tmp_path / "previews")])
    gp.main()
    monkeypatch.setattr(build_pages, "ROOT", tmp_path)
    pages = {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / "previews").rglob("*.html")}
    pages["homepage list"] = build_pages.static_fights_html()
    assert len(pages) >= 4
    for name, html in pages.items():
        for tag, attrs in Tags(html).tags:
            assert tag != "img" and not any(k.startswith("on") for k in attrs), (name, tag, attrs)
        for script in re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S):
            assert "__pwned" not in script or "\\u003c" in script, (name, script[:200])
        for ld in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, flags=re.S):
            assert "<" not in ld and json.loads(ld)                   # data, and no way out of the script tag


def old_slugify(text):
    """The page-name rule as it was before names in other scripts got a code
    (generate_previews.slugify up to claude/paf-4-vanished-bouts), kept here
    to prove that no address already out there changes."""
    import unicodedata
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    s = s.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    return re.sub(r"-+", "-", s).strip("-")


@pytest.mark.parametrize("title", ["ONE ルンピニー", "محمد ضد علي", "???", "ONE Lumpinee ルンピニー・スタジアム大会"])
def test_a_card_named_without_plain_letters_gets_its_own_page_name(title):
    slug = gp.slugify(title)
    assert slug and slug != ".html" and re.fullmatch(r"[a-z0-9-]+", slug)
    assert gp.slugify(title + " 2") != slug


@pytest.mark.parametrize("title,slug", [("ONE Friday Fights 183 & The Inner Circle 43", "one-friday-fights-183-the-inner-circle-43"),
                                        ("UFC 335: Procházka vs. Ulberg", "ufc-335-prochazka-vs-ulberg"),
                                        ("Jan Błachowicz vs Søren Bak prediction", "jan-bachowicz-vs-sren-bak-prediction"),
                                        ("Weiß vs Đorđević prediction", "wei-vs-orevic-prediction"),
                                        ("Ærøskøbing Fight Night", "rskbing-fight-night"),
                                        ("Rodtang vs محمد prediction", "rodtang-vs-prediction")])
def test_page_names_that_keep_most_of_their_letters_do_not_change(title, slug):
    assert gp.slugify(title) == slug == old_slugify(title)


def page_texts():
    """Every text a page address is made from, in today's data files: each
    card's title (preview page, homepage list, Discord feed memory) and each
    bout's "A vs B prediction" (bout page)."""
    for name in ("events.json", "ufc_events.json"):
        for ev in json.loads((ROOT / "data" / name).read_text(encoding="utf-8"))["events"]:
            yield f"{ev.get('name', 'Event')}: {ev['subtitle']}" if ev.get("subtitle") else ev.get("name", "Event")
            for f in ev.get("fights", []):
                yield f"{f['fighter_a']['name']} vs {f['fighter_b']['name']} prediction"


def test_no_page_name_in_the_data_files_changes():
    """Page addresses already out there (search engines, Discord posts) stay:
    every name in the data files gets the same address as under the old rule,
    and every preview page already built is still the page of a name."""
    texts = list(page_texts())
    assert texts
    changed = [(t, old_slugify(t), gp.slugify(t)) for t in texts if gp.slugify(t) != old_slugify(t)
               and old_slugify(t)]                       # a name that used to make ".html" may change
    assert not changed
    built = {p.stem for p in (ROOT / "previews").rglob("*.html") if p.name != "index.html"}
    # Since the previews remember every address (data/preview_pages.json), a
    # page also stays after its card left the data files or was renamed: it
    # is then the page of a remembered address.
    memory = gp.load_pages(ROOT / "data" / gp.PAGES_FILE)
    remembered = {Path(v["page"]).stem for part in ("events", "fights") for v in memory[part].values()}
    named = {gp.slugify(t) for t in texts} | remembered
    assert built and built <= named, built - named


# ── tests/stress.py when the page offers no open fight ──────────────────────

STRESS = ROOT / "tests" / "stress.py"


def load_stress(monkeypatch):
    """tests/stress.py as a module, with Playwright replaced (no browser here)."""
    import importlib.util
    import sys
    import types
    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = None
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    monkeypatch.setattr("sys.argv", ["stress.py", str(ROOT)])
    spec = importlib.util.spec_from_file_location("stress_under_test", STRESS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def card(**kw):
    ev = {"name": "Card", "date": "2099-01-01", "status": "upcoming",
          "fights": [{"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": None}]}
    ev.update(kw)
    return ev


def run_stress_with_no_open_fight(monkeypatch, tmp_path, events, capsys, need=1):
    """Run stress.py's main() with one check that finds no open fight on the
    page, against data files holding `events`. Returns (exit code, output).
    need=2: the check wanted two open fights on one card, as t_accounts does."""
    st = load_stress(monkeypatch)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "events.json").write_text(json.dumps({"events": events}), encoding="utf-8")
    (tmp_path / "data" / "ufc_events.json").write_text(json.dumps({"events": []}), encoding="utf-8")

    def needs_open_fight(browser):
        if need == 2:
            st.open_fight(None, need=2)                                           # TWO_OPEN_FIGHTS_JS answered: none
        st.first_open_fight(type("Pg", (), {"js": lambda self, code: None})())   # the page answers: none
    needs_open_fight.__name__ = "t_double_submit"

    class Playwright:
        chromium = type("C", (), {"launch": lambda self: type("B", (), {"close": lambda self: None})()})()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(st, "REPO", tmp_path)
    monkeypatch.setattr(st, "sync_playwright", Playwright)
    monkeypatch.setattr(st, "t_double_submit", needs_open_fight)
    monkeypatch.setattr("sys.argv", ["stress.py", str(tmp_path), "t_double_submit"])
    with pytest.raises(SystemExit) as done:
        st.main()
    return done.value.code, capsys.readouterr().out


def test_the_site_check_fails_when_the_data_has_open_fights_but_the_page_offers_none(monkeypatch, tmp_path, capsys):
    code, out = run_stress_with_no_open_fight(monkeypatch, tmp_path, [card()], capsys)
    assert code == 1 and "[FAIL] t_double_submit: the page offers no open fight" in out and "::error" in out, out


@pytest.mark.parametrize("events", [
    [],                                                                     # between cards
    [card(status="completed")],
    [card(date="2000-01-01")],                                              # already started
    [card(start="2000-01-01T10:00:00Z", date="2099-01-01")],
    [card(unlisted={"since": "2026-12-01"})],                               # card off the schedule
    [card(fights=[{"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": None, "missing": True}])],
    [card(fights=[{"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": {"winner": "A"}}])],
])
def test_the_site_check_only_warns_when_no_fight_should_take_picks(monkeypatch, tmp_path, capsys, events):
    code, out = run_stress_with_no_open_fight(monkeypatch, tmp_path, events, capsys)
    assert code == 0 and "[WARN] t_double_submit skipped" in out
    assert "::warning title=Site test warning::t_double_submit skipped" in out      # shows on the run summary


def bout(name, **kw):
    return {"fighter_a": {"name": name + "1"}, "fighter_b": {"name": name + "2"}, "result": None, **kw}


@pytest.mark.parametrize("events", [
    [card(fights=[bout("a")])],                                             # a card announced with one bout
    [card(fights=[bout("a"), bout("b", missing={"since": "2026-12-13"})])],  # the other one is off the card
    [card(fights=[bout("a")]), card(name="Other", fights=[bout("b")])],      # one each on two cards
])
def test_a_check_that_needs_two_open_fights_only_warns_when_no_card_has_two(monkeypatch, tmp_path, capsys, events):
    code, out = run_stress_with_no_open_fight(monkeypatch, tmp_path, events, capsys, need=2)
    assert code == 0 and "[WARN] t_double_submit skipped" in out, out


def test_a_check_that_needs_two_open_fights_fails_when_a_card_has_two(monkeypatch, tmp_path, capsys):
    code, out = run_stress_with_no_open_fight(monkeypatch, tmp_path, [card(fights=[bout("a"), bout("b")])], capsys, need=2)
    assert code == 1 and "[FAIL] t_double_submit: the page offers no open fight" in out, out


@pytest.mark.parametrize("fight", [
    {"fighter_a": {"name": "A"}, "fighter_b": {"name": ""}, "result": None},       # the page draws no bout without both names
    {"fighter_a": {"name": "A"}, "result": None},
    {"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": {}},         # any result object is "done" on the page
    {"fighter_a": {"name": "A"}, "fighter_b": {"name": "B"}, "result": None, "missing": {}},
])
def test_the_site_check_counts_only_fights_the_page_draws_as_open(monkeypatch, tmp_path, capsys, fight):
    code, out = run_stress_with_no_open_fight(monkeypatch, tmp_path, [card(fights=[fight])], capsys)
    assert code == 0 and "[WARN] t_double_submit skipped" in out, out


def test_a_card_left_as_an_empty_unlisted_mark_is_off_the_schedule_as_on_the_page(monkeypatch, tmp_path, capsys):
    code, out = run_stress_with_no_open_fight(monkeypatch, tmp_path, [card(unlisted={})], capsys)
    assert code == 0 and "[WARN] t_double_submit skipped" in out, out


def test_every_find_an_open_fight_answer_goes_through_open_fight():
    text = STRESS.read_text(encoding="utf-8")
    found = list(re.finditer(r"(?:pg\.js|p\.evaluate)\((FIRST_OPEN_FIGHT_JS|TWO_OPEN_FIGHTS_JS)\)", text))
    assert found
    for m in found:
        assert text[max(0, m.start() - 11):m.start()] == "open_fight(", text[m.start() - 40:m.end()]
