"""Where the saved pages live and how to load them (see tests/fixtures/README.md)."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
ONE_URL = "https://www.onefc.com/events/{slug}/"


def load_one_html(slug: str) -> str:
    """The trimmed onefc.com event page, e.g. load_one_html("one-friday-fights-181")."""
    return (FIXTURES / f"one_{slug}.html").read_text(encoding="utf-8")


def load_espn(key: str) -> dict:
    """An ESPN scoreboard, e.g. load_espn("20261212") or load_espn("calendar").
    A fresh copy each call, so a test can edit it freely."""
    return json.loads((FIXTURES / f"espn_{key}.json").read_text(encoding="utf-8"))
