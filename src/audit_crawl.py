# -*- coding: utf-8 -*-
"""
Audit a URL manifest (e.g. pdf_urls_before_2025.json) against pdfs/ and inbox/raw/
and write a persistent crawl error log to logs/crawl_errors.log and logs/crawl_errors.csv.
"""
from __future__ import annotations
import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from .config import RAW_DIR
from .crawl import _sanitize_filename_from_url
from .utils import ensure_dir


def audit_manifest(
    urls_file: Path | str,
    pdf_dir: Path | str = "pdfs",
    raw_dir: Path | str = RAW_DIR,
    log_path: Path | str = "logs/crawl_errors.log",
    only_up_to_frontier: bool = True,
) -> Dict[str, int]:
    urls = json.loads(Path(urls_file).read_text(encoding="utf-8"))
    p_dir = Path(pdf_dir)
    r_dir = Path(raw_dir)
    out_log = Path(log_path)
    out_csv = out_log.with_suffix(".csv")
    ensure_dir(out_log.parent)

    max_dl_idx = len(urls)
    if only_up_to_frontier:
        max_dl_idx = 0
        for idx, url in enumerate(urls, start=1):
            if (p_dir / _sanitize_filename_from_url(url)).exists():
                max_dl_idx = idx

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows: List[Dict[str, str]] = []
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
    }

    for idx, url in enumerate(urls[:max_dl_idx], start=1):
        fname = _sanitize_filename_from_url(url)
        p = p_dir / fname
        t = r_dir / f"{p.stem}.txt"

        if not p.exists():
            counts["download_failed_or_missing"] += 1
            reason = "PDF missing (download failed — likely 404/URL-encoding mismatch on %C3%AB/%C3%A7 or server error)"
            rows.append({
                "index": str(idx),
                "timestamp": ts,
                "stage": "download",
                "error_type": "missing_pdf",
                "filename": fname,
                "url": url,
                "detail": reason,
            })
            continue

        sz = p.stat().st_size
        if sz == 0:
            counts["zero_byte_pdf"] += 1
            rows.append({
                "index": str(idx),
                "timestamp": ts,
                "stage": "download",
                "error_type": "zero_byte_pdf",
                "filename": fname,
                "url": url,
                "detail": "Downloaded PDF file is 0 bytes (incomplete or interrupted download).",
            })
            continue

        with p.open("rb") as f:
            hdr = f.read(5)
        if hdr != b"%PDF-":
            counts["invalid_pdf_header"] += 1
            rows.append({
                "index": str(idx),
                "timestamp": ts,
                "stage": "download",
                "error_type": "invalid_pdf_header",
                "filename": fname,
                "url": url,
                "detail": f"File does not start with %PDF- (header={hdr!r}, size={sz} bytes).",
            })
            continue

        if not t.exists():
            counts["missing_raw_txt"] += 1
            rows.append({
                "index": str(idx),
                "timestamp": ts,
                "stage": "extract",
                "error_type": "missing_txt",
                "filename": fname,
                "url": url,
                "detail": f"PDF exists ({sz} bytes) but extracted text file {t.name} is missing.",
            })
            continue

        txt = t.read_text(encoding="utf-8", errors="ignore").strip()
        if len(txt) < 50:
            counts["empty_or_scanned_txt"] += 1
            rows.append({
                "index": str(idx),
                "timestamp": ts,
                "stage": "extract",
                "error_type": "empty_text_or_scan",
                "filename": fname,
                "url": url,
                "detail": f"Extracted raw text has only {len(txt)} chars (likely scanned image PDF requiring OCR).",
            })
            continue

        counts["ok"] += 1

    # Write human-readable log
    with out_log.open("w", encoding="utf-8") as lf:
        lf.write(f"=== ParlaMint-AL Crawl Error Audit ({ts}) ===\n")
        lf.write(f"Manifest: {urls_file}\n")
        for k, v in counts.items():
            lf.write(f"  {k}: {v}\n")
        lf.write("\n--- Detailed Errors ---\n")
        for r in rows:
            lf.write(
                f"#{r['index']} [{r['stage'].upper()}] [{r['error_type']}] "
                f"file={r['filename']} | url={r['url']} | {r['detail']}\n"
            )

    # Write CSV log
    fieldnames = ["index", "timestamp", "stage", "error_type", "filename", "url", "detail"]
    with out_csv.open("w", newline="", encoding="utf-8") as cf:
        writer = csv.DictWriter(cf, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"[OK] Wrote crawl error logs -> {out_log} and {out_csv}")
    print(json.dumps(counts, indent=2))
    return counts


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit crawled PDFs/TXTs against URL manifest and generate error logs")
    ap.add_argument("--urls", default="pdf_urls_before_2025.json", help="URL manifest JSON file")
    ap.add_argument("--pdf_dir", default="pdfs", help="Directory containing downloaded PDFs")
    ap.add_argument("--raw_dir", default=RAW_DIR, help="Directory containing extracted raw TXT files")
    ap.add_argument("--log_out", default="logs/crawl_errors.log", help="Output .log file path (also writes .csv)")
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
