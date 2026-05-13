"""Keyword versioning and backfill decision helpers."""

from __future__ import annotations

from typing import Any

HISTORICAL_BACKFILL_START = "2020-01-01"


def enabled_keywords(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return enabled keyword entries from configuration."""
    return [item for item in config.get("keywords", []) if item.get("enabled", True)]


def build_keyword_run_plan(config: dict[str, Any], default_end_date: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build incremental/backfill run decisions for keywords.

    TODO: Persist successful run dates after real crawling is implemented.
    """
    run_plan: list[dict[str, Any]] = []
    update_log: list[dict[str, Any]] = []

    for item in enabled_keywords(config):
        keyword = item.get("keyword", "")
        last_run_date = item.get("last_run_date")
        if last_run_date:
            start_date = str(last_run_date)
            run_type = "incremental"
        else:
            start_date = HISTORICAL_BACKFILL_START
            run_type = "historical_backfill"

        decision = {
            "keyword": keyword,
            "start_date": start_date,
            "end_date": default_end_date,
            "run_type": run_type,
        }
        run_plan.append(decision)
        update_log.append({**decision, "status": "planned_placeholder"})

    return run_plan, update_log
