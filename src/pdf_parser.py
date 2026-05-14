"""PDF parsing helpers for locally available or permitted public PDFs."""

from __future__ import annotations

from pathlib import Path

import pypdf


def parse_pdf_text(pdf_path: str | Path) -> str:
    """Extract text from a local PDF file with pypdf."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {path}")

    reader = pypdf.PdfReader(str(path))
    pages = []
    for page in reader.pages:
        pages.append(page.extract_text() or "")
    return "\n".join(page for page in pages if page).strip()
