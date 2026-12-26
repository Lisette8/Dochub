"""Extract and normalize text from supported document files."""

from __future__ import annotations

import logging
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Iterator

from bs4 import BeautifulSoup
from docx import Document as WordDocument
from pypdf import PdfReader


logger = logging.getLogger(__name__)
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".markdown", ".html", ".htm"}
_NAMED_HEADING = re.compile(
    r"^\s*(?:#{1,3}\s*)?(?i:chapitre|chapter|article|section|partie|part|annexe|annex)"
    r"\s+(?:\d{1,3}(?:\.\d+)*|[IVXLCDM]+|[A-Z])(?=\s|[:.)-]|$)",
)
_NUMBERED_LINE = re.compile(
    r"^\s*(?:#{1,3}\s*)?\d+(?:\.\d+){0,3}[.)]?\s+\S"
)
_LIST_LINE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_TABLE_LINE = re.compile(r"\||\t")


def _preserve_line_break(line: str) -> bool:
    return bool(
        re.match(r"^\s*#{1,3}\s+\S", line)
        or _NAMED_HEADING.match(line)
        or _NUMBERED_LINE.match(line)
        or _LIST_LINE.match(line)
        or _TABLE_LINE.search(line)
    )


def _clean_page(text: str) -> str:
    """Normalize whitespace and join line-wrapped text without losing paragraphs."""
    lines = text.splitlines()
    cleaned_lines: list[str] = []
    previous_structural = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1]:
                cleaned_lines.append("")
            previous_structural = False
            continue
        structural = _preserve_line_break(line)
        if cleaned_lines and cleaned_lines[-1] and (
            structural or previous_structural
        ):
            cleaned_lines.append(line)
        elif cleaned_lines and cleaned_lines[-1]:
            if cleaned_lines[-1].endswith("-"):
                cleaned_lines[-1] = cleaned_lines[-1][:-1] + line
            else:
                cleaned_lines[-1] += " " + line
        else:
            cleaned_lines.append(line)
        previous_structural = structural
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines)).strip()


def clean_text(text: str) -> str:
    """Remove null bytes and normalize line breaks while preserving page boundaries."""
    normalized = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n\f\n".join(_clean_page(page) for page in normalized.split("\f")).strip()


def _pdf_page_text(page: Any) -> str:
    """Extract a PDF page and mark standalone headings identified by font styling."""
    fragments: list[tuple[str, float, bool, float, float]] = []

    def collect_fragment(
        value: str,
        _: Any,
        text_matrix: Any,
        font: Any,
        font_size: float,
    ) -> None:
        if not value.strip():
            return
        font_name = str(font.get("/BaseFont", "")) if font else ""
        fragments.append(
            (
                value,
                float(font_size),
                bool(re.search(r"bold|black|heavy", font_name, re.I)),
                float(text_matrix[5]),
                float(text_matrix[4]),
            )
        )

    text = page.extract_text(visitor_text=collect_fragment) or ""
    if not fragments:
        return text

    font_sizes = [size for _, size, _, _, _ in fragments]
    typical_size = median(font_sizes)
    fragments_by_line: dict[float, list[tuple[str, float, bool, float]]] = defaultdict(list)
    for value, size, bold, y_position, x_position in fragments:
        fragments_by_line[round(y_position, 1)].append(
            (value, size, bold, x_position)
        )

    styled_lines: dict[str, tuple[float, bool, bool]] = {}
    visual_lines: list[dict[str, Any]] = []
    for y_position, line_fragments in fragments_by_line.items():
        ordered_fragments = sorted(line_fragments, key=lambda fragment: fragment[3])
        line_text = "".join(value for value, _, _, _ in ordered_fragments).strip()
        if not line_text:
            continue
        cells: list[list[str]] = [[ordered_fragments[0][0]]]
        column_positions = [ordered_fragments[0][3]]
        previous_x = ordered_fragments[0][3]
        for value, _, _, x_position in ordered_fragments[1:]:
            if x_position - previous_x > max(40.0, typical_size * 5):
                cells.append([])
                column_positions.append(x_position)
            cells[-1].append(value)
            previous_x = x_position
        normalized_cells = [
            "".join(fragment for fragment in cell).strip()
            for cell in cells
            if any(fragment.strip() for fragment in cell)
        ]
        normalized_positions = [
            column_positions[index]
            for index, cell in enumerate(cells)
            if any(fragment.strip() for fragment in cell)
        ]
        visual_lines.append(
            {
                "y": y_position,
                "text": line_text,
                "cells": normalized_cells,
                "positions": normalized_positions,
            }
        )
        has_column_gap = len(normalized_cells) > 1
        if line_text:
            styled_lines[line_text.casefold()] = (
                max(size for _, size, _, _ in line_fragments),
                any(bold for _, _, bold, _ in line_fragments),
                has_column_gap,
            )

    visual_lines.sort(key=lambda line: line["y"], reverse=True)
    table_groups: list[dict[str, Any]] = []
    active_group: dict[str, Any] | None = None
    for line_index, line in enumerate(visual_lines):
        cells = line["cells"]
        if len(cells) > 1:
            active_group = {
                "cells": list(cells),
                "positions": list(line["positions"]),
                "last_y": line["y"],
                "lines": [line],
            }
            table_groups.append(active_group)
            continue
        if active_group is None:
            continue
        vertical_gap = active_group["last_y"] - line["y"]
        if vertical_gap <= 0 or vertical_gap > typical_size * 1.8:
            active_group = None
            continue
        positions = active_group["positions"]
        if not positions:
            active_group = None
            continue
        line_x = line["positions"][0]
        column_index = min(
            range(len(positions)),
            key=lambda index: abs(positions[index] - line_x),
        )
        if abs(positions[column_index] - line_x) > max(20.0, typical_size * 2):
            active_group = None
            continue
        if column_index == 0:
            has_nearby_row = any(
                len(following["cells"]) > 1
                and 0 < line["y"] - following["y"] <= typical_size * 3
                for following in visual_lines[line_index + 1 :]
            )
            if not has_nearby_row:
                active_group = None
                continue
        cell_text = line["text"]
        if active_group["cells"][column_index] and cell_text:
            active_group["cells"][column_index] += " "
        active_group["cells"][column_index] += cell_text
        active_group["last_y"] = line["y"]
        active_group["lines"].append(line)

    table_line_groups: dict[str, list[int]] = defaultdict(list)
    table_rows: list[str] = []

    def compact(value: str) -> str:
        return re.sub(r"\s+", "", value).casefold()

    for group_index, group in enumerate(table_groups):
        row = "\t".join(cell.strip() for cell in group["cells"])
        if not row:
            continue
        table_rows.append(row)
        for visual_line in group["lines"]:
            keys = {
                compact(visual_line["text"]),
                *(compact(cell) for cell in visual_line["cells"]),
            }
            cells = visual_line["cells"]
            keys.update(
                compact("".join(cells[start:end]))
                for start in range(len(cells))
                for end in range(start + 1, len(cells) + 1)
            )
            for key in keys:
                if key:
                    table_line_groups[key].append(group_index)

    marked_lines: list[str] = []
    emitted_table_rows: set[int] = set()
    for line in text.splitlines():
        stripped = line.strip()
        row_candidates = table_line_groups.get(compact(stripped), [])
        if any(index in emitted_table_rows for index in row_candidates):
            continue
        row_index = next(
            (index for index in row_candidates if index not in emitted_table_rows),
            None,
        )
        if row_index is None:
            compact_line = compact(stripped)
            row_index = next(
                (
                    index
                    for index, group in enumerate(table_groups)
                    if index not in emitted_table_rows
                    and len(group["cells"]) > 1
                    and all(compact(cell) in compact_line for cell in group["cells"])
                ),
                None,
            )
        if row_index is not None:
            marked_lines.append(table_rows[row_index])
            emitted_table_rows.add(row_index)
            continue
        style = styled_lines.get(stripped.casefold())
        colon_position = stripped.find(":")
        has_structural_prefix = bool(
            _NAMED_HEADING.match(stripped) or _NUMBERED_LINE.match(stripped)
        )
        has_label_content = (
            colon_position >= 0
            and bool(stripped[colon_position + 1 :].strip())
        )
        looks_like_label = colon_position >= 0 and not (
            has_structural_prefix and has_label_content
        )
        if (
            style
            and len(stripped) <= 160
            and not _LIST_LINE.match(stripped)
            and not _NUMBERED_LINE.match(stripped)
            and not _TABLE_LINE.search(stripped)
            and not style[2]
            and not looks_like_label
            and not re.fullmatch(r"(?:page\s*)?\d+(?:\s*/\s*\d+)?", stripped, re.I)
            and not stripped.endswith((".", "!", "?", ";"))
            and (style[0] > typical_size * 1.15 or (style[1] and style[0] >= typical_size))
        ):
            if style[0] > typical_size * 1.4:
                heading_level = 1
            elif style[0] > typical_size * 1.15:
                heading_level = 2
            else:
                heading_level = 3
            marked_lines.append(f"{'#' * heading_level} {stripped}")
        else:
            marked_lines.append(line)
    return "\n".join(marked_lines)


def extract_text(file_path: str | Path) -> dict[str, Any]:
    """Extract text and file metadata from a supported document."""
    path = Path(file_path)
    file_type = path.suffix.lower().lstrip(".")
    page_count: int | None = None

    if file_type == "pdf":
        reader = PdfReader(str(path))
        page_count = len(reader.pages)
        text = "\f".join(_pdf_page_text(page) for page in reader.pages)
    elif file_type == "docx":
        document = WordDocument(str(path))
        parts = [paragraph.text for paragraph in document.paragraphs]
        parts.extend(
            "\n".join(
                "\t".join(
                    " ".join(cell.text.splitlines()).strip()
                    for cell in row.cells
                )
                for row in table.rows
            )
            for table in document.tables
        )
        text = "\n\n".join(parts)
    elif file_type in {"txt", "md", "markdown"}:
        text = path.read_text(encoding="utf-8-sig")
    elif file_type in {"html", "htm"}:
        soup = BeautifulSoup(path.read_text(encoding="utf-8-sig"), "html.parser")
        for element in soup(["script", "style", "noscript", "template"]):
            element.decompose()
        for table in soup.find_all("table"):
            rows = [
                "\t".join(cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"]))
                for row in table.find_all("tr")
            ]
            table.replace_with("\n".join(rows))
        text = soup.get_text(separator="\n")
    else:
        raise ValueError(f"Unsupported document type: {path.suffix or '(no extension)'}")

    return {
        "text": clean_text(text),
        "metadata": {
            "source": path.name,
            "source_path": path.name,
            "file_type": file_type,
            "page_count": page_count,
            "extracted_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def extract_directory(dir_path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield extracted documents under a directory, warning and continuing on errors."""
    root = Path(dir_path)
    if not root.is_dir():
        raise NotADirectoryError(f"Documents directory does not exist: {root}")

    for current_root, directories, filenames in os.walk(root):
        directories.sort()
        for filename in sorted(filenames):
            path = Path(current_root) / filename
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                logger.warning("Skipping unsupported document type: %s", path)
                continue
            try:
                result = extract_text(path)
                metadata = result["metadata"]
                metadata["source_path"] = path.relative_to(root).as_posix()
                yield result
            except Exception as exc:
                logger.warning("Skipping unreadable document %s: %s", path, exc)
