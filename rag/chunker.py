"""Split extracted document text into deterministic, overlapping chunks."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, uuid5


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
    chunk_size: int = 800,
    chunk_overlap: int = 150,
) -> list[dict[str, Any]]:
    """Split text by paragraphs, sentences, then words into deterministic chunks."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than zero")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be between zero and chunk_size - 1")
    if not text.strip():
        return []

    pages = text.split("\f") if metadata.get("page_count") is not None else [text]
    chunks_with_pages: list[tuple[str, int | None]] = []
    for page_number, page_text in enumerate(pages, start=1):
        for chunk in _chunk_page(page_text, chunk_size, chunk_overlap):
            if len(chunk.strip()) >= 20:
                chunks_with_pages.append(
                    (chunk, page_number if metadata.get("page_count") is not None else None)
                )

    source = str(metadata.get("source_path") or metadata.get("source") or "")
    total_chunks = len(chunks_with_pages)
    result: list[dict[str, Any]] = []
    for chunk_index, (chunk, page_number) in enumerate(chunks_with_pages):
        chunk_metadata = dict(metadata)
        chunk_metadata.update(
            {
                "chunk_index": chunk_index,
                "total_chunks": total_chunks,
            }
        )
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
