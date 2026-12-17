"""
The safety net in conftest.py: no unit test can reach the network or sit in
a scraper's retry sleep, even when a test forgets to fake a fetch.
"""
import socket

import pytest

import market_odds
import scrape
import scrape_ufc
import sync_db

STOPPED = pytest.fail.Exception      # what pytest.fail() raises; not an Exception subclass


def test_unit_tests_cannot_reach_the_network():
    with pytest.raises(STOPPED, match="must not use the network"):
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    with pytest.raises(STOPPED, match="must not use the network"):
        socket.getaddrinfo("localhost", 80)            # not even a name lookup
    sock = socket.socket()
    try:
        with pytest.raises(STOPPED, match="must not use the network"):
            sock.connect(("127.0.0.1", 9))
        with pytest.raises(STOPPED, match="must not use the network"):
            sock.connect_ex(("127.0.0.1", 9))
    finally:
        sock.close()


def test_scrapers_cannot_swallow_the_network_guard(monkeypatch, capsys):
    """fetch() and get_json() catch Exception, sleep 2s, retry twice and then
    return None. A forgotten monkeypatch must fail the test at the first
    attempt, not come back as "the page could not be read"."""
    with pytest.raises(STOPPED, match="must not use the network"):
        scrape.fetch(scrape.EVENTS_URL)
    with pytest.raises(STOPPED, match="must not use the network"):
        scrape_ufc.get_json(scrape_ufc.SCOREBOARD, {"dates": "20261212"})
    monkeypatch.setenv("ODDS_API_KEY", "not-a-real-key")
    with pytest.raises(STOPPED, match="must not use the network"):
        market_odds.fetch()
    with pytest.raises(STOPPED, match="must not use the network"):
        sync_db.call("https://db.invalid", "key", "/rest/v1/rpc/settle_all", {})
    assert "Retry" not in capsys.readouterr().err


def test_scrapers_cannot_sleep_in_a_unit_test():
    """Their only sleeps are between retries and between page fetches."""
    for scraper in (scrape, scrape_ufc):
        with pytest.raises(STOPPED, match="must not wait"):
            scraper.time.sleep(2)
        assert scraper.time.time() > 0                 # the rest of `time` still works


def test_a_failing_request_is_stopped_at_the_retry_sleep(monkeypatch):
    """Even when a test fakes the request itself, the retry loop shows up."""
    def broken(*args, **kwargs):
        raise ConnectionError("made up")
    monkeypatch.setattr(scrape.requests, "get", broken)
    with pytest.raises(STOPPED, match="must not wait"):
        scrape.fetch(scrape.EVENTS_URL)
