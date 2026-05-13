"""Command-line entry point for psc-literature-crawler."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path
from typing import Any

if __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from api_support import ApiErrorLogger
from crossref_client import CrossrefClient
from classification_pipeline import classify_dataset
from dataset_builder import build_text_dataset, build_text_dataset_index, strip_classification_text
from export_excel import build_workbook_sheets, export_workbook
from fulltext_retriever import resolve_fulltext_for_records
from keyword_manager import build_keyword_run_plan, enabled_keywords
from merge import merge_by_doi
from openalex_client import OpenAlexClient
from screening import apply_screening
from utils import PROJECT_ROOT, ensure_dir, load_csv_rows, load_yaml_file, timestamp_for_filename, today_iso

VALID_MODES = ("oa-test", "metadata-only", "fulltext", "reclassify-only")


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
) -> Path:
    """Run one crawler mode end-to-end."""
    print(f"Starting psc-literature-crawler in {mode} mode")
    if test:
        print("Running bounded integration test settings")
        per_page = per_page or 5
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

    if test:
        crossref_inventory = []
        openalex_inventory = []
        field_discovery = []
        records = _integration_test_metadata_records()
    else:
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

    retrieval_config = {
        **config["retrieval"],
        "full_text_output_dir": str(run_output_dir / "full_texts"),
        "retrieval_log_csv": str(run_output_dir / "retrieval_log.csv"),
    }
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
    text_dataset = build_text_dataset(
        papers_df=records_with_text_status,
        retrieval_log_df=retrieval_log,
        output_path=PROJECT_ROOT / "data" / "datasets" / "psc_text_dataset.csv",
    )
    text_dataset_index = build_text_dataset_index(text_dataset)
    final_records, classification_log = classify_dataset(text_dataset)
    classified_count = sum(1 for record in final_records if record.get("classification_status") == "Classified")
    insufficient_text_count = sum(
        1 for record in final_records if record.get("classification_status") == "Insufficient text"
    )
    export_records = strip_classification_text(final_records)

    coverage_check = crossref_inventory + openalex_inventory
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
    print(f"  full text retrieved count: {full_text_retrieved_count}")
    print(f"  metadata-only count: {metadata_only_count}")
    print(f"  classified count: {classified_count}")
    print(f"  insufficient text count: {insufficient_text_count}")
    print(f"  Excel output path: {exported_path}")
    print(f"Finished {mode} mode")
    print(f"Output written to: {exported_path}")
    print(f"Checkpoints written to: {checkpoint_dir}")
    print(f"API errors are logged to: {PROJECT_ROOT / 'logs' / 'api_errors.csv'}")
    return exported_path


def _integration_test_metadata_records() -> list[dict[str, Any]]:
    """Return deterministic metadata records for the bounded integration test."""
    return [
        {
            "source": "test-crossref",
            "doi": "10.0000/psc-passivation",
            "title": "Defect passivation for efficient perovskite solar cells",
            "journal": "Test Journal",
            "publication_date": "2025-01-01",
            "publication_type": "journal-article",
            "abstract": (
                "This original perovskite solar cell study reports defect passivation, "
                "reduced nonradiative recombination, J-V power conversion efficiency, "
                "EQE measurements, and operational stability under maximum power point tracking."
            ),
        },
        {
            "source": "test-openalex",
            "doi": "10.0000/psc-passivation",
            "title": "Defect passivation for efficient perovskite solar cells",
            "journal": "Test Journal",
            "publication_date": "2025-01-01",
            "publication_type": "article",
            "abstract": (
                "Duplicate metadata record for DOI merge testing with passivation, "
                "perovskite photovoltaics, J-V, EQE, and stability keywords."
            ),
        },
        {
            "source": "test-crossref",
            "doi": "10.0000/short-psc",
            "title": "Perovskite solar cell",
            "journal": "Short Text Letters",
            "publication_date": "2025-02-01",
            "publication_type": "journal-article",
            "abstract": "",
        },
        {
            "source": "test-crossref",
            "doi": "10.0000/review-psc",
            "title": "Review of perovskite solar cells",
            "journal": "Review Journal",
            "publication_date": "2025-03-01",
            "publication_type": "review",
            "abstract": "A review article about perovskite solar cell technologies.",
        },
    ]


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
    )


if __name__ == "__main__":
    main()
