"""Safe full-text retrieval from explicitly permitted sources only."""

from __future__ import annotations

import csv
import importlib.util
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from pdf_parser import parse_pdf_text
from utils import ensure_dir

RETRIEVAL_STATUSES = {"Retrieved", "Metadata_Only", "Manual_Access_Needed", "Retrieval_Error"}
DEFAULT_FULL_TEXT_OUTPUT_DIR = Path("data/full_text")
MIN_RETRIEVED_TEXT_CHARS = 500
SUPPORTED_CROSSREF_LINK_TYPES = {"application/pdf", "application/xml", "text/xml", "text/plain", "text/html"}
XML_CONTENT_TYPES = {"application/xml", "text/xml", "application/xhtml+xml"}
HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
PLAIN_TEXT_CONTENT_TYPES = {"text/plain"}
SUPPORTED_TEXT_CONTENT_TYPES = ("text/", "application/xml", "text/xml", "application/xhtml", "application/pdf")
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
                _mark_metadata_only(item, log_entry, "skipped_metadata_only_mode")
            else:
                _retrieve_one_paper(item, log_entry, retrieval_config, local_pdf_dir, output_dir)
        except Exception as exc:  # per-paper guard: never stop the whole run
            item["full_text_attempted"] = True
            item["full_text_retrieved"] = False
            item["retrieval_status"] = "Retrieval_Error"
            item["retrieval_source"] = item.get("retrieval_source", "")
            item["retrieval_error"] = "parse_error"
            log_entry.update({
                "retrieval_attempted": True,
                "retrieval_success": False,
                "retrieval_status": "Retrieval_Error",
                "retrieval_source": item.get("retrieval_source", ""),
                "retrieval_error": "parse_error",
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
    log_entry["retrieval_attempted"] = True

    local_pdf = find_local_pdf_by_doi(doi, local_pdf_dir)
    if local_pdf:
        try:
            text = extract_text_from_pdf(local_pdf)
        except Exception:
            text = ""
            item["retrieval_error"] = "parse_error"
            log_entry["retrieval_error"] = "parse_error"
        if len(text.strip()) >= MIN_RETRIEVED_TEXT_CHARS:
            path = save_full_text(doi, text, output_dir)
            _mark_retrieved(item, log_entry, "local_pdf", path, text)
            log_entry.update({
                "selected_url": str(local_pdf),
                "content_type": "application/pdf",
                "text_length": len(text),
            })
            return
        if text.strip():
            item["retrieval_error"] = "text_too_short"
            log_entry["retrieval_error"] = "text_too_short"

    public_candidates = collect_public_fulltext_candidates(item) if str(config.get("mode", "")).lower() == "oa-test" else []
    candidate_groups = _candidate_url_groups(item, config)
    candidate_urls = _flatten_candidate_groups(candidate_groups)
    log_entry["candidate_url_count"] = len(candidate_urls)
    log_entry["candidate_urls"] = "; ".join(candidate_urls)
    log_entry["candidate_url_details"] = _candidate_details(public_candidates) if public_candidates else ""

    if not candidate_urls:
        _mark_metadata_only(item, log_entry, "no_candidate_fulltext_url")
        return

    for retrieval_source, urls, auth_header in candidate_groups:
        result = _retrieve_from_urls(urls, config, auth_header=auth_header)
        _merge_url_attempt_log(log_entry, result)
        if result["text"]:
            path = save_full_text(doi, result["text"], output_dir)
            _mark_retrieved(item, log_entry, retrieval_source, path, result["text"], result["selected_url"])
            _merge_url_attempt_log(log_entry, result)
            return
        if result["retrieval_error"]:
            if item.get("retrieval_error") != "text_too_short" or result["retrieval_error"] == "text_too_short":
                item["retrieval_error"] = result["retrieval_error"]

    if item.get("retrieval_error") == "text_too_short":
        log_entry["retrieval_error"] = "text_too_short"
    _mark_metadata_only(item, log_entry, item.get("retrieval_error") or "request_failed")


def collect_public_fulltext_candidates(row: dict[str, Any]) -> list[dict[str, str]]:
    """Collect explicitly public full-text URL candidates for OA-test retrieval.

    Candidates are built only from metadata-provided URLs and the DOI resolver.
    The returned order is intentionally conservative: direct PDFs first, then
    XML/plain full text, then HTML article pages.
    """
    candidates: list[dict[str, str]] = []

    for link in _parse_crossref_link_candidates(row.get("crossref_links") or row.get("tdm_links")):
        candidates.append(link)

    for field, source in (
        ("primary_location_pdf_url", "openalex_primary_location.pdf_url"),
        ("pdf_url", "openalex_pdf_url"),
        ("location_pdf_urls", "openalex_locations.pdf_url"),
    ):
        for url in _split_url_values(row.get(field)):
            candidates.append(_candidate(url, source, "pdf", "application/pdf"))

    for field, source in (
        ("primary_location_landing_page_url", "openalex_primary_location.landing_page_url"),
        ("landing_page_url", "openalex_landing_page_url"),
        ("openalex_oa_url", "openalex.open_access.oa_url"),
        ("oa_url", "openalex.open_access.oa_url"),
    ):
        for url in _split_url_values(row.get(field)):
            candidates.append(_candidate(url, source, _guess_candidate_kind(url), ""))

    doi_url = str(row.get("doi_url") or _doi_url(row.get("doi", ""))).strip()
    if doi_url:
        candidates.append(_candidate(doi_url, "doi_redirect", "html", ""))

    return _dedupe_and_sort_candidates(candidates)


def _candidate_url_groups(
    item: dict[str, Any],
    config: dict[str, Any],
) -> list[tuple[str, list[str], dict[str, str] | None]]:
    """Return enabled full-text URL candidates grouped by retrieval source."""
    if str(config.get("mode", "")).lower() == "oa-test":
        return [(candidate["source"], [candidate["url"]], None) for candidate in collect_public_fulltext_candidates(item)]

    groups: list[tuple[str, list[str], dict[str, str] | None]] = []
    if config.get("allow_crossref_tdm_links", True):
        groups.append(("crossref_tdm_link", _parse_tdm_links(item.get("tdm_links", "")), None))
    if _publisher_tdm_enabled(config):
        groups.append(("publisher_tdm_api", _publisher_tdm_urls(item), _publisher_auth_header(config)))
    if config.get("allow_explicit_fulltext_urls", True):
        groups.append(("explicit_fulltext_url", _explicit_fulltext_urls(item), None))
    return [(source, urls, auth) for source, urls, auth in groups if urls]


def _candidate(url: Any, source: str, kind: str, content_type: str = "") -> dict[str, str]:
    """Create a normalized public full-text candidate dictionary."""
    normalized_url = str(url or "").strip()
    return {
        "url": normalized_url,
        "source": source,
        "kind": kind or _guess_candidate_kind(normalized_url),
        "content_type": str(content_type or "").lower(),
    }


def _parse_crossref_link_candidates(value: Any) -> list[dict[str, str]]:
    """Parse allowed Crossref metadata link entries into public candidates."""
    candidates: list[dict[str, str]] = []
    if isinstance(value, list):
        raw_values = value
    else:
        raw_values = str(value or "").split(";")

    for raw in raw_values:
        content_type = ""
        url = ""
        if isinstance(raw, dict):
            url = str(raw.get("URL") or raw.get("url") or "").strip()
            content_type = str(raw.get("content-type") or raw.get("content_type") or "").lower().strip()
        else:
            text = str(raw or "").strip()
            if not text:
                continue
            if ":http" in text:
                prefix, suffix = text.split(":http", 1)
                content_type = prefix.lower().strip()
                url = f"http{suffix}".strip()
            else:
                url = text
                content_type = _content_type_from_url(text)
        if not url or content_type not in SUPPORTED_CROSSREF_LINK_TYPES:
            continue
        candidates.append(_candidate(url, f"crossref.link:{content_type}", _kind_from_content_type(content_type, url), content_type))
    return candidates


def _dedupe_and_sort_candidates(candidates: list[dict[str, str]]) -> list[dict[str, str]]:
    """De-duplicate candidate URLs and sort by safe retrieval priority."""
    seen: set[str] = set()
    deduped: list[dict[str, str]] = []
    for candidate in candidates:
        url = candidate.get("url", "").strip()
        if not url or not _is_permitted_url(url):
            continue
        key = url.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    priority = {"pdf": 0, "xml": 1, "text": 1, "html": 2}
    return sorted(deduped, key=lambda candidate: priority.get(candidate.get("kind", "html"), 2))


def _candidate_details(candidates: list[dict[str, str]]) -> str:
    """Return compact candidate details for Retrieval_Log."""
    return "; ".join(
        f"{candidate.get('source', '')}|{candidate.get('kind', '')}|{candidate.get('content_type', '')}|{candidate.get('url', '')}"
        for candidate in candidates
    )


def _kind_from_content_type(content_type: str, url: str = "") -> str:
    """Map content type to candidate retrieval kind."""
    normalized = str(content_type or "").lower().split(";", 1)[0].strip()
    if "pdf" in normalized or url.lower().endswith(".pdf"):
        return "pdf"
    if normalized in XML_CONTENT_TYPES or normalized.endswith("+xml"):
        return "xml"
    if normalized in PLAIN_TEXT_CONTENT_TYPES:
        return "text"
    return "html"


def _guess_candidate_kind(url: str) -> str:
    """Guess candidate kind from URL extension when metadata lacks content type."""
    lower = str(url or "").lower().split("?", 1)[0]
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith((".xml", ".nxml")):
        return "xml"
    if lower.endswith(".txt"):
        return "text"
    return "html"


def _content_type_from_url(url: str) -> str:
    """Infer a minimal content type from a URL extension."""
    kind = _guess_candidate_kind(url)
    return {"pdf": "application/pdf", "xml": "application/xml", "text": "text/plain", "html": "text/html"}.get(kind, "")


def _flatten_candidate_groups(candidate_groups: list[tuple[str, list[str], dict[str, str] | None]]) -> list[str]:
    """Return a de-duplicated ordered list of URL candidates."""
    seen = set()
    urls = []
    for _source, group_urls, _auth in candidate_groups:
        for url in group_urls:
            if url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def _retrieve_from_urls(
    urls: list[str],
    config: dict[str, Any],
    auth_header: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Retrieve text from permitted URLs without cookies, browsers, or login automation."""
    result = _empty_url_result()
    for url in urls:
        result["requested_url"] = url
        result["selected_url"] = url
        if not _is_permitted_url(url):
            result["retrieval_error"] = "request_failed"
            continue
        try:
            fetched = _fetch_url_text(url, timeout_seconds=int(config.get("timeout_seconds", 30)), headers=auth_header or {})
        except HTTPError as exc:
            result["http_status"] = exc.code
            result["retrieval_error"] = "http_403" if exc.code == 403 else "http_404" if exc.code == 404 else "request_failed"
            continue
        except (URLError, TimeoutError, UnicodeDecodeError, OSError) as exc:
            result["retrieval_error"] = "request_failed"
            result["message"] = str(exc)
            continue
        except RuntimeError as exc:
            result["retrieval_error"] = "parse_error"
            result["message"] = str(exc)
            continue
        except Exception as exc:
            result["retrieval_error"] = "parse_error"
            result["message"] = str(exc)
            continue

        result.update({
            "content_type": fetched["content_type"],
            "http_status": fetched["http_status"],
            "text_length": len(fetched["text"]),
            "selected_url": fetched.get("final_url") or url,
            "final_url": fetched.get("final_url") or url,
        })
        if fetched["retrieval_error"]:
            result["retrieval_error"] = fetched["retrieval_error"]
            continue
        if len(fetched["text"].strip()) < MIN_RETRIEVED_TEXT_CHARS:
            result["retrieval_error"] = "text_too_short"
            continue
        result["text"] = fetched["text"].strip()
        result["retrieval_error"] = ""
        return result
    return result


def _empty_url_result() -> dict[str, Any]:
    """Return the default per-URL retrieval attempt result."""
    return {
        "text": "",
        "requested_url": "",
        "selected_url": "",
        "final_url": "",
        "content_type": "",
        "http_status": "",
        "text_length": 0,
        "retrieval_error": "",
        "message": "",
    }


def _fetch_url_text(url: str, timeout_seconds: int, headers: dict[str, str]) -> dict[str, Any]:
    """Fetch URL content as text without cookies or browser automation."""
    request_headers = {"User-Agent": "psc-literature-crawler/0.1"}
    request_headers.update(headers)
    head_result = _head_url(url, timeout_seconds, request_headers)
    content_type = str(head_result.get("content_type", "")).lower().split(";", 1)[0].strip()

    request = Request(url, headers=request_headers, method="GET")
    with urlopen(request, timeout=timeout_seconds) as response:
        response_content_type = response.headers.get("content-type", "").lower().split(";", 1)[0].strip()
        content_type = response_content_type or content_type
        http_status = response.status
        final_url = response.geturl()
        raw = response.read()

    if "pdf" in content_type or final_url.lower().split("?", 1)[0].endswith(".pdf"):
        if _looks_like_pdf(raw):
            return {
                "text": _extract_text_from_pdf_bytes(raw),
                "content_type": content_type or "application/pdf",
                "http_status": http_status,
                "final_url": final_url,
                "retrieval_error": "",
            }
        if _looks_like_html_bytes(raw):
            decoded_html = raw.decode(_charset_from_content_type(response.headers.get("content-type", "")), errors="replace")
            return {
                "text": _extract_html_article_text(decoded_html, final_url),
                "content_type": "text/html",
                "http_status": http_status,
                "final_url": final_url,
                "retrieval_error": "",
            }
        return {
            "text": "",
            "content_type": content_type or "application/pdf",
            "http_status": http_status,
            "final_url": final_url,
            "retrieval_error": "parse_error",
        }
    if not _is_supported_text_content_type(content_type):
        return {"text": "", "content_type": content_type, "http_status": http_status, "final_url": final_url, "retrieval_error": "unsupported_content_type"}

    decoded = raw.decode(_charset_from_content_type(response.headers.get("content-type", "")), errors="replace")
    return {
        "text": _extract_text_from_markup(decoded, content_type, final_url),
        "content_type": content_type,
        "http_status": http_status,
        "final_url": final_url,
        "retrieval_error": "",
    }


def _head_url(url: str, timeout_seconds: int, headers: dict[str, str]) -> dict[str, Any]:
    """Inspect a candidate with HEAD when the server supports it."""
    try:
        request = Request(url, headers=headers, method="HEAD")
        with urlopen(request, timeout=timeout_seconds) as response:
            return {
                "content_type": response.headers.get("content-type", ""),
                "http_status": response.status,
                "final_url": response.geturl(),
            }
    except HTTPError as exc:
        return {"http_status": exc.code, "content_type": exc.headers.get("content-type", "") if exc.headers else ""}
    except (URLError, TimeoutError, OSError):
        return {}


def _charset_from_content_type(content_type: str) -> str:
    """Extract a response charset, defaulting to UTF-8."""
    for part in str(content_type or "").split(";"):
        part = part.strip().lower()
        if part.startswith("charset="):
            return part.split("=", 1)[1] or "utf-8"
    return "utf-8"


def _extract_text_from_markup(raw_text: str, content_type: str, final_url: str) -> str:
    """Parse XML/HTML full text with BeautifulSoup or return plain text directly."""
    normalized_type = str(content_type or "").lower()
    if normalized_type in PLAIN_TEXT_CONTENT_TYPES or normalized_type.startswith("text/plain"):
        return raw_text.strip()
    if normalized_type in XML_CONTENT_TYPES or normalized_type.endswith("+xml"):
        return _extract_xml_text(raw_text)
    if normalized_type in HTML_CONTENT_TYPES or normalized_type.startswith("text/html") or _looks_like_html(raw_text):
        return _extract_html_article_text(raw_text, final_url)
    return raw_text.strip()


def _extract_xml_text(raw_text: str) -> str:
    """Extract readable text from XML full-text documents."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw_text, "xml")
    for tag in soup(["xref", "ref-list", "table-wrap", "fig", "permissions", "license"]):
        tag.decompose()
    body = soup.find("body") or soup.find("article") or soup
    return _clean_text(body.get_text(" ", strip=True))


def _extract_html_article_text(raw_text: str, final_url: str) -> str:
    """Extract readable article text from public OA article HTML pages."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw_text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()

    host = urlparse(final_url).netloc.lower()
    selectors: list[str]
    if "nature.com" in host:
        selectors = ["div.c-article-body", "article", "main"]
    elif "science.org" in host or "advances.sciencemag.org" in host:
        selectors = ["article", "div.article__body", "section.article__body", "main"]
    elif "wiley.com" in host or "onlinelibrary.wiley.com" in host:
        selectors = ["section.article-section__full", "div.article__body", "article", "main"]
    else:
        selectors = ["article", "main", "div[role='main']"]

    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            text = _clean_text(node.get_text(" ", strip=True))
            if text:
                return text
    return _clean_text(soup.get_text(" ", strip=True))


def _looks_like_html(raw_text: str) -> bool:
    """Return whether text appears to be HTML."""
    lower = raw_text[:500].lower()
    return "<html" in lower or "<!doctype html" in lower or "<article" in lower


def _looks_like_html_bytes(raw: bytes) -> bool:
    """Return whether response bytes appear to be HTML despite PDF metadata."""
    prefix = raw[:500].lstrip().lower()
    return prefix.startswith((b"<!doctype html", b"<html")) or b"<article" in prefix


def _looks_like_pdf(raw: bytes) -> bool:
    """Return whether response bytes have a PDF file signature."""
    return raw[:1024].lstrip().startswith(b"%PDF-")


def _clean_text(text: str) -> str:
    """Normalize whitespace in extracted article text."""
    return re.sub(r"\s+", " ", text or "").strip()


def _merge_url_attempt_log(log_entry: dict[str, Any], result: dict[str, Any]) -> None:
    """Copy URL-attempt diagnostics into a retrieval log row."""
    for key in ("requested_url", "selected_url", "final_url", "content_type", "http_status", "text_length", "retrieval_error"):
        if result.get(key) not in {None, ""}:
            log_entry[key] = result.get(key)


def _is_supported_text_content_type(content_type: str) -> bool:
    """Return whether a response content type can be treated as text."""
    if not content_type:
        return True
    return content_type.startswith(SUPPORTED_TEXT_CONTENT_TYPES) or content_type in {"application/octet-stream"}


def _extract_text_from_pdf_bytes(raw: bytes) -> str:
    """Extract text from downloaded PDF bytes using the local PDF parser."""
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
        handle.write(raw)
        temp_path = Path(handle.name)
    try:
        return extract_text_from_pdf(temp_path)
    finally:
        temp_path.unlink(missing_ok=True)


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
        "retrieval_attempted": True,
        "retrieval_success": True,
        "retrieval_status": "Retrieved",
        "retrieval_source": source,
        "full_text_path": str(path),
        "source_url": source_url,
        "selected_url": source_url,
        "text_length": len(text),
        "retrieval_error": "",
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
        "retrieval_attempted": True,
        "retrieval_success": False,
        "retrieval_status": "Metadata_Only",
        "retrieval_source": "",
        "full_text_path": "",
        "source_url": "",
        "retrieval_error": message,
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
        "doi_url": item.get("doi_url", "") or _doi_url(item.get("doi", "")),
        "title": item.get("title", ""),
        "journal": item.get("journal", ""),
        "retrieval_attempted": False,
        "retrieval_success": False,
        "retrieval_status": item.get("retrieval_status", "Metadata_Only"),
        "retrieval_source": item.get("retrieval_source", ""),
        "candidate_url_count": 0,
        "candidate_urls": "",
        "candidate_url_details": "",
        "requested_url": "",
        "selected_url": "",
        "final_url": "",
        "content_type": "",
        "http_status": "",
        "text_length": 0,
        "retrieval_error": item.get("retrieval_error", ""),
        "full_text_path": item.get("full_text_path", ""),
        "source_url": "",
        "message": "",
    }


def _doi_url(doi: Any) -> str:
    """Return a DOI URL for log rows when metadata does not already include one."""
    normalized = str(doi or "").strip()
    if not normalized:
        return ""
    if normalized.lower().startswith(("https://doi.org/", "http://doi.org/")):
        return normalized
    return f"https://doi.org/{normalized}"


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
