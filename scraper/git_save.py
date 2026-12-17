"""
Save this run's files to the repository — and try again if someone else
pushed first.

The daily job writes fresh files (data, pages, the Discord feed's memory)
and has to put them on GitHub. A plain "git push" is refused whenever
anything else reached the branch while the job was running — a merged pull
request is enough — and the files were lost. This script does the save in a
way that survives that:

  1. Work out which of the named files this run changed.
  2. Ask GitHub for the newest version of the branch.
  3. Put this run's changed files on top of that newest version, as one new
     commit, and push it.
  4. If GitHub refuses because the branch moved again in that instant, wait a
     few seconds and go back to step 2. Four tries in all.

Three promises:

  * It never force-pushes. Every push is the ordinary kind that GitHub
    refuses if it would throw away somebody else's work.
  * It never guesses. If the newest version of the branch has changed one of
    the very files this run wants to save (say a data file was fixed by hand
    while the job ran), there are two different versions of a generated file
    and no safe way to pick. It saves nothing, leaves GitHub alone, prints an
    error and exits with code 2. The next run rebuilds everything from the
    newest version.
  * It never touches the files in the working folder, and never moves the
    local branch. The rest of the job keeps reading exactly what this run
    produced, whatever happened here. That is also why two saves in one job
    are independent: if saving the data fails, saving the Discord memory
    afterwards still works.

Only the files named on the command line are saved, nothing else that
happens to have changed.

Usage (from the repository folder):
  python scraper/git_save.py -m "Update fight card data 2026-12-14" data previews index.html
  python scraper/git_save.py -m "..." --except data/discord_feed_state.json data

Exit code: 0 = saved, or there was nothing to save.
           1 = could not push after every try (the files are NOT saved).
           2 = the branch has a different version of the same file (NOT saved).

Inside GitHub Actions the same answer is also handed to the workflow as the
step's "result" (ok / not-pushed / clash), so the last step can tell the two
kinds of "not saved" apart. After either one the workflow does not sync the
database (see .github/workflows/scrape.yml).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ATTEMPTS = 4
WAITS = (2, 5, 10)        # seconds to wait after the 1st, 2nd and 3rd failed try
NET_TIMEOUT = 60          # seconds one fetch or push may take before it counts as failed
# With these numbers a connection that never answers costs at most
# 4 tries x (60 s fetch + 60 s push) + 17 s of waiting = about 8.5 minutes.
# That has to stay under the 10 minutes the workflow gives a save step
# (timeout-minutes in .github/workflows/scrape.yml): if GitHub stopped the
# step first, the "Not saved — could not push" explanation would never be
# printed. tests/unit/test_workflow.py checks the two against each other.
BOT_NAME = "Pick A Fight Bot"
BOT_EMAIL = "bot@pickafight.now"

OK, NOT_PUSHED, CLASH = 0, 1, 2
RESULT_WORD = {OK: "ok", NOT_PUSHED: "not-pushed", CLASH: "clash"}     # what the workflow is told


class GitError(Exception):
    pass


def git(repo: Path, *args: str, index: str | None = None, stdin: bytes | None = None,
        check: bool = True, timeout: int | None = None) -> subprocess.CompletedProcess:
    """Run one git command in `repo`. `index` points git at a scratch staging
    area, so the checkout's own staging area is never touched. `timeout`
    is for the commands that talk to GitHub: a connection that hangs must
    count as a failed try, not hold the whole job up for hours."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if index:
        env["GIT_INDEX_FILE"] = index
    env.setdefault("GIT_AUTHOR_NAME", BOT_NAME)
    env.setdefault("GIT_AUTHOR_EMAIL", BOT_EMAIL)
    env.setdefault("GIT_COMMITTER_NAME", BOT_NAME)
    env.setdefault("GIT_COMMITTER_EMAIL", BOT_EMAIL)
    try:
        r = subprocess.run(["git", *args], cwd=repo, env=env, input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess(args, 124, b"", f"no answer after {timeout} seconds".encode())
    if check and r.returncode != 0:
        raise GitError(f"git {args[0]} failed: {r.stderr.decode('utf-8', 'replace').strip()[:500]}")
    return r


def out(r: subprocess.CompletedProcess) -> str:
    return r.stdout.decode("utf-8", "replace").strip()


def names(r: subprocess.CompletedProcess) -> list[str]:
    """File names from a git command run with -z (so odd characters survive)."""
    return [n for n in r.stdout.decode("utf-8", "surrogateescape").split("\0") if n]


def entry(repo: Path, tree: str, path: str) -> str | None:
    """How `tree` stores `path` ("<mode> blob <id>"), or None if it isn't there."""
    line = git(repo, "--literal-pathspecs", "ls-tree", "-z", tree, "--", path).stdout
    line = line.decode("utf-8", "surrogateescape").split("\0")[0]
    return line.split("\t")[0] if line else None


def changed_by_this_run(repo: Path, start: str, paths: list[str], skip: list[str], scratch: str) -> tuple[str, list[str]]:
    """The named files as they are in the working folder now, compared with
    the commit the run started from. Returns (snapshot, changed file names)."""
    git(repo, "read-tree", start, index=scratch)
    # A name that matches nothing at all (no CNAME file, say) makes git stop
    # with an error, so only pass the names that exist here or existed before.
    present = [p for p in paths
               if os.path.lexists(repo / p) or git(repo, "ls-tree", "-r", "--name-only", start, "--", p).stdout.strip()]
    if present:
        specs = present + [f":(exclude){s}" for s in skip]
        git(repo, "add", "-A", "--", *specs, index=scratch)
    mine = out(git(repo, "write-tree", index=scratch))
    return mine, names(git(repo, "diff-tree", "-r", "-z", "--name-only", start, mine))


def save(repo: Path | str, paths: list[str], message: str, skip: list[str] | tuple = (), remote: str = "origin",
         branch: str | None = None, attempts: int = ATTEMPTS, waits: tuple = WAITS) -> int:
    repo = Path(repo)
    try:
        if not branch:
            r = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
            branch = out(r)
            if r.returncode != 0 or not branch:
                print("::error title=Not saved::This checkout is not on a branch, so there is nowhere to push to. "
                      "Nothing was saved.")
                return NOT_PUSHED
        start = out(git(repo, "rev-parse", "HEAD"))
        with tempfile.TemporaryDirectory() as tmp:
            scratch = str(Path(tmp) / "index")
            mine, changed = changed_by_this_run(repo, start, list(paths), list(skip), scratch)
            if not changed:
                print("Nothing to save: this run did not change any of these files.")
                return OK
            print(f"{len(changed)} file(s) to save to {remote}/{branch}.")
            return _push_on_top(repo, start, mine, changed, message, remote, branch, attempts, waits, scratch)
    except GitError as e:
        print(f"::error title=Not saved::{e}. Nothing was pushed; the next run builds these files again.")
        return NOT_PUSHED


def _push_on_top(repo: Path, start: str, mine: str, changed: list[str], message: str, remote: str, branch: str,
                 attempts: int, waits: tuple, scratch: str) -> int:
    tracking = f"refs/remotes/{remote}/{branch}"
    why = "no attempt was made"
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            wait = waits[min(attempt - 2, len(waits) - 1)] if waits else 0
            print(f"Try {attempt} of {attempts} in {wait} s ({why}).")
            time.sleep(wait)

        r = git(repo, "fetch", "--no-tags", remote, f"+refs/heads/{branch}:{tracking}", check=False, timeout=NET_TIMEOUT)
        if r.returncode != 0:
            why = "could not read the newest version of the branch: " + r.stderr.decode("utf-8", "replace").strip()[-300:]
            continue
        tip = out(git(repo, "rev-parse", tracking))

        # Did the branch change one of the same files since this run started?
        if tip != start:
            theirs = set(names(git(repo, "diff-tree", "-r", "-z", "--name-only", start, tip)))
            clash = sorted(p for p in changed if p in theirs and entry(repo, tip, p) != entry(repo, mine, p))
            if clash:
                shown = ", ".join(clash[:5]) + (f" and {len(clash) - 5} more" if len(clash) > 5 else "")
                print(f"::error title=Not saved — the branch has a different version::While this run was working, "
                      f"{remote}/{branch} got its own change to {shown}. There are now two versions of a generated "
                      f"file and no safe way to pick one, so nothing was pushed and {remote}/{branch} was left as it "
                      f"is. Nothing needs fixing by hand: the next run starts from the newest version and builds "
                      f"these files again.")
                return CLASH

        # The newest version of the branch, with this run's changed files put on top.
        git(repo, "read-tree", tip, index=scratch)
        lines = []
        for p in changed:
            e = entry(repo, mine, p)
            lines.append(f"{e}\t{p}" if e else f"0 {'0' * 40}\t{p}")       # mode 0 = take the file out
        git(repo, "update-index", "-z", "--index-info", index=scratch,
            stdin="\0".join(lines).encode("utf-8", "surrogateescape") + b"\0")
        tree = out(git(repo, "write-tree", index=scratch))
        if tree == out(git(repo, "rev-parse", f"{tip}^{{tree}}")):
            print(f"Nothing to save: {remote}/{branch} already has exactly these files.")
            return OK
        commit = out(git(repo, "commit-tree", tree, "-p", tip, "-m", message))

        # An ordinary push: GitHub refuses it if the branch moved since the fetch above.
        r = git(repo, "push", remote, f"{commit}:refs/heads/{branch}", check=False, timeout=NET_TIMEOUT)
        if r.returncode == 0:
            print(f"Saved to {remote}/{branch} as {commit[:10]}" + (f" (on try {attempt})." if attempt > 1 else "."))
            return OK
        why = "the push was refused: " + r.stderr.decode("utf-8", "replace").strip()[-300:].replace("\n", " | ")

    print(f"::error title=Not saved — could not push::Tried {attempts} times and gave up ({why}). These files are "
          f"NOT on {remote}/{branch}. The next run builds them again and tries again.")
    return NOT_PUSHED


def tell_workflow(code: int) -> None:
    """Hand the outcome to GitHub Actions as this step's "result". GitHub
    names a file in GITHUB_OUTPUT for that; anywhere else there is no such
    file and nothing is written. A problem writing it must never change the
    outcome of the save itself."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"result={RESULT_WORD.get(code, 'not-pushed')}\n")
    except OSError as e:
        print(f"::warning title=Could not report the save's result::{e}")


def main(argv: list[str] | None = None) -> int:
    code = _main(argv)
    tell_workflow(code)
    return code


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help="files or folders to save (nothing else is saved)")
    ap.add_argument("-m", "--message", required=True, help="the commit message")
    ap.add_argument("--except", dest="skip", action="append", default=[], metavar="PATH",
                    help="leave this file or folder out, even though it is inside one of the paths")
    ap.add_argument("--branch", help="branch to push to (default: the branch that is checked out)")
    ap.add_argument("--remote", default="origin")
    args = ap.parse_args(argv)
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode != 0:
        print("::error title=Not saved::This is not a git checkout. Nothing was saved.")
        return NOT_PUSHED
    return save(top.stdout.strip(), args.paths, args.message, skip=args.skip, remote=args.remote, branch=args.branch)


if __name__ == "__main__":
    sys.exit(main())
