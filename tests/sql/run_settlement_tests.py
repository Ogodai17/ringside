#!/usr/bin/env python3
"""
supabase/setup.sql and supabase/oneoff/*.sql against a real PostgreSQL.

This is money logic, so nothing is simulated: every test gets its own scratch
database with the real setup.sql loaded (twice, to prove it is safe to
re-run), seeds accounts / fights / picks / takes, calls settle_all() the way
the sync job does (as service_role) and checks exact balances and statuses.

Run it:
    PAF_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres \\
        python -m pytest tests/sql/run_settlement_tests.py -q
    (or: python tests/sql/run_settlement_tests.py)

PAF_TEST_DATABASE_URL must be a superuser on a throwaway server (the tests
create and drop databases named paf_test_* and the roles anon, authenticated
and service_role). Never point it at the live Supabase project. Needs the
`psql` command, nothing else — no Python database driver.

Without PAF_TEST_DATABASE_URL or psql the tests are skipped; on CI (the Tests
workflow starts a postgres service) they fail instead, so they can't silently
stop running. `python -m pytest tests/unit` never collects this file.

What stands in for Supabase (BOOTSTRAP below): the three API roles, the
default grants Supabase gives them on everything created in `public` (so a
new function nobody remembered to lock down shows up here as callable by
anon), auth.users, and auth.uid() reading the `test.uid` setting.
"""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scraper"))
from sync_db import fight_key  # noqa: E402

SETUP_SQL = ROOT / "supabase" / "setup.sql"
COUNT_SQL = ROOT / "supabase" / "oneoff" / "2026-12-01-count-stranded-picks.sql"
REMAP_SQL = ROOT / "supabase" / "oneoff" / "2026-12-02-remap-renamed-bouts.sql"
INT_MAX = 2147483647

BOOTSTRAP = """
do $$
declare r text;
begin
  foreach r in array array['anon', 'authenticated', 'service_role'] loop
    begin
      execute format('create role %I nologin', r);
    exception when duplicate_object then null;   -- roles are shared by every database on the server
    end;
  end loop;
end $$;
alter role service_role bypassrls;
grant usage on schema public to anon, authenticated, service_role;
alter default privileges in schema public grant all on tables    to anon, authenticated, service_role;
alter default privileges in schema public grant all on functions to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;
create schema auth;
grant usage on schema auth to anon, authenticated, service_role;
create table auth.users (id uuid primary key, email text);
create function auth.uid() returns uuid language sql stable as
  $f$ select nullif(current_setting('test.uid', true), '')::uuid $f$;
"""


# ── talking to the server (psql only) ───────────────────────────────────────

class SqlError(AssertionError):
    pass


class Db:
    def __init__(self, url: str):
        self.url = url

    def _psql(self, args, stdin=None):
        return subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", self.url, *args],
                              input=stdin, capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "PGCONNECT_TIMEOUT": "10", "PGOPTIONS": "-c client_min_messages=warning"})

    def run(self, sql: str) -> str:
        """Run statements one after another; any error fails the test."""
        done = self._psql(["-f", "-"], stdin=sql)
        if done.returncode != 0:
            raise SqlError(done.stderr.strip() or done.stdout.strip())
        return done.stdout

    def error(self, sql: str) -> str:
        """Run statements that are expected to fail; returns the error text."""
        done = self._psql(["-f", "-"], stdin=sql)
        assert done.returncode != 0, f"expected an error, got: {done.stdout.strip()!r}"
        return done.stderr

    def rows(self, query: str) -> list[dict]:
        """One SELECT -> list of dicts (through json, so numbers stay numbers)."""
        out = self.run(f"\\pset tuples_only on\n\\pset format unaligned\n"
                       f"select coalesce(json_agg(_r), '[]'::json) from ({query}) _r;")
        return json.loads(out)

    def value(self, query: str):
        rows = self.rows(query)
        assert len(rows) == 1 and len(rows[0]) == 1, rows
        return next(iter(rows[0].values()))

    def returning(self, statement: str) -> int:
        """An INSERT ... RETURNING id (or any statement printing one whole number)."""
        return int(self.run(f"\\pset tuples_only on\n\\pset format unaligned\n{statement}").strip())

    def file(self, path: Path) -> list[dict]:
        """Run a .sql file exactly as written; returns what its last SELECT
        printed — what the Supabase SQL editor would show."""
        done = self._psql(["--csv", "-f", str(path)])
        if done.returncode != 0:
            raise SqlError(done.stderr.strip() or done.stdout.strip())
        return list(csv.DictReader(io.StringIO(done.stdout)))


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + name))


def _admin() -> Db:
    url = os.environ.get("PAF_TEST_DATABASE_URL", "").strip()
    problem = None
    if not url:
        problem = "PAF_TEST_DATABASE_URL is not set"
    elif not shutil.which("psql"):
        problem = "psql is not installed"
    else:
        db = Db(url)
        done = db._psql(["-c", "select 1"])
        if done.returncode != 0:
            problem = f"can't reach the test database: {done.stderr.strip()}"
    if problem:
        if os.environ.get("CI"):
            pytest.fail(f"{problem} — the settlement tests must run on CI")
        pytest.skip(f"{problem} (settlement tests need a throwaway PostgreSQL)")
    return db


@pytest.fixture(scope="session")
def template():
    """A database with the Supabase stand-ins and setup.sql loaded TWICE —
    the file's own promise is 'Safe to run again'. Each test gets a copy."""
    admin = _admin()
    name = f"paf_test_{os.getpid()}_template"
    admin.run(f'drop database if exists "{name}";\ncreate database "{name}";')
    db = Db(_with_database(admin.url, name))
    try:
        db.run(BOOTSTRAP)
        db.file(SETUP_SQL)
        db.file(SETUP_SQL)
        yield admin, name
    finally:
        admin.run(f'drop database if exists "{name}";')


@pytest.fixture
def w(template, request):
    """A fresh world: an empty copy of the template database."""
    admin, template_name = template
    name = f"paf_test_{os.getpid()}_{abs(hash(request.node.nodeid)) % 10**10}"
    admin.run(f'drop database if exists "{name}";\ncreate database "{name}" template "{template_name}";')
    try:
        yield World(Db(_with_database(admin.url, name)))
    finally:
        admin.run(f'drop database if exists "{name}";')


# ── seeding ─────────────────────────────────────────────────────────────────

def uid(n: int) -> str:
    return f"00000000-0000-0000-0000-{n:012d}"


def lit(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


CARD = "ONE Test Night"


class World:
    def __init__(self, db: Db):
        self.db = db
        # One "now" for everything a test seeds, so two fights given the same
        # `starts` always land on the same card date (even at midnight UTC).
        # settle_all() uses the server's real clock, a moment later.
        self.now = db.value("select now()")

    def at(self, when) -> str:
        """'-4 days' -> SQL for four days ago; 'now' -> the test's now; None -> null."""
        if when is None:
            return "null"
        if when == "now":
            when = "0 days"
        assert re.fullmatch(r"[+-]?\d+ (minute|hour|day)s?", when), when
        return f"(timestamptz '{self.now}' + interval '{when}')"

    def player(self, n: int, balance: int = 5000, username: str | None = None):
        self.db.run(f"insert into auth.users (id) values ('{uid(n)}');\n"
                    f"insert into public.accounts (user_id, balance) values ('{uid(n)}', {balance});"
                    + (f"\ninsert into public.profiles (id, username) values ('{uid(n)}', {lit(username)});" if username else ""))
        return n

    def fight(self, key: str, *, starts="-1 day", seen="now", promotion="ONE", event=CARD,
              a="Red Corner", b="Blue Corner", odds=(1.80, 2.10), rounds=3, discipline="mma",
              winner=None, method=None, rnd=None, finish=None, starts_at_known=True):
        """starts / seen: '-4 days', 'now', or None. The card's date is the
        (UTC) day of `starts`, so two fights with the same `starts` share a card.
        starts_at_known=False stores only the date, as very old rows might."""
        date_sql = f"({self.at(starts)} at time zone 'UTC')::date" if starts is not None else "null"
        starts_sql = self.at(starts) if starts_at_known else "null"
        self.db.run(
            "insert into public.fights (fight_key, promotion, event_name, event_date, starts_at, fighter_a, fighter_b,"
            " discipline, rounds, odds_a, odds_b, result_winner, result_method, result_round, result_finish, last_seen_at)"
            f" values ({lit(key)}, {lit(promotion)}, {lit(event)}, {date_sql}, {starts_sql}, {lit(a)}, {lit(b)},"
            f" {lit(discipline)}, {rounds}, {odds[0]}, {odds[1]}, {lit(winner)}, {lit(method)}, {lit(rnd)}, {lit(finish)}, {self.at(seen)});")
        return key

    def pick(self, player: int, key: str, market: str, selection: str, stake: int = 100,
             odds: float = 2.00, made="-2 days") -> int:
        """A pending pick, as place_pick() leaves it (the stake is NOT taken
        from the balance here: give player() the balance after staking)."""
        return self.db.returning(
            "insert into public.picks (user_id, fight_key, market, selection, odds, stake, created_at)"
            f" values ('{uid(player)}', {lit(key)}, {lit(market)}, {lit(selection)}, {odds}, {stake}, {self.at(made)})"
            " returning id;")

    def take(self, player: int, key: str, side: str = "a", made="-2 days", body="a take") -> int:
        return self.db.returning(
            "insert into public.takes (user_id, fight_key, side, body, created_at)"
            f" values ('{uid(player)}', {lit(key)}, {lit(side)}, {lit(body)}, {self.at(made)}) returning id;")

    def settle(self) -> int:
        """settle_all() exactly as the sync job calls it."""
        return self.db.returning("set role service_role;\nselect public.settle_all();")

    def balance(self, player: int) -> int:
        return self.db.value(f"select balance from public.accounts where user_id = '{uid(player)}'")

    def state(self, pick_id: int) -> tuple:
        r = self.db.rows(f"select status, payout, settled_at is not null as stamped from public.picks where id = {pick_id}")[0]
        return r["status"], r["payout"], r["stamped"]

    def take_status(self, take_id: int) -> str:
        return self.db.value(f"select status from public.takes where id = {take_id}")

    def everything(self):
        """Every row settlement can touch — for 'nothing changed' checks."""
        return (self.db.rows("select id, fight_key, market, selection, status, payout, settled_at from public.picks order by id"),
                self.db.rows("select user_id, balance from public.accounts order by user_id"),
                self.db.rows("select id, fight_key, side, status from public.takes order by id"),
                self.db.rows("select fight_key, round, user_id, pick from public.fan_scores order by 1, 2, 3"),
                self.db.rows("select * from public.fights order by fight_key"))


PENDING = ("pending", 0, False)


def refunded(stake):
    return ("void", stake, True)


def won(amount):
    return ("won", amount, True)


LOST = ("lost", 0, True)


# ── setup.sql itself ────────────────────────────────────────────────────────

def test_setup_loads_twice_and_adds_last_seen_at(w):
    col = w.db.rows("select data_type, is_nullable from information_schema.columns "
                    "where table_schema = 'public' and table_name = 'fights' and column_name = 'last_seen_at'")
    assert col == [{"data_type": "timestamp with time zone", "is_nullable": "YES"}]


def test_setup_adds_the_column_to_a_database_from_before_it_existed(w):
    """The owner's real database: fights exists without last_seen_at, with rows."""
    w.fight("fold1", seen=None)
    w.db.run("drop function public.fight_expired(public.fights, timestamptz);\n"
             "alter table public.fights drop column last_seen_at;")
    w.db.file(SETUP_SQL)
    assert w.db.rows("select fight_key, last_seen_at from public.fights") == [{"fight_key": "fold1", "last_seen_at": None}]
    assert w.settle() == 0


@pytest.mark.parametrize("role", ["anon", "authenticated"])
@pytest.mark.parametrize("call", ["public.settle_all()", "public.grade_takes()",
                                  "public.fight_expired(f, now()) from public.fights f",
                                  "public.flipped_twin(f, f) from public.fights f"])
def test_players_cannot_run_settlement(w, role, call):
    w.fight("fgrant1")
    assert "permission denied for function" in w.db.error(f"set role {role};\nselect {call};")


def test_no_function_is_open_to_players_by_accident(w):
    """Supabase lets anon and authenticated call every new function in
    `public` unless setup.sql takes that away. The list below is everything
    the site is meant to call; anything else showing up is a function that
    was added without a revoke."""
    callable_by = {}
    for role in ("anon", "authenticated"):
        callable_by[role] = {r["name"] for r in w.db.rows(
            "select p.proname as name from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
            f"where n.nspname = 'public' and has_function_privilege('{role}', p.oid, 'execute')")}
    public_read = {"leaderboard", "score_summary", "fan_verdicts", "username_available", "fight_takes"}
    signed_in = {"my_account", "set_username", "place_pick", "claim_topup", "submit_score", "password_login_name",
                 "create_league", "join_league", "leave_league", "my_leagues", "league_table",
                 "post_take", "delete_take", "vote_take", "report_take"}
    assert callable_by["anon"] == public_read
    assert callable_by["authenticated"] == public_read | signed_in


def test_service_role_can_settle_and_players_cannot_write_tables(w):
    w.player(1)
    assert w.settle() == 0
    for role in ("anon", "authenticated"):
        assert "permission denied" in w.db.error(
            f"set role {role};\nupdate public.accounts set balance = 999999;")
        assert "permission denied" in w.db.error(
            f"set role {role};\nupdate public.fights set last_seen_at = now();")


def test_place_pick_then_settle_end_to_end(w):
    """The real path: a signed-in player places picks through place_pick(),
    the fight gets a result, the sync job settles."""
    w.player(1, balance=5000)
    w.fight("fe2e1", starts="+1 day")
    as_player = f"set test.uid = '{uid(1)}';\nset role authenticated;\n"
    w.db.run(as_player + "select * from public.place_pick('fe2e1', 'winner', 'a', 250);\n"
                         "select * from public.place_pick('fe2e1', 'distance', 'yes', 50);")
    assert w.balance(1) == 4700
    assert w.settle() == 0                       # upcoming, listed: nothing to do
    w.db.run("update public.fights set starts_at = now() - interval '3 hours', result_winner = 'a', "
             "result_method = 'Decision', result_round = 3, result_finish = false where fight_key = 'fe2e1';")
    assert "Betting is closed" in w.db.error(as_player + "select * from public.place_pick('fe2e1', 'winner', 'b', 10);")
    assert w.settle() == 2
    assert w.balance(1) == 4700 + 450 + 95       # 250 x 1.80, 50 x 1.90


# ── place_pick: a bout the sync job no longer finds takes no new picks ─────

def place(w, player, key, stake=100):
    return (f"set test.uid = '{uid(player)}';\nset role authenticated;\n"
            f"select * from public.place_pick('{key}', 'winner', 'a', {stake});")


def test_no_new_picks_on_a_bout_that_left_its_card(w):
    """Before the sweep such a pick was stuck; with it, it is a certain
    refund when the card starts — a free place to park a balance (and to
    collect the daily top-up meanwhile)."""
    w.player(1, balance=5000)
    w.fight("fleft1", starts="+3 days", seen="-1 day")      # in yesterday's sync, not in today's
    w.fight("fstay1", starts="+3 days", seen="now")
    assert "This bout is no longer on the card" in w.db.error(place(w, 1, "fleft1", 5000))
    assert w.balance(1) == 5000
    assert w.db.value("select count(*) from public.picks") == 0
    w.db.run(place(w, 1, "fstay1"))                         # the listed one is open as ever
    assert w.balance(1) == 4900


@pytest.mark.parametrize("mine,others,why", [
    ("-5 days", "-5 days", "the sync job isn't running: nothing is newer, so nothing has left"),
    ("-5 days", None, "the others were never stamped"),
    (None, "now", "never stamped (a row from before the column, or a sync that doesn't stamp)"),
    (None, None, "nothing is stamped yet: the database was upgraded before the sync job"),
    ("now", "-1 day", "it is the newest itself"),
])
def test_picks_stay_open_when_the_stamps_cannot_say_the_bout_left(w, mine, others, why):
    w.player(1, balance=5000)
    w.fight("fopen1", starts="+3 days", seen=mine)
    w.fight("fopen2", starts="+3 days", seen=others)
    w.db.run(place(w, 1, "fopen1"))
    assert w.balance(1) == 4900, why


def test_a_bout_that_comes_back_takes_picks_again(w):
    w.player(1, balance=5000)
    w.fight("fback2", starts="+3 days", seen="-1 day")
    w.fight("fstay2", starts="+3 days", seen="now")
    assert "no longer on the card" in w.db.error(place(w, 1, "fback2"))
    w.db.run("update public.fights set last_seen_at = (select max(last_seen_at) from public.fights) where fight_key = 'fback2';")
    w.db.run(place(w, 1, "fback2"))
    assert w.balance(1) == 4900


def test_a_finished_bout_still_says_betting_is_closed(w):
    """Results come in a second batch: for a moment a finished bout carries
    an older stamp than the open ones. It was closed anyway, and says so."""
    w.player(1, balance=5000)
    w.fight("fdone1", starts="-3 hours", seen="-1 day", winner="a", method="Decision", rnd=3, finish=False)
    w.fight("fstay3", starts="+3 days", seen="now")
    assert "Betting is closed for this fight" in w.db.error(place(w, 1, "fdone1"))


# ── normal settlement: unchanged behaviour ──────────────────────────────────

# (market, selection, stake, odds in cents)
SLIP = [("winner", "a", 100, 180), ("winner", "b", 100, 210),
        ("method", "KO/TKO", 50, 280), ("method", "Submission", 50, 280), ("method", "Decision", 50, 280),
        ("round", "1", 33, 350), ("round", "2", 33, 350),
        ("distance", "yes", 10, 190), ("distance", "no", 10, 190)]

# result -> outcome of each SLIP line, in order. W won, L lost, V refunded, P still pending.
RESULTS = {
    "KO in round 2":            (dict(winner="a", method="KO/TKO", rnd=2, finish=True),      "W L W L L L W L W"),
    "submission in round 1":    (dict(winner="b", method="Submission", rnd=1, finish=True),  "L W L W L W L L W"),
    "decision (ONE)":           (dict(winner="b", method="Decision", rnd=3, finish=False),   "L W L L W L L W L"),
    "decision (UFC, no round)": (dict(winner="a", method="Decision", rnd=None, finish=False), "W L L L W L L W L"),
    "finish of unknown type":   (dict(winner="b", method=None, rnd=1, finish=True),          "L W V V V W L L W"),
    "draw":                     (dict(winner="draw", method="Draw", rnd=3, finish=False),    "V V V V V V V V V"),
    "no contest":               (dict(winner="draw", method="No Contest", rnd=None, finish=True), "V V V V V V V V V"),
    "cancelled bout":           (dict(winner="void"),                                        "V V V V V V V V V"),
    # A5: a winner, but neither method nor finish known. Winner picks settle,
    # the rest wait (and are refunded by the 10-day rule — tested further down).
    "winner only":              (dict(winner="a"),                                           "W L P P P P P P P"),
}


@pytest.mark.parametrize("name", RESULTS)
def test_normal_settlement(w, name):
    result, outcomes = RESULTS[name]
    start = 5000 - sum(stake for _, _, stake, _ in SLIP)
    w.player(1, balance=start)
    w.player(2, balance=777)                                   # a bystander
    w.fight("fnorm1", starts="-6 hours", **result)
    ids = [w.pick(1, "fnorm1", m, s, stake, cents / 100) for m, s, stake, cents in SLIP]

    expect, paid, settled = [], 0, 0
    for (_, _, stake, cents), o in zip(SLIP, outcomes.split()):
        payout = {"W": stake * cents // 100, "V": stake, "L": 0, "P": 0}[o]
        expect.append({"W": won(payout), "V": refunded(stake), "L": LOST, "P": PENDING}[o])
        paid += payout
        settled += o != "P"

    assert w.settle() == settled
    assert [w.state(i) for i in ids] == expect
    assert w.balance(1) == start + paid
    assert w.balance(2) == 777
    before = w.everything()
    assert w.settle() == 0                                     # and a second run changes nothing
    assert w.everything() == before


def test_payouts_round_down_to_whole_chang(w):
    w.player(1, balance=0)
    w.fight("fnorm2", winner="a", method="KO/TKO", rnd=2, finish=True)
    a = w.pick(1, "fnorm2", "winner", "a", stake=33, odds=1.76)      # 58.08
    b = w.pick(1, "fnorm2", "round", "2", stake=33, odds=3.50)       # 115.5
    c = w.pick(1, "fnorm2", "method", "KO/TKO", stake=1, odds=2.80)  # 2.8
    assert w.settle() == 3
    assert [w.state(i) for i in (a, b, c)] == [won(58), won(115), won(2)]
    assert w.balance(1) == 175


def test_upcoming_listed_fight_is_left_alone(w):
    w.player(1, balance=4900)
    w.fight("fup1", starts="+2 days")
    p, t = w.pick(1, "fup1", "winner", "a"), w.take(1, "fup1")
    assert w.settle() == 0
    assert (w.state(p), w.take_status(t), w.balance(1)) == (PENDING, "open", 4900)


def test_takes_are_graded_on_the_result(w):
    for n in (1, 2, 3):
        w.player(n)
    w.fight("ftk1", winner="a", method="Decision", rnd=3, finish=False)
    w.fight("ftk2", winner="draw", method="Draw", rnd=3, finish=False)
    right, wrong, drawn = w.take(1, "ftk1", "a"), w.take(2, "ftk1", "b"), w.take(3, "ftk2", "a")
    w.settle()
    assert [w.take_status(t) for t in (right, wrong, drawn)] == ["aged_well", "aged_badly", "void"]


# ── expiry sweep, rule 2: the bout left a card that is still listed ─────────

def test_bout_dropped_from_a_listed_card_is_refunded_once_the_card_has_started(w):
    w.player(1, balance=4700)
    w.player(2, balance=4900)
    w.fight("fgone1", starts="-1 day", seen="-4 days")          # dropped four days ago
    w.fight("flive1", starts="-1 day", seen="now", winner="a", method="Decision", rnd=3, finish=False)
    p1 = w.pick(1, "fgone1", "winner", "a", stake=200, odds=1.80, made="-6 days")
    p2 = w.pick(1, "fgone1", "method", "KO/TKO", stake=100, odds=2.80, made="-6 days")
    p3 = w.pick(2, "flive1", "winner", "b", stake=100, odds=2.10)
    t = w.take(1, "fgone1", "a", made="-6 days")
    assert w.settle() == 3                                      # 1 settled normally + 2 swept
    assert [w.state(p) for p in (p1, p2, p3)] == [refunded(200), refunded(100), LOST]
    assert (w.balance(1), w.balance(2)) == (5000, 4900)
    assert w.take_status(t) == "void"                           # nothing to grade it on
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before


def test_upcoming_bout_is_never_swept_even_when_it_left_the_card(w):
    """A bout missing from an upcoming card may be back tomorrow, betting on
    it is still open, and a refund can't be undone — so it waits for the
    card's start. Then it is refunded straight away."""
    w.player(1, balance=4900)
    w.fight("fgone2", starts="+2 days", seen="-8 days")
    w.fight("flive2", starts="+2 days", seen="now")
    p, t = w.pick(1, "fgone2", "winner", "a", made="-9 days"), w.take(1, "fgone2", made="-9 days")
    assert w.settle() == 0
    assert (w.state(p), w.take_status(t), w.balance(1)) == (PENDING, "open", 4900)

    w.db.run("update public.fights set starts_at = now() - interval '1 minute' where fight_key in ('fgone2', 'flive2');")
    assert w.settle() == 1
    assert (w.state(p), w.take_status(t), w.balance(1)) == (refunded(100), "void", 5000)


def test_bout_back_on_the_card_is_not_refunded(w):
    """Seen again by the sync job = last_seen_at is fresh = still a live bout."""
    w.player(1, balance=4900)
    w.fight("fback1", starts="-1 day", seen="now")
    w.fight("flive3", starts="-1 day", seen="now")
    p = w.pick(1, "fback1", "winner", "a")
    assert w.settle() == 0
    assert (w.state(p), w.balance(1)) == (PENDING, 4900)


@pytest.mark.parametrize("gone_seen,sibling_seen,why", [
    ("-2 days", "now", "missing for less than 3 days"),
    ("-71 hours", "now", "missing for just under 3 days"),
    ("-4 days", "-25 hours", "the rest of the card wasn't found in the last day either"),
    ("-4 days", "-4 days", "the whole card stopped arriving together"),
    ("-4 days", None, "the rest of the card was never stamped"),
])
def test_rule_2_needs_three_days_and_a_fresh_card(w, gone_seen, sibling_seen, why):
    w.player(1, balance=4900)
    w.fight("fgone3", starts="-1 day", seen=gone_seen)
    w.fight("flive4", starts="-1 day", seen=sibling_seen)
    p = w.pick(1, "fgone3", "winner", "a", made="-6 days")
    assert w.settle() == 0, why
    assert (w.state(p), w.balance(1)) == (PENDING, 4900)


def test_rule_2_boundary_just_over_three_days(w):
    w.player(1, balance=4900)
    w.fight("fgone4", starts="-1 hour", seen="-73 hours")
    w.fight("flive5", starts="-1 hour", seen="-23 hours")
    p = w.pick(1, "fgone4", "winner", "a", made="-6 days")
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (refunded(100), 5000)


# ── a bout the feed re-listed with its corners swapped ──────────────────────

DEC_B = dict(winner="b", method="Decision", rnd=3, finish=False)


def twins(w, *, old_seen="-12 days", new_seen="now", starts="-6 hours", result=None, **card):
    """'Almabayev v Horiguchi' (the old listing, where the early picks are)
    and 'Horiguchi v Almabayev' (what the feed lists now), on one card."""
    w.fight("fold", a="Asu Almabayev", b="Kyoji Horiguchi", starts=starts, seen=old_seen, **card)
    w.fight("fnew", a="Kyoji Horiguchi", b="Asu Almabayev", starts=starts, seen=new_seen, **(result or {}), **card)
    w.fight("fsib", starts=starts, seen="now", **card)       # the rest of the card, still arriving


def result_on(w, key):
    r = w.db.rows(f"select result_winner, result_method, result_round, result_finish from public.fights where fight_key = '{key}'")[0]
    return r["result_winner"], r["result_method"], r["result_round"], r["result_finish"]


def test_picks_on_a_flipped_bout_are_settled_on_the_real_result(w):
    """ESPN listed Almabayev v Horiguchi, then Horiguchi v Almabayev: a new
    fight_key, and the result landed there. Horiguchi won by decision — 'a'
    on the new listing, 'b' on the old one."""
    for n in (1, 2):
        w.player(n, balance=1000)
    twins(w, result=dict(winner="a", method="Decision", rnd=3, finish=False))
    picks = {
        "almabayev (a on old)": w.pick(1, "fold", "winner", "a", stake=100, odds=2.06, made="-20 days"),
        "horiguchi (b on old)": w.pick(2, "fold", "winner", "b", stake=100, odds=1.74, made="-20 days"),
        "by decision":          w.pick(1, "fold", "method", "Decision", stake=50, odds=2.80, made="-20 days"),
        "by KO":                w.pick(2, "fold", "method", "KO/TKO", stake=50, odds=2.80, made="-20 days"),
        "in round 3":           w.pick(1, "fold", "round", "3", stake=20, odds=3.50, made="-20 days"),
        "goes the distance":    w.pick(2, "fold", "distance", "yes", stake=10, odds=1.90, made="-20 days"),
        "horiguchi (a on new)": w.pick(1, "fnew", "winner", "a", stake=30, odds=1.63, made="-2 days"),
    }
    backed_almabayev, backed_horiguchi = w.take(1, "fold", "a", made="-20 days"), w.take(2, "fold", "b", made="-20 days")
    assert w.settle() == 7
    assert {k: w.state(i) for k, i in picks.items()} == {
        "almabayev (a on old)": LOST,
        "horiguchi (b on old)": won(174),
        "by decision":          won(140),
        "by KO":                LOST,
        "in round 3":           LOST,                    # a decision: no round pick wins
        "goes the distance":    won(19),
        "horiguchi (a on new)": won(48),                 # 30 x 1.63 = 48.9
    }
    assert (w.balance(1), w.balance(2)) == (1000 + 140 + 48, 1000 + 174 + 19)
    assert (w.take_status(backed_almabayev), w.take_status(backed_horiguchi)) == ("aged_badly", "aged_well")
    assert result_on(w, "fold") == ("b", "Decision", 3, False)
    assert result_on(w, "fnew") == ("a", "Decision", 3, False)
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before


@pytest.mark.parametrize("on_new,on_old,outcomes", [
    (dict(winner="b", method="KO/TKO", rnd=2, finish=True),          ("a", "KO/TKO", 2, True),        "W L W"),
    (dict(winner="a", method="Submission", rnd=1, finish=True),      ("b", "Submission", 1, True),    "L W L"),
    (dict(winner="a"),                                               ("b", None, None, None),         "L W P"),
    (dict(winner="draw", method="Draw", rnd=3, finish=False),        ("draw", "Draw", 3, False),      "V V V"),
    (dict(winner="void"),                                            ("void", None, None, None),      "V V V"),
])
def test_the_twins_result_is_mirrored_corner_for_corner(w, on_new, on_old, outcomes):
    w.player(1, balance=1000)
    twins(w, result=on_new)
    ids = [w.pick(1, "fold", "winner", "a", stake=100, odds=2.00, made="-20 days"),
           w.pick(1, "fold", "winner", "b", stake=100, odds=2.00, made="-20 days"),
           w.pick(1, "fold", "round", "2", stake=100, odds=3.50, made="-20 days")]
    w.settle()
    assert result_on(w, "fold") == on_old
    wins = (200, 200, 350)                       # what each pick pays if it wins
    assert [w.state(i) for i in ids] == [
        {"W": won(wins[n]), "L": LOST, "V": refunded(100), "P": PENDING}[o] for n, o in enumerate(outcomes.split())]


def test_a_flipped_bout_waits_for_its_twins_result_instead_of_being_refunded(w):
    """The corners were swapped 12 days before the card. The old listing
    hasn't been found since and the rest of the card is fresh — which is
    what a dropped bout looks like, and at the first sync after the start
    its picks used to be refunded, hours before a fight with a real winner."""
    w.player(1, balance=900)
    twins(w, starts="-2 hours")
    p, t = w.pick(1, "fold", "winner", "b", stake=100, odds=1.74, made="-20 days"), w.take(1, "fold", "b", made="-20 days")
    assert w.settle() == 0
    assert (w.state(p), w.take_status(t), w.balance(1)) == (PENDING, "open", 900)
    # the result arrives on the new listing
    w.db.run("update public.fights set result_winner = 'a', result_method = 'Decision', result_round = 3, "
             "result_finish = false where fight_key = 'fnew';")
    assert w.settle() == 1
    assert (w.state(p), w.take_status(t), w.balance(1)) == (won(174), "aged_well", 1074)


def test_a_flipped_bout_that_never_gets_a_result_is_refunded_after_ten_days(w):
    """Rule 1 gives up on everything, twin or not: nothing waits forever."""
    w.player(1, balance=900)
    twins(w, starts="-11 days", old_seen="-20 days", new_seen="-9 days")
    old, new = w.pick(1, "fold", "winner", "b", stake=60, made="-25 days"), w.pick(1, "fnew", "winner", "a", stake=40, made="-12 days")
    assert w.settle() == 2
    assert (w.state(old), w.state(new), w.balance(1)) == (refunded(60), refunded(40), 1000)


def test_flipped_rows_from_before_the_column_settle_too(w):
    """The four bouts flipped before this version: neither row was ever
    stamped. Whichever of setup.sql and the one-off remap is run first, the
    picks on the old listing end up settled on the real result."""
    w.player(1, balance=900)
    twins(w, old_seen=None, new_seen=None, starts="-30 days", result=DEC_B)
    p = w.pick(1, "fold", "winner", "a", stake=100, odds=2.06, made="-40 days")
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (won(206), 1106)       # not refunded by the 10-day rule


def test_a_result_on_the_stale_listing_reaches_the_fresh_one(w):
    """The other way round: the result was read under the old order, then the
    feed flipped the bout and the new listing has none."""
    w.player(1, balance=900)
    w.fight("fold", a="Asu Almabayev", b="Kyoji Horiguchi", starts="-6 hours", seen="-1 day", **DEC_B)
    w.fight("fnew", a="Kyoji Horiguchi", b="Asu Almabayev", starts="-6 hours", seen="now")
    p = w.pick(1, "fnew", "winner", "a", stake=100, odds=1.63)
    assert w.settle() == 1
    assert (w.state(p), w.balance(1), result_on(w, "fnew")) == (won(163), 1063, ("a", "Decision", 3, False))


def test_a_listing_with_its_own_result_keeps_it(w):
    w.player(1, balance=900)
    w.fight("fold", a="Asu Almabayev", b="Kyoji Horiguchi", starts="-6 hours", seen="-1 day", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.fight("fnew", a="Kyoji Horiguchi", b="Asu Almabayev", starts="-6 hours", seen="now", **DEC_B)
    w.settle()
    assert result_on(w, "fold") == ("a", "KO/TKO", 1, True)
    assert result_on(w, "fnew") == ("b", "Decision", 3, False)


@pytest.mark.parametrize("other,why", [
    (dict(a="Kyoji Horiguchi", b="Asu Almabayev", promotion="UFC"), "another promotion"),
    (dict(a="Kyoji Horiguchi", b="Asu Almabayev", event="ONE Other Night"), "another event"),
    (dict(a="Kyoji Horiguchi", b="Asu Almabayev", starts="-30 hours"), "same event name, another date: a rematch on a later 'UFC Fight Night'"),
    (dict(a="Asu Almabayev", b="Kyoji  Horiguchi"), "same order, one name respelled"),
    (dict(a="Kyoji Horiguchi", b="Asu Almabaev"), "swapped, but one name is spelled differently"),
    (dict(a="Kyoji Horiguchi", b="Someone Else"), "an opponent swap"),
])
def test_only_the_same_card_and_the_same_two_names_swapped_make_a_twin(w, other, why):
    """Anything else is not known to be the same fight: no result is copied,
    and a bout that left its card is refunded as before."""
    w.player(1, balance=900)
    w.fight("fold", a="Asu Almabayev", b="Kyoji Horiguchi", starts="-6 hours", seen="-4 days")
    w.fight("fsib", starts="-6 hours", seen="now")
    w.fight("fother", **{"starts": "-6 hours", "seen": "now", **other}, **DEC_B)
    p = w.pick(1, "fold", "winner", "a", stake=100, odds=2.06, made="-20 days")
    assert w.settle() == 1, why
    assert (w.state(p), w.balance(1)) == (refunded(100), 1000), why
    assert result_on(w, "fold") == (None, None, None, None), why


def test_a_bout_listed_as_the_same_name_twice_is_not_its_own_twin(w):
    """The scraper once read both corners of a No Contest as 'No ContestNC'."""
    w.player(1, balance=900)
    w.fight("fnc", a="No ContestNC", b="No ContestNC", starts="-6 hours", seen="-4 days")
    w.fight("fsib", starts="-6 hours", seen="now")
    p = w.pick(1, "fnc", "winner", "a", stake=100, made="-20 days")
    assert w.settle() == 1                                      # left the card: refunded, not shielded by itself
    assert (w.state(p), w.balance(1)) == (refunded(100), 1000)


@pytest.mark.parametrize("old_start,new_start,copied,why", [
    ("-6 hours", "-6 hours", True, "same start"),
    ("-8 hours", "-6 hours", True, "the card was moved later after the flip: the old listing closed first"),
    ("-6 hours", "-8 hours", False, "the card was moved earlier after the flip: the old listing was still open "
                                    "after the real start, so a pick on it may have been made knowing the result"),
])
def test_the_result_is_copied_only_if_the_old_listing_closed_before_the_fight(w, old_start, new_start, copied, why):
    w.player(1, balance=900)
    twins(w, result=DEC_B)
    for key, start in (("fold", old_start), ("fnew", new_start)):       # same card date, another start time
        w.db.run(f"update public.fights set starts_at = {w.at(start)} where fight_key = '{key}';")
    p = w.pick(1, "fold", "winner", "a", stake=100, odds=2.06, made="-20 days")
    assert w.settle() == (1 if copied else 0), why
    assert (w.state(p), w.balance(1)) == ((won(206), 1106) if copied else (PENDING, 900)), why
    assert result_on(w, "fold")[0] == ("a" if copied else None), why


def test_a_date_only_listing_closes_at_midnight_utc(w):
    """ONE rows from before start times were read: betting closed when the
    date began, which is never after the twin's start on that date."""
    w.player(1, balance=900)
    twins(w, result=DEC_B)
    w.db.run("update public.fights set starts_at = null where fight_key = 'fold';")
    p = w.pick(1, "fold", "winner", "a", stake=100, odds=2.06, made="-20 days")
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (won(206), 1106)


def test_no_new_picks_on_the_old_listing_of_a_flipped_bout(w):
    w.player(1, balance=1000)
    twins(w, starts="+2 days", old_seen="-1 day")
    assert "This bout is no longer on the card" in w.db.error(place(w, 1, "fold"))
    w.db.run(place(w, 1, "fnew"))
    assert w.balance(1) == 900


# ── a bout the scrapers keep although its card no longer shows it ───────────
# Since December 2026 a bout that leaves its card stays in the data file,
# marked "off the card for now", until the scrapers are sure and mark it
# cancelled (scraper/off_card.py). Meanwhile the sync job still sends its
# row, but WITHOUT last_seen_at (scraper/sync_db.py). These tests pin what
# the database makes of that — the timeline in SETUP.md, "When a bout is
# pulled from a card".

def sent_by_sync(w, key, **columns):
    """One row as the sync job's upsert leaves it when the fight is already
    stored: the API (PostgREST, "resolution=merge-duplicates") updates the
    columns that were sent and leaves every other column alone."""
    sets = ", ".join(f"{name} = {v if isinstance(v, str) and v.startswith('(timestamptz') else lit(v)}"
                     for name, v in columns.items())
    assert w.db.returning(f"update public.fights set {sets} where fight_key = {lit(key)} returning 1;") == 1


def test_a_bout_sent_without_the_stamp_keeps_its_old_one_and_takes_no_picks(w):
    w.player(1, balance=1000)
    w.fight("foff1", starts="+3 days", seen="-1 day")
    w.fight("fon1", starts="+3 days", seen="-1 day")
    before = w.db.value("select last_seen_at from public.fights where fight_key = 'foff1'")
    # today's sync: the bout that is off its card without the stamp, the other one with it
    sent_by_sync(w, "foff1", odds_a=1.55, odds_b=2.45)
    sent_by_sync(w, "fon1", odds_a=1.80, odds_b=2.10, last_seen_at=w.at("now"))
    assert w.db.value("select last_seen_at from public.fights where fight_key = 'foff1'") == before
    assert w.db.value("select odds_a from public.fights where fight_key = 'foff1'") == 1.55        # the rest did arrive
    assert "This bout is no longer on the card" in w.db.error(place(w, 1, "foff1"))
    w.db.run(place(w, 1, "fon1"))
    assert w.balance(1) == 900
    # back on the card in the next sync: stamped again, open again
    sent_by_sync(w, "foff1", odds_a=1.55, odds_b=2.45, last_seen_at=w.at("now"))
    w.db.run(place(w, 1, "foff1"))
    assert w.balance(1) == 800


@pytest.mark.parametrize("unseen_for", ["-1 day", "-4 days", "-9 days"])
def test_nothing_is_refunded_on_an_off_card_bout_before_its_card_starts(w, unseen_for):
    """However long the bout has been off its card: until the card starts,
    only the scrapers cancel it (after their own wait). The database waits."""
    w.player(1, balance=900)
    w.fight("foff2", starts="+1 day", seen=unseen_for)
    w.fight("fon2", starts="+1 day", seen="now")
    p = w.pick(1, "foff2", "winner", "a", made="-10 days")
    assert w.settle() == 0
    assert w.state(p) == PENDING and w.balance(1) == 900


def test_the_scrapers_cancelled_reaches_the_database_as_a_refund_at_once(w):
    """Declared cancelled in the data file -> sent with result 'void' (and
    stamped again) -> every pick on it is refunded in the same sync, days
    before the card. The old stamp didn't hold anything up."""
    w.player(1, balance=700)
    w.fight("foff3", starts="+2 days", seen="-2 days")
    w.fight("fon3", starts="+2 days", seen="now")
    picks = [w.pick(1, "foff3", "winner", "b", made="-5 days"), w.pick(1, "foff3", "method", "Decision", made="-5 days"),
             w.pick(1, "fon3", "winner", "a", made="-5 days")]
    sent_by_sync(w, "foff3", result_winner="void", result_method="Cancelled", last_seen_at=w.at("now"))
    assert w.settle() == 2
    assert [w.state(i) for i in picks] == [refunded(100), refunded(100), PENDING]
    assert w.balance(1) == 900
    assert "Betting is closed for this fight" in w.db.error(place(w, 1, "foff3"))
    assert w.settle() == 0                                   # and never a second time


def test_an_off_card_bout_the_scrapers_never_cancelled_is_refunded_three_days_into_the_card(w):
    """The scrapers were not sure (a read they didn't believe, or the card
    had started). The database's own rule still holds, because the bout was
    never stamped while it was off: unseen for 3 days on a card that has
    started and is otherwise arriving -> refunded."""
    w.player(1, balance=800)
    w.fight("foff4", starts="-1 hour", seen="-4 days")
    w.fight("foff5", starts="-1 hour", seen="-2 days")       # off for two days only: not yet
    w.fight("fon4", starts="-1 hour", seen="now")
    p, q = w.pick(1, "foff4", "winner", "a", made="-6 days"), w.pick(1, "foff5", "winner", "a", made="-6 days")
    for key in ("foff4", "foff5"):
        sent_by_sync(w, key, odds_a=1.80, odds_b=2.10)       # still sent on every run, never stamped
    assert w.settle() == 1
    assert w.state(p) == refunded(100) and w.state(q) == PENDING


def test_a_whole_card_that_is_off_the_schedule_waits_for_the_scrapers_or_ten_days(w):
    """Every bout of the card is sent without the stamp (also one that was
    cancelled earlier — see the next test). No bout of it is "still
    arriving", so the 3-day rule never applies: the scrapers cancel the
    card (3 runs over 48 hours), or the 10-day rule does."""
    w.player(1, balance=800)
    for key in ("fcard1", "fcard2"):
        w.fight(key, starts="-9 days", seen="-12 days", event="ONE Gone Night")
    w.fight("fother", starts="-9 days", seen="now")           # another card, healthy
    picks = [w.pick(1, k, "winner", "a", made="-14 days") for k in ("fcard1", "fcard2")]
    assert w.settle() == 0 and [w.state(i) for i in picks] == [PENDING] * 2
    w.db.run("update public.fights set starts_at = starts_at - interval '2 days', event_date = event_date - 2 "
             "where event_name = 'ONE Gone Night';")
    assert w.settle() == 2 and [w.state(i) for i in picks] == [refunded(100)] * 2


def test_an_earlier_cancelled_bout_does_not_make_a_card_that_is_off_the_schedule_look_alive(w):
    """One bout of the card was cancelled days ago and has its result; then
    the whole card went off the schedule, and the scrapers could not tell
    whether it is off (so they cancelled nothing). The sync job sends no
    stamp for ANY row of such a card. At the card's start nothing is
    refunded: the open bout waits for a result, the scrapers' own decision
    or the 10-day rule — as it does on a card without a cancelled bout."""
    w.player(1, balance=800)
    w.fight("fvoid", starts="-1 hour", seen="-4 days", event="ONE Gone Night", winner="void", method="Cancelled")
    w.fight("fopen", starts="-1 hour", seen="-4 days", event="ONE Gone Night", a="X", b="Y")
    p = w.pick(1, "fopen", "winner", "a", made="-14 days")
    # today's sync: both rows sent again, neither stamped
    sent_by_sync(w, "fvoid", result_winner="void", result_method=None, result_round=None, result_finish=None)
    sent_by_sync(w, "fopen", odds_a=1.80, odds_b=2.10)
    assert w.settle() == 0 and w.state(p) == PENDING and w.balance(1) == 800
    # Why the cancelled bout must go without the stamp too: with it, the card
    # counts as "still arriving, and this bout isn't on it" — the 3-day rule
    # refunds the open bout at once. (That is what happened before.)
    sent_by_sync(w, "fvoid", last_seen_at=w.at("now"))
    assert w.settle() == 1 and w.state(p) == refunded(100)


def test_a_cancelled_bout_listed_again_the_same_way_round_is_a_separate_open_bout(w):
    """Cancelled and refunded under its key; the page lists the bout again
    and the scrapers give it a NEW key, with the two names in the same
    order. The database sees two bouts: the old one stays cancelled, the new
    one is open, takes picks and is settled on its own result."""
    w.player(1, balance=900)
    names = dict(a="Asu Almabayev", b="Kyoji Horiguchi")
    w.fight("fcx", starts="+2 days", seen="now", winner="void", method="Cancelled", **names)
    w.fight("fagain", starts="+2 days", seen="now", **names)
    old = w.pick(1, "fcx", "winner", "a", made="-3 days")
    assert w.settle() == 1 and w.state(old) == refunded(100) and w.balance(1) == 1000
    assert result_on(w, "fagain") == (None, None, None, None)
    w.db.run(place(w, 1, "fagain"))                           # 100 on Almabayev at 1.80
    w.db.run("update public.fights set starts_at = now() - interval '5 hours', event_date = (now() - interval '5 hours')::date;")
    sent_by_sync(w, "fagain", result_winner="a", result_method="Decision", result_round=3, result_finish=False)
    assert w.settle() == 1
    assert w.balance(1) == 900 + 180 and w.state(old) == refunded(100)
    assert result_on(w, "fcx")[0] == "void"


def test_why_the_key_of_a_cancelled_bout_is_never_given_to_another_bout(w):
    """A bout was pulled from "UFC Fight Night" and cancelled; weeks later
    the same two fighters are booked on another card of the same name. If
    the new bout were sent under the old key, the sync job would only move
    the old row's date and odds — it never sends "no result" over a stored
    result — and the row would stay cancelled: no picks on a bout that is
    on. So the scrapers keep the keys of cancelled bouts out of circulation
    (retire_keys in scraper/fight_identity.py), and the new bout arrives
    under a key of its own: a fresh row that takes picks."""
    a, b = "Mateusz Rębecki", "Elves Brener"
    old_key, new_key = fight_key("UFC", "UFC Fight Night", a, b), fight_key("UFC", "UFC Fight Night", a, b, again=2)
    assert old_key != new_key
    w.player(1, balance=1000)
    w.fight(old_key, promotion="UFC", event="UFC Fight Night", a=a, b=b, starts="-40 days", seen="-26 days",
            winner="void", method=None)
    # what a sync would make of the old row if the new booking came under the old key
    w.db.run(f"update public.fights set starts_at = {w.at('+20 days')}, event_date = ({w.at('+20 days')} at time zone 'UTC')::date, "
             f"odds_a = 1.80, odds_b = 2.10, last_seen_at = {w.at('now')} where fight_key = {lit(old_key)};")
    assert w.db.rows(f"select starts_at > now() as not_started, result_winner from public.fights where fight_key = {lit(old_key)}") \
        == [{"not_started": True, "result_winner": "void"}]
    assert "Betting is closed for this fight" in w.db.error(place(w, 1, old_key))
    # under its own key it is an ordinary open bout, and the old row is nothing to it
    w.fight(new_key, promotion="UFC", event="UFC Fight Night", a=a, b=b, starts="+20 days", seen="now")
    w.db.run(place(w, 1, new_key))
    assert w.balance(1) == 900
    assert w.settle() == 0 and result_on(w, new_key) == (None, None, None, None)


def test_why_it_must_be_the_same_way_round(w):
    """The other way round, the database would take the two for ONE bout
    listed twice (flipped_twin) and copy "cancelled" from the old row to the
    new one — closing a bout that is on. So scraper/off_card.py always lists
    a returning bout the way the cancelled one was listed."""
    w.fight("fcx", starts="+2 days", seen="now", winner="void", method="Cancelled", a="Asu Almabayev", b="Kyoji Horiguchi")
    w.fight("fswapped", starts="+2 days", seen="now", a="Kyoji Horiguchi", b="Asu Almabayev")
    w.settle()
    assert result_on(w, "fswapped")[0] == "void"


# ── a scraper outage must not refund anything ───────────────────────────────

def test_whole_feed_outage_refunds_nothing(w):
    """Nothing has been found for four days (both scrapers down, or the sync
    job not running): every fight looks 'gone', so none of them is."""
    w.player(1, balance=4700)
    w.fight("fout1", starts="-1 day", seen="-4 days")
    w.fight("fout2", starts="-1 day", seen="-4 days")
    w.fight("fout3", starts="-2 days", seen="-4 days", promotion="UFC", event="UFC 400")
    w.fight("fout4", starts="+3 days", seen="-4 days", promotion="UFC", event="UFC 401")
    picks = [w.pick(1, k, "winner", "a", made="-5 days") for k in ("fout1", "fout2", "fout3")]
    takes = [w.take(1, k, made="-5 days") for k in ("fout1", "fout3", "fout4")]
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before
    assert [w.state(p) for p in picks] == [PENDING] * 3
    assert [w.take_status(t) for t in takes] == ["open"] * 3
    assert w.balance(1) == 4700


@pytest.mark.parametrize("healthy,why", [
    (dict(promotion="UFC", event="UFC 400"), "another promotion's scraper is fine"),
    (dict(promotion="ONE", event="ONE Other Night"), "another event of the same promotion is fine"),
    (dict(promotion="UFC", event=CARD), "same event name under another promotion"),
])
def test_one_scraper_or_one_event_down_refunds_nothing(w, healthy, why):
    """The health check is per card: only a fresh bout on the SAME card says
    'the card is still arriving and this bout isn't on it'."""
    w.player(1, balance=4800)
    w.fight("fdown1", starts="-1 day", seen="-4 days")
    w.fight("fdown2", starts="-1 day", seen="-4 days")
    w.fight("fok1", starts="-1 day", seen="now", **healthy)
    picks = [w.pick(1, k, "winner", "a", made="-5 days") for k in ("fdown1", "fdown2")]
    assert w.settle() == 0, why
    assert [w.state(p) for p in picks] == [PENDING] * 2
    assert w.balance(1) == 4800


def test_a_later_card_with_the_same_name_is_not_the_same_card(w):
    """Every UFC Fight Night is called 'UFC Fight Night'. Next week's card
    arriving fine says nothing about a bout from last week's."""
    w.player(1, balance=4900)
    w.fight("ffn1", starts="-1 day", seen="-4 days", promotion="UFC", event="UFC Fight Night")
    w.fight("ffn2", starts="+6 days", seen="now", promotion="UFC", event="UFC Fight Night")
    p = w.pick(1, "ffn1", "winner", "a", made="-5 days")
    assert w.settle() == 0
    assert (w.state(p), w.balance(1)) == (PENDING, 4900)


def test_results_arriving_after_an_outage_still_settle_normally(w):
    """The outage ends, the scraper is back with the result: the pick is
    settled on it (normal settlement runs before the sweep)."""
    w.player(1, balance=4900)
    w.fight("fout5", starts="-2 days", seen="-4 days")
    p = w.pick(1, "fout5", "winner", "a", stake=100, odds=1.80, made="-5 days")
    assert w.settle() == 0
    w.db.run("update public.fights set last_seen_at = now(), result_winner = 'a', result_method = 'Decision', "
             "result_round = 3, result_finish = false where fight_key = 'fout5';")
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (won(180), 5080)


# ── expiry sweep, rule 1: ten days after the start ──────────────────────────

@pytest.mark.parametrize("seen", [None, "-11 days", "now"])
def test_ten_days_after_the_start_everything_pending_is_refunded(w, seen):
    """Whatever last_seen_at says: never stamped (a row from before the
    column), long gone, or still listed without a result (a bout the scraper
    can't read a result for)."""
    w.player(1, balance=4850)
    w.fight("ften1", starts="-11 days", seen=seen)
    p1 = w.pick(1, "ften1", "winner", "b", stake=100, made="-12 days")
    p2 = w.pick(1, "ften1", "round", "3", stake=50, odds=3.5, made="-12 days")
    t = w.take(1, "ften1", made="-12 days")
    assert w.settle() == 2
    assert [w.state(p) for p in (p1, p2)] == [refunded(100), refunded(50)]
    assert (w.balance(1), w.take_status(t)) == (5000, "void")
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before


@pytest.mark.parametrize("seen", [None, "-9 days", "now"])
def test_before_ten_days_a_row_without_a_fresh_card_waits(w, seen):
    w.player(1, balance=4900)
    w.fight("ften2", starts="-9 days", seen=seen)
    p, t = w.pick(1, "ften2", "winner", "b", made="-12 days"), w.take(1, "ften2", made="-12 days")
    assert w.settle() == 0
    assert (w.state(p), w.take_status(t), w.balance(1)) == (PENDING, "open", 4900)


def test_rows_from_before_the_column_only_use_the_ten_day_rule(w):
    """last_seen_at is empty on every old row. Even with the rest of the
    card fresh, 'never stamped' is not 'missing for 3 days'."""
    w.player(1, balance=4800)
    w.fight("fnull1", starts="-5 days", seen=None)
    w.fight("fnull2", starts="-11 days", seen=None, event="ONE Older Night")
    w.fight("flive6", starts="-5 days", seen="now")
    young, old = w.pick(1, "fnull1", "winner", "a", made="-6 days"), w.pick(1, "fnull2", "winner", "a", made="-12 days")
    assert w.settle() == 1
    assert (w.state(young), w.state(old), w.balance(1)) == (PENDING, refunded(100), 4900)


def test_ten_day_rule_counts_from_the_date_when_there_is_no_start_time(w):
    w.player(1, balance=4800)
    w.fight("fdate1", starts="-12 days", starts_at_known=False, seen=None)
    w.fight("fdate2", starts="-8 days", starts_at_known=False, seen=None)
    old, young = w.pick(1, "fdate1", "winner", "a", made="-13 days"), w.pick(1, "fdate2", "winner", "a", made="-13 days")
    assert w.settle() == 1
    assert (w.state(old), w.state(young), w.balance(1)) == (refunded(100), PENDING, 4900)


@pytest.mark.parametrize("seen,made,swept,why", [
    ("now", "-30 days", False, "still listed: an old pick on a live undated bout stays"),
    ("-9 days", "-30 days", False, "last found 9 days ago"),
    ("-11 days", "-12 days", True, "last found 11 days ago"),
    (None, "-9 days", False, "never stamped, pick 9 days old"),
    (None, "-11 days", True, "never stamped, pick 11 days old"),
])
def test_fight_with_no_date_at_all(w, seen, made, swept, why):
    """No start and no date: betting never locks, so there is no start to
    count from. The 10 days run from when the bout was last found, or from
    the pick itself if it never was."""
    w.player(1, balance=4900)
    w.fight("fnodate1", starts=None, seen=seen)
    w.fight("flive7", starts=None, seen="now")
    p = w.pick(1, "fnodate1", "winner", "a", made=made)
    assert w.settle() == (1 if swept else 0), why
    assert (w.state(p), w.balance(1)) == ((refunded(100), 5000) if swept else (PENDING, 4900))


# ── A5: winner known, finish never known ────────────────────────────────────

def test_winner_only_result_refunds_the_other_markets_after_ten_days(w):
    """Winner picks were settled on the result. Method / round / distance
    picks can't be, and used to wait forever."""
    for n in (1, 2):
        w.player(n, balance=4000)
    w.fight("fa5", starts="-11 days", seen="-3 days", winner="a")
    win = w.pick(1, "fa5", "winner", "a", stake=100, odds=1.80, made="-12 days")
    lose = w.pick(2, "fa5", "winner", "b", stake=100, odds=2.10, made="-12 days")
    others = [w.pick(1, "fa5", m, s, stake, 2.8, made="-12 days")
              for m, s, stake in (("method", "KO/TKO", 40), ("round", "2", 30), ("distance", "yes", 20))]
    backed_a, backed_b = w.take(1, "fa5", "a", made="-12 days"), w.take(2, "fa5", "b", made="-12 days")
    assert w.settle() == 5
    assert (w.state(win), w.state(lose)) == (won(180), LOST)
    assert [w.state(p) for p in others] == [refunded(40), refunded(30), refunded(20)]
    assert (w.balance(1), w.balance(2)) == (4000 + 180 + 90, 4000)
    # the bout HAS a result, so its takes are graded on it, not voided
    assert (w.take_status(backed_a), w.take_status(backed_b)) == ("aged_well", "aged_badly")
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before


def test_winner_only_result_waits_for_the_finish_before_ten_days(w):
    w.player(1, balance=4000)
    w.fight("fa5b", starts="-2 days", seen="now", winner="a")
    win = w.pick(1, "fa5b", "winner", "a", stake=100, odds=1.80)
    method = w.pick(1, "fa5b", "method", "KO/TKO", stake=40, odds=2.8)
    assert w.settle() == 1
    assert (w.state(win), w.state(method), w.balance(1)) == (won(180), PENDING, 4180)
    # the finish arrives a day later: the method pick settles on it
    w.db.run("update public.fights set result_method = 'KO/TKO', result_round = 1, result_finish = true where fight_key = 'fa5b';")
    assert w.settle() == 1
    assert (w.state(method), w.balance(1)) == (won(112), 4292)


# ── F3: 32-bit overflow ─────────────────────────────────────────────────────

def test_a_payout_too_big_for_the_column_is_capped_and_everyone_else_still_settles(w):
    """floor(stake x odds) and balance + payout used to be cast straight to a
    32-bit integer: one pick like this raised 'integer out of range' and
    rolled back the whole settle_all() for every player."""
    w.player(1, balance=0)                      # the whale
    w.player(2, balance=4900)                   # an ordinary player in the same run
    w.player(3, balance=INT_MAX - 50)           # nearly full balance, small win
    w.player(4, balance=INT_MAX - 50)           # nearly full balance, refund
    w.fight("fbig1", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.fight("fbig2", winner="void")
    whale = w.pick(1, "fbig1", "winner", "a", stake=2_000_000_000, odds=5.00)
    whale2 = w.pick(1, "fbig1", "distance", "no", stake=1_500_000_000, odds=1.90)
    ordinary = w.pick(2, "fbig1", "winner", "a", stake=100, odds=1.80)
    small = w.pick(3, "fbig1", "winner", "a", stake=100, odds=1.80)
    refund = w.pick(4, "fbig2", "winner", "a", stake=100, odds=1.80)
    assert w.settle() == 5
    assert w.state(whale) == won(INT_MAX)
    assert w.state(whale2) == won(INT_MAX)      # 2.85 billion, capped
    assert w.balance(1) == INT_MAX              # and the balance stops at the top too
    assert (w.state(ordinary), w.balance(2)) == (won(180), 5080)
    assert (w.state(small), w.balance(3)) == (won(180), INT_MAX)
    assert (w.state(refund), w.balance(4)) == (refunded(100), INT_MAX)
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before


def test_a_swept_refund_cannot_overflow_a_full_balance(w):
    w.player(1, balance=INT_MAX - 10)
    w.player(2, balance=4900)
    w.fight("fbig3", starts="-11 days", seen=None)
    big = w.pick(1, "fbig3", "winner", "a", stake=2_000_000_000, made="-12 days")
    ordinary = w.pick(2, "fbig3", "winner", "b", stake=100, made="-12 days")
    assert w.settle() == 2
    assert (w.state(big), w.balance(1)) == (refunded(2_000_000_000), INT_MAX)
    assert (w.state(ordinary), w.balance(2)) == (refunded(100), 5000)


# ── everything at once, then again ──────────────────────────────────────────

def test_mixed_run_is_exact_and_a_second_run_changes_nothing(w):
    w.player(1, balance=1000)
    w.player(2, balance=2000)
    w.fight("fmix1", starts="-1 day", winner="b", method="Submission", rnd=2, finish=True)   # normal
    w.fight("fmix2", starts="-1 day", seen="-5 days")                                          # dropped from the card
    w.fight("fmix3", starts="+3 days")                                                         # upcoming
    w.fight("fmix4", starts="-20 days", seen=None, event="ONE Older Night")                    # old stranded row
    w.fight("fmix5", starts="-1 day", seen="now", winner="a")                                  # winner only, recent
    picks = {
        "won":      w.pick(1, "fmix1", "winner", "b", stake=100, odds=2.10),
        "lost":     w.pick(2, "fmix1", "winner", "a", stake=100, odds=1.80),
        "dropped":  w.pick(1, "fmix2", "method", "Decision", stake=70, odds=2.8, made="-6 days"),
        "upcoming": w.pick(2, "fmix3", "winner", "a", stake=60, odds=1.80),
        "old":      w.pick(2, "fmix4", "winner", "a", stake=500, odds=1.80, made="-25 days"),
        "a5 win":   w.pick(1, "fmix5", "winner", "a", stake=10, odds=1.80),
        "a5 wait":  w.pick(1, "fmix5", "distance", "no", stake=10, odds=1.90),
    }
    assert w.settle() == 5
    assert {k: w.state(i) for k, i in picks.items()} == {
        "won": won(210), "lost": LOST, "dropped": refunded(70), "upcoming": PENDING,
        "old": refunded(500), "a5 win": won(18), "a5 wait": PENDING}
    assert (w.balance(1), w.balance(2)) == (1000 + 210 + 70 + 18, 2000 + 500)
    before = w.everything()
    for _ in range(2):
        assert w.settle() == 0
        assert w.everything() == before


def test_money_is_conserved_by_the_sweep(w):
    """A refund gives back exactly the stake: balance + stakes still out is
    the same before and after."""
    total = "(select sum(balance) from public.accounts) + (select coalesce(sum(stake), 0) from public.picks where status = 'pending')"
    for n in range(1, 6):
        w.player(n, balance=1000 * n)
    w.fight("fcons1", starts="-11 days", seen=None)
    w.fight("fcons2", starts="-1 day", seen="-4 days")
    w.fight("fcons3", starts="-1 day", seen="now")
    w.fight("fcons4", starts="+1 day", seen="now", event="ONE Next Night")
    for n in range(1, 6):
        for i, key in enumerate(("fcons1", "fcons2", "fcons3", "fcons4")):
            w.pick(n, key, "winner", "ab"[(n + i) % 2], stake=7 * n + i, made="-12 days")
    before = w.db.value(f"select {total} as t")
    assert w.settle() == 10                                     # fcons1 and fcons2, five players each
    assert w.db.value(f"select {total} as t") == before
    assert w.db.value("select count(*) from public.picks where status = 'pending'") == 10


# ── one-off: count stranded picks (read-only) ───────────────────────────────

def test_count_script_lists_stranded_fights_and_changes_nothing(w):
    w.player(1, balance=1000)
    w.player(2, balance=1000)
    w.fight("fcnt1", starts="-5 days", seen=None, a="Old A", b="Old B")
    w.fight("fcnt2", starts="-2 days", seen=None, a="Recent A", b="Recent B")
    w.fight("fcnt3", starts="-6 days", seen=None, a="Half A", b="Half B", winner="a")
    w.fight("fcnt4", starts="-6 days", seen=None, a="Done A", b="Done B", winner="a", method="Decision", finish=False)
    w.pick(1, "fcnt1", "winner", "a", stake=100)
    w.pick(2, "fcnt1", "method", "KO/TKO", stake=50)
    w.pick(1, "fcnt2", "winner", "a", stake=10)
    w.pick(1, "fcnt3", "method", "KO/TKO", stake=30)
    w.pick(1, "fcnt4", "winner", "a", stake=30)
    w.settle()                                                  # settles fcnt4; fcnt3's method pick can't be
    before = w.everything()
    report = w.db.file(COUNT_SQL)
    assert w.everything() == before
    assert [(r["fight_key"], r["promotion"], r["event_name"], r["fighter_a"], r["fighter_b"],
             r["pending_picks"], r["total_stake"], r["players"], r["result_winner"]) for r in report] == [
        ("fcnt3", "ONE", CARD, "Half A", "Half B", "1", "30", "1", "a"),
        ("fcnt1", "ONE", CARD, "Old A", "Old B", "2", "150", "2", ""),
    ]
    assert all(r["starts_at"] for r in report)


# ── one-off: remap renamed / flipped bouts ──────────────────────────────────

FF181 = "ONE Friday Fights 181 & The Inner Circle 41"
# the Panpayak bout: three old spellings (Panpayak listed first), survivor flipped
OLD_T = fight_key("ONE", FF181, "Panpayak Jitmuangnon", "Lamnamoonlek Torfunfarm")
OLD_T99 = fight_key("ONE", FF181, "Panpayak Jitmuangnon", "Lamnamoonlek TDet99")
OLD_D99 = fight_key("ONE", FF181, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99")
NEW_PAN = fight_key("ONE", FF181, "Lamnamoonlek TDed99", "Panpayak Jitmuangnon")
# renamed only, same order
OLD_GING = fight_key("ONE", FF181, "Gingsanglek Wor Kumchamnarn", "Petmuangsri TDet99")
NEW_GING = fight_key("ONE", FF181, "Gingsanglek Wor Kumchamnarn", "Petmuangsri TDed99")
# flipped only
OLD_PAV = fight_key("UFC", "UFC 335", "Sergei Pavlovich", "Alex Pereira")
NEW_PAV = fight_key("UFC", "UFC 335", "Alex Pereira", "Sergei Pavlovich")
# a pair whose survivor won't be in the test database
OLD_DIAZ = fight_key("UFC", "UFC 334", "Juan Diaz", "Alatengheili")
# the three bouts re-keyed on 2026-11-05, the first day accounts were open
FF177 = "ONE Friday Fights 177 & The Inner Circle 37"
SAIPETLEK = "Saipetlek Rongsamak Orborjor Udon Thani"
OLD_CHAT = fight_key("ONE", FF177, "Chatpet Suablackmuaythai", SAIPETLEK)
NEW_CHAT = fight_key("ONE", FF177, "Chatpet NP Suablackmuaythai", SAIPETLEK)
OLD_JANK = fight_key("ONE", FF177, "Marats Jankovskis", "Retsu Sashida")
NEW_JANK = fight_key("ONE", FF177, "Marat Jankovskij", "Retsu Sashida")
OLD_HORI = fight_key("UFC", "UFC Fight Night", "Asu Almabayev", "Kyoji Horiguchi")
NEW_HORI = fight_key("UFC", "UFC Fight Night", "Kyoji Horiguchi", "Asu Almabayev")


def remap_world(w):
    """The real bouts as the database holds them: old keys without a result,
    surviving keys with the real one. Dates are relative (9 days ago) so the
    10-day sweep hasn't reached them — remap first, as the file says."""
    one = dict(starts="-9 days", seen=None, event=FF181, discipline="mt")
    w.fight(OLD_T, a="Panpayak Jitmuangnon", b="Lamnamoonlek Torfunfarm", **one)
    w.fight(OLD_T99, a="Panpayak Jitmuangnon", b="Lamnamoonlek TDet99", **one)
    w.fight(OLD_D99, a="Panpayak Jitmuangnon", b="Lamnamoonlek TDed99", **one)
    w.fight(NEW_PAN, a="Lamnamoonlek TDed99", b="Panpayak Jitmuangnon",            # Panpayak (now B) won
            winner="b", method="Decision", rnd=3, finish=False, **one)
    w.fight(OLD_GING, a="Gingsanglek Wor Kumchamnarn", b="Petmuangsri TDet99", **one)
    w.fight(NEW_GING, a="Gingsanglek Wor Kumchamnarn", b="Petmuangsri TDed99",     # Petmuangsri (B) won
            winner="b", method="Decision", rnd=3, finish=False, **one)
    ufc = dict(starts="-2 days", seen=None, promotion="UFC", event="UFC 335")
    w.fight(OLD_PAV, a="Sergei Pavlovich", b="Alex Pereira", **ufc)
    w.fight(NEW_PAV, a="Alex Pereira", b="Sergei Pavlovich",                       # Pereira (now A) by a finish in round 2
            winner="a", method=None, rnd=2, finish=True, **ufc)
    w.fight(OLD_DIAZ, a="Juan Diaz", b="Alatengheili", starts="-9 days", seen=None, promotion="UFC", event="UFC 334")


def test_remap_keys_in_the_test_are_the_ones_in_the_file():
    text = REMAP_SQL.read_text(encoding="utf-8")
    for old, new, flipped in ((OLD_T, NEW_PAN, "true"), (OLD_T99, NEW_PAN, "true"), (OLD_D99, NEW_PAN, "true"),
                              (OLD_GING, NEW_GING, "false"), (OLD_PAV, NEW_PAV, "true"),
                              (OLD_CHAT, NEW_CHAT, "false"), (OLD_JANK, NEW_JANK, "false"), (OLD_HORI, NEW_HORI, "true")):
        assert re.search(rf"\('{old}', '{new}', {flipped},", text), (old, new, flipped)


def test_remap_moves_picks_to_the_real_result_and_flips_winner_picks(w):
    remap_world(w)
    for n in (1, 2, 3, 4):
        w.player(n, balance=1000)
    picks = {
        # flipped bout, three old spellings
        "panpayak (a on old) ":       w.pick(1, OLD_T, "winner", "a", stake=100, odds=1.50, made="-20 days"),
        "lamnamoonlek (b on old)":    w.pick(2, OLD_T99, "winner", "b", stake=100, odds=2.60, made="-13 days"),
        "panpayak again":             w.pick(3, OLD_D99, "winner", "a", stake=40, odds=1.45, made="-11 days"),
        "decision, order-free":       w.pick(1, OLD_D99, "method", "Decision", stake=20, odds=1.90, made="-11 days"),
        "round 2, order-free":        w.pick(2, OLD_T, "round", "2", stake=10, odds=3.50, made="-20 days"),
        "goes the distance":          w.pick(2, OLD_T, "distance", "yes", stake=10, odds=1.90, made="-20 days"),
        # renamed only
        "gingsanglek (a)":            w.pick(1, OLD_GING, "winner", "a", stake=50, odds=1.80, made="-13 days"),
        "petmuangsri (b)":            w.pick(2, OLD_GING, "winner", "b", stake=50, odds=2.10, made="-13 days"),
        # flipped UFC bout
        "pavlovich (a on old)":       w.pick(3, OLD_PAV, "winner", "a", stake=200, odds=2.40, made="-30 days"),
        "pereira (b on old)":         w.pick(4, OLD_PAV, "winner", "b", stake=200, odds=1.60, made="-30 days"),
        "pereira by KO":              w.pick(4, OLD_PAV, "method", "KO/TKO", stake=30, odds=2.80, made="-30 days"),
        "pereira in round 2":         w.pick(4, OLD_PAV, "round", "2", stake=30, odds=3.50, made="-30 days"),
        # survivor not in the database: must be left exactly as it is
        "diaz, pair skipped":         w.pick(4, OLD_DIAZ, "winner", "a", stake=70, odds=1.70, made="-30 days"),
    }
    balances = [w.balance(n) for n in (1, 2, 3, 4)]

    report = {r["old_key"]: r for r in w.db.file(REMAP_SQL)}
    assert len(report) == 11 and {r["next_step"] for r in report.values()} == {"now run:  select settle_all();"}
    assert [w.balance(n) for n in (1, 2, 3, 4)] == balances      # the file moves picks, it pays nobody

    where = {k: w.db.rows(f"select fight_key, market, selection, status, odds, stake from public.picks where id = {i}")[0]
             for k, i in picks.items()}
    assert {k: (v["fight_key"], v["selection"], v["status"]) for k, v in where.items()} == {
        "panpayak (a on old) ":    (NEW_PAN, "b", "pending"),
        "lamnamoonlek (b on old)": (NEW_PAN, "a", "pending"),
        "panpayak again":          (NEW_PAN, "b", "pending"),
        "decision, order-free":    (NEW_PAN, "Decision", "pending"),
        "round 2, order-free":     (NEW_PAN, "2", "pending"),
        "goes the distance":       (NEW_PAN, "yes", "pending"),
        "gingsanglek (a)":         (NEW_GING, "a", "pending"),
        "petmuangsri (b)":         (NEW_GING, "b", "pending"),
        "pavlovich (a on old)":    (NEW_PAV, "b", "pending"),
        "pereira (b on old)":      (NEW_PAV, "a", "pending"),
        "pereira by KO":           (NEW_PAV, "KO/TKO", "pending"),
        "pereira in round 2":      (NEW_PAV, "2", "pending"),
        "diaz, pair skipped":      (OLD_DIAZ, "a", "pending"),
    }
    assert (where["panpayak (a on old) "]["odds"], where["panpayak (a on old) "]["stake"]) == (1.5, 100)   # untouched

    assert (report[OLD_T]["pending_before"], report[OLD_T]["picks_moved"], report[OLD_T]["stake_moved"],
            report[OLD_T]["pending_left"], report[OLD_T]["result_on_new_key"]) == ("3", "3", "120", "0", "b")
    assert (report[OLD_PAV]["picks_moved"], report[OLD_PAV]["stake_moved"], report[OLD_PAV]["flipped"]) == ("4", "460", "t")
    assert (report[OLD_DIAZ]["result_on_new_key"], report[OLD_DIAZ]["pending_before"],
            report[OLD_DIAZ]["picks_moved"], report[OLD_DIAZ]["pending_left"]) == ("NOT IN DATABASE - pair skipped", "1", "0", "1")

    # … and now settle_all() pays the right side
    assert w.settle() == 12
    assert {k: w.state(i) for k, i in picks.items()} == {
        "panpayak (a on old) ":    won(150),             # Panpayak won
        "lamnamoonlek (b on old)": LOST,
        "panpayak again":          won(58),
        "decision, order-free":    won(38),
        "round 2, order-free":     LOST,                 # went the distance
        "goes the distance":       won(19),
        "gingsanglek (a)":         LOST,
        "petmuangsri (b)":         won(105),
        "pavlovich (a on old)":    LOST,                 # Pereira won
        "pereira (b on old)":      won(320),
        "pereira by KO":           refunded(30),         # a finish, type unknown: method picks are refunded
        "pereira in round 2":      won(105),
        "diaz, pair skipped":      PENDING,              # 9 days old: the sweep takes it tomorrow
    }
    assert [w.balance(n) for n in (1, 2, 3, 4)] == [1000 + 150 + 38, 1000 + 19 + 105, 1000 + 58, 1000 + 320 + 30 + 105]


def test_remap_covers_the_bouts_rekeyed_on_the_first_day_of_accounts(w):
    """Listed under the old key for the first 12 hours accounts were open
    (2026-11-05), re-keyed that evening, results on 2026-11-06 and 11-21.
    More than 10 days ago, so without the remap these picks are refunded."""
    one = dict(starts="-38 days", seen=None, event=FF177, discipline="mt")
    w.fight(OLD_CHAT, a="Chatpet Suablackmuaythai", b=SAIPETLEK, **one)
    w.fight(NEW_CHAT, a="Chatpet NP Suablackmuaythai", b=SAIPETLEK,                # Chatpet (A) by decision
            winner="a", method="Decision", rnd=3, finish=False, **one)
    w.fight(OLD_JANK, a="Marats Jankovskis", b="Retsu Sashida", **{**one, "discipline": "kb"})
    w.fight(NEW_JANK, a="Marat Jankovskij", b="Retsu Sashida",                     # Jankovskij (A) by decision
            winner="a", method="Decision", rnd=3, finish=False, **{**one, "discipline": "kb"})
    ufc = dict(starts="-23 days", seen=None, promotion="UFC", event="UFC Fight Night")
    w.fight(OLD_HORI, a="Asu Almabayev", b="Kyoji Horiguchi", **ufc)
    w.fight(NEW_HORI, a="Kyoji Horiguchi", b="Asu Almabayev",                      # Horiguchi (now A) by decision
            winner="a", method="Decision", rnd=None, finish=False, **ufc)
    for n in (1, 2):
        w.player(n, balance=1000)
    picks = {
        "chatpet (a)":          w.pick(1, OLD_CHAT, "winner", "a", stake=100, odds=1.95, made="-39 days"),
        "saipetlek (b)":        w.pick(2, OLD_CHAT, "winner", "b", stake=100, odds=1.83, made="-39 days"),
        "jankovskis (a)":       w.pick(1, OLD_JANK, "winner", "a", stake=100, odds=1.68, made="-39 days"),
        "sashida by KO":        w.pick(2, OLD_JANK, "method", "KO/TKO", stake=50, odds=1.90, made="-39 days"),
        "almabayev (a on old)": w.pick(1, OLD_HORI, "winner", "a", stake=100, odds=2.06, made="-39 days"),
        "horiguchi (b on old)": w.pick(2, OLD_HORI, "winner", "b", stake=100, odds=1.74, made="-39 days"),
        "horiguchi distance":   w.pick(2, OLD_HORI, "distance", "yes", stake=10, odds=1.90, made="-39 days"),
    }
    report = {r["old_key"]: r for r in w.db.file(REMAP_SQL)}
    assert [(report[k]["picks_moved"], report[k]["pending_left"], report[k]["flipped"], report[k]["result_on_new_key"])
            for k in (OLD_CHAT, OLD_JANK, OLD_HORI)] == [("2", "0", "f", "a"), ("2", "0", "f", "a"), ("3", "0", "t", "a")]
    assert {k: tuple(w.db.rows(f"select fight_key, selection from public.picks where id = {i}")[0].values())
            for k, i in picks.items()} == {
        "chatpet (a)": (NEW_CHAT, "a"), "saipetlek (b)": (NEW_CHAT, "b"),
        "jankovskis (a)": (NEW_JANK, "a"), "sashida by KO": (NEW_JANK, "KO/TKO"),
        "almabayev (a on old)": (NEW_HORI, "b"), "horiguchi (b on old)": (NEW_HORI, "a"),
        "horiguchi distance": (NEW_HORI, "yes"),
    }
    assert w.settle() == 7
    assert {k: w.state(i) for k, i in picks.items()} == {
        "chatpet (a)": won(195), "saipetlek (b)": LOST,
        "jankovskis (a)": won(168), "sashida by KO": LOST,
        "almabayev (a on old)": LOST, "horiguchi (b on old)": won(174), "horiguchi distance": won(19),
    }
    assert (w.balance(1), w.balance(2)) == (1000 + 195 + 168, 1000 + 174 + 19)


def test_without_the_remap_respelled_bouts_are_refunded_and_flipped_ones_settled(w):
    """The wrong order: the new setup.sql is pasted and settle_all() runs
    before the remap. A bout that was only flipped still settles on the real
    result (flipped_twin). A respelled name can't be recognised by the
    database, so those picks are refunded for good — why the remap is first."""
    one = dict(starts="-38 days", seen=None, event=FF177, discipline="mt")
    w.fight(OLD_CHAT, a="Chatpet Suablackmuaythai", b=SAIPETLEK, **one)
    w.fight(NEW_CHAT, a="Chatpet NP Suablackmuaythai", b=SAIPETLEK, winner="a", method="Decision", rnd=3, finish=False, **one)
    ufc = dict(starts="-23 days", seen=None, promotion="UFC", event="UFC Fight Night")
    w.fight(OLD_HORI, a="Asu Almabayev", b="Kyoji Horiguchi", **ufc)
    w.fight(NEW_HORI, a="Kyoji Horiguchi", b="Asu Almabayev", winner="a", method="Decision", rnd=None, finish=False, **ufc)
    w.player(1, balance=1000)
    respelled = w.pick(1, OLD_CHAT, "winner", "a", stake=100, odds=1.95, made="-39 days")
    flipped = w.pick(1, OLD_HORI, "winner", "b", stake=100, odds=1.74, made="-39 days")
    assert w.settle() == 2
    assert (w.state(respelled), w.state(flipped)) == (refunded(100), won(174))
    report = {r["old_key"]: r for r in w.db.file(REMAP_SQL)}             # too late for the respelled one
    assert [(report[k]["picks_moved"], report[k]["already_settled"]) for k in (OLD_CHAT, OLD_HORI)] == [("0", "1"), ("0", "1")]
    assert w.settle() == 0
    assert (w.state(respelled), w.state(flipped), w.balance(1)) == (refunded(100), won(174), 1274)


def test_remap_twice_changes_nothing_the_second_time(w):
    remap_world(w)
    w.player(1, balance=1000)
    a = w.pick(1, OLD_T, "winner", "a", stake=100, odds=1.50, made="-20 days")
    b = w.pick(1, OLD_PAV, "winner", "b", stake=100, odds=1.60, made="-20 days")
    w.take(1, OLD_D99, "a", made="-11 days")
    w.db.run(f"insert into public.fan_scores (fight_key, round, user_id, pick) values ('{OLD_D99}', 1, '{uid(1)}', 'a109');")
    w.db.file(REMAP_SQL)
    after_first = w.everything()
    second = w.db.file(REMAP_SQL)
    assert w.everything() == after_first
    assert {(r["pending_before"], r["picks_moved"], r["takes_moved"], r["takes_closed"], r["scorecards"]) for r in second} == {
        ("0", "0", "0", "0", "0")}
    # a winner pick flipped once, not back again
    assert [w.db.value(f"select selection from public.picks where id = {i}") for i in (a, b)] == ["b", "a"]
    assert w.settle() == 2
    assert (w.state(a), w.state(b), w.balance(1)) == (won(150), won(160), 1310)
    # and running it after settlement is harmless too
    settled = w.everything()
    w.db.file(REMAP_SQL)
    assert w.everything() == settled


def test_remap_leaves_already_settled_picks_alone(w):
    """Run in the wrong order (the sweep got there first): refunded picks
    stay refunded, and the report says how many."""
    remap_world(w)
    w.player(1, balance=1000)
    w.db.run(f"update public.fights set starts_at = now() - interval '11 days' where fight_key = '{OLD_T}';")
    p = w.pick(1, OLD_T, "winner", "a", stake=100, odds=1.50, made="-20 days")
    assert w.settle() == 1                                         # swept
    report = {r["old_key"]: r for r in w.db.file(REMAP_SQL)}
    assert (report[OLD_T]["pending_before"], report[OLD_T]["picks_moved"], report[OLD_T]["already_settled"]) == ("0", "0", "1")
    assert w.db.value(f"select fight_key from public.picks where id = {p}") == OLD_T
    assert (w.state(p), w.balance(1)) == (refunded(100), 1100)
    assert w.settle() == 0


def test_remap_takes_one_per_player_per_fight(w):
    remap_world(w)
    for n in (1, 2, 3, 4):
        w.player(n)
    # player 1: one take on an old spelling -> moves, side flipped
    simple = w.take(1, OLD_T, "a", made="-20 days", body="Panpayak all day")
    # player 2: takes on two old spellings -> the newest moves, the older is closed
    older = w.take(2, OLD_T, "a", made="-20 days", body="first thought")
    newer = w.take(2, OLD_D99, "b", made="-11 days", body="changed my mind")
    # player 3: already has a take on the surviving fight (graded) -> the old one is closed, not moved
    kept = w.take(3, NEW_PAN, "b", made="-10 days", body="posted after the rename")
    w.db.run(f"update public.takes set status = 'aged_well' where id = {kept};")
    clash = w.take(3, OLD_T99, "b", made="-13 days", body="posted before the rename")
    # player 4: renamed-only bout -> moves, side kept; plus votes that must follow the take
    plain = w.take(4, OLD_GING, "b", made="-13 days", body="Petmuangsri by decision")
    w.db.run(f"insert into public.take_votes (take_id, user_id) values ({plain}, '{uid(1)}'), ({plain}, '{uid(2)}');")
    # and a take on the skipped pair
    skipped = w.take(4, OLD_DIAZ, "a", made="-30 days")

    report = {r["old_key"]: r for r in w.db.file(REMAP_SQL)}
    got = {r["id"]: (r["fight_key"], r["side"], r["status"])
           for r in w.db.rows("select id, fight_key, side, status from public.takes")}
    assert got == {
        simple:  (NEW_PAN, "b", "open"),
        older:   (OLD_T, "a", "void"),
        newer:   (NEW_PAN, "a", "open"),
        kept:    (NEW_PAN, "b", "aged_well"),
        clash:   (OLD_T99, "b", "void"),
        plain:   (NEW_GING, "b", "open"),
        skipped: (OLD_DIAZ, "a", "open"),
    }
    assert w.db.value(f"select count(*) from public.take_votes where take_id = {plain}") == 2
    assert (report[OLD_T]["takes_moved"], report[OLD_T]["takes_closed"]) == ("1", "1")
    assert (report[OLD_D99]["takes_moved"], report[OLD_T99]["takes_closed"], report[OLD_GING]["takes_moved"]) == ("1", "1", "1")

    w.settle()                                                      # grades the moved takes on the real result
    assert [w.take_status(t) for t in (simple, newer, plain, kept)] == ["aged_well", "aged_badly", "aged_well", "aged_well"]


def test_remap_scorecards(w):
    remap_world(w)
    for n in (1, 2):
        w.player(n)
    w.db.run(f"""
      insert into public.fan_scores (fight_key, round, user_id, pick, updated_at) values
        ('{OLD_D99}', 1, '{uid(1)}', 'a108', now() - interval '9 days'),   -- flipped bout: becomes b108
        ('{OLD_D99}', 2, '{uid(1)}', 'even', now() - interval '9 days'),
        ('{OLD_D99}', 3, '{uid(1)}', 'b109', now() - interval '9 days'),
        ('{OLD_D99}', 0, '{uid(1)}', 'a2',   now() - interval '9 days'),   -- verdict: becomes b2
        ('{OLD_T}',   0, '{uid(1)}', 'draw', now() - interval '20 days'),  -- older card for the same round: dropped
        ('{OLD_T99}', 1, '{uid(2)}', 'b108', now() - interval '13 days'),  -- player 2 already scored round 1 on the survivor
        ('{NEW_PAN}', 1, '{uid(2)}', 'a109', now() - interval '8 days'),
        ('{OLD_GING}', 1, '{uid(2)}', 'a109', now() - interval '9 days'),  -- renamed only: unchanged
        ('{OLD_DIAZ}', 1, '{uid(2)}', 'a109', now() - interval '9 days');  -- skipped pair: untouched
    """)
    report = {r["old_key"]: r for r in w.db.file(REMAP_SQL)}
    cards = {(r["fight_key"], r["round"], int(r["user_id"][-2:])): r["pick"]
             for r in w.db.rows("select fight_key, round, user_id, pick from public.fan_scores")}
    assert cards == {
        (NEW_PAN, 1, 1): "b108", (NEW_PAN, 2, 1): "even", (NEW_PAN, 3, 1): "a109", (NEW_PAN, 0, 1): "b2",
        (NEW_PAN, 1, 2): "a109",
        (NEW_GING, 1, 2): "a109",
        (OLD_DIAZ, 1, 2): "a109",
    }
    assert (report[OLD_D99]["scorecards"], report[OLD_T]["scorecards"], report[OLD_DIAZ]["scorecards"]) == ("4", "1", "0")


def test_remap_and_count_work_on_a_database_without_last_seen_at(w):
    """The one-off files are meant to be run BEFORE the new setup.sql, on the
    database as it is today: no last_seen_at column, no fight_expired()."""
    remap_world(w)
    w.player(1, balance=1000)
    p = w.pick(1, OLD_PAV, "winner", "b", stake=100, odds=1.60, made="-20 days")
    q = w.pick(1, OLD_T, "winner", "a", stake=100, odds=1.50, made="-20 days")
    w.db.run("drop function public.fight_expired(public.fights, timestamptz);\n"
             "alter table public.fights drop column last_seen_at;")
    assert {r["fight_key"] for r in w.db.file(COUNT_SQL)} == {OLD_T}       # UFC 335 started under 3 days ago
    w.db.file(REMAP_SQL)
    assert [w.db.value(f"select fight_key || ' ' || selection from public.picks where id = {i}") for i in (p, q)] == [
        f"{NEW_PAV} a", f"{NEW_PAN} b"]
    # moved, not yet paid: now waiting on the surviving fight for settle_all()
    assert {r["fight_key"] for r in w.db.file(COUNT_SQL)} == {NEW_PAN}


def test_remap_rolls_back_completely_if_anything_fails(w):
    """One transaction: a failure half-way leaves every pick where it was."""
    remap_world(w)
    w.player(1, balance=1000)
    w.pick(1, OLD_T, "winner", "a", stake=100, odds=1.50, made="-20 days")
    w.take(1, OLD_T, "a", made="-20 days")
    # make step 2 (takes) blow up after step 1 (picks) has already run
    w.db.run("create function public.boom() returns trigger language plpgsql as $f$ begin raise exception 'boom'; end $f$;\n"
             "create trigger boom before update on public.takes for each row execute function public.boom();")
    before = w.everything()
    with pytest.raises(SqlError, match="boom"):
        w.db.file(REMAP_SQL)
    assert w.everything() == before


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", *sys.argv[1:]]))
