"""
supabase/oneoff/2026-12-02-remap-renamed-bouts.sql: the hard-coded keys.

The file moves stranded picks from an old fight key to the key that got the
result. The keys are typed into the SQL by hand, so this checks each one is
what fight_key() gives for the names written next to it — a wrong character
would silently move nothing (or, worse, point at another fight). What the SQL
does with them is tested against a real PostgreSQL in
tests/sql/run_settlement_tests.py.
"""
import difflib
import re
from pathlib import Path

import pytest

import sync_db

SQL = Path(__file__).resolve().parents[2] / "supabase" / "oneoff" / "2026-12-02-remap-renamed-bouts.sql"
FF178 = "ONE Friday Fights 178 & The Inner Circle 38"
FF181 = "ONE Friday Fights 181 & The Inner Circle 41"
FF182 = "ONE Friday Fights 182 & The Inner Circle 42"

# (promotion, event, old A, old B, new A, new B, flipped) — the same two
# athletes on both sides, checked against the history of data/*.json (see the
# SQL header). flipped = the survivor lists the old A second.
PAIRS = [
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
