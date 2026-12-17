#!/usr/bin/env python3
"""
Shrink a saved onefc.com event page so it can live in tests/_fixtures/.

Removes only what no parser reads: <script> blocks (except the
application/ld+json ones, which carry the event's start time), <style>,
<svg>, <noscript> and HTML comments. Everything else is left byte for byte,
so the bout markup (.event-matchup, .face, .sticker, .title) is exactly what
the live site served.

<template> elements are KEPT. html.parser reads straight into them, and they
hold things a parser has to cope with: the "upcoming events" menu
(template#events-upcoming) carries OTHER events' artwork, which is why
scrape.detect_event_date() has to take a vote, and each finished bout block
has an Instagram embed (template#matchup-…) with links that aren't fighters.

Usage: python tests/trim_onefc_fixture.py saved_page.html tests/_fixtures/one_<slug>.html

No network. After writing, it re-reads both files and checks that the
trimmed page still has the same tags, attributes and text as the original
with those elements taken out — and refuses (exit 1) if it doesn't.
"""
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup, Comment

DROP_TAGS = ("script", "style", "svg", "noscript")
_BLOCK = re.compile(
    r"<!--.*?-->|<(%s)\b[^>]*>.*?</\1\s*>" % "|".join(DROP_TAGS),
    re.S | re.I)
_LD_JSON = re.compile(r"""<script\b[^>]*\btype\s*=\s*["']?application/ld\+json""", re.I)


def trim(html: str) -> str:
    def repl(m):
        return m.group(0) if _LD_JSON.match(m.group(0)) else ""
    return _BLOCK.sub(repl, html)


def _is_ld_json(tag) -> bool:
    return tag.name == "script" and (tag.get("type") or "").lower() == "application/ld+json"


def outline(html: str, drop: bool) -> list:
    """Every tag (name + attributes) and every piece of text, in page order.
    With drop=True the elements trim() removes are taken out first, so
    outline(original, True) == outline(trimmed, False) proves nothing else
    was lost or moved."""
    soup = BeautifulSoup(html, "html.parser")
    if drop:
        for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
            c.extract()
        for tag in soup.find_all(DROP_TAGS):
            if not tag.decomposed and not _is_ld_json(tag):
                tag.decompose()
    out = []
    for el in soup.descendants:
        if getattr(el, "name", None):
            out.append((el.name, sorted((k, str(v)) for k, v in el.attrs.items())))
        elif isinstance(el, Comment):
            out.append(("#comment", str(el)))
        elif str(el).strip():
            out.append(("#text", re.sub(r"\s+", " ", str(el)).strip()))
    # Text split in two by a removed element reads as one piece once it's gone
    merged = []
    for item in out:
        if item[0] == "#text" and merged and merged[-1][0] == "#text":
            merged[-1] = ("#text", merged[-1][1] + " " + item[1])
        else:
            merged.append(item)
    return merged


def leftovers(html: str) -> list:
    """Names of anything trim() should have removed but didn't."""
    soup = BeautifulSoup(html, "html.parser")
    found = [t.name for t in soup.find_all(DROP_TAGS) if not _is_ld_json(t)]
    found += ["#comment" for _ in soup.find_all(string=lambda s: isinstance(s, Comment))]
    return found


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    src, dst = Path(argv[0]), Path(argv[1])
    original = src.read_text(encoding="utf-8")
    trimmed = trim(original)
    if leftovers(trimmed) or outline(original, True) != outline(trimmed, False):
        print(f"[!] {src.name}: trimmed page doesn't match the original — not written", file=sys.stderr)
        return 1
    dst.write_text(trimmed, encoding="utf-8")
    print(f"✓ {dst} ({len(original.encode()):,} -> {len(trimmed.encode()):,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
