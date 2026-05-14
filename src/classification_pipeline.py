"""Classification pipeline for topic and method labels."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from topic_method_classifier import classify_topic_and_method, load_classification_rules

MIN_CLASSIFICATION_TEXT_CHARS = 50
CLASSIFIED_COLUMNS = [
    "doi",
    "doi_url",
    "title",
    "journal",
    "publication_date",
    "psc_relevance",
    "retrieval_status",
    "retrieval_source",
    "full_text_path",
    "text_available",
    "classification_text_source",
    "topic_category",
    "core_method",
    "classification_keyword_hits",
    "classification_status",
]


def classify_dataset(dataset_df: Any, rule_path: str | Path | None = None) -> tuple[Any, Any]:
    """Run topic/method classification on a text dataset.

    The classifier uses only the prepared ``classification_text`` from
    ``dataset_builder.py``. One row failing does not stop the whole pipeline;
    the row is marked ``Classification error`` and the error is captured in the
    classification log.
    """
    original_is_dataframe = _is_dataframe_like(dataset_df)
    records = _records_from_table(dataset_df)
    classified_rows: list[dict[str, Any]] = []
    log_rows: list[dict[str, Any]] = []

    try:
        rules = load_classification_rules(rule_path)
        if not isinstance(rules.get("topic_categories"), dict) or not isinstance(rules.get("method_categories"), dict):
            raise ValueError("Rule file must define topic_categories and method_categories mappings")
        rule_file_error = ""
    except Exception as exc:
        rule_file_error = str(exc)

    for record in records:
        if rule_file_error:
            classified, log_row = _rule_file_error_row(record, rule_file_error)
        else:
            classified, log_row = _classify_one_row(record, rule_path)
        classified_rows.append(classified)
        log_rows.append(log_row)

    return (
        _table_like(classified_rows, dataset_df, original_is_dataframe),
        _table_like(log_rows, dataset_df, original_is_dataframe),
    )


def classify_text_dataset(records: Any, rule_path: str | Path | None = None) -> Any:
    """Backward-compatible wrapper returning only classified records."""
    classified, _classification_log = classify_dataset(records, rule_path=rule_path)
    return classified


def _classify_one_row(record: dict[str, Any], rule_path: str | Path | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Classify one dataset row and return classified row plus log row."""
    item = _base_output_row(record)
    classification_text = str(record.get("classification_text", "") or "").strip()

    if len(classification_text) < MIN_CLASSIFICATION_TEXT_CHARS:
        item.update({
            "topic_category": "Unclassified",
            "core_method": "Not specified in available text",
            "classification_keyword_hits": "",
            "classification_status": "Insufficient text",
        })
        return item, _log_row(item, "", "Text shorter than 50 characters")

    try:
        labels = classify_topic_and_method(classification_text, rule_path=rule_path)
        item.update(labels)
        item["classification_status"] = "Classified"
        return item, _log_row(item, "", "Classified")
    except Exception as exc:
        item.update({
            "topic_category": "Unclassified",
            "core_method": "Not specified in available text",
            "classification_keyword_hits": "",
            "classification_status": "Classification error",
        })
        return item, _log_row(item, str(exc), "Classification error")


def _rule_file_error_row(record: dict[str, Any], error: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return output rows for a rule-file loading/validation error."""
    item = _base_output_row(record)
    item.update({
        "topic_category": "Unclassified",
        "core_method": "Not specified in available text",
        "classification_keyword_hits": "",
        "classification_status": "Rule file error",
    })
    return item, _log_row(item, error, "Rule file error")


def _base_output_row(record: dict[str, Any]) -> dict[str, Any]:
    """Build the required classified dataset output columns."""
    return {
        "doi": record.get("doi", ""),
        "doi_url": record.get("doi_url", ""),
        "title": record.get("title", ""),
        "journal": record.get("journal", ""),
        "publication_date": record.get("publication_date", ""),
        "psc_relevance": record.get("psc_relevance", ""),
        "retrieval_status": record.get("retrieval_status", ""),
        "retrieval_source": record.get("retrieval_source", ""),
        "full_text_path": record.get("full_text_path", ""),
        "text_available": record.get("text_available", False),
        "classification_text_source": record.get("classification_text_source", ""),
        "topic_category": "Unclassified",
        "core_method": "Not specified in available text",
        "classification_keyword_hits": "",
        "classification_status": "",
    }


def _log_row(classified_row: dict[str, Any], error: str, message: str) -> dict[str, Any]:
    """Build one classification log row."""
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "doi": classified_row.get("doi", ""),
        "classification_status": classified_row.get("classification_status", ""),
        "topic_category": classified_row.get("topic_category", ""),
        "core_method": classified_row.get("core_method", ""),
        "classification_keyword_hits": classified_row.get("classification_keyword_hits", ""),
        "message": message,
        "error": error,
    }


def _is_dataframe_like(value: Any) -> bool:
    """Return whether an object looks like a pandas DataFrame."""
    return hasattr(value, "to_dict") and hasattr(value, "columns")


def _records_from_table(table: Any) -> list[dict[str, Any]]:
    """Convert a DataFrame-like or list-like table to record dictionaries."""
    if table is None:
        return []
    if _is_dataframe_like(table):
        return [dict(row) for row in table.to_dict(orient="records")]
    return [dict(row) for row in table]


def _table_like(records: list[dict[str, Any]], original: Any, original_is_dataframe: bool) -> Any:
    """Return records as a DataFrame when the input was DataFrame-like."""
    if original_is_dataframe and importlib.util.find_spec("pandas") is not None:
        import pandas as pd

        return pd.DataFrame(records)
    return records
