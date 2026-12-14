# Test fixtures

Real pages, saved once on **2026-12-14** and never fetched again by the tests.
`python -m pytest tests/unit -q` reads them offline. They are data, not code.

The folder name starts with an underscore on purpose. pickafight.now is GitHub
Pages built from the repo root, and Pages (Jekyll) skips folders whose name
starts with `_`, so these copies of other sites' pages are not served from our
domain. Don't rename it to `fixtures`, and don't add a `.nojekyll` file to the
repo without moving these first (`tests/unit/test_fixtures.py` checks both).

## ONE Championship (onefc.com event pages)

| File | Page | State when saved |
| --- | --- | --- |
| `one_one-friday-fights-181.html` | `https://www.onefc.com/events/one-friday-fights-181/` | finished 2026-12-04, 13 bouts, one **No Contest** (Kumanthong Jitmuangnon v Berkbarn Lookmuangpet) |
| `one_one-friday-fights-182.html` | `https://www.onefc.com/events/one-friday-fights-182/` | finished 2026-12-11, 14 bouts, all with a winner |
| `one_one-samurai-6.html` | `https://www.onefc.com/events/one-samurai-6/` | finished 2026-12-02, 7 bouts, one catchweight ("105 LBS Kickboxing") |
| `one_one-friday-fights-183.html` | `https://www.onefc.com/events/one-friday-fights-183/` | upcoming 2026-12-18, 14 bouts, one catchweight ("102 LBS Muay Thai") |
| `one_onefightnight50.html` | `https://www.onefc.com/events/onefightnight50/` | upcoming 2026-12-19, 9 bouts |

These are **trimmed** to keep the repo small (85–170 KB each instead of
175–290 KB). `tests/trim_onefc_fixture.py` removed only:

- `<script>` blocks, except `type="application/ld+json"` (kept: it holds the event's start time)
- `<style>`, `<svg>`, `<noscript>`
- HTML comments

Everything else is byte for byte what the site served, including the bout
blocks (`<div class="event-matchup">` with `.title`, `a.face.face1` /
`a.face.face2`, `.sticker`, and the names in `.stats`). Before the originals
were discarded, each trimmed page was checked to parse to exactly the same
result as its original with `scraper/scrape.py`, and to have the same tags,
attributes and text once the removed elements are taken out of the original.

`<template>` elements are kept on purpose. Python's `html.parser` reads into
them like any other element, and two kinds matter to a parser:

- `<template id="events-upcoming">` (the main menu's "upcoming events" strip)
  holds the artwork of the next two events, 7 date codes each. So every page
  carries date codes of events other than its own, and on four of the five
  pages the first `<img>` with a date code belongs to another event. The
  page's own code appears 16 times (23 when the page is itself one of the two
  upcoming events).
- `<template id="matchup-…">` inside each finished bout's block holds an
  Instagram embed: links and text that are not fighters.

To add a page: save it, then

    python tests/trim_onefc_fixture.py saved_page.html tests/_fixtures/one_<slug>.html

(it refuses to write if the trimmed page doesn't match the original), and add
its bouts to `tests/unit/truth_one.py`.

## UFC (ESPN scoreboard JSON)

Stored exactly as received from
`https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard`.

| File | Request | Content |
| --- | --- | --- |
| `espn_calendar.json` | no parameters | the 2026 calendar (53 entries, 42 of them UFC cards; none after UFC 335) |
| `espn_20261114.json` | `?dates=20261114` | UFC 334: Gane vs. Hokit, finished. Bout 401922640 (Medić v Holland) went three full rounds with **no winner** |
| `espn_20261205.json` | `?dates=20261205` | UFC Fight Night: Adesanya vs Kopylov, finished |
| `espn_20261212.json` | `?dates=20261212` | UFC 335: Oliveira vs. Lopes, finished. Bout 401937587 (Hooper v Padilla) is completed with **no winner** |
| `espn_20261219.json` | `?dates=20261219` | a day with no card: `"events": []` |

No upcoming UFC card existed when these were saved, so tests that need one
build it from a finished card (see `as_scheduled()` in
`tests/unit/test_scrape_ufc.py`).

## What the pages say

`tests/unit/truth_one.py` and `tests/unit/truth_ufc.py` list every bout on
these pages (names, sides, results). They were read off the pages
independently of the scrapers, and `tests/unit/test_fixtures.py` checks they
still agree with the files here.

## Discord feed (`discord_2026-12-14/`)

Copies of our own three files in `data/` as they were on `main` on
2026-12-14, the day before the Discord feed began remembering posts per
webhook: `events.json`, `ufc_events.json` and `discord_feed_state.json` in
its **old layout** (a plain list of `card:<event title>` /
`results:<event title>` lines). `tests/unit/test_discord_feed.py` uses them
to check that the new feed, on its first run over the old file, posts nothing
the old feed had already posted and leaves out nothing it would still have
posted. The live files in `data/` are rewritten every day, so the tests need
a copy that stands still.
