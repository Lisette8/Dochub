"""Synchronize uploaded DocHub files with the hosted Qdrant collection."""

from __future__ import annotations

import shutil
import tempfile
import logging
from pathlib import Path
from typing import Any

from .models import Document
from rag import llm
from rag.chunker import chunk_text
from rag.embedder import QdrantIndexer, get_chunk_settings
from rag.extractor import extract_text


logger = logging.getLogger(__name__)


def _remove_document_chunks(document_id: int) -> None:
    try:
        delete_document_from_index(document_id)
    except Exception as exc:
        logger.warning(
            "Could not remove indexed chunks for document %s: %s",
            document_id,
            exc,
        )


def _extract_document(document: Document) -> dict[str, Any]:
    """Extract the text of the current file of a document."""
    source_name = Path(document.fichier.name).name
    with tempfile.TemporaryDirectory(prefix="dochub-rag-") as directory:
        local_path = Path(directory) / source_name
        with document.fichier.open("rb") as source, local_path.open("wb") as target:
            shutil.copyfileobj(source, target)
        return extract_text(local_path)


def summarize_document(document: Document) -> str:
    """US-39: save a summary written by the language model, "" without text."""
    text = str(_extract_document(document)["text"]).strip()
    if not text:
        return ""
    summary = llm.summarize(document.titreDocument, text)
    # The file may have been replaced while the model was answering.
    Document.objects.filter(pk=document.pk, fichier=document.fichier.name).update(
        resume=summary
    )
    return summary


def index_document(document: Document) -> int:
    """Extract and index a saved document, returning the number of indexed chunks."""
    if not document.pk:
        raise ValueError("The document must be saved before it can be indexed.")
    if not document.fichier or not document.fichier.name:
        _remove_document_chunks(document.pk)
        return 0

    source_name = Path(document.fichier.name).name
    try:
        extracted = _extract_document(document)
    except Exception as exc:
        logger.warning("Could not extract text for document %s: %s", document.pk, exc)
        _remove_document_chunks(document.pk)
        return 0

    metadata: dict[str, Any] = extracted["metadata"]
    metadata.update(
        {
            "source": source_name,
            "source_path": f"dochub-document:{document.pk}",
            "document_id": document.pk,
            "title": document.titreDocument,
            "description": document.descDocument,
            "type_document": document.type_document,
            "thematique": document.thematique,
        }
    )
    chunk_size, chunk_overlap = get_chunk_settings()
    chunks = chunk_text(
        str(extracted["text"]),
        metadata,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    for chunk in chunks:
        chunk["text"] = f"{document.titreDocument}\n\n{chunk['text']}"

    if not chunks:
        _remove_document_chunks(document.pk)
        logger.warning(
            "No searchable text could be extracted for document %s; removed its indexed chunks",
            document.pk,
        )
        return 0
    return QdrantIndexer().replace_document_chunks(document.pk, chunks)


def delete_document_from_index(document_id: int) -> None:
    """Remove a deleted DocHub document from Qdrant."""
    QdrantIndexer().delete_document(document_id)
