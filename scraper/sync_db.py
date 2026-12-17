#!/usr/bin/env python3
"""
Push fights, odds, start times and results into the Pick A Fight database,
then settle finished picks. Runs in GitHub Actions after the scrapers.

Needs:
  site_config.json  → database_url (the Supabase project URL)
  env SUPABASE_SECRET_KEY → the project's SECRET key, stored as a GitHub
                            repository secret (never in the repo or the site)

Without both, it prints a note and exits cleanly.

Fight keys: every fight in the data files carries its own ("key"), given
once by the scrapers and never worked out again — see
scraper/fight_identity.py. The site reads the same field (mapFight() in
templates/index.html). Only a fight from a file written before keys were
saved has none; for it both sides fall back to the old formula,
  'f' + base36(abs(int32 hash of "promotion|event name|fighter A|fighter B"))
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))
import off_card  # noqa: E402
import site_config  # noqa: E402
# The key formula lives in fight_identity.py now; the names are kept here
# because other scripts and the tests import them from this file.
from fight_identity import base36, fight_key, js_hash, key_of  # noqa: E402,F401


def discipline(d: str) -> str:
    if d == "mt":
        return "mt"
    if d in ("kb", "kickboxing"):
        return "kb"
    if d == "grappling":
        return "grappling"
    return "mma"


def rows_from_data(seen_at=None):
    """One row per fight in the data files. Every row of a bout that is on
    its card carries last_seen_at = seen_at (one timestamp for the whole run,
    now if not given): settle_all() reads it to tell a bout that dropped off
    its card from one still listed, and refunds picks stranded on the former
    (fight_expired() in setup.sql). place_pick() reads it too: a bout whose
    stamp is older than the newest one was not on the card in the latest run,
    and takes no new picks.

    A bout the scrapers keep in the file although the page no longer shows
    it ("missing", or its whole card "unlisted" — scraper/off_card.py) is
    still sent, so its names and odds stay current, but WITHOUT the stamp:
    its old one stays in the database, which is exactly "not on the card in
    the latest run". So the database turns new picks on it away, and if the
    scrapers never get to cancel it, the database's own safety net refunds
    it after the card.

    On a card that is off the schedule ("unlisted") NO row is stamped, not
    even a bout that was cancelled earlier and has its result. One stamped
    row would tell the database "this card is still arriving", and its
    3-day rule would then refund the card's open bouts the moment the card
    starts — although the scrapers had not yet decided the card is off. A
    row with a result doesn't need the stamp for anything."""
    seen_at = seen_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for name, default_promo in (("events.json", "ONE"), ("ufc_events.json", "UFC")):
        p = ROOT / "data" / name
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for ev in data.get("events", []):
            promo = ev.get("promotion") or data.get("promotion") or default_promo
            ev_name = ev.get("name") or "Event"
            date = ev.get("date") if re.match(r"^\d{4}-\d{2}-\d{2}$", ev.get("date") or "") else None
            starts = ev.get("start") or (f"{date}T00:00:00Z" if date else None)
            for f in ev.get("fights", []):
                a, b = (f.get("fighter_a") or {}).get("name"), (f.get("fighter_b") or {}).get("name")
                odds = f.get("odds") or []
                if not (a and b and len(odds) == 2 and all(isinstance(x, (int, float)) and x > 1 for x in odds)):
                    continue
                row = {
                    "fight_key": key_of(promo, ev_name, f),
                    "promotion": promo, "event_name": ev_name, "event_date": date, "starts_at": starts,
                    "fighter_a": a, "fighter_b": b,
                    "discipline": discipline(f.get("discipline", "mma")),
                    "rounds": 5 if re.search(r"5 rds|world champ|title", f.get("label") or "", re.I) else 3,
                    "odds_a": round(odds[0], 2), "odds_b": round(odds[1], 2),
                }
                if not (off_card.is_off(ev, f) or off_card.is_unlisted(ev)):
                    row["last_seen_at"] = seen_at
                r = f.get("result")
                if r and r.get("winner") == "void":
                    # Bout cancelled: settle_all refunds every pick on it
                    row.update(result_winner="void", result_method=None,
                               result_round=None, result_finish=None)
                elif r and r.get("winner") in ("a", "b", "draw"):
                    method = r.get("method")
                    if method == "Draw":
                        row["result_winner"] = "draw"
                    else:
                        row["result_winner"] = r["winner"]
                    row["result_method"] = method
                    row["result_round"] = r.get("round")
                    fin = r.get("finish")
                    if fin is None and method:
                        fin = method != "Decision" and method != "Draw"
                    row["result_finish"] = fin
                rows.append(row)
    return rows


def call(url, key, path, body, prefer=None):
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key
    if prefer:
        headers["Prefer"] = prefer
    req = urllib.request.Request(url + path, method="POST", data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode() or "null"
        return json.loads(raw)


def push_fights(url, key, rows, send=call):
    """Upsert the rows; returns how many carried a result."""
    with_result = [r for r in rows if "result_winner" in r and "last_seen_at" in r]
    without = [r for r in rows if "result_winner" not in r and "last_seen_at" in r]
    # Open bouts that are off their card for now: sent without the stamp, so
    # the one already stored stays (see rows_from_data).
    off = [r for r in rows if "result_winner" not in r and "last_seen_at" not in r]
    # Bouts with a result on a card that is off the schedule: no stamp either.
    result_off = [r for r in rows if "result_winner" in r and "last_seen_at" not in r]
    upsert = "resolution=merge-duplicates,return=minimal"

    def push(batches):
        # Separate batches (the API wants every row of a batch to have the
        # same columns): rows without a result never overwrite a stored result
        # with null, and rows without a stamp never touch a stored stamp.
        # Open bouts go first so they are never behind the newest last_seen_at,
        # not even between the requests (place_pick() would turn them away).
        for batch in batches:
            if batch:
                send(url, key, "/rest/v1/fights?on_conflict=fight_key", batch, prefer=upsert)

    try:
        push((without, off, with_result, result_off))
    except urllib.error.HTTPError as e:
        # A database still on an older supabase/setup.sql has no last_seen_at
        # column and refuses the whole upsert. Results and settlement matter
        # more than the stamp, so send the rows again without it.
        if e.code != 400 or "last_seen_at" not in e.read().decode("utf-8", "replace"):
            raise
        # The order in this message matters: the new settle_all() refunds every
        # pick more than 10 days past its fight, and the one-off repair can only
        # move picks that are still pending.
        print("::warning title=Database setup is out of date::The fights table has no last_seen_at column. "
              "In the Supabase SQL editor, in this order: FIRST run supabase/oneoff/2026-12-01-count-stranded-picks.sql "
              "and supabase/oneoff/2026-12-02-remap-renamed-bouts.sql, THEN paste the current supabase/setup.sql "
              "(its new settle_all() refunds picks left on old bouts, and the remap can't move a refunded pick). "
              "Synced without the column this time.")
        strip = lambda batch: [{k: v for k, v in r.items() if k != "last_seen_at"} for r in batch]
        push((strip(without) + off, strip(with_result) + result_off))
    return len(with_result) + len(result_off)


def get(url, key, path):
    headers = {"apikey": key}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url + path, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode() or "null")


def check_setup(url, key, fetch=get):
    """Is the database on the current supabase/setup.sql? Asks for a column
    the current version added (fights.result_changed_at, used to settle picks
    again when a result is corrected). On an older version everything else
    keeps working — the sync sends nothing that needs the new columns — but
    corrected results are not settled again, so the run says so. Returns
    True when the database is current, False when it is older, None when
    the question itself failed (then nothing is said).

    A database older still (without fights.last_seen_at, from before the
    settlement safety net) gets no word from here: push_fights() has
    already said what to do, and in which order — the one-off repair
    files FIRST, then the paste. "Just paste setup.sql" here as well would
    contradict that, and pasting first refunds picks the repair was meant
    to move (a refund can't be undone)."""
    for column in ("last_seen_at", "result_changed_at"):
        try:
            fetch(url, key, f"/rest/v1/fights?select={column}&limit=1")
        except urllib.error.HTTPError as e:
            if e.code in (400, 404) and column in e.read().decode("utf-8", "replace"):
                if column == "result_changed_at":
                    print("::warning title=Database setup is out of date::The database does not have this "
                          "version's supabase/setup.sql yet, so a result that is corrected later is NOT settled "
                          "again (picks stay as they were first settled). Paste the current supabase/setup.sql "
                          "into the Supabase SQL editor once (SETUP.md, \"Updating the database\"). Everything "
                          "else synced normally.")
                return False
            return None
        except (urllib.error.URLError, OSError, ValueError):
            return None
    return True


def main():
    cfg = site_config.load()
    url = (cfg.get("database_url") or "").rstrip("/")
    key = os.environ.get("SUPABASE_SECRET_KEY", "").strip()
    if not (url and key):
        print("Database sync not configured (needs database_url in site_config.json + SUPABASE_SECRET_KEY secret) — skipping")
        return
    rows = rows_from_data()
    with_result = push_fights(url, key, rows)
    # settle_all() also refunds picks stranded on bouts that never got a
    # result, and settles picks again whose result was corrected; those
    # are counted too.
    settled = call(url, key, "/rest/v1/rpc/settle_all", {})
    check_setup(url, key)
    print(f"✓ Synced {len(rows)} fights ({with_result} with results); settled {settled} picks")
    print(f"::notice title=Database sync::{len(rows)} fights synced, {settled} picks settled")


if __name__ == "__main__":
    main()
