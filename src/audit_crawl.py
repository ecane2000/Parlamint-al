# -*- coding: utf-8 -*-
"""
Audit a URL manifest (e.g. pdf_urls_before_2025.json or pdf_urls.json) against
pdfs/ and inbox/raw/ and APPEND any newly discovered crawl/extraction errors to
logs/crawl_errors.log and logs/crawl_errors.csv (never overwriting existing entries).
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from typing import Dict

from .config import RAW_DIR
from .crawl import _sanitize_filename_from_url
from .error_logger import DEFAULT_ERROR_LOG, ProcessingErrorLogger


def audit_manifest(
    urls_file: Path | str,
    pdf_dir: Path | str = "pdfs",
    raw_dir: Path | str = RAW_DIR,
    log_path: Path | str = DEFAULT_ERROR_LOG,
    only_up_to_frontier: bool = True,
) -> Dict[str, int]:
    urls = json.loads(Path(urls_file).read_text(encoding="utf-8"))
    p_dir = Path(pdf_dir)
    r_dir = Path(raw_dir)
    logger = ProcessingErrorLogger(log_path)
    already_logged = logger.existing_keys()

    max_dl_idx = len(urls)
    if only_up_to_frontier:
        max_dl_idx = 0
        for idx, url in enumerate(urls, start=1):
            if (p_dir / _sanitize_filename_from_url(url)).exists():
                max_dl_idx = idx

    counts = {
        "total_urls": len(urls),
        "audited_up_to_index": max_dl_idx,
        "remaining_not_yet_reached": len(urls) - max_dl_idx,
        "ok": 0,
        "download_failed_or_missing": 0,
        "zero_byte_pdf": 0,
        "invalid_pdf_header": 0,
        "missing_raw_txt": 0,
        "empty_or_scanned_txt": 0,
        "newly_appended_errors": 0,
    }

    pending_entries = []
    for idx, url in enumerate(urls[:max_dl_idx], start=1):
        fname = _sanitize_filename_from_url(url)
        p = p_dir / fname
        t = r_dir / f"{p.stem}.txt"

        if not p.exists():
            counts["download_failed_or_missing"] += 1
            pending_entries.append((
                idx,
                "download",
                "missing_pdf",
                fname,
                url,
                "PDF missing (download failed — likely 404/URL-encoding mismatch or server error)",
            ))
            continue

        sz = p.stat().st_size
        if sz == 0:
            counts["zero_byte_pdf"] += 1
            pending_entries.append((
                idx,
                "download",
                "zero_byte_pdf",
                fname,
                url,
                "Downloaded PDF file is 0 bytes (incomplete or interrupted download).",
            ))
            continue

        with p.open("rb") as f:
            hdr = f.read(5)
        if hdr != b"%PDF-":
            counts["invalid_pdf_header"] += 1
            pending_entries.append((
                idx,
                "download",
                "invalid_pdf_header",
                fname,
                url,
                f"File does not start with %PDF- (header={hdr!r}, size={sz} bytes).",
            ))
            continue

        if not t.exists():
            counts["missing_raw_txt"] += 1
            pending_entries.append((
                idx,
                "extract",
                "missing_txt",
                fname,
                url,
                f"PDF exists ({sz} bytes) but extracted text file {t.name} is missing.",
            ))
            continue

        txt = t.read_text(encoding="utf-8", errors="ignore").strip()
        if len(txt) < 50:
            counts["empty_or_scanned_txt"] += 1
            pending_entries.append((
                idx,
                "extract",
                "empty_text_or_scan",
                fname,
                url,
                f"Extracted raw text has only {len(txt)} chars (likely scanned image PDF requiring OCR).",
            ))
            continue

        counts["ok"] += 1

    new_entries = [
        e for e in pending_entries
        if (e[1], e[2], e[3], e[4]) not in already_logged
    ]

    if new_entries:
        logger.log_header(f"ParlaMint-AL Crawl Error Audit Append ({urls_file})")
        for idx, stage, err_type, fname, url, detail in new_entries:
            logger.log(
                stage=stage,
                error_type=err_type,
                url=url,
                filename=fname,
                detail=detail,
                index=idx,
            )
        counts["newly_appended_errors"] = len(new_entries)

    print(f"[OK] Appended {counts['newly_appended_errors']} new error(s) (preserving all existing entries) -> {logger.log_path} and {logger.csv_path}")
    print(json.dumps(counts, indent=2))
    return counts


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit crawled PDFs/TXTs against URL manifest and append new errors to logs")
    ap.add_argument("--urls", default="pdf_urls_before_2025.json", help="URL manifest JSON file")
    ap.add_argument("--pdf_dir", default="pdfs", help="Directory containing downloaded PDFs")
    ap.add_argument("--raw_dir", default=RAW_DIR, help="Directory containing extracted raw TXT files")
    ap.add_argument("--log_out", default=str(DEFAULT_ERROR_LOG), help="Append-only .log file path (also appends to .csv)")
    ap.add_argument("--all", action="store_true", help="Audit all URLs in manifest (not just up to current frontier)")
    args = ap.parse_args()
    audit_manifest(
        urls_file=args.urls,
        pdf_dir=args.pdf_dir,
        raw_dir=args.raw_dir,
        log_path=args.log_out,
        only_up_to_frontier=not args.all,
    )


if __name__ == "__main__":
    main()
