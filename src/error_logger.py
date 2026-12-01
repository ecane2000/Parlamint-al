# -*- coding: utf-8 -*-
"""
Shared append-only error logger for ParlaMint-AL.
Records crawling, extraction, cleaning, TEI conversion, metadata, and audit errors
to both a human-readable .log file and a structured .csv file (default:
logs/crawl_errors.log and logs/crawl_errors.csv) WITHOUT ever overwriting existing entries.
"""
from __future__ import annotations
import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Set, Tuple

DEFAULT_ERROR_LOG = Path("logs/crawl_errors.log")


class ProcessingErrorLogger:
    """Append-only error logger for crawling and all downstream processing stages."""

    CSV_FIELDS = ["index", "timestamp", "stage", "error_type", "filename", "url", "detail"]

    def __init__(self, log_path: Path | str = DEFAULT_ERROR_LOG):
        self.log_path = Path(log_path)
        self.csv_path = self.log_path.with_suffix(".csv")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.count = 0

    def _get_csv_fieldnames(self) -> List[str]:
        """Inspect existing CSV header if present so appended rows always match column layout."""
        if self.csv_path.exists() and self.csv_path.stat().st_size > 0:
            try:
                with self.csv_path.open("r", newline="", encoding="utf-8") as f:
                    reader = csv.reader(f)
                    header = next(reader, None)
                    if header and all(h.strip() for h in header):
                        return header
            except Exception:
                pass
        return list(self.CSV_FIELDS)

    def existing_keys(self) -> Set[Tuple[str, str, str, str]]:
        """Return set of (stage, error_type, filename, url) already recorded in the CSV."""
        keys: Set[Tuple[str, str, str, str]] = set()
        if not self.csv_path.exists() or self.csv_path.stat().st_size == 0:
            return keys
        try:
            with self.csv_path.open("r", newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    keys.add((
                        (row.get("stage") or "").strip(),
                        (row.get("error_type") or "").strip(),
                        (row.get("filename") or "").strip(),
                        (row.get("url") or "").strip(),
                    ))
        except Exception:
            pass
        return keys

    def log_header(self, title: str) -> None:
        """Append a section banner line to the .log file without overwriting prior content."""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(f"\n=== {title} ({ts}) ===\n")

    def log(
        self,
        stage: str,
        error_type: str,
        url: str = "",
        filename: str = "",
        detail: str = "",
        index: str | int = "",
    ) -> None:
        """Append a single error record to both the .log file and the .csv file."""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        idx_str = str(index) if index != "" else ""
        self.count += 1

        prefix = f"#{idx_str} " if idx_str else ""
        line = (
            f"[{ts}] {prefix}[{stage.upper()}] [{error_type}] "
            f"file={filename or '-'} | url={url or '-'} | {detail}\n"
        )
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line)

        fieldnames = self._get_csv_fieldnames()
        write_header = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
        record = {
            "index": idx_str,
            "timestamp": ts,
            "stage": stage,
            "error_type": error_type,
            "filename": filename,
            "url": url,
            "detail": detail,
        }
        row_out = {col: record.get(col, "") for col in fieldnames}

        with self.csv_path.open("a", newline="", encoding="utf-8") as cf:
            writer = csv.DictWriter(cf, fieldnames=fieldnames)
            if write_header:
                writer.writeheader()
            writer.writerow(row_out)


# Backward-compatible alias
CrawlErrorLogger = ProcessingErrorLogger
