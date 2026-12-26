"""Split extracted document text into deterministic, overlapping chunks."""

from __future__ import annotations

import re
from collections.abc import Mapping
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


def _chunk_page(
    text: str,
    chunk_size: int,
    chunk_overlap: int,
) -> list[str]:
    """Pack semantic units into chunks and repeat whole trailing units for overlap."""
    units = _page_units(text, chunk_size)
    chunks: list[str] = []
    start = 0

    while start < len(units):
        current = ""
        end = start
        while end < len(units):
            part, separator = units[end]
            addition = part if end == start else separator + part
            if current and len(current) + len(addition) > chunk_size:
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
            part_length = len(units[cursor][0]) + (1 if overlap_length else 0)
            if overlap_length and overlap_length + part_length > chunk_overlap:
                break
            if not overlap_length and part_length > chunk_overlap:
                break
            overlap_length += part_length
            cursor -= 1
        start = max(start + 1, cursor + 1)

    return chunks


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
        for page_number, page_text in enumerate(pages, start=1):
            for chunk in _chunk_page(page_text, chunk_size, chunk_overlap):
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
        for page_number, (page_text, candidates) in enumerate(
            zip(pages, page_candidates, strict=True),
            start=1,
        ):
            current_lines: list[str] = []
            after_heading = False

            def flush_section() -> None:
                if not current_lines:
                    return
                section_text = "\n".join(current_lines).strip()
                for chunk in _chunk_page(section_text, chunk_size, chunk_overlap):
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
