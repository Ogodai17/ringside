"""
supabase/oneoff/2026-12-02-remap-renamed-bouts.sql: the hard-coded keys.

The file moves stranded picks from an old fight key to the key that got the
result. The keys are typed into the SQL by hand, so this checks each one is
what fight_key() gives for the names written next to it — a wrong character
would silently move nothing (or, worse, point at another fight). What the SQL
does with them is tested against a real PostgreSQL in
tests/sql/run_settlement_tests.py.

It also replays the repository's data history and checks the list against
it: every bout that was re-keyed while accounts were open is either in the
file or named below with the reason it isn't. That needs the whole history
(see history()).
"""
import difflib
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

import history_replay
import sync_db

ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "supabase" / "oneoff" / "2026-12-02-remap-renamed-bouts.sql"
SETUP_SQL = ROOT / "supabase" / "setup.sql"
FF177 = "ONE Friday Fights 177 & The Inner Circle 37"
FF178 = "ONE Friday Fights 178 & The Inner Circle 38"
FF181 = "ONE Friday Fights 181 & The Inner Circle 41"
FF182 = "ONE Friday Fights 182 & The Inner Circle 42"

# (promotion, event, old A, old B, new A, new B, flipped) — the same two
# athletes on both sides, checked against the history of data/*.json (see the
# SQL header). flipped = the survivor lists the old A second.
PAIRS = [
    ("ONE", FF177, "Chatpet Suablackmuaythai", "Saipetlek Rongsamak Orborjor Udon Thani",
     "Chatpet NP Suablackmuaythai", "Saipetlek Rongsamak Orborjor Udon Thani", False),
    ("ONE", FF177, "Marats Jankovskis", "Retsu Sashida", "Marat Jankovskij", "Retsu Sashida", False),
    ("UFC", "UFC Fight Night", "Asu Almabayev", "Kyoji Horiguchi", "Kyoji Horiguchi", "Asu Almabayev", True),
    ("ONE", FF181, "Panpayak Jitmuangnon", "Lamnamoonlek Torfunfarm", "Lamnamoonlek TDed99", "Panpayak Jitmuangnon", True),
    ("ONE", FF181, "Panpayak Jitmuangnon", "Lamnamoonlek TDet99", "Lamnamoonlek TDed99", "Panpayak Jitmuangnon", True),
    ("ONE", FF181, "Panpayak Jitmuangnon", "Lamnamoonlek TDed99", "Lamnamoonlek TDed99", "Panpayak Jitmuangnon", True),
    ("ONE", FF181, "Gingsanglek Wor Kumchamnarn", "Petmuangsri TDet99", "Gingsanglek Wor Kumchamnarn", "Petmuangsri TDed99", False),
    ("ONE", FF182, "Rasul Rahimov", "Moses Mokharidx", "Rasul Rahimov", "Moses Mokhari", False),
    ("ONE", FF178, "Nattakorn Kesorn", "Mathew Gesto", "Natakorn Kesorn", "Mathew Gesto", False),
    ("UFC", "UFC 335", "Sergei Pavlovich", "Alex Pereira", "Alex Pereira", "Sergei Pavlovich", True),
    ("UFC", "UFC 334", "Juan Diaz", "Alatengheili", "Alatengheili", "Juan Diaz", True),
]


def listed():
    """(old_key, new_key, flipped) for every row of the VALUES list in the file."""
    text = SQL.read_text(encoding="utf-8")
    return [(old, new, flag == "true")
            for old, new, flag in re.findall(r"^\s*\('(f[0-9a-z]+)', '(f[0-9a-z]+)', (true|false),", text, re.M)]


def test_the_file_lists_exactly_the_checked_pairs():
    want = [(sync_db.fight_key(promo, event, old_a, old_b), sync_db.fight_key(promo, event, new_a, new_b), flipped)
            for promo, event, old_a, old_b, new_a, new_b, flipped in PAIRS]
    assert sorted(listed()) == sorted(want)


@pytest.mark.parametrize("promo,event,old_a,old_b,new_a,new_b,flipped", PAIRS)
def test_flipped_is_set_exactly_when_the_fighters_swapped_places(promo, event, old_a, old_b, new_a, new_b, flipped):
    """Guards the a<->b swap. A wrong flag would turn every winner pick on
    that bout into a pick on the other fighter. Names are only respelled,
    never replaced, so each old name is far closer to its own new spelling."""
    alike = lambda x, y: difflib.SequenceMatcher(None, x, y).ratio()
    swapped = alike(old_a, new_b) + alike(old_b, new_a)
    in_place = alike(old_a, new_a) + alike(old_b, new_b)
    assert abs(swapped - in_place) > 0.5                        # never a close call
    assert (swapped > in_place) == flipped


def test_no_surviving_key_is_also_an_old_key():
    """Otherwise a second run could move (and flip) a pick again."""
    rows = listed()
    assert not {new for _, new, _ in rows} & {old for old, _, _ in rows}
    assert len({old for old, _, _ in rows}) == len(rows)


def test_the_file_is_one_transaction_and_ends_by_pointing_at_settle_all():
    text = SQL.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    assert code.count("begin;") == 1 and code.count("commit;") == 1
    assert code.index("begin;") < code.index("update public.picks") < code.index("commit;")
    assert "select settle_all();" in text[text.index("commit;"):]
    assert "settle_all()" not in code.replace("'now run:  select settle_all();'", "")   # it never pays out itself
    assert "last_seen_at" not in code and "fight_expired" not in code                    # runs on the old schema too


# ── the list against the data history ───────────────────────────────────────

# The newest data commit the list was checked against (main, 2026-12-14 01:28
# UTC). Pinned so this keeps asking the same question as new cards are
# scraped: a bout re-keyed after it is not this one-off file's business.
CHECKED_TO = "25660194dad6f1f87e6facb40cd712a66bb179aa"
# Accounts were switched on by commit 737ea2a (2026-11-05 05:45 UTC), a push
# of site_config.json. Pushes sync the data files as they stand, and they
# stood at the scrape committed on 2026-11-04 17:38 UTC. A bout last listed
# before that scrape was never in the database, so no pick can be on it.
LIVE_FROM = datetime(2026, 11, 4, 17, 38, tzinfo=timezone.utc)

# Re-keyed while accounts were open, and deliberately not in the file.
NOT_REMAPPED = {
    "fif3fjj": "ONE FF181 Kumanthong Jitmuangnon v Berkbarn Lookmuangpet: became 'No ContestNC v No ContestNC', "
               "which has no result to settle on (a No Contest is a refund, and the sweep refunds both keys)",
}


def need_whole_history():
    """Skip (on a laptop) or fail (on CI) the calling test unless the whole
    data history up to CHECKED_TO is in this clone.

    The first version of the list was made in a shallow clone and missed
    three bouts that were re-keyed before its oldest commit. So this needs
    the whole history: locally it is skipped without it; on CI, where the
    Tests workflow checks out with fetch-depth: 0, it fails instead — it
    must not quietly stop running there."""
    problem = None
    if shutil.which("git") is None:
        problem = "git is not installed"
    elif history_replay.history_gap(ROOT):
        problem = "this is a shallow clone (git fetch --unshallow; on CI: actions/checkout with fetch-depth: 0)"
    elif subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", CHECKED_TO + "^{commit}"],
                        capture_output=True).returncode != 0:
        problem = f"commit {CHECKED_TO[:7]} of main is not in this clone (git fetch origin main)"
    if problem:
        if os.environ.get("CI"):
            pytest.fail(f"{problem} — the remap list must be checked against the whole data history on CI")
        pytest.skip(f"{problem}: can't replay the data history")


def history():
    """Every fight the data history left without a result, up to CHECKED_TO."""
    need_whole_history()
    return history_replay.replay(history_replay.snapshots_from_git(ROOT, until=CHECKED_TO))


def test_every_bout_rekeyed_while_accounts_were_open_is_listed_or_named():
    rekeyed = {r["fight_key"]: r for r in history()
               if r["state"] == "vanished" and r["synced"] and r["became_key"]
               and datetime.fromisoformat(r["last_seen"]) >= LIVE_FROM}
    got_a_result = {old: r["became_key"] for old, r in rekeyed.items() if r["became_settled"]}
    in_file = {old: new for old, new, _ in listed()}

    assert not set(NOT_REMAPPED) & set(in_file)
    assert set(NOT_REMAPPED) <= set(rekeyed), "NOT_REMAPPED names a bout the history doesn't show as re-keyed"
    # the same fighters under a new key that got a result: remapped, old key -> that key
    assert {old: new for old, new in got_a_result.items() if old not in NOT_REMAPPED} == in_file
    # the same fighters under a new key that has no result: nothing to remap onto, but say so
    assert set(rekeyed) - set(got_a_result) <= set(NOT_REMAPPED)


def test_flipped_matches_the_order_of_the_names_in_the_history():
    """For the bouts that were only flipped (same two names), the history
    itself says which way round each listing was."""
    by_key = {r["fight_key"]: r for r in history()}
    flipped_in_file = {old: flipped for old, _, flipped in listed()}
    checked = 0
    for old, row in by_key.items():
        if old in flipped_in_file and row["became"].startswith(f"{row['fighter_b']} v {row['fighter_a']} ("):
            assert flipped_in_file[old] is True, old
            checked += 1
    assert checked == 4     # Panpayak/Lamnamoonlek TDed99, Pavlovich/Pereira, Diaz/Alatengheili, Almabayev/Horiguchi


# ── the order of the upgrade, where the owner will read it ──────────────────
# The remap only moves picks that are still pending, and the new settle_all()
# refunds every pick more than 10 days past its fight. Pasting setup.sql
# first turns "settled on the real result" into a refund for good.

ONEOFFS = ("supabase/oneoff/2026-12-01-count-stranded-picks.sql", "supabase/oneoff/2026-12-02-remap-renamed-bouts.sql")


def test_setup_sql_opens_with_the_upgrade_order():
    text = SETUP_SQL.read_text(encoding="utf-8")
    top = text[:text.index("create table")]
    assert all(line.lstrip().startswith("--") for line in top.splitlines() if line.strip())   # all of it is comment
    assert "UPGRADING" in top and "BEFORE pasting this file" in top
    assert top.index(ONEOFFS[0]) < top.index(ONEOFFS[1]) < top.index("select settle_all();")
    assert "every push to main" in top


def test_setup_md_has_the_upgrade_order():
    text = (ROOT / "SETUP.md").read_text(encoding="utf-8")
    section = text[text.index("# Updating the database"):]
    assert section.index(ONEOFFS[0]) < section.index(ONEOFFS[1]) < section.index("select settle_all();")
    assert "Don't paste `setup.sql` first" in section


def test_the_remap_says_to_run_before_the_new_setup_and_that_syncs_are_frequent():
    top = SQL.read_text(encoding="utf-8").split("begin;")[0]
    assert "BEFORE you paste the new supabase/setup.sql" in top
    assert "every push to main" in top and "daily sync" not in top
