"""Extract and normalize text from supported document files."""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from bs4 import BeautifulSoup
from docx import Document as WordDocument
from pypdf import PdfReader


logger = logging.getLogger(__name__)
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".markdown", ".html", ".htm"}


def _clean_page(text: str) -> str:
    """Normalize whitespace and join line-wrapped text without losing paragraphs."""
    lines = text.splitlines()
    cleaned_lines: list[str] = []
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1]:
                cleaned_lines.append("")
            continue
        if cleaned_lines and cleaned_lines[-1]:
            if cleaned_lines[-1].endswith("-"):
                cleaned_lines[-1] = cleaned_lines[-1][:-1] + line
            else:
                cleaned_lines[-1] += " " + line
        else:
            cleaned_lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines)).strip()


def clean_text(text: str) -> str:
    """Remove null bytes and normalize line breaks while preserving page boundaries."""
    normalized = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n\f\n".join(_clean_page(page) for page in normalized.split("\f")).strip()


def extract_text(file_path: str | Path) -> dict[str, Any]:
    """Extract text and file metadata from a supported document."""
    path = Path(file_path)
    file_type = path.suffix.lower().lstrip(".")
    page_count: int | None = None

    if file_type == "pdf":
        reader = PdfReader(str(path))
        page_count = len(reader.pages)
        text = "\f".join(page.extract_text() or "" for page in reader.pages)
    elif file_type == "docx":
        document = WordDocument(str(path))
        parts = [paragraph.text for paragraph in document.paragraphs]
        parts.extend(
            " ".join(cell.text for cell in row.cells)
            for table in document.tables
            for row in table.rows
        )
        text = "\n\n".join(parts)
    elif file_type in {"txt", "md", "markdown"}:
        text = path.read_text(encoding="utf-8-sig")
    elif file_type in {"html", "htm"}:
        soup = BeautifulSoup(path.read_text(encoding="utf-8-sig"), "html.parser")
        for element in soup(["script", "style", "noscript", "template"]):
            element.decompose()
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
