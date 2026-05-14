"""Crossref client for journal inventory and metadata crawling."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from api_support import ApiErrorLogger, JsonApiClient, safe_filename, write_checkpoint_csv


class CrossrefClient:
    """Client wrapper for Crossref API calls."""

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
            service="crossref",
            base_url="https://api.crossref.org",
            mailto=mailto,
            error_logger=self.error_logger,
            polite_sleep_seconds=polite_sleep_seconds,
            max_retries=max_retries,
            timeout_seconds=timeout_seconds,
        )

    def fetch_journal_inventory(self, journals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fetch lightweight Crossref journal inventory rows by ISSN."""
        inventory = []
        for journal in journals:
            issn = _first_issn(journal)
            if not issn:
                inventory.append({
                    "source": "crossref",
                    "journal_name": journal.get("journal_name", ""),
                    "issn": "",
                    "status": "missing_issn",
                })
                continue
            data = self.http.get_json(f"/journals/{quote(issn)}")
            message = data.get("message", {}) if data else {}
            inventory.append({
                "source": "crossref",
                "journal_name": journal.get("journal_name", ""),
                "issn": issn,
                "status": "found" if message else "not_found_or_error",
                "publisher": message.get("publisher", ""),
                "works_count": message.get("counts", {}).get("total-dois", ""),
            })
        return inventory

    def fetch_works_by_journals(
        self,
        journals: list[dict[str, Any]],
        run_plan: list[dict[str, Any]],
        checkpoint_dir: str | Path,
        rows_per_page: int = 20,
        max_pages_per_query: int | None = None,
        max_records_per_journal: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch Crossref journal works by ISSN using cursor pagination.

        A checkpoint CSV is saved after each journal.
        """
        all_records: list[dict[str, Any]] = []
        for journal in journals:
            journal_records: list[dict[str, Any]] = []
            issn = _first_issn(journal)
            journal_name = journal.get("journal_name", "")
            if not issn:
                self.error_logger.log("crossref", journal_name, "missing_issn", "Cannot fetch journal works without ISSN")
                write_checkpoint_csv(Path(checkpoint_dir) / f"crossref_{safe_filename(journal_name)}.csv", journal_records)
                continue

            for plan in run_plan:
                remaining = None if max_records_per_journal is None else max_records_per_journal - len(journal_records)
                if remaining is not None and remaining <= 0:
                    break
                records = self._fetch_works_for_query(
                    issn=issn,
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
            write_checkpoint_csv(Path(checkpoint_dir) / f"crossref_{safe_filename(journal_name)}.csv", journal_records)
        return all_records

    def search_works(self, keyword: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
        """Backward-compatible keyword search placeholder for older callers."""
        return self._fetch_works_for_query(
            issn="",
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
        issn: str,
        journal_name: str,
        keyword: str,
        start_date: str,
        end_date: str,
        rows_per_page: int,
        max_pages: int | None,
        max_records: int | None,
    ) -> list[dict[str, Any]]:
        """Fetch one Crossref ISSN/keyword/date query."""
        records: list[dict[str, Any]] = []
        cursor = "*"
        page_count = 0
        while True:
            if max_pages is not None and page_count >= max_pages:
                break
            if max_records is not None and len(records) >= max_records:
                break
            page_rows = rows_per_page
            if max_records is not None:
                page_rows = max(1, min(page_rows, max_records - len(records)))
            filters = [f"from-pub-date:{start_date}", f"until-pub-date:{end_date}", "type:journal-article"]
            params: dict[str, Any] = {
                "filter": ",".join(filters),
                "cursor": cursor,
                "rows": page_rows,
                "select": "DOI,title,container-title,published-print,published-online,published,issued,type,subtype,abstract,URL,ISSN,publisher,link",
            }
            if keyword:
                params["query.bibliographic"] = keyword
            endpoint = f"/journals/{quote(issn)}/works" if issn else "/works"
            data = self.http.get_json(endpoint, params=params)
            if not data:
                break
            message = data.get("message", {})
            items = message.get("items", [])
            for item in items:
                records.append(_format_crossref_work(item, keyword, journal_name, start_date, end_date))
                if max_records is not None and len(records) >= max_records:
                    break
            page_count += 1
            next_cursor = message.get("next-cursor")
            if not items or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return records


def _first_issn(journal: dict[str, Any]) -> str:
    """Return the first configured ISSN from a journal row."""
    raw_issn = str(journal.get("issn", "") or "").replace(";", "|")
    return next((part.strip() for part in raw_issn.split("|") if part.strip()), "")


def _format_crossref_work(
    item: dict[str, Any],
    keyword: str,
    journal_name: str,
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    """Normalize a Crossref work into the project metadata schema."""
    container_titles = item.get("container-title") or []
    titles = item.get("title") or []
    return {
        "doi": item.get("DOI", ""),
        "title": titles[0] if titles else "",
        "journal": container_titles[0] if container_titles else journal_name,
        "publication_date": _crossref_date(item),
        "publication_type": item.get("subtype") or item.get("type", ""),
        "abstract": item.get("abstract", ""),
        "url": item.get("URL", ""),
        "publisher": item.get("publisher", ""),
        "issn": "|".join(item.get("ISSN", []) or []),
        "source": "crossref",
        "matched_keyword": keyword,
        "query_start_date": start_date,
        "query_end_date": end_date,
        "tdm_links": _crossref_tdm_links(item),
        "crossref_links": _crossref_public_links(item),
    }


def _crossref_date(item: dict[str, Any]) -> str:
    """Return the best Crossref publication date as YYYY-MM-DD or partial date."""
    for key in ("published-online", "published-print", "published", "issued"):
        date_parts = item.get(key, {}).get("date-parts", [])
        if date_parts and date_parts[0]:
            parts = [str(part) for part in date_parts[0]]
            return "-".join(parts)
    return ""


def _crossref_tdm_links(item: dict[str, Any]) -> str:
    """Return Crossref text-mining links as a semicolon-separated string."""
    links = []
    for link in item.get("link", []) or []:
        intended = link.get("intended-application", "")
        url = link.get("URL", "")
        content_type = link.get("content-type", "")
        if intended == "text-mining" and url:
            links.append(f"{content_type}:{url}" if content_type else url)
    return "; ".join(links)


def _crossref_public_links(item: dict[str, Any]) -> str:
    """Return Crossref public full-text link entries with allowed content types."""
    allowed_types = {"application/pdf", "application/xml", "text/xml", "text/plain", "text/html"}
    links = []
    for link in item.get("link", []) or []:
        url = link.get("URL", "")
        content_type = str(link.get("content-type", "") or "").lower()
        if url and content_type in allowed_types:
            links.append(f"{content_type}:{url}")
    return "; ".join(links)
