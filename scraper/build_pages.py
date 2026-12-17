#!/usr/bin/env python3
"""
Build the site's static pages (index, about, contact, privacy, 404) from
templates/ using the IDs in site_config.json, plus manifest.webmanifest,
robots.txt and CNAME.

To change the domain, Google Analytics, AdSense or the affiliate link:
edit site_config.json and commit — the GitHub workflow re-runs this.

Run locally: python scraper/build_pages.py
"""

import html
import json
from pathlib import Path

import site_config

ROOT = site_config.ROOT
TEMPLATES = ROOT / "templates"


def static_fights_html() -> str:
    """Upcoming fights as plain HTML inside #fight-cards. The app replaces it
    on load; search engines and no-JS visitors see real content + links.

    Only what the preview pages also show as on (scraper/generate_previews.py
    writes the pages these links go to, and deletes the ones of bouts that
    are gone): a card with no bout on it right now — off the schedule, or
    called off (scraper/off_card.py) — is not listed at all, bouts that are
    off their card or cancelled are not counted, and the "main event" is the
    first bout that is on the card."""
    import generate_previews as gp  # shared slug/date helpers
    import off_card
    events = []
    for name, promo in (("events.json", "ONE"), ("ufc_events.json", "UFC")):
        p = ROOT / "data" / name
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                for ev in data.get("events", []):
                    ev.setdefault("promotion", data.get("promotion", promo))
                    events.append(ev)
            except Exception:
                pass
    # The addresses the previews give these pages: a card keeps the address
    # it was first published under, also after a rename (see plan_pages in
    # generate_previews.py, which runs after this in the same job and works
    # them out the same way).
    # While data/preview_pages.json is damaged no address is known for sure
    # and no preview page is written: every card links to the list of all
    # previews, and there is no main-event link (see gp.load_pages).
    memory = gp.load_pages(ROOT / "data" / gp.PAGES_FILE)
    frozen = bool(memory.get("unreadable"))
    plan = gp.plan_pages(events, memory)
    # A card in the data files twice under the same source has one preview
    # page, built from its first listing; the other listing is not shown here
    # either (its main event's matchup page is never written).
    upcoming = sorted((e for e in gp.first_listings(events)
                       if e.get("status") != "completed" and off_card.on_the_card(e)),
                      key=lambda e: e.get("date") or "9999")
    if not upcoming:
        return ""
    items = []
    for e in upcoming:
        title = f"{e.get('name','Event')}: {e['subtitle']}" if e.get("subtitle") else e.get("name", "Event")
        on = off_card.on_the_card(e)
        page = "index.html" if frozen else plan["events"][gp.event_source(e)]
        item = (f'<li><a href="previews/{html.escape(page)}">{html.escape(title)}</a> — '
                f'{html.escape(gp.fmt_date(e.get("date","")))} · {len(on)} bout{"s" if len(on) != 1 else ""}.')
        # A matchup page exists only for the bouts the previews feature
        featured = gp.featured_fights(e)
        if featured and not frozen:
            main = featured[0]
            vs = f"{main['fighter_a']['name']} vs {main['fighter_b']['name']}"
            mpage = plan["fights"][gp.bout_key(e, main)]
            item += f' Main event: <a href="previews/{html.escape(mpage)}">{html.escape(vs)} prediction</a>'
        items.append(item + '</li>')
    return ('<div class="static-fights"><h2>Upcoming UFC &amp; ONE Championship fights</h2>'
            '<p>Free fight predictions with fake money — pick winners, methods and rounds.</p>'
            f'<ul>{"".join(items)}</ul><p><a href="previews/index.html">All fight previews &rarr;</a></p></div>')


# Folders of the repository that GitHub Pages publishes too, but that are no
# pages of the site: the page templates (with "{{SITE_URL}}" still in them),
# the scripts, the tests and the database set-up. Search engines are asked
# to stay out of them.
NOT_PAGES = ("templates/", "scraper/", "tests/", "supabase/", "SETUP")


def robots_txt(site_url: str) -> str:
    """robots.txt: everything that is a page may be read, and where the
    sitemap is. (Only works at the top of a domain — on a github.io/<repo>/
    address search engines never look for it there, and nothing breaks.)"""
    from urllib.parse import urlparse
    path = urlparse(site_url).path or "/"
    path = path if path.endswith("/") else path + "/"
    lines = ["# Written by scraper/build_pages.py - edit that, not this file.", "User-agent: *"]
    lines += [f"Disallow: {path}{p}" for p in NOT_PAGES]
    lines += ["", f"Sitemap: {site_url}sitemap.xml", ""]
    return "\n".join(lines)


def main():
    cfg = site_config.load()
    tokens = {
        "{{SITE_URL}}": cfg["site_url"],
        "{{GA_HEAD}}": site_config.analytics_head(cfg),
        "{{ADSENSE_HEAD}}": site_config.adsense_head(cfg),
        "{{AD_TOP}}": site_config.ad_slot(cfg, "adsense_slot_top", "text-align:center;margin:12px 0;min-height:90px;"),
        "{{AD_BOTTOM}}": site_config.ad_slot(cfg, "adsense_slot_bottom", "text-align:center;margin:16px 0;min-height:250px;"),
        # JSON-encoded so the URL is a safe JavaScript string literal
        "{{AFFILIATE_URL_JSON}}": json.dumps(cfg["affiliate_url"]),
        "{{STATIC_FIGHTS}}": static_fights_html(),
        "{{SITE_URL_JSON}}": json.dumps(cfg["site_url"]),
        "{{SOCIAL_HEAD}}": site_config.social_image_tags(cfg),
        "{{DB_JSON}}": json.dumps(site_config.db_api(cfg)),
    }

    for tpl in sorted(TEMPLATES.glob("*.html")):
        page = tpl.read_text(encoding="utf-8")
        for token, value in tokens.items():
            page = page.replace(token, value)
        leftover = [t for t in tokens if t in page]
        if leftover:
            raise SystemExit(f"Unreplaced tokens in {tpl.name}: {leftover}")
        (ROOT / tpl.name).write_text(page, encoding="utf-8")
        print(f"  built {tpl.name}")

    (ROOT / "manifest.webmanifest").write_text(site_config.manifest(cfg), encoding="utf-8")
    (ROOT / "robots.txt").write_text(robots_txt(cfg["site_url"]), encoding="utf-8")

    # GitHub Pages custom domain: a CNAME file holding the bare host name
    host = cfg["site_url"].split("://", 1)[-1].split("/", 1)[0]
    cname = ROOT / "CNAME"
    if host.endswith("github.io"):
        if cname.exists():
            cname.unlink()
    else:
        cname.write_text(host + "\n", encoding="utf-8")
        print(f"  wrote CNAME ({host})")

    features = [k for k, on in [
        ("Google Analytics", cfg["ga_measurement_id"]),
        ("AdSense", cfg["adsense_publisher_id"]),
        ("affiliate button", cfg["affiliate_url"]),
        ("accounts + community database", cfg.get("database_url")),
    ] if on]
    print(f"✓ Pages built for {cfg['site_url']} — on: {', '.join(features) or 'none (no IDs set yet)'}")


if __name__ == "__main__":
    main()
