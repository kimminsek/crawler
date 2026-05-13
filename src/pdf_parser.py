"""Placeholder PDF parsing helpers."""

from __future__ import annotations

from pathlib import Path


def parse_pdf_text(pdf_path: str | Path) -> str:
    """Extract text from a local PDF file.

    TODO: Use pypdf or another permitted local parser to extract full text.
    """
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {path}")
    return ""
