"""
Every committed state of the data files, replayed through the preview
builder in order, one "daily run" per commit, with its memory of page
addresses carried from run to run.

On the real history the old builder deleted dozens of published pages:
every matchup page once its card was over, every card page once the card
left the data file, and the pages of cards that were renamed
("ufc-fight-night-adesanya-vs-magomedov.html", "one-fight-night-49-gabriel-
vs-rasulov.html"). Here no address that was ever written may disappear, and
the sitemap may only name pages that exist.

Needs the repository's whole history (CI checks it out with fetch-depth: 0);
locally, a shallow clone skips this test.
"""
import io
import json
import shutil
import subprocess
from contextlib import redirect_stdout
from datetime import date
from xml.etree import ElementTree as etree

import pytest

import generate_previews as gp
from saved import ROOT

FILES = ("data/events.json", "data/ufc_events.json")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture(scope="module")
def commits():
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    if git("rev-parse", "--is-shallow-repository").strip() == "true":
        pytest.skip("shallow clone: the data history is not here (git fetch --unshallow)")
    rows = [line.split() for line in git("log", "--reverse", "--format=%H %cs", "HEAD", "--", *FILES).splitlines()]
    if len(rows) < 20:
        pytest.skip("too little data history in this clone")
    return rows


def test_no_published_preview_address_is_ever_lost(commits, tmp_path, monkeypatch):
    data, out = tmp_path / "data", tmp_path / "previews"
    data.mkdir()
    ever, runs = set(), 0
    for commit, day in commits:
        for path in FILES:
            try:
                text = git("show", f"{commit}:{path}")
            except subprocess.CalledProcessError:
                text = '{"events": []}'
            (tmp_path / path).write_text(text, encoding="utf-8")
        monkeypatch.setattr(gp, "_today", lambda day=day: date.fromisoformat(day))
        monkeypatch.setattr("sys.argv", ["gp", "--data", *[str(tmp_path / p) for p in FILES], "--out", str(out)])
        try:
            with redirect_stdout(io.StringIO()):
                gp.main()
        except SystemExit:
            continue                                   # no events at all: the job leaves everything alone
        runs += 1
        now = {p.relative_to(out).as_posix() for p in out.rglob("*.html")}
        assert ever <= now, f"{commit[:7]} ({day}) lost {sorted(ever - now)}"
        ever |= now
        locs = [e.text for e in etree.parse(str(tmp_path / "sitemap.xml")).iter(
            "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
        assert len(locs) == len(set(locs)), commit
        for loc in locs:
            rel = loc[len(gp.BASE):]
            if rel.startswith("previews/") and rel != "previews/":
                assert (tmp_path / rel).is_file(), f"{commit[:7]}: the sitemap names {rel}, which does not exist"
    assert runs >= 20 and len(ever) > 50
    memory = json.loads((data / gp.PAGES_FILE).read_text(encoding="utf-8"))
    pages = [e["page"] for e in memory["events"].values()] + [f["page"] for f in memory["fights"].values()]
    assert len(pages) == len(set(pages)), "two cards or bouts share a page"
