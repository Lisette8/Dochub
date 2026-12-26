"""Split extracted document text into deterministic, overlapping chunks."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, uuid5

_MARKDOWN_HEADING = re.compile(r"^\s*(#{1,3})\s+(.+?)\s*#*\s*$")
_NAMED_HEADING = re.compile(
    r"^\s*(?i:chapitre|chapter|article|section|partie|part|annexe|annex)"
    r"\s+(?P<number>\d{1,3}(?:\.\d+)*|[IVXLCDM]+|[A-Z])(?=\s|[:.)-]|$)",
)
_NUMBERED_HEADING = re.compile(
    r"^\s*(?P<number>\d+(?:\.\d+){0,3})[.)]?\s+(?P<title>\S.*)$"
)
_TABLE_LINE = re.compile(r"\||\t")
_PAGE_NUMBER = re.compile(r"(?:page\s*)?\d+(?:\s*/\s*\d+)?", re.IGNORECASE)
_TITLE_CASE_IGNORED_WORDS = {
    "à",
    "and",
    "au",
    "aux",
    "avec",
    "dans",
    "de",
    "des",
    "du",
    "en",
    "et",
    "la",
    "le",
    "les",
    "of",
    "par",
    "pour",
    "sur",
    "the",
}


@dataclass(frozen=True)
class _ChunkUnit:
    text: str
    separator: str
    table_key: int | None = None
    table_header: str | None = None
    is_table_header: bool = False


def _section_title_key(title: str) -> str:
    return " ".join(title.casefold().split())


def _heading_info(line: str) -> tuple[str, int | None, int] | None:
    stripped = line.strip()
    if (
        not stripped
        or _TABLE_LINE.search(stripped)
        or _PAGE_NUMBER.fullmatch(stripped)
        or re.match(r"^\s*[-*+]\s+", stripped)
    ):
        return None

    markdown_heading = _MARKDOWN_HEADING.match(stripped)
    if markdown_heading:
        return (
            markdown_heading.group(2).strip(),
            None,
            len(markdown_heading.group(1)) + 1,
        )
    named_heading = _NAMED_HEADING.match(stripped)
    if named_heading:
        level = named_heading.group("number").count(".") + 1
        return stripped, None, level

    numbered_heading = _NUMBERED_HEADING.match(stripped)
    if not numbered_heading:
        return None
    number = numbered_heading.group("number")
    title = numbered_heading.group("title").strip()
    if "." not in number and (
        len(stripped) > 120
        or len(title.split()) > 16
        or any(
            not word[0].isupper()
            for word in title.split()
            if word[0].isalpha()
            and word.casefold() not in _TITLE_CASE_IGNORED_WORDS
        )
        or title.endswith((".", "!", "?", ";"))
    ):
        return None
    list_number = int(number) if "." not in number else None
    return stripped, list_number, number.count(".") + 1


def _page_heading_candidates(
    page_text: str,
) -> dict[int, tuple[str, int | None, int]]:
    lines = page_text.splitlines()
    candidates = {
        index: heading
        for index, line in enumerate(lines)
        if (heading := _heading_info(line)) is not None
    }
    list_items: set[int] = set()
    for index, (_, number, _) in candidates.items():
        following = candidates.get(index + 1)
        if number is not None and following and following[1] == number + 1:
            list_items.update((index, index + 1))
    return {
        index: heading
        for index, heading in candidates.items()
        if index not in list_items
    }


def _repeated_page_headings(
    pages: list[str],
    page_candidates: list[dict[int, tuple[str, int | None, int]]],
) -> set[str]:
    pages_by_title: dict[str, set[int]] = {}
    for page_number, (page_text, candidates) in enumerate(
        zip(pages, page_candidates, strict=True)
    ):
        lines = page_text.splitlines()
        boundary_indices = {
            *range(min(3, len(lines))),
            *range(max(0, len(lines) - 3), len(lines)),
        }
        for line_index, (title, _, _) in candidates.items():
            if line_index in boundary_indices:
                key = _section_title_key(title)
                pages_by_title.setdefault(key, set()).add(page_number)
    return {
        title_key
        for title_key, page_numbers in pages_by_title.items()
        if len(page_numbers) > 1
    }


def _page_units(text: str, chunk_size: int) -> list[tuple[str, str]]:
    """Return paragraph- and sentence-aware units with their original separators."""
    units: list[tuple[str, str]] = []
    paragraphs = re.split(r"\n\s*\n", text.strip())
    for paragraph_index, paragraph in enumerate(paragraphs):
        sentences = re.split(r"(?<=[.!?])\s+", paragraph.strip())
        for sentence_index, sentence in enumerate(sentences):
            if not sentence:
                continue
            if paragraph_index and sentence_index == 0:
                separator = "\n\n"
            elif sentence_index:
                separator = " "
            else:
                separator = ""
            parts = [sentence] if len(sentence) <= chunk_size else sentence.split()
            for part_index, part in enumerate(parts):
                units.append((part, separator if part_index == 0 else " "))
    return units


def _parse_table_row(line: str) -> list[str] | None:
    stripped = line.strip()
    if "\t" in stripped:
        cells = [cell.strip() for cell in stripped.split("\t")]
    elif stripped.startswith("|") and stripped.endswith("|"):
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
    else:
        return None
    return cells if len(cells) > 1 else None


def _is_table_separator(cells: list[str]) -> bool:
    return bool(cells) and all(
        re.fullmatch(r":?-{3,}:?", cell.replace(" ", ""))
        for cell in cells
    )


def _page_units_with_tables(
    text: str,
    chunk_size: int,
    carried_header: str | None,
) -> tuple[list[_ChunkUnit], str | None]:
    lines = text.splitlines()
    parsed_rows = [_parse_table_row(line) for line in lines]
    if not any(row is not None for row in parsed_rows):
        return (
            [
                _ChunkUnit(unit, separator)
                for unit, separator in _page_units(text, chunk_size)
            ],
            None,
        )

    units: list[_ChunkUnit] = []
    prose_lines: list[str] = []
    outgoing_header: str | None = None

    def flush_prose() -> None:
        if not prose_lines:
            return
        prose_text = "\n".join(prose_lines)
        for index, (unit, separator) in enumerate(
            _page_units(prose_text, chunk_size)
        ):
            if index == 0 and units:
                separator = "\n\n"
            units.append(_ChunkUnit(unit, separator))
        prose_lines.clear()

    index = 0
    while index < len(lines):
        row = parsed_rows[index]
        if row is None:
            prose_lines.append(lines[index])
            index += 1
            continue

        row_end = index
        table_rows: list[tuple[str, list[str]]] = []
        column_count = len(row)
        while row_end < len(lines):
            current_row = parsed_rows[row_end]
            if current_row is None or len(current_row) != column_count:
                break
            table_rows.append((lines[row_end].strip(), current_row))
            row_end += 1
        non_separator_rows = [
            table_row
            for table_row in table_rows
            if not _is_table_separator(table_row[1])
        ]
        if len(non_separator_rows) < 2:
            if len(table_rows) == 1 and len(non_separator_rows) == 1:
                flush_prose()
                table_key = sum(unit.table_key is not None for unit in units)
                first_nonempty_index = next(
                    (
                        line_index
                        for line_index, line in enumerate(lines)
                        if line.strip()
                    ),
                    index,
                )
                inherited_cells = (
                    _parse_table_row(carried_header)
                    if carried_header is not None
                    else None
                )
                if (
                    index == first_nonempty_index
                    and carried_header is not None
                    and inherited_cells is not None
                    and len(inherited_cells) == column_count
                ):
                    units.append(
                        _ChunkUnit(
                            carried_header,
                            "\n\n" if units else "",
                            table_key=table_key,
                            table_header=carried_header,
                            is_table_header=True,
                        )
                    )
                    if non_separator_rows[0][0] != carried_header:
                        units.append(
                            _ChunkUnit(
                                non_separator_rows[0][0],
                                "\n",
                                table_key=table_key,
                                table_header=carried_header,
                            )
                        )
                    if not any(line.strip() for line in lines[row_end:]):
                        outgoing_header = carried_header
                else:
                    units.append(
                        _ChunkUnit(
                            table_rows[0][0],
                            "\n\n" if units else "",
                            table_key=table_key,
                        )
                    )
                index = row_end
                continue
            prose_lines.extend(lines[index:row_end])
            index = row_end
            continue

        flush_prose()
        first_nonempty_index = next(
            (
                line_index
                for line_index, line in enumerate(lines)
                if line.strip()
            ),
            index,
        )
        header = non_separator_rows[0][0]
        data_rows = non_separator_rows[1:]
        if (
            index == first_nonempty_index
            and carried_header is not None
            and len(_parse_table_row(carried_header) or []) == column_count
        ):
            header = carried_header
            if non_separator_rows[0][0] == carried_header:
                data_rows = non_separator_rows[1:]
            else:
                data_rows = non_separator_rows

        table_key = sum(unit.table_key is not None for unit in units)
        table_separator = "\n\n" if units else ""
        units.append(
            _ChunkUnit(
                header,
                table_separator,
                table_key=table_key,
                table_header=header,
                is_table_header=True,
            )
        )
        units.extend(
            _ChunkUnit(
                row_text,
                "\n",
                table_key=table_key,
                table_header=header,
            )
            for row_text, _ in data_rows
        )
        if not any(line.strip() for line in lines[row_end:]):
            outgoing_header = header
        carried_header = None
        index = row_end

    flush_prose()
    return units, outgoing_header


def _chunk_page(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
    carried_header: str | None = None,
) -> tuple[list[str], str | None]:
    """Pack semantic units without splitting detected rows and carry table headers."""
    units, outgoing_header = _page_units_with_tables(
        text,
        chunk_size,
        carried_header,
    )
    chunks: list[str] = []
    start = 0

    while start < len(units):
        current = ""
        current_table_headers: set[int] = set()
        end = start
        while end < len(units):
            unit = units[end]
            addition_text = unit.text
            if unit.table_key is not None:
                if unit.is_table_header:
                    current_table_headers.add(unit.table_key)
                elif (
                    unit.table_key not in current_table_headers
                    and unit.table_header is not None
                ):
                    addition_text = f"{unit.table_header}\n{unit.text}"
                    current_table_headers.add(unit.table_key)
            addition = (
                addition_text
                if end == start
                else unit.separator + addition_text
            )
            if current and len(current) + len(addition) > chunk_size:
                if not (
                    unit.table_key is not None
                    and not unit.is_table_header
                    and current.strip() == unit.table_header
                ):
                    break
            current += addition
            end += 1
        if current.strip():
            chunks.append(current.strip())
        if end >= len(units):
            break

        overlap_length = 0
        cursor = end - 1
        while cursor >= start:
            part_length = len(units[cursor].text) + (1 if overlap_length else 0)
            if overlap_length and overlap_length + part_length > chunk_overlap:
                break
            if not overlap_length and part_length > chunk_overlap:
                break
            overlap_length += part_length
            cursor -= 1
        start = max(start + 1, cursor + 1)

    return chunks, outgoing_header


def chunk_text(
    text: str,
    metadata: Mapping[str, Any],
    chunk_size: int = 400,
    chunk_overlap: int = 80,
) -> list[dict[str, Any]]:
    """Split text by paragraphs, sentences, then words into deterministic chunks."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than zero")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be between zero and chunk_size - 1")
    if not text.strip():
        return []

    pages = text.split("\f") if metadata.get("page_count") is not None else [text]
    chunks_with_pages: list[tuple[str, int | None, str | None]] = []

    page_candidates = [_page_heading_candidates(page) for page in pages]
    repeated_headings = _repeated_page_headings(pages, page_candidates)
    page_candidates = [
        {
            line_index: heading
            for line_index, heading in candidates.items()
            if _section_title_key(heading[0]) not in repeated_headings
        }
        for candidates in page_candidates
    ]
    has_headings = any(page_candidates)

    if not has_headings:
        carried_table_header: str | None = None
        for page_number, page_text in enumerate(pages, start=1):
            page_chunks, carried_table_header = _chunk_page(
                page_text,
                chunk_size,
                chunk_overlap,
                carried_table_header,
            )
            for chunk in page_chunks:
                if len(chunk.strip()) >= 20:
                    chunks_with_pages.append(
                        (
                            chunk,
                            page_number
                            if metadata.get("page_count") is not None
                            else None,
                            None,
                        )
                    )
    else:
        active_section: str | None = None
        section_path: list[tuple[int, str]] = []
        carried_table_header: str | None = None
        for page_number, (page_text, candidates) in enumerate(
            zip(pages, page_candidates, strict=True),
            start=1,
        ):
            current_lines: list[str] = []
            after_heading = False

            def flush_section() -> None:
                nonlocal carried_table_header
                if not current_lines:
                    return
                section_text = "\n".join(current_lines).strip()
                page_chunks, carried_table_header = _chunk_page(
                    section_text,
                    chunk_size,
                    chunk_overlap,
                    carried_table_header,
                )
                for chunk in page_chunks:
                    if len(chunk.strip()) >= 20:
                        chunks_with_pages.append(
                            (
                                chunk,
                                page_number
                                if metadata.get("page_count") is not None
                                else None,
                                active_section,
                            )
                        )
                current_lines.clear()

            for line_index, line in enumerate(page_text.splitlines()):
                heading = candidates.get(line_index)
                if heading:
                    flush_section()
                    carried_table_header = None
                    heading_title, _, heading_level = heading
                    while section_path and section_path[-1][0] >= heading_level:
                        section_path.pop()
                    section_path.append((heading_level, heading_title))
                    active_section = " > ".join(
                        title for _, title in section_path
                    )
                    current_lines.append(active_section)
                    after_heading = True
                    continue
                if after_heading and line.strip():
                    if current_lines[-1].strip():
                        current_lines.append("")
                    after_heading = False
                current_lines.append(line)
            flush_section()

    source = str(metadata.get("source_path") or metadata.get("source") or "")
    total_chunks = len(chunks_with_pages)
    result: list[dict[str, Any]] = []
    for chunk_index, (chunk, page_number, section) in enumerate(chunks_with_pages):
        chunk_metadata = dict(metadata)
        chunk_metadata.update(
            {
                "chunk_index": chunk_index,
                "total_chunks": total_chunks,
            }
        )
        if section is not None:
            chunk_metadata["section"] = section
        if page_number is not None:
            chunk_metadata["page"] = page_number
        result.append(
            {
                "id": str(uuid5(NAMESPACE_URL, f"{source}:{chunk_index}")),
                "text": chunk,
                "metadata": chunk_metadata,
            }
        )
    return result
