"""Shared utility helpers for psc-literature-crawler."""

from __future__ import annotations

import csv
import importlib.util
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def today_iso() -> str:
    """Return today's date in ISO format."""
    return date.today().isoformat()


def ensure_dir(path: str | Path) -> Path:
    """Create a directory if needed and return it as a Path."""
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def timestamp_for_filename() -> str:
    """Return a filesystem-safe UTC timestamp."""
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def load_yaml_file(path: str | Path) -> dict[str, Any]:
    """Load a small YAML configuration file.

    TODO: Replace the simple fallback parser with strict schema validation when
    the real crawler logic is implemented. The fallback keeps this scaffold
    runnable before a non-programmer has installed dependencies.
    """
    path = Path(path)
    if importlib.util.find_spec("yaml") is not None:
        import yaml

        with path.open("r", encoding="utf-8") as handle:
            return yaml.safe_load(handle) or {}

    if path.name.startswith("keywords") and path.suffix in {".yaml", ".yml"}:
        return _load_keywords_yaml_fallback(path)
    if path.name == "retrieval_config.yaml":
        return _load_retrieval_yaml_fallback(path)
    if path.name == "classification_rules.yaml":
        return _load_classification_rules_yaml_fallback(path)
    return {}


def _load_keywords_yaml_fallback(path: Path) -> dict[str, Any]:
    """Parse the repository's simple keyword YAML without external packages."""
    keywords: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line == "keywords:":
            continue
        if line.startswith("- keyword:"):
            if current:
                keywords.append(current)
            current = {"keyword": _parse_scalar(line.split(":", 1)[1].strip())}
            continue
        if current is not None and ":" in line:
            key, value = line.split(":", 1)
            current[key.strip()] = _parse_scalar(value.strip())

    if current:
        keywords.append(current)
    return {"keywords": keywords}


def _load_retrieval_yaml_fallback(path: Path) -> dict[str, Any]:
    """Parse the repository's simple retrieval YAML without external packages."""
    retrieval: dict[str, Any] = {}
    forbidden_methods: list[str] = []
    in_forbidden_methods = False

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line == "retrieval:":
            continue
        if line == "forbidden_methods:":
            in_forbidden_methods = True
            continue
        if in_forbidden_methods and line.startswith("-"):
            forbidden_methods.append(line.removeprefix("-").strip())
            continue
        in_forbidden_methods = False
        if ":" in line:
            key, value = line.split(":", 1)
            retrieval[key.strip()] = _parse_scalar(value.strip())

    retrieval["forbidden_methods"] = forbidden_methods
    return {"retrieval": retrieval}


def _load_classification_rules_yaml_fallback(path: Path) -> dict[str, Any]:
    """Parse the repository's classification rules YAML without PyYAML."""
    rules: dict[str, Any] = {"topic_categories": {}, "method_categories": {}}
    current_section: str | None = None
    current_category: str | None = None
    in_keywords = False

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip() or raw_line.strip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()

        if indent == 0 and line.endswith(":"):
            section = line.removesuffix(":")
            if section in rules:
                current_section = section
                current_category = None
                in_keywords = False
            continue

        if current_section and indent == 2 and line.endswith(":"):
            current_category = line.removesuffix(":")
            rules[current_section][current_category] = {"description": "", "keywords": []}
            in_keywords = False
            continue

        if current_section and current_category and indent == 4 and line.startswith("description:"):
            rules[current_section][current_category]["description"] = _parse_scalar(line.split(":", 1)[1].strip())
            in_keywords = False
            continue

        if current_section and current_category and indent == 4 and line == "keywords:":
            in_keywords = True
            continue

        if current_section and current_category and in_keywords and indent == 6 and line.startswith("-"):
            keyword = _parse_scalar(line.removeprefix("-").strip())
            if keyword:
                rules[current_section][current_category]["keywords"].append(keyword)

    return rules


def _parse_scalar(value: str) -> Any:
    """Parse a tiny subset of YAML scalar values used by this scaffold."""
    if value == "":
        return None
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    return value.strip('"\'')


def load_csv_rows(path: str | Path) -> list[dict[str, str]]:
    """Load a CSV file into a list of dictionaries."""
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def write_json(path: str | Path, data: Any) -> Path:
    """Write JSON data with stable formatting."""
    path = Path(path)
    ensure_dir(path.parent)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    return path
