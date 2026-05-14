"""Command-line entry point for psc-literature-crawler."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from api_support import ApiErrorLogger, CONNECTIVITY_CHECK_MESSAGE, run_connectivity_check
from crossref_client import CrossrefClient
from classification_pipeline import classify_dataset
from dataset_builder import build_text_dataset, build_text_dataset_index, strip_classification_text
from export_excel import build_workbook_sheets, export_workbook
from fulltext_retriever import make_safe_doi_filename, resolve_fulltext_for_records
from keyword_manager import build_keyword_run_plan, enabled_keywords
from merge import merge_by_doi
from openalex_client import OpenAlexClient
from screening import apply_screening
from utils import PROJECT_ROOT, ensure_dir, load_csv_rows, load_yaml_file, timestamp_for_filename, today_iso

VALID_MODES = ("oa-test", "metadata-only", "fulltext", "reclassify-only")
OFFLINE_FIXTURE_METADATA_PATH = PROJECT_ROOT / "tests" / "fixtures" / "oa_test_metadata.csv"
OFFLINE_FIXTURE_FULL_TEXT_DIR = PROJECT_ROOT / "tests" / "fixtures" / "oa_test_full_text"


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="PSC literature crawler")
    parser.add_argument("--mode", choices=VALID_MODES, required=True, help="Execution mode")
    parser.add_argument("--start-date", default=None, help="Optional start date in YYYY-MM-DD format")
    parser.add_argument("--end-date", default=today_iso(), help="Optional end date in YYYY-MM-DD format")
    parser.add_argument("--output-dir", default="output", help="Folder for exported results")
    parser.add_argument("--per-page", type=int, default=None, help="API page size override")
    parser.add_argument("--max-pages", type=int, default=None, help="Maximum cursor pages per journal/keyword query")
    parser.add_argument("--dataset", default=None, help="Existing text dataset CSV for reclassify-only mode")
    parser.add_argument("--classification-rules", default="config/classification_rules.yaml", help="Classification rules YAML path")
    parser.add_argument("--output", default=None, help="Output workbook path for reclassify-only mode or test runs")
    parser.add_argument("--test", action="store_true", help="Run a bounded integration smoke test")
    parser.add_argument("--offline-fixture", action="store_true", help="Run OA-test from local fixtures without network calls")
    return parser.parse_args()


def load_dataset_csv(path: str | Path) -> list[dict[str, Any]]:
    """Load an existing text dataset CSV for reclassification."""
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def run_reclassify_only(dataset_path: str | Path, rule_path: str | Path, output_path: str | Path | None = None) -> Path:
    """Rerun topic/method classification without crawling or full-text retrieval."""
    print("Starting psc-literature-crawler in reclassify-only mode")
    dataset = load_dataset_csv(dataset_path)
    classified_records, classification_log = classify_dataset(dataset, rule_path=rule_path)
    text_dataset_index = build_text_dataset_index(dataset)
    export_records = strip_classification_text(classified_records)
    sheets = build_workbook_sheets(
        records=export_records,
        retrieval_log=[],
        classification_log=classification_log,
        keyword_config=[],
        keyword_update_log=[],
        field_discovery_journals=[],
        coverage_check=[],
        doi_issues=[],
        text_dataset_index=text_dataset_index,
    )
    resolved_output_path = Path(output_path or PROJECT_ROOT / "output" / "reclassified_results.xlsx")
    if not resolved_output_path.is_absolute():
        resolved_output_path = PROJECT_ROOT / resolved_output_path
    exported_path = export_workbook(sheets, resolved_output_path)
    print("Finished reclassify-only mode")
    print(f"Output written to: {exported_path}")
    return exported_path


def load_project_config(mode: str) -> dict[str, Any]:
    """Load project configuration files for the requested mode."""
    config_dir = PROJECT_ROOT / "config"
    if mode == "oa-test":
        journals_path = config_dir / "journals_seed_oa_test.csv"
        keywords_path = config_dir / "keywords_oa_test.yaml"
    else:
        journals_path = config_dir / "journals_seed.csv"
        keywords_path = config_dir / "keywords.yaml"

    journals = load_csv_rows(journals_path)
    keywords = load_yaml_file(keywords_path)
    retrieval = load_yaml_file(config_dir / "retrieval_config.yaml")
    return {
        "journals": journals,
        "keywords": keywords,
        "retrieval": retrieval,
        "journals_path": str(journals_path.relative_to(PROJECT_ROOT)),
        "keywords_path": str(keywords_path.relative_to(PROJECT_ROOT)),
    }


def select_journals(journals: list[dict[str, str]]) -> list[dict[str, str]]:
    """Select enabled journals from the already mode-specific journal config."""
    return [journal for journal in journals if journal.get("enabled", "true").lower() == "true"]


def collect_metadata_records(
    mode: str,
    journals: list[dict[str, str]],
    run_plan: list[dict[str, Any]],
    crossref_client: CrossrefClient,
    openalex_client: OpenAlexClient,
    checkpoint_dir: Path,
    per_page: int | None,
    max_pages: int | None,
) -> list[dict[str, Any]]:
    """Collect metadata records from Crossref and OpenAlex."""
    mode_limits = _mode_api_limits(mode, per_page=per_page, max_pages=max_pages)
    records: list[dict[str, Any]] = []
    records.extend(crossref_client.fetch_works_by_journals(
        journals=journals,
        run_plan=run_plan,
        checkpoint_dir=checkpoint_dir,
        rows_per_page=mode_limits["per_page"],
        max_pages_per_query=mode_limits["max_pages_per_query"],
        max_records_per_journal=mode_limits["max_records_per_journal"],
    ))
    records.extend(openalex_client.fetch_works_by_journals(
        journals=journals,
        run_plan=run_plan,
        checkpoint_dir=checkpoint_dir,
        rows_per_page=mode_limits["per_page"],
        max_pages_per_query=mode_limits["max_pages_per_query"],
        max_records_per_journal=mode_limits["max_records_per_journal"],
    ))
    return records


def _mode_api_limits(mode: str, per_page: int | None, max_pages: int | None) -> dict[str, int | None]:
    """Return API paging limits for each execution mode."""
    if mode == "oa-test":
        return {
            "per_page": per_page or 5,
            "max_pages_per_query": max_pages or 1,
            "max_records_per_journal": 20,
            "field_discovery_pages": 1,
        }
    return {
        "per_page": per_page or 25,
        "max_pages_per_query": max_pages,
        "max_records_per_journal": None,
        "field_discovery_pages": max_pages or 2,
    }


def run(
    mode: str,
    start_date: str | None,
    end_date: str,
    output_dir: str,
    per_page: int | None = None,
    max_pages: int | None = None,
    output_path: str | Path | None = None,
    test: bool = False,
    offline_fixture: bool = False,
) -> Path:
    """Run one crawler mode end-to-end."""
    print(f"Starting psc-literature-crawler in {mode} mode")
    if offline_fixture and mode != "oa-test":
        raise SystemExit("--offline-fixture is only supported with --mode oa-test")
    if mode == "oa-test" and not offline_fixture:
        connectivity_log_path = PROJECT_ROOT / "logs" / "connectivity_check.csv"
        connectivity_ok, connectivity_rows = run_connectivity_check(connectivity_log_path)
        print(f"Connectivity check written to: {connectivity_log_path}")
        for row in connectivity_rows:
            print(
                "Connectivity check: "
                f"{row['domain']} reachable={row['reachable']} "
                f"status={row['status']} message={row['message']}"
            )
        if not connectivity_ok:
            raise SystemExit(CONNECTIVITY_CHECK_MESSAGE)
    if offline_fixture:
        print("Running OA-test offline fixture mode; no network requests will be made")
    if test:
        print("Running bounded integration test settings")
        per_page = per_page or 3
        max_pages = max_pages or 1
    config = load_project_config(mode)
    print(f"Using journal config: {config['journals_path']}")
    print(f"Using keyword config: {config['keywords_path']}")

    selected_journals = select_journals(config["journals"])
    keyword_entries = enabled_keywords(config["keywords"])
    run_plan, keyword_update_log = build_keyword_run_plan(config["keywords"], end_date)

    if mode == "oa-test":
        default_start = start_date or "2024-01-01"
        run_plan = [{**plan, "start_date": default_start, "end_date": end_date, "run_type": "oa_test"} for plan in run_plan]
        if test and not offline_fixture:
            test_keyword_limit = int(os.getenv("PSC_CRAWLER_OA_TEST_KEYWORD_LIMIT", "2"))
            if test_keyword_limit > 0 and len(run_plan) > test_keyword_limit:
                print(f"Limiting OA-test --test keywords from {len(run_plan)} to {test_keyword_limit}")
                run_plan = run_plan[:test_keyword_limit]
        keyword_update_log = [{**plan, "status": "planned"} for plan in run_plan]
    elif start_date:
        run_plan = [{**plan, "start_date": start_date, "end_date": end_date} for plan in run_plan]
        keyword_update_log = [{**plan, "status": "planned"} for plan in run_plan]

    run_id = f"psc_literature_{mode}_{timestamp_for_filename()}"
    run_output_dir = ensure_dir(PROJECT_ROOT / output_dir / run_id)
    checkpoint_dir = ensure_dir(run_output_dir / "checkpoints")
    error_logger = ApiErrorLogger(PROJECT_ROOT / "logs" / "api_errors.csv")
    api_sleep = float(os.getenv("PSC_CRAWLER_API_SLEEP_SECONDS", "1.0"))
    api_retries = int(os.getenv("PSC_CRAWLER_API_MAX_RETRIES", "3"))
    api_timeout = int(os.getenv("PSC_CRAWLER_API_TIMEOUT_SECONDS", "30"))
    if test and mode == "oa-test":
        api_sleep = float(os.getenv("PSC_CRAWLER_OA_TEST_API_SLEEP_SECONDS", "0"))
        api_retries = int(os.getenv("PSC_CRAWLER_OA_TEST_API_MAX_RETRIES", "1"))
        api_timeout = int(os.getenv("PSC_CRAWLER_OA_TEST_API_TIMEOUT_SECONDS", "10"))

    if offline_fixture:
        crossref_inventory = []
        openalex_inventory = []
        field_discovery = []
        records = load_offline_fixture_metadata(OFFLINE_FIXTURE_METADATA_PATH)
    else:
        crossref_client = CrossrefClient(
            mailto=os.getenv("CROSSREF_MAILTO"),
            error_logger=error_logger,
            polite_sleep_seconds=api_sleep,
            max_retries=api_retries,
            timeout_seconds=api_timeout,
        )
        openalex_client = OpenAlexClient(
            mailto=os.getenv("OPENALEX_MAILTO"),
            error_logger=error_logger,
            polite_sleep_seconds=api_sleep,
            max_retries=api_retries,
            timeout_seconds=api_timeout,
        )

        crossref_inventory = crossref_client.fetch_journal_inventory(selected_journals)
        openalex_inventory = openalex_client.fetch_journal_inventory(selected_journals)
        mode_limits = _mode_api_limits(mode, per_page=per_page, max_pages=max_pages)
        field_discovery = openalex_client.discover_keyword_fields(
            run_plan=run_plan,
            checkpoint_dir=checkpoint_dir,
            rows_per_page=mode_limits["per_page"] or 10,
            max_pages_per_keyword=mode_limits["field_discovery_pages"],
        )

        records = collect_metadata_records(
            mode=mode,
            journals=selected_journals,
            run_plan=run_plan,
            crossref_client=crossref_client,
            openalex_client=openalex_client,
            checkpoint_dir=checkpoint_dir,
            per_page=per_page,
            max_pages=max_pages,
        )
    if test and mode == "oa-test" and not offline_fixture:
        test_record_limit = int(os.getenv("PSC_CRAWLER_OA_TEST_RECORD_LIMIT", "12"))
        if test_record_limit > 0 and len(records) > test_record_limit:
            print(f"Limiting OA-test --test metadata records from {len(records)} to {test_record_limit}")
            records = records[:test_record_limit]

    raw_metadata_count = len(records)
    merged_records, doi_issues = merge_by_doi(records)
    merged_count = len(merged_records)
    screened_records = apply_screening(merged_records)
    non_original_count = sum(
        1
        for record in screened_records
        if str(record.get("exclusion_reason", "")).startswith("Non-original research type matched")
    )
    original_research_count = merged_count - non_original_count
    direct_psc_count = sum(1 for record in screened_records if record.get("screening_status") == "Direct PSC")
    manual_check_count = sum(1 for record in screened_records if record.get("screening_status") == "Manual check")
    excluded_count = sum(1 for record in screened_records if record.get("screening_status") == "Exclude")
    psc_screened_count = direct_psc_count + manual_check_count + excluded_count

    full_text_output_dir = PROJECT_ROOT / "data" / "full_text" if mode == "oa-test" else run_output_dir / "full_texts"
    retrieval_config = {
        **config["retrieval"],
        "full_text_output_dir": str(full_text_output_dir),
        "retrieval_log_csv": str(run_output_dir / "retrieval_log.csv"),
    }
    if test and mode == "oa-test":
        retrieval_config["timeout_seconds"] = int(os.getenv("PSC_CRAWLER_OA_TEST_TIMEOUT_SECONDS", "10"))
    if offline_fixture:
        records_with_text_status, retrieval_log = resolve_offline_fixture_full_text(
            records=screened_records,
            full_text_dir=OFFLINE_FIXTURE_FULL_TEXT_DIR,
        )
    else:
        records_with_text_status, retrieval_log = resolve_fulltext_for_records(
            records=screened_records,
            config=retrieval_config,
            mode=mode,
        )
    full_text_retrieved_count = sum(
        1 for record in records_with_text_status if record.get("retrieval_status") == "Retrieved"
    )
    metadata_only_count = sum(
        1 for record in records_with_text_status if record.get("retrieval_status") == "Metadata_Only"
    )
    manual_access_needed_count = sum(
        1 for record in records_with_text_status if record.get("retrieval_status") == "Manual_Access_Needed"
    )
    retrieval_error_count = sum(
        1 for record in records_with_text_status if record.get("retrieval_status") == "Retrieval_Error"
    )
    text_dataset = build_text_dataset(
        papers_df=records_with_text_status,
        retrieval_log_df=retrieval_log,
        output_path=PROJECT_ROOT / "data" / "datasets" / "psc_text_dataset.csv",
    )
    text_dataset_records = _records_from_table(text_dataset)
    text_dataset_count = len(text_dataset_records)
    text_dataset_index = build_text_dataset_index(text_dataset)
    final_records, classification_log = classify_dataset(text_dataset)
    final_record_rows = _records_from_table(final_records)
    insufficient_text_count = sum(
        1 for record in final_record_rows if record.get("classification_status") == "Insufficient text"
    )
    classified_count = text_dataset_count - insufficient_text_count
    export_records = strip_classification_text(final_records)

    pipeline_counts = build_pipeline_counts(
        raw_metadata_count=raw_metadata_count,
        merged_count=merged_count,
        original_research_count=original_research_count,
        psc_screened_count=psc_screened_count,
        direct_psc_count=direct_psc_count,
        manual_check_count=manual_check_count,
        excluded_count=excluded_count,
        text_dataset_count=text_dataset_count,
        full_text_retrieved_count=full_text_retrieved_count,
        metadata_only_count=metadata_only_count,
        classified_count=classified_count,
        insufficient_text_count=insufficient_text_count,
        manual_access_needed_count=manual_access_needed_count,
        retrieval_error_count=retrieval_error_count,
    )

    coverage_check = _offline_fixture_coverage_check(records) if offline_fixture else crossref_inventory + openalex_inventory
    sheets = build_workbook_sheets(
        records=export_records,
        text_dataset_index=text_dataset_index,
        retrieval_log=retrieval_log,
        classification_log=classification_log,
        keyword_config=keyword_entries,
        keyword_update_log=keyword_update_log,
        field_discovery_journals=field_discovery,
        coverage_check=coverage_check,
        doi_issues=doi_issues,
        pipeline_counts=pipeline_counts,
    )

    resolved_output_path = Path(output_path) if output_path else run_output_dir / "results.xlsx"
    if not resolved_output_path.is_absolute():
        resolved_output_path = PROJECT_ROOT / resolved_output_path
    exported_path = export_workbook(sheets, resolved_output_path)
    print("Pipeline summary:")
    print(f"  raw metadata count: {raw_metadata_count}")
    print(f"  merged count: {merged_count}")
    print(f"  original research count: {original_research_count}")
    print(f"  Direct PSC count: {direct_psc_count}")
    print(f"  Manual check count: {manual_check_count}")
    print(f"  Excluded count: {excluded_count}")
    print(f"  full text retrieved count: {full_text_retrieved_count}")
    print(f"  metadata-only count: {metadata_only_count}")
    print(f"  manual access needed count: {manual_access_needed_count}")
    print(f"  retrieval error count: {retrieval_error_count}")
    print(f"  text dataset count: {text_dataset_count}")
    print(f"  classified count: {classified_count}")
    print(f"  insufficient text count: {insufficient_text_count}")
    print(f"  Excel output path: {exported_path}")
    print(f"Finished {mode} mode")
    print(f"Output written to: {exported_path}")
    print(f"Checkpoints written to: {checkpoint_dir}")
    print(f"API errors are logged to: {PROJECT_ROOT / 'logs' / 'api_errors.csv'}")
    return exported_path


def build_pipeline_counts(
    *,
    raw_metadata_count: int,
    merged_count: int,
    original_research_count: int,
    psc_screened_count: int,
    direct_psc_count: int,
    manual_check_count: int,
    excluded_count: int,
    text_dataset_count: int,
    full_text_retrieved_count: int,
    metadata_only_count: int,
    classified_count: int,
    insufficient_text_count: int,
    manual_access_needed_count: int,
    retrieval_error_count: int,
) -> list[dict[str, Any]]:
    """Build auditable pipeline count rows from clearly named parent tables."""
    retrieval_status_total = (
        full_text_retrieved_count + metadata_only_count + manual_access_needed_count + retrieval_error_count
    )
    classification_total = classified_count + insufficient_text_count
    return [
        _pipeline_count_row(
            "raw_metadata",
            raw_metadata_count,
            raw_metadata_count,
            0,
            "records list returned by collect_metadata_records or offline fixture metadata",
        ),
        _pipeline_count_row(
            "merged_inventory",
            raw_metadata_count,
            merged_count,
            raw_metadata_count - merged_count,
            "merged_records after merge_by_doi(records); removed_count is duplicate/missing DOI loss",
        ),
        _pipeline_count_row(
            "original_research_filtered",
            merged_count,
            original_research_count,
            merged_count - original_research_count,
            "screened_records after article-type filtering; excludes review/perspective/editorial/comment/news/correction-like rows",
        ),
        _pipeline_count_row(
            "psc_screened",
            merged_count,
            psc_screened_count,
            merged_count - psc_screened_count,
            "screened_records after PSC relevance labels; Direct PSC + Manual check + Excluded should equal merged_inventory",
        ),
        _pipeline_count_row(
            "direct_psc",
            merged_count,
            direct_psc_count,
            merged_count - direct_psc_count,
            "screened_records where screening_status is Direct PSC",
        ),
        _pipeline_count_row(
            "manual_check",
            merged_count,
            manual_check_count,
            merged_count - manual_check_count,
            "screened_records where screening_status is Manual check",
        ),
        _pipeline_count_row(
            "excluded",
            merged_count,
            excluded_count,
            merged_count - excluded_count,
            "screened_records where screening_status is Exclude, including non-original research and non-PSC exclusions",
        ),
        _pipeline_count_row(
            "text_dataset",
            retrieval_status_total,
            text_dataset_count,
            retrieval_status_total - text_dataset_count,
            f"text_dataset rows built from records_with_text_status; retrieval total={retrieval_status_total} "
            f"(Retrieved={full_text_retrieved_count}, Metadata_Only={metadata_only_count}, "
            f"Manual_Access_Needed={manual_access_needed_count}, Retrieval_Error={retrieval_error_count})",
        ),
        _pipeline_count_row(
            "fulltext_retrieved",
            text_dataset_count,
            full_text_retrieved_count,
            text_dataset_count - full_text_retrieved_count,
            "records_with_text_status/text_dataset rows where retrieval_status is Retrieved",
        ),
        _pipeline_count_row(
            "metadata_only",
            text_dataset_count,
            metadata_only_count,
            text_dataset_count - metadata_only_count,
            "records_with_text_status/text_dataset rows where retrieval_status is Metadata_Only",
        ),
        _pipeline_count_row(
            "classified",
            text_dataset_count,
            classified_count,
            text_dataset_count - classified_count,
            f"final_records rows with enough text for classification; classification total="
            f"{classification_total} (Classified={classified_count}, Insufficient text={insufficient_text_count})",
        ),
        _pipeline_count_row(
            "insufficient_text",
            text_dataset_count,
            insufficient_text_count,
            text_dataset_count - insufficient_text_count,
            "final_records rows where classification_status is Insufficient text",
        ),
    ]


def _pipeline_count_row(
    step_name: str,
    input_count: int,
    output_count: int,
    removed_count: int,
    notes: str,
) -> dict[str, Any]:
    """Create one Pipeline_Counts sheet row."""
    return {
        "step_name": step_name,
        "input_count": input_count,
        "output_count": output_count,
        "removed_count": removed_count,
        "notes": notes,
    }


def _records_from_table(table: Any) -> list[dict[str, Any]]:
    """Convert a DataFrame-like or list-like table to record dictionaries."""
    if table is None:
        return []
    if hasattr(table, "to_dict") and hasattr(table, "columns"):
        return [dict(row) for row in table.to_dict(orient="records")]
    return [dict(row) for row in table]


def load_offline_fixture_metadata(path: str | Path) -> list[dict[str, Any]]:
    """Load OA-test metadata fixtures without making network requests."""
    fixture_path = Path(path)
    if not fixture_path.exists():
        raise FileNotFoundError(f"Offline fixture metadata not found: {fixture_path}")
    rows = load_csv_rows(fixture_path)
    for row in rows:
        row.setdefault("source", row.get("source_db", "offline_fixture"))
        row.setdefault("publication_type", "journal-article")
    return rows


def resolve_offline_fixture_full_text(
    records: list[dict[str, Any]],
    full_text_dir: str | Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach local fixture full text to records without calling article websites."""
    directory = Path(full_text_dir)
    updated_records: list[dict[str, Any]] = []
    retrieval_log: list[dict[str, Any]] = []
    for record in records:
        item = dict(record)
        doi = str(item.get("doi", "") or "")
        candidate = directory / f"{make_safe_doi_filename(doi)}.txt"
        log_row = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "doi": doi,
            "doi_url": item.get("doi_url", ""),
            "title": item.get("title", ""),
            "journal": item.get("journal", ""),
            "retrieval_attempted": True,
            "retrieval_success": False,
            "retrieval_status": item.get("retrieval_status", "Metadata_Only"),
            "retrieval_source": "offline_fixture",
            "candidate_url_count": 0,
            "candidate_urls": "",
            "selected_url": "",
            "content_type": "",
            "http_status": "",
            "text_length": 0,
            "retrieval_error": "",
            "full_text_path": "",
            "source_url": "",
            "message": "",
        }
        if candidate.exists() and candidate.is_file():
            item["full_text_attempted"] = True
            item["full_text_retrieved"] = True
            item["retrieval_status"] = "Retrieved"
            item["retrieval_source"] = "offline_fixture"
            item["full_text_path"] = str(candidate)
            item["retrieval_error"] = ""
            text_length = len(candidate.read_text(encoding="utf-8", errors="replace"))
            log_row.update({
                "retrieval_success": True,
                "retrieval_status": "Retrieved",
                "selected_url": str(candidate),
                "content_type": "text/plain",
                "text_length": text_length,
                "full_text_path": str(candidate),
                "message": "Loaded fixture full text",
            })
        else:
            item["full_text_attempted"] = True
            item["full_text_retrieved"] = False
            item["retrieval_status"] = "Metadata_Only"
            item["retrieval_source"] = ""
            item["full_text_path"] = ""
            item["retrieval_error"] = "no_candidate_fulltext_url"
            log_row.update({
                "retrieval_status": "Metadata_Only",
                "retrieval_source": "",
                "retrieval_error": "no_candidate_fulltext_url",
                "message": "No offline fixture full text file found",
            })
        updated_records.append(item)
        retrieval_log.append(log_row)
    return updated_records, retrieval_log


def _offline_fixture_coverage_check(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a lightweight coverage row for offline fixture runs."""
    return [{
        "source": "offline_fixture",
        "metadata_path": str(OFFLINE_FIXTURE_METADATA_PATH.relative_to(PROJECT_ROOT)),
        "full_text_dir": str(OFFLINE_FIXTURE_FULL_TEXT_DIR.relative_to(PROJECT_ROOT)),
        "record_count": len(records),
    }]


def main() -> None:
    """CLI wrapper."""
    args = parse_args()
    if args.mode == "reclassify-only":
        if not args.dataset:
            raise SystemExit("--dataset is required for reclassify-only mode")
        run_reclassify_only(
            dataset_path=args.dataset,
            rule_path=args.classification_rules,
            output_path=args.output,
        )
        return
    run(
        mode=args.mode,
        start_date=args.start_date,
        end_date=args.end_date,
        output_dir=args.output_dir,
        per_page=args.per_page,
        max_pages=args.max_pages,
        output_path=args.output,
        test=args.test,
        offline_fixture=args.offline_fixture,
    )


if __name__ == "__main__":
    main()
