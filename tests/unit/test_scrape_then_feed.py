"""
Whole runs of the ONE scraper followed by whole runs of the Discord feed
(scraper/discord_feed.py main(), with Discord itself replaced by the
FakeDiscord of test_discord_feed.py): what the feed posts when onefc.com
does something to a card between two runs.
"""
import pytest

import discord_feed as feed
from saved import ONE_URL
from test_discord_feed import HOOK_A, HOOK_B, FakeDiscord, summary
from test_vanished_one import FF183, FF183_NAME, FN50, FN50_NAME, GONE, page, run  # noqa: F401  (run is a fixture)

FF183_NEW = "one-friday-fights-183-and-the-inner-circle-43"


@pytest.fixture
def post(tmp_path, monkeypatch):
    """post(today, hooks) — one run of the Discord feed on the data the
    scraper runs wrote. post.discord holds everything Discord accepted."""
    discord = FakeDiscord()
    monkeypatch.setattr(feed.urllib.request, "urlopen", discord.urlopen)
    monkeypatch.setattr(feed, "ROOT", tmp_path)
    state = tmp_path / "state" / "discord_feed_state.json"
    monkeypatch.setattr(feed, "STATE_PATH", state)
    monkeypatch.setattr(feed, "fetch_verdicts", lambda events, cfg: {})
    monkeypatch.setattr(feed.time, "sleep", lambda s: None)

    def go(today, hooks=(HOOK_A,)):
        monkeypatch.setenv("DISCORD_WEBHOOKS", "\n".join(hooks))
        return feed.main(["--today", today, "--state", str(state)])
    go.discord, go.state = discord, state
    return go


def test_a_card_that_moves_to_a_new_address_is_not_announced_again(run, post, capsys):
    """onefc.com moves ONE Friday Fights 183 to a new address after the feed
    announced it. The scraper recognises it (same day, same bouts) and it
    keeps its keys; the feed must know it too, and not post it a second time.
    It keeps doing so when the card moves once more."""
    first = run("2026-12-12T10:00", {FF183: page(FF183), FN50: page(FN50)})
    assert post("2026-12-12") == 0
    assert summary(post.discord, HOOK_A) == [("cards", [FF183_NAME, FN50_NAME])]

    moved = run("2026-12-13T10:00", {FF183: GONE, FF183_NEW: page(FF183), FN50: page(FN50)}, listed=(FF183_NEW, FN50))
    assert "card found under a new address" in capsys.readouterr().out
    card = moved[FF183_NAME]
    assert card["url"] == ONE_URL.format(slug=FF183_NEW) and card["source_id"] == FF183_NEW
    assert card["first_source_id"] == FF183
    assert [f["key"] for f in card["fights"]] == [f["key"] for f in first[FF183_NAME]["fights"]]
    assert "first_source_id" not in moved[FN50_NAME]            # a card that never moved has none
    assert post("2026-12-13") == 0
    assert summary(post.discord, HOOK_A) == [("cards", [FF183_NAME, FN50_NAME])]      # nothing more

    # the next run finds it by its new address and keeps the first one
    again = run("2026-12-14T10:00", {FF183_NEW: page(FF183), FN50: page(FN50)}, listed=(FF183_NEW, FN50))
    assert again[FF183_NAME]["first_source_id"] == FF183
    # and a second move does not change it either
    third = run("2026-12-15T10:00", {FF183_NEW: GONE, "off-183": page(FF183), FN50: page(FN50)}, listed=("off-183", FN50))
    assert third[FF183_NAME]["source_id"] == "off-183" and third[FF183_NAME]["first_source_id"] == FF183
    assert post("2026-12-15") == 0
    assert summary(post.discord, HOOK_A) == [("cards", [FF183_NAME, FN50_NAME])]


def test_a_webhook_added_after_the_move_gets_the_moved_card_once(run, post):
    """The first id is a name in the feed's memory like any other: a webhook
    added after the card moved still gets this week's cards, once."""
    run("2026-12-12T10:00", {FF183: page(FF183), FN50: page(FN50)})
    post("2026-12-12")
    run("2026-12-13T10:00", {FF183: GONE, FF183_NEW: page(FF183), FN50: page(FN50)}, listed=(FF183_NEW, FN50))
    post("2026-12-13", hooks=(HOOK_A, HOOK_B))
    post("2026-12-14", hooks=(HOOK_A, HOOK_B))
    assert summary(post.discord, HOOK_A) == [("cards", [FF183_NAME, FN50_NAME])]
    assert summary(post.discord, HOOK_B) == [("cards", [FF183_NAME, FN50_NAME])]


@pytest.mark.parametrize("ev, source", [
    ({"promotion": "ONE", "url": ONE_URL.format(slug="new-address"), "source_id": "new-address",
      "first_source_id": "first-address"}, "one:first-address"),
    ({"promotion": "UFC", "url": "https://www.espn.com/mma/fightcenter/_/id/600099999", "source_id": "600099999",
      "first_source_id": "600061401"}, "espn:600061401"),
    # a first id in a shape the feed does not know is not used: the usual rules apply
    ({"promotion": "ONE", "url": ONE_URL.format(slug="new-address"), "first_source_id": "a b/c"}, "one:new-address"),
    ({"promotion": "UFC", "source_id": "600099999", "first_source_id": "one-friday-fights-1"}, "espn:600099999"),
])
def test_the_feed_files_a_moved_card_under_its_first_id(ev, source):
    assert feed.event_source(ev) == source


def test_the_first_id_is_kept_through_every_merge_and_dropped_when_the_card_moves_back():
    import fight_identity
    saved = {"source_id": "a", "fights": []}
    fresh = {"source_id": "b", "fights": []}
    fight_identity.merge_card(fresh, saved, ids_follow_spelling=True)
    assert fresh["first_source_id"] == "a"
    later = {"source_id": "b", "fights": []}
    fight_identity.merge_card(later, fresh, ids_follow_spelling=True)
    assert later["first_source_id"] == "a"
    back = {"source_id": "a", "fights": []}
    fight_identity.merge_card(back, later, ids_follow_spelling=True)
    assert "first_source_id" not in back
    same = {"source_id": "a", "fights": []}
    fight_identity.merge_card(same, {"source_id": "a", "fights": []}, ids_follow_spelling=True)
    assert "first_source_id" not in same
