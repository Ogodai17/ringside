#!/usr/bin/env python3
"""
Which fights did the site list (and take picks on) that never got a result?

Replays the git history of data/events.json and data/ufc_events.json, oldest
commit first, following every fight by the key the database uses:
promotion | event name | fighter A | fighter B. A pick made on a key that
later disappears with no result can never be paid out or refunded, so each
line of this report is a bout whose picks may be stuck.

Two kinds of line:
  vanished  the key was listed, never had a result, and is gone from the
            newest data file (bout dropped, fighters flipped or respelled,
            or the event aged out with the bout still open)
  open      still listed with no result although the event date has passed

Usage:
    python tests/history_replay.py [--repo PATH] [--as-of YYYY-MM-DD]

No network. Needs git and the repository's history (a shallow clone only
shows the commits it has). It's a report, not a check: it exits 0 whatever
it finds and whatever goes wrong while reading the history — an old commit
whose data file has another shape is skipped, not fatal.
"""
import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))
from sync_db import fight_key  # noqa: E402

FILES = (("data/events.json", "ONE"), ("data/ufc_events.json", "UFC"))
SETTLING = ("a", "b", "draw", "void")   # result winners that pay out or refund picks


def has_result(fight: dict) -> bool:
    r = fight.get("result")
    return isinstance(r, dict) and r.get("winner") in SETTLING


def _has_odds(fight: dict) -> bool:
    """Only fights with odds are sent to the database (see sync_db.rows_from_data)."""
    o = fight.get("odds")
    return isinstance(o, list) and len(o) == 2 and all(isinstance(x, (int, float)) and x > 1 for x in o)


# The history goes back to the site's first commits, and nothing promises
# every old data file looks like today's. Anything that isn't the expected
# shape is read as "not there" rather than stopping the report.

def _dicts(value) -> list[dict]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _name(fighter) -> str:
    name = fighter.get("name") if isinstance(fighter, dict) else None
    return name if isinstance(name, str) else ""


def _slug(fighter) -> str:
    profile = fighter.get("profile") if isinstance(fighter, dict) else None
    return profile.rstrip("/").split("/")[-1].lower() if isinstance(profile, str) else ""


def replay(snapshots, as_of: str | None = None) -> list[dict]:
    """Follow every fight through `snapshots` and return the ones left without
    a result.

    snapshots: (when, promotion, data) tuples, oldest first for each
               promotion; `data` is one data file's content at that time.
               A snapshot that isn't a JSON object is skipped as if that
               commit hadn't touched the file.
    as_of:     YYYY-MM-DD. Fights still listed with no result are reported
               as "open" only when their event date is before this day; left
               out, only vanished fights are reported.
    """
    seen = {}      # (promo, event, a, b) -> record
    newest = {}    # promo -> position of its newest snapshot
    # Snapshots are told apart by position, not by `when`: commits made in
    # the same second (a rebase stamps them all alike) share a timestamp,
    # and timestamps with different UTC offsets don't sort as text.
    for seq, (when, default_promo, data) in enumerate(snapshots):
        if not isinstance(data, dict):
            continue
        for ev in _dicts(data.get("events")):
            promo = str(ev.get("promotion") or data.get("promotion") or default_promo)
            for f in _dicts(ev.get("fights")):
                a, b = _name(f.get("fighter_a")), _name(f.get("fighter_b"))
                if not (a and b):
                    continue
                key = (promo, str(ev.get("name") or "Event"), a, b)
                rec = seen.setdefault(key, {
                    "fight_key": fight_key(*key), "promotion": promo, "event": key[1],
                    "fighter_a": a, "fighter_b": b, "first_seen": when, "source": default_promo,
                    "snapshots": 0, "settled": False, "synced": False})
                rec["last_seen"], rec["seq"] = when, seq
                rec["event_date"] = str(ev.get("date") or "")
                rec["snapshots"] += 1
                rec["settled"] = rec["settled"] or has_result(f)
                rec["synced"] = rec["synced"] or _has_odds(f)
                rec["slugs"] = frozenset(s for s in (_slug(f.get("fighter_a")), _slug(f.get("fighter_b"))) if s)
        newest[default_promo] = seq

    out = []
    for key, rec in seen.items():
        if rec["settled"]:
            continue
        gone = rec["seq"] != newest.get(rec["source"])
        if gone:
            rec["state"] = "vanished"
        elif as_of and rec["event_date"] and rec["event_date"] < as_of:
            rec["state"] = "open"
        else:
            continue
        rec["became"] = _successor(key, rec, seen) if gone else ""
        out.append(rec)
    out.sort(key=lambda r: (r["event_date"], r["promotion"], r["event"], r["first_seen"]))
    return [{k: v for k, v in r.items() if k not in ("slugs", "source", "settled", "seq")} for r in out]


def _successor(key, rec, seen) -> str:
    """The same two fighters under another key in the same event — listed the
    other way round, or (same profile links) with a name spelled differently."""
    promo, event, a, b = key
    for other_key, other in seen.items():
        if other_key == key or other_key[:2] != (promo, event) or other["seq"] < rec["seq"]:
            continue
        same_names = {other_key[2], other_key[3]} == {a, b}
        same_people = len(rec["slugs"]) == 2 and rec["slugs"] == other["slugs"]
        if same_names or same_people:
            how = "settled" if other["settled"] else "no result"
            return f"{other_key[2]} v {other_key[3]} ({how})"
    return ""


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"git {' '.join(args)} failed")
    return done.stdout


def snapshots_from_git(repo: Path, files=FILES):
    """Every committed version of each data file, oldest first."""
    for path, promo in files:
        for line in _git(repo, "log", "--reverse", "--format=%H %cI", "--", path).splitlines():
            commit, when = line.split()
            try:
                data = json.loads(_git(repo, "show", f"{commit}:{path}"))
            except (RuntimeError, ValueError):
                continue        # file deleted or unreadable in that commit
            yield when, promo, data


def table(rows: list[dict]) -> str:
    if not rows:
        return "No fights were left without a result."
    cols = [("state", "state"), ("fight_key", "key"), ("promotion", "promo"), ("event_date", "date"),
            ("event", "event"), ("bout", "bout"), ("synced", "in db"), ("first_seen", "first seen"),
            ("last_seen", "last seen"), ("became", "same fighters now listed as")]
    cells = []
    for r in rows:
        r = {**r, "bout": f"{r['fighter_a']} v {r['fighter_b']}", "synced": "yes" if r["synced"] else "no",
             "first_seen": r["first_seen"][:16], "last_seen": r["last_seen"][:16]}
        cells.append([str(r[k]) for k, _ in cols])
    widths = [max(len(title), *(len(row[i]) for row in cells)) for i, (_, title) in enumerate(cols)]
    lines = ["  ".join(title.ljust(w) for (_, title), w in zip(cols, widths)),
             "  ".join("-" * w for w in widths)]
    lines += ["  ".join(c.ljust(w) for c, w in zip(row, widths)) for row in cells]
    return "\n".join(line.rstrip() for line in lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=str(ROOT), help="repository to read (default: this one)")
    parser.add_argument("--as-of", default=date.today().isoformat(),
                        help="report still-listed fights with no result when their event is before this day")
    args = parser.parse_args(argv)
    try:
        rows = replay(snapshots_from_git(Path(args.repo)), as_of=args.as_of)
        report = table(rows)
    except Exception as e:      # a report must never fail the job that runs it
        print(f"Could not read the data history: {type(e).__name__}: {e}")
        return 0
    print(report)
    vanished = sum(1 for r in rows if r["state"] == "vanished")
    print(f"\n{len(rows)} fights without a result as of {args.as_of}: {vanished} vanished, {len(rows) - vanished} open. "
          f"'in db' = the fight had odds, so it was synced and may hold picks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
