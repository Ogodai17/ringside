"""
Pick A Fight stress test — runs the real built site in headless Chrome.

Usage: python3 tests/stress.py . [--shots <dir>] [t_name ...]   (from the repo root)
       python3 tests/stress.py . --refresh-fixtures   (re-freeze test data from data/)
Needs: pip install playwright && python -m playwright install chromium
Copies the site into a temp dir per scenario, serves it on localhost,
and attacks it. Prints PASS/FAIL/WARN lines and a summary.
"""
import http.server
import json
import re
import shutil
import socketserver
import sys
import tempfile
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(sys.argv[1]).resolve()
SHOTS = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
RESULTS = []

# Most scenarios run on a frozen copy of the fight data (tests/fixtures), not
# on whatever the scrapers fetched today. Real cards change every day (a card
# with one bout, a fight-day lock, new results), and tests that leaned on the
# live data kept failing for reasons that had nothing to do with the site.
# Dates in the fixtures are moved forward by however many days have passed
# since "fixture_anchor", so upcoming stays upcoming and finished stays finished.
# Refresh them after a data format change:  python tests/stress.py . --refresh-fixtures
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DATA_FILES = ("events.json", "ufc_events.json")


def record(status, name, detail=""):
    RESULTS.append((status, name, detail))
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)


def check(cond, name, detail="", warn=False):
    record("PASS" if cond else ("WARN" if warn else "FAIL"), name, "" if cond else detail)
    return cond


# ---------- site copies + server ----------

def _shift_day(s, days):
    """Move a 'YYYY-MM-DD…' string forward by whole days, keeping any time part."""
    if not isinstance(s, str) or len(s) < 10:
        return s
    try:
        d = date.fromisoformat(s[:10])
    except ValueError:
        return s
    return (d + timedelta(days=days)).isoformat() + s[10:]


def use_fixture_data(site):
    """Swap the site copy's scraped data for the frozen fixtures, dates moved to today."""
    for fn in DATA_FILES:
        j = json.loads((FIXTURES / fn).read_text())
        days = (date.today() - date.fromisoformat(j.pop("fixture_anchor"))).days
        j["scraped_at"] = _shift_day(j.get("scraped_at"), days)
        for e in j.get("events", []):
            for key in ("date", "start"):
                if key in e:
                    e[key] = _shift_day(e[key], days)
        (site / "data" / fn).write_text(json.dumps(j))


def refresh_fixtures():
    """Copy today's scraped data into tests/fixtures, anchored to today."""
    FIXTURES.mkdir(exist_ok=True)
    for fn in DATA_FILES:
        j = json.loads((REPO / "data" / fn).read_text())
        out = {"fixture_anchor": date.today().isoformat(), **j}
        (FIXTURES / fn).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
        print(f"wrote {FIXTURES / fn}")


def make_site(mutate=None, real_data=False):
    """Copy the built site to a temp dir. Uses the frozen fixture data unless
    real_data=True (for checks that are about today's real output)."""
    d = Path(tempfile.mkdtemp(prefix="rs_"))
    for name in ["index.html", "about.html", "contact.html", "privacy.html", "404.html", "sitemap.xml", "manifest.webmanifest"]:
        if (REPO / name).exists():
            shutil.copy(REPO / name, d / name)
    shutil.copytree(REPO / "data", d / "data")
    shutil.copytree(REPO / "previews", d / "previews")
    if (REPO / "assets").exists():
        shutil.copytree(REPO / "assets", d / "assets")
    if not real_data:
        use_fixture_data(d)
    if mutate:
        mutate(d)
    return d


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve(directory):
    handler = lambda *a, **k: Quiet(*a, directory=str(directory), **k)
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"


# Third-party scripts the live site loads. Tests run on 127.0.0.1, where the
# real ones misbehave in CI: Cloudflare Turnstile's site key only allows
# pickafight.now, so its challenge calls answer 400 and trip the "no JS errors"
# checks. Serve stand-ins so every test is offline and deterministic.
FAKE_TURNSTILE = ("window.turnstile={render:function(el,o){window.__tsOpts=o;return 0;},"
                  "reset:function(){},remove:function(){}};")
THIRD_PARTY = [
    ("**/challenges.cloudflare.com/**", FAKE_TURNSTILE),
    ("**/www.googletagmanager.com/**", ""),
    ("**/www.google-analytics.com/**", ""),
    ("**/*.google-analytics.com/**", ""),
]


def stub_third_party(target):
    for pattern, body in THIRD_PARTY:
        target.route(pattern, lambda route, *_, b=body: route.fulfill(status=200, content_type="application/javascript", body=b))
    return target


class StubbedBrowser:
    """Wraps the Playwright browser so every new context/page gets the stubs."""

    def __init__(self, browser):
        self._b = browser

    def new_context(self, *a, **k):
        return stub_third_party(self._b.new_context(*a, **k))

    def new_page(self, *a, **k):
        p = self._b.new_page(*a, **k)
        stub_third_party(p)
        return p

    def __getattr__(self, name):
        return getattr(self._b, name)


class Page:
    """One browser page on one site copy, collecting JS errors."""

    def __init__(self, browser, site, storage=None, viewport=(1280, 900)):
        self.srv, self.url = serve(site)
        self.ctx = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]})
        self.p = self.ctx.new_page()
        self.errors = []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.on("console", lambda m: m.type == "error" and "ERR_TUNNEL" not in m.text and "ERR_NAME_NOT_RESOLVED" not in m.text and self.errors.append("console: " + m.text))
        self.p.on("dialog", lambda d: (self.errors.append("dialog: " + d.message), d.dismiss()))
        if storage is not None:
            self.p.add_init_script(f"localStorage.setItem('ringside_state', {json.dumps(storage)});")
        self.p.goto(self.url + "index.html")
        self.p.wait_for_timeout(700)

    def js(self, expr, arg=None):
        return self.p.evaluate(expr, arg)

    def state(self):
        return json.loads(self.js("localStorage.getItem('ringside_state')") or "{}")

    def reload(self):
        self.p.reload()
        self.p.wait_for_timeout(700)

    def close(self):
        self.ctx.close()
        self.srv.shutdown()


# JavaScript several checks share. Kept as named text so it can also be run
# without a browser, on made-up cards (tests/unit/test_stress_off_card.py).
#
# The data files hold more than fights that take picks: a bout that is off
# its card for now (shown, greyed out), a card that is off the schedule (all
# of its open bouts are), cancelled bouts, and a cancelled bout that is back
# on the card as a new one — that old one is kept for the refunds but not
# drawn ("hidden"). See scraper/off_card.py. All of these are correct states
# of the site, so no check may fail just because one of them is in the data.

# The first fight a visitor can put a pick on, and the event tab it is on
# (left open). Goes through the tabs in order; null when no fight is open.
FIRST_OPEN_FIGHT_JS = """() => {
      for (let i=0;i<events.length;i++){ switchEvent(i);
        const b=document.querySelector('.fight-card:not(.fight-completed) .odd-btn:not([disabled])');
        if(b) return {ev:i, id:b.closest('.fight-card').id.replace('fight-','')}; }
      return null; }"""

# Every event tab against what it should draw: every fight but the hidden
# ones. Returns one line per tab that drew another number.
TABS_THAT_DRAW_THE_WRONG_NUMBER_JS = """() => { const out=[]; for(let i=0;i<events.length;i++){ switchEvent(i);
        const n=document.querySelectorAll('.fight-card').length, want=events[i].fights.filter(f=>!f.hidden).length;
        if(n!==want) out.push(events[i].name+': '+n+'/'+want);} return out; }"""

# The first event that has two fights a visitor can put a pick on: its tab
# is opened and the two fight ids returned. null when there is none.
TWO_OPEN_FIGHTS_JS = """() => { for(let i=0;i<events.length;i++){ if(eventLocked(events[i])) continue;
        const open=events[i].fights.filter(f=>!f.result&&!f.off&&!f.hidden);
        if(open.length>=2){ switchEvent(i); return [open[0].id, open[1].id]; } }
      return null; }"""


class NoOpenFight(Exception):
    """The page offers no fight to pick. Between cards, or when every card
    coming up is off the schedule, that is a correct state of the site, so
    the check that needed an open fight is reported as a WARN (skipped).
    But when the data files do hold fights that should take picks
    (fights_that_should_take_picks), the page is broken and it is a FAIL.
    `need` is how many open fights on one card the check wanted: a check
    that needs two (t_accounts) and finds none only fails when some card in
    the data really has two; a card announced with one bout is fine."""

    def __init__(self, need=1):
        super().__init__(need)
        self.need = need


def fights_that_should_take_picks(data_dir, now=None):
    """Every fight in open_fights_by_card, in one list."""
    return [f for card in open_fights_by_card(data_dir, now) for f in card]


def open_fights_by_card(data_dir, now=None):
    """The fights the data files say a visitor can pick right now, read
    straight from the JSON (not through the page): a card not finished, not
    off the schedule ("unlisted") and not yet started — with a quarter of an
    hour to spare, so a card starting during the run is not counted — and on
    it a bout with no result that is still on the card (not "missing").
    One list per card that has any. The page should offer at least one of
    these (two on one card, for a check that needs two); when it offers none
    while the data has them, the page is broken, not merely between cards."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    found = []      # one list per card
    for name in ("events.json", "ufc_events.json"):
        try:
            evs = json.loads((Path(data_dir) / name).read_text(encoding="utf-8")).get("events") or []
        except (OSError, ValueError):
            continue
        for ev in evs:
            if not isinstance(ev, dict) or ev.get("status") == "completed" or _set_on_the_page(ev.get("unlisted")):
                continue
            date = str(ev.get("date") or "")
            when = str(ev.get("start") or (date + "T00:00:00Z" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else ""))
            try:
                t = datetime.fromisoformat(when.replace("Z", "+00:00"))
                t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
            except ValueError:
                t = None        # no readable start: the page leaves it open too
            if t is not None and (t - now).total_seconds() < 15 * 60:
                continue
            found.append([f for f in ev.get("fights") or [] if _drawn_on_the_page(f)
                          and not _set_on_the_page(f.get("result")) and not _set_on_the_page(f.get("missing"))])
    return [card for card in found if card]


def _set_on_the_page(value):
    """Whether the page's JavaScript treats a value as "there": an empty {}
    or [] counts (unlike in Python); None, false, 0 and "" do not."""
    if isinstance(value, (dict, list)):
        return True
    if isinstance(value, float) and value != value:     # NaN
        return False
    return bool(value)


def _drawn_on_the_page(f):
    """The page leaves out a bout without both fighters' names (mapEvent)."""
    return (isinstance(f, dict) and all(isinstance(f.get(side), dict) and _set_on_the_page(f[side].get("name"))
                                        for side in ("fighter_a", "fighter_b")))


def open_fight(found, need=1):
    """What FIRST_OPEN_FIGHT_JS / TWO_OPEN_FIGHTS_JS answered, or NoOpenFight
    when they answered null. need=2 for TWO_OPEN_FIGHTS_JS."""
    if not found:
        raise NoOpenFight(need)
    return found


def first_open_fight(pg):
    return open_fight(pg.js(FIRST_OPEN_FIGHT_JS))


def place_via_ui(pg, stake_text, side="A"):
    """Pick a fighter and place a stake by typing, like a user would."""
    pg.js("(id)=>selectWinner(id, %r)" % side, first_open_fight(pg)["id"])
    pg.p.fill("#stakeInput", "")
    pg.p.type("#stakeInput", str(stake_text))
    disabled = pg.js("document.getElementById('placeBetBtn').disabled")
    if not disabled:
        pg.p.click("#placeBetBtn")
        pg.p.wait_for_timeout(150)
    return disabled


# ---------- scenarios ----------

def t_load_and_render(browser):
    pg = Page(browser, make_site(real_data=True))
    n_events = pg.js("events.length")
    check(not pg.errors, "Page loads without JS errors", "; ".join(pg.errors[:3]))
    check(n_events >= 2, "Events loaded", f"{n_events} events")
    bad = pg.js(TABS_THAT_DRAW_THE_WRONG_NUMBER_JS)
    check(not bad, "Every event tab renders all its fights", str(bad))
    names = pg.js("events.map(e=>e.name+' '+e.date+' '+e.status)")
    dates = pg.js("events.filter(e=>e.status!=='completed').map(e=>e.date)")
    check(dates == sorted(dates), "Upcoming events sorted soonest first", str(names))
    for tab in ["mybets", "stats", "fights"]:
        pg.p.click(f'[data-tab="{tab}"]')
        pg.p.wait_for_timeout(100)
    check(not pg.errors, "Tabs switch without errors", "; ".join(pg.errors[:3]))
    pg.close()


def t_stakes(browser):
    pg = Page(browser, make_site())
    cases = [("-100", "negative"), ("0", "zero"), ("abc", "letters"), ("5001", "more than balance"),
             ("1e9", "scientific notation"), ("10.9", "decimal")]
    for text, label in cases:
        before = pg.js("balance")
        n_before = pg.js("bets.length")
        disabled = place_via_ui(pg, text)
        after = pg.js("balance")
        took = before - after
        if label == "decimal":
            check(took in (0, 10, 11) and after == int(after), f"Stake '{text}' ({label}) handled cleanly",
                  f"balance {before}→{after}")
        else:
            check(took == 0 and pg.js("bets.length") == n_before, f"Stake '{text}' ({label}) rejected",
                  f"balance {before}→{after}, button disabled={disabled}")
        pg.js("closeBetSlip()")
    # all-in
    before = pg.js("balance")
    place_via_ui(pg, before)
    check(pg.js("balance") == 0, "All-in stake works", f"balance left {pg.js('balance')}")
    check(not pg.errors, "No JS errors during stake tests", "; ".join(pg.errors[:3]))
    pg.close()


def t_double_submit(browser):
    pg = Page(browser, make_site())
    pg.js("(id)=>selectWinner(id,'A')", first_open_fight(pg)["id"])
    pg.p.fill("#stakeInput", "100")
    pg.js("updatePayout()")
    pg.js("placeBet(); placeBet(); placeBet();")  # rapid triple submit
    check(pg.js("bets.length") == 1 and pg.js("balance") == 4900, "Rapid double-submit places only one pick",
          f"{pg.js('bets.length')} picks, balance {pg.js('balance')}")
    # bet on more than balance via repeated small bets
    pg.reload()
    check(pg.state().get("balance") == 4900 and len(pg.state().get("bets", [])) == 1, "Pick persists after reload",
          str(pg.state())[:200])
    pg.close()


def t_topup(browser):
    pg = Page(browser, make_site(), storage=json.dumps({"balance": 50, "bets": [], "lastUBIClaim": None}))
    vis = pg.js("getComputedStyle(document.getElementById('ubi-banner')).display")
    check(vis == "block", "Daily top-up offered when balance < 300", f"display={vis}")
    pg.p.click("#ubi-banner")
    pg.p.wait_for_timeout(100)
    b1 = pg.js("balance")
    try:
        pg.p.click("#ubi-banner", timeout=500)
    except Exception:
        pass
    pg.reload()
    try:
        pg.p.click("#ubi-banner", timeout=500)
    except Exception:
        pass
    check(b1 == 350 and pg.js("balance") == 350, "Top-up can only be claimed once per day",
          f"after first claim {b1}, after retries {pg.js('balance')}")
    pg.close()


def t_corrupt_storage(browser):
    cases = {
        "garbage JSON": "{not json",
        "balance is text": json.dumps({"balance": "lots", "bets": []}),
        "bets is null": json.dumps({"balance": 100, "bets": None}),
        "negative balance": json.dumps({"balance": -500, "bets": []}),
        "bet missing fields": json.dumps({"balance": 100, "bets": [{"stake": 10}]}),
        "huge balance": json.dumps({"balance": 1e308, "bets": []}),
    }
    for label, raw in cases.items():
        pg = Page(browser, make_site(), storage=raw)
        bal = pg.js("balance")
        txt = pg.js("document.getElementById('balanceDisplay').textContent")
        pg.p.click('[data-tab="mybets"]'); pg.p.click('[data-tab="stats"]')
        ok = not pg.errors and isinstance(bal, (int, float)) and bal >= 0 and "NaN" not in txt
        check(ok, f"Survives corrupt save: {label}", f"balance={bal!r} shown='{txt}' errors={pg.errors[:2]}")
        pg.close()


def t_stale_event(browser):
    """Scrapes run Mon/Thu, so an event can be over while the data still says 'upcoming'."""
    def mutate(d):
        p = d / "data" / "events.json"
        j = json.loads(p.read_text())
        j["events"][0]["date"] = (date.today() - timedelta(days=2)).isoformat()
        j["events"][0]["status"] = "upcoming"
        p.write_text(json.dumps(j))
    pg = Page(browser, make_site(mutate))
    name = pg.js("events.find(e=>e.date===%r)?.name" % (date.today() - timedelta(days=2)).isoformat())
    idx = pg.js("events.findIndex(e=>e.name===%r)" % name)
    pg.js(f"switchEvent({idx})")
    open_btns = pg.js("document.querySelectorAll('.fight-card .odd-btn:not([disabled])').length")
    check(open_btns == 0, "Can't bet on an event whose date has passed (before results are scraped)",
          f"{open_btns} bettable buttons on '{name}' dated 2 days ago")
    pg.close()


def t_cancelled_bout(browser):
    """A bout that never happened refunds every pick on it, and says so."""
    site = make_site()
    pg = Page(browser, site)
    fid = first_open_fight(pg)["id"]
    pg.js("(id)=>selectWinner(id,'A')", fid)
    pg.p.fill("#stakeInput", "250"); pg.js("updatePayout()")
    pg.p.click("#placeBetBtn"); pg.p.wait_for_timeout(150)
    bal_after_pick = pg.js("balance")
    a_name = pg.js("(id)=>{for(const e of events)for(const f of e.fights)if(f.id===id)return f.a.name}", fid)
    for fn in ("events.json", "ufc_events.json"):
        fp = site / "data" / fn; j = json.loads(fp.read_text())
        for e in j["events"]:
            for f in e.get("fights", []):
                if f["fighter_a"]["name"] == a_name:
                    f["result"] = {"winner": "void", "method": "Cancelled", "round": None}
        fp.write_text(json.dumps(j))
    pg.reload()
    check(pg.js("balance") - bal_after_pick == 250 and pg.js("bets[0].result") == "void",
          "Cancelled bout refunds the stake", f"refunded {pg.js('balance') - bal_after_pick}, {pg.js('bets[0].result')}")
    pg.js("(id)=>{const i=events.findIndex(e=>e.fights.some(f=>f.id===id)); switchEvent(i);}", fid)
    card = pg.js("(id)=>document.getElementById('fight-'+id).innerText", fid)
    check("cancelled" in card.lower() and "Score this fight" not in card,
          "Cancelled bout is labelled, with no scorecard", card[:160])
    pg.p.click('[data-tab="mybets"]'); pg.p.wait_for_timeout(150)
    check("Refunded" in pg.js("document.body.innerText"), "My Picks shows the refund", "")
    check(not pg.errors, "No JS errors on a cancelled bout", "; ".join(pg.errors[:2]))
    pg.close()


def t_payout_consistency(browser):
    """Place a pick, finish the fight, reload: credited amount must equal the slip's promise."""
    site = make_site()
    pg = Page(browser, site)
    fid = first_open_fight(pg)["id"]
    pg.js("(id)=>selectWinner(id,'A')", fid)
    pg.p.fill("#stakeInput", "333"); pg.js("updatePayout()")
    shown = int(pg.js("document.getElementById('payoutDisplay').textContent").replace(",", "").split()[0])
    pg.p.click("#placeBetBtn"); pg.p.wait_for_timeout(150)
    # which fighter/event was that? mark fighter A the winner in the data file
    a_name, ev_name = pg.js("(id)=>{for(const e of events)for(const f of e.fights)if(f.id===id)return [f.a.name,e.name]}", fid)
    for fn in ("events.json", "ufc_events.json"):
        fp = site / "data" / fn; j = json.loads(fp.read_text())
        for e in j["events"]:
            for f in e.get("fights", []):
                if f["fighter_a"]["name"] == a_name:
                    f["result"] = {"winner": "a", "method": "Decision", "round": None}
        fp.write_text(json.dumps(j))
    bal_before = pg.js("balance")
    pg.reload()
    credited = pg.js("balance") - bal_before
    check(credited == shown, "Payout credited on a win equals what the slip showed", f"slip {shown}, credited {credited}")
    check(pg.js("bets[0].result") == "won", "Settled pick shows as won", str(pg.js("bets[0]")))
    pg.close()


def t_missing_data(browser):
    def no_ufc(d): (d / "data" / "ufc_events.json").unlink()
    def broken_ufc(d): (d / "data" / "ufc_events.json").write_text("{oops")
    def all_empty(d):
        for f in ("events.json", "ufc_events.json"):
            (d / "data" / f).write_text(json.dumps({"events": []}))
    def zero_fight_event(d):
        p = d / "data" / "events.json"; j = json.loads(p.read_text())
        j["events"].insert(0, {"name": "Empty Card", "date": "2026-12-01", "status": "upcoming", "fights": []})
        p.write_text(json.dumps(j))
    def no_fights_key(d):
        p = d / "data" / "events.json"; j = json.loads(p.read_text())
        j["events"].insert(0, {"name": "Broken Card", "date": "2026-12-01", "status": "upcoming"})
        p.write_text(json.dumps(j))
    for label, fn in [("UFC file missing (404)", no_ufc), ("UFC file malformed", broken_ufc),
                      ("both files empty", all_empty), ("event with 0 fights", zero_fight_event),
                      ("event missing fights key", no_fights_key)]:
        pg = Page(browser, make_site(fn))
        errs = [e for e in pg.errors if "404" not in e and "Failed to load resource" not in e]
        has_ui = pg.js("document.getElementById('eventHeader').textContent.length>0")
        check(not errs and has_ui, f"Handles data problem: {label}", f"errors={errs[:2]} header={has_ui}")
        pg.close()


def t_hostile_names(browser):
    payload = '<img src=x onerror="window.__xss=1">'
    def mutate(d):
        p = d / "data" / "events.json"; j = json.loads(p.read_text())
        ev = j["events"][0]
        # Keep this event open for picks — the names are checked on My Picks,
        # which only shows them once a pick is placed (fight day locks it).
        ev["date"] = (date.today() + timedelta(days=7)).isoformat()
        ev["status"] = "upcoming"
        ev.pop("start", None)
        for fx in ev["fights"]:
            fx["result"] = None
        f = ev["fights"][0]
        f["fighter_a"]["name"] = payload
        f["fighter_b"]["name"] = "Lone'er O\"Brien Ñúñez 李"
        ev["venue"] = '<b onmouseover="window.__xss=2">Venue</b>'
        p.write_text(json.dumps(j))
    pg = Page(browser, make_site(mutate))
    pg.js("switchEvent(events.findIndex(e=>e.fights.some(f=>f.a.name.includes('img src'))))")
    pg.p.wait_for_timeout(300)
    try:
        pg.js("(()=>{const b=document.querySelector('.fight-card .odd-btn:not([disabled])'); b&&b.click();})()")
        pg.p.wait_for_timeout(200)
    except Exception:
        pass
    pg.p.click('[data-tab="mybets"]'); pg.p.wait_for_timeout(200)
    check(not pg.js("window.__xss"), "Scraped names can't inject code (XSS)",
          f"injected script ran (marker={pg.js('window.__xss')}) — data is inserted as raw HTML")
    txt = pg.js("document.body.innerText")
    check("Ñúñez" in txt and "Lone'er" in txt, "Apostrophes/accents/CJK names display", "")
    pg.close()


def t_scale(browser):
    def mutate(d):
        p = d / "data" / "events.json"; j = json.loads(p.read_text())
        base = j["events"][0]
        big = []
        for i in range(60):
            e = json.loads(json.dumps(base)); e["name"] = f"Load Test {i}"; e["date"] = f"2027-01-{(i%28)+1:02d}"
            e["fights"] = (e["fights"] * 2)[:20]
            for k, f in enumerate(e["fights"]):
                f = e["fights"][k] = dict(f)      # each copy its own fight...
                f.pop("key", None)                # ...without the saved key of the fight it was copied from
                f["fighter_a"] = dict(f["fighter_a"], name=f"A{i}-{k}"); f["fighter_b"] = dict(f["fighter_b"], name=f"B{i}-{k}")
            big.append(e)
        j["events"] = big; p.write_text(json.dumps(j))
    t0 = time.time()
    pg = Page(browser, make_site(mutate))
    t = pg.js("""() => { const t=performance.now(); for(let i=0;i<events.length;i++) switchEvent(i); return performance.now()-t; }""")
    check(t < 3000 and not pg.errors, "60 events × 20 fights: tab switching stays fast", f"{t:.0f} ms total, errors={pg.errors[:1]}")
    pg.close()


def t_mobile(browser):
    for w, label in [(360, "small phone"), (390, "phone"), (768, "tablet")]:
        pg = Page(browser, make_site(), viewport=(w, 800))
        overflow = pg.js("document.documentElement.scrollWidth - window.innerWidth")
        check(overflow <= 1, f"No sideways scrolling on {label} ({w}px)", f"page is {overflow}px wider than screen")
        if SHOTS:
            SHOTS.mkdir(parents=True, exist_ok=True)
            pg.p.screenshot(path=str(SHOTS / f"home_{w}.png"), full_page=False)
            pg.js("(id)=>selectWinner(id,'A')", first_open_fight(pg)["id"])
            pg.p.wait_for_timeout(300)
            pg.p.screenshot(path=str(SHOTS / f"betslip_{w}.png"))
        pg.close()


def t_pages_links(browser):
    site = make_site(real_data=True)
    srv, url = serve(site)
    ctx = browser.new_context(); p = ctx.new_page()
    # (pages that only send visitors on — generate_previews.moved_html — are
    # left out: the browser leaves them at once, before their links can be read)
    def moves_on(f):
        return 'http-equiv="refresh"' in f.read_text(encoding="utf-8")
    pages = ["index.html", "about.html", "contact.html", "privacy.html", "404.html", "previews/index.html"] + \
            [f"previews/{f.name}" for f in sorted((site / "previews").glob("*.html"))
             if f.name != "index.html" and not moves_on(f)] + \
            [f"previews/fights/{f.name}" for f in sorted((site / "previews" / "fights").glob("*.html")) if not moves_on(f)]
    broken, ld_bad, errs = [], [], []
    for path in pages:
        p.on("pageerror", lambda e, path=path: errs.append(f"{path}: {e}"))
        resp = p.goto(url + path)
        if not resp or resp.status != 200:
            broken.append(f"{path} → {resp.status if resp else 'none'}"); continue
        for href in p.eval_on_selector_all("a[href]", "els=>els.map(e=>e.getAttribute('href'))"):
            if href.startswith(("http", "mailto:", "#", "javascript")):
                continue
            target = (Path(path).parent / href).as_posix()
            r = ctx.request.get(url + target)
            if r.status != 200:
                broken.append(f"{path} links to {href} → {r.status}")
        for raw in p.eval_on_selector_all('script[type="application/ld+json"]', "els=>els.map(e=>e.textContent)"):
            try:
                json.loads(raw)
            except Exception as e:
                ld_bad.append(f"{path}: {e}")
    check(not broken, "No broken internal links / pages", "; ".join(sorted(set(broken))[:6]))
    check(not ld_bad, "Structured data (JSON-LD) is valid JSON", "; ".join(ld_bad[:3]))
    check(not errs, "Content pages load without JS errors", "; ".join(errs[:3]))
    import re
    locs = re.findall(r"<loc>([^<]+)</loc>", (site / "sitemap.xml").read_text())
    base = locs[0]
    missing = [l for l in locs if ctx.request.get(url + l[len(base):]).status != 200]
    check(not missing, "Every sitemap URL exists", str(missing[:4]))
    # (a page that only sends visitors on to the list of previews — the page
    # of a card that is gone for good, see generate_previews.moved_html — is
    # left out of the sitemap on purpose)
    previews = {f.relative_to(site / "previews").as_posix() for f in (site / "previews").rglob("*.html")
                if f.name != "index.html" and 'http-equiv="refresh"' not in f.read_text(encoding="utf-8")}
    in_map = {l.split("/previews/", 1)[1] for l in locs if "/previews/" in l}
    check(previews <= in_map, "Every preview page is in the sitemap", str(previews - in_map))
    ctx.close(); srv.shutdown()


def put_market_line_on_one_fight(site_dir, today=None):
    """Mark exactly one fight in the copied site's data as priced by a
    sportsbook (what scraper/market_odds.py does on the daily run), and take
    the mark off every other fight. Returns the name of the data file that
    holds it, or None when no fight can show the tag.

    The site shows the tag only on a fight that is still open for picks: no
    result yet, on a card that hasn't started. A UFC fight is preferred (only
    UFC gets real market lines) — but the UFC file has no such card between
    the last event ESPN lists and the next one it announces (every scheduled
    run from 2026-12-13 on failed here for that reason), and the tag itself
    works the same for any promotion, so a ONE fight will do."""
    today = today or date.today().isoformat()
    files = [site_dir / "data" / name for name in ("ufc_events.json", "events.json")]
    loaded = {}
    for p in files:
        try:
            loaded[p] = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for ev in loaded[p].get("events", []):
            for f in ev.get("fights", []):
                f.pop("odds_src", None)
                f.pop("market_for", None)
    marked = None
    for p in files:
        for ev in loaded.get(p, {}).get("events", []):
            opens_later = (ev.get("start") or ev.get("date") or "")[:10] > today
            f = (ev.get("fights") or [None])[0]
            # (a bout that is "off the card for now" — scraper/off_card.py —
            # takes no picks either, so the site shows no tag on it)
            off = bool(f) and (isinstance(f.get("missing"), dict) or isinstance(ev.get("unlisted"), dict))
            if marked or ev.get("status") == "completed" or not opens_later or not f or f.get("result") or off:
                continue
            f["odds"] = [1.75, 2.1]; f["odds_src"] = "market"
            f["market_for"] = [f["fighter_a"]["name"], f["fighter_b"]["name"]]
            marked = p.name
    for p, data in loaded.items():
        p.write_text(json.dumps(data), encoding="utf-8")
    return marked


def t_odds(browser):
    pg = Page(browser, make_site(real_data=True))
    bad = pg.js("""() => events.flatMap(e=>e.fights).filter(f=>!(f.oddsA>1&&f.oddsB>1&&f.oddsA<20&&f.oddsB<20)).map(f=>f.a.name+' '+f.oddsA+'/'+f.oddsB)""")
    check(not bad, "Every fight has sane odds (1.01–20)", str(bad[:4]))
    over = pg.js("() => events.flatMap(e=>e.fights).filter(f=>!f.market).map(f=>1/f.oddsA+1/f.oddsB)")
    check(all(1.0 <= o <= 1.12 for o in over), "Record odds carry a small, consistent margin (like a real line)",
          f"implied totals {min(over):.3f}–{max(over):.3f}")
    mk = pg.js("() => events.flatMap(e=>e.fights).filter(f=>f.market).map(f=>1/f.oddsA+1/f.oddsB)")
    check(all(1.0 <= o <= 1.2 for o in mk), "Market lines never offer free money", str(mk[:5]))
    # records drive odds: the clearly better record should be the favorite
    wrong = pg.js("""() => { const r=s=>{const m=/^(\\d+)-(\\d+)/.exec(s||'');return m?[+m[1],+m[2]]:null};
        return events.flatMap(e=>e.fights).filter(f=>!f.market).filter(f=>{const a=r(f.a.record),b=r(f.b.record); if(!a||!b) return false;
          const strong=(x,y)=>x[0]>=y[0]+8&&x[1]<=y[1]; return (strong(a,b)&&f.oddsA>f.oddsB)||(strong(b,a)&&f.oddsB>f.oddsA);})
          .map(f=>f.a.name+' '+f.a.record+' '+f.oddsA+' vs '+f.b.name+' '+f.b.record+' '+f.oddsB); }""")
    check(not wrong, "Much better record is always the favorite (record odds)", str(wrong[:3]))
    pg.close()

    # A fight on a sportsbook line shows the small "market line" tag; others don't.
    marked = []
    pg = Page(browser, make_site(lambda d: marked.append(put_market_line_on_one_fight(d))))
    if not marked[0]:
        # Nothing to show the tag on: no card in the data is still open for
        # picks (e.g. the day after the last card of the year). Not a fault.
        record("WARN", "Market-line tag shows on exactly the market-priced fight",
               "no upcoming fight in the data to put a market line on — check skipped")
        pg.close()
        return
    n = pg.js("""() => { for (let i=0;i<events.length;i++){ if(events[i].fights.some(f=>f.market)){ return i; } } return -1; }""")
    if n >= 0:
        pg.js(f"() => switchEvent({n})")
        pg.p.wait_for_timeout(200)
    tags = pg.js("() => document.querySelectorAll('.market-tag').length")
    check(n >= 0 and tags == 1, "Market-line tag shows on exactly the market-priced fight", f"event {n}, tags {tags}")
    check(not pg.errors, "No JS errors with a market line", "; ".join(pg.errors)[:200])
    pg.close()


def t_share_and_stats(browser):
    site = make_site()
    srv, url = serve(site)
    ctx = browser.new_context(viewport={"width": 390, "height": 900}, accept_downloads=True)
    p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.goto(url + "index.html"); p.wait_for_timeout(700)
    p.click(".share-btn"); p.wait_for_timeout(200)
    toast = p.evaluate("document.getElementById('toast').textContent")
    check("first" in toast.lower(), "Share with no picks explains what to do", toast)
    # Open the first fight still taking picks (the default tab can be a locked
    # fight-day card, or a card that is off the schedule and takes none)
    fid = open_fight(p.evaluate(FIRST_OPEN_FIGHT_JS))["id"]; p.wait_for_timeout(150)
    p.evaluate(f"selectWinner('{fid}','A')"); p.fill("#stakeInput", "250"); p.evaluate("updatePayout()"); p.click("#placeBetBtn")
    with p.expect_download() as dl:
        p.click(".share-btn")
    path = dl.value.path()
    size = Path(path).stat().st_size if path else 0
    check(size > 15000, "Share card image is generated", f"{size} bytes")
    p.click('[data-tab="stats"]'); p.wait_for_timeout(150)
    txt = p.evaluate("document.getElementById('stats-panel').innerText")
    check("Picks made" in txt and "1" in txt, "Stats panel shows picks", txt[:120])
    check(not p.evaluate("document.body.innerText").count("MuayThaiMax"), "No fake bot leaderboard names remain", "")
    check(not errs, "No JS errors in share/stats flow", "; ".join(errs[:2]))
    ctx.close(); srv.shutdown()


def t_static_and_meta(browser):
    site = make_site(real_data=True)
    html = (site / "index.html").read_text()
    import re
    static = re.search(r'<div id="fight-cards">(.*?)</div>\s*</div>', html, re.S)
    check(static and "prediction</a>" in static.group(1), "Homepage HTML contains fights for crawlers", "")
    try:
        man = json.loads((site / "manifest.webmanifest").read_text())
        icons_ok = all((site / i["src"]).exists() for i in man["icons"])
    except Exception as e:
        man, icons_ok = None, False
    check(man and icons_ok, "Web app manifest valid and icons exist", "")
    check((site / "assets" / "og.png").exists(), "Link preview image exists", "")
    srv, url = serve(site); ctx = browser.new_context(); p = ctx.new_page()
    p.goto(url + "index.html")
    og = p.evaluate("document.querySelector('meta[property=\"og:image\"]')?.content||''")
    check(og.endswith("assets/og.png"), "Homepage advertises the preview image", og)
    ctx.close(); srv.shutdown()


def _decision_fight(site):
    """Find a finished UFC decision fight in the data, return (event name, fighter a, winner side)."""
    j = json.loads((site / "data" / "ufc_events.json").read_text())
    for e in j["events"]:
        for f in e["fights"]:
            r = f.get("result") or {}
            if r.get("method") == "Decision" and r.get("winner") in ("a", "b"):
                return e["name"], e.get("subtitle", ""), f["fighter_a"]["name"], r["winner"]
    return None


def t_scorecard_solo(browser):
    site = make_site()
    found = _decision_fight(site)
    if not check(found is not None, "Test data has a finished decision fight", "none found"):
        return
    ev_name, ev_sub, a_name, winner = found
    pg = Page(browser, site, viewport=(390, 900))
    idx = pg.js("(n)=>events.findIndex(e=>e.fights.some(f=>unesc(f.a.name)===n))", a_name)
    pg.js(f"switchEvent({idx})")
    fid = pg.js("(n)=>events[activeEventIdx].fights.find(f=>unesc(f.a.name)===n).id", a_name)
    btn = f"#scw-{fid} .sc-toggle"
    check(pg.p.locator(btn).count() == 1, "Finished fights show a 'Score this fight' button", "")
    pg.p.click(btn)
    rows = pg.p.locator(f"#scw-{fid} .sc-row").count()
    check(rows in (3, 5), "Scorecard shows one row per scheduled round", f"{rows} rows")
    # Score every round for the official LOSER -> should say "Robbery?"
    loser_pick = "b109" if winner == "a" else "a109"
    for r in range(1, rows + 1):
        pg.js(f"scorePick('{fid}',{r},'{loser_pick}')")
    txt = pg.js(f"document.getElementById('scw-{fid}').innerText")
    check("Robbery?" in txt and "Official:" in txt, "Disagreeing with the judges is called out", txt[:200])
    # flip to agree
    win_pick = "a109" if winner == "a" else "b109"
    for r in range(1, rows + 1):
        pg.js(f"scorePick('{fid}',{r},'{win_pick}')")
    txt = pg.js(f"document.getElementById('scw-{fid}').innerText")
    check("agree with the judges" in txt, "Agreeing with the judges is recognised", txt[:200])
    total = pg.js(f"myTotals(events[activeEventIdx].fights.find(f=>f.id==='{fid}'), events[activeEventIdx]).text")
    check(total.startswith(f"{10*rows}-{9*rows}") or total.startswith(f"{9*rows}-{10*rows}"), "Card totals add up like a judge's", total)
    # tapping the same pick again clears it
    pg.js(f"scorePick('{fid}',1,'{win_pick}')")
    check(pg.js(f"!cards['{fid}']['1']"), "Tapping a selected score clears it", "")
    pg.reload()
    check(pg.js(f"!!cards['{fid}'] && cards['{fid}']['2']==='{win_pick}'"), "Scorecard survives a reload", "")
    pg.p.click('[data-tab="stats"]'); pg.p.wait_for_timeout(100)
    st = pg.js("document.getElementById('stats-panel').innerText")
    check("Fights you scored" in st, "My Stats counts scored fights", st[:160])
    overflow = pg.js("document.documentElement.scrollWidth - window.innerWidth")
    check(overflow <= 1, "Scorecard fits a phone screen", f"{overflow}px overflow")
    if SHOTS:
        pg.p.click('[data-tab="fights"]'); pg.js(f"switchEvent({idx})"); pg.js(f"toggleCard('{fid}')")
        pg.p.locator(f"#scw-{fid}").scroll_into_view_if_needed(); pg.p.wait_for_timeout(150)
        pg.p.screenshot(path=str(SHOTS / "scorecard_390.png"))
    check(not pg.errors, "No JS errors while scoring", "; ".join(pg.errors[:2]))
    pg.close()


def t_scorecard_one(browser):
    def mutate(d):
        p = d / "data" / "events.json"; j = json.loads(p.read_text())
        e = j["events"][0]; e["status"] = "completed"; e["date"] = "2026-01-01"
        e["fights"][0]["result"] = {"winner": "a", "method": "Decision", "round": None}
        p.write_text(json.dumps(j))
    pg = Page(browser, make_site(mutate))
    # Find the event set up above (real finished ONE events can exist too)
    idx = pg.js("events.findIndex(e=>e.promotion==='ONE' && e.date==='2026-01-01')")
    pg.js(f"switchEvent({idx})")
    fid = pg.js("events[activeEventIdx].fights[0].id")
    pg.js(f"toggleCard('{fid}')")
    n = pg.p.locator(f"#scw-{fid} .sc-verdict .sc-btn").count()
    check(n == 6, "ONE fights get a whole-fight verdict (not rounds)", f"{n} verdict buttons")
    pg.js(f"scorePick('{fid}',0,'b3')")
    txt = pg.js(f"document.getElementById('scw-{fid}').innerText")
    check("dominant" in txt and "Robbery?" in txt, "ONE verdict compares with the official result", txt[:200])
    check(not pg.errors, "No JS errors on ONE scorecards", "; ".join(pg.errors[:2]))
    pg.close()


FAKE_SUPABASE = r"""
(() => {
  const st = window.__fake = { session:null, cb:null, pwUsers:{}, authCalls:[], accounts:{}, profiles:{}, picks:[], calls:[], scores:[],
                               summary:[], verdicts:[], leagues:[], takes:[], others:[{username:'TopDog',balance:9000,won:9,settled:12}] };
  const err = m => ({ data:null, error:{ message:m } });
  const me = () => st.session && st.session.user.id;
  function lockedFight(key){ for(const e of (typeof events!=='undefined'?events:[])) for(const f of e.fights) if(f.id===key) return [e,f]; return [null,null]; }
  const rpcs = {
    my_account(){ if(!me()) return err('sign in first'); st.accounts[me()] ??= {balance:5000,last_topup:null};
      const a=st.accounts[me()]; return {data:[{balance:a.balance, username:st.profiles[me()]||null, last_topup:a.last_topup}], error:null}; },
    set_username({p_name}){ if(!/^[A-Za-z0-9_]{3,20}$/.test(p_name)) return err('bad name');
      const login = (st.session.user.email||'').endsWith('@users.pickafight.now') ? st.session.user.email.split('@')[0] : null;
      if(login && login!==p_name.toLowerCase()) return err('Password accounts keep the username they signed up with');
      if(p_name.toLowerCase()==='taken_name') return err('That username is taken'); st.profiles[me()]=p_name; return {data:p_name,error:null}; },
    username_available({p_name}){ const n=p_name.toLowerCase();
      return {data: n!=='taken_name' && !Object.values(st.profiles).some(u=>u.toLowerCase()===n) && !st.pwUsers[n+'@users.pickafight.now'], error:null}; },
    place_pick({p_fight,p_market,p_selection,p_stake}){
      if(!me()) return err('sign in first'); const [e,f]=lockedFight(p_fight);
      if(!f || eventLocked(e)) return err('Betting is closed for this fight');
      const a=st.accounts[me()]; if(p_stake>a.balance) return err('Not enough Chang');
      const odds = p_market==='winner' ? (p_selection==='a'?f.oddsA:f.oddsB) : 1.9;
      a.balance-=p_stake; st.picks.push({id:st.picks.length+1,user:me(),fight_key:p_fight,market:p_market,selection:p_selection,odds,stake:p_stake,status:'pending',payout:0,created_at:new Date().toISOString()});
      return {data:[{pick_id:st.picks.length,balance:a.balance,odds}],error:null}; },
    claim_topup(){ const a=st.accounts[me()]; if(a.balance>=300) return err('No top-up available right now'); a.balance+=300; return {data:a.balance,error:null}; },
    leaderboard(){ const rows=[...st.others]; for(const [id,u] of Object.entries(st.profiles)) rows.push({username:u,balance:st.accounts[id]?.balance??5000,won:0,settled:0});
      rows.sort((x,y)=>y.balance-x.balance); return {data:rows,error:null}; },
    submit_score(args){ if(!me()) return err('sign in first'); st.scores.push(args); return {data:null,error:null}; },
    score_summary(){ return {data:st.summary,error:null}; },
    my_leagues(){ return {data: st.leagues.filter(l=>l.members.includes(me())).map(l=>({league_id:l.id,name:l.name,code:l.code,members:l.members.length,is_owner:l.owner===me()})), error:null}; },
    create_league({p_name}){ if(!me()) return err('sign in first'); if((p_name||'').trim().length<3) return err('League names are 3-30 characters');
      const l={id:'L'+(st.leagues.length+1), name:p_name.trim(), code:'ABC'+(234+st.leagues.length), owner:me(), members:[me()]}; st.leagues.push(l);
      return {data:[{league_id:l.id, code:l.code}], error:null}; },
    join_league({p_code}){ const l=st.leagues.find(x=>x.code===String(p_code).toUpperCase()); if(!l) return err('No league with that code');
      if(!l.members.includes(me())) l.members.push(me()); return {data:[{league_id:l.id,name:l.name}],error:null}; },
    leave_league({p_league}){ const l=st.leagues.find(x=>x.id===p_league); if(l) l.members=l.members.filter(m=>m!==me()); return {data:null,error:null}; },
    league_table({p_league,p_period}){ const l=st.leagues.find(x=>x.id===p_league); if(!l||!l.members.includes(me())) return err('Join this league to see its table');
      st.lastPeriod=p_period; return {data:l.members.map((m,i)=>({username:st.profiles[m]||('player'+i), profit:i?-150:420, won:i?0:2, settled:i?1:3})),error:null}; },
    post_take({p_fight,p_side,p_body}){ if(!me()) return err('sign in first'); if(!st.profiles[me()]) return err('Pick a username first');
      const [e,f]=lockedFight(p_fight); if(!f||eventLocked(e)) return err('Takes close when the event starts');
      if(/https?:\/\//.test(p_body)) return err('No links in takes');
      const ex=st.takes.find(t=>t.user===me()&&t.fight_key===p_fight);
      if(ex){ ex.side=p_side; ex.body=p_body; ex.votes=[]; } else st.takes.push({id:st.takes.length+1,user:me(),fight_key:p_fight,side:p_side,body:p_body,status:'open',votes:[]});
      return {data:1,error:null}; },
    fight_takes({p_fights}){ return {data: st.takes.filter(t=>p_fights.includes(t.fight_key)).map(t=>({id:t.id,fight_key:t.fight_key,username:st.profiles[t.user]||t.user,
      side:t.side,body:t.body,status:t.status,votes:t.votes.length,voted:t.votes.includes(me()),mine:t.user===me(),created_at:''})).sort((a,b)=>b.votes-a.votes), error:null}; },
    vote_take({p_take,p_up}){ const t=st.takes.find(x=>x.id===p_take); if(t.user===me()) return err('You cannot vote on your own take');
      t.votes=t.votes.filter(v=>v!==me()); if(p_up) t.votes.push(me()); return {data:null,error:null}; },
    delete_take({p_take}){ st.takes=st.takes.filter(t=>!(t.id===p_take&&t.user===me())); return {data:null,error:null}; },
    report_take({p_take}){ st.reports=(st.reports||[]).concat([p_take]); return {data:null,error:null}; },
    fan_verdicts(){ return {data:st.verdicts,error:null}; },
  };
  window.__PAF_SUPABASE__ = {
    rpc: async (name,args) => { st.calls.push([name,args]); return rpcs[name] ? rpcs[name](args||{}) : err('no such function'); },
    // the site reads a player's picks newest first, a page at a time (.range)
    from: (table) => { const mine = () => st.picks.filter(p=>p.user===me()).slice().reverse();
      const q = { select(){return q;}, order(){return q;}, limit(){ return Promise.resolve({data: mine(), error:null}); },
                  range(a,b){ return Promise.resolve({data: mine().slice(a, b+1), error:null}); } }; return q; },
    auth: {
      getSession: async () => ({ data:{ session: st.session } }),
      onAuthStateChange: (cb) => { st.cb = cb; return { data:{ subscription:{ unsubscribe(){} } } }; },
      signInWithOAuth: async ({provider}) => { st.provider=provider; st.session={ user:{ id:'user-'+provider } }; setTimeout(()=>st.cb && st.cb('SIGNED_IN', st.session), 0); return {error:null}; },
      signUp: async ({email,password,options}) => { st.authCalls.push(['signUp',email,!!options?.captchaToken]);
        if(st.pwUsers[email]) return {data:{session:null}, error:{message:'User already registered'}};
        st.pwUsers[email]={password, id:'pw-'+email.split('@')[0]}; st.session={ user:{ id:st.pwUsers[email].id, email } };
        setTimeout(()=>st.cb && st.cb('SIGNED_IN', st.session), 0); return {data:{session:st.session}, error:null}; },
      signInWithPassword: async ({email,password,options}) => { st.authCalls.push(['signIn',email,!!options?.captchaToken]);
        const u=st.pwUsers[email]; if(!u || u.password!==password) return {data:{session:null}, error:{message:'Invalid login credentials'}};
        st.session={ user:{ id:u.id, email } }; setTimeout(()=>st.cb && st.cb('SIGNED_IN', st.session), 0); return {data:{session:st.session}, error:null}; },
      signOut: async () => { st.session=null; setTimeout(()=>st.cb && st.cb('SIGNED_OUT', null), 0); return {error:null}; },
    },
  };
})();
"""


def with_db(site, providers=("google", "discord"), captcha=None):
    """Point the page at the fake database, whatever site_config.json says
    (the real config may already hold the live Supabase URL)."""
    html = (site / "index.html").read_text()
    cfg = {"url": "https://fake-db.test", "key": "sb_publishable_test", "providers": list(providers)}
    if captcha:
        cfg["captcha"] = captcha
    fake = json.dumps(cfg)
    html, n = re.subn(r"const DB = (?:null|\{[^\n]*?\});", "const DB = " + fake + ";", html, count=1)
    assert n == 1, "with_db: couldn't find the DB line in index.html"
    assert "supabase.co" not in html.split("const DB = ", 1)[1].split("\n", 1)[0]
    (site / "index.html").write_text(html)
    return site


def t_one_country(browser):
    """ONE flags come from the profile's Country field only (not bios or the language menu)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scraper"))
    from bs4 import BeautifulSoup
    import scrape
    lang_menu = '<li class="lang-item with-flag with-flag-id">INDONESIA</li><li class="lang-item">ไทย Thailand</li>'
    def page(country_html, bio):
        return BeautifulSoup(f'<html><head><meta name="description" content="{bio}"></head><body>{lang_menu}'
                             f'<div class="mt-4 attributes"><div class="attr"><h5 class="title">Height</h5><div class="value">175 CM</div></div>'
                             f'{country_html}</div></body></html>', "html.parser")
    attr = lambda code, name: (f'<div class="attr"><h5 class="title">Country</h5><div class="value">'
                               f'<a href="https://www.onefc.com/athletes/country/{code}/">{name}</a></div></div>')
    gabriel = page(attr("br", "Brazil"), "Lucas Gabriel originally hails from Brazil but has since moved to Phuket, Thailand")
    check(scrape.extract_country(gabriel) == ("Brazil", "🇧🇷"), "Brazilian who trains in Thailand gets 🇧🇷, not 🇹🇭", str(scrape.extract_country(gabriel)))
    laos = page(attr("la", "Laos"), "Muay Thai star from the north")
    check(scrape.extract_country(laos) == ("Laos", "🇱🇦"), "country missing from our list still gets a flag (Laos 🇱🇦)", str(scrape.extract_country(laos)))
    uz = page(attr("uz", "Uzbekistan"), "Magomed Magomedov")
    check(scrape.extract_country(uz)[1] == "🇺🇿", "Uzbekistan 🇺🇿 (was wrongly 🇮🇩 from the language menu)", str(scrape.extract_country(uz)))
    none = page("", "Fights out of Bangkok, Thailand")
    check(scrape.extract_country(none) == ("", ""), "no Country field = no flag (never a guess)", str(scrape.extract_country(none)))
    check(scrape.flag_from_code("kr") == "🇰🇷" and scrape.flag_from_code("x") == "", "flag_from_code builds flags from 2-letter codes", "")


def t_sign_in_providers(browser):
    site = with_db(make_site(), providers=("google",))
    p = browser.new_page()
    p.goto((site / "index.html").as_uri()); p.wait_for_timeout(800)
    check(p.locator("#signinModal .oauth-btn.google").count() == 1 and p.locator("#signinModal .oauth-btn.discord").count() == 0,
          "sign_in_providers=google hides the Discord button", "")
    p.close()


def t_scorecard_community(browser):
    site = with_db(make_site())
    found = _decision_fight(site)
    if not found:
        return
    _, _, a_name, winner = found
    srv, url = serve(site)
    ctx = browser.new_context(viewport={"width": 390, "height": 900}); p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.add_init_script(FAKE_SUPABASE)
    p.goto(url + "index.html"); p.wait_for_timeout(600)
    idx = p.evaluate("(n)=>events.findIndex(e=>e.fights.some(f=>unesc(f.a.name)===n))", a_name)
    fid = p.evaluate(f"(n)=>events[{idx}].fights.find(f=>unesc(f.a.name)===n).id", a_name)
    loser_r1 = "b109" if winner == "a" else "a109"
    win_r1 = "a109" if winner == "a" else "b109"
    loser = "b" if winner == "a" else "a"
    p.evaluate(f"""()=>{{ __fake.summary=[{{fight_key:'{fid}',round:1,pick:'{loser_r1}',n:14}},{{fight_key:'{fid}',round:1,pick:'{win_r1}',n:4}}];
                       __fake.verdicts=[{{fight_key:'{fid}',winner:'{loser}',n:15}},{{fight_key:'{fid}',winner:'{winner}',n:3}}]; }}""")
    p.evaluate(f"switchEvent({idx})"); p.evaluate("loadCommunity(events[activeEventIdx], true)"); p.wait_for_timeout(400)
    badge = p.evaluate(f"document.querySelector('#fight-{fid} .fan-badge')?.innerText||''")
    check("robbery" in badge.lower(), "Robbery badge appears when most fans disagree with a decision", badge or "no badge")
    p.evaluate(f"toggleCard('{fid}')")
    txt = p.evaluate(f"document.getElementById('scw-{fid}').innerText")
    check("Fans:" in txt and "83%" in txt and "18 cards" in txt, "Scorecard shows fan consensus and card count", txt[:220])
    check(p.locator(f"#scw-{fid} .sc-fans").count() >= 1, "Per-round fan split bars render", "")
    p.evaluate(f"scorePick('{fid}',2,'a109')"); p.wait_for_timeout(200)
    check(not p.evaluate("__fake.calls.some(c=>c[0]==='submit_score')"), "Guests' scorecards stay local (no fan vote without sign-in)", "")
    p.evaluate("signIn('google')"); p.wait_for_timeout(500)
    p.evaluate("closeModal('usernameModal')")
    p.evaluate(f"scorePick('{fid}',3,'b109')"); p.wait_for_timeout(300)
    sub = p.evaluate("__fake.calls.filter(c=>c[0]==='submit_score').map(c=>c[1])")
    check(bool(sub) and sub[-1] == {"p_fight": fid, "p_round": 3, "p_pick": "b109"}, "Signed-in scorecards go to the fan vote", str(sub[-1:]))
    check(not errs, "No JS errors with community data", "; ".join(errs[:2]))
    ctx.close(); srv.shutdown()


def t_password_accounts(browser):
    site = with_db(make_site(), providers=("google", "discord", "password"))
    srv, url = serve(site)
    ctx = browser.new_context(viewport={"width": 390, "height": 900}); p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.add_init_script(FAKE_SUPABASE)
    p.goto(url + "index.html"); p.wait_for_timeout(700)
    p.click("#authBtn"); p.wait_for_timeout(100)
    check(p.is_visible("#pwUser") and p.is_visible("#pwPass"), "Username + password form shows when 'password' is enabled", "")
    def submit(mode, name, pw):
        p.fill("#pwUser", name); p.fill("#pwPass", pw); p.click("#pwSignup" if mode == "signup" else "#pwSignin"); p.wait_for_timeout(500)
        return p.inner_text("#pwErr")
    check("3–20" in submit("signup", "x!", "longenough"), "Bad usernames are rejected before anything is sent", "")
    check("8 characters" in submit("signup", "RoundOne", "short"), "Short passwords are rejected", "")
    check("taken" in submit("signup", "taken_name", "longenough1"), "Sign-up checks the username is free first", p.inner_text("#pwErr"))
    check(p.evaluate("__fake.authCalls.length") == 0, "Nothing reaches the auth server for invalid sign-ups", str(p.evaluate("__fake.authCalls")))
    submit("signup", "RoundOne", "longenough1")
    check(p.evaluate("__fake.authCalls[0]") == ["signUp", "roundone@users.pickafight.now", False], "Sign-up uses the hidden login address (lower-cased)", str(p.evaluate("__fake.authCalls")))
    check(p.inner_text("#authBtn") == "RoundOne" and not p.evaluate("document.getElementById('usernameModal').classList.contains('open')"),
          "New password account gets its username straight away (no name picker)", p.inner_text("#authBtn"))
    check(p.evaluate("__fake.profiles['pw-roundone']") == "RoundOne", "Username saved with the case the player typed", str(p.evaluate("__fake.profiles")))
    p.click("#authBtn"); p.wait_for_timeout(100)
    check(not p.is_visible("#changeNameBtn"), "Password accounts can't change their name (it's their login)", "")
    p.click("#accountModal .oauth-btn >> text=Sign out"); p.wait_for_timeout(400)
    p.click("#authBtn"); p.wait_for_timeout(100)
    check("Wrong username or password" in submit("signin", "RoundOne", "wrongpassword"), "Wrong password shows a clear error", p.inner_text("#pwErr"))
    check("taken" in submit("signup", "roundone", "longenough1"), "Same name in other case can't be registered twice", p.inner_text("#pwErr"))
    submit("signin", "ROUNDONE", "longenough1")
    check(p.inner_text("#authBtn") == "RoundOne", "Sign-in works and ignores username case", p.inner_text("#authBtn"))
    check(p.evaluate("document.getElementById('pwPass').value") == "", "Password field is cleared after signing in", "")
    check(not errs, "No JS errors in the password flow", str(errs[:3]))
    ctx.close(); srv.shutdown()


def t_accounts(browser):
    site = with_db(make_site())
    srv, url = serve(site)
    ctx = browser.new_context(viewport={"width": 390, "height": 900}); p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.add_init_script(FAKE_SUPABASE)
    p.goto(url + "index.html"); p.wait_for_timeout(700)
    check(p.is_visible("#authBtn") and p.inner_text("#authBtn") == "Sign in", "Sign-in button shows when the database is connected", "")
    # guest makes an open pick
    # Needs an open event with 2+ fights that take picks (a second pick is
    # placed below); real cards are sometimes announced with just one bout,
    # and a bout that is off its card or cancelled takes none.
    fid, fid2 = open_fight(p.evaluate(TWO_OPEN_FIGHTS_JS), need=2)
    p.evaluate(f"selectWinner('{fid}','A')"); p.fill("#stakeInput", "200"); p.evaluate("updatePayout()"); p.click("#placeBetBtn"); p.wait_for_timeout(100)
    check(p.evaluate("balance") == 4800 and p.evaluate("bets.length") == 1, "Guest pick works before signing in", "")
    # sign in
    p.click("#authBtn"); p.wait_for_timeout(100)
    check(p.evaluate("document.getElementById('signinModal').classList.contains('open')"), "Sign-in sheet opens with Google + Discord", "")
    check(p.locator(".oauth-btn.google").count() == 1 and p.locator(".oauth-btn.discord").count() == 1, "Both Google and Discord buttons present", "")
    p.click(".oauth-btn.discord"); p.wait_for_timeout(600)
    check(p.evaluate("__fake.provider") == "discord", "Discord sign-in is requested", "")
    check(p.evaluate("document.getElementById('usernameModal').classList.contains('open')"), "New players are asked to pick a username", "")
    p.fill("#usernameInput", "ab"); p.click("#usernameModal .oauth-btn"); p.wait_for_timeout(100)
    check("3–20" in p.inner_text("#usernameErr"), "Too-short usernames are rejected", p.inner_text("#usernameErr"))
    p.fill("#usernameInput", "taken_name"); p.click("#usernameModal .oauth-btn"); p.wait_for_timeout(150)
    check("taken" in p.inner_text("#usernameErr"), "Taken usernames are rejected", p.inner_text("#usernameErr"))
    p.fill("#usernameInput", "LegKickLarry"); p.click("#usernameModal .oauth-btn"); p.wait_for_timeout(150)
    check(p.inner_text("#authBtn") == "LegKickLarry" and "LegKickLarry" in p.inner_text("#connectText"), "Username shows in the header once set", p.inner_text("#authBtn"))
    moved = p.evaluate("__fake.picks.filter(x=>x.user==='user-discord').length")
    check(moved == 1 and p.evaluate("balance") == 4800, "Guest's open pick moves to the new account", f"server picks {moved}, balance {p.evaluate('balance')}")
    # server pick via the UI + double-submit guard
    p.evaluate(f"selectWinner('{fid2}','B')"); p.fill("#stakeInput", "300"); p.evaluate("updatePayout()")
    p.evaluate("placeBet(); placeBet();"); p.wait_for_timeout(400)
    n = p.evaluate("__fake.picks.filter(x=>x.user==='user-discord').length")
    check(n == 2 and p.evaluate("balance") == 4500, "Signed-in picks are placed on the server (once)", f"{n} picks, balance {p.evaluate('balance')}")
    p.click('[data-tab="mybets"]'); p.wait_for_timeout(150)
    check(p.locator(".bet-history-card").count() == 2, "My Picks shows the account's picks", "")
    p.click('[data-tab="stats"]'); p.wait_for_timeout(300)
    lb = p.evaluate("document.getElementById('lb-panel').innerText")
    check("TopDog" in lb and "LegKickLarry" in lb and p.locator(".lb-row.me").count() == 1, "Leaderboard shows real usernames, you highlighted", lb[:120])
    # sign out -> guest restored (moved pick refunded on guest side)
    p.evaluate("signOut()"); p.wait_for_timeout(400)
    check(p.inner_text("#authBtn") == "Sign in" and p.evaluate("balance") == 5000 and p.evaluate("bets.length") == 0,
          "Signing out returns to guest mode cleanly", f"balance {p.evaluate('balance')}, bets {p.evaluate('bets.length')}")
    # sign back in: no duplicate carry-over
    p.evaluate("signIn('discord')"); p.wait_for_timeout(500)
    n2 = p.evaluate("__fake.picks.filter(x=>x.user==='user-discord').length")
    check(n2 == 2, "Signing in again doesn't duplicate moved picks", f"{n2} picks")
    overflow = p.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    check(overflow <= 1, "Header with sign-in fits a phone screen", f"{overflow}px")
    if SHOTS:
        p.click('[data-tab="fights"]'); p.evaluate("window.scrollTo(0,0)"); p.screenshot(path=str(SHOTS / "signed_in_390.png"))
        p.evaluate("signOut()"); p.wait_for_timeout(300); p.evaluate("openModal('signinModal')"); p.screenshot(path=str(SHOTS / "signin_390.png"))
    check(not errs, "No JS errors in the account flow", "; ".join(errs[:2]))
    ctx.close(); srv.shutdown()


def _signed_in_page(browser, site, viewport=(390, 900), path="index.html", provider="google", name="LegKickLarry"):
    srv, url = serve(site)
    ctx = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]})
    p = ctx.new_page(); errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.on("dialog", lambda d: d.accept())
    p.add_init_script(FAKE_SUPABASE)
    p.goto(url + path); p.wait_for_timeout(600)
    if provider:
        p.evaluate(f"signIn('{provider}')"); p.wait_for_timeout(400)
        p.fill("#usernameInput", name); p.click("#usernameModal .oauth-btn"); p.wait_for_timeout(250)
    return srv, ctx, p, errs, url


def t_leagues(browser):
    site = with_db(make_site())
    srv, ctx, p, errs, url = _signed_in_page(browser, site)
    check(p.is_visible("#leaguesTabBtn"), "Leagues tab appears when accounts are on", "")
    p.click('[data-tab="leagues"]'); p.wait_for_timeout(200)
    check("not in a league yet" in p.inner_text("#leagues-panel"), "Empty state invites you to start or join", "")
    p.fill("#lgName", "Fight Club"); p.click(".lg-forms .oauth-btn.primary"); p.wait_for_timeout(300)
    txt = p.inner_text("#leagues-panel")
    check("Fight Club" in txt and "ABC234" in txt and "LegKickLarry" in txt, "Creating a league shows its code and table", txt[:160])
    check(p.locator("#lg-table .lb-row.me").count() == 1 and "+420 Chang" in txt, "Standings show profit with you highlighted", "")
    p.click(".lg-period button:nth-child(2)"); p.wait_for_timeout(250)
    check(p.evaluate("__fake.lastPeriod") == "all", "All-time toggle asks for all-time standings", "")
    check(p.evaluate("inviteLink('ABC234')").endswith("?join=ABC234"), "Invite links carry the league code", "")
    p.fill("#lgCode", "ZZZZZZ"); p.click(".lg-forms .lg-row:nth-child(2) .oauth-btn"); p.wait_for_timeout(250)
    check("No league" in p.inner_text("#toast"), "Bad invite codes are rejected politely", p.inner_text("#toast"))
    overflow = p.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    check(overflow <= 1, "Leagues tab fits a phone screen", f"{overflow}px")
    if SHOTS:
        p.screenshot(path=str(SHOTS / "leagues_390.png"))
    check(not errs, "No JS errors in leagues", "; ".join(errs[:2]))
    ctx.close(); srv.shutdown()
    # invite link while signed out -> sign in -> auto-joined
    srv, ctx, p, errs, url = _signed_in_page(browser, site, path="index.html?join=abc234", provider=None)
    p.evaluate("__fake.leagues.push({id:'L9',name:'Friends League',code:'ABC234',owner:'x',members:['x']}); __fake.profiles.x='Owner'")
    check("join=" not in p.url, "Invite code is tidied out of the address bar", p.url)
    p.click('[data-tab="leagues"]'); p.wait_for_timeout(150)
    check("invited" in p.inner_text("#leagues-panel"), "Signed-out visitors see they were invited", p.inner_text("#leagues-panel")[:100])
    p.evaluate("signIn('discord')"); p.wait_for_timeout(400)
    p.fill("#usernameInput", "NewFriend"); p.click("#usernameModal .oauth-btn"); p.wait_for_timeout(400)
    joined = p.evaluate("__fake.leagues.find(l=>l.code==='ABC234').members.includes('user-discord')")
    check(joined and p.evaluate("document.getElementById('tab-leagues').style.display") == "", "Invite link auto-joins after sign-in", f"joined={joined}")
    check(not errs, "No JS errors in invite flow", "; ".join(errs[:2]))
    ctx.close(); srv.shutdown()


def t_hot_takes(browser):
    site = with_db(make_site())
    srv, ctx, p, errs, url = _signed_in_page(browser, site, provider=None)
    # A fight that is still open: takes are closed on a bout with a result,
    # and a cancelled bout can be the first of an event that hasn't started
    found = open_fight(p.evaluate(FIRST_OPEN_FIGHT_JS))
    idx, fid = found["ev"], found["id"]
    p.evaluate(f"toggleTakes('{fid}')")
    check("Sign in" in p.inner_text(f"#tk-{fid}"), "Guests are invited to sign in to post a take", "")
    p.evaluate("signIn('google')"); p.wait_for_timeout(400); p.fill("#usernameInput", "HotTaker"); p.click("#usernameModal .oauth-btn"); p.wait_for_timeout(250)
    p.evaluate(f"switchEvent({idx})")
    if not p.evaluate(f"takesOpen.has('{fid}')"): p.evaluate(f"toggleTakes('{fid}')")
    p.fill(f"#tkText-{fid}", "He folds the second it hits the mat"); p.click(f"#tk-{fid} .tk-form .oauth-btn"); p.wait_for_timeout(200)
    check("backing" in p.inner_text("#toast"), "A take needs a side first", p.inner_text("#toast"))
    p.click(f"#tk-{fid} .tk-sides .sc-btn.b")
    check(p.input_value(f"#tkText-{fid}") == "He folds the second it hits the mat", "Picking a side keeps what you typed", "")
    p.click(f"#tk-{fid} .tk-form .oauth-btn"); p.wait_for_timeout(300)
    txt = p.inner_text(f"#tk-{fid}")
    check("HotTaker" in txt and "He folds" in txt and "Update take" in txt, "Posting a take shows it on the fight", txt[:160])
    check(p.locator(f"#tk-{fid} .tk-vote[disabled]").count() == 1, "You can't upvote your own take", "")
    # someone else's take: vote + report
    p.evaluate(f"__fake.profiles.rival='Rival'; __fake.takes.push({{id:99,user:'rival',fight_key:'{fid}',side:'a',body:'Easy work for the favourite',status:'open',votes:[]}}); loadTakes(events[activeEventIdx], true)")
    p.wait_for_timeout(250)
    p.click(f"#tk-{fid} .tk-item:has-text('Easy work') .tk-vote"); p.wait_for_timeout(300)
    check(p.evaluate("__fake.takes.find(t=>t.id===99).votes.length") == 1, "Upvoting someone's take counts", "")
    p.click(f"#tk-{fid} .tk-item:has-text('Easy work') .tk-link"); p.wait_for_timeout(200)
    check(p.evaluate("(__fake.reports||[]).includes(99)"), "Reporting a take sends a report", "")
    # links blocked
    p.fill(f"#tkText-{fid}", "see https://spam.example"); p.click(f"#tk-{fid} .tk-form .oauth-btn"); p.wait_for_timeout(200)
    check("links" in p.inner_text("#toast").lower(), "Links in takes are refused", p.inner_text("#toast"))
    # XSS in a take body
    p.evaluate(f"__fake.takes.push({{id:77,user:'rival',fight_key:'{fid}',side:'b',body:'<img src=x onerror=window.__tkx=1>',status:'open',votes:[]}}); loadTakes(events[activeEventIdx], true)")
    p.wait_for_timeout(300)
    check(not p.evaluate("window.__tkx"), "Take text can't inject code", "")
    # reckoning: event over, take graded
    p.evaluate(f"__fake.takes.forEach(t=>{{ if(t.fight_key==='{fid}') t.status = t.side==='a'?'aged_well':'aged_badly'; }}); events[activeEventIdx].status='completed'; loadTakes(events[activeEventIdx], true)")
    p.wait_for_timeout(300)
    txt = p.inner_text(f"#tk-{fid}")
    check("Aged well" in txt and "Aged badly" in txt and "Update take" not in txt, "After the fight, takes are graded and closed", txt[:200])
    if SHOTS:
        p.locator(f"#tk-{fid}").scroll_into_view_if_needed(); p.screenshot(path=str(SHOTS / "takes_390.png"))
    check(not errs, "No JS errors in hot takes", "; ".join(errs[:2]))
    ctx.close(); srv.shutdown()


def t_third_party_stubbed(browser):
    """Turnstile + Analytics are served by stand-ins, never the real servers.
    The real Turnstile answers 400 on 127.0.0.1 (its key only allows
    pickafight.now), which failed every CI site test from Nov 5 to Nov 6."""
    pg = Page(browser, make_site())
    got = pg.js("loadScript('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit')"
                ".then(() => typeof window.turnstile.render).catch(e => 'failed')")
    check(got == "function", "Turnstile script is served by the test stand-in", got)
    got = pg.js("loadScript('https://www.googletagmanager.com/gtag/js?id=G-TEST').then(() => 'ok').catch(e => 'failed')")
    check(got == "ok", "Analytics script is served by the test stand-in", got)
    check(not pg.errors, "No JS errors with the live site config", "; ".join(pg.errors)[:300])
    pg.close()


def t_badges(browser):
    now = int(time.time() * 1000)
    bets = [{"fightId": "x", "type": "method", "pick": "KO/TKO", "odds": 2.8, "stake": 10, "payout": 28, "result": "won", "time": now + i} for i in range(3)]
    bets += [{"fightId": "x", "type": "winner", "pick": "Dog", "odds": 3.1, "stake": 10, "payout": 31, "result": "won", "time": now + 10 + i} for i in range(3)]
    bets += [{"fightId": "x", "type": "round", "pick": "Rd 2", "odds": 3.5, "stake": 10, "payout": 35, "result": "lost", "time": now + 20}]
    pg = Page(browser, make_site(), storage=json.dumps({"balance": 5000, "bets": bets}))
    pg.p.click('[data-tab="stats"]'); pg.p.wait_for_timeout(150)
    earned = pg.js("[...document.querySelectorAll('.badge.earned .badge-name')].map(e=>e.textContent)")
    check(set(earned) >= {"First Blood", "KO Artist", "Upset Whisperer", "Hot Streak"} and "Called the Round" not in earned,
          "Badges are earned from real pick history", str(earned))
    locked = pg.js("document.querySelector('.badge:not(.earned) .badge-desc')?.textContent||''")
    check(bool(locked), "Locked badges show progress hints", locked)
    check(pg.p.locator(".badge").count() == 8, "All 8 badges listed", "")
    check(not pg.errors, "No JS errors in badges", "; ".join(pg.errors[:2]))
    pg.close()


def t_secret_key_guard(browser):
    sys.path.insert(0, str(REPO / "scraper"))
    import site_config
    bad = []
    for key in ["sb_secret_abc123", "random-string", "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.x"]:
        try:
            site_config.db_api({"database_url": "https://x.supabase.co", "database_publishable_key": key})
            bad.append(key[:12])
        except SystemExit:
            pass
    ok_pub = site_config.db_api({"database_url": "https://x.supabase.co", "database_publishable_key": "sb_publishable_ok"})
    check(not bad and ok_pub, "Build refuses secret database keys, accepts publishable", f"accepted: {bad}")


def main():
    tests = [t_load_and_render, t_stakes, t_double_submit, t_topup, t_corrupt_storage, t_stale_event,
             t_payout_consistency, t_cancelled_bout, t_missing_data, t_hostile_names, t_scale, t_mobile, t_pages_links,
             t_odds, t_share_and_stats, t_static_and_meta,
             t_scorecard_solo, t_scorecard_one, t_scorecard_community, t_secret_key_guard, t_sign_in_providers, t_one_country, t_password_accounts, t_accounts,
             t_leagues, t_hot_takes, t_badges, t_third_party_stubbed]
    if "--refresh-fixtures" in sys.argv:
        refresh_fixtures()
        return
    only = [a for a in sys.argv[2:] if a.startswith("t_")]
    with sync_playwright() as pw:
        browser = StubbedBrowser(pw.chromium.launch())
        for t in tests:
            if only and t.__name__ not in only:
                continue
            print(f"\n## {t.__name__}")
            try:
                t(browser)
            except NoOpenFight as none:
                if any(len(card) >= none.need for card in open_fights_by_card(REPO / "data")):
                    record("FAIL", f"{t.__name__}: the page offers no open fight",
                           "the data has fights that should take picks, but the page lets nobody pick")
                else:
                    record("WARN", f"{t.__name__} skipped", "no fight on the site takes picks right now")
            except Exception as e:
                record("FAIL", f"{t.__name__} crashed", repr(e)[:300])
        browser.close()
    fails = [r for r in RESULTS if r[0] == "FAIL"]
    warns = [r for r in RESULTS if r[0] == "WARN"]
    print(f"\n==== {len(RESULTS)-len(fails)-len(warns)} passed, {len(fails)} failed, {len(warns)} warnings ====")
    for s, n, d in fails + warns:
        print(f"  {s}: {n} — {d}")
        if s == "FAIL":
            print(f"::error title=Site test failed::{n} — {d[:300]}")
        else:   # a WARN shows on the run's summary page too, not only in the log
            print(f"::warning title=Site test warning::{n} — {d[:300]}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
