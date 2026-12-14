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
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scraper", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import scrape  # noqa: E402
import scrape_ufc  # noqa: E402
from saved import ONE_URL, load_espn, load_one_html  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """A unit test that reaches for the network is a broken test — fail loudly
    instead of quietly calling onefc.com / ESPN / Supabase."""
    def refuse(*args, **kwargs):
        raise RuntimeError("unit tests must not use the network")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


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
    """one_today("2026-12-14") makes scraper/scrape.py believe it's that day."""
    real = scrape.date

    def pin(iso: str):
        fixed = real.fromisoformat(iso)

        class PinnedDate(real):
            @classmethod
            def today(cls):
                return cls(fixed.year, fixed.month, fixed.day)

        monkeypatch.setattr(scrape, "date", PinnedDate)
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
