"""
The whole site as search engines and link previews see it: every page the
two builders write (scraper/build_pages.py from templates/, and
scraper/generate_previews.py), built from today's data files into a scratch
folder and read with real parsers (an HTML parser for the page heads, an
XML parser for the sitemap).

What every page needs:
  * <html lang>, a <title>, a description
  * a canonical address: absolute, on the site's own domain, and the
    page's own address
  * og:title / og:description / og:url / og:type / og:image (what Discord,
    WhatsApp and others show for a shared link); og:url = canonical
and the sitemap lists exactly those canonical addresses, each once, and
only pages that exist.
"""
import json
import shutil
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree as etree

import pytest
from bs4 import BeautifulSoup
from xml.etree import ElementTree as etree

import build_pages
import generate_previews as gp
from saved import ROOT

@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    shutil.copytree(ROOT / "data", root / "data", ignore=shutil.ignore_patterns(gp.PAGES_FILE))
    mp = pytest.MonkeyPatch()
    mp.setattr(build_pages, "ROOT", root)
    mp.setattr(build_pages, "TEMPLATES", ROOT / "templates")
    mp.setattr("sys.argv", ["generate_previews.py", "--data", str(root / "data" / "events.json"),
                            str(root / "data" / "ufc_events.json"), "--out", str(root / "previews")])
    build_pages.main()
    gp.main()
    mp.undo()
    return root


def pages(root):
    found = sorted(p.relative_to(root).as_posix() for p in root.glob("*.html"))
    found += sorted(p.relative_to(root).as_posix() for p in (root / "previews").rglob("*.html"))
    return found


def own_address(rel):
    """The address a page should name as its own."""
    if rel == "index.html":
        return gp.BASE
    if rel.endswith("/index.html"):
        return gp.BASE + rel[: -len("index.html")]
    return gp.BASE + rel


def test_every_page_has_a_complete_head(site):
    checked = 0
    for rel in pages(site):
        soup = BeautifulSoup((site / rel).read_text(encoding="utf-8"), "html.parser")
        assert soup.html.get("lang") == "en", rel
        assert soup.title and soup.title.get_text().strip(), rel
        robots = soup.find("meta", attrs={"name": "robots"})
        if robots and "noindex" in robots.get("content", ""):
            continue                                            # the 404 page
        assert soup.find("meta", attrs={"name": "description"}).get("content"), rel
        canonical = soup.find("link", rel="canonical")["href"]
        assert canonical == own_address(rel), rel
        for prop in ("og:title", "og:description", "og:type", "og:image"):
            assert soup.find("meta", property=prop).get("content"), (rel, prop)
        assert soup.find("meta", property="og:url")["content"] == canonical, rel
        assert soup.find("meta", property="og:image")["content"].startswith(gp.BASE), rel
        checked += 1
    assert checked >= 10


def test_the_sitemap_lists_each_indexable_page_once_under_its_canonical_address(site):
    tree = etree.parse(str(site / "sitemap.xml"))
    assert tree.getroot().tag == "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset"
    locs = [e.text for e in tree.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert len(locs) == len(set(locs))
    canonicals = {}
    for rel in pages(site):
        link = BeautifulSoup((site / rel).read_text(encoding="utf-8"), "html.parser").find("link", rel="canonical")
        if link:
            canonicals[link["href"]] = rel
    assert set(locs) == set(canonicals), set(locs) ^ set(canonicals)


def test_the_structured_data_of_every_page_parses(site):
    for rel in pages(site):
        for block in BeautifulSoup((site / rel).read_text(encoding="utf-8"), "html.parser").find_all(
                "script", type="application/ld+json"):
            ld = json.loads(block.string)
            assert ld["@context"] == "https://schema.org", rel
            if ld["@type"] == "SportsEvent":
                assert {"name", "url", "startDate", "eventStatus", "location"} <= set(ld), rel


def test_robots_txt_lets_search_engines_read_the_pages_and_names_the_sitemap(site):
    """GitHub Pages also publishes the repository's own folders; the page
    templates in templates/ are near-copies of the real pages with
    "{{SITE_URL}}" left in them. Search engines are asked to stay out of
    those, and nothing else."""
    robots = RobotFileParser()
    robots.parse((site / "robots.txt").read_text(encoding="utf-8").splitlines())
    assert robots.site_maps() == [gp.BASE + "sitemap.xml"]
    for rel in pages(site) + ["data/events.json", "data/ufc_events.json", "assets/og.png", "manifest.webmanifest", ""]:
        assert robots.can_fetch("Googlebot", gp.BASE + rel), rel
    for rel in ("templates/index.html", "scraper/build_pages.py", "tests/unit/conftest.py", "supabase/setup.sql",
                "SETUP.md", "SETUP.html"):
        assert not robots.can_fetch("Googlebot", gp.BASE + rel), rel
