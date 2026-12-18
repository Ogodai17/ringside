"""
scraper/discord_feed.py: what is posted to which Discord webhook, and what
the feed remembers about it.

Nothing here touches Discord or the database. Each test gets:
  * its own data folder and memory file in a temp folder,
  * a stand-in for Discord (`discord`) that records what each webhook was
    sent and answers the way the test tells it to (fine, HTTP 500, "slow
    down", an exception…),
  * a clock the test sets, and no real waiting.

The webhook addresses below are made up; the tokens are not real.
"""
import email.message
import http.client
import io
import json
import re
import shutil
import ssl
import urllib.error
from datetime import date, timedelta
from pathlib import Path

import pytest

import discord_feed as feed

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "tests" / "_fixtures" / "discord_2026-12-14"

TOKEN_A = "tokenA-" + "a1B2c3D4" * 8
TOKEN_B = "tokenB-" + "z9Y8x7W6" * 8
TOKEN_C = "tokenC-" + "m5N6p7Q8" * 8
HOOK_A = f"https://discord.com/api/webhooks/111111111111111111/{TOKEN_A}"
HOOK_B = f"https://discord.com/api/webhooks/222222222222222222/{TOKEN_B}"
HOOK_C = f"https://discord.com/api/webhooks/333333333333333333/{TOKEN_C}"
SECRETS = [TOKEN_A, TOKEN_B, TOKEN_C, "111111111111111111", "222222222222222222", "333333333333333333"]

WIN = {"winner": "a", "method": "KO", "round": 1, "finish": True}


def bout(a, b, result=None):
    return {"fighter_a": {"name": a}, "fighter_b": {"name": b}, "odds": [1.8, 2.0], "result": result}


def upcoming(name, day, url, sub=""):
    return {"name": name, "subtitle": sub, "date": day, "venue": "Lumpinee Stadium, Bangkok", "url": url,
            "status": "upcoming", "fights": [bout("Red " + name[-3:], "Blue " + name[-3:]), bout("Ann", "Bea")]}


def finished(name, day, url, sub=""):
    ev = upcoming(name, day, url, sub)
    ev["status"] = "completed"
    for f in ev["fights"]:
        f["result"] = dict(WIN)
    return ev


FF183 = "https://www.onefc.com/events/one-friday-fights-183/"
FF182 = "https://www.onefc.com/events/one-friday-fights-182/"
FN50 = "https://www.onefc.com/events/onefightnight50/"
ESPN_A = "https://www.espn.com/mma/fightcenter/_/id/600061401/league/ufc"
ESPN_B = "https://www.espn.com/mma/fightcenter/_/id/600099999/league/ufc"


class Reply:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(url, status, body=b'{"message": "boom"}', headers=None):
    msg = email.message.Message()
    for k, v in (headers or {}).items():
        msg[k] = str(v)
    return urllib.error.HTTPError(url, status, "error", msg, io.BytesIO(body))


def slow_down(seconds=None, header=None):
    """What Discord answers when posts come too fast."""
    body = json.dumps({"message": "You are being rate limited.", "retry_after": seconds, "global": False}).encode() \
        if seconds is not None else b"{}"
    return (429, body, {"Retry-After": header} if header is not None else {})


class FakeDiscord:
    """Stands in for urllib.request.urlopen inside the feed."""

    def __init__(self):
        self.answers = {}      # webhook url -> list of answers; the last one repeats
        self.got = []          # (url, payload) Discord accepted
        self.tried = []        # every url a post was attempted on

    def answer(self, url, *answers):
        self.answers[url] = list(answers)

    def urlopen(self, req, timeout=None):
        url = req.full_url
        assert timeout, "a request without a timeout can hang the whole job"
        self.tried.append(url)
        queue = self.answers.get(url) or [204]
        a = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(a, BaseException):
            raise a
        status, body, headers = a if isinstance(a, tuple) else (a, b'{"message": "boom"}', {})
        if status >= 300:
            raise http_error(url, status, body, headers)
        self.got.append((url, json.loads(req.data)))
        return Reply(status)

    def posts_to(self, url):
        return [p for u, p in self.got if u == url]


def events_in(payload):
    """Event titles in a post, in order."""
    out = []
    for line in payload["embeds"][0]["description"].splitlines():
        m = re.fullmatch(r"\*\*([^*]+)\*\*(?: — results)?", line)
        if m:
            out.append(m.group(1))
    return out


def summary(discord, url):
    """[("cards", [titles]), ("results", [titles])] sent to one webhook."""
    kinds = {"This week's fight cards": "cards", "Results are in": "results"}
    return [(kinds[p["embeds"][0]["title"]], events_in(p)) for p in discord.posts_to(url)]


class Run:
    def __init__(self, tmp, monkeypatch, capsys, discord):
        self.tmp, self.mp, self.capsys, self.discord = tmp, monkeypatch, capsys, discord
        self.state_path = tmp / "state" / "discord_feed_state.json"
        self.clock = ["2026-12-13T08:00:00+00:00"]
        self.waits = []
        self.verdict_calls = []
        (tmp / "data").mkdir()
        self.data()

    def data(self, one=(), ufc=()):
        (self.tmp / "data" / "events.json").write_text(json.dumps({"source": "onefc.com", "events": list(one)}))
        (self.tmp / "data" / "ufc_events.json").write_text(json.dumps({"promotion": "UFC", "events": list(ufc)}))

    def copy_data(self, folder):
        for name in ("events.json", "ufc_events.json"):
            shutil.copy(folder / name, self.tmp / "data" / name)

    def state_file(self, text):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(text, encoding="utf-8")

    def state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def __call__(self, today, hooks=(HOOK_A,), now=None, extra=()):
        """One run of the feed. Returns (exit code, what it printed)."""
        if now:
            self.clock[0] = now
        self.mp.setenv("DISCORD_WEBHOOKS", "\n".join(hooks))
        self.capsys.readouterr()
        code = feed.main(["--today", today, "--state", str(self.state_path), *extra])
        return code, self.capsys.readouterr().out


@pytest.fixture
def discord(monkeypatch):
    d = FakeDiscord()
    monkeypatch.setattr(feed.urllib.request, "urlopen", d.urlopen)
    return d


@pytest.fixture
def run(tmp_path, monkeypatch, capsys, discord):
    r = Run(tmp_path, monkeypatch, capsys, discord)
    monkeypatch.setattr(feed, "ROOT", tmp_path)
    monkeypatch.setattr(feed, "STATE_PATH", r.state_path)
    real = feed.datetime

    class Clock(real):
        @classmethod
        def now(cls, tz=None):
            return real.fromisoformat(r.clock[0]).astimezone(tz)

    monkeypatch.setattr(feed, "datetime", Clock)
    monkeypatch.setattr(feed.time, "sleep", r.waits.append)

    def no_database(events, cfg):
        r.verdict_calls.append([feed.event_title(e) for e in events])
        return {}

    monkeypatch.setattr(feed, "fetch_verdicts", no_database)
    return r


def fp(url):
    return feed.webhook_fingerprint(url)


# A small week used by most tests: one card coming up, one card just finished.
def week(run, card_name="ONE Friday Fights 183", done_name="ONE Friday Fights 182"):
    run.data(one=[upcoming(card_name, "2026-12-18", FF183), finished(done_name, "2026-12-11", FF182)])


# ====================================================================
# 1. Memory per webhook
# ====================================================================

def test_first_run_posts_cards_and_results_to_every_webhook(run, discord):
    week(run)
    code, _ = run("2026-12-12", [HOOK_A, HOOK_B])
    assert code == 0
    want = [("cards", ["ONE Friday Fights 183"]), ("results", ["ONE Friday Fights 182"])]
    assert summary(discord, HOOK_A) == want and summary(discord, HOOK_B) == want
    sent = run.state()["sent"]
    assert set(sent) == {"card:one:one-friday-fights-183", "results:one:one-friday-fights-182"}
    for rec in sent.values():
        assert set(rec["to"]) == {fp(HOOK_A), fp(HOOK_B)}


def test_a_second_run_posts_nothing(run, discord):
    week(run)
    run("2026-12-12", [HOOK_A, HOOK_B])
    before, text = len(discord.tried), run.state_path.read_text()
    code, said = run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T18:00:00+00:00")
    assert code == 0 and len(discord.tried) == before and "nothing new to post" in said
    assert run.state_path.read_text() == text


def test_only_the_webhook_that_failed_gets_the_post_again(run, discord):
    """The old feed marked a post as done as soon as ONE webhook took it; the
    one that failed never got it."""
    week(run)
    discord.answer(HOOK_B, 500, 204)                     # B fails its first post, then works
    code, said = run("2026-12-12", [HOOK_A, HOOK_B])
    assert code == 0, "one webhook missing a post is retried, not a red run"
    assert "::warning title=Discord webhook failed::Entry 2" in said
    assert summary(discord, HOOK_A) == [("cards", ["ONE Friday Fights 183"]), ("results", ["ONE Friday Fights 182"])]
    assert summary(discord, HOOK_B) == [("results", ["ONE Friday Fights 182"])]
    rec = run.state()["sent"]["card:one:one-friday-fights-183"]
    assert set(rec["to"]) == {fp(HOOK_A)}

    tried_before = list(discord.tried)
    code, _ = run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T18:00:00+00:00")
    assert code == 0
    assert discord.tried[len(tried_before):] == [HOOK_B], "A already has everything and must get nothing"
    assert summary(discord, HOOK_B) == [("results", ["ONE Friday Fights 182"]), ("cards", ["ONE Friday Fights 183"])]
    assert set(run.state()["sent"]["card:one:one-friday-fights-183"]["to"]) == {fp(HOOK_A), fp(HOOK_B)}
    assert run.state()["webhooks"][fp(HOOK_B)]["failed_runs"] == 0

    code, _ = run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-13T08:00:00+00:00")
    assert len(discord.tried) == len(tried_before) + 1                 # and then silence


def test_a_webhook_that_missed_one_event_gets_just_that_event(run, discord):
    """Two cards are due. A has the first already; B has neither. Each gets
    one message with exactly what it lacks."""
    first = upcoming("ONE Friday Fights 183", "2026-12-18", FF183)
    run.data(one=[first])
    discord.answer(HOOK_B, 500)
    run("2026-12-12", [HOOK_A, HOOK_B])
    run.data(one=[first, upcoming("ONE Fight Night 50", "2026-12-19", FN50)])
    discord.answer(HOOK_B, 204)
    discord.got.clear()
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T09:00:00+00:00")
    assert summary(discord, HOOK_A) == [("cards", ["ONE Fight Night 50"])]
    assert summary(discord, HOOK_B) == [("cards", ["ONE Friday Fights 183", "ONE Fight Night 50"])]


def test_when_no_webhook_takes_a_post_the_run_is_red_and_nothing_is_marked(run, discord):
    week(run)
    discord.answer(HOOK_A, 500)
    discord.answer(HOOK_B, 503)
    code, said = run("2026-12-12", [HOOK_A, HOOK_B])
    assert code == 1
    assert "::error title=Discord post reached nobody::" in said
    assert "ONE Friday Fights 183" in said and "ONE Friday Fights 182" in said
    assert run.state()["sent"] == {}

    discord.answer(HOOK_A, 204)
    discord.answer(HOOK_B, 204)
    code, _ = run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T18:00:00+00:00")
    assert code == 0
    assert summary(discord, HOOK_A) == summary(discord, HOOK_B) == \
        [("cards", ["ONE Friday Fights 183"]), ("results", ["ONE Friday Fights 182"])]


def test_one_webhook_failing_three_runs_in_a_row_turns_the_run_red(run, discord):
    """A blip is retried quietly. A webhook that never works again (deleted
    on the Discord side) needs the owner: third failed run in a row is red."""
    week(run)
    discord.answer(HOOK_B, (404, b'{"message": "Unknown Webhook", "code": 10015}', {}))
    codes = []
    for n, hour in enumerate(("08", "12", "16", "20"), 1):
        code, said = run("2026-12-12", [HOOK_A, HOOK_B], now=f"2026-12-12T{hour}:00:00+00:00")
        codes.append(code)
        assert run.state()["webhooks"][fp(HOOK_B)]["failed_runs"] == n
        assert ("::error title=Discord webhook keeps failing::Entry 2" in said) == (n >= 3)
        if n >= 3:
            assert "Unknown Webhook" in said and fp(HOOK_B) in said
    assert codes == [0, 0, 1, 1]
    assert len(discord.posts_to(HOOK_A)) == 2, "the healthy webhook got its two posts once, in the first run"

    # The owner pastes a working webhook in its place: green again, and it gets the cards.
    code, _ = run("2026-12-12", [HOOK_A, HOOK_C], now="2026-12-12T22:00:00+00:00")
    assert code == 0 and fp(HOOK_B) not in run.state()["webhooks"]


def test_a_success_resets_the_count(run, discord):
    week(run)
    discord.answer(HOOK_B, 500, 500, 500, 500, 204)        # two failed runs (2 posts each), then fine
    for hour in ("08", "12"):
        assert run("2026-12-12", [HOOK_A, HOOK_B], now=f"2026-12-12T{hour}:00:00+00:00")[0] == 0
    assert run.state()["webhooks"][fp(HOOK_B)]["failed_runs"] == 2
    assert run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T16:00:00+00:00")[0] == 0
    assert run.state()["webhooks"][fp(HOOK_B)]["failed_runs"] == 0


def test_removing_a_webhook_blocks_nothing(run, discord):
    week(run)
    discord.answer(HOOK_B, 500)
    run("2026-12-12", [HOOK_A, HOOK_B])
    assert fp(HOOK_B) in run.state()["webhooks"]
    tried = len(discord.tried)
    code, said = run("2026-12-12", [HOOK_A], now="2026-12-12T18:00:00+00:00")
    assert code == 0 and len(discord.tried) == tried and "::" not in said
    assert set(run.state()["webhooks"]) == {fp(HOOK_A)}


def test_a_webhook_added_later_gets_this_weeks_cards_but_no_old_results(run, discord):
    week(run)
    run("2026-12-12", [HOOK_A], now="2026-12-12T08:00:00+00:00")
    code, said = run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T08:00:00+00:00")
    assert code == 0 and "is new here" in said
    assert summary(discord, HOOK_B) == [("cards", ["ONE Friday Fights 183"])], "one message, and not the old results"
    assert len(discord.posts_to(HOOK_A)) == 2, "nothing twice for the webhook that was already there"

    # From here on it is a webhook like any other.
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183), finished("ONE Friday Fights 182", "2026-12-11", FF182)],
             ufc=[finished("UFC 335", "2026-12-12", ESPN_A, sub="Oliveira vs. Lopes")])
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T20:00:00+00:00")
    assert summary(discord, HOOK_B)[-1] == ("results", ["UFC 335: Oliveira vs. Lopes"])
    assert summary(discord, HOOK_A)[-1] == ("results", ["UFC 335: Oliveira vs. Lopes"])


def test_a_new_webhook_is_never_sent_cards_that_already_started(run, discord):
    """"Not the whole backlog": last week's card is in the memory, not in the post."""
    run.data(one=[upcoming("ONE Friday Fights 182", "2026-12-11", FF182)])
    run("2026-12-05", [HOOK_A], now="2026-12-05T08:00:00+00:00")
    run.data(one=[finished("ONE Friday Fights 182", "2026-12-11", FF182), upcoming("ONE Friday Fights 183", "2026-12-18", FF183)])
    run("2026-12-12", [HOOK_A], now="2026-12-12T08:00:00+00:00")
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T08:00:00+00:00")
    assert summary(discord, HOOK_B) == [("cards", ["ONE Friday Fights 183"])]


def test_a_webhook_that_was_there_and_failed_does_get_the_results_later(run, discord):
    """The opposite of "added later": B was configured when the results
    first went out, it just failed. It is owed them."""
    week(run)
    discord.answer(HOOK_B, 500, 500, 204)
    run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T08:00:00+00:00")
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T08:00:00+00:00")
    assert ("results", ["ONE Friday Fights 182"]) in summary(discord, HOOK_B)


def test_the_same_webhook_written_twice_is_posted_to_once(run, discord):
    week(run)
    same_as_a = HOOK_A.replace("discord.com", "discordapp.com") + "/"
    code, said = run("2026-12-12", [HOOK_A, same_as_a, HOOK_A])
    assert code == 0 and "same webhook as an earlier entry" in said
    assert len(discord.got) == 2                              # cards + results, once
    assert list(run.state()["webhooks"]) == [fp(HOOK_A)]


@pytest.mark.parametrize("address", [
    f"http://discord.com/api/webhooks/444444444444444444/{TOKEN_C}",        # a real address typed without the "s"
    f"http://example.com/hook/{TOKEN_C}",
    f"HTTP://discord.com/api/webhooks/444444444444444444/{TOKEN_C}",
    f"ftp://discord.com/api/webhooks/444444444444444444/{TOKEN_C}",
    f"discord.com/api/webhooks/444444444444444444/{TOKEN_C}",
    f"http://127.0.0.1.example.com/hook/{TOKEN_C}",                        # only looks like this computer
    f"http://localhost.example.com/hook/{TOKEN_C}",
    f"http://127.0.0.10:8123/hook/{TOKEN_C}",
], ids=["http discord", "http elsewhere", "HTTP in capitals", "ftp", "no scheme",
        "127.0.0.1 as the start of another name", "localhost as the start of another name", "another number"])
def test_a_webhook_that_is_not_https_is_ignored_not_posted_to(run, discord, address):
    """Over plain http the address — which works like a password — and the
    post would cross the internet readable by anyone on the way. Such an
    entry is skipped with a warning that does not repeat it."""
    week(run)
    code, said = run("2026-12-12", [address, HOOK_A])
    assert code == 0
    assert discord.tried == [HOOK_A, HOOK_A], "only the https webhook was posted to (cards, results)"
    assert "::warning title=Discord webhook ignored::Entry 1 of the DISCORD_WEBHOOKS secret" in said
    assert TOKEN_C not in said and "444444444444444444" not in said
    assert list(run.state()["webhooks"]) == [fp(HOOK_A)]


@pytest.mark.parametrize("address", ["http://127.0.0.1:8123/hookA", "http://localhost:8123/hookA"])
def test_plain_http_is_accepted_for_this_computer_only(run, discord, address):
    """tests/discord_feed_test.py, the gate in the workflow, posts to a
    little web server it starts on the same machine."""
    week(run)
    code, said = run("2026-12-12", [address])
    assert code == 0 and "::warning" not in said and discord.tried == [address, address]


def test_no_webhooks_configured_skips_and_leaves_the_memory_alone(run, discord):
    week(run)
    code, said = run("2026-12-12", [])
    assert code == 0 and "skipping" in said
    assert not run.state_path.exists() and discord.tried == []


def test_dry_run_sends_nothing_and_saves_nothing(run, discord):
    week(run)
    code, said = run("2026-12-12", [HOOK_A, HOOK_B], extra=["--dry-run"])
    assert code == 0 and "This week's fight cards" in said and "Results are in" in said
    assert "→ webhook 1, 2" in said
    assert discord.tried == [] and not run.state_path.exists()
    for secret in SECRETS:
        assert secret not in said
    code, said = run("2026-12-12", [], extra=["--dry-run"])
    assert code == 0 and "This week's fight cards" in said and discord.tried == []


def test_results_ask_the_scorecard_database_once_per_run(run, discord):
    """Two webhooks needing different results must not double the database calls."""
    run.data(one=[finished("ONE Friday Fights 182", "2026-12-11", FF182)])
    discord.answer(HOOK_B, 500, 204)
    run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T08:00:00+00:00")
    run.verdict_calls.clear()
    run.data(one=[finished("ONE Friday Fights 182", "2026-12-11", FF182)],
             ufc=[finished("UFC 335", "2026-12-12", ESPN_A)])
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T08:00:00+00:00")
    assert len(run.verdict_calls) == 1 and sorted(run.verdict_calls[0]) == ["ONE Friday Fights 182", "UFC 335"]



def test_a_result_corrected_after_it_was_posted_is_not_posted_again(run, discord):
    """Decided: no correction post. The scraper's run log has a notice naming
    the bout and both results (fight_identity.say_what_changed); the feed's
    memory has the card's results as sent, and a changed winner on one bout
    doesn't change that."""
    ev = finished("ONE Friday Fights 182", "2026-12-11", FF182)
    run.data(one=[ev])
    run("2026-12-12", now="2026-12-12T08:00:00+00:00")
    assert summary(discord, HOOK_A) == [("results", ["ONE Friday Fights 182"])]
    ev["fights"][0]["result"] = {**ev["fights"][0]["result"], "winner": "b" if ev["fights"][0]["result"]["winner"] == "a" else "a"}
    run.data(one=[ev])
    run("2026-12-13", now="2026-12-13T08:00:00+00:00")
    assert summary(discord, HOOK_A) == [("results", ["ONE Friday Fights 182"])]

# ====================================================================
# 2. Nothing secret in the public memory file or in the log
# ====================================================================

def test_the_memory_file_and_the_log_never_contain_a_webhook_address(run, discord):
    week(run)
    path = f"/api/webhooks/333333333333333333/{TOKEN_C}"
    discord.answer(HOOK_B, 500)
    discord.answer(HOOK_C, http.client.InvalidURL(f"URL can't contain control characters. {path!r} (found at least ' ')"))
    code, said = run("2026-12-12", [HOOK_A, HOOK_B, HOOK_C, "not-a-url/" + TOKEN_C])
    assert code == 0
    text = run.state_path.read_text()
    for secret in SECRETS + ["discord.com", "https://"]:
        assert secret not in text, f"{secret!r} is in the public memory file"
    for secret in SECRETS:
        assert secret not in said, f"{secret!r} was printed to the log"
    assert "InvalidURL" in said and fp(HOOK_C) in said
    assert "Entry 4 of the DISCORD_WEBHOOKS secret does not start with https://" in said


def test_fingerprint_is_short_stable_and_tells_webhooks_apart():
    a = fp(HOOK_A)
    assert re.fullmatch(r"[0-9a-f]{12}", a)
    assert a == fp(HOOK_A) == fp("  " + HOOK_A + "\n") == fp(HOOK_A + "/") == fp(HOOK_A + "?wait=true")
    assert a == fp(HOOK_A.replace("discord.com", "discordapp.com")) == fp(HOOK_A.replace("discord.com", "ptb.discord.com"))
    assert a == fp(HOOK_A.replace("/api/", "/api/v10/"))
    assert len({a, fp(HOOK_B), fp(HOOK_C), fp(HOOK_A[:-1] + "X"), fp(HOOK_A + "?thread_id=123")}) == 5
    # Same number, different token: still a different fingerprint, so the
    # public file can't even confirm a guessed webhook number.
    assert fp(HOOK_A) != fp(HOOK_A.replace(TOKEN_A, TOKEN_B))
    assert a not in HOOK_A and TOKEN_A[:12] not in a
    # Not a Discord address (the local test server): the whole address counts.
    assert fp("http://127.0.0.1:8000/hookA") != fp("http://127.0.0.1:8000/hookB")


@pytest.mark.parametrize("url", [
    HOOK_A,
    f"https://x.io/h/{TOKEN_A[:20]}",                       # shorter than the old 40-character cut-off
    f"https://user:{TOKEN_A}@example.com/hook",
    f"https://example.com?token={TOKEN_A}",
    TOKEN_A,
])
def test_redact_shows_the_host_and_the_fingerprint_only(url):
    shown = feed.redact(url)
    assert TOKEN_A not in shown and TOKEN_A[:20] not in shown and "111111111111111111" not in shown
    assert fp(url) in shown


def test_scrub_removes_every_piece_of_the_address():
    text = f"bad url {HOOK_A} path '/api/webhooks/111111111111111111/{TOKEN_A}' token {TOKEN_A} id 111111111111111111"
    cleaned = feed.scrub(text, HOOK_A)
    assert TOKEN_A not in cleaned and "111111111111111111" not in cleaned and "bad url" in cleaned
    assert feed.scrub(b'{"message": "Unknown Webhook"}', HOOK_A) == '{"message": "Unknown Webhook"}'


# ====================================================================
# 3. One bad webhook never stops the run
# ====================================================================

ODD_FAILURES = [
    http.client.InvalidURL("URL can't contain control characters"),
    ValueError("unknown url type"),
    UnicodeEncodeError("ascii", "x", 0, 1, "ordinal not in range"),
    urllib.error.URLError("Name or service not known"),
    TimeoutError("timed out"),
    ConnectionResetError("reset by peer"),
    ssl.SSLError("certificate verify failed"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
    RuntimeError("something nobody thought of"),
    KeyError("x"),
]


@pytest.mark.parametrize("failure", ODD_FAILURES, ids=lambda e: type(e).__name__)
def test_any_exception_from_one_webhook_is_only_that_webhooks_failure(run, discord, failure):
    """Before: a malformed webhook address raised straight out of post(), the
    run crashed before the memory was saved, and the next run posted
    everything again to the webhooks that had worked."""
    week(run)
    discord.answer(HOOK_A, failure)                         # the FIRST webhook is the broken one
    code, said = run("2026-12-12", [HOOK_A, HOOK_B])
    assert code == 0
    assert type(failure).__name__ in said
    assert summary(discord, HOOK_B) == [("cards", ["ONE Friday Fights 183"]), ("results", ["ONE Friday Fights 182"])]
    sent = run.state()["sent"]                              # the memory was saved
    assert all(set(rec["to"]) == {fp(HOOK_B)} for rec in sent.values()) and len(sent) == 2


@pytest.mark.parametrize("answer", [400, 401, 403, 404, 500, 502, 301])
def test_any_http_error_is_a_failed_delivery_not_a_crash(run, discord, answer):
    week(run)
    discord.answer(HOOK_A, answer)
    code, said = run("2026-12-12", [HOOK_A, HOOK_B])
    assert code == 0 and f"HTTP {answer}" in said
    assert len(discord.posts_to(HOOK_B)) == 2 and discord.posts_to(HOOK_A) == []


def test_post_and_deliver_never_raise(discord):
    embed = {"title": "t", "description": "d"}
    discord.answer(HOOK_A, RuntimeError(f"failed on {HOOK_A}"))
    assert feed.post(HOOK_A, embed, "https://pickafight.now/") is False
    why = feed.deliver(HOOK_A, embed, "https://pickafight.now/")
    assert why.startswith("RuntimeError") and TOKEN_A not in why
    discord.answer(HOOK_A, 200)
    assert feed.post(HOOK_A, embed, "https://pickafight.now/") is True
    assert feed.deliver("", embed, "https://pickafight.now/") is not None      # not even an address
    assert feed.deliver(HOOK_A, {"bad": object()}, "https://pickafight.now/").startswith("TypeError")


def test_the_post_cannot_ping_everyone(run, discord):
    week(run)
    run("2026-12-12", [HOOK_A])
    for _, payload in discord.got:
        assert payload["allowed_mentions"] == {"parse": []} and payload["username"] == "Pick A Fight"
        assert len(payload["embeds"][0]["description"]) <= 4096


# ====================================================================
# 4. "Slow down" from Discord (HTTP 429)
# ====================================================================

def test_a_short_rate_limit_is_waited_out_and_the_post_sent_again(run, discord):
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183)])
    discord.answer(HOOK_A, slow_down(0.6), 204)
    code, said = run("2026-12-12", [HOOK_A])
    assert code == 0 and "slow down" in said
    assert run.waits == [pytest.approx(0.7)]
    assert summary(discord, HOOK_A) == [("cards", ["ONE Friday Fights 183"])]
    assert discord.tried == [HOOK_A, HOOK_A]


def test_the_retry_after_header_counts_too(run, discord):
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183)])
    discord.answer(HOOK_A, slow_down(header=2), 204)
    assert run("2026-12-12", [HOOK_A])[0] == 0
    assert run.waits == [pytest.approx(2.1)] and len(discord.got) == 1


@pytest.mark.parametrize("answer", [slow_down(600), slow_down(5.5), slow_down(), slow_down(530000)],
                         ids=["ten minutes", "just over the limit", "no time given", "milliseconds from an old API"])
def test_a_long_rate_limit_is_left_for_the_next_run_without_waiting(run, discord, answer):
    """The job must never sit waiting on Discord."""
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183)])
    discord.answer(HOOK_A, answer, 204)
    discord.answer(HOOK_B, 204)
    code, said = run("2026-12-12", [HOOK_A, HOOK_B])
    assert code == 0 and run.waits == [] and "left for the next run" in said
    assert discord.posts_to(HOOK_A) == [] and len(discord.posts_to(HOOK_B)) == 1
    run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T18:00:00+00:00")
    assert summary(discord, HOOK_A) == [("cards", ["ONE Friday Fights 183"])]
    assert len(discord.posts_to(HOOK_B)) == 1


def test_a_webhook_that_keeps_saying_slow_down_gets_three_tries_at_most(run, discord):
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183)])
    discord.answer(HOOK_A, slow_down(1))
    code, _ = run("2026-12-12", [HOOK_A, HOOK_B])
    assert discord.tried.count(HOOK_A) == 3 and run.waits == [pytest.approx(1.1)] * 2
    assert code == 0 and len(discord.posts_to(HOOK_B)) == 1


def test_all_the_waiting_in_one_run_stays_under_the_budget(run, discord):
    """Ten webhooks all saying "wait 4 seconds" twice would be 80 seconds."""
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183)])
    hooks = [f"https://discord.com/api/webhooks/{n}00000000000000000/token{n}-{'q' * 50}" for n in range(1, 10)]
    for h in hooks:
        discord.answer(h, slow_down(4))
    run("2026-12-12", hooks)
    assert sum(run.waits) <= feed.RATE_LIMIT_BUDGET + 1
    assert feed.RATE_LIMIT_BUDGET <= 20 and feed.RATE_LIMIT_MAX_WAIT <= 5


# ====================================================================
# 5. Events are remembered by their source, not their title
# ====================================================================

@pytest.mark.parametrize("ev,want", [
    ({"url": "https://www.onefc.com/events/one-friday-fights-183/"}, "one:one-friday-fights-183"),
    ({"url": "https://www.onefc.com/events/ONE-Friday-Fights-183?utm=x"}, "one:one-friday-fights-183"),
    ({"url": "https://www.onefc.com/events/onefightnight50/"}, "one:onefightnight50"),
    ({"url": "https://www.espn.com/mma/fightcenter/_/id/600061401/league/ufc"}, "espn:600061401"),
    ({"url": "https://www.espn.com/mma/fightcenter/_/id/600061401"}, "espn:600061401"),
    ({"url": "https://www.onefc.com/th/events/one-friday-fights-183/"}, "one:one-friday-fights-183"),
    ({"url": "http://espn.com/mma/fightcenter/_/id/600061401?x=1"}, "espn:600061401"),
    ({"name": "UFC Fight Night", "subtitle": "", "date": "2026-12-19", "url": ""}, "title:ufc-fight-night@2026-12-19"),
    # A link written in a way the feed has never seen is not guessed at. It
    # may be the same for every event, so the title and the day are used.
    ({"name": "Big One", "date": "2026-12-19", "url": "https://example.org/Cards/Big-One/?x=1#top"}, "title:big-one@2026-12-19"),
    ({"name": "UFC 336", "subtitle": "Main vs Event", "date": "2026-12-19",
      "url": "https://www.espn.com/mma/fightcenter?id=600070000&league=ufc"}, "title:ufc-336-main-vs-event@2026-12-19"),
    ({"name": "UFC 336", "date": "2026-12-19", "url": "https://www.espn.com/tickets/ufc/event-600070000"}, "title:ufc-336@2026-12-19"),
    # A number in the link that is not the event's (here: a fighter's page).
    ({"name": "UFC 336", "date": "2026-12-19",
      "url": "https://www.espn.com/mma/fighter/_/id/2504169/charles-oliveira"}, "title:ufc-336@2026-12-19"),
    # An extra folder in the link: "2026" must not become every event's name.
    ({"name": "ONE Fight Night 50", "date": "2026-12-19",
      "url": "https://www.onefc.com/events/2026/onefightnight50/"}, "title:one-fight-night-50@2026-12-19"),
    ({"name": "ONE Fight Night 50", "date": "2026-12-19", "url": "https://www.onefc.com/events/"}, "title:one-fight-night-50@2026-12-19"),
    ({"name": "Fake", "date": "2026-12-19", "url": "https://notonefc.com/events/onefightnight50/"}, "title:fake@2026-12-19"),
    ({"name": "Odd", "date": None, "url": 123}, "title:odd@"),
    # ESPN's own number, saved with the event by the scraper: the link no longer matters.
    ({"promotion": "UFC", "source_id": "600070000", "name": "UFC 336", "date": "2026-12-19",
      "url": "https://www.espn.com/tickets/ufc/event-600070000"}, "espn:600070000"),
    ({"promotion": "UFC", "source_id": "600070000", "url": ""}, "espn:600070000"),
    ({"promotion": "UFC", "source_id": 600070000, "url": ESPN_A}, "espn:600070000"),
    ({"promotion": "UFC", "source_id": "", "url": ESPN_A}, "espn:600061401"),
    ({"promotion": "UFC", "source_id": "not a number", "url": ESPN_A}, "espn:600061401"),
    # ONE's saved id is the page name read from the link, so the link itself is what is checked.
    ({"promotion": "ONE", "source_id": "2026", "name": "ONE Fight Night 50", "date": "2026-12-19",
      "url": "https://www.onefc.com/events/2026/onefightnight50/"}, "title:one-fight-night-50@2026-12-19"),
    ({"promotion": "ONE", "source_id": "onefightnight50", "url": FN50}, "one:onefightnight50"),
])
def test_event_source(ev, want):
    assert feed.event_source(ev) == want


QUERY_LINK = "https://www.espn.com/mma/fightcenter?id={}&league=ufc"      # no "/id/<number>" in it
TICKET_LINK = "https://www.espn.com/tickets/ufc/event-{}"
PLAIN_LINK = "https://www.espn.com/mma/fightcenter/_/id/{}/league/ufc"     # how ESPN writes it today


def test_links_in_an_unknown_shape_never_hide_an_event(run, discord):
    """If ESPN one day lists its links as ".../fightcenter?id=<number>", the
    part before the "?" is the same for every event. Filed under that, the
    second card of the week was dropped and every later UFC event counted as
    "already posted": no post, no error, a green run."""
    run.data(ufc=[upcoming("UFC 336", "2026-12-19", QUERY_LINK.format(600070000), sub="Main vs Event"),
                  upcoming("UFC Fight Night", "2026-12-20", QUERY_LINK.format(600070001), sub="Other vs Card"),
                  finished("UFC 335", "2026-12-12", QUERY_LINK.format(600061401), sub="Oliveira vs. Lopes"),
                  finished("UFC Fight Night", "2026-12-13", QUERY_LINK.format(600062700), sub="Late vs Card")])
    code, said = run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")
    assert code == 0 and "::warning" not in said
    assert summary(discord, HOOK_A) == [
        ("cards", ["UFC 336: Main vs Event", "UFC Fight Night: Other vs Card"]),
        ("results", ["UFC 335: Oliveira vs. Lopes", "UFC Fight Night: Late vs Card"])]
    assert len(run.state()["sent"]) == 4, "four events, four entries in the memory"

    # A week later: two events the feed has never seen. Both must go out.
    run.data(ufc=[upcoming("UFC 337", "2026-12-26", QUERY_LINK.format(600080000), sub="New vs Card"),
                  finished("UFC 336", "2026-12-19", QUERY_LINK.format(600070000), sub="Main vs Event")])
    discord.got.clear()
    code, _ = run("2026-12-21", [HOOK_A], now="2026-12-21T10:00:00+00:00")
    assert code == 0
    assert summary(discord, HOOK_A) == [("cards", ["UFC 337: New vs Card"]), ("results", ["UFC 336: Main vs Event"])]

    code, said = run("2026-12-21", [HOOK_A], now="2026-12-21T18:00:00+00:00")
    assert len(discord.got) == 2 and "nothing new to post" in said


@pytest.mark.parametrize("new_link", [TICKET_LINK, QUERY_LINK], ids=["ticket link first", "number moved behind a ?"])
def test_a_link_written_differently_posts_once_more_at_worst_and_then_is_quiet(run, discord, new_link):
    """Same events, same titles, only the link is written differently from
    one day to the next. The feed can no longer be sure it is the same
    event, so one repeat is the price — but never a second one."""
    def week_with(link):
        run.data(ufc=[upcoming("UFC 336", "2026-12-19", link.format(600070000), sub="Main vs Event"),
                      finished("UFC 335", "2026-12-12", link.format(600061401), sub="Oliveira vs. Lopes")])
    once = [("cards", ["UFC 336: Main vs Event"]), ("results", ["UFC 335: Oliveira vs. Lopes"])]
    week_with(PLAIN_LINK)
    run("2026-12-14", [HOOK_A, HOOK_B], now="2026-12-14T10:00:00+00:00")
    assert summary(discord, HOOK_A) == summary(discord, HOOK_B) == once
    week_with(new_link)
    for day in ("15", "16"):
        assert run(f"2026-12-{day}", [HOOK_A, HOOK_B], now=f"2026-12-{day}T10:00:00+00:00")[0] == 0
    assert summary(discord, HOOK_A) == summary(discord, HOOK_B) == once + once
    # And when ESPN goes back to the old way of writing it: nothing, the first entries are still there.
    week_with(PLAIN_LINK)
    run("2026-12-16", [HOOK_A, HOOK_B], now="2026-12-16T18:00:00+00:00")
    assert len(discord.got) == 8


@pytest.mark.parametrize("new_link", [TICKET_LINK, QUERY_LINK, ""], ids=["ticket link first", "number moved behind a ?", "no link"])
def test_with_espns_own_number_saved_the_link_can_change_freely(run, discord, new_link):
    """Once the scraper saves ESPN's number for the event with the event
    ("source_id"), the event is known by that number and nothing repeats."""
    def week_with(link):
        card = upcoming("UFC 336", "2026-12-19", link.format(600070000), sub="Main vs Event")
        done = finished("UFC 335", "2026-12-12", link.format(600061401), sub="Oliveira vs. Lopes")
        card["source_id"], done["source_id"] = "600070000", "600061401"
        run.data(ufc=[card, done])
    week_with(PLAIN_LINK)
    run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")
    assert set(run.state()["sent"]) == {"card:espn:600070000", "results:espn:600061401"}
    week_with(new_link)
    code, said = run("2026-12-15", [HOOK_A], now="2026-12-15T10:00:00+00:00")
    assert code == 0 and len(discord.got) == 2 and "nothing new to post" in said


def test_the_saved_number_and_the_link_give_the_same_entry(run, discord):
    """The day the scraper starts saving ESPN's number must not post
    anything again: the number in today's links is that same number."""
    card = upcoming("UFC 336", "2026-12-19", PLAIN_LINK.format(600070000))
    run.data(ufc=[card])
    run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")
    run.data(ufc=[dict(card, source_id="600070000")])
    code, said = run("2026-12-15", [HOOK_A], now="2026-12-15T10:00:00+00:00")
    assert len(discord.got) == 1 and "nothing new to post" in said


def test_two_different_events_under_one_source_are_both_posted_with_a_warning(run, discord):
    """It should never happen. If it does, leaving one out silently is the
    worse mistake: post both and say so."""
    run.data(ufc=[upcoming("UFC 336", "2026-12-19", ESPN_A, sub="Main vs Event"),
                  upcoming("UFC Fight Night", "2026-12-20", ESPN_A, sub="Other vs Card"),
                  finished("UFC 335", "2026-12-12", ESPN_B), finished("UFC 335", "2026-12-13", ESPN_B)])
    code, said = run("2026-12-14", [HOOK_A, HOOK_B])
    assert code == 0
    want = [("cards", ["UFC 336: Main vs Event", "UFC Fight Night: Other vs Card"]), ("results", ["UFC 335", "UFC 335"])]
    assert summary(discord, HOOK_A) == summary(discord, HOOK_B) == want
    assert said.count("::warning title=Two events look like one to the Discord feed::") == 2, "one for the cards, one for the results"
    assert "UFC 336: Main vs Event" in said and "UFC Fight Night: Other vs Card" in said and "espn:600061401" in said
    assert len(run.verdict_calls) == 1 and len(run.verdict_calls[0]) == 2

    code, said = run("2026-12-14", [HOOK_A, HOOK_B], now="2026-12-14T18:00:00+00:00")
    assert code == 0 and len(discord.got) == 4 and "nothing new to post" in said

    code, said = run("2026-12-14", [], extra=["--dry-run"])
    assert said.count("::warning title=Two events look like one") == 2, "the dry run says it once per post as well"
    setup = " ".join((ROOT / "SETUP.md").read_text(encoding="utf-8").split())      # the name may run over two lines
    assert "Two events look like one to the Discord feed" in setup, "SETUP.md explains the warning by the name the run prints"


def test_a_renamed_event_is_not_posted_twice(run, discord):
    """ONE adds "& The Inner Circle 43" to a title; UFC swaps a headliner.
    The old feed knew events by title and announced the "new" event again."""
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183)],
             ufc=[upcoming("UFC Fight Night", "2026-12-19", ESPN_A, sub="Adesanya vs Magomedov")])
    run("2026-12-12", [HOOK_A], now="2026-12-12T08:00:00+00:00")
    assert len(discord.got) == 1
    run.data(one=[upcoming("ONE Friday Fights 183 & The Inner Circle 43", "2026-12-18", FF183)],
             ufc=[upcoming("UFC Fight Night", "2026-12-19", ESPN_A.replace("/league/ufc", ""), sub="Adesanya vs Kopylov")])
    code, said = run("2026-12-13", [HOOK_A], now="2026-12-13T08:00:00+00:00")
    assert code == 0 and len(discord.got) == 1 and "nothing new to post" in said


def test_two_events_with_the_same_name_are_both_posted(run, discord):
    """Every UFC Fight Night is called "UFC Fight Night". The old feed
    announced the first and took the second for "already posted"."""
    first = upcoming("UFC Fight Night", "2026-12-12", ESPN_A)
    second = upcoming("UFC Fight Night", "2026-12-19", ESPN_B)
    run.data(ufc=[first])
    run("2026-12-06", [HOOK_A], now="2026-12-06T08:00:00+00:00")
    run.data(ufc=[finished("UFC Fight Night", "2026-12-12", ESPN_A), second])
    run("2026-12-13", [HOOK_A], now="2026-12-13T08:00:00+00:00")
    assert summary(discord, HOOK_A) == [("cards", ["UFC Fight Night"]), ("cards", ["UFC Fight Night"]),
                                        ("results", ["UFC Fight Night"])]
    assert set(run.state()["sent"]) == {"card:espn:600061401", "card:espn:600099999", "results:espn:600061401"}


def test_the_same_event_listed_twice_is_one_announcement(run, discord):
    run.data(ufc=[upcoming("UFC 335", "2026-12-19", ESPN_A), upcoming("UFC 335", "2026-12-19", ESPN_A.replace("/league/ufc", ""))])
    code, said = run("2026-12-13", [HOOK_A])
    assert summary(discord, HOOK_A) == [("cards", ["UFC 335"])]
    assert "::warning" not in said, "the same event twice is nothing to warn about"


def test_the_memory_file_is_readable_by_a_person(run, discord):
    """The owner deletes an entry to post it again, so an entry has to say
    which event it is."""
    week(run, card_name="ONE Friday Fights 183 & The Inner Circle 43")
    run("2026-12-12", [HOOK_A], now="2026-12-12T08:00:00+00:00")
    state = run.state()
    assert state["version"] == 2 and "SETUP.md" in state["_about"]
    rec = state["sent"]["card:one:one-friday-fights-183"]
    assert rec == {"title": "ONE Friday Fights 183 & The Inner Circle 43", "at": "2026-12-12T08:00:00+00:00",
                   "to": {fp(HOOK_A): "2026-12-12T08:00:00+00:00"}}
    assert state["webhooks"] == {fp(HOOK_A): {"first_seen": "2026-12-12T08:00:00+00:00", "failed_runs": 0}}

    # Deleting the entry posts it again, once.
    del state["sent"]["card:one:one-friday-fights-183"]
    run.state_file(json.dumps(state))
    discord.got.clear()
    run("2026-12-12", [HOOK_A], now="2026-12-12T18:00:00+00:00")
    assert summary(discord, HOOK_A) == [("cards", ["ONE Friday Fights 183 & The Inner Circle 43"])]


# ====================================================================
# 6. The old memory file (title keys) is honoured
# ====================================================================

def old_feed_would_post(events, posted, today):
    """The selection of the feed as it was before this change, word for word:
    an event is skipped when "card:<title slug>" / "results:<title slug>" is
    in the list. Returns ([card titles], [results titles])."""
    cards, results = [], []
    for ev in events:
        if ev.get("status") == "completed":
            continue
        d = feed.event_day(ev)
        if not d or d < today or (d - today).days > feed.WINDOW_DAYS:
            continue
        if "card:" + feed.event_slug(ev) in posted:
            continue
        if not ev.get("fights"):
            continue
        cards.append(ev)
    for ev in events:
        fights = ev.get("fights", [])
        if ev.get("status") != "completed" or not fights:
            continue
        d = feed.event_day(ev)
        if not d or (today - d).days > feed.RESULTS_MAX_AGE_DAYS:
            continue
        if sum(1 for f in fights if f.get("result")) < max(1, len(fights) // 2):
            continue
        if "results:" + feed.event_slug(ev) in posted:
            continue
        results.append(ev)
    order = lambda e: (e.get("date", ""), e.get("name", ""))  # noqa: E731
    return ([feed.event_title(e) for e in sorted(cards, key=order)],
            [feed.event_title(e) for e in sorted(results, key=order)])


def what_was_posted(discord, url=HOOK_A):
    cards = [t for kind, titles in summary(discord, url) if kind == "cards" for t in titles]
    results = [t for kind, titles in summary(discord, url) if kind == "results" for t in titles]
    return cards, results


SNAPSHOT_DAYS = [(date(2026, 12, 6) + timedelta(days=n)).isoformat() for n in range(0, 45)]


@pytest.mark.parametrize("today", SNAPSHOT_DAYS)
def test_first_run_on_the_old_memory_file_posts_exactly_what_the_old_feed_would(run, discord, today):
    """The data and the memory file exactly as they were on main on
    2026-12-14 (copied to tests/_fixtures/discord_2026-12-14). Whatever day
    the new feed first runs: nothing the old list has is posted again, and
    nothing the old feed would still have posted is left out."""
    run.copy_data(SNAPSHOT)
    run.state_file((SNAPSHOT / "discord_feed_state.json").read_text())
    old = json.loads((SNAPSHOT / "discord_feed_state.json").read_text())["posted"]
    code, _ = run(today, [HOOK_A, HOOK_B], now=f"{today}T10:00:00+00:00")
    assert code == 0
    assert what_was_posted(discord, HOOK_A) == old_feed_would_post(feed.load_events(), old, date.fromisoformat(today))
    assert what_was_posted(discord, HOOK_B) == what_was_posted(discord, HOOK_A)


def test_the_snapshot_days_cover_both_nothing_and_something(run, discord):
    """Guards the test above against proving nothing: on the day the snapshot
    was taken nothing is due, and a month later a card the old list never
    had (ONE SAMURAI 7) is."""
    run.copy_data(SNAPSHOT)
    old = json.loads((SNAPSHOT / "discord_feed_state.json").read_text())["posted"]
    events = feed.load_events()
    assert old_feed_would_post(events, old, date(2026, 12, 14)) == ([], [])
    assert old_feed_would_post(events, {}, date(2026, 12, 14)) == (
        ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"],
        ["ONE Friday Fights 182 & The Inner Circle 42", "UFC 335: Oliveira vs. Lopes"])
    assert old_feed_would_post(events, old, date(2027, 1, 10)) == (["ONE SAMURAI 7"], [])
    assert "2026-12-14" in SNAPSHOT_DAYS and "2027-01-10" in SNAPSHOT_DAYS


def test_first_run_rewrites_the_old_file_without_losing_a_line(run, discord):
    run.copy_data(SNAPSHOT)
    old_text = (SNAPSHOT / "discord_feed_state.json").read_text()
    run.state_file(old_text)
    old = json.loads(old_text)["posted"]
    code, said = run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")
    assert code == 0 and discord.tried == [] and "nothing new to post" in said

    state = run.state()
    assert state["posted"] == old, "the old list is kept as it was (the old feed could still read it)"
    # Every event in the data that the old list covers now has an entry of
    # its own, under its source, marked as sent to everyone.
    assert state["sent"] == {
        "card:one:one-friday-fights-183": {"title": "ONE Friday Fights 183 & The Inner Circle 43",
                                            "at": "2026-12-11T02:58:37+00:00", "everyone": True},
        "card:one:onefightnight50": {"title": "ONE Fight Night 50", "at": "2026-12-12T02:57:48+00:00", "everyone": True},
        "card:one:one-friday-fights-182": {"title": "ONE Friday Fights 182 & The Inner Circle 42",
                                            "at": "2026-12-04T18:32:14+00:00", "everyone": True},
        "results:one:one-friday-fights-182": {"title": "ONE Friday Fights 182 & The Inner Circle 42",
                                               "at": "2026-12-12T02:57:48+00:00", "everyone": True},
        "card:one:one-friday-fights-181": {"title": "ONE Friday Fights 181 & The Inner Circle 41",
                                            "at": "2026-11-21T13:59:43+00:00", "everyone": True},
        "results:one:one-friday-fights-181": {"title": "ONE Friday Fights 181 & The Inner Circle 41",
                                               "at": "2026-12-05T01:10:50+00:00", "everyone": True},
        "card:one:one-samurai-6": {"title": "ONE SAMURAI 6", "at": "2026-11-25T19:40:13+00:00", "everyone": True},
        "results:one:one-samurai-6": {"title": "ONE SAMURAI 6", "at": "2026-12-03T12:09:13+00:00", "everyone": True},
        "card:espn:600061401": {"title": "UFC 335: Oliveira vs. Lopes", "at": "2026-12-05T01:10:50+00:00", "everyone": True},
        "results:espn:600061401": {"title": "UFC 335: Oliveira vs. Lopes", "at": "2026-12-13T20:16:07+00:00", "everyone": True},
        "card:espn:600062700": {"title": "UFC Fight Night: Adesanya vs Kopylov", "at": "2026-12-04T18:32:14+00:00", "everyone": True},
        "results:espn:600062700": {"title": "UFC Fight Night: Adesanya vs Kopylov", "at": "2026-12-06T14:39:13+00:00", "everyone": True},
    }


def test_after_the_first_run_a_rename_no_longer_reposts_an_old_entry(run, discord):
    """The card for FF183 was announced by the old feed under its title. Once
    the new feed has run, ONE dropping "& The Inner Circle 43" from the title
    (or ESPN renaming UFC 335) changes nothing."""
    run.copy_data(SNAPSHOT)
    run.state_file((SNAPSHOT / "discord_feed_state.json").read_text())
    run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")

    one = json.loads((SNAPSHOT / "events.json").read_text())
    ufc = json.loads((SNAPSHOT / "ufc_events.json").read_text())
    for ev in one["events"]:
        ev["name"] = ev["name"].split(" & ")[0]
    for ev in ufc["events"]:
        ev["subtitle"] = "Somebody vs Somebody Else"
    (run.tmp / "data" / "events.json").write_text(json.dumps(one))
    (run.tmp / "data" / "ufc_events.json").write_text(json.dumps(ufc))
    old = json.loads((SNAPSHOT / "discord_feed_state.json").read_text())["posted"]
    assert old_feed_would_post(feed.load_events(), old, date(2026, 12, 15)) != ([], []), "the old feed would repost"
    code, said = run("2026-12-15", [HOOK_A], now="2026-12-15T10:00:00+00:00")
    assert code == 0 and discord.tried == [] and "nothing new to post" in said


def test_a_webhook_added_after_the_first_run_gets_the_cards_the_old_feed_announced(run, discord):
    """In the week after the change, the cards still to come were announced
    by the old feed and are marked "sent to everyone". "Everyone" is every
    webhook there was then. A server added a day later is not one of them:
    it gets this week's cards like any newly added server — and the servers
    that were there get nothing twice."""
    run.copy_data(SNAPSHOT)
    run.state_file((SNAPSHOT / "discord_feed_state.json").read_text())
    code, _ = run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")           # the feed's first run
    assert code == 0 and discord.tried == []
    assert run.state()["per_webhook_since"] == "2026-12-14T10:00:00+00:00"

    code, said = run("2026-12-15", [HOOK_A, HOOK_B], now="2026-12-15T10:00:00+00:00")
    assert code == 0 and "is new here" in said
    assert summary(discord, HOOK_B) == [("cards", ["ONE Friday Fights 183 & The Inner Circle 43", "ONE Fight Night 50"])]
    assert discord.posts_to(HOOK_A) == [], "the server that was already there has these cards from the old feed"
    rec = run.state()["sent"]["card:one:onefightnight50"]
    assert rec["everyone"] is True and rec["to"] == {fp(HOOK_B): "2026-12-15T10:00:00+00:00"}
    assert run.state()["per_webhook_since"] == "2026-12-14T10:00:00+00:00", "set once, never moved"

    code, said = run("2026-12-15", [HOOK_A, HOOK_B], now="2026-12-15T18:00:00+00:00")
    assert len(discord.got) == 1 and "nothing new to post" in said


def test_webhooks_that_are_there_on_the_first_run_get_nothing_the_old_feed_posted(run, discord):
    """However many webhooks the secret has when the new feed first runs,
    and whatever is added on that same run: all of them count as "everyone"."""
    run.copy_data(SNAPSHOT)
    run.state_file((SNAPSHOT / "discord_feed_state.json").read_text())
    for hour, hooks in (("10", [HOOK_A, HOOK_B, HOOK_C]), ("11", [HOOK_A, HOOK_B, HOOK_C]), ("12", [HOOK_C])):
        code, said = run("2026-12-14", hooks, now=f"2026-12-14T{hour}:00:00+00:00")
        assert code == 0 and discord.tried == [] and "nothing new to post" in said


def test_a_webhook_added_later_never_gets_results_the_old_feed_posted(run, discord):
    run.copy_data(SNAPSHOT)
    run.state_file((SNAPSHOT / "discord_feed_state.json").read_text())
    run("2026-12-13", [HOOK_A], now="2026-12-13T21:00:00+00:00")       # UFC 335's results are a day old and in the old list
    run("2026-12-14", [HOOK_A, HOOK_B], now="2026-12-14T10:00:00+00:00")
    assert [kind for kind, _ in summary(discord, HOOK_B)] == ["cards"] and discord.posts_to(HOOK_A) == []


def test_an_old_line_does_not_hide_a_later_event_with_the_same_title(run, discord):
    """"card:ufc-fight-night" from October is about October's Fight Night."""
    run.state_file(json.dumps({"posted": {"card:ufc-fight-night": "2026-10-03T10:00:00+00:00",
                                          "results:ufc-fight-night": "2026-10-11T10:00:00+00:00"}}))
    run.data(ufc=[upcoming("UFC Fight Night", "2026-12-19", ESPN_B), finished("UFC Fight Night", "2026-12-12", ESPN_A)])
    run("2026-12-13", [HOOK_A])
    assert summary(discord, HOOK_A) == [("cards", ["UFC Fight Night"]), ("results", ["UFC Fight Night"])]


def old_file_with(run, extra_lines, extra_ufc=()):
    """main's data and memory file of 2026-12-14, plus some lines in the old
    list and some UFC events on the calendar."""
    run.copy_data(SNAPSHOT)
    old = json.loads((SNAPSHOT / "discord_feed_state.json").read_text())
    old["posted"].update(extra_lines)
    run.state_file(json.dumps(old))
    ufc = json.loads((SNAPSHOT / "ufc_events.json").read_text())
    ufc["events"] = list(extra_ufc) + ufc["events"]
    (run.tmp / "data" / "ufc_events.json").write_text(json.dumps(ufc))


ESPN_C = "https://www.espn.com/mma/fightcenter/_/id/600070003/league/ufc"


@pytest.mark.parametrize("named_by_then", [True, False], ids=["headliner named by then", "still without a headliner"])
def test_an_old_line_does_not_mark_a_card_that_is_not_due_yet_as_sent(run, discord, named_by_then):
    """The old list says "card:ufc-fight-night" was posted on 8 December.
    That was some earlier Fight Night: the old feed never announced more
    than a week ahead. The Fight Night of 26 December is on the calendar
    under the same bare title. On its first run the feed filed that line
    under the 26 December event as "sent to everyone", and its real
    announcement never went out."""
    later_card = upcoming("UFC Fight Night", "2026-12-26", ESPN_C)
    old_file_with(run, {"card:ufc-fight-night": "2026-12-08T10:00:00+00:00"}, [later_card])
    code, said = run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")       # the feed's first run
    assert code == 0 and discord.tried == [] and "nothing new to post" in said
    assert "card:espn:600070003" not in run.state()["sent"]
    assert "card:one:one-friday-fights-183" in run.state()["sent"], "the cards that ARE due were taken over from the old list"

    if named_by_then:
        later_card = dict(later_card, subtitle="Named vs Now")
    old_file = run.state_path.read_text()
    old_file_with(run, {}, [later_card])
    run.state_file(old_file)
    code, _ = run("2026-12-19", [HOOK_A], now="2026-12-19T10:00:00+00:00")           # a week before: due now
    assert code == 0
    assert what_was_posted(discord) == (["UFC Fight Night: Named vs Now" if named_by_then else "UFC Fight Night"], [])
    assert run.state()["sent"]["card:espn:600070003"]["to"] == {fp(HOOK_A): "2026-12-19T10:00:00+00:00"}


def test_on_the_first_run_a_card_that_was_announced_and_then_moved_is_not_announced_again(run, discord):
    """The other side of the test above, and the reason old lines are read
    generously at all: the old feed announced "ONE Friday Fights 190" on 4
    December for the 11th, then the event was moved to the 18th. On the
    feed's first run (14 December) it is due again by its new date — and
    must not go out twice."""
    moved = "https://www.onefc.com/events/one-friday-fights-190/"
    run.state_file(json.dumps({"posted": {"card:one-friday-fights-190": "2026-12-04T10:00:00+00:00"}}))
    run.data(one=[upcoming("ONE Friday Fights 190", "2026-12-18", moved)])
    code, said = run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")
    assert code == 0 and discord.tried == [] and "nothing new to post" in said
    assert run.state()["sent"]["card:one:one-friday-fights-190"]["everyone"] is True
    # ...and it stays that way on the runs after the first.
    code, _ = run("2026-12-15", [HOOK_A], now="2026-12-15T10:00:00+00:00")
    assert discord.tried == []


def test_after_the_first_run_an_old_line_only_counts_when_the_dates_fit_exactly(run, discord):
    """A Fight Night that only comes onto the calendar after the feed's
    first run, 13 days after a line with its bare title: by the old feed's
    own rule (a week ahead at most) that line can't be its announcement."""
    run.state_file(json.dumps({"posted": {"card:ufc-fight-night": "2026-12-08T10:00:00+00:00"}}))
    run.data()
    run("2026-12-14", [HOOK_A], now="2026-12-14T10:00:00+00:00")                     # first run: nothing on the calendar
    assert run.state()["sent"] == {} and run.state()["version"] == 2
    run.data(ufc=[upcoming("UFC Fight Night", "2026-12-21", ESPN_C)])
    run("2026-12-15", [HOOK_A], now="2026-12-15T10:00:00+00:00")
    assert what_was_posted(discord) == (["UFC Fight Night"], [])


@pytest.mark.parametrize("event_day,stamp,generous,exact", [
    ("2026-12-18", "2026-12-11T02:58:37+00:00", True, True),       # a week ahead: fits either way
    ("2026-12-12", "2026-12-04T10:00:00+00:00", True, False),      # 8 days ahead: only if the event was moved
    ("2026-12-26", "2026-12-08T10:00:00+00:00", True, False),      # the case in the tests above
    ("2026-12-30", "2026-12-08T10:00:00+00:00", False, False),     # more than three weeks: never
])
def test_a_card_line_read_generously_and_exactly(event_day, stamp, generous, exact):
    assert feed.old_entry_fits("card", {"date": event_day}, stamp) is generous
    assert feed.old_entry_fits("card", {"date": event_day}, stamp, moved_later=False) is exact
    assert (feed.old_entry({"posted": {"card:x": stamp}}, "card", {"name": "X", "date": event_day}) is not None) is exact


@pytest.mark.parametrize("kind,event_day,stamp,fits", [
    ("card", "2026-12-18", "2026-12-11T02:58:37+00:00", True),     # announced a week ahead
    ("card", "2026-12-05", "2026-12-04T18:32:14+00:00", True),     # announced the day before
    ("card", "2026-12-04", "2026-11-21T13:59:43+00:00", True),     # FF181: announced, then moved a week later
    ("card", "2026-12-12", "2026-12-12T23:00:00+00:00", True),     # on the day
    ("card", "2026-12-19", "2026-10-03T10:00:00+00:00", False),    # some other event, months earlier
    ("card", "2026-12-01", "2026-12-12T10:00:00+00:00", False),    # announced after it was over?
    ("results", "2026-12-12", "2026-12-13T20:16:07+00:00", True),
    ("results", "2026-12-12", "2026-12-16T20:00:00+00:00", True),
    ("results", "2026-12-12", "2026-12-11T23:30:00+00:00", True),  # event dated by local time, stamp in UTC
    ("results", "2026-12-12", "2026-10-11T10:00:00+00:00", False),
    ("results", "2026-12-12", "2026-12-25T10:00:00+00:00", False),
    ("card", "", "2026-12-12T10:00:00+00:00", True),               # no date to compare: believe the list
    ("card", "2026-12-12", "garbage", True),
])
def test_when_an_old_line_can_be_about_an_event(kind, event_day, stamp, fits):
    assert feed.old_entry_fits(kind, {"date": event_day}, stamp) is fits


def test_every_line_in_the_snapshot_fits_the_event_it_was_written_for():
    """The date rule above must not reject a single real entry."""
    old = json.loads((SNAPSHOT / "discord_feed_state.json").read_text())["posted"]
    events = [e for name in ("events.json", "ufc_events.json")
              for e in json.loads((SNAPSHOT / name).read_text())["events"]]
    matched = 0
    for ev in events:
        for kind in ("card", "results"):
            stamp = old.get(f"{kind}:{feed.event_slug(ev)}")
            if stamp:
                matched += 1
                assert feed.old_entry_fits(kind, ev, stamp), (kind, feed.event_title(ev), stamp)
    assert matched == 12


def test_the_old_feed_can_still_read_the_new_file(run, discord):
    """If this change is ever rolled back, the old code meets the new file.
    It reads state["posted"] as {key: "time"} and compares each value with a
    string, so that part must stay exactly that — and must not be added to."""
    run.copy_data(SNAPSHOT)
    run.state_file((SNAPSHOT / "discord_feed_state.json").read_text())
    run("2027-01-10", [HOOK_A], now="2026-12-20T10:00:00+00:00")           # posts SAMURAI 7's card
    state = run.state()
    assert "card:one:one-samurai-7" in state["sent"]
    assert all(isinstance(v, str) for v in state["posted"].values())
    assert set(state["posted"]) <= set(json.loads((SNAPSHOT / "discord_feed_state.json").read_text())["posted"])
    cutoff = "2026-09-21T10:00:00+00:00"
    assert {k: v for k, v in state["posted"].items() if v >= cutoff}       # the old code's own clean-up line runs


def test_pick_results_still_takes_the_old_shape():
    """tests/unit/test_scrape_one_pages.py calls it with {"posted": []}."""
    ev = finished("ONE Friday Fights 182", "2026-12-11", FF182)
    assert feed.pick_results([ev], {"posted": []}, date(2026, 12, 12)) == [ev]
    assert feed.pick_results([ev], {"posted": {"results:one-friday-fights-182": "2026-12-12T01:00:00+00:00"}}, date(2026, 12, 12)) == []
    assert feed.pick_cards([ev], {"posted": {}}, date(2026, 12, 12)) == []


# ====================================================================
# 7. The committed files, as they are today
# ====================================================================

def test_the_committed_data_and_memory_file_run_cleanly(run, discord):
    """data/*.json and data/discord_feed_state.json exactly as committed
    (the daily job rewrites them, so nothing here depends on what is in
    them): the feed runs, a second run right after posts nothing, and no
    event the old title list covers is posted."""
    run.copy_data(ROOT / "data")
    committed = (ROOT / "data" / "discord_feed_state.json").read_text(encoding="utf-8")
    run.state_file(committed)
    events = feed.load_events()
    scraped = json.loads((ROOT / "data" / "events.json").read_text())["scraped_at"][:10]

    code, said = run(scraped, [HOOK_A, HOOK_B], now=f"{scraped}T12:00:00+00:00")
    assert code == 0, said
    old = json.loads(committed).get("posted", {})
    old_cards, old_results = old_feed_would_post(events, old, date.fromisoformat(scraped))
    cards, results = what_was_posted(discord, HOOK_A)
    # The two webhooks of this test are not in the committed memory. Once
    # that memory is kept per webhook ("sent"), a webhook it has never seen
    # is a new one, and a new one gets the cards that have not started yet
    # (never old results) even when the old list has them.
    still_news = set()
    if "sent" in json.loads(committed):
        still_news = {feed.event_title(ev) for ev in feed.due_cards(events, date.fromisoformat(scraped))}
    assert set(cards) <= set(old_cards) | still_news and set(results) <= set(old_results), \
        "posted something the old list already has"
    if "sent" not in json.loads(committed):        # still the old file: then it is exactly the old feed's choice
        assert (cards, results) == (old_cards, old_results)
    assert what_was_posted(discord, HOOK_B) == (cards, results)

    tried = len(discord.tried)
    code, said = run(scraped, [HOOK_A, HOOK_B], now=f"{scraped}T13:00:00+00:00")
    assert code == 0 and len(discord.tried) == tried and "nothing new to post" in said
    assert (ROOT / "data" / "discord_feed_state.json").read_text(encoding="utf-8") == committed, "a test wrote the real file"


# ====================================================================
# 8. Keeping the file small, and not trusting a broken one
# ====================================================================

def test_entries_older_than_90_days_are_dropped(run, discord):
    week(run)
    run.state_file(json.dumps({
        "version": 2,
        "posted": {"card:old-event": "2026-09-01T00:00:00+00:00", "card:recent-event": "2026-11-20T00:00:00+00:00"},
        "sent": {"card:one:ancient": {"title": "Ancient", "at": "2026-09-12T23:59:59+00:00", "to": {}},
                 "card:one:kept": {"title": "Kept", "at": "2026-09-14T00:00:00+00:00", "everyone": True}},
        "webhooks": {},
    }))
    run("2026-12-12", [HOOK_A], now="2026-12-12T08:00:00+00:00")
    state = run.state()
    assert set(state["posted"]) == {"card:recent-event"}
    assert "card:one:ancient" not in state["sent"] and "card:one:kept" in state["sent"]
    assert "card:one:one-friday-fights-183" in state["sent"]


@pytest.mark.parametrize("text", [
    '{"posted": {"card:x": "2026-12-01T00:00:00+00:00",}}',                    # a stray comma after a hand edit
    '<<<<<<< HEAD\n{"posted": {}}\n=======\n{"posted": {}}\n>>>>>>> main\n',   # a merge left its marks
    "",
    "[]",
    '{"posted": []}',
    '{"sent": {"card:x": "2026-12-01"}}',
], ids=["stray comma", "merge markers", "empty file", "a list", "posted is a list", "entry is not a record"])
def test_an_unreadable_memory_file_posts_nothing_and_is_left_alone(run, discord, text):
    """The old feed treated a broken file as "nothing was ever posted" and
    posted the whole week again."""
    week(run)
    run.state_file(text)
    code, said = run("2026-12-12", [HOOK_A])
    assert code == 1 and "::error title=Discord feed memory unreadable::" in said
    assert discord.tried == [] and run.state_path.read_text() == text


def test_a_lost_memory_save_repeats_the_posts_once_and_only_once(run, discord):
    """The workflow's step "Save the Discord feed's memory" could not push:
    the next run checks out the file as it was before. The posts go out a
    second time (SETUP.md and the run's yellow note say so) — to the same
    webhooks, the same events, and never a third time."""
    week(run)
    run("2026-12-12", [HOOK_A, HOOK_B], now="2026-12-12T06:00:00+00:00")
    before = run.state_path.read_text()
    run.data(one=[upcoming("ONE Friday Fights 183", "2026-12-18", FF183), finished("ONE Friday Fights 182", "2026-12-11", FF182)],
             ufc=[upcoming("UFC 336", "2026-12-19", ESPN_B), finished("UFC 335", "2026-12-12", ESPN_A)])
    discord.got.clear()
    new = [("cards", ["UFC 336"]), ("results", ["UFC 335"])]

    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T06:00:00+00:00")
    assert summary(discord, HOOK_A) == summary(discord, HOOK_B) == new
    run.state_file(before)                                  # the save of the memory file was lost
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T10:00:00+00:00")
    assert summary(discord, HOOK_A) == summary(discord, HOOK_B) == new + new
    run("2026-12-13", [HOOK_A, HOOK_B], now="2026-12-13T18:00:00+00:00")
    assert len(discord.got) == 8


def test_a_missing_memory_file_is_a_first_run_not_an_error(run, discord):
    week(run)
    assert not run.state_path.exists()
    assert run("2026-12-12", [HOOK_A])[0] == 0 and len(discord.got) == 2


def test_the_file_is_not_rewritten_when_nothing_changed(run, discord):
    """Every rewrite is a commit by the daily job."""
    week(run)
    run("2026-12-12", [HOOK_A], now="2026-12-12T08:00:00+00:00")
    stat = run.state_path.stat()
    for hour in ("09", "10"):
        run("2026-12-12", [HOOK_A], now=f"2026-12-12T{hour}:00:00+00:00")
    after = run.state_path.stat()
    assert (after.st_mtime_ns, after.st_ino) == (stat.st_mtime_ns, stat.st_ino)
    assert not list(run.state_path.parent.glob("*.tmp"))


# ====================================================================
# 9. What tests/discord_feed_test.py (the workflow's gate) checks
# ====================================================================

def test_the_gate_scripts_checks_on_the_memory_file_hold(run, discord):
    """tests/discord_feed_test.py runs in the workflow before every post,
    against a local web server, so it can't run here. These are the things it
    reads from the memory file and the exit code, on the same situations."""
    run.copy_data(SNAPSHOT)
    hook_a, hook_b = "http://127.0.0.1:8123/hookA", "http://127.0.0.1:8123/hookB"
    today = "2026-12-13"                                   # the day after the newest finished event, as the gate picks it

    code, _ = run(today, [hook_a, hook_b])                 # gate step 2
    assert code == 0
    assert {u for u, _ in discord.got} == {hook_a, hook_b}
    assert "Results are in" in {p["embeds"][0]["title"] for _, p in discord.got}
    assert any(k.startswith("results:") for k in run.state()["sent"])

    got = len(discord.got)                                 # gate step 3
    code, _ = run(today, [hook_a], now="2026-12-13T09:00:00+00:00")
    assert code == 0 and len(discord.got) == got

    run.state_path.unlink()                                # gate step 4: every webhook fails
    discord.answer(hook_a, 500)
    code, _ = run(today, [hook_a], now="2026-12-13T10:00:00+00:00")
    assert code == 1 and not run.state()["sent"]

    run.state_path.unlink()                                # gate step 5
    code, said = run(today, [])
    assert code == 0 and "skipping" in said and not run.state_path.exists()
