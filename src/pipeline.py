# -*- coding: utf-8 -*-
"""
End-to-End Orchestration Pipeline for ParlaMint-AL conforming to ParlaMint 5.0
and the ParlaMint-AL Metadata Collection and Validation Guide:
Coordinates source acquisition, cleaning, working register & metadata collection,
M1/M2 membership inference, segmentation, speaker disambiguation, taxonomies generation,
TEI encoding, root corpus generation, speech metadata TSV export, and release validation.

Stages:
  --stage tei    : Clean text -> Segment -> Resolve speakers -> out/TEI/plain/YYYY/*.xml & speech_metadata_export.tsv
  --stage lists  : Reconstruct working register -> out/TEI/ParlaMint-AL-listPerson.xml & listOrg.xml & taxonomies
  --stage root   : Generate/refresh out/TEI/ParlaMint-AL.xml master corpus file & run validation suite
  --stage ana    : Annotate out/TEI/plain/YYYY/*.xml -> out/TEI/ana/YYYY/*.ana.xml & ParlaMint-AL.ana.xml
  --stage all    : Run lists -> tei -> root -> validate -> (optional) ana
"""
from __future__ import annotations
import argparse
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

from .config import (
    PROJECT_ROOT,
    RAW_DIR,
    CLEANED_DIR,
    OUT_TEI_DIR,
    PLAIN_DIR,
    ANA_DIR,
    METADATA_DIR,
    DOCUMENTS_CSV,
    PERSONS_CSV,
    AFFILIATIONS_CSV,
    ORGS_CSV,
    PATH_INBOX_RAW,
    PATH_INBOX_CLEANED,
    PDF_URLS,
    DEFAULT_CRAWL_FROM_DATE,
    COUNTRY_CODE,
    LANGUAGE_CODE,
)
from .utils import (
    ensure_dir,
    read_text,
    guess_date_from_url,
    filename_stem_from_url,
)
from .crawl import crawl_urls, crawl_to_txt
from .error_logger import DEFAULT_ERROR_LOG, ProcessingErrorLogger
from .extract import clean_folder, extract_header_block
from .segment import segment_document
from .collect_metadata import reconstruct_all_metadata
from .metadata import (
    DocumentMetadata,
    load_metadata_table,
    get_document_metadata,
    make_document_id,
)
from .person_org_metadata import (
    load_persons_csv,
    load_affiliations_csv,
    load_orgs_csv,
    load_org_relations_csv,
    write_listPerson,
    write_listOrg,
)
from .taxonomies import write_all_taxonomies
from .resolve_speakers import (
    load_aliases_csv,
    _build_name_index,
    resolve_speeches,
    write_unresolved_report,
    write_speech_metadata_tsv,
)
from .tei import segmented_to_tei
from .build_root import write_root_corpus_file
from .update_root_includes import update_parlamint_root, update_parlamint_ana_root
from .validate_metadata import run_all_validations


def build_url_index(urls: Optional[List[str]] = None) -> Dict[str, str]:
    """Build a mapping from filename stem to source URL."""
    target_urls = urls if urls is not None else PDF_URLS
    index: Dict[str, str] = {}
    for u in target_urls:
        if u and not u.startswith("#"):
            stem = filename_stem_from_url(u)
            index[stem] = u
    return index


def convert_inbox_to_tei(
    inbox_root: Path | str,
    out_root: Path | str,
    metadata_dir: Path | str = METADATA_DIR,
    country_code: str = COUNTRY_CODE,
    years_filter: Optional[List[str]] = None,
    error_log: Path | str | None = DEFAULT_ERROR_LOG,
) -> List[Path]:
    """
    Stage 'tei':
    Read cleaned transcripts in inbox_root, segment into sitting and speech turns,
    resolve speaker entities against persons.csv/affiliations.csv/org_relations.csv,
    serialize to out_root/plain/YYYY/*.xml, and export speech_metadata_export.tsv.
    Appends any per-file processing errors to error_log without overwriting existing entries.
    """
    inbox_path = Path(inbox_root)
    out_plain = Path(out_root) / "plain" if not str(out_root).endswith("plain") else Path(out_root)
    err_logger = ProcessingErrorLogger(error_log) if error_log else None
    allowed_years = {y.strip() for y in (years_filter or []) if y.strip()}
    if out_plain.exists():
        for old_xml in out_plain.rglob("*.xml"):
            if not allowed_years or old_xml.parent.name in allowed_years:
                old_xml.unlink()
    ensure_dir(out_plain)

    meta_path = Path(metadata_dir)
    docs_csv = meta_path / "documents.csv" if not meta_path.is_file() else meta_path
    persons_csv = meta_path / "persons.csv"
    affs_csv = meta_path / "affiliations.csv"
    orgs_csv = meta_path / "orgs.csv"
    org_rels_csv = meta_path / "org_relations.csv"
    aliases_csv = meta_path / "aliases.csv"

    # Load metadata layers
    doc_table = load_metadata_table(docs_csv) if docs_csv.exists() else {}
    url_index = build_url_index()
    persons = load_persons_csv(persons_csv) if persons_csv.exists() else {}
    if affs_csv.exists() and persons:
        load_affiliations_csv(affs_csv, persons)
    orgs = load_orgs_csv(orgs_csv) if orgs_csv.exists() else {}
    org_relations = load_org_relations_csv(org_rels_csv) if org_rels_csv.exists() else []
    aliases = load_aliases_csv(aliases_csv) if aliases_csv.exists() else {}
    name_index = _build_name_index(persons, aliases=aliases)

    generated_files: List[Path] = []
    unresolved_all = {}
    speech_tsv_rows: List[Dict[str, str]] = []

    txt_files = sorted(inbox_path.glob("*.txt"))
    if not txt_files:
        print(f"[WARN] No .txt files found in {inbox_path}")
        return generated_files

    date_seen_fallback: Dict[str, int] = {}
    used_doc_ids: set[str] = set()

    for txt_file in txt_files:
        stem = txt_file.stem
        source_url = url_index.get(stem, "")
        try:
            text = read_text(txt_file)
            if not text.strip():
                print(f"[WARN] Skipping empty cleaned transcript: {txt_file.name}")
                if err_logger is not None:
                    err_logger.log(
                        stage="tei",
                        error_type="empty_transcript",
                        url=source_url,
                        filename=txt_file.name,
                        detail="Cleaned transcript file is empty; skipped TEI XML generation.",
                    )
                continue

            hdr_info = extract_header_block(text)
            doc_date = hdr_info.get("date") or guess_date_from_url(stem) or "2025-01-01"

            meta = get_document_metadata(stem, url_index=url_index, metadata_table=doc_table)
            if not meta.date or meta.date == "2025-01-01":
                meta.date = doc_date

            year = meta.date[:4]
            if len(year) != 4 or not year.isdigit():
                raise ValueError(f"Invalid document date for TEI output: {meta.date!r}")
            if allowed_years and year not in allowed_years:
                continue

            if not meta.doc_id or "0000" in meta.doc_id or "2025-01-01" in meta.doc_id or meta.doc_id in used_doc_ids:
                date_seen_fallback[meta.date] = date_seen_fallback.get(meta.date, 0) + 1
                idx = date_seen_fallback[meta.date]
                cand_id = make_document_id(country_code, meta.date, index=idx if idx > 1 else 0)
                while cand_id in used_doc_ids:
                    date_seen_fallback[meta.date] += 1
                    cand_id = make_document_id(country_code, meta.date, index=date_seen_fallback[meta.date])
                meta.doc_id = cand_id
            used_doc_ids.add(meta.doc_id)
            if hdr_info.get("chair_name") and not meta.chair_name:
                meta.chair_name = hdr_info["chair_name"]
                meta.chair_role = hdr_info.get("chair_role")

            # Segment document
            sitting = segment_document(text, doc_id=meta.doc_id, date=meta.date)
            if not sitting.speeches and err_logger is not None:
                err_logger.log(
                    stage="tei",
                    error_type="zero_speeches",
                    url=meta.source_url or source_url,
                    filename=txt_file.name,
                    detail=f"Segmented {meta.doc_id} with 0 detected speeches.",
                )

            # Resolve speakers with date-sensitive affiliations & party status
            resolutions = resolve_speeches(
                sitting.speeches,
                date=meta.date,
                persons=persons,
                sitting_chair_name=meta.chair_name or sitting.chair_name,
                orgs=orgs,
                org_relations=org_relations,
                aliases=aliases,
                name_index=name_index,
            )
            unresolved_all.update(resolutions)

            for sp in sitting.speeches:
                res = resolutions.get(sp.speech_id)
                if not res:
                    continue
                speech_tsv_rows.append({
                    "Speech_ID": sp.speech_id,
                    "Doc_ID": meta.doc_id,
                    "Date": meta.date,
                    "Speaker_ID": res.person_id or "",
                    "Speaker_name": res.speaker_name or res.raw_label or "",
                    "Speaker_role": res.role,
                    "Speaker_MP": "yes" if res.is_mp else "no",
                    "Speaker_minister": "yes" if res.is_minister else "no",
                    "Speaker_party": res.speaker_party or "",
                    "Group_ID": res.group_id or "",
                    "Party_ID": res.party_id or "",
                    "Party_status": res.party_status or "",
                    "Speaker_gender": res.speaker_gender or "",
                    "Speaker_birth": res.speaker_birth or "",
                    "Provenance_basis": res.provenance_basis,
                    "Reliability": res.reliability,
                })

            # Write plain TEI component file
            year_dir = out_plain / year
            ensure_dir(year_dir)
            out_file = year_dir / f"{meta.doc_id}.xml"
            segmented_to_tei(sitting, meta, out_file, resolutions=resolutions)
            generated_files.append(out_file)
            print(f"[OK] TEI component: {txt_file.name} -> {out_file.relative_to(PROJECT_ROOT) if out_file.is_relative_to(PROJECT_ROOT) else out_file}")
        except Exception as e:
            print(f"[ERROR] TEI processing error on {txt_file.name}: {e}")
            if err_logger is not None:
                err_logger.log(
                    stage="tei",
                    error_type=type(e).__name__,
                    url=source_url,
                    filename=txt_file.name,
                    detail=str(e),
                )

    if err_logger is not None and err_logger.count > 0:
        print(f"[WARN] Appended {err_logger.count} TEI processing errors -> {err_logger.log_path} and {err_logger.csv_path}")

    # Write unresolved speakers audit report and v5 speech metadata export
    audit_report = Path(out_root) / "unresolved_speakers_report.csv"
    write_unresolved_report(unresolved_all, audit_report)

    speech_tsv = Path(out_root) / "speech_metadata_export.tsv"
    write_speech_metadata_tsv(speech_tsv_rows, speech_tsv)
    print(f"[OK] Wrote speech metadata TSV ({len(speech_tsv_rows)} speeches) -> {speech_tsv}")

    return generated_files


def build_lists(
    metadata_dir: Path | str = METADATA_DIR,
    out_root: Path | str = OUT_TEI_DIR,
    inbox_dir: Path | str = CLEANED_DIR,
) -> tuple[Path, Path]:
    """
    Stage 'lists':
    Reconstruct working register tables (including M1/M2 inference), load export-eligible
    persons, affiliations, orgs, and org_relations from metadata/, and write:
    - out_root/ParlaMint-AL-listPerson.xml
    - out_root/ParlaMint-AL-listOrg.xml
    - Shared ParlaMint 5.0 taxonomies
    """
    meta_path = Path(metadata_dir)
    out_dir = Path(out_root)
    ensure_dir(out_dir)

    reconstruct_all_metadata(inbox_cleaned_dir=inbox_dir, metadata_dir=meta_path)

    persons_csv = meta_path / "persons.csv"
    affs_csv = meta_path / "affiliations.csv"
    orgs_csv = meta_path / "orgs.csv"
    org_rels_csv = meta_path / "org_relations.csv"

    persons = load_persons_csv(persons_csv)
    if affs_csv.exists() and persons:
        load_affiliations_csv(affs_csv, persons)

    orgs = load_orgs_csv(orgs_csv)
    org_relations = load_org_relations_csv(org_rels_csv) if org_rels_csv.exists() else []

    list_person_path = out_dir / f"ParlaMint-{COUNTRY_CODE}-listPerson.xml"
    list_org_path = out_dir / f"ParlaMint-{COUNTRY_CODE}-listOrg.xml"

    write_listPerson(persons.values(), list_person_path)
    write_listOrg(orgs.values(), list_org_path, org_relations=org_relations)

    written_tax = write_all_taxonomies(out_dir)

    print(f"[OK] Wrote listPerson ({len(persons)} entries) -> {list_person_path}")
    print(f"[OK] Wrote listOrg    ({len(orgs)} entries, {len(org_relations)} relations) -> {list_org_path}")
    print(f"[OK] Wrote {len(written_tax)} shared taxonomies -> {out_dir}")

    return list_person_path, list_org_path


def build_roots(out_root: Path | str = OUT_TEI_DIR) -> Path:
    """
    Stage 'root':
    Create or refresh the master corpus root out_root/ParlaMint-AL.xml.
    """
    out_dir = Path(out_root)
    plain_dir = out_dir / "plain"
    root_xml = out_dir / f"ParlaMint-{COUNTRY_CODE}.xml"

    update_parlamint_root(root_xml, plain_dir, href_prefix="plain/")
    print(f"[OK] Master TEI root refreshed -> {root_xml}")
    return root_xml


def annotate_tei(
    out_root: Path | str = OUT_TEI_DIR,
    annotator: str = "stanza",
) -> None:
    """
    Stage 'ana':
    Linguistically annotate plain TEI files into out_root/ana/YYYY/*.ana.xml
    and update out_root/ParlaMint-AL.ana.xml.
    """
    out_dir = Path(out_root)
    plain_dir = out_dir / "plain"
    ana_dir = out_dir / "ana"
    ensure_dir(ana_dir)

    print(f"[*] Running linguistic annotation with annotator='{annotator}'...")
    plain_files = sorted(plain_dir.rglob("*.xml"))
    if not plain_files:
        print(f"[WARN] No plain TEI files found in {plain_dir} to annotate.")
        return

    if annotator == "udpipe":
        from .annotate_udpipe import annotate_component_udpipe
        for pf in plain_files:
            out_ana_file = ana_dir / pf.relative_to(plain_dir).parent / f"{pf.stem}.ana.xml"
            annotate_component_udpipe(pf, out_ana_file)
            print(f"[OK] UDPipe annotated: {pf.name} -> {out_ana_file.name}")
    else:
        from .annotate_stanza import annotate_component_stanza
        for pf in plain_files:
            out_ana_file = ana_dir / pf.relative_to(plain_dir).parent / f"{pf.stem}.ana.xml"
            annotate_component_stanza(pf, out_ana_file)
            print(f"[OK] Stanza annotated: {pf.name} -> {out_ana_file.name}")

    ana_root = out_dir / f"ParlaMint-{COUNTRY_CODE}.ana.xml"
    update_parlamint_ana_root(ana_root, ana_dir, href_prefix="ana/")
    print(f"[OK] Master annotated TEI root refreshed -> {ana_root}")


def run_pipeline(
    stage: str = "all",
    inbox_dir: Path | str = CLEANED_DIR,
    out_dir: Path | str = OUT_TEI_DIR,
    metadata_dir: Path | str = METADATA_DIR,
    crawl_first: bool = False,
    clean_first: bool = False,
    annotator: str = "stanza",
    with_ana: bool = False,
    limit: Optional[int] = 0,
    before_date: Optional[str] = None,
    after_date: Optional[str] = None,
    until_date: Optional[str] = None,
    years_filter: Optional[List[str]] = None,
    error_log: Path | str | None = DEFAULT_ERROR_LOG,
) -> None:
    """Run the pipeline end-to-end or execute a single stage."""
    inbox_p = Path(inbox_dir)
    out_p = Path(out_dir)
    meta_p = Path(metadata_dir)

    if crawl_first or stage == "crawl":
        if stage != "crawl":
            print(f"[*] Stage: Refreshing Parliamentary Group rosters and deputy CV PDFs into {meta_p}...")
            from .deputy_cv_parser import crawl_and_cache_deputy_cvs
            crawl_and_cache_deputy_cvs(meta_p)
        effective_after = after_date if after_date is not None else (None if before_date else DEFAULT_CRAWL_FROM_DATE)
        effective_until = until_date if until_date is not None else (None if before_date else date.today().isoformat())
        cap_desc = "ALL" if (limit is None or limit <= 0) else str(limit)
        date_desc = ""
        if effective_after:
            date_desc += f" from {effective_after}"
        if effective_until:
            date_desc += f" until {effective_until}"
        if before_date:
            date_desc += f" before {before_date}"
        print(f"[*] Stage: Crawling PDFs (limit={cap_desc}{date_desc}) -> pdfs/, extracting -> {RAW_DIR}, curating -> {CLEANED_DIR}...")
        crawl_to_txt(
            limit=limit,
            before_date=before_date,
            after_date=effective_after,
            until_date=effective_until,
            do_clean=True,
            error_log=error_log,
        )
        if stage == "crawl":
            print("\n[SUCCESS] Crawl, extraction, cleaning, normalization, and curation completed.")
            return

    elif clean_first:
        print(f"[*] Stage: Cleaning raw text files from {PATH_INBOX_RAW} -> {inbox_p}...")
        clean_folder(PATH_INBOX_RAW, inbox_p, error_log=error_log)

    print(f"[*] Executing pipeline stage: '{stage}'")

    if stage in ("lists", "all"):
        if stage == "all":
            print("[*] --- Step 1/3: Reconstructing Working Register & Building listPerson, listOrg XML & Taxonomies ---")
        build_lists(metadata_dir=meta_p, out_root=out_p, inbox_dir=inbox_p)

    if stage in ("tei", "all"):
        if stage == "all":
            print("[*] --- Step 2/3: Generating component TEI plain files & Speech Metadata TSV ---")
        convert_inbox_to_tei(
            inbox_root=inbox_p,
            out_root=out_p,
            metadata_dir=meta_p,
            years_filter=years_filter,
            error_log=error_log,
        )

    if stage in ("root", "all"):
        if stage == "all":
            print("[*] --- Step 3/3: Building master ParlaMint-AL.xml root & Running Guide Validations ---")
        build_roots(out_root=out_p)
        run_all_validations(metadata_dir=meta_p, out_tei_dir=out_p)

    if stage == "ana" or (stage == "all" and with_ana):
        if stage == "all":
            print("[*] --- Step 4/4: Performing linguistic annotation (.ana) ---")
        annotate_tei(out_root=out_p, annotator=annotator)

    print("\n[SUCCESS] Pipeline stage completed successfully.")


def main(argv: Optional[List[str]] = None):
    parser = argparse.ArgumentParser(
        description="ParlaMint-AL Parliamentary Pipeline CLI",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--stage",
        choices=["crawl", "tei", "lists", "root", "ana", "all"],
        default="all",
        help="Pipeline stage to execute",
    )
    parser.add_argument("--crawl", action="store_true", help="Crawl PDFs before running stages")
    parser.add_argument("--after", type=str, default=None, help=f"Crawl PDFs on or after YYYY-MM-DD (default: {DEFAULT_CRAWL_FROM_DATE} when --before is not set)")
    parser.add_argument("--until", type=str, default=None, help="Crawl PDFs on or before YYYY-MM-DD (default: today when --before is not set)")
    parser.add_argument("--before", type=str, default=None, help="Crawl only PDFs strictly earlier than YYYY-MM-DD (e.g. 2025-01-01)")
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of PDFs to crawl (0 = ALL matching PDFs)")
    parser.add_argument("--clean", action="store_true", help="Clean raw transcripts before running stages")
    parser.add_argument("--inbox", type=str, default=CLEANED_DIR, help="Directory containing cleaned transcripts")
    parser.add_argument("--out", type=str, default=OUT_TEI_DIR, help="Output directory for TEI XML files")
    parser.add_argument("--years", type=str, default=None, help="Optional comma-separated years to output in stage 'tei' (e.g. 2025,2026)")
    parser.add_argument("--error_log", type=str, default=str(DEFAULT_ERROR_LOG), help="Append-only error log path (.log and .csv)")
    parser.add_argument("--metadata_dir", type=str, default=METADATA_DIR, help="Directory containing metadata CSV files")
    parser.add_argument("--annotator", choices=["stanza", "udpipe"], default="stanza", help="Annotator for stage 'ana'")
    parser.add_argument("--with_ana", action="store_true", help="Include .ana linguistic annotation when running stage all")

    args = parser.parse_args(argv)
    years_list = [y.strip() for y in args.years.split(",") if y.strip()] if args.years else None

    run_pipeline(
        stage=args.stage,
        inbox_dir=args.inbox,
        out_dir=args.out,
        metadata_dir=args.metadata_dir,
        crawl_first=args.crawl,
        clean_first=args.clean,
        annotator=args.annotator,
        with_ana=args.with_ana,
        limit=args.limit,
        before_date=args.before,
        after_date=args.after,
        until_date=args.until,
        years_filter=years_list,
        error_log=args.error_log,
    )


if __name__ == "__main__":
    main()
