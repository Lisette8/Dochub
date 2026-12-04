"""Search indexed document passages and format them for the chat interface."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from typing import Any

from django.urls import reverse
from httpx import TransportError
from qdrant_client import models
from qdrant_client.http.exceptions import ApiException, ResponseHandlingException

from . import qdrant_admin
from .models import Document


EMPTY_MESSAGE = "Aucun contenu pertinent trouvé dans les documents."
PASSAGE_LENGTH = 500
ANSWER_LENGTH = 600
SPRINT_PATTERN = re.compile(
    r"\b(?:sprint|spring)\s*[-:]?\s*(\d{1,2})\b", re.IGNORECASE
)
STORY_PATTERN = re.compile(r"\bUS[- ]?(\d{1,3})\b", re.IGNORECASE)
STORY_RANGE_PATTERN = re.compile(
    r"\bUS[- ]?(\d{1,3})\s*(?:à|a|–|—)\s*US[- ]?(\d{1,3})\b",
    re.IGNORECASE,
)


def extract_identifiers(text: str) -> dict[str, list[int]]:
    """Extract unique sprint and story numbers, expanding story ranges."""
    sprints = list(
        dict.fromkeys(int(match.group(1)) for match in SPRINT_PATTERN.finditer(text))
    )

    story_events: list[tuple[int, list[int]]] = [
        (match.start(), [int(match.group(1))])
        for match in STORY_PATTERN.finditer(text)
    ]
    for match in STORY_RANGE_PATTERN.finditer(text):
        start, end = int(match.group(1)), int(match.group(2))
        step = 1 if end >= start else -1
        story_events.append((match.start(), list(range(start, end + step, step))))

    stories: list[int] = []
    seen_stories: set[int] = set()
    for _, values in sorted(story_events, key=lambda event: event[0]):
        for value in values:
            if value not in seen_stories:
                seen_stories.add(value)
                stories.append(value)
    return {"sprints": sprints, "stories": stories}


def _query_match(text: str, query: str) -> int | None:
    for word in re.findall(r"\w+", query, flags=re.UNICODE):
        match = re.search(
            rf"(?<!\w){re.escape(word)}(?!\w)", text, flags=re.IGNORECASE
        )
        if match:
            return match.start()
    return None


def _truncate_text(
    text: str, query: str, limit: int = PASSAGE_LENGTH
) -> str:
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


def clean_passage_text(
    text: Any,
    title: str,
    query: str,
    limit: int = PASSAGE_LENGTH,
) -> str:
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
    return _truncate_text(normalized, query, limit)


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


def _passage_view(candidate: dict[str, Any], query: str, limit: int) -> dict[str, Any]:
    return {
        "document_id": candidate["document_id"],
        "passage_id": candidate["passage_id"],
        "title": candidate["title"],
        "url": candidate["url"],
        "page": candidate["page"],
        "text": clean_passage_text(
            candidate["text"], candidate["title"], query, limit=limit
        ),
    }


def minimum_score() -> float:
    return float(os.getenv("RAG_MIN_SCORE", "0.30"))


def _payload_integer(payload: dict[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def search_passages(
    query: str,
    ignore_threshold: bool = False,
    *,
    top_k: int | None = None,
    type_document: str | None = None,
    thematique: str | None = None,
) -> list[dict[str, Any]]:
    """Return ranked candidates without changing their original cosine scores.

    Questions without explicit identifiers keep Qdrant's order. A passage that
    does not cite a sprint remains ranked by its semantic score alone.
    """
    if top_k is not None and (
        not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0
    ):
        raise ValueError("Le nombre de résultats doit être positif.")

    configured_top_k = (
        top_k if top_k is not None else int(os.getenv("RAG_SEARCH_TOP_K", "12"))
    )
    identifiers = extract_identifiers(query)
    has_identifiers = bool(identifiers["sprints"] or identifiers["stories"])
    if has_identifiers:
        candidate_limit = int(os.getenv("RAG_ID_POOL", "50"))
    elif top_k is not None:
        candidate_limit = configured_top_k
    else:
        candidate_limit = configured_top_k * 3
    min_score = minimum_score()
    boost = float(os.getenv("RAG_ID_BOOST", "0.15"))
    penalty = float(os.getenv("RAG_ID_PENALTY", "0.15"))
    conditions = []
    if type_document:
        conditions.append(
            models.FieldCondition(
                key="type_document",
                match=models.MatchValue(value=type_document),
            )
        )
    if thematique:
        conditions.append(
            models.FieldCondition(
                key="thematique",
                match=models.MatchValue(value=thematique),
            )
        )
    query_filter = models.Filter(must=conditions) if conditions else None
    matches = qdrant_admin.search(
        qdrant_admin.active_collection_name(),
        query,
        top_k=candidate_limit,
        query_filter=query_filter,
    )

    candidates: list[dict[str, Any]] = []
    for match_index, match in enumerate(matches):
        payload = match.get("payload") or {}
        try:
            document_id = int(payload["document_id"])
            score = float(match["score"])
            text = payload["text"]
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        below_threshold = score < min_score
        if not ignore_threshold and below_threshold:
            continue

        passage_identifiers = extract_identifiers(text)
        ranking_score = score
        if identifiers["sprints"]:
            cited_sprints = set(passage_identifiers["sprints"])
            requested_sprints = set(identifiers["sprints"])
            if requested_sprints.issubset(cited_sprints):
                ranking_score += boost
            elif cited_sprints and not requested_sprints.intersection(cited_sprints):
                ranking_score -= penalty
        for story in identifiers["stories"]:
            if story in passage_identifiers["stories"]:
                ranking_score += boost

        candidates.append(
            {
                "document_id": document_id,
                "passage_id": f"{document_id}:{match_index}",
                "page": payload.get("page"),
                "chunk_index": _payload_integer(payload, "chunk_index"),
                "total_chunks": _payload_integer(payload, "total_chunks"),
                "text": text,
                "score": score,
                "ranking_score": ranking_score,
                "below_threshold": below_threshold,
                "identifiers": passage_identifiers,
            }
        )

    if has_identifiers:
        candidates.sort(key=lambda candidate: candidate["ranking_score"], reverse=True)
    if top_k is not None:
        candidates = candidates[:top_k]

    documents_by_id = Document.objects.in_bulk(
        list(dict.fromkeys(candidate["document_id"] for candidate in candidates))
    )
    enriched: list[dict[str, Any]] = []
    for candidate in candidates:
        document = documents_by_id.get(candidate["document_id"])
        if document is None:
            continue
        enriched.append(
            {
                **candidate,
                "title": document.titreDocument,
                "url": reverse(
                    "DocumentApp:telecharger", args=[candidate["document_id"]]
                ),
                "type_document": document.get_type_document_display(),
                "thematique": document.get_thematique_display(),
            }
        )
    return enriched


def search_documents(query: str) -> dict[str, Any]:
    """Return matching passages grouped by their current DocHub document."""
    candidates = search_passages(query)
    identifiers = extract_identifiers(query)
    requested_sprints = identifiers["sprints"]
    grouped_matches: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for candidate in candidates:
        grouped_matches[candidate["document_id"]].append(candidate)

    high_score = float(os.getenv("RAG_SCORE_HIGH", "0.60"))
    medium_score = float(os.getenv("RAG_SCORE_MEDIUM", "0.45"))
    documents = []
    for document_id, passages in grouped_matches.items():
        passages.sort(key=lambda passage: passage["ranking_score"], reverse=True)
        passages = passages[:2]
        best_score = passages[0]["score"]
        documents.append(
            {
                "document_id": document_id,
                "title": passages[0]["title"],
                "url": passages[0]["url"],
                "type_document": passages[0]["type_document"],
                "thematique": passages[0]["thematique"],
                "best_score": best_score,
                "relevance": _relevance(best_score, high_score, medium_score),
                "passages": [
                    {
                        "passage_id": passage["passage_id"],
                        "page": passage["page"],
                        "text": clean_passage_text(
                            passage["text"], passage["title"], query
                        ),
                        "score": passage["score"],
                        "ranking_score": passage["ranking_score"],
                        "is_best": False,
                    }
                    for passage in passages
                ],
            }
        )

    documents.sort(
        key=lambda document: document["passages"][0]["ranking_score"], reverse=True
    )
    if not documents:
        return {
            "status": "empty",
            "summary": EMPTY_MESSAGE,
            "message": EMPTY_MESSAGE,
            "documents": [],
            "answer": None,
            "sections": [],
        }

    documents[0]["passages"][0]["is_best"] = True
    passage_count = sum(len(document["passages"]) for document in documents)
    answer_candidate = candidates[0]
    answer = _passage_view(answer_candidate, query, ANSWER_LENGTH)
    sections = []
    if len(requested_sprints) >= 2:
        for sprint in requested_sprints:
            sprint_candidates = [
                candidate
                for candidate in candidates
                if sprint in candidate["identifiers"]["sprints"]
            ][:2]
            sections.append(
                {
                    "label": f"Sprint {sprint}",
                    "passages": [
                        _passage_view(candidate, query, ANSWER_LENGTH)
                        for candidate in sprint_candidates
                    ],
                }
            )

    return {
        "status": "ok",
        "summary": _summary(passage_count, len(documents)),
        "documents": documents,
        "answer": answer,
        "sections": sections,
    }


QDRANT_ERRORS = (ApiException, ResponseHandlingException, TransportError, ValueError)
