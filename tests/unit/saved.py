"""Where the saved pages live and how to load them (see tests/_fixtures/README.md)."""
import json
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
# The underscore matters: the site is GitHub Pages built from the repo root,
# and Pages (Jekyll) leaves out folders whose name starts with "_". Without
# it these copies of onefc.com pages would be served from pickafight.now.
FIXTURES = ROOT / "tests" / "_fixtures"
ONE_URL = "https://www.onefc.com/events/{slug}/"


def load_one_html(slug: str) -> str:
    """The trimmed onefc.com event page, e.g. load_one_html("one-friday-fights-181")."""
    return (FIXTURES / f"one_{slug}.html").read_text(encoding="utf-8")


def load_espn(key: str) -> dict:
    """An ESPN scoreboard, e.g. load_espn("20261212") or load_espn("calendar").
    A fresh copy each call, so a test can edit it freely."""
    return json.loads((FIXTURES / f"espn_{key}.json").read_text(encoding="utf-8"))


def one_html_mid_card(slug: str, still_to_come: int) -> str:
    """A finished event's saved page as it looked while the card was going
    on: the first `still_to_come` bouts on the page (the main event is first
    and is fought last) have the empty sticker of a bout with no result yet,
    exactly as every bout on the upcoming pages has."""
    soup = BeautifulSoup(load_one_html(slug), "html.parser")
    for block in soup.select("div.event-matchup")[:still_to_come]:
        for sticker in block.select(".sticker"):
            sticker.clear()
            sticker["class"] = ["sticker"]
    return str(soup)
