"""
.github/workflows/scrape.yml: the order of the daily job and what happens
when a step fails.

GitHub Actions can't be run here, so these tests read the workflow file and
walk through it the way GitHub would: for each kind of run (the 10:00 daily
run, a fight-night run, a manual run, a push to main) and for each step that
can fail, which steps run, which are skipped, and whether the run ends red.
"""
import fnmatch
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "scrape.yml"

DAILY = "0 10 * * *"
FIGHT_NIGHTS = ["30 18 * * 5", "0 6 * * 6", "30 5,7 * * 0"]

# Short names for the steps, in the order they must run.
ORDER = [
    ("checkout", "actions/checkout@v4"),
    ("python", "actions/setup-python@v5"),
    ("install", "Install dependencies"),
    ("one", "Scrape ONE Championship"),
    ("ufc", "Scrape UFC"),
    ("odds", "Set odds from fighter records"),
    ("market", "Market lines for UFC"),
    ("pages", "Build pages from site_config.json"),
    ("previews", "Generate fight previews + sitemap (all promotions, one pass)"),
    ("save", "Save data and pages"),
    ("sync", "Sync fights to database + settle picks"),
    ("feedtest", "Test Discord feed"),
    ("feed", "Post to Discord"),
    ("savefeed", "Save the Discord feed's memory"),
    ("awake", "Keep scorecard database awake"),
    ("sitetest", "Test site"),
    ("flag", "Flag scraper failures"),
]
SHORT = {long: short for short, long in ORDER}


@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps(workflow):
    out = []
    for s in workflow["jobs"]["scrape"]["steps"]:
        s = dict(s)
        s["short"] = SHORT[s.get("name") or s["uses"]]
        out.append(s)
    return out


def triggers(workflow):
    # YAML reads the bare word `on` as "true"; GitHub reads it as the key "on".
    return workflow.get("on") or workflow[True]


def condition(expr, github, outcomes, results=None):
    """Work out an `if:` the way GitHub does, for the few things this file uses."""
    def name(m):
        path = m.group(0)
        if path == "github.event_name":
            return repr(github["event_name"])
        if path == "github.event.schedule":
            return repr(github.get("schedule") or "")
        m2 = re.fullmatch(r"steps\.(\w+)\.outputs\.result", path)
        if m2:
            return repr((results or {}).get(m2.group(1), ""))  # a step that said nothing has an empty result
        m2 = re.fullmatch(r"steps\.(\w+)\.outcome", path)
        assert m2, f"the test does not know what {path} is"
        return repr(outcomes.get(m2.group(1), ""))        # a step that hasn't run has no outcome
    parts = re.split(r"('[^']*')", expr)                   # leave the quoted words alone
    py = "".join(p if p.startswith("'") else re.sub(r"[a-z_]+(?:\.\w+)+", name, p).replace("&&", " and ").replace("||", " or ")
                 for p in parts)
    assert re.fullmatch(r"[\w\s'=!()*,.:/+-]*", py), py
    return bool(eval(py, {"__builtins__": {}}))            # noqa: S307 — only our own workflow file


def walk(steps, event, schedule=None, failing=(), save_result=None, previews_result=None):
    """Which steps run, and does the run end red? `failing` names the steps
    whose command exits with an error. `save_result` is what
    scraper/git_save.py reports from the "Save data and pages" step (ok,
    not-pushed or clash); left out, it follows from whether that step fails.
    `previews_result` is what scraper/generate_previews.py reports (only
    "memory-unreadable", or nothing)."""
    github = {"event_name": event, "schedule": schedule}
    outcomes, results, ran, stopped = {}, {}, [], False
    for s in steps:
        expr = s.get("if")
        runs = not stopped and (expr is None or condition(expr, github, outcomes, results))
        if not runs:
            outcome = "skipped"
        else:
            ran.append(s["short"])
            outcome = "failure" if s["short"] in failing or s["short"] == "flag" else "success"
            if outcome == "failure" and not s.get("continue-on-error"):
                stopped = True                              # the job stops here and the run is red
            if s["short"] == "previews" and previews_result is not None:
                results["previews"] = previews_result
            if s["short"] == "save":
                results["save"] = save_result if save_result is not None else ("not-pushed" if outcome == "failure" else "ok")
        if s.get("id"):
            outcomes[s["id"]] = outcome
    return ran, stopped


EVERYTHING = [short for short, _ in ORDER if short != "flag"]


# ---------- the file itself ----------

def test_steps_are_the_ones_expected_in_this_order(steps):
    assert [s["short"] for s in steps] == [short for short, _ in ORDER]
    for s in steps:
        if s.get("id"):
            assert s["id"] == s["short"], "the test's short names are the workflow's step ids"


def test_what_starts_a_run_is_unchanged_except_for_tests(workflow):
    on = triggers(workflow)
    assert [c["cron"] for c in on["schedule"]] == [DAILY] + FIGHT_NIGHTS
    assert "workflow_dispatch" in on
    assert on["push"] == {"branches": ["main"],
                          "paths": ["site_config.json", "templates/**", "scraper/**", "supabase/**"]}
    assert workflow["concurrency"] == {"group": "scrape", "cancel-in-progress": False}
    assert workflow["permissions"] == {"contents": "write", "pages": "write"}


def test_nothing_else_can_start_a_run(workflow):
    """Exactly three things start this job: the timetable, the "Run
    workflow" button, and a push to main. In particular not a pull request:
    a run started by one (pull_request_target) would hand the repository's
    secrets and its write access to code nobody has reviewed yet."""
    on = triggers(workflow)
    assert set(on) == {"schedule", "workflow_dispatch", "push"}
    assert on["workflow_dispatch"] is None, "the button takes no inputs"
    assert set(on["push"]) == {"branches", "paths"}
    assert list(workflow["jobs"]) == ["scrape"], "one job; a second one would not be covered by these tests"


SECRETS = {"market": "ODDS_API_KEY", "sync": "SUPABASE_SECRET_KEY", "feed": "DISCORD_WEBHOOKS"}


def test_each_secret_is_handed_to_the_one_step_that_needs_it(workflow, steps):
    """A secret is only readable by the step that names it under `env`. The
    database key belongs to the sync step alone and the webhook addresses to
    the post step alone — not to the feed's test (which must never be able
    to post to a real server), not to a save step, not to the whole job."""
    assert "env" not in workflow and "env" not in workflow["jobs"]["scrape"] and "secrets" not in workflow["jobs"]["scrape"]
    for s in steps:
        want = {SECRETS[s["short"]]: "${{ secrets." + SECRETS[s["short"]] + " }}"} if s["short"] in SECRETS else None
        assert s.get("env") == want, s["short"]
        assert "secrets." not in s.get("run", "") and "secrets." not in str(s.get("with", "")), s["short"]
    # ...and nowhere else in the file, in any form.
    text = "\n".join(line.split("#")[0] for line in WORKFLOW.read_text(encoding="utf-8").splitlines())
    assert text.count("secrets.") == len(SECRETS) and "secrets[" not in text and "toJSON(secrets" not in text.replace(" ", "")
    assert "GITHUB_TOKEN" not in text and "github.token" not in text


def test_the_commands_that_guard_or_spend_are_exactly_these(steps):
    """The feed's own test is the gate in front of the Discord post: with
    "|| true" on the end, or any other softening, it could never stop a
    broken feed. The three commands that settle picks or post are pinned
    too, so nothing can be slipped in beside them."""
    by = {s["short"]: s for s in steps}
    assert by["feedtest"]["run"] == "python tests/discord_feed_test.py"
    assert by["sync"]["run"] == "python scraper/sync_db.py"
    assert by["feed"]["run"] == "python scraper/discord_feed.py"
    for short in ("feedtest", "sync", "feed", "save", "savefeed"):
        assert not re.search(r"\|\||&&|;|\bexit\b|\btrue\b", by[short]["run"]), short
        assert "shell" not in by[short] and "working-directory" not in by[short], short


def test_the_checkout_takes_the_newest_commit_of_the_branch(steps):
    """A run that waited in the queue must not start from the commit that was
    newest when it was queued: the run before it has pushed data since."""
    assert steps[0]["with"] == {"ref": "${{ github.ref }}"}


def test_conditions_that_were_there_before_mean_the_same(steps):
    by = {s["short"]: s for s in steps}
    assert by["one"]["if"] == by["ufc"]["if"] == by["feedtest"]["if"] == "github.event_name != 'push'"
    assert by["market"]["if"] == "github.event_name == 'workflow_dispatch' || github.event.schedule == '0 10 * * *'"
    for short in ("odds", "pages", "previews", "save", "awake", "sitetest"):
        assert "if" not in by[short]
    # The database sync runs on every kind of run, as before. Its one
    # condition is about the save step, not about what started the run.
    assert by["sync"]["if"] == "steps.save.outcome == 'success'"


# ---------- saving ----------

def saved_paths(step):
    words = step["run"].split()
    assert words[:2] == ["python", "scraper/git_save.py"]
    skip, paths, i = [], [], 2
    while i < len(words):
        if words[i] == "-m":
            i = next(j for j in range(i + 1, len(words)) if words[j].endswith('"')) + 1
        elif words[i] == "--except":
            skip.append(words[i + 1])
            i += 2
        else:
            paths.append(words[i])
            i += 1
    return paths, skip


def test_both_saves_go_through_the_retrying_script_and_nothing_pushes_by_hand(steps):
    for s in steps:
        run = s.get("run", "")
        assert not re.search(r"\bgit (push|commit|add|rebase|pull)\b", run), s["short"]
        assert "--force" not in run and "push -f" not in run
    by = {s["short"]: s for s in steps}
    assert "scraper/git_save.py" in by["save"]["run"] and "scraper/git_save.py" in by["savefeed"]["run"]
    assert 'Update fight card data $(date -u +%Y-%m-%d)' in by["save"]["run"]      # the commit message is unchanged
    # A save that hangs must not hold up the job, or the runs queued behind it.
    assert by["save"]["timeout-minutes"] <= 15 and by["savefeed"]["timeout-minutes"] <= 15


def test_a_save_that_hangs_gives_up_by_itself_before_github_stops_the_step(steps):
    """When GitHub can't be reached the save script tries four times and
    then prints "Not saved — could not push", the message SETUP.md tells the
    owner to look for. If the step's time limit were shorter than the
    script's own worst case, GitHub would cut the step off mid-try and that
    message would never appear."""
    import git_save
    waits = sum(git_save.WAITS[min(n, len(git_save.WAITS) - 1)] for n in range(git_save.ATTEMPTS - 1))
    worst_case = git_save.ATTEMPTS * 2 * git_save.NET_TIMEOUT + waits        # each try: one fetch, one push
    by = {s["short"]: s for s in steps}
    for short in ("save", "savefeed"):
        limit = by[short]["timeout-minutes"] * 60
        assert worst_case + 60 <= limit, f"{short}: the script may need {worst_case} s, the step is stopped after {limit} s"


def test_the_two_saves_never_save_each_others_files(steps):
    """If the data save carried the Discord memory along, a failed data save
    would lose the memory too, and the next run would post everything again."""
    by = {s["short"]: s for s in steps}
    data_paths, data_skip = saved_paths(by["save"])
    feed_paths, feed_skip = saved_paths(by["savefeed"])
    assert feed_paths == ["data/discord_feed_state.json"] and feed_skip == []
    assert data_skip == ["data/discord_feed_state.json"]
    assert data_paths == ["data", "previews", "sitemap.xml", "index.html", "about.html", "contact.html",
                          "privacy.html", "404.html", "manifest.webmanifest", "CNAME", "robots.txt"]
    # Everything the page builder writes is on the list.
    built = sorted(p.name for p in (ROOT / "templates").glob("*.html"))
    assert set(built) | {"manifest.webmanifest", "CNAME", "robots.txt"} <= set(data_paths)


def test_the_jobs_own_pushes_cannot_start_it_again(workflow, steps):
    """Two locks: GitHub doesn't start workflows for pushes made with the
    job's own token, and — checked here — nothing the job saves is on the
    list of paths that start a run."""
    patterns = triggers(workflow)["push"]["paths"]
    by = {s["short"]: s for s in steps}
    saved = saved_paths(by["save"])[0] + saved_paths(by["savefeed"])[0]
    examples = []
    for p in saved:
        examples += [p, p + "/events.json", p + "/fights/a-vs-b.html"] if "." not in p or p == "CNAME" else [p]
    for path in examples:
        for pattern in patterns:
            assert not fnmatch.fnmatch(path, pattern.replace("**", "*")), f"saving {path} would start the job again"
    assert not any(p.startswith("tests") for p in patterns), "a tests-only change must not sync the database"


def test_every_step_that_may_fail_quietly_is_reported_at_the_end(steps):
    """continue-on-error lets the job go on after a failure; the last step
    must then turn the run red. Only two steps are allowed to fail without
    that: the market lines and the keep-awake ping, which save nothing."""
    flag = steps[-1]
    assert flag["short"] == "flag" and "exit 1" in flag["run"] and not flag.get("continue-on-error")
    quiet = {"market", "awake"}
    for s in steps[:-1]:
        if s.get("continue-on-error"):
            if s["short"] in quiet:
                assert "id" not in s
                continue
            assert f"steps.{s['id']}.outcome == 'failure'" in flag["if"], s["short"]
            assert f"steps.{s['id']}.outcome" in flag["run"], s["short"]
    assert {s["short"] for s in steps if s.get("continue-on-error")} == \
        {"one", "ufc", "market", "save", "sync", "feedtest", "feed", "savefeed", "awake", "sitetest"}


# ---------- walking through each kind of run ----------

def test_the_daily_run(steps):
    ran, red = walk(steps, "schedule", DAILY)
    assert ran == EVERYTHING and not red


@pytest.mark.parametrize("cron", FIGHT_NIGHTS)
def test_a_fight_night_run_is_the_daily_run_without_the_market_lines(steps, cron):
    ran, red = walk(steps, "schedule", cron)
    assert ran == [s for s in EVERYTHING if s != "market"] and not red


def test_a_manual_run(steps):
    ran, red = walk(steps, "workflow_dispatch")
    assert ran == EVERYTHING and not red


def test_a_push_to_main_rebuilds_and_syncs_but_never_scrapes_or_posts(steps):
    ran, red = walk(steps, "push")
    assert ran == ["checkout", "python", "install", "odds", "pages", "previews", "save", "sync", "awake", "sitetest"]
    assert not red


def test_discord_comes_after_the_save_and_the_settlement(steps):
    order = [s["short"] for s in steps]
    assert order.index("save") < order.index("sync") < order.index("feedtest") < order.index("feed") < order.index("savefeed")
    assert order.index("previews") < order.index("save"), "the save must include the pages and previews"


def test_a_save_that_could_not_push_holds_the_settlement_back_but_stops_nothing_else(steps):
    """The next run starts from main's older data file, so nothing is paid
    out or refunded on this run's data (test_lost_save.py shows what went
    wrong when it was). The job itself carries on and ends red."""
    ran, red = walk(steps, "schedule", DAILY, failing={"save"}, save_result="not-pushed")
    assert "sync" not in ran and red
    assert "feed" not in ran and "savefeed" not in ran, "no results post while the site doesn't show the results"
    assert ran[-1] == "flag" and {"awake", "sitetest"} <= set(ran)


EVENTS = [("schedule", DAILY), ("schedule", FIGHT_NIGHTS[0]), ("workflow_dispatch", None), ("push", None)]


@pytest.mark.parametrize("event,cron", EVENTS)
def test_two_versions_of_a_data_file_means_no_settlement_in_this_run(steps, event, cron):
    """The save found that main has its own, different version of a file
    this run wrote (git_save.py exit code 2, result "clash"). This run's
    data will never be on the site, and a payout or refund made from it
    can't be taken back: no sync, no settlement, no Discord post. The run
    is red, and everything that touches nothing still runs."""
    ran, red = walk(steps, event, cron, failing={"save"}, save_result="clash")
    assert red and ran[-1] == "flag"
    assert not {"sync", "feed", "savefeed"} & set(ran)
    assert {"awake", "sitetest"} <= set(ran)


@pytest.mark.parametrize("event,cron", EVENTS)
@pytest.mark.parametrize("result,fails", [("ok", False), ("not-pushed", True), ("clash", True), ("", True), ("", False)],
                         ids=["saved", "could not push", "clash", "stopped before it could say (timed out)",
                              "saved but could not say so"])
def test_only_a_save_that_worked_lets_the_settlement_run(steps, event, cron, result, fails):
    """Whether the save worked is read from the step's exit code (its
    outcome), not from what it said: a save that worked but could not hand
    its word to the workflow still settles, one that timed out does not."""
    ran, _ = walk(steps, event, cron, failing={"save"} if fails else (), save_result=result)
    assert ("sync" in ran) == (not fails)


def test_the_run_says_in_plain_words_that_picks_were_not_settled(steps):
    """A skipped step prints nothing, so the last step has to say it."""
    flag = steps[-1]["run"]
    clash_part = flag[:flag.index('echo "::error::Failure')]
    assert '"${{ steps.save.outputs.result }}" = "clash"' in clash_part
    assert "::warning title=Picks not settled in this run::" in clash_part
    assert "next run" in clash_part and "exit" not in clash_part
    # and the same note, in other words, after a save that could not push
    after = clash_part[clash_part.index('elif [ "${{ steps.save.outcome }}" = "failure" ]'):]
    assert "::warning title=Picks not settled in this run::" in after and "could not be saved" in after


def test_the_run_says_that_discord_posts_repeat_when_their_memory_was_not_saved(steps):
    """The posts went out but the feed's note of them did not reach the
    repository: the next run posts them again. The owner should hear that
    from the run itself, not find out in the channel."""
    flag = steps[-1]["run"]
    before_the_error = flag[:flag.index('echo "::error::Failure')]
    assert '"${{ steps.savefeed.outcome }}" = "failure"' in before_the_error
    assert "::warning title=Discord posts may repeat once::" in before_the_error
    assert "once more" in before_the_error and "exit" not in before_the_error
    assert flag.rstrip().endswith("exit 1"), "the run still ends red"
    setup = " ".join((ROOT / "SETUP.md").read_text(encoding="utf-8").split())      # a name may run over two lines
    assert "Discord posts may repeat once" in setup and "Picks not settled in this run" in setup, \
        "SETUP.md explains both yellow notes by the names the run prints"


def test_the_save_script_and_the_workflow_use_the_same_word_for_a_clash(steps):
    import git_save
    by = {s["short"]: s for s in steps}
    assert git_save.RESULT_WORD[git_save.CLASH] == "clash"
    assert f'= "{git_save.RESULT_WORD[git_save.CLASH]}"' in by["flag"]["run"]
    # the sync is held back by the save's exit code: 0 only when it saved
    assert git_save.OK == 0 and git_save.NOT_PUSHED != 0 and git_save.CLASH != 0
    assert "clash" not in git_save.RESULT_WORD[git_save.OK] + git_save.RESULT_WORD[git_save.NOT_PUSHED]
    # Only the data save decides this; the Discord memory save comes after the sync.
    assert "steps.savefeed.outputs" not in WORKFLOW.read_text(encoding="utf-8")


def test_no_discord_post_when_picks_were_not_settled(steps):
    ran, red = walk(steps, "schedule", DAILY, failing={"sync"})
    assert "feed" not in ran and "savefeed" not in ran and red


def test_no_discord_post_when_the_feeds_own_test_fails(steps):
    ran, red = walk(steps, "schedule", DAILY, failing={"feedtest"})
    assert "feed" not in ran and "savefeed" not in ran and red


def test_the_discord_memory_is_saved_even_when_the_post_step_reports_a_problem(steps):
    """Exit code 1 from the feed (one webhook down for the third time, say)
    still leaves posts made to the other webhooks to remember."""
    ran, red = walk(steps, "schedule", DAILY, failing={"feed"})
    assert "savefeed" in ran and red


@pytest.mark.parametrize("step", ["one", "ufc", "savefeed", "sitetest"])
def test_these_failures_stop_nothing_but_turn_the_run_red(steps, step):
    ran, red = walk(steps, "schedule", DAILY, failing={step})
    assert ran == EVERYTHING + ["flag"] and red


def test_a_damaged_preview_memory_stops_nothing_but_turns_the_run_red(steps):
    """The previews step still works with data/preview_pages.json damaged
    (it writes no preview page), so the data is saved, picks are settled and
    Discord posts as usual; the last step turns the run red so that GitHub
    emails the owner, who then restores the file."""
    import generate_previews
    assert generate_previews.MEMORY_DAMAGED == "memory-unreadable"
    ran, red = walk(steps, "schedule", DAILY, previews_result=generate_previews.MEMORY_DAMAGED)
    assert ran == EVERYTHING + ["flag"] and red
    by = {s["short"]: s for s in steps}
    assert by["previews"]["id"] == "previews" and not by["previews"].get("continue-on-error")
    assert "Preview page memory damaged" in by["flag"]["run"] and "SETUP.md" in by["flag"]["run"]
    ran, red = walk(steps, "push", previews_result=generate_previews.MEMORY_DAMAGED)
    assert "save" in ran and "sync" in ran and red


@pytest.mark.parametrize("step", ["market", "awake"])
def test_these_failures_are_allowed_to_stay_green(steps, step):
    ran, red = walk(steps, "schedule", DAILY, failing={step})
    assert ran == EVERYTHING and not red


@pytest.mark.parametrize("step", ["odds", "pages", "previews"])
def test_a_broken_build_stops_before_anything_is_saved_or_settled(steps, step):
    """These have no continue-on-error: half-built pages are never pushed."""
    ran, red = walk(steps, "schedule", DAILY, failing={step})
    assert red and ran[-1] == step
    assert not {"save", "sync", "feed"} & set(ran)


def test_no_combination_of_failures_ends_green(steps):
    """Any failing step other than the two allowed ones makes the run red,
    whatever else fails with it."""
    loud = [s["short"] for s in steps if s["short"] not in ("market", "awake", "flag", "checkout", "python", "install")]
    for first in loud:
        for second in loud:
            for event, cron in (("schedule", DAILY), ("schedule", FIGHT_NIGHTS[0]), ("workflow_dispatch", None), ("push", None)):
                ran, red = walk(steps, event, cron, failing={first, second})
                if first in ran or second in ran:
                    assert red, (event, first, second)


def test_the_header_says_when_the_sync_and_discord_are_skipped(steps):
    """The comment at the top of the workflow is what the owner reads; it
    must say what the conditions below actually do."""
    text = WORKFLOW.read_text(encoding="utf-8")
    header = " ".join(line.lstrip("# ").strip() for line in text[:text.index("\non:")].splitlines())
    by = {s["short"]: s for s in steps}
    assert "3 runs only when save 2 worked" in header
    assert by["sync"]["if"] == "steps.save.outcome == 'success'"
    assert "4 runs only when save 2 worked AND step 3 worked" in header
    assert "steps.save.outcome == 'success'" in by["feed"]["if"] and "steps.sync.outcome == 'success'" in by["feed"]["if"]
    assert "5 runs whenever step 4 ran" in header
    assert by["savefeed"]["if"] == "steps.feed.outcome == 'success' || steps.feed.outcome == 'failure'"
