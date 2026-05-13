"""Build text datasets for downstream topic/method classification."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path
from typing import Any

from utils import ensure_dir

DATASET_COLUMNS = [
    "doi",
    "doi_url",
    "title",
    "journal",
    "publication_date",
    "abstract",
    "psc_relevance",
    "retrieval_status",
    "retrieval_source",
    "full_text_path",
    "text_available",
    "classification_text_source",
    "classification_text",
]

DATASET_INDEX_COLUMNS = [column for column in DATASET_COLUMNS if column != "classification_text"] + ["classification_text_length"]
DEFAULT_DATASET_PATH = Path("data/datasets/psc_text_dataset.csv")


def build_text_dataset(
    papers_df: Any,
    retrieval_log_df: Any | None = None,
    output_path: str | Path = DEFAULT_DATASET_PATH,
) -> Any:
    """Build and save the text dataset used for topic/method classification.

    Each row combines metadata, abstract, retrieval status, full-text path, and
    the best available text for classification. The full dataset is always saved
    to ``output_path`` and includes the long ``classification_text`` column.
    """
    original_is_dataframe = _is_dataframe_like(papers_df)
    retrieval_by_doi = _retrieval_log_by_doi(retrieval_log_df)
    dataset_rows: list[dict[str, Any]] = []

    for paper in _records_from_table(papers_df):
        doi = str(paper.get("doi", "") or "")
        retrieval_row = retrieval_by_doi.get(_normalize_doi(doi), {})
        merged = {**retrieval_row, **paper}
        classification_text, classification_text_source = choose_classification_text(merged)
        row = {
            "doi": doi,
            "doi_url": _doi_url(doi),
            "title": merged.get("title", ""),
            "journal": merged.get("journal", ""),
            "publication_date": merged.get("publication_date", ""),
            "abstract": merged.get("abstract", ""),
            "psc_relevance": merged.get("screening_status") or merged.get("screening_label") or "",
            "retrieval_status": merged.get("retrieval_status", "Metadata_Only"),
            "retrieval_source": merged.get("retrieval_source", ""),
            "full_text_path": merged.get("full_text_path", ""),
            "text_available": bool(classification_text),
            "classification_text_source": classification_text_source,
            "classification_text": classification_text,
        }
        dataset_rows.append(row)

    _write_dataset_csv(dataset_rows, output_path)
    return _table_like(dataset_rows, papers_df, original_is_dataframe)


def choose_classification_text(row: dict[str, Any]) -> tuple[str, str]:
    """Choose classification text in priority order: full text, abstract, title."""
    full_text_path = str(row.get("full_text_path", "") or "").strip()
    if full_text_path:
        full_text = _read_text_file(full_text_path)
        if full_text:
            return full_text, "Full text"

    abstract = _clean_text(row.get("abstract", ""))
    if abstract:
        return abstract, "Abstract"

    title = _clean_text(row.get("title", ""))
    if title:
        return title, "Title only"

    return "", "No usable text"


def build_text_dataset_index(dataset_df: Any) -> Any:
    """Create a lightweight dataset index without the long classification text."""
    original_is_dataframe = _is_dataframe_like(dataset_df)
    rows = []
    for row in _records_from_table(dataset_df):
        item = {column: row.get(column, "") for column in DATASET_INDEX_COLUMNS if column != "classification_text_length"}
        item["classification_text_length"] = len(str(row.get("classification_text", "") or ""))
        rows.append(item)
    return _table_like(rows, dataset_df, original_is_dataframe)


def strip_classification_text(records: Any) -> Any:
    """Remove the long classification_text body from records for Excel export."""
    original_is_dataframe = _is_dataframe_like(records)
    stripped = []
    for row in _records_from_table(records):
        item = dict(row)
        item.pop("classification_text", None)
        stripped.append(item)
    return _table_like(stripped, records, original_is_dataframe)


def _read_text_file(path: str | Path) -> str:
    """Read a UTF-8 text file, returning empty text if unavailable."""
    try:
        file_path = Path(path)
        if file_path.exists() and file_path.is_file():
            return _clean_text(file_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""
    return ""


def _write_dataset_csv(rows: list[dict[str, Any]], output_path: str | Path) -> Path:
    """Write the full text dataset CSV, including classification_text."""
    path = Path(output_path)
    ensure_dir(path.parent)
    fieldnames = DATASET_COLUMNS
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def _retrieval_log_by_doi(retrieval_log_df: Any | None) -> dict[str, dict[str, Any]]:
    """Build a DOI-keyed retrieval-log lookup."""
    lookup: dict[str, dict[str, Any]] = {}
    for row in _records_from_table(retrieval_log_df):
        doi = _normalize_doi(row.get("doi", ""))
        if doi:
            lookup[doi] = row
    return lookup


def _doi_url(doi: str) -> str:
    """Return a DOI URL when DOI is present."""
    normalized = _normalize_doi(doi)
    return f"https://doi.org/{normalized}" if normalized else ""


def _normalize_doi(doi: Any) -> str:
    """Normalize DOI for URLs and joins."""
    value = str(doi or "").strip().lower()
    return value.removeprefix("https://doi.org/").removeprefix("http://doi.org/").removeprefix("doi:")


def _clean_text(value: Any) -> str:
    """Normalize whitespace while preserving text content."""
    return " ".join(str(value or "").split())


def _is_dataframe_like(value: Any) -> bool:
    """Return whether an object looks like a pandas DataFrame."""
    return hasattr(value, "to_dict") and hasattr(value, "columns")


def _records_from_table(table: Any) -> list[dict[str, Any]]:
    """Convert a DataFrame-like or list-like table to records."""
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
