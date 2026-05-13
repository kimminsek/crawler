"""Safe full-text retrieval from explicitly permitted sources only."""

from __future__ import annotations

import csv
import importlib.util
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from utils import ensure_dir

RETRIEVAL_STATUSES = {"Retrieved", "Metadata_Only", "Manual_Access_Needed", "Retrieval_Error"}
DEFAULT_FULL_TEXT_OUTPUT_DIR = Path("data/full_texts")
FULL_TEXT_COLUMNS = [
    "full_text_attempted",
    "full_text_retrieved",
    "retrieval_status",
    "retrieval_source",
    "full_text_path",
    "retrieval_error",
]


class FullTextRetriever:
    """Retrieve or resolve full-text status without unsafe access methods."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = _retrieval_config(config)
        self.local_pdf_dir = Path(self.config.get("local_pdf_dir", "data/local_pdfs"))
        self.output_dir = Path(self.config.get("full_text_output_dir", DEFAULT_FULL_TEXT_OUTPUT_DIR))
        self.allow_crossref_tdm_links = bool(self.config.get("allow_crossref_tdm_links", True))
        self.allow_publisher_tdm_apis = bool(self.config.get("allow_publisher_tdm_apis", False))
        self.allow_explicit_fulltext_urls = bool(self.config.get("allow_explicit_fulltext_urls", True))
        self.timeout_seconds = int(self.config.get("timeout_seconds", os.getenv("PSC_CRAWLER_API_TIMEOUT_SECONDS", "30")))

    def apply(self, records: list[dict[str, Any]], mode: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Apply safe full-text retrieval/status resolution to a list of records."""
        config = {"retrieval": {**self.config, "mode": mode}}
        updated_records, retrieval_log = retrieve_full_texts(records, config)
        return _records_from_table(updated_records), _records_from_table(retrieval_log)


def retrieve_full_texts(papers_df: Any, config: dict[str, Any] | None) -> tuple[Any, Any]:
    """Retrieve full text for every paper from permitted sources only.

    The input and output are pandas DataFrames when pandas/DataFrame objects are
    available. List-of-dict inputs are also supported for the CLI pipeline. One
    paper failing never stops the whole run; the error is stored in that row and
    in the retrieval log.
    """
    original_is_dataframe = _is_dataframe_like(papers_df)
    papers = _records_from_table(papers_df)
    retrieval_config = _retrieval_config(config)
    mode = str(retrieval_config.get("mode", "fulltext"))
    output_dir = Path(retrieval_config.get("full_text_output_dir", DEFAULT_FULL_TEXT_OUTPUT_DIR))
    local_pdf_dir = Path(retrieval_config.get("local_pdf_dir", "data/local_pdfs"))
    log_path = retrieval_config.get("retrieval_log_csv")

    updated: list[dict[str, Any]] = []
    retrieval_log: list[dict[str, Any]] = []

    for paper in papers:
        item = dict(paper)
        _ensure_retrieval_columns(item)
        log_entry = _new_log_entry(item)

        try:
            if mode == "metadata-only":
                _mark_metadata_only(item, log_entry, "Full-text retrieval disabled in metadata-only mode")
            else:
                _retrieve_one_paper(item, log_entry, retrieval_config, local_pdf_dir, output_dir)
        except Exception as exc:  # per-paper guard: never stop the whole run
            item["full_text_attempted"] = True
            item["full_text_retrieved"] = False
            item["retrieval_status"] = "Retrieval_Error"
            item["retrieval_source"] = item.get("retrieval_source", "")
            item["retrieval_error"] = str(exc)
            log_entry.update({
                "retrieval_status": "Retrieval_Error",
                "retrieval_source": item.get("retrieval_source", ""),
                "message": str(exc),
            })

        updated.append(item)
        retrieval_log.append(log_entry)
        if log_path:
            _append_retrieval_log_csv(log_path, log_entry)

    return _table_like(updated, papers_df, original_is_dataframe), _table_like(retrieval_log, papers_df, original_is_dataframe)


def find_local_pdf_by_doi(doi: str, local_pdf_dir: str | Path) -> Path | None:
    """Find a user-provided local PDF matching a DOI-derived safe filename."""
    if not doi:
        return None
    directory = Path(local_pdf_dir)
    if not directory.exists() or not directory.is_dir():
        return None

    safe_name = make_safe_doi_filename(doi)
    direct_candidates = [directory / f"{safe_name}.pdf", directory / safe_name / "paper.pdf"]
    for candidate in direct_candidates:
        if candidate.exists() and candidate.is_file():
            return candidate

    for candidate in directory.rglob("*.pdf"):
        candidate_stem = make_safe_doi_filename(candidate.stem)
        if candidate_stem == safe_name or safe_name in candidate_stem:
            return candidate
    return None


def extract_text_from_pdf(pdf_path: str | Path) -> str:
    """Extract text from a local PDF using pypdf when installed."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {path}")
    if importlib.util.find_spec("pypdf") is None:
        raise RuntimeError("pypdf is not installed; install requirements.txt before extracting PDF text")

    import pypdf

    reader = pypdf.PdfReader(str(path))
    pages = []
    for page in reader.pages:
        pages.append(page.extract_text() or "")
    return "\n".join(page for page in pages if page).strip()


def save_full_text(doi: str, text: str, output_dir: str | Path) -> Path:
    """Save retrieved full text as UTF-8 text and return its path."""
    if not text.strip():
        raise ValueError("Cannot save empty full text")
    directory = ensure_dir(output_dir)
    path = directory / f"{make_safe_doi_filename(doi)}.txt"
    path.write_text(text, encoding="utf-8")
    return path


def make_safe_doi_filename(doi: str) -> str:
    """Convert a DOI into a filesystem-safe filename stem."""
    value = str(doi or "").strip().lower()
    value = value.removeprefix("https://doi.org/").removeprefix("http://doi.org/").removeprefix("doi:")
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return value[:160] or "missing_doi"


def resolve_fulltext_for_records(
    records: list[dict[str, Any]],
    config: dict[str, Any] | None,
    mode: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve full-text retrieval status for records in the main pipeline."""
    retrieval_config = {"retrieval": {**_retrieval_config(config), "mode": mode}}
    updated, log = retrieve_full_texts(records, retrieval_config)
    return _records_from_table(updated), _records_from_table(log)


def _retrieve_one_paper(
    item: dict[str, Any],
    log_entry: dict[str, Any],
    config: dict[str, Any],
    local_pdf_dir: Path,
    output_dir: Path,
) -> None:
    """Retrieve one paper from the permitted source sequence."""
    doi = str(item.get("doi", "") or "")
    item["full_text_attempted"] = True

    local_pdf = find_local_pdf_by_doi(doi, local_pdf_dir)
    if local_pdf:
        try:
            text = extract_text_from_pdf(local_pdf)
        except Exception as exc:
            text = ""
            item["retrieval_error"] = f"Local PDF extraction failed for {local_pdf}: {exc}"
        if text:
            path = save_full_text(doi, text, output_dir)
            _mark_retrieved(item, log_entry, "local_pdf", path, text)
            return
        item["retrieval_error"] = item.get("retrieval_error") or f"Local PDF contained no extractable text: {local_pdf}"

    if config.get("allow_crossref_tdm_links", True):
        text, source_url, error = _retrieve_from_urls(_parse_tdm_links(item.get("tdm_links", "")), config)
        if text:
            path = save_full_text(doi, text, output_dir)
            _mark_retrieved(item, log_entry, "crossref_tdm_link", path, text, source_url)
            return
        if error:
            item["retrieval_error"] = error

    if _publisher_tdm_enabled(config):
        text, source_url, error = _retrieve_from_urls(
            _publisher_tdm_urls(item),
            config,
            auth_header=_publisher_auth_header(config),
        )
        if text:
            path = save_full_text(doi, text, output_dir)
            _mark_retrieved(item, log_entry, "publisher_tdm_api", path, text, source_url)
            return
        if error:
            item["retrieval_error"] = error

    if config.get("allow_explicit_fulltext_urls", True):
        text, source_url, error = _retrieve_from_urls(_explicit_fulltext_urls(item), config)
        if text:
            path = save_full_text(doi, text, output_dir)
            _mark_retrieved(item, log_entry, "explicit_fulltext_url", path, text, source_url)
            return
        if error:
            item["retrieval_error"] = error

    message = item.get("retrieval_error", "No permitted full-text source retrieved text")
    _mark_metadata_only(item, log_entry, message)


def _retrieve_from_urls(
    urls: list[str],
    config: dict[str, Any],
    auth_header: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    """Retrieve text from permitted URLs without cookies, browsers, or login automation."""
    last_error = ""
    for url in urls:
        if not _is_permitted_url(url):
            last_error = f"Skipped non-http(s) URL: {url}"
            continue
        try:
            text = _fetch_url_text(url, timeout_seconds=int(config.get("timeout_seconds", 30)), headers=auth_header or {})
        except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, RuntimeError) as exc:
            last_error = f"{url}: {exc}"
            continue
        if text.strip():
            return text.strip(), url, ""
        last_error = f"{url}: empty response"
    return "", "", last_error


def _fetch_url_text(url: str, timeout_seconds: int, headers: dict[str, str]) -> str:
    """Fetch URL content as text without cookies or browser automation."""
    request_headers = {"User-Agent": "psc-literature-crawler/0.1"}
    request_headers.update(headers)
    request = Request(url, headers=request_headers)
    with urlopen(request, timeout=timeout_seconds) as response:
        content_type = response.headers.get("content-type", "").lower()
        raw = response.read()
    if "pdf" in content_type or url.lower().endswith(".pdf"):
        return _extract_text_from_pdf_bytes(raw)
    return raw.decode("utf-8", errors="replace")


def _extract_text_from_pdf_bytes(raw: bytes) -> str:
    """Extract text from downloaded PDF bytes using pypdf when installed."""
    if importlib.util.find_spec("pypdf") is None:
        raise RuntimeError("pypdf is not installed; cannot extract downloaded PDF text")
    from io import BytesIO

    import pypdf

    reader = pypdf.PdfReader(BytesIO(raw))
    pages = []
    for page in reader.pages:
        pages.append(page.extract_text() or "")
    return "\n".join(page for page in pages if page).strip()


def _mark_retrieved(
    item: dict[str, Any],
    log_entry: dict[str, Any],
    source: str,
    path: Path,
    text: str,
    source_url: str = "",
) -> None:
    """Mark one paper as retrieved."""
    item["full_text_attempted"] = True
    item["full_text_retrieved"] = True
    item["retrieval_status"] = "Retrieved"
    item["retrieval_source"] = source
    item["full_text_path"] = str(path)
    item["retrieval_error"] = ""
    item["full_text"] = text
    log_entry.update({
        "retrieval_status": "Retrieved",
        "retrieval_source": source,
        "full_text_path": str(path),
        "source_url": source_url,
        "message": "Retrieved full text",
    })


def _mark_metadata_only(item: dict[str, Any], log_entry: dict[str, Any], message: str) -> None:
    """Mark one paper as metadata-only."""
    item["full_text_retrieved"] = False
    item["retrieval_status"] = "Metadata_Only"
    item["retrieval_source"] = ""
    item["full_text_path"] = ""
    item["retrieval_error"] = message
    log_entry.update({
        "retrieval_status": "Metadata_Only",
        "retrieval_source": "",
        "full_text_path": "",
        "source_url": "",
        "message": message,
    })


def _ensure_retrieval_columns(item: dict[str, Any]) -> None:
    """Ensure all required retrieval columns exist."""
    defaults = {
        "full_text_attempted": False,
        "full_text_retrieved": False,
        "retrieval_status": "Metadata_Only",
        "retrieval_source": "",
        "full_text_path": "",
        "retrieval_error": "",
    }
    for key, value in defaults.items():
        item.setdefault(key, value)


def _new_log_entry(item: dict[str, Any]) -> dict[str, Any]:
    """Create a retrieval log row."""
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "doi": item.get("doi", ""),
        "title": item.get("title", ""),
        "retrieval_status": item.get("retrieval_status", "Metadata_Only"),
        "retrieval_source": item.get("retrieval_source", ""),
        "full_text_path": item.get("full_text_path", ""),
        "source_url": "",
        "message": "",
    }


def _retrieval_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Return the retrieval subsection when present."""
    if not config:
        return {}
    retrieval = config.get("retrieval")
    if isinstance(retrieval, dict):
        merged = dict(retrieval)
        for key, value in config.items():
            if key != "retrieval":
                merged.setdefault(key, value)
        return merged
    return dict(config)


def _parse_tdm_links(value: Any) -> list[str]:
    """Parse Crossref TDM links from strings, dicts, or list-like metadata."""
    raw_values = value if isinstance(value, list) else str(value or "").split(";")
    urls = []
    for raw in raw_values:
        if isinstance(raw, dict):
            text = str(raw.get("URL") or raw.get("url") or "").strip()
        else:
            text = str(raw).strip()
        if not text:
            continue
        if ":http" in text:
            text = text[text.index("http") :]
        urls.append(text)
    return urls


def _split_url_values(value: Any) -> list[str]:
    """Split URL metadata values that may be strings or lists."""
    if isinstance(value, list):
        raw_values = value
    else:
        raw_values = str(value or "").replace(";", "|").split("|")
    urls = []
    for raw in raw_values:
        if isinstance(raw, dict):
            text = str(raw.get("URL") or raw.get("url") or "").strip()
        else:
            text = str(raw).strip()
        if text:
            urls.append(text)
    return urls


def _explicit_fulltext_urls(item: dict[str, Any]) -> list[str]:
    """Return explicitly permitted full-text URLs from metadata fields."""
    urls: list[str] = []
    for field in ("explicit_fulltext_url", "explicit_full_text_url", "full_text_url", "fulltext_url", "pdf_url"):
        urls.extend(_split_url_values(item.get(field)))
    return urls


def _publisher_tdm_urls(item: dict[str, Any]) -> list[str]:
    """Return publisher TDM API URLs from explicit metadata fields."""
    urls: list[str] = []
    for field in ("publisher_tdm_url", "publisher_tdm_api_url"):
        urls.extend(_split_url_values(item.get(field)))
    return urls


def _publisher_tdm_enabled(config: dict[str, Any]) -> bool:
    """Return whether publisher TDM APIs may be used."""
    if not config.get("allow_publisher_tdm_apis", False):
        return False
    key = os.getenv(str(config.get("publisher_api_key_env", "PUBLISHER_TDM_API_KEY")), "")
    token = os.getenv(str(config.get("publisher_api_token_env", "PUBLISHER_TDM_API_TOKEN")), "")
    return bool(key or token)


def _publisher_auth_header(config: dict[str, Any]) -> dict[str, str]:
    """Build an authorization header only from explicitly configured env vars."""
    token = os.getenv(str(config.get("publisher_api_token_env", "PUBLISHER_TDM_API_TOKEN")), "")
    key = os.getenv(str(config.get("publisher_api_key_env", "PUBLISHER_TDM_API_KEY")), "")
    if token:
        return {"Authorization": f"Bearer {token}"}
    if key:
        return {"X-API-Key": key}
    return {}


def _is_permitted_url(url: str) -> bool:
    """Allow only normal HTTP(S) URLs."""
    normalized = url.strip().lower()
    return normalized.startswith("https://") or normalized.startswith("http://")


def _append_retrieval_log_csv(path: str | Path, row: dict[str, Any]) -> None:
    """Append one row to a retrieval-log CSV."""
    output_path = Path(path)
    ensure_dir(output_path.parent)
    file_exists = output_path.exists()
    fieldnames = sorted(row.keys())
    with output_path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def _is_dataframe_like(value: Any) -> bool:
    """Return whether an object looks like a pandas DataFrame."""
    return hasattr(value, "to_dict") and hasattr(value, "columns")


def _records_from_table(table: Any) -> list[dict[str, Any]]:
    """Convert a DataFrame-like or list-like table to records."""
    if _is_dataframe_like(table):
        return [dict(row) for row in table.to_dict(orient="records")]
    return [dict(row) for row in (table or [])]


def _table_like(records: list[dict[str, Any]], original: Any, original_is_dataframe: bool) -> Any:
    """Return records as a DataFrame when the input was DataFrame-like."""
    if original_is_dataframe and importlib.util.find_spec("pandas") is not None:
        import pandas as pd

        return pd.DataFrame(records)
    return records
