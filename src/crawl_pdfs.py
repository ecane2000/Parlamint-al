#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Automated PDF URL crawler for parlament.al.
Collects PDF URLs from the official Kuvendi REST API (with full pagination and
date-range filtering such as --before 2025-01-01) and saves them to a JSON manifest.
"""
from __future__ import annotations
import argparse
import json
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Set

import requests

from .config import DEFAULT_CRAWL_FROM_DATE
from .error_logger import DEFAULT_ERROR_LOG, ProcessingErrorLogger
from .utils import guess_date_from_url

OUTPUT_FILE = Path("pdf_urls.json")
BASE_URL = "https://www.parlament.al/procesverbale"
API_URL = "https://kuvendiapi.azurewebsites.net/api/dokumentet"
PROCESVERBALE_TIP_ID = "cc439e41-586a-45b0-a005-a505f6a141a4"


def _extract_iso_date_prefix(raw: Optional[str]) -> str:
    """Return YYYY-MM-DD if raw starts with a plausible ISO date (ignoring 0001-01-01)."""
    if not raw:
        return ""
    m = re.match(r"^((?:19|20)\d{2}-\d{2}-\d{2})", str(raw).strip())
    return m.group(1) if m else ""


def extract_document_date(doc: Dict) -> str:
    """
    Determine the effective ISO date (YYYY-MM-DD) for a Kuvendi API document object.
    Priority:
      1. Explicit sitting date inside FileName (e.g. 'Procesverbal datë 19.12.2024.pdf')
      2. Explicit sitting date inside Url (ignoring leading 18-digit upload timestamp)
      3. API 'Date' / 'date' field (if valid and not '0001-01-01')
      4. API 'DateKrijimi' / 'dateKrijimi' field (upload date)
      5. Leading YYYYMMDD upload timestamp inside Url as last resort
    """
    fn = (doc.get("FileName") or doc.get("fileName") or "").strip()
    u = (doc.get("Url") or doc.get("url") or "").strip()

    d = guess_date_from_url(fn, allow_leading_timestamp=False)
    if d:
        return d

    d = guess_date_from_url(u, allow_leading_timestamp=False)
    if d:
        return d

    d = _extract_iso_date_prefix(doc.get("Date") or doc.get("date"))
    if d:
        return d

    d = _extract_iso_date_prefix(doc.get("DateKrijimi") or doc.get("dateKrijimi"))
    if d:
        return d

    return guess_date_from_url(u, allow_leading_timestamp=True)


def crawl_pdf_urls_api(
    limit: Optional[int] = None,
    structure: Optional[str] = None,
    before_date: Optional[str] = None,
    after_date: Optional[str] = DEFAULT_CRAWL_FROM_DATE,
    until_date: Optional[str] = None,
    page_size: int = 200,
) -> List[str]:
    """
    Fetch PDF URLs directly from the official Kuvendi backend REST API with pagination.

    Args:
        limit: Maximum number of PDFs to collect (None or <= 0 means ALL matching PDFs)
        structure: Optional structural filter (e.g. 'Seancë plenare')
        before_date: Optional exclusive upper date bound YYYY-MM-DD (doc_date < before_date)
        after_date: Optional inclusive lower date bound YYYY-MM-DD (doc_date >= after_date;
                    defaults to '2025-01-01' when before_date is not set)
        until_date: Optional inclusive upper date bound YYYY-MM-DD (doc_date <= until_date;
                    defaults to today's date when before_date is not set)
        page_size: Number of records requested per API page

    Returns:
        Deduplicated list of matching PDF URLs
    """
    if before_date is None and until_date is None:
        until_date = date.today().isoformat()

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "application/json",
    }
    filter_expr = f"tipdokumentid eq {PROCESVERBALE_TIP_ID}"
    if structure:
        filter_expr += f" and strukturedokumentet/any(s: s/strukture/emer eq '{structure}')"

    unlimited = limit is None or limit <= 0
    batch_size = page_size if unlimited else min(page_size, max(limit, 50))
    urls: List[str] = []
    seen_urls: Set[str] = set()
    skip = 0
    total_scanned = 0

    while True:
        params = {
            "$orderby": "datekrijimi desc",
            "$filter": filter_expr,
            "$expand": "strukturedokumentet($expand=strukture)",
            "$top": batch_size,
            "$skip": skip,
        }

        docs = None
        last_err: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                r = requests.get(API_URL, params=params, headers=headers, timeout=30)
                r.raise_for_status()
                docs = r.json()
                break
            except Exception as e:
                last_err = e
                if attempt < 3:
                    time.sleep(1.5 * attempt)

        if docs is None:
            print(f"[WARN] Direct API query failed at $skip={skip}: {last_err}", file=sys.stderr)
            ProcessingErrorLogger(DEFAULT_ERROR_LOG).log(
                stage="crawl_api",
                error_type=type(last_err).__name__ if last_err else "APIError",
                url=f"{API_URL}?$skip={skip}&$top={batch_size}",
                filename="",
                detail=f"Kuvendi REST API query failed at $skip={skip}: {last_err}",
            )
            break

        if not docs:
            break

        total_scanned += len(docs)
        page_upload_dates: List[str] = []

        for d in docs:
            dk = _extract_iso_date_prefix(d.get("DateKrijimi") or d.get("dateKrijimi"))
            if dk:
                page_upload_dates.append(dk)

            u = (d.get("Url") or d.get("url") or "").strip()
            fn = (d.get("FileName") or d.get("fileName") or "Document").strip()
            if not u or "blob.core.windows.net" not in u:
                continue
            if not u.lower().split("?")[0].endswith(".pdf"):
                continue
            if u in seen_urls:
                continue

            doc_date = extract_document_date(d)
            if before_date:
                if not doc_date or doc_date >= before_date:
                    continue
            if until_date:
                if not doc_date or doc_date > until_date:
                    continue
            if after_date:
                if not doc_date or doc_date < after_date:
                    continue

            seen_urls.add(u)
            urls.append(u)
            cap_str = "ALL" if unlimited else str(limit)
            print(f"  [{len(urls)}/{cap_str}] ({doc_date or 'unknown-date'}) Found: {fn}", file=sys.stderr)

            if not unlimited and len(urls) >= limit:
                return urls

        # Early stop when ordered by datekrijimi desc and every item on the page was uploaded before after_date
        if after_date and page_upload_dates and all(dk < after_date for dk in page_upload_dates):
            break

        if len(docs) < batch_size:
            break
        skip += len(docs)

    print(
        f"[*] API scan complete: scanned {total_scanned} Procesverbale records, matched {len(urls)} PDFs"
        + (f" (from {after_date})" if after_date else "")
        + (f" (until {until_date})" if until_date else "")
        + (f" (before {before_date})" if before_date else ""),
        file=sys.stderr,
    )
    return urls


def crawl_pdf_urls_playwright(limit: int = 100, headless: bool = True, timeout: int = 30000) -> List[str]:
    """Fallback crawler using Playwright headless browser."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[WARN] Playwright is not installed for browser fallback.", file=sys.stderr)
        return []

    collected_urls: List[str] = []
    print(f"Starting Playwright crawler (limit={limit}, headless={headless})...", file=sys.stderr)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        )
        page = context.new_page()
        page.set_default_timeout(timeout)

        try:
            page.goto(BASE_URL, wait_until="domcontentloaded")
            for _ in range(3):
                page.evaluate("window.scrollBy(0, 1000)")
                page.wait_for_timeout(500)

            cards = page.query_selector_all(".act-card-wrapper")
            for card in cards:
                if limit and limit > 0 and len(collected_urls) >= limit:
                    break
                try:
                    btn = card.query_selector(".dynamic-button.view-act")
                    if not btn:
                        continue
                    with context.expect_page(timeout=5000) as new_page_info:
                        btn.click()
                    new_page = new_page_info.value
                    new_page.wait_for_load_state("domcontentloaded", timeout=5000)
                    pdf_url = new_page.url
                    if "kuvendiwebfiles.blob.core.windows.net" in pdf_url and pdf_url not in collected_urls:
                        collected_urls.append(pdf_url)
                        print(f"  [{len(collected_urls)}/{limit}] Collected: {pdf_url.split('/')[-1]}", file=sys.stderr)
                    new_page.close()
                except Exception:
                    continue
        except Exception as e:
            print(f"[ERROR] Playwright crawler error: {e}", file=sys.stderr)
        finally:
            browser.close()

    return collected_urls


def crawl_pdf_urls(
    limit: Optional[int] = None,
    headless: bool = True,
    timeout: int = 30000,
    structure: Optional[str] = None,
    before_date: Optional[str] = None,
    after_date: Optional[str] = DEFAULT_CRAWL_FROM_DATE,
    until_date: Optional[str] = None,
    page_size: int = 200,
) -> List[str]:
    """
    Crawl the parliament website/API to collect PDF URLs.
    Defaults to collecting ALL PDFs from 2025-01-01 through today.

    Args:
        limit: Maximum number of PDFs to collect (None or 0 = ALL matching PDFs)
        headless: Run browser in headless mode (if fallback used)
        timeout: Timeout in milliseconds
        structure: Optional structural filter
        before_date: Optional exclusive upper date bound YYYY-MM-DD (doc_date < before_date)
        after_date: Optional inclusive lower date bound YYYY-MM-DD (defaults to '2025-01-01')
        until_date: Optional inclusive upper date bound YYYY-MM-DD (defaults to today when before_date is None)
        page_size: API pagination page size

    Returns:
        List of PDF URLs
    """
    if before_date is None and until_date is None:
        until_date = date.today().isoformat()

    cap_label = "ALL" if (limit is None or limit <= 0) else str(limit)
    date_desc = ""
    if after_date:
        date_desc += f" from {after_date}"
    if until_date:
        date_desc += f" until {until_date}"
    if before_date:
        date_desc += f" before {before_date}"
    print(f"[*] Crawling {cap_label} PDF URLs{date_desc} from {BASE_URL}...", file=sys.stderr)

    urls = crawl_pdf_urls_api(
        limit=limit,
        structure=structure,
        before_date=before_date,
        after_date=after_date,
        until_date=until_date,
        page_size=page_size,
    )
    if urls or before_date or after_date or until_date:
        return urls

    print("[*] Direct API unavailable, falling back to browser crawler...", file=sys.stderr)
    return crawl_pdf_urls_playwright(limit=limit or 100, headless=headless, timeout=timeout)


def save_urls(urls: List[str], output_file: Path = OUTPUT_FILE, merge: bool = False) -> None:
    """Save URLs to JSON file (optionally merging with existing URLs without duplicates)."""
    output_path = Path(output_file)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    final_urls: List[str] = []
    seen: Set[str] = set()
    if merge and output_path.exists():
        try:
            existing = json.loads(output_path.read_text(encoding="utf-8"))
            if isinstance(existing, list):
                for u in existing:
                    if u and u not in seen:
                        seen.add(u)
                        final_urls.append(u)
        except Exception:
            pass
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            final_urls.append(u)

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(final_urls, f, indent=2, ensure_ascii=False)
    print(f"[OK] Saved {len(final_urls)} URLs to {output_path}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="Crawl parliament PDFs and save URLs (default: 2025-01-01 until today)")
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of PDFs to collect (0 = ALL matching PDFs; default: 0)",
    )
    parser.add_argument(
        "--after",
        type=str,
        default=None,
        help=f"Collect PDFs on or after YYYY-MM-DD (default: {DEFAULT_CRAWL_FROM_DATE} when --before is not set)",
    )
    parser.add_argument(
        "--until",
        type=str,
        default=None,
        help="Collect PDFs on or before YYYY-MM-DD (default: today when --before is not set)",
    )
    parser.add_argument(
        "--before",
        type=str,
        default=None,
        help="Collect only PDFs strictly earlier than YYYY-MM-DD (e.g. 2025-01-01)",
    )
    parser.add_argument("--page-size", type=int, default=200, help="REST API pagination page size")
    parser.add_argument("--headless", action="store_true", default=True, help="Run in headless mode")
    parser.add_argument("--no-headless", dest="headless", action="store_false", help="Run with visible browser")
    parser.add_argument("--output", type=str, default=str(OUTPUT_FILE), help="Output JSON file")
    parser.add_argument("--merge", action="store_true", help="Merge into existing output JSON instead of overwriting")
    parser.add_argument("--timeout", type=int, default=30000, help="Timeout in milliseconds")
    parser.add_argument("--structure", type=str, default=None, help="Filter by structure (e.g. 'Seancë plenare')")

    args = parser.parse_args()
    effective_limit = None if args.limit <= 0 else args.limit
    effective_after = args.after if args.after is not None else (None if args.before else DEFAULT_CRAWL_FROM_DATE)
    effective_until = args.until if args.until is not None else (None if args.before else date.today().isoformat())

    urls = crawl_pdf_urls(
        limit=effective_limit,
        headless=args.headless,
        timeout=args.timeout,
        structure=args.structure,
        before_date=args.before,
        after_date=effective_after,
        until_date=effective_until,
        page_size=args.page_size,
    )

    if urls:
        save_urls(urls, Path(args.output), merge=args.merge)
        print(f"\n[SUCCESS] Collected {len(urls)} URLs", file=sys.stderr)
        return 0
    else:
        print("\n[WARN] No URLs were collected", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
