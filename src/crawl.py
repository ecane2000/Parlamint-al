# -*- coding: utf-8 -*-
"""
Source acquisition layer for ParlaMint-AL:
Download parliamentary proceeding files (PDF/HTML) into pdfs/, extract raw TXT into
inbox/raw/, and optionally clean, normalize, and curate TXT files into inbox/cleaned/.

Usage:
  python -m src.crawl --before 2025-01-01 --limit 0 --pdf_out pdfs --txt_out inbox/raw --cleaned_out inbox/cleaned --clean
"""
from __future__ import annotations
import argparse
import csv
import io
import json
import re
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import requests
from pdfminer.high_level import extract_text
from pdfminer.layout import LAParams

from .config import RAW_DIR, CLEANED_DIR, PDF_URLS, PROJECT_ROOT, DEFAULT_CRAWL_FROM_DATE
from .utils import ensure_dir, read_text, write_text, filename_stem_from_url
from .extract import (
    pdf_to_text as extract_pdf_to_text,
    clean_text,
    clean_folder,
)

DEFAULT_ERROR_LOG = Path("logs/crawl_errors.log")


class CrawlErrorLogger:
    """Append structured crawl/extraction errors to both a human-readable .log and a .csv file."""

    CSV_FIELDS = ["timestamp", "stage", "error_type", "filename", "url", "detail"]

    def __init__(self, log_path: Path | str = DEFAULT_ERROR_LOG):
        self.log_path = Path(log_path)
        self.csv_path = self.log_path.with_suffix(".csv")
        ensure_dir(self.log_path.parent)
        self.count = 0

    def log(
        self,
        stage: str,
        error_type: str,
        url: str = "",
        filename: str = "",
        detail: str = "",
    ) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.count += 1
        line = f"[{ts}] [{stage.upper()}] [{error_type}] file={filename or '-'} | url={url or '-'} | {detail}\n"
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line)

        write_header = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
        with self.csv_path.open("a", newline="", encoding="utf-8") as cf:
            writer = csv.DictWriter(cf, fieldnames=self.CSV_FIELDS)
            if write_header:
                writer.writeheader()
            writer.writerow({
                "timestamp": ts,
                "stage": stage,
                "error_type": error_type,
                "filename": filename,
                "url": url,
                "detail": detail,
            })


def _candidate_download_urls(url: str) -> List[str]:
    """
    Build candidate URL encodings for Azure Blob Storage URLs that may contain spaces,
    pre-encoded UTF-8 sequences (%C3%AB), literal percent signs (%25C3%25AB), or NFD diacritics.
    """
    raw = url.strip()
    parsed = urlsplit(raw)
    decoded_path = unquote(parsed.path)

    variants = [
        # 1. Standard NFC UTF-8 percent-encoding
        quote(unicodedata.normalize("NFC", decoded_path), safe="/"),
        # 2. Raw spaces encoded only (preserving existing %XX sequences as-is)
        parsed.path.replace(" ", "%20"),
        # 3. Literal-percent double-encoding (for blobs stored with literal '%C3%AB' in Azure name)
        quote(parsed.path, safe="/"),
        # 4. NFD decomposed UTF-8 percent-encoding (e.g. e%CC%88 / c%CC%A7)
        quote(unicodedata.normalize("NFD", decoded_path), safe="/"),
    ]
    candidates: List[str] = []
    for p in variants:
        cand = urlunsplit((parsed.scheme, parsed.netloc, p, parsed.query, parsed.fragment))
        if cand not in candidates:
            candidates.append(cand)
    return candidates


def _encode_url(url: str) -> str:
    """Ensure URL paths with spaces or Albanian diacritics are safely percent-encoded."""
    return _candidate_download_urls(url)[0]


def _sanitize_filename_from_url(url: str) -> str:
    raw_name = url.split("/")[-1].split("?")[0]
    decoded = unquote(raw_name)
    name = re.sub(r"[^A-Za-z0-9_.%-]+", "_", decoded).strip("_")
    if not name.lower().endswith(".pdf") and not name.lower().endswith(".html"):
        name += ".pdf"
    return name


def download_file(url: str, out_path: Path, skip_existing: bool = True) -> Path:
    """Download a file from a URL to out_path, trying Azure URL encoding fallbacks on 404."""
    ensure_dir(out_path.parent)
    if skip_existing and out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    last_exc: Optional[Exception] = None
    for cand_url in _candidate_download_urls(url):
        try:
            with requests.get(cand_url, headers=headers, stream=True, timeout=120) as r:
                if r.status_code == 404:
                    last_exc = requests.HTTPError(f"404 Client Error: Not Found for url: {cand_url}", response=r)
                    continue
                r.raise_for_status()
                tmp_path = out_path.with_suffix(out_path.suffix + ".part")
                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        if chunk:
                            f.write(chunk)
                tmp_path.replace(out_path)
                return out_path
        except Exception as e:
            last_exc = e
            if isinstance(e, requests.HTTPError) and e.response is not None and e.response.status_code == 404:
                continue
            break
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Failed to download {url}")


def pdf_bytes_to_text(pdf_bytes: bytes) -> str:
    """Extract plain text from in-memory PDF bytes."""
    try:
        laparams = LAParams(line_margin=1.5, char_margin=2.0, word_margin=0.1)
        with io.BytesIO(pdf_bytes) as stream:
            txt = extract_text(stream, laparams=laparams)
            return txt or ""
    except Exception as e:
        print(f"[WARN] Failed extracting text from PDF stream: {e}")
        return ""


def pdf_to_text(pdf_path: Path) -> str:
    """Extract plain text from a local PDF file (with tuned layout parameters and OCR fallback)."""
    return extract_pdf_to_text(pdf_path)


def download_pdf(url: str, out_dir: Path, skip_existing: bool = True) -> Path:
    """Download PDF to directory and return saved path."""
    fname = _sanitize_filename_from_url(url)
    pdf_path = out_dir / fname
    return download_file(url, pdf_path, skip_existing=skip_existing)


def download_and_extract_raw(
    url: str,
    pdf_dir: Path,
    raw_dir: Path,
    cleaned_dir: Optional[Path] = None,
    skip_existing: bool = True,
    error_logger: Optional[CrawlErrorLogger] = None,
) -> Path:
    """Download PDF into pdf_dir, extract raw text into raw_dir, and optionally clean into cleaned_dir."""
    pdf_path = download_pdf(url, pdf_dir, skip_existing=skip_existing)
    stem = pdf_path.stem
    txt_path = raw_dir / f"{stem}.txt"

    if skip_existing and txt_path.exists() and txt_path.stat().st_size > 0:
        text = read_text(txt_path)
        print(f"[SKIP] Existing raw text reused: {txt_path.name}")
    else:
        text = pdf_to_text(pdf_path)
        write_text(txt_path, text)
        if not text.strip():
            print(f"[WARN] Empty/near-empty text for {pdf_path.name} (possible scan; check OCR).")
            if error_logger is not None:
                error_logger.log(
                    stage="extract",
                    error_type="empty_text_or_scan",
                    url=url,
                    filename=pdf_path.name,
                    detail="Extracted text is empty or near-empty (likely scanned image PDF requiring OCR).",
                )
        else:
            print(f"[OK]   {pdf_path.name} -> {txt_path.name}")

    if cleaned_dir is not None:
        cleaned_path = cleaned_dir / f"{stem}.txt"
        cleaned_txt = clean_text(text)
        write_text(cleaned_path, cleaned_txt)
        print(f"[CLEAN] {txt_path.name} -> {cleaned_path}")

    return txt_path


def crawl_urls(
    urls: Iterable[str],
    pdf_out: str | Path = "pdfs",
    txt_out: str | Path = RAW_DIR,
    cleaned_out: Optional[str | Path] = None,
    skip_existing: bool = True,
    error_log: Optional[str | Path] = DEFAULT_ERROR_LOG,
) -> List[Path]:
    """Crawl a list of URLs, downloading PDFs, saving raw text, logging all errors, and optionally cleaning."""
    pdf_dir = ensure_dir(pdf_out)
    txt_dir = ensure_dir(txt_out)
    clean_dir = ensure_dir(cleaned_out) if cleaned_out else None
    err_logger = CrawlErrorLogger(error_log) if error_log else None
    out_paths: List[Path] = []

    for url in urls:
        url = (url or "").strip()
        if not url or url.startswith("#"):
            continue
        fname = _sanitize_filename_from_url(url)
        try:
            out_paths.append(
                download_and_extract_raw(
                    url,
                    pdf_dir=pdf_dir,
                    raw_dir=txt_dir,
                    cleaned_dir=clean_dir,
                    skip_existing=skip_existing,
                    error_logger=err_logger,
                )
            )
        except Exception as e:
            print(f"[ERROR] Crawl error on {url}: {e}")
            if err_logger is not None:
                err_logger.log(
                    stage="download",
                    error_type=type(e).__name__,
                    url=url,
                    filename=fname,
                    detail=str(e),
                )

    if err_logger is not None and err_logger.count > 0:
        print(f"[WARN] Logged {err_logger.count} crawl/extraction errors -> {err_logger.log_path} and {err_logger.csv_path}")

    return out_paths


def fetch_fresh_pdf_urls(
    limit: Optional[int] = None,
    output_file: Path | str | None = None,
    before_date: Optional[str] = None,
    after_date: Optional[str] = DEFAULT_CRAWL_FROM_DATE,
    until_date: Optional[str] = None,
    structure: Optional[str] = None,
    merge_manifest: bool = True,
) -> List[str]:
    """Fetch PDF URLs from the parliament portal/API (default: 2025-01-01 until today) and save to JSON."""
    from .crawl_pdfs import crawl_pdf_urls, save_urls, OUTPUT_FILE

    effective_limit = None if (limit is None or limit <= 0) else limit
    effective_after = after_date if after_date is not None else (None if before_date else DEFAULT_CRAWL_FROM_DATE)
    effective_until = until_date if until_date is not None else (None if before_date else date.today().isoformat())

    urls = crawl_pdf_urls(
        limit=effective_limit,
        structure=structure,
        before_date=before_date,
        after_date=effective_after,
        until_date=effective_until,
    )
    if urls:
        target_file = Path(output_file) if output_file else PROJECT_ROOT / OUTPUT_FILE
        save_urls(urls, target_file, merge=merge_manifest if output_file is None else False)
    return urls


def crawl_to_txt(
    inbox_root: Path | str | None = None,
    urls: list[str] | None = None,
    do_clean: bool = True,
    limit: int | None = None,
    before_date: Optional[str] = None,
    after_date: Optional[str] = DEFAULT_CRAWL_FROM_DATE,
    until_date: Optional[str] = None,
    structure: Optional[str] = None,
    pdf_out: Path | str | None = None,
    urls_out: Path | str | None = None,
    skip_existing: bool = True,
    error_log: Optional[str | Path] = DEFAULT_ERROR_LOG,
) -> list[Path]:
    """
    Top-level crawl function (default: all PDFs from 2025-01-01 until today):
    1. Crawl & download PDFs -> pdfs/
    2. Extract raw TXT -> inbox/raw/
    3. Clean, normalize, and curate TXT -> inbox/cleaned/
    """
    effective_after = after_date if after_date is not None else (None if before_date else DEFAULT_CRAWL_FROM_DATE)
    effective_until = until_date if until_date is not None else (None if before_date else date.today().isoformat())

    if urls is None:
        fresh_urls = fetch_fresh_pdf_urls(
            limit=limit,
            output_file=urls_out,
            before_date=before_date,
            after_date=effective_after,
            until_date=effective_until,
            structure=structure,
        )
        if before_date or effective_after or effective_until:
            target_urls = fresh_urls
        else:
            target_urls = fresh_urls if fresh_urls else PDF_URLS
    else:
        target_urls = urls

    raw_dir = Path(inbox_root) / "raw" if inbox_root else PROJECT_ROOT / RAW_DIR
    cleaned_dir = (Path(inbox_root) / "cleaned" if inbox_root else PROJECT_ROOT / CLEANED_DIR) if do_clean else None
    pdf_dir = Path(pdf_out) if pdf_out else PROJECT_ROOT / "pdfs"

    paths = crawl_urls(
        target_urls,
        pdf_out=pdf_dir,
        txt_out=raw_dir,
        cleaned_out=cleaned_dir,
        skip_existing=skip_existing,
        error_log=error_log,
    )
    if do_clean and cleaned_dir is not None and raw_dir.exists():
        clean_folder(raw_dir, cleaned_dir, skip_existing=skip_existing)
    return paths


def _load_urls_from_file(path: Path) -> List[str]:
    if not path.exists():
        raise FileNotFoundError(f"URLs file not found: {path}")
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=(
            "Crawl Parliament PDFs (default: 2025-01-01 until today) into pdfs/, "
            "extract raw TXT into inbox/raw/, and curate/normalize TXT into inbox/cleaned/"
        )
    )
    ap.add_argument("--urls", default=None, help="Path to urls.txt or pdf_urls.json (one URL per line or JSON array)")
    ap.add_argument("--urls_out", default=None, help="Optional JSON path to save crawled URL list (default merges into pdf_urls.json)")
    ap.add_argument("--after", default=None, help=f"Crawl files on or after YYYY-MM-DD (default: {DEFAULT_CRAWL_FROM_DATE} when --before is not set)")
    ap.add_argument("--until", default=None, help="Crawl files on or before YYYY-MM-DD (default: today when --before is not set)")
    ap.add_argument("--before", default=None, help="Crawl only files strictly earlier than YYYY-MM-DD (e.g. 2025-01-01)")
    ap.add_argument("--structure", default=None, help="Optional parliamentary body filter (e.g. 'Seancë plenare')")
    ap.add_argument("--limit", type=int, default=0, help="Maximum number of PDFs to crawl (0 = ALL matching PDFs; default: 0)")
    ap.add_argument("--pdf_out", default="pdfs", help="Directory for downloaded PDFs (default: pdfs)")
    ap.add_argument("--txt_out", default=RAW_DIR, help="Directory for raw extracted TXT (default: inbox/raw)")
    ap.add_argument("--cleaned_out", default=CLEANED_DIR, help="Directory for cleaned/normalized/curated TXT (default: inbox/cleaned)")
    ap.add_argument("--clean", action="store_true", default=True, help="Clean, normalize, and curate extracted TXT files into --cleaned_out (default: enabled)")
    ap.add_argument("--no_clean", dest="clean", action="store_false", help="Skip cleaning/normalizing into --cleaned_out")
    ap.add_argument("--error_log", default=str(DEFAULT_ERROR_LOG), help="Path to write error log (.log and .csv)")
    ap.add_argument("--force", action="store_true", help="Re-download, re-extract, and re-clean even if files already exist")
    return ap


def main():
    args = build_arg_parser().parse_args()
    if args.urls:
        u_path = Path(args.urls)
        if u_path.suffix == ".json":
            with open(u_path, "r", encoding="utf-8") as f:
                urls = json.load(f)
        else:
            urls = _load_urls_from_file(u_path)
    else:
        effective_limit = None if args.limit <= 0 else args.limit
        effective_after = args.after if args.after is not None else (None if args.before else DEFAULT_CRAWL_FROM_DATE)
        effective_until = args.until if args.until is not None else (None if args.before else date.today().isoformat())
        urls = fetch_fresh_pdf_urls(
            limit=effective_limit,
            output_file=args.urls_out,
            before_date=args.before,
            after_date=effective_after,
            until_date=effective_until,
            structure=args.structure,
        )
        if not urls and not args.before and not effective_after and not effective_until:
            urls = PDF_URLS

    cleaned_target = args.cleaned_out if args.clean else None
    crawl_urls(
        urls,
        pdf_out=args.pdf_out,
        txt_out=args.txt_out,
        cleaned_out=cleaned_target,
        skip_existing=not args.force,
        error_log=args.error_log,
    )
    if args.clean:
        clean_folder(args.txt_out, args.cleaned_out, skip_existing=not args.force)


if __name__ == "__main__":
    main()
