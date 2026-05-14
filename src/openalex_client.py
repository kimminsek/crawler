"""OpenAlex client for journal inventory, metadata crawling, and field discovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from api_support import ApiErrorLogger, JsonApiClient, safe_filename, write_checkpoint_csv


class OpenAlexClient:
    """Client wrapper for OpenAlex API calls."""

    def __init__(
        self,
        mailto: str | None = None,
        error_logger: ApiErrorLogger | None = None,
        polite_sleep_seconds: float = 1.0,
        max_retries: int = 3,
        timeout_seconds: int = 30,
    ) -> None:
        self.mailto = mailto
        self.error_logger = error_logger or ApiErrorLogger("logs/api_errors.csv")
        self.http = JsonApiClient(
            service="openalex",
            base_url="https://api.openalex.org",
            mailto=mailto,
            error_logger=self.error_logger,
            polite_sleep_seconds=polite_sleep_seconds,
            max_retries=max_retries,
            timeout_seconds=timeout_seconds,
        )
        self._source_cache: dict[str, dict[str, Any] | None] = {}

    def fetch_journal_inventory(self, journals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fetch OpenAlex source inventory rows by ISSN."""
        inventory = []
        for journal in journals:
            issn = _first_issn(journal)
            source = self.resolve_source_by_issn(issn) if issn else None
            inventory.append({
                "source": "openalex",
                "journal_name": journal.get("journal_name", ""),
                "issn": issn,
                "status": "found" if source else "not_found_or_missing_issn",
                "openalex_source_id": _short_openalex_id(source.get("id", "")) if source else "",
                "works_count": source.get("works_count", "") if source else "",
            })
        return inventory

    def resolve_source_by_issn(self, issn: str) -> dict[str, Any] | None:
        """Resolve an OpenAlex source by ISSN."""
        if not issn:
            return None
        if issn in self._source_cache:
            return self._source_cache[issn]
        data = self.http.get_json(f"/sources/issn:{issn}", params=self._mailto_params())
        source = data if data and data.get("id") else None
        self._source_cache[issn] = source
        return source

    def fetch_works_by_journals(
        self,
        journals: list[dict[str, Any]],
        run_plan: list[dict[str, Any]],
        checkpoint_dir: str | Path,
        rows_per_page: int = 20,
        max_pages_per_query: int | None = None,
        max_records_per_journal: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch OpenAlex works by source ID using cursor pagination.

        A checkpoint CSV is saved after each journal.
        """
        all_records: list[dict[str, Any]] = []
        for journal in journals:
            journal_records: list[dict[str, Any]] = []
            journal_name = journal.get("journal_name", "")
            issn = _first_issn(journal)
            source = self.resolve_source_by_issn(issn) if issn else None
            if not source:
                self.error_logger.log("openalex", journal_name, "missing_source", f"Cannot resolve source for ISSN: {issn}")
                write_checkpoint_csv(Path(checkpoint_dir) / f"openalex_{safe_filename(journal_name)}.csv", journal_records)
                continue
            source_id = _short_openalex_id(source.get("id", ""))

            for plan in run_plan:
                remaining = None if max_records_per_journal is None else max_records_per_journal - len(journal_records)
                if remaining is not None and remaining <= 0:
                    break
                records = self._fetch_works_for_query(
                    source_id=source_id,
                    journal_name=journal_name,
                    keyword=plan["keyword"],
                    start_date=plan["start_date"],
                    end_date=plan["end_date"],
                    rows_per_page=rows_per_page,
                    max_pages=max_pages_per_query,
                    max_records=remaining,
                )
                journal_records.extend(records)

            all_records.extend(journal_records)
            write_checkpoint_csv(Path(checkpoint_dir) / f"openalex_{safe_filename(journal_name)}.csv", journal_records)
        return all_records

    def discover_keyword_fields(
        self,
        run_plan: list[dict[str, Any]],
        checkpoint_dir: str | Path | None = None,
        rows_per_page: int = 10,
        max_pages_per_keyword: int | None = 1,
    ) -> list[dict[str, Any]]:
        """Discover OpenAlex sources/fields for each keyword.

        A checkpoint CSV is saved after each keyword when a checkpoint directory is provided.
        """
        all_rows: list[dict[str, Any]] = []
        for plan in run_plan:
            rows = self._discover_one_keyword(
                keyword=plan["keyword"],
                start_date=plan["start_date"],
                end_date=plan["end_date"],
                rows_per_page=rows_per_page,
                max_pages=max_pages_per_keyword,
            )
            all_rows.extend(rows)
            if checkpoint_dir is not None:
                write_checkpoint_csv(Path(checkpoint_dir) / f"openalex_field_discovery_{safe_filename(plan['keyword'])}.csv", rows)
        return all_rows

    def search_works(self, keyword: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
        """Backward-compatible keyword search without journal filtering."""
        return self._fetch_works_for_query(
            source_id="",
            journal_name="",
            keyword=keyword,
            start_date=start_date,
            end_date=end_date,
            rows_per_page=10,
            max_pages=1,
            max_records=10,
        )

    def _fetch_works_for_query(
        self,
        source_id: str,
        journal_name: str,
        keyword: str,
        start_date: str,
        end_date: str,
        rows_per_page: int,
        max_pages: int | None,
        max_records: int | None,
    ) -> list[dict[str, Any]]:
        """Fetch one OpenAlex source/keyword/date query."""
        records: list[dict[str, Any]] = []
        cursor = "*"
        page_count = 0
        filters = [f"from_publication_date:{start_date}", f"to_publication_date:{end_date}"]
        if source_id:
            filters.insert(0, f"primary_location.source.id:{source_id}")

        while True:
            if max_pages is not None and page_count >= max_pages:
                break
            if max_records is not None and len(records) >= max_records:
                break
            page_rows = rows_per_page
            if max_records is not None:
                page_rows = max(1, min(page_rows, max_records - len(records)))
            params: dict[str, Any] = {
                "filter": ",".join(filters),
                "search": keyword,
                "per-page": page_rows,
                "cursor": cursor,
                **self._mailto_params(),
            }
            data = self.http.get_json("/works", params=params)
            if not data:
                break
            results = data.get("results", [])
            for item in results:
                records.append(_format_openalex_work(item, keyword, journal_name, start_date, end_date))
                if max_records is not None and len(records) >= max_records:
                    break
            page_count += 1
            next_cursor = data.get("meta", {}).get("next_cursor")
            if not results or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return records

    def _discover_one_keyword(
        self,
        keyword: str,
        start_date: str,
        end_date: str,
        rows_per_page: int,
        max_pages: int | None,
    ) -> list[dict[str, Any]]:
        """Discover journals/sources represented in OpenAlex keyword results."""
        rows: list[dict[str, Any]] = []
        cursor = "*"
        page_count = 0
        while True:
            if max_pages is not None and page_count >= max_pages:
                break
            params: dict[str, Any] = {
                "search": keyword,
                "filter": f"from_publication_date:{start_date},to_publication_date:{end_date}",
                "per-page": rows_per_page,
                "cursor": cursor,
                **self._mailto_params(),
            }
            data = self.http.get_json("/works", params=params)
            if not data:
                break
            results = data.get("results", [])
            for item in results:
                source = (item.get("primary_location") or {}).get("source") or {}
                if not source:
                    continue
                rows.append({
                    "keyword": keyword,
                    "start_date": start_date,
                    "end_date": end_date,
                    "openalex_source_id": _short_openalex_id(source.get("id", "")),
                    "journal_name": source.get("display_name", ""),
                    "issn_l": source.get("issn_l", ""),
                    "host_organization_name": source.get("host_organization_name", ""),
                    "work_openalex_id": _short_openalex_id(item.get("id", "")),
                    "work_title": item.get("title", ""),
                })
            page_count += 1
            next_cursor = data.get("meta", {}).get("next_cursor")
            if not results or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return rows

    def _mailto_params(self) -> dict[str, str]:
        """Return OpenAlex mailto params when configured."""
        return {"mailto": self.mailto} if self.mailto else {}


def _first_issn(journal: dict[str, Any]) -> str:
    """Return the first configured ISSN from a journal row."""
    raw_issn = str(journal.get("issn", "") or "").replace(";", "|")
    return next((part.strip() for part in raw_issn.split("|") if part.strip()), "")


def _format_openalex_work(
    item: dict[str, Any],
    keyword: str,
    journal_name: str,
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    """Normalize an OpenAlex work into the project metadata schema."""
    primary_location = item.get("primary_location") or {}
    source = primary_location.get("source") or {}
    open_access = item.get("open_access") or {}
    return {
        "doi": item.get("doi", ""),
        "title": item.get("title", ""),
        "journal": source.get("display_name") or journal_name,
        "publication_date": item.get("publication_date", ""),
        "publication_type": item.get("type", ""),
        "abstract": reconstruct_abstract(item.get("abstract_inverted_index")),
        "url": item.get("id", ""),
        "publisher": source.get("host_organization_name", ""),
        "issn": "|".join(source.get("issn", []) or []),
        "source": "openalex",
        "matched_keyword": keyword,
        "query_start_date": start_date,
        "query_end_date": end_date,
        "openalex_id": _short_openalex_id(item.get("id", "")),
        "openalex_source_id": _short_openalex_id(source.get("id", "")),
        "primary_location_landing_page_url": primary_location.get("landing_page_url", ""),
        "primary_location_pdf_url": primary_location.get("pdf_url", ""),
        "location_pdf_urls": _openalex_location_pdf_urls(item),
        "openalex_oa_url": open_access.get("oa_url", ""),
        "is_retracted": item.get("is_retracted", False),
    }


def reconstruct_abstract(abstract_inverted_index: dict[str, list[int]] | None) -> str:
    """Reconstruct an abstract from OpenAlex abstract_inverted_index."""
    if not abstract_inverted_index:
        return ""
    positions = [position for word_positions in abstract_inverted_index.values() for position in word_positions]
    if not positions:
        return ""
    max_position = max(positions)
    words = [""] * (max_position + 1)
    for word, positions_for_word in abstract_inverted_index.items():
        for position in positions_for_word:
            words[position] = word
    return " ".join(word for word in words if word)


def _short_openalex_id(openalex_id: str) -> str:
    """Return the compact OpenAlex ID when given a full URL."""
    return str(openalex_id).removeprefix("https://openalex.org/")


def _openalex_location_pdf_urls(item: dict[str, Any]) -> str:
    """Return public PDF URLs listed by OpenAlex locations."""
    urls = []
    for location in item.get("locations", []) or []:
        pdf_url = (location or {}).get("pdf_url", "")
        if pdf_url and pdf_url not in urls:
            urls.append(pdf_url)
    return "|".join(urls)
