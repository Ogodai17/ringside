"""
A run whose data could not be saved, between whole runs of the ONE scraper,
with the workflow file (.github/workflows/scrape.yml) deciding — as GitHub
would — whether each run syncs the database and settles picks.

What used to go wrong: the sync ran after a save that could not push. A
bout that run cancelled was refunded in the database, but the cancellation
lived only in the unsaved data file. The next run started from main's
older file, the page showed the bout again, and it was back on the site,
open, under the same key — while the database had it as cancelled.
"""
import pytest

from test_vanished_one import FF183_NAME, FULL, MERCERA, PULLED, bout_of, rows, run, saved_file  # noqa: F401
from test_workflow import DAILY, steps, walk, workflow  # noqa: F401  (run, steps, workflow are fixtures)


@pytest.fixture
def daily(run, tmp_path, monkeypatch, steps):
    """daily(when, pages, save) — the scraper run, then the save ("ok" or
    "not-pushed"; not-pushed puts back the file main still has), then the
    database sync if the workflow runs it. daily.db is the database: one
    result per fight key, and a row without a result never overwrites a
    stored one (as sync_db.push_fights)."""
    def go(when, pages, save="ok"):
        on_main = (tmp_path / "data" / "events.json").read_text(encoding="utf-8") \
            if (tmp_path / "data" / "events.json").exists() else None
        run(when, pages)
        ran, _ = walk(steps, "schedule", DAILY, failing={"save"} if save != "ok" else (), save_result=save)
        if "sync" in ran:
            for key, row in rows(tmp_path, monkeypatch, seen_at=when + ":00Z").items():
                if row.get("result_winner") or key not in go.db:
                    go.db[key] = row.get("result_winner")
        if save != "ok":
            (tmp_path / "data" / "events.json").write_text(on_main, encoding="utf-8")
        return {e["name"]: e for e in saved_file(tmp_path)["events"]}
    go.db = {}
    return go


def agree(events, db):
    """Every bout in the data file has the same 'cancelled or not' in the database."""
    for ev in events.values():
        for f in ev["fights"]:
            void_in_file = (f.get("result") or {}).get("winner") == "void"
            assert (db.get(f["key"]) == "void") == void_in_file, (f["fighter_a"]["name"], f["fighter_b"]["name"])


def test_a_cancellation_that_was_not_saved_is_not_refunded(daily):
    daily("2026-12-08T10:00", FULL)
    daily("2026-12-09T10:00", PULLED)                       # missing, read once
    out = daily("2026-12-10T10:00", PULLED, save="not-pushed")   # would cancel — but is not saved
    key = bout_of(out[FF183_NAME], MERCERA)["key"]
    assert daily.db[key] is None, "no refund from a run whose data never reached main"
    # next day the page shows the bout again: on the site, open, same key —
    # and the database agrees
    back = daily("2026-12-11T10:00", FULL)
    bout = bout_of(back[FF183_NAME], MERCERA)
    assert bout["key"] == key and bout["result"] is None and "missing" not in bout
    agree(back, daily.db)
    # pulled again for good: the cancellation is saved, and only then refunded
    daily("2026-12-12T10:00", PULLED)
    done = daily("2026-12-13T10:00", PULLED)
    assert bout_of(done[FF183_NAME], MERCERA)["result"]["winner"] == "void" and daily.db[key] == "void"
    agree(done, daily.db)


def test_the_database_is_synced_as_soon_as_a_save_works_again(daily):
    daily("2026-12-08T10:00", FULL)
    daily("2026-12-09T10:00", PULLED)
    daily("2026-12-10T10:00", PULLED, save="not-pushed")
    out = daily("2026-12-10T16:00", PULLED)                 # same news, saved this time
    assert bout_of(out[FF183_NAME], MERCERA)["result"]["winner"] == "void"
    agree(out, daily.db)
