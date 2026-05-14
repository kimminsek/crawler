"""Config-driven topic and method classification."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from utils import PROJECT_ROOT, load_yaml_file

UNCLASSIFIED_TOPIC = "Unclassified"
UNCLASSIFIED_METHOD = "Not specified in available text"


def load_classification_rules(rule_path: str | Path | None = None) -> dict[str, Any]:
    """Load topic/method classification rules from YAML configuration."""
    path = Path(rule_path) if rule_path else PROJECT_ROOT / "config" / "classification_rules.yaml"
    return _load_classification_rules_cached(str(path.resolve()))


@lru_cache(maxsize=8)
def _load_classification_rules_cached(rule_path: str) -> dict[str, Any]:
    """Cached YAML loader for classification rules."""
    return load_yaml_file(rule_path)


def classify_labels(text: str, categories: dict[str, Any]) -> tuple[str, dict[str, list[str]]]:
    """Classify text against configurable categories.

    Matching is case-insensitive. A text can match multiple labels. Returned
    labels are semicolon-separated, and keyword hits are grouped by label.
    """
    normalized_text = str(text or "").lower()
    labels: list[str] = []
    keyword_hits: dict[str, list[str]] = {}

    for label, category_config in categories.items():
        keywords = category_config.get("keywords", []) if isinstance(category_config, dict) else []
        hits = []
        for keyword in keywords:
            keyword_text = str(keyword or "").strip()
            if keyword_text and keyword_text.lower() in normalized_text:
                hits.append(keyword_text)
        if hits:
            labels.append(label)
            keyword_hits[label] = hits

    return "; ".join(labels), keyword_hits


def classify_topic_and_method(
    classification_text: str,
    rule_path: str | Path | None = None,
) -> dict[str, str]:
    """Classify topic and method labels using prepared classification text."""
    rules = load_classification_rules(rule_path)
    topic_labels, topic_hits = classify_labels(classification_text, rules.get("topic_categories", {}))
    method_labels, method_hits = classify_labels(classification_text, rules.get("method_categories", {}))
    combined_hits = {**topic_hits, **method_hits}

    return {
        "topic_category": topic_labels or UNCLASSIFIED_TOPIC,
        "core_method": method_labels or UNCLASSIFIED_METHOD,
        "classification_keyword_hits": _format_keyword_hits(combined_hits),
    }


def classify_topic(record: dict[str, Any], rules: dict[str, Any] | None = None) -> str:
    """Return topic category labels from classification rules."""
    active_rules = rules or load_classification_rules()
    labels, _hits = classify_labels(_record_classification_text(record), active_rules.get("topic_categories", {}))
    return labels or UNCLASSIFIED_TOPIC


def classify_method(record: dict[str, Any], rules: dict[str, Any] | None = None) -> str:
    """Return method category labels from classification rules."""
    active_rules = rules or load_classification_rules()
    labels, _hits = classify_labels(_record_classification_text(record), active_rules.get("method_categories", {}))
    return labels or UNCLASSIFIED_METHOD


def add_topic_method_labels(records: list[dict[str, Any]], rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Add topic and method labels to records using configurable rules."""
    active_rules = rules or load_classification_rules()
    labeled = []
    for record in records:
        item = dict(record)
        topic_labels, topic_hits = classify_labels(_record_classification_text(item), active_rules.get("topic_categories", {}))
        method_labels, method_hits = classify_labels(_record_classification_text(item), active_rules.get("method_categories", {}))
        item["topic_category"] = topic_labels or UNCLASSIFIED_TOPIC
        item["core_method"] = method_labels or UNCLASSIFIED_METHOD
        item["method_category"] = item["core_method"]
        item["classification_keyword_hits"] = _format_keyword_hits({**topic_hits, **method_hits})
        labeled.append(item)
    return labeled


def _record_classification_text(record: dict[str, Any]) -> str:
    """Return only the prepared dataset classification_text field."""
    return str(record.get("classification_text", "") or "")


def _format_keyword_hits(keyword_hits: dict[str, list[str]]) -> str:
    """Format grouped keyword hits as 'Label:kw1, kw2; Other:kw3'."""
    parts = []
    for label, hits in keyword_hits.items():
        if hits:
            parts.append(f"{label}:{', '.join(hits)}")
    return "; ".join(parts)
