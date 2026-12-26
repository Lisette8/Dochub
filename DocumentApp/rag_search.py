"""Search indexed document passages and format them for the chat interface."""

from __future__ import annotations

import os
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from math import log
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
CODE_PATTERN = re.compile(
    r"(?<!\w)(?P<letters>[A-Za-z]{2,})(?P<separator>-|\s+)"
    r"(?P<number>\d{1,6})(?!\w|\.\d)"
)
CODE_RANGE_PATTERN = re.compile(
    r"(?<!\w)(?P<letters>[A-Za-z]{2,})(?P<separator>-|\s+)"
    r"(?P<start>\d{1,3})\s*(?:à|a|–|—)\s*"
    r"(?P=letters)(?:-|\s+)(?P<end>\d{1,3})(?!\w|\.\d)",
    re.IGNORECASE,
)
STORY_PATTERN = re.compile(r"\bUS[- ]?(\d{1,3})\b", re.IGNORECASE)
STORY_RANGE_PATTERN = re.compile(
    r"\bUS[- ]?(\d{1,3})\s*(?:à|a|–|—)\s*US[- ]?(\d{1,3})\b",
    re.IGNORECASE,
)
NUMBER_PATTERN = re.compile(
    r"(?<![\w-])(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)"
    r"(?:[,.]\d+)?%?(?!\w)"
)
SECTION_REFERENCE_PATTERN = re.compile(
    r"(?<!\w)(?i:(?P<kind>sprint|spring|chapitre|chapter|article|section|"
    r"partie|part|annexe|annex|appendix|phase|étape|etape|step))\b\s*[-:]?\s*"
    r"(?P<number>\d{1,3}(?:\.\d+)*|[IVXLCDM]+|[A-Z])(?!\w|\.\d)"
)
NUMBERED_HEADING_REFERENCE = re.compile(r"^\s*(\d+(?:\.\d+)*)(?:[.)])?\s+\S")
SECTION_TITLE_BOOST = 0.01
ASSISTANT_SOURCE_LIMIT = 3
ASSISTANT_CROSS_SOURCE_LIMIT = 8
ASSISTANT_SOURCE_TEXT_LIMIT = 3000
ASSISTANT_SHORT_SOURCE_TEXT_LIMIT = 800
ASSISTANT_LISTING_TEXT_LIMIT = 6000
LISTING_DOCUMENT_LIMIT = 3
QUOTED_TITLE_PATTERN = re.compile(r'[«“"]\s*([^«»“”"]{2,200}?)\s*[»”"]')
# Applied to lowercase text without accents.
LISTING_QUESTION_PATTERN = re.compile(
    r"\b(?:quel(?:le)?s|sont|tous|toutes|liste[rz]?|enumere[rz]?|combien|"
    r"are|all|every|list|how many|which \w+s)\b"
)
# Questions about one thing or asking for an explanation. Any other wording,
# such as "les stories de X" or plain keywords, may expect a list.
SINGLE_ANSWER_PATTERN = re.compile(
    r"\b(?:quel(?:le)?|qui|comment|pourquoi|quand|est-ce|resume[rz]?|explique[rz]?|"
    r"compare[rz]?|difference|what|who|when|where|why|how|which|explain|summari[sz]e)\b"
)
CURRENCY_MARKER_PATTERN = re.compile(
    r"[$€£]|\b(?:TND|DT|EUR|USD|GBP|dinars?)\b",
    re.IGNORECASE,
)
SECTION_QUERY_STOP_WORDS = {
    "a", "au", "aux", "avec", "comment", "dans", "de", "des", "du", "et", "la",
    "le", "les", "ou", "par", "pour", "quel", "quelle", "quels", "quelles",
    "the", "what", "when", "where", "which", "who",
}
CROSS_SOURCE_STOP_WORDS = SECTION_QUERY_STOP_WORDS | {
    "a", "are", "de", "des", "do", "du", "est", "for", "give", "has", "how",
    "in", "is", "it", "la", "le", "les", "list", "me", "moi", "of", "on", "or",
    "please", "que", "qui", "show", "so", "sont", "tell", "the", "to", "un",
    "une", "what", "when", "where", "which", "who", "with",
}


def _normalize_section_word(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(character for character in normalized if not unicodedata.combining(character))


def _normalize_section_reference(kind: str, number: str) -> tuple[str, str]:
    normalized_kind = _normalize_section_word(kind)
    normalized_kind = {
        "spring": "sprint",
        "chapter": "chapitre",
        "part": "partie",
        "annex": "annexe",
        "appendix": "annexe",
        "etape": "etape",
        "step": "etape",
    }.get(normalized_kind, normalized_kind)
    normalized_number = number.upper()
    if re.fullmatch(r"\d+(?:\.\d+)*", number):
        normalized_number = ".".join(
            str(int(part)) for part in number.split(".")
        )
    return normalized_kind, normalized_number


def _section_references(value: str) -> set[tuple[str, str]]:
    references: set[tuple[str, str]] = set()
    for match in SECTION_REFERENCE_PATTERN.finditer(value):
        number = match.group("number")
        if (
            not re.fullmatch(r"\d+(?:\.\d+)*", number)
            and match.start() > 0
            and value[match.start() - 1] in {"'", "’"}
        ):
            continue
        references.add(
            _normalize_section_reference(match.group("kind"), number)
        )
    numbered_heading = NUMBERED_HEADING_REFERENCE.match(value)
    if numbered_heading:
        number = numbered_heading.group(1)
        normalized_number = ".".join(
            str(int(part)) for part in number.split(".")
        )
        references.add(("section", normalized_number))
    return references


def extract_codes(text: str) -> set[tuple[str, int]]:
    """Extract explicit letter-number codes, preserving their letter prefix."""
    codes: set[tuple[str, int]] = set()

    def allow_spaced_code(prefix: str, separator: str) -> bool:
        return separator == "-" or prefix.isupper() or prefix.casefold() == "us"

    for match in CODE_RANGE_PATTERN.finditer(text):
        prefix = match.group("letters")
        if not allow_spaced_code(prefix, match.group("separator")):
            continue
        start = int(match.group("start"))
        end = int(match.group("end"))
        step = 1 if end >= start else -1
        codes.update(
            (prefix.upper(), number)
            for number in range(start, end + step, step)
        )

    for match in CODE_PATTERN.finditer(text):
        prefix = match.group("letters")
        if not allow_spaced_code(prefix, match.group("separator")):
            continue
        codes.add((prefix.upper(), int(match.group("number"))))
    return codes


def _section_priority(
    query_references: set[tuple[str, str]],
    section: str | None,
    text: str,
) -> int:
    if not query_references:
        return 0
    section_references = _section_references(section or "")
    text_references = _section_references(text)
    if query_references.intersection(section_references):
        return 0
    if query_references.intersection(text_references):
        return 1
    if {kind for kind, _ in query_references}.intersection(
        kind for kind, _ in section_references | text_references
    ):
        return 3
    return 2


def _candidate_order_key(candidate: dict[str, Any]) -> tuple[int, float]:
    return -candidate["section_priority"], candidate["ranking_score"]


def _section_title_matches_query(section: str | None, query: str) -> bool:
    if not section:
        return False
    query_terms = {
        _normalize_section_word(word)
        for word in re.findall(r"\w+", query, flags=re.UNICODE)
        if len(word) >= 3 and _normalize_section_word(word) not in SECTION_QUERY_STOP_WORDS
    }
    title_terms = {
        _normalize_section_word(word)
        for word in re.findall(r"\w+", section, flags=re.UNICODE)
        if len(word) >= 3
    }
    return bool(query_terms.intersection(title_terms))


def section_ranking_key(
    query: str,
    section: str | None,
    text: str,
    score: float,
) -> tuple[int, float]:
    """Apply the shared section priority and title-word preference."""
    references = _section_references(query)
    priority = _section_priority(references, section, text)
    section_references = _section_references(section or "")
    text_references = _section_references(text)
    candidate_references = section_references | text_references
    query_codes = extract_codes(query)
    passage_codes = extract_codes(text)

    if references or query_codes:
        boost = float(os.getenv("RAG_ID_BOOST", "0.15"))
        penalty = float(os.getenv("RAG_ID_PENALTY", "0.15"))
        matched_references = references.intersection(candidate_references)
        score += boost * len(matched_references)
        matched_kinds = {kind for kind, _ in matched_references}
        mismatched_kinds = {
            kind
            for kind, _ in references
            if kind not in matched_kinds
            and any(
                candidate_kind == kind
                for candidate_kind, _ in candidate_references
            )
        }
        score -= penalty * len(mismatched_kinds)

        matched_codes = query_codes.intersection(passage_codes)
        if matched_codes:
            score += boost * len(matched_codes)
        elif query_codes and passage_codes:
            score -= penalty

    if not references and _section_title_matches_query(section, query):
        score += SECTION_TITLE_BOOST
    return priority, score


def section_ranking_order(
    query: str,
    section: str | None,
    text: str,
    score: float,
) -> tuple[int, float]:
    """Return the shared descending sort key for a raw Qdrant result."""
    priority, adjusted_score = section_ranking_key(query, section, text, score)
    return -priority, adjusted_score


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


def _normalized_number(value: str) -> str | None:
    number = re.sub(r"[ \u00a0\u202f]", "", value).rstrip("%")
    if "," in number and "." in number:
        decimal_separator = "," if number.rfind(",") > number.rfind(".") else "."
        grouping_separator = "." if decimal_separator == "," else ","
        number = number.replace(grouping_separator, "")
        number = number.replace(decimal_separator, ".")
    else:
        number = number.replace(",", ".")
    try:
        return format(Decimal(number).normalize(), "f")
    except InvalidOperation:
        return None


def _numeric_terms(text: str) -> set[str]:
    return {
        normalized
        for match in NUMBER_PATTERN.finditer(text)
        if (normalized := _normalized_number(match.group()))
    }


def _significant_numeric_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for match in NUMBER_PATTERN.finditer(text):
        digit_count = sum(character.isdigit() for character in match.group())
        before = text[max(0, match.start() - 12) : match.start()]
        after = text[match.end() : match.end() + 16]
        if (
            digit_count >= 3
            or CURRENCY_MARKER_PATTERN.search(before)
            or CURRENCY_MARKER_PATTERN.search(after)
        ):
            normalized = _normalized_number(match.group())
            if normalized:
                terms.add(normalized)
    return terms


def _has_exact_requested_value(
    query: str,
    text: str,
    requested_identifiers: dict[str, list[int]],
    section: str | None = None,
) -> bool:
    passage_identifiers = extract_identifiers(text)
    if set(requested_identifiers["sprints"]).intersection(
        passage_identifiers["sprints"]
    ) or set(requested_identifiers["stories"]).intersection(
        passage_identifiers["stories"]
    ):
        return True
    if extract_codes(query).intersection(extract_codes(text)):
        return True
    if _section_references(query).intersection(
        _section_references(section or "") | _section_references(text)
    ):
        return True
    return bool(
        _significant_numeric_terms(query).intersection(
            _significant_numeric_terms(text)
        )
    )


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
    section: str | None = None,
) -> str:
    """Remove the indexed title and normalize whitespace without merging paragraphs."""
    content = str(text or "")
    title_prefix = re.match(rf"^{re.escape(title)}\r?\n\r?\n", content)
    if title_prefix:
        content = content[title_prefix.end():]
    if section:
        section_prefix = re.match(
            rf"^{re.escape(section)}[ \t]*\r?\n(?:[ \t]*\r?\n)?",
            content,
        )
        if section_prefix:
            content = content[section_prefix.end():]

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
        "section": candidate["section"],
        "text": clean_passage_text(
            candidate["text"],
            candidate["title"],
            query,
            limit=limit,
            section=candidate["section"],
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


def _context_chunk_text(payload: dict[str, Any], title: str, section: str | None) -> str:
    text = str(payload.get("text") or "")
    title_prefix = f"{title}\n\n"
    if title and text.startswith(title_prefix):
        text = text[len(title_prefix):]
    payload_section = payload.get("section")
    section_label = payload_section if isinstance(payload_section, str) else section
    if section_label:
        labels = [section_label]
        child_label = section_label.rsplit(" > ", maxsplit=1)[-1]
        if child_label != section_label:
            labels.append(child_label)
        for label in labels:
            section_prefix = re.match(
                rf"^{re.escape(label)}[ \t]*\r?\n(?:[ \t]*\r?\n)?",
                text,
            )
            if section_prefix:
                text = text[section_prefix.end():]
                break
    return text.strip()


def _section_family(section: str) -> str:
    if " > " in section:
        return section.rsplit(" > ", maxsplit=1)[0]
    return section


def _belongs_to_section_family(section: Any, family: str) -> bool:
    return isinstance(section, str) and (
        section == family or section.startswith(f"{family} > ")
    )


def _merge_context_chunks(chunks: list[dict[str, Any]], title: str, section: str | None) -> str:
    merged = ""
    for chunk in chunks:
        text = _context_chunk_text(chunk, title, section)
        if not text:
            continue
        if not merged:
            merged = text
            continue

        previous_tokens = list(re.finditer(r"\S+", merged))
        current_tokens = list(re.finditer(r"\S+", text))
        overlap = min(len(previous_tokens), len(current_tokens), 256)
        while overlap:
            if all(
                previous_tokens[-overlap + index].group()
                == current_tokens[index].group()
                for index in range(overlap)
            ):
                break
            overlap -= 1
        if overlap:
            remainder = text[current_tokens[overlap - 1].end():]
            if remainder:
                if not merged[-1].isspace() and not remainder[0].isspace():
                    merged += " "
                merged += remainder
        else:
            merged += "\n\n" + text
    return merged.strip()


def _bounded_context_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    result: list[str] = []
    length = 0
    for line in text.splitlines(keepends=True):
        if length + len(line) <= limit:
            result.append(line)
            length += len(line)
            continue
        if "\t" in line or line.count("|") >= 2:
            if not result:
                result.append(line)
            break
        remaining = limit - length
        if remaining > 0:
            excerpt = line[:remaining]
            boundary = excerpt.rfind(" ")
            if boundary > 0:
                excerpt = excerpt[:boundary]
            result.append(excerpt)
        break
    return "".join(result).rstrip()


def _chunk_text_overlap(left: str, right: str) -> bool:
    left_tokens = re.findall(r"\S+", left.casefold())
    right_tokens = re.findall(r"\S+", right.casefold())
    overlap = min(len(left_tokens), len(right_tokens), 256)
    return any(
        left_tokens[-count:] == right_tokens[:count]
        for count in range(overlap, 0, -1)
    )


def _table_boundary_is_cut(left: str, right: str) -> bool:
    if not left.strip() or not right.strip():
        return False
    left_line = left.rstrip().splitlines()[-1]
    right_line = right.lstrip().splitlines()[0]
    is_table = (
        "\t" in left_line
        or "\t" in right_line
        or left_line.count("|") >= 2
        or right_line.count("|") >= 2
    )
    return is_table and (
        left_line.endswith(("\t", "|"))
        or right_line.startswith(("\t", "|"))
        or _chunk_text_overlap(left, right)
    )


def _boundary_is_cut(left: str, right: str) -> bool:
    if not left.strip() or not right.strip():
        return False
    left_line = left.rstrip().splitlines()[-1]
    right_line = right.lstrip().splitlines()[0]
    if (
        "\t" in left_line
        or "\t" in right_line
        or left_line.count("|") >= 2
        or right_line.count("|") >= 2
    ):
        return _table_boundary_is_cut(left, right)
    return not bool(re.search(r"[.!?][\"'’)\]]*$", left.rstrip()))


def _query_content_terms(query: str) -> set[str]:
    without_references = SECTION_REFERENCE_PATTERN.sub(" ", query)
    without_codes = CODE_RANGE_PATTERN.sub(" ", without_references)
    without_codes = CODE_PATTERN.sub(" ", without_codes)
    stop_words = {
        _normalize_section_word(word)
        for word in CROSS_SOURCE_STOP_WORDS
    }
    return {
        _normalize_section_word(word)
        for word in re.findall(r"[^\W_]+", without_codes, re.UNICODE)
        if len(word) > 2
        and _normalize_section_word(word) not in stop_words
        and not word.isdigit()
    }


def _cross_source_candidates(
    query: str,
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    references = _section_references(query)
    codes = extract_codes(query)
    terms = _query_content_terms(query)
    if not terms or not candidates:
        return None

    candidate_terms = [
        {
            _normalize_section_word(word)
            for word in re.findall(
                r"[^\W_]+",
                f'{candidate.get("section") or ""} {candidate.get("text") or ""}',
                re.UNICODE,
            )
        }
        for candidate in candidates
    ]
    document_frequency = {
        term: sum(term in present for present in candidate_terms)
        for term in terms
    }
    relevant_terms = {
        term
        for term, frequency in document_frequency.items()
        if frequency > 0
    }
    rare_cutoff = max(1, (len(candidates) + 1) // 2)
    distinctive_terms = {
        term
        for term in relevant_terms
        if document_frequency[term] <= rare_cutoff
    }
    requested = [
        candidate
        for candidate in candidates
        if (
            references
            & _section_references(str(candidate.get("section") or ""))
        )
        or (codes & extract_codes(str(candidate.get("text") or "")))
    ]
    terms_spread_across_passages = bool(
        len(distinctive_terms) > 1
        and not any(
            distinctive_terms.issubset(present)
            for present in candidate_terms
        )
    )
    repeated_distinctive_terms = any(
        document_frequency[term] > 1 for term in distinctive_terms
    )
    if not (
        ((references or codes) and relevant_terms)
        or terms_spread_across_passages
        or repeated_distinctive_terms
    ):
        return None

    weights = {
        term: 1.0 + log((len(candidates) + 1) / (frequency + 1))
        for term, frequency in document_frequency.items()
    }

    def hybrid_score(candidate: dict[str, Any]) -> float:
        present = {
            _normalize_section_word(word)
            for word in re.findall(
                r"[^\W_]+",
                f'{candidate.get("section") or ""} {candidate.get("text") or ""}',
                re.UNICODE,
            )
        }
        lexical_bonus = sum(weights[term] for term in terms if term in present)
        return float(candidate.get("rrf_score", candidate.get("ranking_score", 0))) + (
            0.01 * lexical_bonus
        )

    hybrid = sorted(candidates, key=hybrid_score, reverse=True)
    requested.sort(key=hybrid_score, reverse=True)
    distinctive = [
        candidate
        for candidate, present in zip(candidates, candidate_terms, strict=True)
        if distinctive_terms.intersection(present)
    ]
    distinctive.sort(
        key=lambda candidate: (
            sum(
                weights[term]
                for term in distinctive_terms
                if term
                in {
                    _normalize_section_word(word)
                    for word in re.findall(
                        r"[^\W_]+",
                        f'{candidate.get("section") or ""} {candidate.get("text") or ""}',
                        re.UNICODE,
                    )
                }
            ),
            hybrid_score(candidate),
        ),
        reverse=True,
    )

    ordered: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    pool_indices = [0, 0, 0]
    pools = (requested, distinctive, hybrid)
    while any(index < len(pool) for index, pool in zip(pool_indices, pools, strict=True)):
        for pool_index, pool in enumerate(pools):
            index = pool_indices[pool_index]
            if index >= len(pool):
                continue
            candidate = pool[index]
            pool_indices[pool_index] += 1
            identity = (
                candidate.get("passage_id"),
                candidate.get("document_id"),
                candidate.get("chunk_index"),
                candidate.get("section"),
            )
            if identity not in seen:
                seen.add(identity)
                ordered.append(candidate)
    return ordered


def _expand_code_ranges(text: str) -> str:
    """Write "AB-08 à AB-10" as "AB-08, AB-09, AB-10": models misread ranges."""

    def expand(match: re.Match[str]) -> str:
        start, end = match.group("start"), match.group("end")
        if not 0 < int(end) - int(start) <= 100:
            return match.group()
        prefix = match.group("letters") + match.group("separator")
        return ", ".join(
            f"{prefix}{number:0{len(start)}d}"
            for number in range(int(start), int(end) + 1)
        )

    return CODE_RANGE_PATTERN.sub(expand, text)


def _word_stems(text: str) -> set[str]:
    """Return normalized words without their plural mark."""
    return {
        _normalize_section_word(word).rstrip("sx")
        for word in re.findall(r"[^\W_]+", text, re.UNICODE)
    }


def _table_rows(chunks: list[dict[str, Any]]) -> dict[str, tuple[str, Any]]:
    """Map each distinct table row of a document to its header and page."""
    rows: dict[str, tuple[str, Any]] = {}
    for chunk in sorted(
        chunks, key=lambda item: _payload_integer(item, "chunk_index") or 0
    ):
        header: str | None = None
        for line in str(chunk.get("text") or "").splitlines():
            line = line.strip()
            if "\t" not in line and line.count("|") < 2:
                header = None
            elif header is None:
                header = line  # The chunker repeats the header above each group.
            elif line != header and not re.fullmatch(r"[\s|:-]+", line):
                rows.setdefault(line, (header, chunk.get("page")))
    return rows


def _listing_source(
    query: str,
    candidates: list[dict[str, Any]],
    chunks_by_document: dict[int, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    """Gather the table rows answering a question that asks for a complete list.

    Passage search only returns the closest passages, so a list spread over
    many pages would be partial. All rows of the best documents are compared
    with the words of the question instead.
    """
    if extract_codes(query):
        return None  # A question about a given code already targets its row.
    question = _normalize_section_word(query)
    if SINGLE_ANSWER_PATTERN.search(question) and not LISTING_QUESTION_PATTERN.search(
        question
    ):
        return None
    terms = _word_stems(" ".join(_query_content_terms(query)))
    best: tuple[tuple[int, float], dict[str, Any], dict, dict] | None = None
    # shortcut: rows come from one document, merge several if lists span documents
    documents = {
        candidate["document_id"]: candidate for candidate in reversed(candidates)
    }
    ranked_ids = list(
        dict.fromkeys(candidate["document_id"] for candidate in candidates)
    )
    for document_id in ranked_ids[:LISTING_DOCUMENT_LIMIT]:
        if document_id not in chunks_by_document:
            chunks_by_document[document_id] = qdrant_admin.document_chunks(document_id)
        rows = _table_rows(chunks_by_document[document_id])
        matches = {row: terms & _word_stems(row) for row in rows}
        weights = {
            term: log((len(rows) + 1) / (frequency + 1))
            for term in terms
            if (frequency := sum(term in found for found in matches.values()))
        }
        scores = {
            row: score
            for row, found in matches.items()
            if (score := sum(weights[term] for term in found)) > 0
        }
        if not scores:
            continue
        top_row = max(scores, key=scores.__getitem__)
        rank = (len(matches[top_row]), scores[top_row])
        if best is None or rank > best[0]:
            best = (rank, documents[document_id], rows, scores)
    if best is None:
        return None

    (_, top_score), candidate, rows, scores = best
    relevant = [row for row in scores if scores[row] >= 0.4 * top_score]
    if len(relevant) < 2:
        return None
    kept: set[str] = set()
    length = 0
    for row in sorted(relevant, key=scores.__getitem__, reverse=True):
        if length + len(row) > ASSISTANT_LISTING_TEXT_LIMIT:
            break
        kept.add(row)
        length += len(row) + 1
    if not kept:
        return None

    lines: list[str] = []
    pages: list[Any] = []
    previous_header: str | None = None
    for row in relevant:
        if row not in kept:
            continue
        header, page = rows[row]
        if header != previous_header:
            lines.extend(["", header] if lines else [header])
            previous_header = header
        lines.append(row)
        if page is not None and page not in pages:
            pages.append(page)
    if len(kept) < len(relevant):
        lines.append(f"(Liste incomplète : {len(kept)} lignes sur {len(relevant)})")
    return {
        "document_id": candidate["document_id"],
        "title": candidate["title"],
        "section": None,
        "page": pages,
        "link": candidate["url"],
        "url": candidate["url"],
        "text": "\n".join(lines),
    }


def _short_excerpt(text: str, query: str) -> str:
    if len(text) <= ASSISTANT_SHORT_SOURCE_TEXT_LIMIT:
        return text
    lines = text.splitlines()
    table_rows = [
        (index, line)
        for index, line in enumerate(lines)
        if "\t" in line or line.count("|") >= 2
    ]
    if table_rows:
        terms = _query_content_terms(query)
        matching_rows = [
            index
            for index, line in table_rows
            if terms
            & {
                _normalize_section_word(word)
                for word in re.findall(r"[^\W_]+", line, re.UNICODE)
            }
        ]
        if matching_rows:
            selected = set(matching_rows)
            for index, _ in table_rows:
                if index + 1 in selected:
                    selected.add(index)
            return "\n".join(lines[index] for index in sorted(selected))
    return _bounded_context_text(text, ASSISTANT_SHORT_SOURCE_TEXT_LIMIT)


def _fit_context_chunks(
    chunks: list[dict[str, Any]],
    anchor_index: int,
    title: str,
    section: str | None,
) -> list[dict[str, Any]]:
    indexed_chunks = {
        index: chunk
        for chunk in chunks
        if (index := _payload_integer(chunk, "chunk_index")) is not None
    }
    anchor = indexed_chunks.get(anchor_index)
    if anchor is None:
        return []

    selected = [anchor]
    selected_length = len(_context_chunk_text(anchor, title, section))
    left = anchor_index - 1
    right = anchor_index + 1
    left_open = left in indexed_chunks
    right_open = right in indexed_chunks
    kept_table_continuation = False
    while left_open or right_open:
        use_left = left_open and (
            not right_open or anchor_index - left <= right - anchor_index
        )
        next_index = left if use_left else right
        next_chunk = indexed_chunks[next_index]
        next_length = len(_context_chunk_text(next_chunk, title, section))
        separator_length = 2 if selected_length and next_length else 0
        if selected_length + separator_length + next_length > ASSISTANT_SOURCE_TEXT_LIMIT:
            adjacent_index = next_index + 1 if use_left else next_index - 1
            adjacent_chunk = indexed_chunks.get(adjacent_index)
            left_chunk, right_chunk = (
                (next_chunk, adjacent_chunk)
                if use_left
                else (adjacent_chunk, next_chunk)
            )
            if left_chunk is not None and right_chunk is not None:
                if _table_boundary_is_cut(
                    _context_chunk_text(left_chunk, title, section),
                    _context_chunk_text(right_chunk, title, section),
                ):
                    selected.append(next_chunk)
                    selected_length += separator_length + next_length
                    kept_table_continuation = True
                    if use_left:
                        left -= 1
                        left_open = left in indexed_chunks
                    else:
                        right += 1
                        right_open = right in indexed_chunks
                    continue
            if use_left:
                left_open = False
            else:
                right_open = False
            continue
        selected.append(next_chunk)
        selected_length += separator_length + next_length
        if use_left:
            left -= 1
            left_open = left in indexed_chunks
        else:
            right += 1
            right_open = right in indexed_chunks

    selected.sort(key=lambda chunk: _payload_integer(chunk, "chunk_index") or 0)
    if selected_length > ASSISTANT_SOURCE_TEXT_LIMIT and not kept_table_continuation:
        anchor_chunk = dict(anchor)
        text = _context_chunk_text(anchor_chunk, title, section)
        anchor_chunk["text"] = _bounded_context_text(
            text,
            ASSISTANT_SOURCE_TEXT_LIMIT,
        )
        selected = [anchor_chunk]
    return selected


def _context_source(
    candidate: dict[str, Any],
    document_chunks: list[dict[str, Any]],
) -> tuple[dict[str, Any], tuple[int, ...], tuple[int, int] | None, list[dict[str, Any]]]:
    document_id = candidate["document_id"]
    anchor_index = candidate["chunk_index"]
    section = candidate["section"]
    title = candidate["title"]
    chunks_by_index = {
        index: chunk
        for chunk in document_chunks
        if chunk.get("document_id", document_id) == document_id
        and (index := _payload_integer(chunk, "chunk_index")) is not None
    }
    if anchor_index is None:
        return (
            {
                "document_id": document_id,
                "title": title,
                "section": section,
                "page": [candidate["page"]] if candidate["page"] is not None else [],
                "link": candidate["url"],
                "url": candidate["url"],
                "text": _context_chunk_text(candidate, title, section),
            },
            (),
            None,
            [],
        )

    anchor = {
        "document_id": document_id,
        "chunk_index": anchor_index,
        "section": section,
        "page": candidate["page"],
        "text": candidate["text"],
    }
    chunks_by_index[anchor_index] = anchor
    run_key = None
    if section:
        family = _section_family(section)
        matching_indices = {
            index
            for index, chunk in chunks_by_index.items()
            if _belongs_to_section_family(chunk.get("section"), family)
        }
        lower = anchor_index
        upper = anchor_index
        while lower - 1 in matching_indices:
            lower -= 1
        while upper + 1 in matching_indices:
            upper += 1
        run_key = (lower, upper)
        context_chunks = [
            chunks_by_index[index]
            for index in range(lower, upper + 1)
        ]
    else:
        context_chunks = [
            chunks_by_index[index]
            for index in (anchor_index - 1, anchor_index, anchor_index + 1)
            if index in chunks_by_index
        ]

    selected = _fit_context_chunks(
        context_chunks,
        anchor_index,
        title,
        section,
    )
    source_text = _merge_context_chunks(selected, title, section)
    source_text = _bounded_context_text(source_text, ASSISTANT_SOURCE_TEXT_LIMIT)
    pages = list(
        dict.fromkeys(
            chunk.get("page")
            for chunk in selected
            if chunk.get("page") is not None
        )
    )
    selected_indices = tuple(
        index
        for chunk in selected
        if (index := _payload_integer(chunk, "chunk_index")) is not None
    )
    return (
        {
            "document_id": document_id,
            "title": title,
            "section": section,
            "page": pages,
            "link": candidate["url"],
            "url": candidate["url"],
            "text": source_text,
        },
        selected_indices,
        run_key,
        selected,
    )


def _short_context_source(
    candidate: dict[str, Any],
    document_chunks: list[dict[str, Any]],
    query: str,
) -> tuple[dict[str, Any], set[int]]:
    document_id = candidate["document_id"]
    anchor_index = candidate["chunk_index"]
    section = candidate["section"]
    title = candidate["title"]
    indexed_chunks = {
        index: chunk
        for chunk in document_chunks
        if chunk.get("document_id", document_id) == document_id
        and (index := _payload_integer(chunk, "chunk_index")) is not None
    }
    if anchor_index is None:
        selected = [candidate]
    else:
        anchor = {
            **candidate,
            "document_id": document_id,
            "chunk_index": anchor_index,
        }
        indexed_chunks[anchor_index] = anchor
        selected_by_index = {anchor_index: anchor}
        family = _section_family(section) if section else None

        def adjacent(index: int) -> dict[str, Any] | None:
            chunk = indexed_chunks.get(index)
            if chunk is None:
                return None
            if family and not _belongs_to_section_family(chunk.get("section"), family):
                return None
            if not family and chunk.get("section"):
                return None
            return chunk

        left_index = anchor_index
        while (left_chunk := adjacent(left_index - 1)) is not None:
            current = selected_by_index[left_index]
            left_text = _context_chunk_text(left_chunk, title, section)
            current_text = _context_chunk_text(current, title, section)
            if not _boundary_is_cut(left_text, current_text):
                break
            selected_by_index[left_index - 1] = left_chunk
            left_index -= 1

        right_index = anchor_index
        while (right_chunk := adjacent(right_index + 1)) is not None:
            current = selected_by_index[right_index]
            current_text = _context_chunk_text(current, title, section)
            right_text = _context_chunk_text(right_chunk, title, section)
            if not _boundary_is_cut(current_text, right_text):
                break
            selected_by_index[right_index + 1] = right_chunk
            right_index += 1
        selected = [
            selected_by_index[index]
            for index in sorted(selected_by_index)
        ]

    text = _merge_context_chunks(selected, title, section)
    pages = list(
        dict.fromkeys(
            chunk.get("page")
            for chunk in selected
            if chunk.get("page") is not None
        )
    )
    indices = {
        index
        for chunk in selected
        if (index := _payload_integer(chunk, "chunk_index")) is not None
    }
    return (
        {
            "document_id": document_id,
            "title": title,
            "section": section,
            "page": pages,
            "link": candidate["url"],
            "url": candidate["url"],
            "text": _short_excerpt(text, query),
        },
        indices,
    )


def context_sources(
    candidates: list[dict[str, Any]],
    *,
    query: str = "",
    source_limit: int = ASSISTANT_SOURCE_LIMIT,
    short_following: bool = False,
    chunks_by_document: dict[int, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Expand distinct retrieval matches into bounded, contiguous source groups."""
    if chunks_by_document is None:
        chunks_by_document = {}
    sources: list[dict[str, Any]] = []
    source_chunk_indices: list[set[int]] = []
    source_runs: set[tuple[int, str, int, int]] = set()
    for candidate in candidates:
        if len(sources) >= source_limit:
            break
        document_id = candidate["document_id"]
        if document_id not in chunks_by_document:
            chunks_by_document[document_id] = qdrant_admin.document_chunks(
                document_id
            )
        source, indices, run_key, selected = _context_source(
            candidate,
            chunks_by_document[document_id],
        )
        section = candidate["section"]
        if section and run_key:
            run_identifier = (
                candidate["document_id"],
                _section_family(section),
                run_key[0],
                run_key[1],
            )
            if run_identifier in source_runs:
                continue
        if short_following and sources:
            source, indices = _short_context_source(
                candidate,
                chunks_by_document[document_id],
                query,
            )
            selected = [
                chunk
                for chunk in chunks_by_document[document_id]
                if _payload_integer(chunk, "chunk_index") in indices
            ]
        selected_indices = set(indices)
        if not section:
            overlapping_source = next(
                (
                    index
                    for index, existing in enumerate(sources)
                    if existing["document_id"] == candidate["document_id"]
                    and existing["section"] is None
                    and selected_indices.intersection(source_chunk_indices[index])
                ),
                None,
            )
            if overlapping_source is not None:
                existing = sources[overlapping_source]
                combined = {
                    _payload_integer(chunk, "chunk_index"): chunk
                    for chunk in selected + [
                        item
                        for item in chunks_by_document[candidate["document_id"]]
                        if _payload_integer(item, "chunk_index")
                        in source_chunk_indices[overlapping_source]
                    ]
                }
                merged_chunks = [
                    combined[index]
                    for index in sorted(combined)
                    if index is not None
                ]
                existing["text"] = _merge_context_chunks(
                    merged_chunks,
                    existing["title"],
                    None,
                )
                existing["text"] = _bounded_context_text(
                    existing["text"],
                    ASSISTANT_SOURCE_TEXT_LIMIT,
                )
                existing["page"] = list(
                    dict.fromkeys(
                        existing["page"] + source["page"]
                    )
                )
                source_chunk_indices[overlapping_source].update(selected_indices)
                continue
        if section and run_key:
            source_runs.add(run_identifier)
        sources.append(source)
        source_chunk_indices.append(selected_indices)

    for number, source in enumerate(sources, start=1):
        source["number"] = number
    return sources


def _cited_document_ids(query: str) -> list[int]:
    """Return the documents whose exact title is quoted in the question."""
    titles = [match.group(1) for match in QUOTED_TITLE_PATTERN.finditer(query)]
    return [
        document_id
        for title in titles
        for document_id in Document.objects.filter(
            titreDocument__iexact=title
        ).values_list("pk", flat=True)
    ]


def search_passages(
    query: str,
    ignore_threshold: bool = False,
    *,
    top_k: int | None = None,
    type_document: str | None = None,
    thematique: str | None = None,
    document_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Return ranked candidates without changing their original cosine scores.

    Explicit section references and codes use the same ranking rules in each
    search path; ordinary questions retain Qdrant's relevance ordering.
    """
    if top_k is not None and (
        not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0
    ):
        raise ValueError("Le nombre de résultats doit être positif.")

    configured_top_k = (
        top_k if top_k is not None else int(os.getenv("RAG_SEARCH_TOP_K", "12"))
    )
    identifiers = extract_identifiers(query)
    section_references = _section_references(query)
    query_codes = extract_codes(query)
    has_identifiers = bool(
        identifiers["sprints"]
        or identifiers["stories"]
        or section_references
        or query_codes
    )
    if has_identifiers:
        candidate_limit = int(os.getenv("RAG_ID_POOL", "50"))
    elif top_k is not None:
        candidate_limit = configured_top_k
    else:
        candidate_limit = configured_top_k * 3
    min_score = minimum_score()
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
    if document_ids:
        conditions.append(
            models.FieldCondition(
                key="document_id",
                match=models.MatchAny(any=document_ids),
            )
        )
    query_filter = models.Filter(must=conditions) if conditions else None
    matches = qdrant_admin.hybrid_search(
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
            text = payload["text"]
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        dense_score_value = match.get("dense_score", match.get("score"))
        dense_score = (
            float(dense_score_value) if dense_score_value is not None else None
        )
        score = dense_score if dense_score is not None else 0.0
        below_threshold = dense_score is None or dense_score < min_score
        section = payload.get("section")
        section = section if isinstance(section, str) else None
        exact_requested_value = _has_exact_requested_value(
            query,
            text,
            identifiers,
            section,
        )
        if (
            not ignore_threshold
            and below_threshold
            and not exact_requested_value
        ):
            continue

        passage_identifiers = extract_identifiers(text)
        rrf_score = float(match.get("rrf_score", score))
        ranking_score = rrf_score
        section_priority, ranking_score = section_ranking_key(
            query,
            section,
            text,
            ranking_score,
        )

        candidates.append(
            {
                "document_id": document_id,
                "passage_id": f"{document_id}:{match_index}",
                "page": payload.get("page"),
                "section": section,
                "section_priority": section_priority,
                "chunk_index": _payload_integer(payload, "chunk_index"),
                "total_chunks": _payload_integer(payload, "total_chunks"),
                "text": text,
                "score": score,
                "dense_score": dense_score,
                "sparse_score": match.get("sparse_score"),
                "rrf_score": rrf_score,
                "ranking_score": ranking_score,
                "below_threshold": below_threshold,
                "exact_requested_value": exact_requested_value,
                "identifiers": passage_identifiers,
            }
        )

    candidates.sort(key=_candidate_order_key, reverse=True)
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


def search_documents(query: str, *, include_sources: bool = False) -> dict[str, Any]:
    """Return matching passages grouped by their current DocHub document."""
    cited_ids = _cited_document_ids(query)
    if cited_ids:
        # The document is chosen by its title: a low score must not hide it.
        candidates = search_passages(
            query, ignore_threshold=True, document_ids=cited_ids
        )
    else:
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
        passages.sort(key=_candidate_order_key, reverse=True)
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
                "_section_priority": passages[0]["section_priority"],
                "passages": [
                    {
                        "passage_id": passage["passage_id"],
                        "page": passage["page"],
                        "section": passage["section"],
                        "text": clean_passage_text(
                            passage["text"],
                            passage["title"],
                            query,
                            section=passage["section"],
                        ),
                        "score": passage["score"],
                        "ranking_score": passage["ranking_score"],
                        "below_threshold": passage["below_threshold"],
                        "is_best": False,
                    }
                    for passage in passages
                ],
            }
        )

    documents.sort(
        key=lambda document: (
            -document["_section_priority"],
            document["passages"][0]["ranking_score"],
        ),
        reverse=True,
    )
    if not documents:
        result = {
            "status": "empty",
            "summary": EMPTY_MESSAGE,
            "message": EMPTY_MESSAGE,
            "documents": [],
            "answer": None,
            "sections": [],
        }
        if include_sources:
            result["sources"] = []
        return result

    for document in documents:
        document.pop("_section_priority")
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
                or ("sprint", str(sprint))
                in _section_references(candidate["section"] or "")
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

    result = {
        "status": "ok",
        "summary": _summary(passage_count, len(documents)),
        "documents": documents,
        "answer": answer,
        "sections": sections,
    }
    if include_sources:
        chunks_by_document: dict[int, list[dict[str, Any]]] = {}
        # The words of a cited title say nothing about the passages to choose.
        topic = QUOTED_TITLE_PATTERN.sub(" ", query) if cited_ids else query
        listing = _listing_source(topic, candidates, chunks_by_document)
        cross_source_candidates = _cross_source_candidates(topic, candidates)
        if cross_source_candidates is None:
            result["sources"] = context_sources(
                candidates,
                query=query,
                chunks_by_document=chunks_by_document,
            )
        else:
            result["sources"] = context_sources(
                cross_source_candidates,
                query=query,
                source_limit=ASSISTANT_CROSS_SOURCE_LIMIT,
                short_following=True,
                chunks_by_document=chunks_by_document,
            )
        if listing is not None:
            sources = [listing, *result["sources"]][:ASSISTANT_CROSS_SOURCE_LIMIT]
            for number, source in enumerate(sources, start=1):
                source["number"] = number
                source["text"] = _expand_code_ranges(source["text"])
            result["sources"] = sources
    return result


QDRANT_ERRORS = (ApiException, ResponseHandlingException, TransportError, ValueError)
