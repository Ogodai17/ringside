"""
Run the site's own guest settlement — resolveResults() in templates/index.html —
on a made-up card, so tests can see what a visitor who isn't signed in gets.

Signed-in picks are settled by settle_all() in supabase/setup.sql; guest picks
are settled in the browser by different code, and the two can disagree. The
functions are cut out of the template by name and run in Node as they are
(nothing is re-implemented here). No browser, no network.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import sync_db

TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "index.html"
# resolveResults() and everything it needs to turn a data-file fight into the
# object it settles against
FUNCTIONS = ("payoutFor", "esc", "hashName", "genOdds", "fightKey", "pickSide", "mapFight",
             "judgeBet", "resultSig", "correctBet", "resolveResults")
START_BALANCE = 5000
STAKE = 100

_DRIVER = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let user = null, balance = input.balance, bets = input.bets, events = [];
if(input.now) Date.now = () => input.now;   // the visit's clock, when a test sets one
function save(){}
function updateBal(){}
%s
events = input.events.map(ev => ({fights: ev.fights.map(f => mapFight(f, ev))}));
resolveResults();
process.stdout.write(JSON.stringify({balance, bets}));
"""


def js_function(name: str, source: str) -> str:
    """The text of `function name(...){...}` as written in the template."""
    start = source.find(f"\nfunction {name}(") + 1
    if not start:
        raise LookupError(f"function {name}() not found in {TEMPLATE.name} — renamed? update guest_side.FUNCTIONS")
    depth = 0
    for i in range(source.index("{", start), len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[start:i + 1]
    raise ValueError(f"function {name} is not closed")


def node() -> str:
    """Path to Node. Without it these tests are skipped on a laptop; on CI
    (GitHub's runners ship Node) a missing Node fails instead, so the guest
    checks can't silently stop running."""
    path = shutil.which("node")
    if path:
        return path
    if os.environ.get("CI"):
        pytest.fail("node not found: tests/unit/guest_side.py needs it to run the site's settlement code")
    pytest.skip("node not installed (needed to run the site's own settlement code)")


def pick(market: str, choice: str, odds: float = 2.0) -> dict:
    """A pick as the site stores it for a guest. market: winner (choice is the
    fighter's name), method, round ("Rd 2") or distance."""
    return {"type": market, "pick": choice, "odds": odds}


def settle(event: dict, fight: dict, picks: list[dict], signed_in: bool = False) -> dict:
    """Put STAKE on each pick for `fight` (one of event["fights"], data-file
    shape), run resolveResults(), and return {"balance": ..., "bets": [...]}.
    Each bet comes back with result 'pending' / 'won' / 'lost' / 'void' and,
    once settled, its payout."""
    a, b = fight["fighter_a"]["name"], fight["fighter_b"]["name"]
    # The key the site gives this fight: the one saved with it, else the formula
    key = sync_db.key_of(event.get("promotion") or "ONE", event["name"], fight)
    bets = [{**p, "fightId": key, "label": f"{a} vs {b}", "stake": STAKE, "result": "pending"} for p in picks]
    source = TEMPLATE.read_text(encoding="utf-8")
    script = _DRIVER % "\n".join(js_function(name, source) for name in FUNCTIONS)
    if signed_in:
        script = script.replace("let user = null", "let user = {id: 'someone'}")
    return run_node(script, {"balance": START_BALANCE - STAKE * len(bets), "bets": bets, "events": [event]})


def visit(events: list[dict], bets: list[dict], balance: int, now: str | None = None) -> dict:
    """One visit to the site by a guest who has `bets` saved (as returned by
    settle() or a previous visit) and `balance`: runs resolveResults() on
    `events` (data-file shape) and returns {"balance": ..., "bets": [...]}.
    now: the visit's clock, e.g. "2026-12-16T10:00:00Z" (default: the real one)."""
    from datetime import datetime
    source = TEMPLATE.read_text(encoding="utf-8")
    script = _DRIVER % "\n".join(js_function(name, source) for name in FUNCTIONS)
    given = {"balance": balance, "bets": bets, "events": events}
    if now:
        given["now"] = int(datetime.fromisoformat(now.replace("Z", "+00:00")).timestamp() * 1000)
    return run_node(script, given)


def run_node(script: str, given: dict):
    """Run `script` in Node with `given` as its JSON input; return what it printed, as JSON."""
    done = subprocess.run([node(), "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30,
                          input=json.dumps(given))
    if done.returncode != 0:
        # Not an assert: a test marked xfail must not count "the site's code
        # no longer runs here" as the failure it expects.
        raise RuntimeError(f"the site's code did not run in Node:\n{done.stderr}")
    return json.loads(done.stdout)


_MAP_DRIVER = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let events = [];
%s
events = input.events.map(ev => ({fights: ev.fights.map(f => mapFight(f, ev))}));
process.stdout.write(JSON.stringify({
  fights: events.map(ev => ev.fights),
  server: (input.bets || []).map(b => toServerPick(b))}));
"""


def site_view(events: list[dict], bets: list[dict] | None = None) -> dict:
    """What the site makes of data-file events: {"fights": one list per event
    of mapFight() results (id = the fight key the site will use), "server":
    for each bet, what toServerPick() would send to the database (None when
    the site can't tell which fighter a winner pick is on)}."""
    source = TEMPLATE.read_text(encoding="utf-8")
    names = ("esc", "hashName", "genOdds", "fightKey", "pickSide", "mapFight", "findFight", "toServerPick")
    return run_node(_MAP_DRIVER % "\n".join(js_function(name, source) for name in names),
                    {"events": events, "bets": bets or []})


def every_market(fight: dict) -> list[dict]:
    """One pick on every choice the site offers for this bout."""
    a, b = fight["fighter_a"]["name"], fight["fighter_b"]["name"]
    return ([pick("winner", a), pick("winner", b)]
            + [pick("method", m) for m in ("KO/TKO", "Submission", "Decision")]
            + [pick("round", f"Rd {n}") for n in (1, 2, 3)]
            + [pick("distance", "Goes the distance"), pick("distance", "Doesn't go the distance")])


def outcomes(settled: dict) -> dict:
    """{(market, choice): 'won' | 'lost' | 'void' | 'pending'}"""
    return {(b["type"], b["pick"]): b["result"] for b in settled["bets"]}
