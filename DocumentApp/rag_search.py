"""Search indexed document passages and format them for the chat interface."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from typing import Any

from django.urls import reverse
from httpx import TransportError
from qdrant_client.http.exceptions import ApiException, ResponseHandlingException

from . import qdrant_admin
from .models import Document


EMPTY_MESSAGE = "Aucun contenu pertinent trouvé dans les documents."
PASSAGE_LENGTH = 500


def _query_match(text: str, query: str) -> int | None:
    for word in re.findall(r"\w+", query, flags=re.UNICODE):
        match = re.search(
            rf"(?<!\w){re.escape(word)}(?!\w)", text, flags=re.IGNORECASE
        )
        if match:
            return match.start()
    return None


def _truncate_text(text: str, query: str, limit: int = PASSAGE_LENGTH) -> str:
    if len(text) <= limit:
        return text

    match_position = _query_match(text, query)
    content_limit = limit - 1
    start = max(0, (match_position or 0) - content_limit // 2)
    if start:
        boundary = re.search(r"\s", text[start:])
        if boundary:
            start += boundary.end()

    has_prefix = start > 0
    end = min(len(text), start + content_limit - int(has_prefix))
    if end < len(text):
        boundary = max(text.rfind(" ", start, end), text.rfind("\n", start, end))
        if boundary > start:
            end = boundary

    excerpt = ("…" if has_prefix else "") + text[start:end]
    if end < len(text):
        excerpt += "…"
    return excerpt


def clean_passage_text(text: Any, title: str, query: str) -> str:
    """Remove the indexed title and normalize whitespace without merging paragraphs."""
    content = str(text or "")
    title_prefix = re.match(rf"^{re.escape(title)}\r?\n\r?\n", content)
    if title_prefix:
        content = content[title_prefix.end():]

    paragraphs = re.split(r"\r?\n[ \t]*\r?\n", content.strip())
    normalized = "\n\n".join(
        re.sub(r"\s+", " ", paragraph).strip()
        for paragraph in paragraphs
        if paragraph.strip()
    )
    return _truncate_text(normalized, query)


def _relevance(score: float, high: float, medium: float) -> str:
    if score >= high:
        return "high"
    if score >= medium:
        return "medium"
    return "low"


def _summary(passage_count: int, document_count: int) -> str:
    passage_word = "passage" if passage_count == 1 else "passages"
    document_word = "document" if document_count == 1 else "documents"
    return (
        f"J'ai trouvé {passage_count} {passage_word} "
        f"dans {document_count} {document_word}."
    )


def search_documents(query: str) -> dict[str, Any]:
    """Return matching passages grouped by their current DocHub document."""
    top_k = int(os.getenv("RAG_SEARCH_TOP_K", "12"))
    high_score = float(os.getenv("RAG_SCORE_HIGH", "0.60"))
    medium_score = float(os.getenv("RAG_SCORE_MEDIUM", "0.45"))
    matches = qdrant_admin.search(
        qdrant_admin.active_collection_name(),
        query,
        top_k=top_k,
    )

    grouped_matches: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for match in matches:
        payload = match.get("payload") or {}
        try:
            document_id = int(payload["document_id"])
            score = float(match["score"])
            text = payload["text"]
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        grouped_matches[document_id].append(
            {
                "page": payload.get("page"),
                "text": text,
                "score": score,
            }
        )

    documents_by_id = Document.objects.in_bulk(list(grouped_matches))
    documents = []
    for document_id, passages in grouped_matches.items():
        document = documents_by_id.get(document_id)
        if document is None:
            continue
        passages.sort(key=lambda passage: passage["score"], reverse=True)
        best_score = passages[0]["score"]
        documents.append(
            {
                "document_id": document_id,
                "title": document.titreDocument,
                "url": reverse("DocumentApp:telecharger", args=[document_id]),
                "type_document": document.get_type_document_display(),
                "thematique": document.get_thematique_display(),
                "best_score": best_score,
                "relevance": _relevance(best_score, high_score, medium_score),
                "passages": [
                    {
                        **passage,
                        "text": clean_passage_text(
                            passage["text"], document.titreDocument, query
                        ),
                        "is_best": False,
                    }
                    for passage in passages
                ],
            }
        )

    documents.sort(key=lambda document: document["best_score"], reverse=True)
    if not documents:
        return {
            "status": "empty",
            "summary": EMPTY_MESSAGE,
            "message": EMPTY_MESSAGE,
            "documents": [],
        }

    documents[0]["passages"][0]["is_best"] = True
    passage_count = sum(len(document["passages"]) for document in documents)
    return {
        "status": "ok",
        "summary": _summary(passage_count, len(documents)),
        "documents": documents,
    }


QDRANT_ERRORS = (ApiException, ResponseHandlingException, TransportError, ValueError)
