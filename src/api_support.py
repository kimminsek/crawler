"""Shared API, checkpoint, and error-log helpers."""

from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from utils import ensure_dir


CONNECTIVITY_CHECK_MESSAGE = (
    "Codex cloud internet access appears to be disabled or the required domains are not allowlisted. "
    "Please enable agent internet access for this Codex environment and allow api.crossref.org, "
    "api.openalex.org, and doi.org."
)

CONNECTIVITY_CHECK_TARGETS = [
    {"service": "crossref", "domain": "api.crossref.org", "url": "https://api.crossref.org/"},
    {"service": "openalex", "domain": "api.openalex.org", "url": "https://api.openalex.org/"},
    {"service": "doi", "domain": "doi.org", "url": "https://doi.org/"},
]


def run_connectivity_check(log_path: str | Path, timeout_seconds: int = 10) -> tuple[bool, list[dict[str, Any]]]:
    """Check required public domains and save results to CSV.

    Crossref and OpenAlex must be reachable for metadata collection to proceed.
    DOI resolution is logged as a supporting connectivity check, but it is not
    required for the metadata-only API calls at the start of OA-test mode.
    """
    rows = [_check_connectivity_target(target, timeout_seconds) for target in CONNECTIVITY_CHECK_TARGETS]
    _write_connectivity_log(log_path, rows)
    required_reachable = all(
        row["reachable"] == "true"
        for row in rows
        if row["domain"] in {"api.crossref.org", "api.openalex.org"}
    )
    return required_reachable, rows


def _check_connectivity_target(target: dict[str, str], timeout_seconds: int) -> dict[str, Any]:
    """Run one simple HEAD request and return a log row."""
    row = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "service": target["service"],
        "domain": target["domain"],
        "url": target["url"],
        "method": "HEAD",
        "reachable": "false",
        "status": "",
        "message": "",
    }
    request = Request(target["url"], headers={"User-Agent": "psc-literature-crawler/0.1"}, method="HEAD")
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            row["status"] = str(response.status)
            row["reachable"] = "true"
            row["message"] = "OK"
    except HTTPError as exc:
        row["status"] = str(exc.code)
        row["message"] = str(exc)
        if exc.code not in {403, 407, 408, 429, 500, 502, 503, 504}:
            row["reachable"] = "true"
    except (URLError, TimeoutError, OSError) as exc:
        row["status"] = "request_error"
        row["message"] = str(exc)
    return row


def _write_connectivity_log(path: str | Path, rows: list[dict[str, Any]]) -> Path:
    """Write connectivity check rows to CSV."""
    output_path = Path(path)
    ensure_dir(output_path.parent)
    fieldnames = ["timestamp_utc", "service", "domain", "url", "method", "reachable", "status", "message"]
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return output_path


class ApiErrorLogger:
    """Append API errors to a single CSV file."""

    FIELDNAMES = ["timestamp_utc", "service", "endpoint", "status", "message"]

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        ensure_dir(self.path.parent)

    def log(self, service: str, endpoint: str, status: str, message: str) -> None:
        """Append one API error row."""
        file_exists = self.path.exists()
        with self.path.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.FIELDNAMES)
            if not file_exists:
                writer.writeheader()
            writer.writerow({
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "service": service,
                "endpoint": endpoint,
                "status": status,
                "message": message[:1000],
            })


class JsonApiClient:
    """Small urllib-based JSON API client with polite sleep and retries."""

    def __init__(
        self,
        service: str,
        base_url: str,
        mailto: str | None,
        error_logger: ApiErrorLogger,
        polite_sleep_seconds: float = 1.0,
        max_retries: int = 3,
        timeout_seconds: int = 30,
    ) -> None:
        self.service = service
        self.base_url = base_url.rstrip("/")
        self.mailto = mailto
        self.error_logger = error_logger
        self.polite_sleep_seconds = polite_sleep_seconds
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """GET a JSON endpoint, retry transient errors, and log failures."""
        params = {key: value for key, value in (params or {}).items() if value is not None}
        query = urlencode(params, doseq=True)
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{query}"

        for attempt in range(1, self.max_retries + 1):
            if self.polite_sleep_seconds > 0:
                time.sleep(self.polite_sleep_seconds)
            request = Request(url, headers={"User-Agent": self._user_agent()})
            try:
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    body = response.read().decode("utf-8")
                return json.loads(body)
            except HTTPError as exc:
                message = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
                if exc.code not in {429, 500, 502, 503, 504} or attempt == self.max_retries:
                    self.error_logger.log(self.service, url, str(exc.code), message)
                    return None
                time.sleep(2**attempt)
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt == self.max_retries:
                    self.error_logger.log(self.service, url, "request_error", str(exc))
                    return None
                time.sleep(2**attempt)
        return None

    def _user_agent(self) -> str:
        """Return a polite User-Agent string."""
        if self.mailto:
            return f"psc-literature-crawler/0.1 (mailto:{self.mailto})"
        return "psc-literature-crawler/0.1"


def write_checkpoint_csv(path: str | Path, rows: list[dict[str, Any]]) -> Path:
    """Write a checkpoint CSV, even when there are no rows."""
    path = Path(path)
    ensure_dir(path.parent)
    fieldnames = sorted({key for row in rows for key in row.keys()})
    with path.open("w", encoding="utf-8", newline="") as handle:
        if not fieldnames:
            handle.write("")
            return path
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


def safe_filename(value: str) -> str:
    """Return a short filesystem-safe name."""
    cleaned = "".join(character.lower() if character.isalnum() else "_" for character in value)
    cleaned = "_".join(part for part in cleaned.split("_") if part)
    return cleaned[:80] or "unnamed"
