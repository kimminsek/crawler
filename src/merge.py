"""DOI-based merge and deduplication helpers."""

from __future__ import annotations

from typing import Any


def normalize_doi(doi: str | None) -> str:
    """Normalize a DOI string for matching."""
    if not doi:
        return ""
    return doi.strip().lower().removeprefix("https://doi.org/").removeprefix("doi:")


def merge_by_doi(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge records by DOI and return merged records plus DOI issues.

    TODO: Add source-priority rules and richer conflict reporting.
    """
    merged: dict[str, dict[str, Any]] = {}
    doi_issues: list[dict[str, Any]] = []

    for index, record in enumerate(records):
        doi = normalize_doi(record.get("doi"))
        if not doi:
            doi_issues.append({"record_index": index, "issue": "missing_doi", "title": record.get("title", "")})
            continue
        if doi in merged:
            merged[doi].update({key: value for key, value in record.items() if value})
            doi_issues.append({"doi": doi, "issue": "duplicate_merged"})
        else:
            new_record = dict(record)
            new_record["doi"] = doi
            merged[doi] = new_record

    return list(merged.values()), doi_issues
