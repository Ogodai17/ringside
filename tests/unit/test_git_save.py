"""
scraper/git_save.py: saving the run's files to the repository, with retry.

Everything here happens between throwaway git repositories in a temp folder:
`origin.git` plays GitHub, `runner` is the checkout the daily job works in,
and `other` is somebody else (a merged pull request, a hand edit) pushing to
the same branch. Local folders need no network, so this is offline.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import git_save

ROOT = Path(__file__).resolve().parents[2]

FILES = {
    "data/events.json": '{"events": ["old"]}\n',
    "data/ufc_events.json": '{"events": []}\n',
    "data/discord_feed_state.json": '{"posted": {}}\n',
    "previews/a.html": "<p>a</p>\n",
    "index.html": "<h1>old</h1>\n",
    "scraper/code.py": "print('v1')\n",
}
# What the workflow's first save step names, and what it leaves to the second.
SITE = ["data", "previews", "sitemap.xml", "index.html", "CNAME"]
FEED = "data/discord_feed_state.json"


@pytest.fixture(autouse=True)
def plain_git(monkeypatch, tmp_path):
    """Git exactly as on a fresh machine: no personal settings (signing,
    hooks, aliases) leaking into the throwaway repositories."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(var, raising=False)


def g(repo, *args):
    r = subprocess.run(["git", "-c", "user.name=Someone", "-c", "user.email=someone@example.com", *args],
                       cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
    return r.stdout.strip()


def write(repo, files):
    for name, text in files.items():
        p = Path(repo) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def push_as_someone_else(other, files, message="someone else's change"):
    g(other, "pull", "-q", "origin", "main")
    write(other, files)
    g(other, "add", "-A")
    g(other, "commit", "-q", "-m", message)
    g(other, "push", "-q", "origin", "main")
    return g(other, "rev-parse", "HEAD")


class World:
    def __init__(self, tmp):
        self.origin = tmp / "origin.git"
        self.runner = tmp / "runner"
        self.other = tmp / "other"

    def tip(self):
        return g(self.origin, "rev-parse", "main")

    def on_origin(self, name, at="main"):
        r = subprocess.run(["git", "show", f"{at}:{name}"], cwd=self.origin, capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def log(self):
        return g(self.origin, "log", "--format=%s", "main").splitlines()

    def files_in(self, commit):
        return sorted(g(self.origin, "diff-tree", "-r", "--no-commit-id", "--name-only", commit).splitlines())


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    g(tmp_path, "init", "-q", "--bare", "-b", "main", str(w.origin))
    seed = tmp_path / "seed"
    g(tmp_path, "clone", "-q", str(w.origin), str(seed))
    g(seed, "checkout", "-q", "-b", "main")
    write(seed, FILES)
    g(seed, "add", "-A")
    g(seed, "commit", "-q", "-m", "first")
    g(seed, "push", "-q", "origin", "main")
    g(tmp_path, "clone", "-q", str(w.origin), str(w.runner))
    g(tmp_path, "clone", "-q", str(w.origin), str(w.other))
    return w


class _NotedWaits:
    """Stands in for the `time` module inside git_save only: sleep() notes the
    wait down instead of waiting, everything else is the real thing.

    It must not replace the real time.sleep for everyone: Python itself calls
    that for a thousandth of a second while it waits for a `git` command with
    a time limit to exit, and on a slow machine that extra wait used to land
    in the list and fail a test now and then."""

    def __init__(self, waited):
        self.sleep = waited.append

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def no_waiting(monkeypatch):
    """The retry waits 2, 5 and 10 seconds; a test only notes them down."""
    waited = []
    monkeypatch.setattr(git_save, "time", _NotedWaits(waited))
    return waited


# ---------- the ordinary day ----------

def test_nothing_changed_means_nothing_is_pushed(world, capsys):
    before = world.tip()
    assert git_save.save(world.runner, SITE, "Update fight card data") == 0
    assert world.tip() == before
    assert "Nothing to save" in capsys.readouterr().out


def test_changed_files_arrive_as_one_commit_by_the_bot(world):
    write(world.runner, {"data/events.json": '{"events": ["new"]}\n', "index.html": "<h1>new</h1>\n"})
    start = g(world.runner, "rev-parse", "HEAD")
    assert git_save.save(world.runner, SITE, "Update fight card data 2026-12-14", skip=[FEED]) == 0

    assert world.log() == ["Update fight card data 2026-12-14", "first"]
    assert world.on_origin("data/events.json") == '{"events": ["new"]}\n'
    assert world.on_origin("index.html") == "<h1>new</h1>\n"
    assert world.files_in(world.tip()) == ["data/events.json", "index.html"]
    assert g(world.origin, "log", "-1", "--format=%an <%ae>", "main") == "Pick A Fight Bot <bot@pickafight.now>"
    # The checkout itself is left exactly as the run made it: same commit,
    # same files — the database sync reads them next.
    assert g(world.runner, "rev-parse", "HEAD") == start
    assert (world.runner / "data/events.json").read_text() == '{"events": ["new"]}\n'


def test_only_the_named_files_are_saved(world):
    """A changed file that is not on the list (code, or the Discord memory
    that the second save step owns) stays out of the commit, and stays
    changed in the checkout."""
    write(world.runner, {"data/events.json": "fresh\n", FEED: '{"posted": {"x": 1}}\n', "scraper/code.py": "print('edited')\n"})
    assert git_save.save(world.runner, SITE, "data", skip=[FEED]) == 0
    assert world.files_in(world.tip()) == ["data/events.json"]
    assert world.on_origin(FEED) == FILES[FEED]
    assert world.on_origin("scraper/code.py") == FILES["scraper/code.py"]
    assert (world.runner / FEED).read_text() == '{"posted": {"x": 1}}\n'


def staged(repo):
    """What `git commit` would take right now: the checkout's staging area."""
    return g(repo, "diff", "--cached", "--name-only").splitlines()


def test_the_checkouts_own_staging_area_is_never_used(world, no_waiting):
    """The script builds its commit in a scratch staging area in a temp
    folder. If it used the checkout's real one instead, that would be left
    holding somebody else's newer files as "staged changes", and anything
    in the job that looks at git afterwards would be looking at a mix."""
    write(world.runner, {"data/events.json": '{"events": ["new"]}\n', "previews/b.html": "<p>b</p>\n"})
    (world.runner / "previews/a.html").unlink()
    push_as_someone_else(world.other, {"scraper/code.py": "print('v2')\n"})
    assert staged(world.runner) == []
    index_before = (world.runner / ".git" / "index").read_bytes()

    assert git_save.save(world.runner, SITE, "Update fight card data", skip=[FEED]) == 0
    assert world.on_origin("previews/b.html") == "<p>b</p>\n" and world.on_origin("scraper/code.py") == "print('v2')\n"
    assert staged(world.runner) == [], "after a save nothing is staged in the checkout"
    assert (world.runner / ".git" / "index").read_bytes() == index_before
    # The run's files are still just "changed", exactly as the run left them.
    changed = [line.split() for line in g(world.runner, "--no-optional-locks", "status", "--porcelain").splitlines()]
    assert changed == [["M", "data/events.json"], ["D", "previews/a.html"], ["??", "previews/b.html"]]

    # A clash and a push that fails leave it alone just the same.
    write(world.runner, {"index.html": "<h1>mine</h1>\n"})
    push_as_someone_else(world.other, {"index.html": "<h1>theirs</h1>\n"})
    assert git_save.save(world.runner, SITE, "Update fight card data", skip=[FEED]) == 2
    g(world.runner, "remote", "set-url", "--push", "origin", str(world.origin.parent / "gone.git"))
    write(world.runner, {"previews/c.html": "<p>c</p>\n"})
    assert git_save.save(world.runner, ["previews"], "Update fight card data") == 1
    assert staged(world.runner) == []


def test_something_staged_by_hand_is_neither_saved_nor_unstaged(world):
    write(world.runner, {"scraper/code.py": "print('half done')\n", "data/events.json": "fresh\n"})
    g(world.runner, "add", "scraper/code.py")
    assert git_save.save(world.runner, SITE, "Update fight card data") == 0
    assert world.files_in(world.tip()) == ["data/events.json"]
    assert world.on_origin("scraper/code.py") == FILES["scraper/code.py"]
    assert staged(world.runner) == ["scraper/code.py"]


def test_new_and_removed_files_inside_a_folder_are_saved(world):
    write(world.runner, {"previews/b.html": "<p>b</p>\n", "sitemap.xml": "<urlset/>\n"})
    (world.runner / "previews/a.html").unlink()
    assert git_save.save(world.runner, SITE, "pages") == 0
    assert world.on_origin("previews/b.html") == "<p>b</p>\n"
    assert world.on_origin("sitemap.xml") == "<urlset/>\n"
    assert world.on_origin("previews/a.html") is None


def test_a_name_that_matches_no_file_is_not_an_error(world):
    """The page list names CNAME, which this repository may not have."""
    assert not (world.runner / "CNAME").exists()
    write(world.runner, {"index.html": "<h1>new</h1>\n"})
    assert git_save.save(world.runner, ["CNAME", "index.html", "no-such-folder"], "pages") == 0
    assert world.on_origin("index.html") == "<h1>new</h1>\n"


def test_two_saves_in_one_run_do_not_carry_each_others_files(world):
    """Step one saves data and pages, step two saves the Discord memory."""
    write(world.runner, {"data/events.json": "fresh\n"})
    assert git_save.save(world.runner, SITE, "Update fight card data", skip=[FEED]) == 0
    write(world.runner, {FEED: '{"sent": {"card:x": {}}}\n'})
    assert git_save.save(world.runner, [FEED], "Update Discord feed memory") == 0

    assert world.log() == ["Update Discord feed memory", "Update fight card data", "first"]
    assert world.files_in(world.tip()) == [FEED]
    assert world.files_in(world.tip() + "~1") == ["data/events.json"]
    # and a third call finds nothing left to do
    assert git_save.save(world.runner, [FEED], "again") == 0
    assert len(world.log()) == 3


# ---------- someone else pushed ----------

def test_someone_pushed_while_the_run_was_working(world):
    """The failure this script exists for: main moved, a plain push is refused."""
    write(world.runner, {"data/events.json": "fresh\n"})
    theirs = push_as_someone_else(world.other, {"scraper/code.py": "print('v2')\n"})

    assert git_save.save(world.runner, SITE, "Update fight card data") == 0
    assert world.on_origin("data/events.json") == "fresh\n"
    assert world.on_origin("scraper/code.py") == "print('v2')\n"            # their work is still there
    assert g(world.origin, "rev-parse", "main~1") == theirs                 # ours sits on top of theirs
    assert world.files_in(world.tip()) == ["data/events.json"]
    # The checkout still runs the code this run started with.
    assert (world.runner / "scraper/code.py").read_text() == FILES["scraper/code.py"]


def test_a_plain_push_would_have_been_refused(world):
    """Proof that the test above is about the real problem."""
    write(world.runner, {"data/events.json": "fresh\n"})
    g(world.runner, "add", "-A")
    g(world.runner, "commit", "-q", "-m", "data")
    push_as_someone_else(world.other, {"scraper/code.py": "print('v2')\n"})
    r = subprocess.run(["git", "push", "origin", "HEAD:main"], cwd=world.runner, capture_output=True, text=True)
    assert r.returncode != 0 and "rejected" in r.stderr


def test_someone_pushes_in_the_instant_between_looking_and_pushing(world, monkeypatch, no_waiting, capsys):
    """The branch moves after the fetch: the first push is refused, the
    script waits, fetches again and the second push goes through."""
    write(world.runner, {"data/events.json": "fresh\n"})
    real, calls = git_save.git, []

    def git_with_a_rival(repo, *args, **kw):
        calls.append(args)
        if args[0] == "push" and sum(1 for c in calls if c[0] == "push") == 1:
            push_as_someone_else(world.other, {"scraper/code.py": "print('v2')\n"})
        return real(repo, *args, **kw)

    monkeypatch.setattr(git_save, "git", git_with_a_rival)
    assert git_save.save(world.runner, SITE, "Update fight card data") == 0

    pushes = [c for c in calls if c[0] == "push"]
    assert len(pushes) == 2 and no_waiting == [2]
    assert world.log() == ["Update fight card data", "someone else's change", "first"]
    assert world.on_origin("scraper/code.py") == "print('v2')\n"
    assert "on try 2" in capsys.readouterr().out
    # Never a forced push, in any form.
    for c in pushes:
        assert not any(a.startswith("-f") or a.startswith("--force") or a.startswith("+") for a in c[1:]), c


def test_the_branch_changed_a_listed_file_this_run_did_not_touch(world):
    """Their change to previews/a.html must not be undone just because
    "previews" is on this run's list."""
    write(world.runner, {"data/events.json": "fresh\n"})
    push_as_someone_else(world.other, {"previews/a.html": "<p>fixed by hand</p>\n"})
    assert git_save.save(world.runner, SITE, "data") == 0
    assert world.on_origin("previews/a.html") == "<p>fixed by hand</p>\n"
    assert world.on_origin("data/events.json") == "fresh\n"


def test_the_same_change_on_both_sides_is_not_a_clash(world):
    write(world.runner, {"data/events.json": "fresh\n"})
    theirs = push_as_someone_else(world.other, {"data/events.json": "fresh\n"})
    assert git_save.save(world.runner, SITE, "data") == 0
    assert world.tip() == theirs                                           # nothing to add


# ---------- two versions of the same file: do not guess ----------

def test_a_different_version_of_the_same_file_is_never_overwritten(world, capsys, no_waiting):
    write(world.runner, {"data/events.json": "from this run\n", "index.html": "<h1>new</h1>\n"})
    theirs = push_as_someone_else(world.other, {"data/events.json": "fixed by hand\n"})

    assert git_save.save(world.runner, SITE, "Update fight card data") == 2
    said = capsys.readouterr().out
    assert "::error" in said and "data/events.json" in said and "next run" in said
    # GitHub is exactly as the other person left it — not even the file that
    # did not clash was pushed (half a run's files would not match each other).
    assert world.tip() == theirs
    assert world.on_origin("data/events.json") == "fixed by hand\n"
    assert world.on_origin("index.html") == FILES["index.html"]
    assert no_waiting == []                                                # no point retrying a clash
    # The run's own files are still in the checkout for the database sync.
    assert (world.runner / "data/events.json").read_text() == "from this run\n"
    assert g(world.runner, "status", "--porcelain") != ""
    assert not (world.runner / ".git" / "rebase-merge").exists()


def test_a_failed_data_save_does_not_take_the_discord_memory_down_with_it(world, no_waiting):
    """If the first save step fails, the second must still save the Discord
    memory — or the next run would post the same messages again."""
    write(world.runner, {"data/events.json": "from this run\n"})
    push_as_someone_else(world.other, {"data/events.json": "fixed by hand\n"})
    assert git_save.save(world.runner, SITE, "Update fight card data", skip=[FEED]) == 2

    write(world.runner, {FEED: '{"sent": {"results:x": {}}}\n'})
    assert git_save.save(world.runner, [FEED], "Update Discord feed memory") == 0
    assert world.on_origin(FEED) == '{"sent": {"results:x": {}}}\n'
    assert world.on_origin("data/events.json") == "fixed by hand\n"         # still theirs
    assert world.files_in(world.tip()) == [FEED]


def test_the_discord_memory_is_not_saved_by_the_data_step(world):
    """...and the other way round: the data step never carries a half-written
    Discord memory along."""
    write(world.runner, {FEED: '{"sent": {"results:x": {}}}\n'})
    before = world.tip()
    assert git_save.save(world.runner, SITE, "Update fight card data", skip=[FEED]) == 0
    assert world.tip() == before


# ---------- GitHub cannot be reached ----------

def test_gives_up_after_four_tries_and_says_so(world, capsys, no_waiting):
    write(world.runner, {"data/events.json": "fresh\n"})
    g(world.runner, "remote", "set-url", "--push", "origin", str(world.origin.parent / "gone.git"))
    before = world.tip()
    assert git_save.save(world.runner, SITE, "data") == 1
    said = capsys.readouterr().out
    assert "::error" in said and "Tried 4 times" in said and "NOT on origin/main" in said
    assert no_waiting == [2, 5, 10]
    assert world.tip() == before


def test_a_fetch_that_fails_is_tried_again_too(world, monkeypatch, no_waiting):
    write(world.runner, {"data/events.json": "fresh\n"})
    real, fetches = git_save.git, []

    def flaky(repo, *args, **kw):
        if args[0] == "fetch":
            fetches.append(args)
            if len(fetches) < 3:
                return subprocess.CompletedProcess(args, 128, b"", b"fatal: unable to access the remote")
        return real(repo, *args, **kw)

    monkeypatch.setattr(git_save, "git", flaky)
    assert git_save.save(world.runner, SITE, "data") == 0
    assert len(fetches) == 3 and no_waiting == [2, 5]
    assert world.on_origin("data/events.json") == "fresh\n"


def test_a_push_that_hangs_counts_as_a_failed_try(world, monkeypatch, no_waiting):
    """A connection to GitHub that never answers must not hold the job (and
    every run queued behind it) for hours."""
    write(world.runner, {"data/events.json": "fresh\n"})
    real, hung = subprocess.run, []

    def run(cmd, **kw):
        if cmd[:2] == ["git", "push"] and not hung:
            hung.append(kw.get("timeout"))
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        return real(cmd, **kw)

    monkeypatch.setattr(git_save.subprocess, "run", run)
    assert git_save.save(world.runner, SITE, "data") == 0
    assert hung == [git_save.NET_TIMEOUT] and 0 < git_save.NET_TIMEOUT <= 300
    assert no_waiting == [2] and world.on_origin("data/events.json") == "fresh\n"


def test_not_on_a_branch_is_an_error_not_a_crash(world, capsys):
    write(world.runner, {"data/events.json": "fresh\n"})
    g(world.runner, "checkout", "-q", "--detach")
    assert git_save.save(world.runner, SITE, "data") == 1
    assert "::error" in capsys.readouterr().out
    # ...unless the branch is named.
    assert git_save.save(world.runner, SITE, "data", branch="main") == 0
    assert world.on_origin("data/events.json") == "fresh\n"


# ---------- as the workflow runs it ----------

def test_works_in_the_one_commit_deep_checkout_github_actions_makes(world, tmp_path):
    """actions/checkout fetches only the newest commit."""
    push_as_someone_else(world.other, {"scraper/code.py": "print('v2')\n"}, "second")
    shallow = tmp_path / "shallow"
    g(tmp_path, "clone", "-q", "--depth", "1", world.origin.as_uri(), str(shallow))
    assert g(shallow, "rev-list", "--count", "HEAD") == "1"
    write(shallow, {"data/events.json": "fresh\n"})
    push_as_someone_else(world.other, {"scraper/code.py": "print('v3')\n"}, "third")

    assert git_save.save(shallow, SITE, "Update fight card data") == 0
    assert world.log() == ["Update fight card data", "third", "second", "first"]
    assert world.on_origin("data/events.json") == "fresh\n"
    assert world.on_origin("scraper/code.py") == "print('v3')\n"


def test_the_command_line_the_workflow_uses(world):
    write(world.runner, {"data/events.json": "fresh\n", FEED: "half written\n"})
    r = subprocess.run([sys.executable, str(ROOT / "scraper" / "git_save.py"), "-m", "Update fight card data 2026-12-14",
                        "--except", FEED, "data", "previews", "sitemap.xml", "index.html", "CNAME"],
                       cwd=world.runner, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Saved to origin/main" in r.stdout
    assert world.log()[0] == "Update fight card data 2026-12-14"
    assert world.files_in(world.tip()) == ["data/events.json"]

    r = subprocess.run([sys.executable, str(ROOT / "scraper" / "git_save.py"), "-m", "Update Discord feed memory", FEED],
                       cwd=world.runner, capture_output=True, text=True)
    assert r.returncode == 0 and world.on_origin(FEED) == "half written\n"


def run_as_a_workflow_step(world, tmp_path, *args):
    """git_save.py the way a workflow step runs it. GitHub names a file in
    GITHUB_OUTPUT; whatever the script writes there is what later steps see."""
    output = tmp_path / "github_output"
    output.write_text("earlier=line\n")
    r = subprocess.run([sys.executable, str(ROOT / "scraper" / "git_save.py"), *args], cwd=world.runner,
                       capture_output=True, text=True, env=dict(os.environ, GITHUB_OUTPUT=str(output)))
    return r, output.read_text()


def test_the_workflow_is_told_that_the_save_went_well(world, tmp_path):
    r, told = run_as_a_workflow_step(world, tmp_path, "-m", "data", "data")
    assert r.returncode == 0 and told == "earlier=line\nresult=ok\n"          # nothing to save

    write(world.runner, {"data/events.json": "from this run\n"})
    r, told = run_as_a_workflow_step(world, tmp_path, "-m", "data", "data")
    assert r.returncode == 0 and told == "earlier=line\nresult=ok\n"          # saved
    assert world.on_origin("data/events.json") == "from this run\n"


def test_the_workflow_is_told_a_clash_from_a_push_that_failed(world, tmp_path):
    """The workflow skips the database sync after a clash and only after a
    clash, so the two kinds of "not saved" must be told apart."""
    write(world.runner, {"data/events.json": "from this run\n"})
    push_as_someone_else(world.other, {"data/events.json": "fixed by hand\n"})
    r, told = run_as_a_workflow_step(world, tmp_path, "-m", "data", "data")
    assert r.returncode == 2 and told == "earlier=line\nresult=clash\n"

    g(world.runner, "checkout", "-q", "--detach")                              # nowhere to push to
    r, told = run_as_a_workflow_step(world, tmp_path, "-m", "data", "data")
    assert r.returncode == 1 and told == "earlier=line\nresult=not-pushed\n"


def test_a_folder_that_is_not_a_checkout_is_reported_as_not_pushed(tmp_path):
    output = tmp_path / "github_output"
    plain = tmp_path / "plain folder"
    plain.mkdir()
    r = subprocess.run([sys.executable, str(ROOT / "scraper" / "git_save.py"), "-m", "data", "data"], cwd=plain,
                       capture_output=True, text=True,
                       env=dict(os.environ, GITHUB_OUTPUT=str(output), GIT_CEILING_DIRECTORIES=str(tmp_path)))
    assert r.returncode == 1 and output.read_text() == "result=not-pushed\n"


def test_reporting_to_the_workflow_never_changes_the_outcome(world, tmp_path, monkeypatch, capsys):
    """Outside GitHub Actions there is no such file; and a file that can't
    be written must not turn a good save into a failed one."""
    monkeypatch.chdir(world.runner)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert git_save.main(["-m", "data", "data"]) == 0                          # nothing to save, nothing to tell
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "no such folder" / "output"))
    write(world.runner, {"data/events.json": "fresh\n"})
    assert git_save.main(["-m", "data", "data"]) == 0
    assert "::warning title=Could not report the save's result::" in capsys.readouterr().out
    assert world.on_origin("data/events.json") == "fresh\n"


def test_exit_codes_reach_the_workflow(world):
    """The workflow turns the run red on a non-zero exit code."""
    write(world.runner, {"data/events.json": "from this run\n"})
    push_as_someone_else(world.other, {"data/events.json": "fixed by hand\n"})
    r = subprocess.run([sys.executable, str(ROOT / "scraper" / "git_save.py"), "-m", "data", "data"],
                       cwd=world.runner, capture_output=True, text=True)
    assert r.returncode == 2 and "::error" in r.stdout
