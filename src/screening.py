"""Screening rules for article type and PSC relevance."""

from __future__ import annotations

import re
from collections import Counter
from html import unescape
from typing import Any

SCREEN_DIRECT = "Direct PSC"
SCREEN_MANUAL = "Manual check"
SCREEN_EXCLUDE = "Exclude"

EXCLUDED_PUBLICATION_TERMS = [
    "review",
    "perspective",
    "viewpoint",
    "editorial",
    "comment",
    "news",
    "correction",
    "erratum",
    "roadmap",
    "outlook",
    "account",
    "primer",
    "minireview",
    "progress report",
]

DIRECT_PSC_PHRASES = [
    "perovskite solar cell",
    "perovskite solar cells",
    "perovskite photovoltaics",
    "perovskite photovoltaic",
    "perovskite pv",
    "halide perovskite solar",
    "perovskite silicon tandem",
    "perovskite/silicon tandem",
    "perovskite-si tandem",
    "tandem solar cell",
    "tandem solar cells",
    "solar module",
    "solar modules",
    "photovoltaic module",
    "photovoltaic modules",
]

PV_DEVICE_TERMS = [
    "solar cell",
    "solar cells",
    "photovoltaic",
    "photovoltaics",
    " pv ",
    "pce",
    "power conversion efficiency",
    "j-v",
    "j v",
    "current-voltage",
    "maximum power point",
    "mpp",
    "device stability",
    "operational stability",
    "interface",
    "interfaces",
    "interfacial",
    "passivation",
    "charge transport",
    "hole transport",
    "electron transport",
    "self-assembled monolayer",
    "sam",
    "encapsulation",
    "hysteresis",
    "open-circuit voltage",
    "short-circuit current",
    "fill factor",
]

NON_PV_APPLICATION_TERMS = [
    "light emitting diode",
    "light-emitting diode",
    "leds",
    "led device",
    "led devices",
    "photodetector",
    "photo detector",
    "x-ray detector",
    "x ray detector",
    "radiation detector",
    "photocatalysis",
    "photocatalyst",
    "battery",
    "batteries",
    "supercapacitor",
    "memristor",
    "laser",
]

HALIDE_CONTEXT_TERMS = [
    "halide",
    "iodide",
    "bromide",
    "chloride",
    "methylammonium",
    "formamidinium",
    "cesium lead",
    "lead halide",
    "tin halide",
]

OXIDE_CONTEXT_TERMS = [
    "oxide perovskite",
    "perovskite oxide",
    "batio3",
    "srtio3",
    "latio3",
    "lanio3",
]


def exclude_non_original_research(record: dict[str, Any]) -> tuple[bool, str]:
    """Return whether a record should be excluded as non-original research."""
    title = _normalize_text(record.get("title", ""))
    publication_type = _normalize_text(record.get("publication_type", ""))
    searchable = f"{title} {publication_type}".strip()

    for term in EXCLUDED_PUBLICATION_TERMS:
        if _contains_phrase(searchable, term):
            return True, f"Non-original research type matched: {term}"
    return False, ""


def screen_psc_relevance(record: dict[str, Any]) -> tuple[str, str]:
    """Classify a paper as Direct PSC, Manual check, or Exclude using title and abstract.

    The rules are intentionally conservative: clear PSC/PV device papers are
    marked Direct PSC, clearly unrelated perovskite application areas are
    excluded, and ambiguous records are sent to Manual check.
    """
    text = _record_text(record)
    if not text:
        return SCREEN_MANUAL, "Missing title and abstract"

    has_perovskite = _contains_phrase(text, "perovskite")
    has_halide_context = any(_contains_phrase(text, term) for term in HALIDE_CONTEXT_TERMS)
    has_direct_phrase = any(_contains_phrase(text, phrase) for phrase in DIRECT_PSC_PHRASES)
    has_pv_device_term = any(_contains_phrase(text, term) for term in PV_DEVICE_TERMS)
    has_non_pv_application = any(_contains_phrase(text, term) for term in NON_PV_APPLICATION_TERMS)
    has_oxide_context = any(_contains_phrase(text, term) for term in OXIDE_CONTEXT_TERMS)

    if has_perovskite and (has_direct_phrase or has_pv_device_term):
        return SCREEN_DIRECT, "Perovskite PV/device topic matched"

    if has_non_pv_application and not has_pv_device_term:
        return SCREEN_EXCLUDE, "Unrelated non-PV perovskite application matched"

    if has_oxide_context and not has_halide_context and not has_pv_device_term:
        return SCREEN_EXCLUDE, "Oxide perovskite without halide photovoltaic context"

    if has_perovskite and (has_halide_context or has_oxide_context or has_non_pv_application):
        return SCREEN_MANUAL, "Perovskite context is ambiguous"

    if has_perovskite:
        return SCREEN_MANUAL, "Perovskite mentioned without clear PV device context"

    if has_pv_device_term:
        return SCREEN_MANUAL, "PV device topic without explicit perovskite context"

    return SCREEN_EXCLUDE, "No PSC or perovskite PV context found"


def apply_screening(records: list[dict[str, Any]], debug: bool = True) -> list[dict[str, Any]]:
    """Apply non-original-research exclusion and PSC relevance screening.

    Debug counts are printed after the article-type filtering step and after the
    PSC relevance classification step.
    """
    screened: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    total = len(records)

    for record in records:
        item = dict(record)
        excluded, reason = exclude_non_original_research(item)
        if excluded:
            item["screening_status"] = SCREEN_EXCLUDE
            item["screening_label"] = SCREEN_EXCLUDE
            item["exclusion_reason"] = reason
            item["screening_reason"] = reason
            counts["non_original_excluded"] += 1
        else:
            status, screening_reason = screen_psc_relevance(item)
            item["screening_status"] = status
            item["screening_label"] = status
            item["screening_reason"] = screening_reason
            item["exclusion_reason"] = "" if status != SCREEN_EXCLUDE else screening_reason
            counts[status] += 1
        screened.append(item)

    if debug:
        original_remaining = total - counts["non_original_excluded"]
        print(
            "Screening debug: "
            f"input={total}; "
            f"non_original_excluded={counts['non_original_excluded']}; "
            f"remaining_after_article_type_filter={original_remaining}"
        )
        print(
            "Screening debug: "
            f"direct_psc={counts[SCREEN_DIRECT]}; "
            f"manual_check={counts[SCREEN_MANUAL]}; "
            f"relevance_excluded={counts[SCREEN_EXCLUDE]}; "
            f"total_excluded={counts['non_original_excluded'] + counts[SCREEN_EXCLUDE]}"
        )

    return screened


def _record_text(record: dict[str, Any]) -> str:
    """Return normalized title and abstract text."""
    return _normalize_text(f"{record.get('title', '')} {record.get('abstract', '')}")


def _normalize_text(value: Any) -> str:
    """Normalize text for conservative rule matching."""
    text = unescape(str(value or "")).lower()
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[^a-z0-9+\-/]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return f" {text} " if text else ""


def _contains_phrase(text: str, phrase: str) -> bool:
    """Return whether a normalized phrase appears with conservative boundaries."""
    normalized_phrase = _normalize_text(phrase).strip()
    if not normalized_phrase:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(normalized_phrase)}(?![a-z0-9])", text) is not None
