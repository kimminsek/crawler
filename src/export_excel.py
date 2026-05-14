"""Multi-sheet Excel export with a CSV fallback."""

from __future__ import annotations

import csv
import importlib.util
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape
from typing import Any

from utils import ensure_dir

DIRECT_PSC_STATUSES = {"Direct PSC", "Direct_PSC"}
MANUAL_CHECK_STATUSES = {"Manual check", "Manual_Check"}
EXCLUDED_STATUSES = {"Exclude", "Excluded"}

SHEET_NAMES = [
    "Master_All",
    "Direct_PSC_All",
    "Text_Dataset_Index",
    "Topic_Method_Classified",
    "FullText_Retrieved",
    "Metadata_Only",
    "Manual_Access_Needed",
    "Manual_Check",
    "Excluded",
    "Retrieval_Log",
    "Classification_Log",
    "Keyword_Config",
    "Keyword_Update_Log",
    "Field_Discovery_Journals",
    "Coverage_Check",
    "DOI_Issues",
    "Pipeline_Counts",
]

TEXT_DATASET_INDEX_COLUMNS = [
    "doi",
    "doi_url",
    "title",
    "journal",
    "publication_date",
    "retrieval_status",
    "retrieval_source",
    "full_text_path",
    "text_available",
    "classification_text_source",
]

TOPIC_METHOD_CLASSIFIED_COLUMNS = [
    "doi",
    "doi_url",
    "title",
    "journal",
    "publication_date",
    "psc_relevance",
    "retrieval_status",
    "classification_text_source",
    "topic_category",
    "core_method",
    "classification_keyword_hits",
    "classification_status",
]

PIPELINE_COUNTS_COLUMNS = ["step_name", "input_count", "output_count", "removed_count", "notes"]

SHEET_COLUMNS = {
    "Text_Dataset_Index": TEXT_DATASET_INDEX_COLUMNS,
    "Topic_Method_Classified": TOPIC_METHOD_CLASSIFIED_COLUMNS,
    "Pipeline_Counts": PIPELINE_COUNTS_COLUMNS,
}

MAX_EXCEL_COLUMN_WIDTH = 60
MIN_EXCEL_COLUMN_WIDTH = 10


def build_workbook_sheets(
    records: list[dict[str, Any]],
    retrieval_log: list[dict[str, Any]],
    keyword_config: list[dict[str, Any]],
    keyword_update_log: list[dict[str, Any]],
    field_discovery_journals: list[dict[str, Any]],
    coverage_check: list[dict[str, Any]],
    doi_issues: list[dict[str, Any]],
    classification_log: list[dict[str, Any]] | None = None,
    text_dataset_index: list[dict[str, Any]] | None = None,
    pipeline_counts: list[dict[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Create the standard workbook sheet mapping for the revised pipeline."""
    master_records = _strip_long_text(records)
    text_index_rows = _project_rows(text_dataset_index or [], TEXT_DATASET_INDEX_COLUMNS)
    classified_rows = _project_rows(master_records, TOPIC_METHOD_CLASSIFIED_COLUMNS)

    return {
        "Master_All": master_records,
        "Direct_PSC_All": [r for r in master_records if _screening_status(r) in DIRECT_PSC_STATUSES],
        "Text_Dataset_Index": text_index_rows,
        "Topic_Method_Classified": classified_rows,
        "FullText_Retrieved": [r for r in master_records if r.get("retrieval_status") == "Retrieved"],
        "Metadata_Only": [r for r in master_records if r.get("retrieval_status") == "Metadata_Only"],
        "Manual_Access_Needed": [r for r in master_records if r.get("retrieval_status") == "Manual_Access_Needed"],
        "Manual_Check": [r for r in master_records if _screening_status(r) in MANUAL_CHECK_STATUSES],
        "Excluded": [r for r in master_records if _screening_status(r) in EXCLUDED_STATUSES],
        "Retrieval_Log": retrieval_log,
        "Classification_Log": classification_log or [],
        "Keyword_Config": keyword_config,
        "Keyword_Update_Log": keyword_update_log,
        "Field_Discovery_Journals": field_discovery_journals,
        "Coverage_Check": coverage_check,
        "DOI_Issues": doi_issues,
        "Pipeline_Counts": _project_rows(pipeline_counts or [], PIPELINE_COUNTS_COLUMNS),
    }


def export_workbook(sheets: dict[str, list[dict[str, Any]]], output_path: str | Path) -> Path:
    """Export sheets to Excel when available; otherwise write CSV files."""
    output_path = Path(output_path)
    ensure_dir(output_path.parent)

    if _excel_dependencies_available():
        return _write_excel(sheets, output_path)
    if output_path.suffix.lower() == ".xlsx":
        return _write_minimal_xlsx(sheets, output_path)

    fallback_dir = output_path.with_suffix("")
    ensure_dir(fallback_dir)
    for sheet_name in SHEET_NAMES:
        _write_csv(fallback_dir / f"{sheet_name}.csv", sheets.get(sheet_name, []), columns=SHEET_COLUMNS.get(sheet_name))
    return fallback_dir


def _excel_dependencies_available() -> bool:
    """Return whether optional Excel writer dependencies are installed."""
    return importlib.util.find_spec("pandas") is not None and importlib.util.find_spec("openpyxl") is not None


def _write_excel(sheets: dict[str, list[dict[str, Any]]], output_path: Path) -> Path:
    """Write the configured sheets to an Excel workbook with basic formatting."""
    import pandas as pd

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for sheet_name in SHEET_NAMES:
            rows = sheets.get(sheet_name, [])
            columns = SHEET_COLUMNS.get(sheet_name)
            pd.DataFrame(rows, columns=columns).to_excel(writer, sheet_name=sheet_name, index=False)
            _format_worksheet(writer.sheets[sheet_name])
    return output_path


def _format_worksheet(worksheet: Any) -> None:
    """Apply readable defaults to one Excel worksheet."""
    worksheet.freeze_panes = "A2"
    if worksheet.max_row >= 1 and worksheet.max_column >= 1:
        worksheet.auto_filter.ref = worksheet.dimensions

    for column_cells in worksheet.columns:
        header_cell = column_cells[0]
        column_letter = header_cell.column_letter
        max_length = max(len(str(cell.value or "")) for cell in column_cells)
        worksheet.column_dimensions[column_letter].width = min(
            max(max_length + 2, MIN_EXCEL_COLUMN_WIDTH),
            MAX_EXCEL_COLUMN_WIDTH,
        )


def _write_minimal_xlsx(sheets: dict[str, list[dict[str, Any]]], output_path: Path) -> Path:
    """Write a dependency-free XLSX workbook when pandas/openpyxl are unavailable."""
    ensure_dir(output_path.parent)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types_xml())
        archive.writestr("_rels/.rels", _root_relationships_xml())
        archive.writestr("docProps/app.xml", _app_xml())
        archive.writestr("docProps/core.xml", _core_xml())
        archive.writestr("xl/workbook.xml", _workbook_xml())
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_relationships_xml())
        archive.writestr("xl/styles.xml", _styles_xml())
        for index, sheet_name in enumerate(SHEET_NAMES, start=1):
            rows = sheets.get(sheet_name, [])
            columns = SHEET_COLUMNS.get(sheet_name) or _fieldnames_for_rows(rows)
            archive.writestr(f"xl/worksheets/sheet{index}.xml", _worksheet_xml(rows, columns))
    return output_path


def _content_types_xml() -> str:
    worksheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for index, _sheet_name in enumerate(SHEET_NAMES, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        f'{worksheet_overrides}'
        '</Types>'
    )


def _root_relationships_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '</Relationships>'
    )


def _workbook_xml() -> str:
    sheets_xml = "".join(
        f'<sheet name="{_xml(_safe_sheet_name(sheet_name))}" sheetId="{index}" r:id="rId{index}"/>'
        for index, sheet_name in enumerate(SHEET_NAMES, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{sheets_xml}</sheets>'
        '</workbook>'
    )


def _workbook_relationships_xml() -> str:
    worksheet_relationships = "".join(
        f'<Relationship Id="rId{index}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{index}.xml"/>'
        for index, _sheet_name in enumerate(SHEET_NAMES, start=1)
    )
    style_id = len(SHEET_NAMES) + 1
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{worksheet_relationships}'
        f'<Relationship Id="rId{style_id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )


def _worksheet_xml(rows: list[dict[str, Any]], columns: list[str]) -> str:
    table_rows = [columns] + [[row.get(column, "") for column in columns] for row in rows]
    max_row = max(len(table_rows), 1)
    max_col = max(len(columns), 1)
    dimension = f"A1:{_column_letter(max_col)}{max_row}"
    col_widths = _column_widths(table_rows, max_col)
    cols_xml = "".join(
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, width in enumerate(col_widths, start=1)
    )
    rows_xml = "".join(_row_xml(row_index, row_values) for row_index, row_values in enumerate(table_rows, start=1))
    auto_filter_xml = f'<autoFilter ref="{dimension}"/>' if columns else ""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<dimension ref="{dimension}"/>'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{rows_xml}</sheetData>'
        f'{auto_filter_xml}'
        '</worksheet>'
    )


def _row_xml(row_index: int, values: list[Any]) -> str:
    cells = "".join(_cell_xml(row_index, column_index, value) for column_index, value in enumerate(values, start=1))
    return f'<row r="{row_index}">{cells}</row>'


def _cell_xml(row_index: int, column_index: int, value: Any) -> str:
    ref = f"{_column_letter(column_index)}{row_index}"
    text = _xml(str(value if value is not None else ""))
    return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


def _column_widths(table_rows: list[list[Any]], max_col: int) -> list[int]:
    widths = []
    for column_index in range(max_col):
        max_length = max(
            len(str(row[column_index] if column_index < len(row) and row[column_index] is not None else ""))
            for row in table_rows
        )
        widths.append(min(max(max_length + 2, MIN_EXCEL_COLUMN_WIDTH), MAX_EXCEL_COLUMN_WIDTH))
    return widths


def _column_letter(index: int) -> str:
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters or "A"


def _fieldnames_for_rows(rows: list[dict[str, Any]]) -> list[str]:
    return sorted({key for row in rows for key in row.keys()})


def _safe_sheet_name(sheet_name: str) -> str:
    return sheet_name[:31]


def _styles_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        '</styleSheet>'
    )


def _app_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<Application>psc-literature-crawler</Application>'
        '</Properties>'
    )


def _core_xml() -> str:
    timestamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<dc:creator>psc-literature-crawler</dc:creator>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:created>'
        '</cp:coreProperties>'
    )


def _xml(value: str) -> str:
    return escape(value, {'"': '&quot;'})


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str] | None = None) -> None:
    """Write rows to CSV, including headers for configured empty sheets."""
    ensure_dir(path.parent)
    fieldnames = columns or sorted({key for row in rows for key in row.keys()})
    with path.open("w", encoding="utf-8", newline="") as handle:
        if not fieldnames:
            handle.write("")
            return
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _strip_long_text(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove the long classification text body from workbook rows."""
    stripped_rows = []
    for row in rows:
        item = dict(row)
        item.pop("classification_text", None)
        stripped_rows.append(item)
    return stripped_rows


def _project_rows(rows: list[dict[str, Any]], columns: list[str]) -> list[dict[str, Any]]:
    """Return rows containing only the requested columns, in order."""
    return [{column: row.get(column, "") for column in columns} for row in rows]


def _screening_status(row: dict[str, Any]) -> Any:
    """Return the screening label used by either metadata or dataset rows."""
    return row.get("screening_status") or row.get("psc_relevance") or row.get("screening_label")
