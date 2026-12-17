"""
Shared setup for the unit tests (python -m pytest tests/unit -q).

Everything here runs offline against the saved pages in tests/_fixtures/.
The scrapers read "today" from the clock, so tests pin it: `one_today`
swaps the `date` name inside scraper/scrape.py and `ufc_now` swaps
`datetime` inside scraper/scrape_ufc.py — the scraper code is not touched.

test_guest_settlement.py also runs the site's own JavaScript and needs Node
for that (see guest_side.py); without Node those tests are skipped locally.
"""
import socket
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scraper", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import scrape  # noqa: E402
import scrape_ufc  # noqa: E402
from saved import ONE_URL, load_espn, load_one_html  # noqa: E402


class _NoSleep:
    """Stands in for the `time` module inside a scraper: everything works
    except sleep(), which the scrapers only call between retries and to be
    polite between page fetches — neither belongs in a unit test."""

    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def sleep(seconds):
        pytest.fail(f"unit tests must not wait: a scraper called time.sleep({seconds})")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """A unit test that reaches for the network is a broken test — fail loudly
    instead of quietly calling onefc.com / ESPN / Supabase.

    Loudly takes some care: scrape.fetch() and scrape_ufc.get_json() wrap
    their request in `except Exception`, sleep, retry and finally return None,
    so an ordinary error raised here would be swallowed and a test expecting
    "the page could not be read" would pass for the wrong reason. pytest.fail()
    raises something that is not an Exception subclass, so it goes straight
    through those handlers and fails the test. Looking a host name up counts
    as using the network too."""
    def refuse(what):
        def stop(*args, **kwargs):
            pytest.fail(f"unit tests must not use the network (stopped at {what})")
        return stop
    monkeypatch.setattr(requests.sessions.Session, "request", refuse("requests"))
    monkeypatch.setattr(urllib.request, "urlopen", refuse("urllib.request.urlopen"))
    monkeypatch.setattr(socket, "getaddrinfo", refuse("socket.getaddrinfo"))
    monkeypatch.setattr(socket, "create_connection", refuse("socket.create_connection"))
    monkeypatch.setattr(socket.socket, "connect", refuse("socket.connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", refuse("socket.connect_ex"))
    for scraper in (scrape, scrape_ufc):
        monkeypatch.setattr(scraper, "time", _NoSleep())


@pytest.fixture
def one_soup():
    """one_soup("one-friday-fights-181") -> BeautifulSoup of the saved page."""
    return lambda slug: BeautifulSoup(load_one_html(slug), "html.parser")


@pytest.fixture
def espn_event():
    """espn_event("20261212") -> the one UFC event in that scoreboard."""
    return lambda key: load_espn(key)["events"][0]


@pytest.fixture
def one_today(monkeypatch):
    """one_today("2026-12-14") makes scraper/scrape.py believe it's that day,
    10:00 UTC (when the daily run is due). one_today("2026-12-14T18:30") sets
    the time of day too — the scraper times the marks it puts on bouts that
    have left their card."""
    real = scrape.date
    real_datetime = scrape.datetime

    def pin(iso: str):
        moment = real_datetime.fromisoformat(iso if "T" in iso else iso + "T10:00").replace(tzinfo=scrape.timezone.utc)
        fixed = moment.date()

        class PinnedDate(real):
            @classmethod
            def today(cls):
                return cls(fixed.year, fixed.month, fixed.day)

        monkeypatch.setattr(scrape, "date", PinnedDate)
        monkeypatch.setattr(scrape, "utc_now", lambda: moment)
    return pin


@pytest.fixture
def ufc_now(monkeypatch):
    """ufc_now("2026-12-14T02:00:00+00:00") pins scraper/scrape_ufc.py's clock."""
    real = scrape_ufc.datetime

    def pin(iso: str):
        fixed = real.fromisoformat(iso)

        class PinnedDatetime(real):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat(fixed.isoformat()).astimezone(tz)

        monkeypatch.setattr(scrape_ufc, "datetime", PinnedDatetime)
    return pin


@pytest.fixture
def parse_one(one_soup, one_today):
    """parse_one(slug, today="2026-12-14") -> scrape.parse_event() of the saved page."""
    def run(slug: str, today: str = "2026-12-14"):
        one_today(today)
        return scrape.parse_event(one_soup(slug), ONE_URL.format(slug=slug))
    return run


@pytest.fixture
def parse_ufc(espn_event, ufc_now):
    """parse_ufc("20261212") -> scrape_ufc.parse_event() of the saved scoreboard."""
    def run(key: str, now: str = "2026-12-14T02:00:00+00:00"):
        ufc_now(now)
        return scrape_ufc.parse_event(espn_event(key))
    return run
