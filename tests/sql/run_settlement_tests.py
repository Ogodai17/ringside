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
RESETTLE_SQL = ROOT / "supabase" / "oneoff" / "2026-12-16-resettle-picks-settled-before-a-correction.sql"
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

    def rows(self, query: str, before: str = "") -> list[dict]:
        """One SELECT -> list of dicts (through json, so numbers stay numbers).
        `before`: statements to run first, such as "set role anon;"."""
        out = self.run(f"\\pset tuples_only on\n\\pset format unaligned\n{before}\n"
                       f"select coalesce(json_agg(_r), '[]'::json) from ({query}) _r;")
        return json.loads(out)

    def value(self, query: str, before: str = ""):
        rows = self.rows(query, before)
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
                                  "public.flipped_twin(f, f) from public.fights f",
                                  "public.correction_ready(f) from public.fights f",
                                  "public.pick_outcome('winner', 'a', 'a', null, null, null)",
                                  "public.pick_payout('won', 100, 2.0)",
                                  "public.take_grade('a', 'a')",
                                  f"public.move_balance('{uid(1)}', 1000000)",
                                  "public.fight_closed(f) from public.fights f",
                                  "public.fan_score_counts(f, 1) from public.fights f",
                                  "public.settled_on_this_fight(null::public.picks, f) from public.fights f"])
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


def test_players_can_read_only_these_tables_and_columns(w):
    """Everything the public key (anon) and a signed-in player
    (authenticated) can do to a table directly, column by column. Row level
    security narrows accounts and picks further to the player's own rows.
    Everything else goes through the functions. Supabase gives both roles
    every privilege on a new table unless setup.sql takes it away, so a
    table added without a revoke shows up here."""
    granted = {}
    for r in w.db.rows("select grantee, table_name, column_name, privilege_type from information_schema.column_privileges"
                       " where table_schema = 'public' and grantee in ('anon', 'authenticated', 'PUBLIC')"):
        granted.setdefault((r["grantee"], r["privilege_type"], r["table_name"]), set()).add(r["column_name"])
    columns = {t: {r["column_name"] for r in w.db.rows("select column_name from information_schema.columns"
                                                       f" where table_schema = 'public' and table_name = '{t}'")}
               for t in ("fights", "accounts", "picks")}
    assert granted == {
        ("anon", "SELECT", "fights"): columns["fights"],
        ("authenticated", "SELECT", "fights"): columns["fights"],
        ("authenticated", "SELECT", "accounts"): columns["accounts"],
        ("authenticated", "SELECT", "picks"): columns["picks"],
        ("anon", "SELECT", "profiles"): {"username"},
        ("authenticated", "SELECT", "profiles"): {"username"},
    }
    assert w.db.rows("select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace"
                     " where n.nspname = 'public' and c.relkind = 'r' and not c.relrowsecurity") == []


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



# ── corrections: a result that changes after picks were settled ────────────
#
# settle_all() settles a pick again when its fight's result has changed and
# the change came within 14 days of the start (correction_window); a
# correction that pays out also waits until the change has stood for 12
# hours (correction_ready), one that takes winnings back doesn't. The tests below write a result, settle, change the
# result and date the change back past the 12 hours, as the next day's run
# would find it.

def correct(w, key, ago="-13 hours", **result):
    """Change a fight's result the way the sync job's upsert does, then date
    the change `ago` (the trigger stamped it with the real clock)."""
    cols = {"winner": "result_winner", "method": "result_method", "rnd": "result_round", "finish": "result_finish"}
    sets = ", ".join(f"{cols[k]} = {lit(result.get(k))}" for k in cols)
    w.db.run(f"update public.fights set {sets} where fight_key = {lit(key)};")
    if ago is not None:
        w.db.run(f"update public.fights set result_changed_at = {w.at(ago)} where fight_key = {lit(key)};")


def log(w, pick_id=None):
    where = f"where pick_id = {pick_id}" if pick_id is not None else ""
    return w.db.rows("select pick_id, reason, old_status, old_payout, new_status, new_payout, balance_change, shortfall,"
                     f" result_winner, result_method from public.settlement_log {where} order by id")


def credited(w, pick_id):
    return w.db.value(f"select credited from public.picks where id = {pick_id}")


def expected(result_name):
    """(state of each SLIP line, total paid) under one of RESULTS."""
    _, outcomes = RESULTS[result_name]
    states, paid = [], 0
    for (_, _, stake, cents), o in zip(SLIP, outcomes.split()):
        payout = {"W": stake * cents // 100, "V": stake, "L": 0, "P": 0}[o]
        states.append({"W": won(payout), "V": refunded(stake), "L": LOST, "P": PENDING}[o])
        paid += payout
    return states, paid


# Every result a bout can end on (a cancelled bout is never corrected, and
# "winner only" can't be reached by a correction without something known
# going missing — both tested on their own below).
CORRECTABLE = ["KO in round 2", "submission in round 1", "decision (ONE)", "decision (UFC, no round)",
               "finish of unknown type", "draw", "no contest"]


@pytest.mark.parametrize("first,then", [(a, b) for a in CORRECTABLE for b in CORRECTABLE if a != b])
def test_every_pick_ends_up_exactly_as_if_the_corrected_result_had_come_first(w, first, then):
    """Every market, every transition: lost->won, won->lost, won->refund,
    refund->won (a draw or No Contest that turns out to have a winner), a
    method or round alone put right, an unknown method filled in. The
    picks end up exactly as on the corrected result, the balance moves by
    exactly the difference, and the log explains every Chang."""
    start = 5000 - sum(stake for _, _, stake, _ in SLIP)
    w.player(1, balance=start)
    w.player(2, balance=777)
    w.fight("fcor1", starts="-2 days", **RESULTS[first][0])
    ids = [w.pick(1, "fcor1", m, sel, stake, cents / 100) for m, sel, stake, cents in SLIP]
    w.settle()
    first_states, first_paid = expected(first)
    assert [w.state(i) for i in ids] == first_states
    assert w.balance(1) == start + first_paid

    correct(w, "fcor1", **RESULTS[then][0])
    states, paid = expected(then)
    if then == "finish of unknown type":
        # the method that was known is gone: a hiccup, not a correction
        states, paid = first_states, first_paid
    changed = sum(a != b for a, b in zip(first_states, states))
    assert w.settle() == changed
    assert [w.state(i) for i in ids] == states
    assert w.balance(1) == start + paid
    assert w.balance(2) == 777
    for i, (_, _, stake, cents) in zip(ids, SLIP):
        rows = log(w, i)
        assert sum(r["balance_change"] for r in rows) == credited(w, i) == w.state(i)[1]
        assert [r["reason"] for r in rows] == ["settled"] + ["corrected"] * (len(rows) - 1)
        assert len(rows) <= 2
    if then != "finish of unknown type":                       # each pick remembers what it was settled on
        assert w.db.value("select count(*) from public.picks p join public.fights f using (fight_key) where"
                          " (p.judged_winner, p.judged_method, p.judged_round, p.judged_finish) is distinct from"
                          " (f.result_winner, f.result_method, f.result_round, f.result_finish)") == 0
    before = w.everything()
    assert w.settle() == 0                                     # a second run changes nothing
    assert w.everything() == before


def test_a_winner_swapped_like_ff180_is_settled_again(w):
    """A winner swap like ONE Friday Fights 180 (Caliskan v Onodera, first
    written as a win for Onodera (b), corrected to Caliskan (a)) on a
    database that already has this version. The real FF180 was corrected
    BEFORE this version was pasted: see
    test_ff180_corrected_before_this_version_is_listed_then_fixed_by_the_one_off."""
    for n in (1, 2, 3):
        w.player(n, balance=900)
    w.fight("f2jpxib", starts="-3 days", a="Efe Caliskan", b="Fuga Onodera", odds=(2.40, 1.55),
            winner="b", method="KO/TKO", rnd=2)
    on_caliskan = w.pick(1, "f2jpxib", "winner", "a", stake=100, odds=2.40)
    on_onodera = w.pick(2, "f2jpxib", "winner", "b", stake=100, odds=1.55)
    by_ko = w.pick(3, "f2jpxib", "method", "KO/TKO", stake=100, odds=2.80)
    assert w.settle() == 3
    assert (w.balance(1), w.balance(2), w.balance(3)) == (900, 1055, 1180)
    correct(w, "f2jpxib", winner="a", method="KO/TKO", rnd=2)
    assert w.settle() == 2                                     # the KO pick was right either way
    assert (w.state(on_caliskan), w.state(on_onodera), w.state(by_ko)) == (won(240), LOST, won(280))
    assert (w.balance(1), w.balance(2), w.balance(3)) == (1140, 900, 1180)
    assert log(w, on_onodera)[-1] == {
        "pick_id": on_onodera, "reason": "corrected", "old_status": "won", "old_payout": 155,
        "new_status": "lost", "new_payout": 0, "balance_change": -155, "shortfall": 0,
        "result_winner": "a", "result_method": "KO/TKO"}


def test_an_unknown_method_filled_in_later_settles_the_refunded_method_picks(w):
    """UFC wrote 'a finish in round 2' first; the method came later (the
    result-parsing change fills it in from the play-by-play)."""
    w.player(1, balance=4850)
    w.fight("fufc1", starts="-2 days", promotion="UFC", event="UFC Test", winner="a", rnd=2, finish=True)
    ko, sub, dec = (w.pick(1, "fufc1", "method", m, stake=50, odds=2.80) for m in ("KO/TKO", "Submission", "Decision"))
    assert w.settle() == 3
    assert [w.state(i) for i in (ko, sub, dec)] == [refunded(50)] * 3
    correct(w, "fufc1", winner="a", method="KO/TKO", rnd=2, finish=True)
    assert w.settle() == 3
    assert [w.state(i) for i in (ko, sub, dec)] == [won(140), LOST, LOST]
    assert w.balance(1) == 4850 + 140


def test_a_pending_method_pick_is_never_called_lost_on_an_unknown_method(w):
    """What today's rules do with a method pick when the method is not known:
    with neither method nor finish it waits, with a finish of unknown type
    it is refunded — never 'lost'. So no method pick is wrongly lost today."""
    w.player(1, balance=4900)
    w.fight("fnull1", starts="-1 day", winner="a")
    w.fight("fnull2", starts="-1 day", winner="a", rnd=1, finish=True)
    waits, refund = w.pick(1, "fnull1", "method", "Decision", stake=50), w.pick(1, "fnull2", "method", "Decision", stake=50)
    w.settle()
    assert (w.state(waits), w.state(refund)) == (PENDING, refunded(50))


def test_a_correction_waits_until_it_has_stood_for_12_hours(w):
    w.player(1, balance=900)
    w.fight("fhold1", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fhold1", "winner", "a", stake=100, odds=2.00)
    w.settle()
    correct(w, "fhold1", ago=None, winner="a", method="Decision", rnd=3, finish=False)    # stamped just now
    assert w.settle() == 0
    assert w.state(p) == LOST
    w.db.run(f"update public.fights set result_changed_at = {w.at('-11 hours')} where fight_key = 'fhold1';")
    assert w.settle() == 0
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')} where fight_key = 'fhold1';")
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (won(200), 1100)


def test_winnings_are_taken_back_in_the_run_that_sees_the_correction(w):
    """The site shows the corrected result in the same run that syncs it.
    If taking the winnings back waited 12 hours too, a player could see it
    coming and stake the winnings elsewhere first: the balance can't go
    below 0, so what was spent could never be taken back (and a winning
    second pick would keep paying). So a correction that takes money back is
    made at once; only one that pays out waits the 12 hours."""
    w.player(1, balance=0)
    w.fight("fdodge", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    w.fight("fnext", starts="+2 days")
    p = w.pick(1, "fdodge", "winner", "b", stake=100, odds=10.00)
    w.settle()
    assert w.balance(1) == 1000
    correct(w, "fdodge", ago=None, winner="a", method="Decision", rnd=3, finish=False)   # stamped just now
    assert w.settle() == 1
    assert (w.state(p), w.balance(1), credited(w, p)) == (LOST, 0, 0)
    assert "Not enough Chang" in w.db.error(place(w, 1, "fnext", 1000))
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')} where fight_key = 'fdodge';")
    assert w.settle() == 0
    assert [r["reason"] for r in log(w, p)] == ["settled", "corrected"]


def test_a_result_that_flips_back_within_12_hours_pays_back_what_was_taken(w):
    """A wrong result that is put right again the same day: the winnings
    taken back at once are paid back once the right result has stood for
    12 hours — exactly what was taken, nothing more."""
    w.player(1, balance=900)
    w.fight("fflip1", starts="-2 days", winner="a", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fflip1", "winner", "a", stake=100, odds=2.00)
    w.settle()
    correct(w, "fflip1", ago=None, winner="b", method="Decision", rnd=3, finish=False)
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (LOST, 900)
    correct(w, "fflip1", ago=None, winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 0                                     # paying out waits the 12 hours
    assert (w.state(p), w.balance(1)) == (LOST, 900)
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')} where fight_key = 'fflip1';")
    assert w.settle() == 1
    assert (w.state(p), w.balance(1), credited(w, p)) == (won(200), 1100, 200)
    assert [r["reason"] for r in log(w, p)] == ["settled", "corrected", "corrected"]


def test_a_payout_correction_still_waits_while_the_result_keeps_changing(w):
    """Every change starts the 12 hours again, for a payout."""
    w.player(1, balance=900)
    w.fight("fflip2", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fflip2", "winner", "a", stake=100, odds=2.00)
    w.settle()
    correct(w, "fflip2", ago="-11 hours", winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 0
    correct(w, "fflip2", ago=None, winner="a", method="KO/TKO", rnd=1, finish=True)
    assert w.settle() == 0
    assert (w.state(p), w.balance(1)) == (LOST, 900)


def test_a_payout_that_flips_back_within_12_hours_changes_nothing(w):
    """A lost pick whose result flips to its fighter and back the same day:
    nothing was ever paid out, nothing was taken back."""
    w.player(1, balance=900)
    w.fight("fflip3", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fflip3", "winner", "a", stake=100, odds=2.00)
    w.settle()
    correct(w, "fflip3", ago=None, winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 0
    correct(w, "fflip3", ago=None, winner="b", method="Decision", rnd=3, finish=False)
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')} where fight_key = 'fflip3';")
    assert w.settle() == 0
    assert (w.state(p), w.balance(1), [r["reason"] for r in log(w, p)]) == (LOST, 900, ["settled"])


@pytest.mark.parametrize("changed,corrected", [("-145 hours", True),     # 13 days 23 hours after the start
                                               ("-143 hours", False)])   # 14 days 1 hour after the start
def test_a_correction_counts_only_within_14_days_of_the_start(w, changed, corrected):
    w.player(1, balance=900)
    w.fight("fedge1", starts="-20 days", seen="-19 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fedge1", "winner", "a", stake=100, odds=2.00, made="-21 days")
    w.settle()
    correct(w, "fedge1", ago=changed, winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == int(corrected)
    assert w.state(p) == (won(200) if corrected else LOST)


def test_a_fight_without_any_date_is_never_corrected(w):
    w.player(1, balance=900)
    w.fight("fnodate", starts=None, winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fnodate", "winner", "a", stake=100)
    w.settle()
    correct(w, "fnodate", winner="a", method="Decision", rnd=3, finish=False)
    assert (w.settle(), w.state(p)) == (0, LOST)


def test_a_sweep_refund_stays_refunded_whatever_result_turns_up(w):
    """The safety net's refunds are final: the player has had the stake back."""
    w.player(1, balance=800)
    w.fight("fsw1", starts="-11 days", seen="-11 days")                          # no result for 10 days
    w.fight("fsw2", starts="-11 days", seen="-11 days", event="ONE Other Night", winner="a")   # winner only
    nothing = w.pick(1, "fsw1", "winner", "a", stake=100, made="-12 days")
    method = w.pick(1, "fsw2", "method", "KO/TKO", stake=100, made="-12 days")
    assert w.settle() == 2
    assert (w.state(nothing), w.state(method), w.balance(1)) == (refunded(100), refunded(100), 1000)
    correct(w, "fsw1", ago="-2 hours", winner="a", method="KO/TKO", rnd=1, finish=True)
    correct(w, "fsw2", ago="-2 hours", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')};")
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before
    assert [r["reason"] for r in log(w)] == ["swept", "swept"]


@pytest.mark.parametrize("first,then", [
    (dict(winner="void"), dict(winner="a", method="KO/TKO", rnd=1, finish=True)),
    (dict(winner="a", method="KO/TKO", rnd=1, finish=True), dict(winner="void")),
])
def test_a_cancelled_bout_is_never_settled_again_but_the_log_says_so_once(w, first, then):
    w.player(1, balance=900)
    w.fight("fvoid1", starts="-2 days", **first)
    p = w.pick(1, "fvoid1", "winner", "a", stake=100)
    w.settle()
    settled = w.state(p)
    correct(w, "fvoid1", **then)
    before = w.everything()
    assert w.settle() == 0
    assert w.everything()[:2] == before[:2]                            # picks and balances untouched
    assert [r["reason"] for r in log(w, p)] == ["settled", "not_corrected"]
    assert w.settle() == 0
    assert [r["reason"] for r in log(w, p)] == ["settled", "not_corrected"]   # said once
    assert w.state(p) == settled


@pytest.mark.parametrize("then", [
    dict(winner="a"),                                                   # method, round, finish gone
    dict(winner="a", method="KO/TKO", rnd=None, finish=True),           # round gone
    dict(winner="b", method=None, rnd=2, finish=True),                  # method gone, winner changed too
])
def test_something_known_that_goes_missing_never_unsettles_anything(w, then):
    w.player(1, balance=4700)
    w.fight("fgone2", starts="-2 days", winner="a", method="KO/TKO", rnd=2, finish=True)
    ids = [w.pick(1, "fgone2", m, sel, stake=50) for m, sel in
           (("winner", "a"), ("method", "KO/TKO"), ("round", "2"), ("distance", "no"), ("distance", "yes"), ("winner", "b"))]
    w.settle()
    correct(w, "fgone2", **then)
    before = w.everything()
    assert w.settle() == 0
    assert w.everything()[:2] == before[:2]


def test_taking_winnings_back_stops_at_zero_and_a_flipping_result_never_pays_twice(w):
    """The player spends the winnings before the correction. The balance
    stops at 0, the rest is logged as a shortfall and not chased; every
    later change moves the balance against what was really paid, so going
    back and forth can't pay out more than once."""
    w.player(1, balance=0)
    w.fight("fshort", starts="-3 days", winner="a", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fshort", "winner", "a", stake=100, odds=2.00)
    w.settle()
    assert w.balance(1) == 200
    w.db.run(f"update public.accounts set balance = 50 where user_id = '{uid(1)}';")     # spent 150 elsewhere
    correct(w, "fshort", winner="b", method="Decision", rnd=3, finish=False)
    assert w.settle() == 1
    assert (w.state(p), w.balance(1), credited(w, p)) == (LOST, 0, 150)
    assert log(w, p)[-1]["balance_change"] == -50 and log(w, p)[-1]["shortfall"] == 150
    correct(w, "fshort", winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 1
    assert (w.state(p), w.balance(1), credited(w, p)) == (won(200), 50, 200)      # +50: what was really missing
    correct(w, "fshort", winner="b", method="Decision", rnd=3, finish=False)
    w.settle()
    assert (w.state(p), w.balance(1), credited(w, p)) == (LOST, 0, 150)
    assert sum(r["balance_change"] for r in log(w, p)) == credited(w, p)
    # a correction that doesn't change what the pick is worth chases nothing
    correct(w, "fshort", winner="b", method="Decision", rnd=None, finish=False)
    w.db.run(f"update public.accounts set balance = 1000 where user_id = '{uid(1)}';")
    assert w.settle() == 0
    assert (w.balance(1), credited(w, p)) == (1000, 150)


def test_a_correction_cannot_overflow_a_full_balance(w):
    w.player(1, balance=INT_MAX - 10)
    w.fight("fcap", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fcap", "winner", "a", stake=1000, odds=2.00)
    w.settle()
    correct(w, "fcap", winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 1
    assert (w.state(p), w.balance(1), credited(w, p)) == (won(2000), INT_MAX, 10)


def test_money_is_conserved_through_corrections(w):
    """For every player: balance now = balance before settlement + everything
    the log says settlement added. And for every pick, the log adds up to
    what it says was credited."""
    starts = {n: 1000 * n for n in range(1, 6)}
    for n, b in starts.items():
        w.player(n, balance=b)
    w.fight("fmc1", starts="-2 days", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.fight("fmc2", starts="-2 days", winner="draw", method="Draw", rnd=3, finish=False)
    w.fight("fmc3", starts="-2 days", winner="b", rnd=2, finish=True)
    w.fight("fmc4", starts="-12 days", seen="-12 days", event="ONE Old Night")
    for n in starts:
        for key in ("fmc1", "fmc2", "fmc3", "fmc4"):
            for m, sel in (("winner", "ab"[n % 2]), ("method", "KO/TKO"), ("round", "1"), ("distance", "no")):
                w.pick(n, key, m, sel, stake=10 * n + 1, odds=2.35, made="-13 days")
    w.settle()
    correct(w, "fmc1", winner="b", method="Submission", rnd=1, finish=True)
    correct(w, "fmc2", winner="a", method="Decision", rnd=3, finish=False)
    correct(w, "fmc3", winner="b", method="KO/TKO", rnd=2, finish=True)
    correct(w, "fmc4", winner="a", method="KO/TKO", rnd=1, finish=True)       # swept before: stays refunded
    w.db.run(f"update public.accounts set balance = 0 where user_id = '{uid(1)}';")   # one player spent it all
    last = w.db.value("select max(id) from public.settlement_log")
    w.settle()
    for n, b in starts.items():
        since = last if n == 1 else 0
        added = w.db.value(f"select coalesce(sum(balance_change), 0) from public.settlement_log "
                           f"where user_id = '{uid(n)}' and id > {since}")
        assert w.balance(n) == (0 if n == 1 else b) + added
    rows = w.db.rows("select p.id, p.credited, coalesce(sum(l.balance_change), 0) as logged from public.picks p "
                     "left join public.settlement_log l on l.pick_id = p.id group by p.id, p.credited")
    assert all(r["credited"] == r["logged"] for r in rows)
    # player 1: shortfalls are the only thing that didn't come back
    short = w.db.value(f"select sum(shortfall) from public.settlement_log where user_id = '{uid(1)}'")
    assert short > 0
    assert w.db.value("select count(*) from public.settlement_log where reason = 'corrected' and fight_key = 'fmc4'") == 0


def test_two_runs_at_the_same_moment_apply_a_correction_once(w):
    """The sync job on a schedule and on a push can overlap. The second run
    waits for the first one's lock on the pick, then finds it done."""
    import time
    w.player(1, balance=900)
    w.fight("fconc", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fconc", "winner", "a", stake=100, odds=2.00)
    w.settle()
    correct(w, "fconc", winner="a", method="Decision", rnd=3, finish=False)
    psql = ["psql", "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-d", w.db.url]
    first = subprocess.Popen(psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    first.stdin.write("set application_name = 'paf_first';\nset role service_role;\nbegin;\nselect public.settle_all();\n")
    first.stdin.flush()

    def state_of(app):
        return w.db.rows(f"select state, wait_event_type from pg_stat_activity where application_name = '{app}'")

    for _ in range(200):
        if state_of("paf_first") == [{"state": "idle in transaction", "wait_event_type": "Client"}]:
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"first run never finished its settle_all: {state_of('paf_first')}")
    second = subprocess.Popen(psql + ["-c", "set application_name = 'paf_second'", "-c", "set role service_role",
                                      "-c", "select public.settle_all()"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for _ in range(200):
        if state_of("paf_second") and state_of("paf_second")[0]["wait_event_type"] == "Lock":
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"second run did not wait for the first: {state_of('paf_second')}")
    out1, err1 = first.communicate("commit;\n", timeout=30)
    out2, err2 = second.communicate(timeout=30)
    assert first.returncode == 0 and second.returncode == 0, (err1, err2)
    assert (out1.split(), out2.split()) == (["1"], ["0"])
    assert (w.state(p), w.balance(1)) == (won(200), 1100)
    assert [r["reason"] for r in log(w, p)] == ["settled", "corrected"]


# ── corrections: the settlement log ─────────────────────────────────────────

def test_every_settlement_refund_and_correction_is_logged(w):
    w.player(1, balance=700)
    w.fight("flog1", starts="-2 days", winner="a", method="Decision", rnd=3, finish=False)
    w.fight("flog2", starts="-12 days", seen="-12 days", event="ONE Old Night")
    a = w.pick(1, "flog1", "winner", "a", stake=100, odds=1.80)
    b = w.pick(1, "flog1", "distance", "yes", stake=100, odds=1.90)
    c = w.pick(1, "flog2", "winner", "a", stake=100, made="-13 days")
    w.settle()
    correct(w, "flog1", winner="b", method="Decision", rnd=3, finish=False)
    w.settle()
    assert log(w) == [
        {"pick_id": a, "reason": "settled", "old_status": "pending", "old_payout": 0, "new_status": "won",
         "new_payout": 180, "balance_change": 180, "shortfall": 0, "result_winner": "a", "result_method": "Decision"},
        {"pick_id": b, "reason": "settled", "old_status": "pending", "old_payout": 0, "new_status": "won",
         "new_payout": 190, "balance_change": 190, "shortfall": 0, "result_winner": "a", "result_method": "Decision"},
        {"pick_id": c, "reason": "swept", "old_status": "pending", "old_payout": 0, "new_status": "void",
         "new_payout": 100, "balance_change": 100, "shortfall": 0, "result_winner": None, "result_method": None},
        {"pick_id": a, "reason": "corrected", "old_status": "won", "old_payout": 180, "new_status": "lost",
         "new_payout": 0, "balance_change": -180, "shortfall": 0, "result_winner": "b", "result_method": "Decision"},
    ]
    assert w.balance(1) == 700 + 190 + 100
    pick = w.db.rows(f"select settled_by, judged_winner, corrected_at is not null as corrected, "
                     f"settled_at < corrected_at as first_time_kept from public.picks where id = {a}")[0]
    assert pick == {"settled_by": "result", "judged_winner": "b", "corrected": True, "first_time_kept": True}
    assert w.db.value(f"select settled_by from public.picks where id = {c}") == "sweep"


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_players_cannot_read_or_write_the_log(w, role):
    w.player(1, balance=900)
    w.fight("flog3", starts="-2 days", winner="a", method="Decision", rnd=3, finish=False)
    w.pick(1, "flog3", "winner", "a", stake=100)
    w.settle()
    me = f"set test.uid = '{uid(1)}';\nset role {role};\n"
    assert "permission denied" in w.db.error(me + "select * from public.settlement_log;")
    assert "permission denied" in w.db.error(
        me + "insert into public.settlement_log (pick_id, user_id, fight_key, market, selection, stake, odds, reason,"
             f" old_status, old_payout, new_status, new_payout) values (1, '{uid(1)}', 'flog3', 'winner', 'a', 1, 2,"
             " 'settled', 'pending', 0, 'won', 2);")


def test_the_sync_job_can_read_the_log_but_nobody_can_change_it(w):
    w.player(1, balance=900)
    w.fight("flog4", starts="-2 days", winner="a", method="Decision", rnd=3, finish=False)
    w.pick(1, "flog4", "winner", "a", stake=100)
    w.settle()
    assert w.db.returning("set role service_role;\nselect count(*) from public.settlement_log;") == 1
    for sql in ("update public.settlement_log set balance_change = 0;", "delete from public.settlement_log;",
                "truncate public.settlement_log;"):
        assert "permission denied" in w.db.error("set role service_role;\n" + sql)
    assert "append-only" in w.db.error("update public.settlement_log set balance_change = 0;")   # not even the owner


def test_deleting_an_account_still_deletes_its_log_rows(w):
    w.player(1, balance=900)
    w.fight("flog5", starts="-2 days", winner="a", method="Decision", rnd=3, finish=False)
    w.pick(1, "flog5", "winner", "a", stake=100)
    w.settle()
    w.db.run(f"delete from auth.users where id = '{uid(1)}';")
    assert w.db.value("select count(*) from public.settlement_log") == 0


# ── corrections: what the fights table records ─────────────────────────────

def stamps(w, key):
    return w.db.rows(f"select updated_at, result_changed_at, last_seen_at from public.fights where fight_key = '{key}'")[0]


def test_writing_the_same_result_again_changes_no_stamp(w):
    """The sync job upserts every fight every run. Only a real change counts."""
    w.fight("fst1", starts="-2 days", winner="a", method="Decision", rnd=3, finish=False)
    w.db.run("update public.fights set updated_at = now() - interval '5 days', result_changed_at = now() - interval '5 days';")
    before = stamps(w, "fst1")
    upsert = ("insert into public.fights (fight_key, promotion, event_name, fighter_a, fighter_b, odds_a, odds_b,"
              " result_winner, result_method, result_round, result_finish, last_seen_at)"
              " values ('fst1', 'ONE', {e}, 'Red Corner', 'Blue Corner', 1.80, 2.10, {w}, 'Decision', 3, false, now())"
              " on conflict (fight_key) do update set promotion = excluded.promotion, event_name = excluded.event_name,"
              " fighter_a = excluded.fighter_a, fighter_b = excluded.fighter_b, odds_a = excluded.odds_a,"
              " odds_b = excluded.odds_b, result_winner = excluded.result_winner, result_method = excluded.result_method,"
              " result_round = excluded.result_round, result_finish = excluded.result_finish,"
              " last_seen_at = excluded.last_seen_at;")
    w.db.run(upsert.format(e=lit(CARD), w="'a'"))
    after = stamps(w, "fst1")
    assert (after["updated_at"], after["result_changed_at"]) == (before["updated_at"], before["result_changed_at"])
    assert after["last_seen_at"] != before["last_seen_at"]
    w.db.run(upsert.format(e=lit(CARD), w="'b'"))
    after = stamps(w, "fst1")
    assert after["updated_at"] > before["updated_at"] and after["result_changed_at"] > before["result_changed_at"]


def test_new_odds_move_updated_at_but_not_the_result_stamp(w):
    w.fight("fst2", starts="+2 days")
    w.db.run("update public.fights set updated_at = now() - interval '5 days';")
    before = stamps(w, "fst2")
    w.db.run("update public.fights set odds_a = 1.5 where fight_key = 'fst2';")
    after = stamps(w, "fst2")
    assert after["updated_at"] > before["updated_at"] and after["result_changed_at"] is None


def test_the_first_result_is_stamped_too(w):
    w.fight("fst3", starts="-1 day")
    assert stamps(w, "fst3")["result_changed_at"] is None
    w.db.run("update public.fights set result_winner = 'a' where fight_key = 'fst3';")
    assert stamps(w, "fst3")["result_changed_at"] is not None


# ── corrections: Hot Takes ──────────────────────────────────────────────────

def test_takes_are_graded_again_on_a_corrected_winner(w):
    for n in (1, 2, 3):
        w.player(n)
    w.fight("ftc1", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    w.fight("ftc2", starts="-2 days", winner="draw", method="Draw", rnd=3, finish=False, event="ONE Draw Night")
    on_a, on_b, drawn = w.take(1, "ftc1", "a"), w.take(2, "ftc1", "b"), w.take(3, "ftc2", "a")
    w.settle()
    assert [w.take_status(t) for t in (on_a, on_b, drawn)] == ["aged_badly", "aged_well", "void"]
    correct(w, "ftc1", ago=None, winner="a", method="Decision", rnd=3, finish=False)
    correct(w, "ftc2", ago=None, winner="a", method="Decision", rnd=3, finish=False)
    w.settle()
    assert [w.take_status(t) for t in (on_a, on_b, drawn)] == ["aged_badly", "aged_well", "void"]   # 12 hours first
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')};")
    w.settle()
    assert [w.take_status(t) for t in (on_a, on_b, drawn)] == ["aged_well", "aged_badly", "aged_well"]


@pytest.mark.parametrize("first,then,status", [
    (dict(winner="void"), dict(winner="a"), "void"),                    # cancelled stays cancelled
    (dict(winner="a"), dict(winner="void"), "aged_well"),
    (dict(winner="a"), dict(winner="b"), "aged_badly"),
])
def test_a_take_on_a_cancelled_bout_is_not_graded_again(w, first, then, status):
    w.player(1)
    w.fight("ftc3", starts="-2 days", **first)
    t = w.take(1, "ftc3", "a")
    w.settle()
    correct(w, "ftc3", **then)
    w.settle()
    assert w.take_status(t) == status


def test_a_take_voided_because_no_result_came_stays_void(w):
    w.player(1)
    w.fight("ftc4", starts="-11 days", seen="-11 days")
    t = w.take(1, "ftc4", "a", made="-12 days")
    w.settle()
    assert w.take_status(t) == "void"
    correct(w, "ftc4", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.settle()
    assert w.take_status(t) == "void"


# ── corrections: a flipped twin ─────────────────────────────────────────────

def test_a_corrected_twin_result_reaches_the_picks_on_the_old_listing(w):
    for n in (1, 2):
        w.player(n, balance=1000)
    twins(w, result=dict(winner="a", method="Decision", rnd=3, finish=False))
    almabayev = w.pick(1, "fold", "winner", "a", stake=100, odds=2.00, made="-20 days")
    horiguchi = w.pick(2, "fold", "winner", "b", stake=100, odds=2.00, made="-20 days")
    w.settle()
    assert (w.state(almabayev), w.state(horiguchi)) == (LOST, won(200))
    # the fresh listing's result is corrected: Almabayev ('b' there) won
    correct(w, "fnew", winner="b", method="Decision", rnd=3, finish=False)
    assert w.settle() == 1                           # copied to the old listing now: winnings taken back at once...
    assert result_on(w, "fold") == ("a", "Decision", 3, False)
    assert (w.state(almabayev), w.state(horiguchi)) == (LOST, LOST)          # ...the payout once it has stood 12 hours
    w.db.run(f"update public.fights set result_changed_at = {w.at('-13 hours')} where fight_key = 'fold';")
    assert w.settle() == 1
    assert (w.state(almabayev), w.state(horiguchi)) == (won(200), LOST)
    assert (w.balance(1), w.balance(2)) == (1200, 1000)


def test_a_listing_with_its_own_result_does_not_follow_its_twins_correction(w):
    w.fight("fold", a="Asu Almabayev", b="Kyoji Horiguchi", starts="-6 hours", seen="-1 day", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.fight("fnew", a="Kyoji Horiguchi", b="Asu Almabayev", starts="-6 hours", seen="now", **DEC_B)
    w.settle()
    correct(w, "fnew", winner="a", method="Decision", rnd=3, finish=False)
    w.settle()
    assert result_on(w, "fold") == ("a", "KO/TKO", 1, True)


def test_a_result_the_sync_job_writes_on_the_old_listing_is_its_own_from_then_on(w):
    twins(w, result=dict(winner="a", method="Decision", rnd=3, finish=False))
    w.settle()
    assert w.db.value("select result_from from public.fights where fight_key = 'fold'") == "fnew"
    correct(w, "fold", winner="a", method="KO/TKO", rnd=1, finish=True)      # the sync job lists it again, with a result
    assert w.db.value("select result_from from public.fights where fight_key = 'fold'") is None
    correct(w, "fnew", winner="a", method="Submission", rnd=2, finish=True)
    w.settle()
    assert result_on(w, "fold") == ("a", "KO/TKO", 1, True)


# ── corrections: upgrading a database from before this version ──────────────

OLD_COLUMNS = ("drop trigger if exists fights_stamp on public.fights;\n"
               "drop table public.settlement_log;\n"
               "drop function public.settle_all();\n"
               "drop function public.grade_takes();\n"
               "alter table public.fights drop column result_changed_at, drop column result_from;\n"
               "alter table public.picks drop column settled_by, drop column judged_winner, drop column judged_method,"
               " drop column judged_round, drop column judged_finish, drop column credited, drop column corrected_at;\n"
               "alter table public.takes drop column graded_winner, drop column graded_at;\n")


def test_setup_upgrades_a_database_from_before_corrections(w):
    """The owner's real database: settled picks with none of the new columns.
    Won and lost picks were settled on the result; a refund only counts as
    one when that is certain; everything else is a final sweep refund."""
    w.player(1, balance=1000)
    w.fight("fup1", starts="-3 days", winner="a", method="Decision", rnd=3, finish=False)
    w.fight("fup2", starts="-3 days", winner="a", rnd=2, finish=True, event="ONE Unknown Finish")
    w.fight("fup3", starts="-12 days", seen="-12 days", event="ONE Swept Night")
    w.fight("fup4", starts="-12 days", seen="-12 days", winner="a", event="ONE Winner Only")
    w.fight("fup5", starts="-3 days", winner="void", event="ONE Cancelled")
    w.fight("fup6", starts="-3 days", winner="draw", method="Draw", rnd=3, finish=False, event="ONE Draw Night")
    ids = {"won": w.pick(1, "fup1", "winner", "a", stake=100), "lost": w.pick(1, "fup1", "winner", "b", stake=100),
           "unknown finish": w.pick(1, "fup2", "method", "KO/TKO", stake=100),
           "nothing came": w.pick(1, "fup3", "winner", "a", stake=100, made="-13 days"),
           "winner only": w.pick(1, "fup4", "method", "KO/TKO", stake=100, made="-13 days"),
           "cancelled": w.pick(1, "fup5", "winner", "a", stake=100),
           "draw": w.pick(1, "fup6", "winner", "a", stake=100)}
    take = w.take(1, "fup1", "a")
    w.settle()
    w.db.run(OLD_COLUMNS)                  # settled exactly as the version before would have
    before = w.everything()
    w.db.file(SETUP_SQL)
    w.db.file(SETUP_SQL)
    assert w.everything()[:4] == before[:4]           # (fights has its new, empty columns back)
    before = w.everything()
    by = {k: w.db.value(f"select settled_by from public.picks where id = {i}") for k, i in ids.items()}
    assert by == {"won": "result", "lost": "result", "unknown finish": "result", "nothing came": "sweep",
                  "winner only": "sweep", "cancelled": "result", "draw": "result"}
    assert all(w.db.value(f"select credited = payout from public.picks where id = {i}") for i in ids.values())
    assert w.settle() == 0 and w.everything() == before
    # corrections from now on
    correct(w, "fup1", winner="b", method="Decision", rnd=3, finish=False)
    correct(w, "fup2", winner="a", method="KO/TKO", rnd=2, finish=True)
    correct(w, "fup4", winner="a", method="KO/TKO", rnd=1, finish=True)
    correct(w, "fup5", winner="a", method="KO/TKO", rnd=1, finish=True)
    correct(w, "fup6", winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 4
    assert {k: w.state(i) for k, i in ids.items()} == {
        "won": LOST, "lost": won(200), "unknown finish": won(200), "nothing came": refunded(100),
        "winner only": refunded(100), "cancelled": refunded(100), "draw": won(200)}
    assert w.take_status(take) == "aged_badly"


def ff180_before_this_version(w):
    """The live database as it really is: FF180 settled on Onodera (b) by
    the version before, then the sync job wrote the corrected result
    (Caliskan, a) — which that version never acted on. Plus a bout whose
    method went missing in the source after settling (a hiccup)."""
    for n in (1, 2, 3):
        w.player(n, balance=900)
    w.fight("f2jpxib", starts="-19 days", seen="-17 days", event="ONE Friday Fights 180",
            a="Efe Caliskan", b="Fuga Onodera", odds=(2.40, 1.55), winner="b", method="KO/TKO", rnd=2, finish=True)
    w.fight("fhic9", starts="-19 days", seen="-17 days", event="ONE Friday Fights 180", winner="a",
            method="KO/TKO", rnd=1, finish=True)
    picks = {"caliskan": w.pick(1, "f2jpxib", "winner", "a", stake=100, odds=2.40, made="-20 days"),
             "onodera": w.pick(2, "f2jpxib", "winner", "b", stake=100, odds=1.55, made="-20 days"),
             "ko": w.pick(3, "f2jpxib", "method", "KO/TKO", stake=100, odds=2.80, made="-20 days"),
             "hiccup": w.pick(3, "fhic9", "method", "KO/TKO", stake=100, odds=3.00, made="-20 days")}
    takes = {"on onodera": w.take(1, "f2jpxib", "b", made="-20 days"),
             "on caliskan": w.take(2, "f2jpxib", "a", made="-20 days")}
    assert w.settle() == 4
    assert (w.balance(1), w.balance(2), w.balance(3)) == (900, 1055, 900 + 280 + 300)
    w.db.run(OLD_COLUMNS)
    w.db.run("update public.fights set result_winner = 'a' where fight_key = 'f2jpxib';\n"
             "update public.fights set result_method = null, result_finish = null, result_round = null"
             " where fight_key = 'fhic9';")
    return picks, takes


def test_ff180_corrected_before_this_version_is_listed_then_fixed_by_the_one_off(w):
    picks, takes = ff180_before_this_version(w)
    w.db.file(SETUP_SQL)
    listed = w.db.file(SETUP_SQL)                    # the paste shows the list, every time
    assert sorted(int(r["pick_id"]) for r in listed) == sorted([picks["caliskan"], picks["onodera"]])
    row = next(r for r in listed if int(r["pick_id"]) == picks["onodera"])
    assert (row["fight_key"], row["result_now"], row["settled_as"], row["payout"], row["should_be"]) == (
        "f2jpxib", "a", "won", "155", "lost")
    # the audit columns never claim these were settled on Caliskan's win
    judged = {k: w.db.value(f"select judged_winner from public.picks where id = {i}") for k, i in picks.items()}
    assert judged == {"caliskan": None, "onodera": None, "ko": "a", "hiccup": "a"}
    # the paste and the sync job leave them alone: nothing moves by itself
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before
    assert w.db.value("select count(*) from public.settlement_log where fight_key = 'f2jpxib'") == 0

    w.db.run(f"update public.accounts set balance = 50 where user_id = '{uid(2)}';")      # spent most of it
    done = w.db.file(RESETTLE_SQL)
    assert sorted((int(r["pick_id"]), r["new_status"], int(r["balance_change"]), int(r["shortfall"])) for r in done) == sorted([
        (picks["caliskan"], "won", 240, 0), (picks["onodera"], "lost", -50, 105)])
    assert (w.state(picks["caliskan"]), w.state(picks["onodera"]), w.state(picks["ko"])) == (won(240), LOST, won(280))
    assert (w.balance(1), w.balance(2), w.balance(3)) == (1140, 0, 1480)
    assert (w.take_status(takes["on onodera"]), w.take_status(takes["on caliskan"])) == ("aged_badly", "aged_well")
    # (the log starts with this version: what it moved comes on top of the old payout)
    assert (credited(w, picks["caliskan"]), credited(w, picks["onodera"])) == (0 + 240, 155 - 50)
    # twice changes nothing; the paste's list is empty now; settle_all leaves it
    before = w.everything()
    assert len(w.db.file(RESETTLE_SQL)) == 2
    assert w.everything() == before
    assert w.db.file(SETUP_SQL) == []
    assert w.settle() == 0
    assert w.everything() == before


def test_the_resettle_one_off_refuses_to_run_before_setup_is_pasted(w):
    ff180_before_this_version(w)
    before = w.everything()
    with pytest.raises(SqlError, match="Paste the current supabase/setup.sql first"):
        w.db.file(RESETTLE_SQL)
    assert w.everything() == before


def test_the_sync_jobs_upsert_works_on_a_database_from_before_corrections(w):
    """settle_all() from the version before and these tables: nothing the
    sync job sends needs the new columns."""
    w.fight("fold9", starts="-2 days")
    w.db.run(OLD_COLUMNS)
    sent_by_sync(w, "fold9", result_winner="a", result_method="Decision", result_round=3, result_finish=False)
    assert result_on(w, "fold9") == ("a", "Decision", 3, False)


# ── player functions: the gaps a hand-made API call could use ──────────────
#
# Everything below is called the way the site calls it (supabase-js rpc =
# a signed-in player running the function), but with arguments the site
# never sends: anyone can send them, the key is in the page source.

def as_player(n: int) -> str:
    return f"set test.uid = '{uid(n)}';\nset role authenticated;\n"


def score(w, n, key, rnd, pick):
    return w.db.run(as_player(n) + f"select public.submit_score({lit(key)}, {rnd}, {lit(pick)});")


def score_error(w, n, key, rnd, pick):
    return w.db.error(as_player(n) + f"select public.submit_score({lit(key)}, {rnd}, {lit(pick)});")


def cards(w):
    return [tuple(r.values()) for r in w.db.rows("select fight_key, round, pick from public.fan_scores order by 1, 2, 3")]


def test_a_scorecard_needs_a_fight_that_is_listed_started_and_not_cancelled(w):
    w.player(1)
    w.fight("fsc1", promotion="UFC", event="UFC Test", starts="+2 days")           # upcoming
    w.fight("fsc2", promotion="UFC", event="UFC Test 2", starts="-1 hour")         # under way, no result yet
    w.fight("fsc3", promotion="UFC", event="UFC Test 3", starts="-1 day", winner="void")
    w.fight("fsc4", promotion="UFC", event="UFC Test 4", starts=None, starts_at_known=False, winner="a",
            method="Decision", rnd=3, finish=False)                                 # no date, but a result
    assert "unknown fight" in score_error(w, 1, "fnosuch1", 1, "a109")
    assert "Scorecards open when the event starts" in score_error(w, 1, "fsc1", 1, "a109")
    assert "This bout was cancelled" in score_error(w, 1, "fsc3", 1, "a109")
    assert "invalid round score" in score_error(w, 1, "fsc2", 1, None)
    assert cards(w) == []
    score(w, 1, "fsc2", 1, "a109")
    score(w, 1, "fsc4", 3, "b108")
    assert cards(w) == [("fsc2", 1, "a109"), ("fsc4", 3, "b108")]
    # taking your own card back always works, even where scoring would not
    score(w, 1, "fsc2", 1, "clear")
    score(w, 1, "fnosuch1", 1, "clear")
    assert cards(w) == [("fsc4", 3, "b108")]


def test_a_date_only_fight_opens_its_scorecard_when_its_day_begins(w):
    w.player(1)
    w.fight("fsc5", promotion="UFC", event="UFC Date", starts="+3 days", starts_at_known=False)
    assert "Scorecards open when the event starts" in score_error(w, 1, "fsc5", 1, "even")
    w.db.run("update public.fights set event_date = current_date where fight_key = 'fsc5';")
    score(w, 1, "fsc5", 1, "even")
    assert cards(w) == [("fsc5", 1, "even")]


def test_a_started_bout_takes_scorecards_even_when_it_is_off_its_card(w):
    """Deliberately NOT refused (unlike picks and takes): once the event has
    started, a bout the latest sync didn't stamp still takes scorecards.
    During a live card the scrapers can mark a bout "missing" after one bad
    read of the page; refusing then would shut fans out of a fight that is
    happening. A card on a bout that never took place has no result, so it is
    never a decision and the Discord "robbery" tag never reads it.
    SETUP.md says "once its event has started", not "listed"."""
    w.player(1)
    w.fight("fsc6", promotion="UFC", event="UFC Off", starts="-1 hour", seen="-2 days")   # off its card
    w.fight("fsc7", promotion="UFC", event="UFC Off", starts="-1 hour", seen=None)        # never stamped
    w.fight("fsc8", promotion="UFC", event="UFC Off", starts="-1 hour", seen="now")       # listed
    for key in ("fsc6", "fsc7", "fsc8"):
        score(w, 1, key, 1, "a109")
    assert cards(w) == [("fsc6", 1, "a109"), ("fsc7", 1, "a109"), ("fsc8", 1, "a109")]
    # before the start, the same off-card bout is refused like any other
    w.fight("fsc9", promotion="UFC", event="UFC Off 2", starts="+2 days", seen="-2 days")
    assert "Scorecards open when the event starts" in score_error(w, 1, "fsc9", 1, "a109")


def test_a_scorecard_takes_only_the_rounds_the_fight_has(w):
    w.player(1)
    w.fight("fr3", promotion="UFC", event="UFC Rounds", starts="-1 hour")
    w.fight("fr5", promotion="UFC", event="UFC Rounds 5", starts="-1 hour", rounds=5)
    w.fight("frko", promotion="UFC", event="UFC Rounds KO", starts="-1 day", rounds=5,
            winner="a", method="KO/TKO", rnd=2, finish=True)
    w.fight("frdec", promotion="UFC", event="UFC Rounds Dec", starts="-1 day", winner="b", method="Decision", rnd=3, finish=False)
    w.fight("fone", starts="-1 hour")                                                # ONE: scored as a whole
    assert "This fight has no round 4" in score_error(w, 1, "fr3", 4, "a109")
    assert "invalid verdict" in score_error(w, 1, "fr3", 0, "x")
    assert "This fight has no round 0" in score_error(w, 1, "fr3", 0, "a2")
    assert "This fight has no round 3" in score_error(w, 1, "frko", 3, "a109")
    assert "scored as a whole" in score_error(w, 1, "fone", 1, "a109")
    assert "invalid round" in score_error(w, 1, "fr5", 6, "a109")
    assert cards(w) == []
    for key, rnd, pick in (("fr3", 3, "a109"), ("fr5", 5, "b109"), ("frko", 2, "a108"), ("frdec", 3, "even"),
                           ("fone", 0, "b2")):
        score(w, 1, key, rnd, pick)
    assert cards(w) == [("fone", 0, "b2"), ("fr3", 3, "a109"), ("fr5", 5, "b109"), ("frdec", 3, "even"),
                        ("frko", 2, "a108")]


def test_the_fan_vote_counts_only_cards_that_could_be_made_now(w):
    """Cards saved before these checks (or for a round a later result shows
    the fight never reached) stay in the table but are not counted."""
    for n in (1, 2, 3):
        w.player(n)
    w.fight("fvko", promotion="UFC", event="UFC Vote", starts="-1 day", winner="a", method="KO/TKO", rnd=1, finish=True)
    w.fight("fvdec", promotion="UFC", event="UFC Vote 2", starts="-1 day", winner="a", method="Decision", rnd=3, finish=False)
    w.fight("fvoid", promotion="UFC", event="UFC Vote 3", starts="-1 day", winner="void")
    w.fight("fvone", starts="-1 day", winner="b", method="Decision", rnd=3, finish=False)
    rows = []
    for n in (1, 2, 3):
        rows += [("fvko", 1, n, "b109"), ("fvko", 2, n, "b109"), ("fvko", 3, n, "b109"),     # 2 and 3 never happened
                 ("fvdec", 0, n, "b3"),                                                      # a verdict on a UFC fight
                 ("fvdec", 1, n, "a109"), ("fvdec", 2, n, "a109"), ("fvdec", 4, n, "b108"),  # no round 4
                 ("fvoid", 1, n, "b109"), ("fvoid", 2, n, "b109"),
                 ("fvone", 0, n, "a3"), ("fvone", 1, n, "b109"), ("fvone", 2, n, "b109"),    # ONE: rounds don't count
                 ("fnosuch2", 1, n, "a109"), ("fnosuch2", 2, n, "a109")]
    w.db.run("insert into public.fan_scores (fight_key, round, user_id, pick) values "
             + ", ".join(f"({lit(k)}, {r}, '{uid(n)}', {lit(p)})" for k, r, n, p in rows) + ";")
    keys = "array['fvko', 'fvdec', 'fvoid', 'fvone', 'fnosuch2']"
    verdicts = w.db.rows(f"select * from public.fan_verdicts({keys}) order by 1, 2", "set role anon;")
    assert verdicts == [{"fight_key": "fvdec", "winner": "a", "n": 3}, {"fight_key": "fvone", "winner": "a", "n": 3}]
    summary = w.db.rows(f"select * from public.score_summary({keys}) order by 1, 2, 3", "set role anon;")
    assert summary == [{"fight_key": "fvdec", "round": 1, "pick": "a109", "n": 3},
                       {"fight_key": "fvdec", "round": 2, "pick": "a109", "n": 3},
                       {"fight_key": "fvko", "round": 1, "pick": "b109", "n": 3},
                       {"fight_key": "fvone", "round": 0, "pick": "a3", "n": 3}]
    assert w.db.value("select count(*) from public.fan_scores") == len(rows)            # nothing deleted


def test_a_card_saved_before_the_start_still_counts(w):
    """Deliberately counted: fan_score_counts() leaves out only cards on a
    cancelled bout and for rounds the fight didn't have. Such early cards can
    only be from before this version (submit_score now refuses them). A
    clock check in the reader would hide them only until the start, which
    is also when the site first shows the fan vote, so it would change
    nothing; a check on when the card was saved would lean on start times,
    which move. SETUP.md says only the first two stop counting."""
    w.player(1)
    w.fight("fpre", promotion="UFC", event="UFC Early", starts="+2 days")
    w.db.run(f"insert into public.fan_scores (fight_key, round, user_id, pick) values ('fpre', 1, '{uid(1)}', 'b108');")
    summary = lambda: w.db.rows("select * from public.score_summary(array['fpre'])", "set role anon;")
    assert summary() == [{"fight_key": "fpre", "round": 1, "pick": "b108", "n": 1}]
    w.db.run("update public.fights set starts_at = now() - interval '1 hour', event_date = current_date"
             " where fight_key = 'fpre';")
    assert summary() == [{"fight_key": "fpre", "round": 1, "pick": "b108", "n": 1}]


def post(n, key, side="a", body="he wins this"):
    return as_player(n) + f"select public.post_take({lit(key)}, {lit(side)}, {lit(body)});"


def test_a_take_cannot_be_deleted_once_the_event_starts(w):
    """Before: delete_take worked as long as the take was 'open' — after the
    fight, until grade_takes() ran — so a wrong take could be deleted."""
    w.player(1, username="taker")
    w.fight("ftk1", promotion="UFC", event="UFC Takes", starts="+2 hours")
    w.db.run(post(1, "ftk1"))
    t = w.db.value("select id from public.takes")
    w.db.run("update public.fights set starts_at = now() - interval '1 hour' where fight_key = 'ftk1';")
    assert "Takes can't be deleted once the event starts" in w.db.error(as_player(1) + f"select public.delete_take({t});")
    w.db.run("update public.fights set result_winner = 'b', result_method = 'Decision', result_round = 3,"
             " result_finish = false where fight_key = 'ftk1';")       # the result is in, not graded yet
    assert "Takes can't be deleted once the event starts" in w.db.error(as_player(1) + f"select public.delete_take({t});")
    assert w.take_status(t) == "open"
    w.settle()
    assert w.take_status(t) == "aged_badly"


def test_a_take_can_be_deleted_before_the_event_and_only_by_its_author(w):
    w.player(1, username="taker")
    w.player(2, username="other")
    w.fight("ftk2", promotion="UFC", event="UFC Takes 2", starts="+2 days")
    w.db.run(post(1, "ftk2"))
    t = w.db.value("select id from public.takes")
    assert "Take not found" in w.db.error(as_player(2) + f"select public.delete_take({t});")
    assert "Take not found" in w.db.error(as_player(1) + "select public.delete_take(987654);")
    w.db.run(as_player(1) + f"select public.delete_take({t});")
    assert w.db.value("select count(*) from public.takes") == 0


def test_a_take_that_was_voided_cannot_be_deleted_either(w):
    """A fight with no date never "starts", but once the safety net has
    voided its takes (no result came) they are settled history too."""
    w.player(1, username="taker")
    w.fight("ftk7", promotion="UFC", event="UFC Takes 7", starts=None, starts_at_known=False, seen="-11 days")
    t = w.take(1, "ftk7", made="-12 days")
    w.settle()
    assert w.take_status(t) == "void"
    assert "Takes can't be deleted once the event starts" in w.db.error(as_player(1) + f"select public.delete_take({t});")
    assert w.db.value("select count(*) from public.takes") == 1


@pytest.mark.parametrize("starts,starts_at_known,seen,winner,message", [
    ("-1 hour", True, "now", None, "Takes close when the event starts"),
    ("+2 days", True, "now", "void", "Takes close when the event starts"),              # cancelled
    ("now", False, "now", None, "Takes close when the event starts"),                   # only a date: today
    ("+2 days", True, "-1 day", None, "This bout is no longer on the card"),
    ("+2 days", True, None, None, "This bout is no longer on the card"),                 # never stamped
])
def test_no_takes_on_a_bout_that_is_closed_or_off_its_card(w, starts, starts_at_known, seen, winner, message):
    w.player(1, username="taker")
    w.fight("ftk3", promotion="UFC", event="UFC Takes 3", starts=starts, starts_at_known=starts_at_known,
            seen=seen, winner=winner)
    w.fight("ftk4", promotion="UFC", event="UFC Takes 3", starts="+2 days", seen="now")
    assert message in w.db.error(post(1, "ftk3"))
    assert w.db.value("select count(*) from public.takes") == 0
    w.db.run(post(1, "ftk4"))                                                             # the listed one is open
    assert w.db.value("select count(*) from public.takes") == 1


def test_a_take_needs_a_side_and_words(w):
    w.player(1, username="taker")
    w.fight("ftk5", promotion="UFC", event="UFC Takes 5", starts="+2 days")
    assert "Pick a side" in w.db.error(post(1, "ftk5", side=None))
    assert "Takes are 3-140 characters" in w.db.error(post(1, "ftk5", body=None))
    assert w.db.value("select count(*) from public.takes") == 0


def test_votes_and_reports_need_a_real_take_by_someone_else(w):
    w.player(1, username="taker")
    w.player(2, username="voter")
    w.fight("ftk6", promotion="UFC", event="UFC Takes 6", starts="+2 days")
    w.db.run(post(1, "ftk6"))
    t = w.db.value("select id from public.takes")
    assert "You cannot vote on your own take" in w.db.error(as_player(1) + f"select public.vote_take({t}, true);")
    assert "You cannot report your own take" in w.db.error(as_player(1) + f"select public.report_take({t});")
    assert "Take not found" in w.db.error(as_player(2) + "select public.vote_take(987654, true);")
    assert "Take not found" in w.db.error(as_player(2) + "select public.report_take(987654);")
    w.db.run(as_player(2) + f"select public.vote_take({t}, true);\nselect public.report_take({t});")
    assert (w.db.value("select count(*) from public.take_votes"), w.db.value("select count(*) from public.take_reports")) == (1, 1)


# ── usernames and password logins ──────────────────────────────────────────

PW = "@users.pickafight.now"


def account(w, n, email):
    w.db.run(f"insert into auth.users (id, email) values ('{uid(n)}', {lit(email)});")


def set_name(w, n, name):
    return w.db.run(as_player(n) + f"select public.set_username({lit(name)});")


def names(w):
    return {r["id"]: r["username"] for r in w.db.rows("select id, username from public.profiles")}


def test_a_name_that_is_another_accounts_password_login_cannot_be_taken(w):
    """A password account saves its username on its first sign-in. Before,
    anyone else could take that name in the meantime (set_username looked
    only at saved usernames), and the password account could then never
    have a username at all: it may only use its login name."""
    account(w, 1, "bob" + PW)                    # signed up, hasn't saved its username yet
    account(w, 2, "someone@gmail.com")           # a Google / Discord account
    for name in ("bob", "BOB", "Bob"):
        assert "That username is taken" in w.db.error(as_player(2) + f"select public.set_username({lit(name)});")
    assert names(w) == {}
    set_name(w, 1, "Bob")                        # the password account gets it
    set_name(w, 2, "bobby")
    assert names(w) == {uid(1): "Bob", uid(2): "bobby"}
    assert w.db.value("select public.username_available('bob')", "set role anon;") is False


def test_a_password_account_has_only_its_login_name_and_nobody_else_has_it(w):
    """Why signing in to the wrong account can't happen: the sign-in form
    turns the name typed into the hidden login address (name@users...) and
    the password is checked against THAT account; the saved username plays
    no part. And the database keeps the two in step: a password account can
    only be called by its login name, and no other account can be called
    that — whatever order things happen in."""
    account(w, 1, "carol" + PW)
    account(w, 2, "dave" + PW)
    account(w, 3, "erin@example.com")
    set_name(w, 1, "carol")
    for n, name, message in ((1, "dave", "Password accounts keep the username they signed up with"),
                             (1, "carol2", "Password accounts keep the username they signed up with"),
                             (3, "carol", "That username is taken"),
                             (3, "dave", "That username is taken"),
                             (2, "carol", "Password accounts keep the username they signed up with"),
                             (3, "a.b", "Usernames are 3-20 letters"),
                             (3, None, "Usernames are 3-20 letters")):
        assert message in w.db.error(as_player(n) + f"select public.set_username({lit(name)});"), (n, name)
    set_name(w, 3, "erin")
    set_name(w, 3, "erin_2")                    # a Google / Discord account may rename
    set_name(w, 2, "DAVE")
    logins = {r["id"]: r["login"] for r in w.db.rows(
        f"select id, split_part(email, '@', 1) as login from auth.users where email like '%{PW}'")}
    for user_id, name in names(w).items():
        assert user_id not in logins or name.lower() == logins[user_id], (user_id, name)
        assert all(name.lower() != login or other == user_id for other, login in logins.items()), (user_id, name)
    assert names(w) == {uid(1): "carol", uid(2): "DAVE", uid(3): "erin_2"}


def test_two_players_asking_for_one_name_at_once_get_a_plain_answer(w):
    """The second waits for the first one's new row and is then told the
    name is taken, not the database's own 'duplicate key' message."""
    import time
    account(w, 1, "fay@example.com")
    account(w, 2, "gus@example.com")
    psql = ["psql", "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-d", w.db.url]
    first = subprocess.Popen(psql, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    first.stdin.write(f"set application_name = 'paf_first';\nset test.uid = '{uid(1)}';\nset role authenticated;\n"
                      "begin;\nselect public.set_username('Fighter');\n")
    first.stdin.flush()

    def state_of(app):
        return w.db.rows(f"select state, wait_event_type from pg_stat_activity where application_name = '{app}'")

    for _ in range(200):
        if state_of("paf_first") == [{"state": "idle in transaction", "wait_event_type": "Client"}]:
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"first never saved its name: {state_of('paf_first')}")
    second = subprocess.Popen(psql + ["-c", "set application_name = 'paf_second'", "-c", f"set test.uid = '{uid(2)}'",
                                      "-c", "set role authenticated", "-c", "select public.set_username('fighter')"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for _ in range(200):
        if state_of("paf_second") and state_of("paf_second")[0]["wait_event_type"] == "Lock":
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"second did not wait for the first: {state_of('paf_second')}")
    first.communicate("commit;\n", timeout=30)
    _, err2 = second.communicate(timeout=30)
    assert second.returncode != 0 and "That username is taken" in err2 and "duplicate key" not in err2, err2
    assert names(w) == {uid(1): "Fighter"}


def test_the_public_sees_usernames_but_not_the_accounts_behind_them(w):
    w.player(1, username="hidden_id")
    for role in ("anon", "authenticated"):
        assert w.db.rows("select username from public.profiles", f"set role {role};") == [{"username": "hidden_id"}]
        assert "permission denied" in w.db.error(f"set role {role};\nselect id from public.profiles;")
        assert "permission denied" in w.db.error(f"set role {role};\nselect created_at from public.profiles;")
    assert list(w.db.rows("select * from public.leaderboard(5)", "set role anon;")[0]) == ["username", "balance", "won", "settled"]


# ── place_pick: a bout the sync job has never stamped ──────────────────────

def test_no_picks_on_a_bout_the_sync_job_has_never_stamped(w):
    """A bout that was already off its card the first time it was synced is
    sent without the "seen" stamp, so its row never had one. Before, such a
    row took picks through a hand-made call (the site shows it closed)."""
    w.player(1, balance=1000)
    w.fight("fnever1", starts="+3 days", seen=None)
    w.fight("fstay9", starts="+3 days", seen="now")
    assert "This bout is no longer on the card" in w.db.error(place(w, 1, "fnever1"))
    assert w.balance(1) == 1000
    sent_by_sync(w, "fnever1", last_seen_at=w.at("now"))                 # back on its card: open again
    w.db.run(place(w, 1, "fnever1"))
    assert w.balance(1) == 900


# ── a key that comes back on a later card (a rematch) ──────────────────────

def test_a_key_that_comes_back_on_a_later_card_is_only_closed_never_settled_again(w):
    """The same two fighters on a later "UFC Fight Night", after the first
    card left the data files, can get the first bout's key again. The sync
    job then moves the row to the new date and keeps the first result. That
    must only close betting (no pick can be made on the rematch) — the
    rematch's result must never settle the first fight's picks again, nor
    the paste's list call them settled on another result."""
    for n in (1, 2):
        w.player(n, balance=900)
    w.fight("frem1", promotion="UFC", event="UFC Fight Night", starts="-40 days", seen="-26 days",
            winner="a", method="Decision", rnd=3, finish=False)
    on_a = w.pick(1, "frem1", "winner", "a", stake=100, odds=2.00, made="-41 days")
    on_b = w.pick(2, "frem1", "winner", "b", stake=100, odds=2.00, made="-41 days")
    w.db.run("update public.picks set status = 'won', payout = 200, settled_at = now() - interval '39 days',"
             f" settled_by = 'result', credited = 200, judged_winner = 'a', judged_method = 'Decision',"
             f" judged_round = 3, judged_finish = false where id = {on_a};\n"
             "update public.picks set status = 'lost', payout = 0, settled_at = now() - interval '39 days',"
             f" settled_by = 'result', credited = 0, judged_winner = 'a', judged_method = 'Decision',"
             f" judged_round = 3, judged_finish = false where id = {on_b};\n"
             f"update public.accounts set balance = 1100 where user_id = '{uid(1)}';")
    w.fight("fother", promotion="UFC", event="UFC Fight Night", starts="+5 days")
    # the rematch is listed under the old key: new date, stamped, result kept
    sent_by_sync(w, "frem1", starts_at=w.at("+5 days"), last_seen_at=w.at("now"))
    w.db.run("update public.fights set event_date = (starts_at at time zone 'UTC')::date where fight_key = 'frem1';")
    assert "Betting is closed for this fight" in w.db.error(place(w, 2, "frem1"))
    before = w.everything()
    assert w.settle() == 0
    assert w.everything() == before
    # the rematch happens, and this time b wins: written onto the same row
    sent_by_sync(w, "frem1", starts_at=w.at("-1 day"))
    correct(w, "frem1", ago="-13 hours", winner="b", method="KO/TKO", rnd=1, finish=True)
    assert w.settle() == 0
    assert (w.state(on_a), w.state(on_b), w.balance(1), w.balance(2)) == (won(200), LOST, 1100, 900)
    assert log(w) == []
    assert w.db.rows("select p.id from public.picks p join public.fights f using (fight_key)"
                     " where public.settled_on_another_result(p, f)") == []


def test_a_take_from_the_first_fight_is_not_graded_again_by_the_rematch(w):
    """The same rematch for Hot Takes: graded on the first fight (a won),
    the rematch under the same key (b wins) must not turn it around."""
    w.player(1, username="taker")
    w.player(2, username="other")
    w.fight("frem2", promotion="UFC", event="UFC Fight Night", starts="-40 days", seen="-26 days")
    on_a, on_b = w.take(1, "frem2", "a", made="-42 days"), w.take(2, "frem2", "b", made="-42 days")
    correct(w, "frem2", ago=None, winner="a", method="Decision", rnd=3, finish=False)
    w.settle()
    w.db.run("update public.takes set graded_at = now() - interval '39 days';")      # graded the day after
    assert [w.take_status(t) for t in (on_a, on_b)] == ["aged_well", "aged_badly"]
    w.fight("fother2", promotion="UFC", event="UFC Fight Night", starts="-1 day")
    sent_by_sync(w, "frem2", starts_at=w.at("-1 day"), last_seen_at=w.at("now"))
    correct(w, "frem2", ago="-13 hours", winner="b", method="KO/TKO", rnd=1, finish=True)
    w.settle()
    assert [w.take_status(t) for t in (on_a, on_b)] == ["aged_well", "aged_badly"]
    assert w.db.value("select count(*) from public.takes where graded_winner = 'a'") == 2


def test_takes_graded_before_this_version_are_still_graded_again_on_a_correction(w):
    """A database from before graded_at: the paste dates the takes already
    graded to the paste itself, so an ordinary correction still reaches
    them, and pasting again changes nothing."""
    w.player(1)
    w.fight("ftg1", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    t = w.take(1, "ftg1", "a")
    w.settle()
    assert w.take_status(t) == "aged_badly"
    w.db.run("alter table public.takes drop column graded_at;")
    w.db.file(SETUP_SQL)
    stamped = w.db.value(f"select graded_at from public.takes where id = {t}")
    assert stamped is not None
    w.db.file(SETUP_SQL)
    assert w.db.value(f"select graded_at from public.takes where id = {t}") == stamped
    correct(w, "ftg1", winner="a", method="Decision", rnd=3, finish=False)
    w.settle()
    assert w.take_status(t) == "aged_well"
    assert w.db.value(f"select graded_at from public.takes where id = {t}") == stamped   # the first grade's time


def test_a_correction_still_reaches_a_pick_settled_on_the_same_fight(w):
    """settled_on_this_fight() only leaves out a row whose start moved past
    the settlement: an ordinary correction is untouched by it."""
    w.player(1, balance=900)
    w.fight("fsame", starts="-2 days", winner="b", method="Decision", rnd=3, finish=False)
    p = w.pick(1, "fsame", "winner", "a", stake=100, odds=2.00)
    w.settle()
    correct(w, "fsame", winner="a", method="Decision", rnd=3, finish=False)
    assert w.settle() == 1
    assert (w.state(p), w.balance(1)) == (won(200), 1100)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", *sys.argv[1:]]))
