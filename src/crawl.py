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
import io
import json
import re
from pathlib import Path
from typing import Iterable, List, Optional
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import requests
from pdfminer.high_level import extract_text
from pdfminer.layout import LAParams

from .config import RAW_DIR, CLEANED_DIR, PDF_URLS, PROJECT_ROOT
from .utils import ensure_dir, read_text, write_text, filename_stem_from_url
from .extract import (
    pdf_to_text as extract_pdf_to_text,
    clean_text,
    clean_folder,
)


def _encode_url(url: str) -> str:
    """Ensure URL paths with spaces or Albanian diacritics are safely percent-encoded."""
    parsed = urlsplit(url.strip())
    path_quoted = quote(unquote(parsed.path), safe="/")
    return urlunsplit((parsed.scheme, parsed.netloc, path_quoted, parsed.query, parsed.fragment))


def _sanitize_filename_from_url(url: str) -> str:
    raw_name = url.split("/")[-1].split("?")[0]
    decoded = unquote(raw_name)
    name = re.sub(r"[^A-Za-z0-9_.%-]+", "_", decoded).strip("_")
    if not name.lower().endswith(".pdf") and not name.lower().endswith(".html"):
        name += ".pdf"
    return name


def download_file(url: str, out_path: Path, skip_existing: bool = True) -> Path:
    """Download a file from a URL to out_path (skipping if already present unless skip_existing=False)."""
    ensure_dir(out_path.parent)
    if skip_existing and out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    safe_url = _encode_url(url)
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
    with requests.get(safe_url, headers=headers, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if chunk:
                    f.write(chunk)
    return out_path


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
) -> List[Path]:
    """Crawl a list of URLs, downloading PDFs, saving raw text, and optionally cleaning/curating."""
    pdf_dir = ensure_dir(pdf_out)
    txt_dir = ensure_dir(txt_out)
    clean_dir = ensure_dir(cleaned_out) if cleaned_out else None
    out_paths: List[Path] = []

    for url in urls:
        url = (url or "").strip()
        if not url or url.startswith("#"):
            continue
        try:
            out_paths.append(
                download_and_extract_raw(
                    url,
                    pdf_dir=pdf_dir,
                    raw_dir=txt_dir,
                    cleaned_dir=clean_dir,
                    skip_existing=skip_existing,
                )
            )
        except Exception as e:
            print(f"[ERROR] Crawl error on {url}: {e}")

    return out_paths


def fetch_fresh_pdf_urls(
    limit: Optional[int] = 100,
    output_file: Path | str | None = None,
    before_date: Optional[str] = None,
    after_date: Optional[str] = None,
    structure: Optional[str] = None,
    merge_manifest: bool = True,
) -> List[str]:
    """Fetch PDF URLs from the parliament portal/API (with optional date bounds) and save to JSON."""
    from .crawl_pdfs import crawl_pdf_urls, save_urls, OUTPUT_FILE

    effective_limit = None if (limit is None or limit <= 0) else limit
    urls = crawl_pdf_urls(
        limit=effective_limit,
        structure=structure,
        before_date=before_date,
        after_date=after_date,
    )
    if urls:
        target_file = Path(output_file) if output_file else PROJECT_ROOT / OUTPUT_FILE
        save_urls(urls, target_file, merge=merge_manifest if output_file is None else False)
    return urls


def crawl_to_txt(
    inbox_root: Path | str | None = None,
    urls: list[str] | None = None,
    do_clean: bool = True,
    limit: int | None = 100,
    before_date: Optional[str] = None,
    after_date: Optional[str] = None,
    structure: Optional[str] = None,
    pdf_out: Path | str | None = None,
    urls_out: Path | str | None = None,
    skip_existing: bool = True,
) -> list[Path]:
    """Top-level crawl function: download PDFs -> pdfs/, extract raw TXT -> inbox/raw/, clean -> inbox/cleaned/."""
    if urls is None:
        fresh_urls = fetch_fresh_pdf_urls(
            limit=limit,
            output_file=urls_out,
            before_date=before_date,
            after_date=after_date,
            structure=structure,
        )
        if before_date or after_date:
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
    )
    if do_clean and cleaned_dir is not None and raw_dir.exists():
        clean_folder(raw_dir, cleaned_dir)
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
        description="Crawl Parliament PDFs into pdfs/, extract raw TXT into inbox/raw, and clean/curate into inbox/cleaned"
    )
    ap.add_argument("--urls", default=None, help="Path to urls.txt or pdf_urls.json (one URL per line or JSON array)")
    ap.add_argument("--urls_out", default=None, help="Optional JSON path to save crawled URL list (default merges into pdf_urls.json)")
    ap.add_argument("--before", default=None, help="Crawl only files strictly earlier than YYYY-MM-DD (e.g. 2025-01-01)")
    ap.add_argument("--after", default=None, help="Crawl only files on or after YYYY-MM-DD (e.g. 2021-09-01)")
    ap.add_argument("--structure", default=None, help="Optional parliamentary body filter (e.g. 'Seancë plenare')")
    ap.add_argument("--limit", type=int, default=100, help="Maximum number of PDFs to crawl (use 0 for ALL matching PDFs)")
    ap.add_argument("--pdf_out", default="pdfs", help="Directory for downloaded PDFs (default: pdfs)")
    ap.add_argument("--txt_out", default=RAW_DIR, help="Directory for raw extracted TXT (default: inbox/raw)")
    ap.add_argument("--cleaned_out", default=CLEANED_DIR, help="Directory for cleaned/normalized/curated TXT (default: inbox/cleaned)")
    ap.add_argument("--clean", action="store_true", help="Clean, normalize, and curate extracted TXT files into --cleaned_out")
    ap.add_argument("--force", action="store_true", help="Re-download and re-extract even if files already exist")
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
        urls = fetch_fresh_pdf_urls(
            limit=effective_limit,
            output_file=args.urls_out,
            before_date=args.before,
            after_date=args.after,
            structure=args.structure,
        )
        if not urls and not args.before and not args.after:
            urls = PDF_URLS

    cleaned_target = args.cleaned_out if args.clean else None
    crawl_urls(
        urls,
        pdf_out=args.pdf_out,
        txt_out=args.txt_out,
        cleaned_out=cleaned_target,
        skip_existing=not args.force,
    )
    if args.clean:
        clean_folder(args.txt_out, args.cleaned_out)


if __name__ == "__main__":
    main()
