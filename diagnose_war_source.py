"""
diagnose_war_source.py  -  ONE-OFF diagnostic, not part of the regular pipeline.

Purpose: find out exactly how the Bangladesh Bank press-release listing page links to
individual "Treasury Bills Auctions held on ..." releases, so a real scraper can be written
against the actual page structure instead of guessing. Run this once via the
"WAR Source Diagnostic" workflow (Actions tab -> Run workflow), then paste the full console
output back - nothing here writes to the database or changes anything.

What it does:
  1. Loads the press-release listing page with Playwright (same approach already proven to
     work for the treasury auction results page) and dumps the raw HTML around every
     occurrence of "Treasury Bills Auctions held on", so we can see whatever link, onclick,
     or data-attribute surrounds it - whatever form it actually takes.
  2. Tries a plain `requests` download of one already-known press-release PDF URL (found via
     a web search, not scraped) to check whether PDF files on bb.org.bd are reachable with a
     simple HTTP request, or whether they need a real browser like the HTML pages do.
"""
import re
import requests
from playwright.sync_api import sync_playwright

LISTING_URL = "https://www.bb.org.bd/en/index.php/mediaroom/press_release"
KNOWN_PDF_URL = "https://www.bb.org.bd/mediaroom/press_release/press/pr14437_20261210.pdf"

print("=" * 80)
print("STEP 1: rendering the press-release listing page with Playwright")
print("=" * 80)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(user_agent=(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ))
    try:
        page.goto(LISTING_URL, timeout=60000, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        html = page.content()
        print(f"Page loaded OK. HTML length: {len(html)} characters.")

        matches = list(re.finditer(r"Treasury Bills Auctions held on", html))
        print(f"Found {len(matches)} occurrences of 'Treasury Bills Auctions held on'.\n")

        for i, m in enumerate(matches[:4]):
            start, end = max(0, m.start() - 600), min(len(html), m.end() + 600)
            print(f"----- occurrence {i + 1} (raw HTML context) -----")
            print(html[start:end])
            print()
    except Exception as e:
        print(f"FAILED to load listing page: {e!r}")
    finally:
        browser.close()

print("=" * 80)
print("STEP 2: plain requests download of a known press-release PDF")
print("=" * 80)
try:
    r = requests.get(KNOWN_PDF_URL, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    })
    print(f"Status code: {r.status_code}")
    print(f"Content-Type: {r.headers.get('Content-Type')}")
    print(f"Content length: {len(r.content)} bytes")
    print(f"First 200 bytes: {r.content[:200]!r}")
except Exception as e:
    print(f"FAILED to download PDF: {e!r}")

print("=" * 80)
print("DIAGNOSTIC COMPLETE - paste everything above back to Claude")
print("=" * 80)
