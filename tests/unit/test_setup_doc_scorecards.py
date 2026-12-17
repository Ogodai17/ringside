"""
SETUP.md tells the owner what the database does with fan scorecards
(supabase/setup.sql: submit_score, fan_score_counts). These tests keep the
words in step with the rules; the rules themselves are tested on a real
PostgreSQL in tests/sql/run_settlement_tests.py.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def scorecard_bullet() -> str:
    text = (ROOT / "SETUP.md").read_text(encoding="utf-8")
    start = text.index("- **Fan scorecards**")
    return " ".join(text[start:text.index("\n- **", start + 1)].split())


def test_it_does_not_promise_scorecards_only_on_listed_bouts():
    """submit_score takes a card on a started bout even when the latest sync
    didn't list it (on purpose: one bad read on fight day must not shut fans
    out of a live fight)."""
    bullet = scorecard_bullet()
    assert "sync job has listed" not in bullet
    assert "a bout that drops off a card after the start can still be scored" in bullet
