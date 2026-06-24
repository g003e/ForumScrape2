"""
Airline Edge Pro — Forum Scanner (v2 — fixed URLs + selectors)
"""

from __future__ import annotations

import datetime
import json
import logging
import re
import time
from typing import Optional

import anthropic
import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

REQUEST_DELAY = 2.0
BATCH_SIZE    = 35

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SIGNAL_PROMPT = """
You are a senior event-driven equity research analyst specialising in airline sector investing.

Analyse the following airline forum posts and identify signals that could be material to investors
in airline stocks (network carriers, ULCCs, regional operators, aircraft lessors).

SIGNAL CATEGORIES (not exhaustive):
  Labor        — TA (Tentative Agreement) leaks, contract vote outcomes, strike authorization,
                 work-to-rule, sick-out campaigns, MEC updates, scope clause, pay negotiations
  Guidance     — CASM-ex commentary, RASM/PRASM trends, capacity (ASM) guidance,
                 load factor trends, fare environment observations, fuel hedging disclosures
  Revenue      — Booking pace, corporate travel demand, ancillary revenue, fare wars
  Corporate    — Management departures, M&A/merger rumors, bankruptcy signals, alliances
  Operational  — Systemic maintenance groundings, safety concerns, IT outages, hub disruptions
  Regulatory   — DOT enforcement, slot awards/losses, bilateral route changes
  Fleet        — Delivery deferrals/cancellations, lessor disputes, unexpected orders
  Internal     — Town halls, all-hands meetings, leaked internal comms, leadership messaging

CLASSIFICATION:
  LEVEL 1: Off-topic, generic complaint, no investor relevance         → IGNORE
  LEVEL 2: Standard service failure, isolated operational issue        → IGNORE
  LEVEL 3: Potentially material — monitor closely, may move stock 1-3%
  LEVEL 4: Likely material — high probability of meaningful stock move (>3%), immediate attention

OUTPUT FORMAT:
Return a raw JSON array only — no markdown fences, no preamble, no explanation.
For each LEVEL 3 or 4 signal:
{
  "alert_level":   "LEVEL 3 or LEVEL 4",
  "carrier":       "Airline name (TICKER if known, e.g. Delta Air Lines (DAL))",
  "category":      "Labor | Guidance | Revenue | Corporate | Operational | Regulatory | Fleet | Internal",
  "headline":      "6-10 word plain-English summary of the signal",
  "signal_quote":  "Exact verbatim passage from the post (max 4 sentences)",
  "author":        "Forum username",
  "post_date":     "Date/time as shown on forum",
  "subforum":      "Forum name › Subforum › Thread title",
  "url":           "Direct URL to the post or thread",
  "insider_terms": ["TA", "MEC", "CASM-ex"],
  "confidence":    3,
  "analyst_note":  "2-3 sentences on investor implications: ASM/CASM/RASM impact, second-order effects."
}

If NO posts meet Level 3 or 4, return exactly: NO_MATERIAL_SIGNAL
"""

# ── Utilities ─────────────────────────────────────────────────────────────────

def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    return s

def _clean(text: Optional[str]) -> str:
    return " ".join((text or "").split())

def _get(session: requests.Session, url: str, timeout: int = 15) -> Optional[BeautifulSoup]:
    try:
        time.sleep(REQUEST_DELAY)
        r = session.get(url, timeout=timeout, allow_redirects=True)
        r.raise_for_status()
        log.info(f"  OK {r.status_code} — {len(r.text):,} bytes — {url}")
        return BeautifulSoup(r.text, "lxml")
    except Exception as e:
        log.warning(f"  FAIL — {url}: {e}")
        return None

def _find_threads(soup: BeautifulSoup, base_url: str) -> list[dict]:
    """
    Try multiple selector strategies to extract thread title + URL.
    Logs which selector matched so we can debug failures.
    """
    strategies = [
        # vBulletin 4 (FlyerTalk, PPRuNe, APC)
        ("vb4-h3",       "h3.threadtitle > a"),
        ("vb4-title",    "a.title"),
        ("vb4-id",       "a[id^='thread_title_']"),
        # phpBB (Airliners.net)
        ("phpbb-topic",  "a.topictitle"),
        ("phpbb-dt",     "dt.topictitle > a"),
        # Generic fallbacks
        ("generic-li",   "li.row a[href*='showthread'], li.row a[href*='viewtopic']"),
        ("generic-td",   "td.col-subject a, td.subject a"),
    ]

    for name, selector in strategies:
        els = soup.select(selector)
        if els:
            log.info(f"  Selector matched [{name}]: {len(els)} threads")
            results = []
            for el in els[:25]:
                href = el.get("href", "")
                if not href.startswith("http"):
                    # Make absolute
                    from urllib.parse import urljoin
                    href = urljoin(base_url, href)
                text = _clean(el.get_text())
                if text and href:
                    results.append({"title": text, "url": href})
            return results

    # Last resort: find all links that look like thread URLs
    log.warning("  No selectors matched — trying URL-pattern fallback")
    thread_links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = _clean(a.get_text())
        if not text or len(text) < 10:
            continue
        if re.search(r'(showthread|viewtopic|t=\d+|/\d+-\w)', href):
            if not href.startswith("http"):
                from urllib.parse import urljoin
                href = urljoin(base_url, href)
            thread_links.append({"title": text, "url": href})
    log.info(f"  URL-pattern fallback found {len(thread_links)} threads")
    return thread_links[:25]

def _enrich(session: requests.Session, post: dict, max_posts: int = 4) -> dict:
    """Fetch the thread page and grab the first few post bodies."""
    soup = _get(session, post["url"])
    if not soup:
        return post
    bodies = soup.select(
        "div.postcontent, div[id^='post_message_'], "
        "div.postbody, div.content, div[class*='post-content'], "
        "div.message-content, div.bbWrapper"
    )
    snippets = [_clean(b.get_text())[:500] for b in bodies[:max_posts] if b.get_text(strip=True)]
    if snippets:
        post["content"] = " || ".join(snippets)
    return post


# ── Scrapers ──────────────────────────────────────────────────────────────────

def scrape_flyertalk(hours: int = 48) -> list[dict]:
    """
    Discover US airline subforums from the FlyerTalk Airlines index,
    then scrape recent threads from each.
    """
    session = _session()
    posts: list[dict] = []

    # Step 1: discover subforum URLs from the index page
    log.info("FlyerTalk — discovering subforums from index")
    index_soup = _get(session, "https://www.flyertalk.com/forum/airlines-mileage-programs-374/")

    # Known-good US airline subforum IDs (verified June 2026)
    known_subforums = [
        ("American Airlines",  "https://www.flyertalk.com/forum/american-airlines-aadvantage-401/"),
        ("Delta Air Lines",    "https://www.flyertalk.com/forum/delta-air-lines-skymiles-402/"),
        ("United Airlines",    "https://www.flyertalk.com/forum/united-airlines-mileageplus-681/"),
        ("Southwest Airlines", "https://www.flyertalk.com/forum/southwest-rapidrewards-451/"),
        ("Alaska Airlines",    "https://www.flyertalk.com/forum/alaska-airlines-mileage-plan-410/"),
        ("JetBlue Airways",    "https://www.flyertalk.com/forum/jetblue-trueblue-435/"),
    ]

    # Also try to discover additional subforums from the index page
    if index_soup:
        discovered = set(url for _, url in known_subforums)
        for a in index_soup.find_all("a", href=True):
            href = a["href"]
            if "/forum/" in href and re.search(r'-\d+/$', href):
                full = href if href.startswith("http") else f"https://www.flyertalk.com{href}"
                text = _clean(a.get_text())
                airline_keywords = ["airlines", "airways", "air lines", "jetblue", "southwest",
                                    "frontier", "spirit", "allegiant", "united", "delta", "american"]
                if any(kw in text.lower() for kw in airline_keywords) and full not in discovered:
                    known_subforums.append((text, full))
                    discovered.add(full)

    for carrier, url in known_subforums:
        log.info(f"FlyerTalk › {carrier} — {url}")
        soup = _get(session, url)
        if not soup:
            continue
        threads = _find_threads(soup, url)
        log.info(f"  Found {len(threads)} threads")
        for t in threads[:15]:
            posts.append({
                "forum":    "FlyerTalk",
                "subforum": f"FlyerTalk › {carrier}",
                "title":    t["title"],
                "url":      t["url"],
                "date":     "Recent",
                "author":   "Multiple",
                "content":  t["title"],
            })

    log.info(f"FlyerTalk: {len(posts)} threads — enriching top 20...")
    enriched = [_enrich(session, p) for p in posts[:20]]
    log.info(f"FlyerTalk: enrichment done")
    return enriched


def scrape_pprune(hours: int = 48) -> list[dict]:
    """
    Scrape PPRuNe. Note: subforum URLs require numeric ID suffix.
    Correct format: /subforum-name-ID/
    """
    session = _session()
    posts: list[dict] = []

    subforums = [
        ("Rumours & News",              "https://www.pprune.org/rumours-news-13/"),
        ("Airlines, Airports & Routes", "https://www.pprune.org/airlines-airports-routes-5/"),
        ("Terms and Endearment",        "https://www.pprune.org/terms-endearment-14/"),
        ("Tech Log",                    "https://www.pprune.org/tech-log-10/"),
    ]

    for sf_name, url in subforums:
        log.info(f"PPRuNe › {sf_name} — {url}")
        soup = _get(session, url)
        if not soup:
            continue
        threads = _find_threads(soup, url)
        log.info(f"  Found {len(threads)} threads")

        # Also grab author/date from the listing
        date_els   = soup.select("span.time, .threadlastpost span")
        author_els = soup.select("span.username, a.bigusername")

        for i, t in enumerate(threads[:20]):
            posts.append({
                "forum":    "PPRuNe",
                "subforum": f"PPRuNe › {sf_name}",
                "title":    t["title"],
                "url":      t["url"],
                "date":     _clean(date_els[i].text) if i < len(date_els) else "Recent",
                "author":   _clean(author_els[i].text) if i < len(author_els) else "Unknown",
                "content":  t["title"],
            })

    log.info(f"PPRuNe: {len(posts)} threads — enriching top 25...")
    enriched = [_enrich(session, p) for p in posts[:25]]
    log.info(f"PPRuNe: enrichment done")
    return enriched


def scrape_airlinersnet(hours: int = 48) -> list[dict]:
    session = _session()
    posts: list[dict] = []

    subforums = [
        ("Civil Aviation",   "https://www.airliners.net/aviation-forums/general_aviation/"),
        ("Trip Reports",     "https://www.airliners.net/aviation-forums/trip_reports/"),
    ]

    for sf_name, url in subforums:
        log.info(f"Airliners.net › {sf_name} — {url}")
        soup = _get(session, url)
        if not soup:
            continue
        threads = _find_threads(soup, url)
        log.info(f"  Found {len(threads)} threads")
        for t in threads[:15]:
            posts.append({
                "forum":    "Airliners.net",
                "subforum": f"Airliners.net › {sf_name}",
                "title":    t["title"],
                "url":      t["url"],
                "date":     "Recent",
                "author":   "Unknown",
                "content":  t["title"],
            })

    log.info(f"Airliners.net: {len(posts)} threads — enriching top 15...")
    enriched = [_enrich(session, p) for p in posts[:15]]
    log.info(f"Airliners.net: enrichment done")
    return enriched


def scrape_apc(hours: int = 48) -> list[dict]:
    """
    Scrape Airline Pilot Central. Correct subforum slugs verified June 2026.
    Individual airline subforums hold the richest labor intelligence.
    """
    session = _session()
    posts: list[dict] = []

    subforums = [
        ("Major (All)",  "https://www.airlinepilotforums.com/major/"),
        ("Delta",        "https://www.airlinepilotforums.com/delta/"),
        ("American",     "https://www.airlinepilotforums.com/american/"),
        ("United",       "https://www.airlinepilotforums.com/united/"),
        ("Southwest",    "https://www.airlinepilotforums.com/southwest/"),
        ("Alaska",       "https://www.airlinepilotforums.com/alaska/"),
        ("JetBlue",      "https://www.airlinepilotforums.com/jetblue/"),
        ("Regional",     "https://www.airlinepilotforums.com/regional/"),
    ]

    for sf_name, url in subforums:
        log.info(f"APC › {sf_name} — {url}")
        soup = _get(session, url)
        if not soup:
            continue
        threads = _find_threads(soup, url)
        log.info(f"  Found {len(threads)} threads")

        date_els   = soup.select("span.time, .threadlastpost span")
        author_els = soup.select("span.username, a.username")

        for i, t in enumerate(threads[:15]):
            posts.append({
                "forum":    "Airline Pilot Central",
                "subforum": f"APC › {sf_name}",
                "title":    t["title"],
                "url":      t["url"],
                "date":     _clean(date_els[i].text) if i < len(date_els) else "Recent",
                "author":   _clean(author_els[i].text) if i < len(author_els) else "Unknown",
                "content":  t["title"],
            })

    log.info(f"APC: {len(posts)} threads — enriching top 30...")
    enriched = [_enrich(session, p) for p in posts[:30]]
    log.info(f"APC: enrichment done")
    return enriched


# ── Signal Analysis ───────────────────────────────────────────────────────────

def _clean_json(raw: str) -> str:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"\s*```\s*$",       "", raw, flags=re.MULTILINE)
    return raw.strip()


def analyze_signals(posts: list[dict], api_key: str) -> list[dict]:
    if not posts:
        return []

    client  = anthropic.Anthropic(api_key=api_key)
    payload = "\n".join(
        f"--- POST {i} ---\n"
        f"Forum/Subforum: {p.get('subforum','')}\n"
        f"Thread: {p.get('title','')}\n"
        f"Author: {p.get('author','Unknown')}\n"
        f"Date: {p.get('date','Unknown')}\n"
        f"URL: {p.get('url','')}\n"
        f"Content: {p.get('content','')[:1200]}\n"
        for i, p in enumerate(posts, 1)
    )

    for attempt in range(1, 4):
        try:
            resp = client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=4096,
                system=SIGNAL_PROMPT,
                messages=[{"role": "user", "content": f"Analyse these forum posts:\n\n{payload}"}],
            )
            raw = resp.content[0].text.strip()
            if "NO_MATERIAL_SIGNAL" in raw:
                return []
            parsed = json.loads(_clean_json(raw))
            return parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError as e:
            log.warning(f"Attempt {attempt}: JSON parse error — {e}")
            if attempt == 3:
                return []
            time.sleep(2 * attempt)
        except anthropic.APIStatusError as e:
            log.error(f"Claude API error {e.status_code}: {e.message}")
            return []
    return []


# ── Orchestrator ──────────────────────────────────────────────────────────────

FORUM_SCRAPERS = {
    "FlyerTalk":             scrape_flyertalk,
    "PPRuNe":                scrape_pprune,
    "Airliners.net":         scrape_airlinersnet,
    "Airline Pilot Central": scrape_apc,
}


def _assign_forum(signal: dict) -> str:
    url = signal.get("url", "").lower()
    sf  = signal.get("subforum", "").lower()
    if "flyertalk" in url or "flyertalk" in sf:
        return "FlyerTalk"
    if "pprune" in url or "pprune" in sf:
        return "PPRuNe"
    if "airliners" in url or "airliners" in sf:
        return "Airliners.net"
    if "airlinepilot" in url or "apc" in sf:
        return "Airline Pilot Central"
    return "PPRuNe"


def run_full_scan(api_key: str, hours: int = 48) -> dict:
    t0 = datetime.datetime.utcnow()
    log.info("=" * 60)
    log.info("Airline Edge Pro — scan started")

    all_posts:  list[dict] = []
    post_counts: dict      = {}

    for name, fn in FORUM_SCRAPERS.items():
        try:
            fp = fn(hours=hours)
            post_counts[name] = len(fp)
            all_posts.extend(fp)
            log.info(f"{name}: {len(fp)} posts collected")
        except Exception as e:
            log.error(f"Scraper error [{name}]: {e}")
            post_counts[name] = 0

    log.info(f"Total posts: {len(all_posts)} — sending to Claude in batches of {BATCH_SIZE}")

    all_signals: list[dict] = []
    for i in range(0, len(all_posts), BATCH_SIZE):
        batch   = all_posts[i : i + BATCH_SIZE]
        signals = analyze_signals(batch, api_key)
        all_signals.extend(signals)
        log.info(f"Batch {i//BATCH_SIZE+1}: {len(signals)} signals")
        if i + BATCH_SIZE < len(all_posts):
            time.sleep(1)

    by_forum: dict = {k: [] for k in FORUM_SCRAPERS}
    for sig in all_signals:
        by_forum.setdefault(_assign_forum(sig), []).append(sig)

    elapsed = round((datetime.datetime.utcnow() - t0).total_seconds(), 1)
    log.info(f"Scan complete: {len(all_signals)} signals in {elapsed}s")

    return {
        "scan_id":          t0.strftime("%Y%m%d_%H%M%S"),
        "scan_timestamp":   t0.isoformat() + "Z",
        "scan_duration_s":  elapsed,
        "hours_covered":    hours,
        "posts_scraped":    post_counts,
        "total_signals":    len(all_signals),
        "signals_by_forum": by_forum,
    }
