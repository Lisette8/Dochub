import json
import logging
import os
import re
from time import perf_counter

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views import View

from . import qdrant_admin
from . import rag_search
from .models import Document
from .rag import index_document
from .views import AdminRequiredMixin
from rag.embedder import CollectionSchemaMismatch


logger = logging.getLogger(__name__)
PAYLOAD_PREVIEW_LENGTH = 1200
POINTS_PER_PAGE = 20


def _payload_preview(payload):
    def sanitize(value):
        if isinstance(value, dict):
            return {
                key: sanitize(item)
                for key, item in value.items()
                if key.lower().replace("-", "_") != "source_path"
                and "api_key" not in key.lower().replace("-", "_")
            }
        if isinstance(value, (list, tuple)):
            return [sanitize(item) for item in value]
        if isinstance(value, str):
            api_key = os.getenv("QDRANT_API_KEY")
            if api_key:
                value = value.replace(api_key, "[masqué]")
            return re.sub(r"https?://\S+", "[URL masquée]", value)
        return value

    preview = json.dumps(sanitize(payload), ensure_ascii=False, default=str)
    if len(preview) > PAYLOAD_PREVIEW_LENGTH:
        return preview[:PAYLOAD_PREVIEW_LENGTH] + "…"
    return preview


def _safe_payload_text(payload):
    text = str(payload.get("text") or "")
    api_key = os.getenv("QDRANT_API_KEY")
    if api_key:
        text = text.replace(api_key, "[masqué]")
    return re.sub(r"https?://\S+", "[URL masquée]", text)


def _admin_search_response(
    question,
    top_k,
    type_document="",
    thematique="",
    ignore_threshold=False,
):
    threshold = rag_search.minimum_score()
    started_at = perf_counter()
    passages = rag_search.search_passages(
        question,
        ignore_threshold=ignore_threshold,
        top_k=top_k,
        type_document=type_document or None,
        thematique=thematique or None,
    )
    results = [
        {
            "rank": rank,
            "document_id": passage["document_id"],
            "title": passage["title"],
            "url": passage["url"],
            "page": passage["page"],
            "section": passage.get("section"),
            "chunk_index": passage["chunk_index"],
            "total_chunks": passage["total_chunks"],
            "type_document": passage["type_document"],
            "thematique": passage["thematique"],
            "text": rag_search.clean_passage_text(
                passage["text"],
                passage["title"],
                question,
                limit=800,
                section=passage.get("section"),
            ),
            "score": passage["score"],
            "ranking_score": passage["ranking_score"],
            "below_threshold": passage["below_threshold"],
        }
        for rank, passage in enumerate(passages, start=1)
    ]
    identifiers = rag_search.extract_identifiers(question)
    detected_identifiers = [
        *(f"Sprint {number}" for number in identifiers["sprints"]),
        *(f"US-{number}" for number in identifiers["stories"]),
    ]
    return {
        "status": "ok" if results else "empty",
        "elapsed_ms": int((perf_counter() - started_at) * 1000),
        "threshold": threshold,
        "detected_identifiers": detected_identifiers,
        "results": results,
    }


def _valid_search_options(type_document, thematique, top_k):
    return (
        type(top_k) is int
        and top_k in {3, 5, 10}
        and isinstance(type_document, str)
        and type_document in ("", *Document.TypeDocument.values)
        and isinstance(thematique, str)
        and thematique in ("", *Document.Thematique.values)
    )


def _search_excerpt(text, limit=250):
    if len(text) <= limit:
        return text, False
    boundary = text.rfind(" ", 0, limit + 1)
    if boundary <= 0:
        boundary = limit
    return text[:boundary] + "…", True


def _display_value(value):
    if isinstance(value, dict):
        return ", ".join(f"{name}: {item}" for name, item in value.items())
    return str(value) if value is not None else "—"


def _display_collection(collection):
    return {
        **collection,
        "dimension_display": _display_value(collection["dimension"]),
        "distance_display": _display_value(collection["distance"]),
    }


def _reindex_error_message(document_id, exc):
    status_code = getattr(exc, "status_code", None)
    reason_phrase = getattr(exc, "reason_phrase", None)
    if status_code is not None:
        description = f"{status_code} {reason_phrase or ''}".strip()
    else:
        description = str(exc)

    for secret in (
        os.getenv("QDRANT_API_KEY"),
        os.getenv("QDRANT_URL"),
    ):
        if secret:
            description = description.replace(secret, "[masqué]")
    description = re.sub(r"https?://\S+", "[URL masquée]", description)
    description = re.sub(
        r"(?i)(api[_ -]?key\s*[:=]\s*)[^\s,;]+",
        r"\1[masquée]",
        description,
    )
    description = " ".join(description.split())
    return (
        f"Première erreur : document {document_id}, "
        f"{type(exc).__name__}, {description}"
    )[:200]


class QdrantCollectionsView(AdminRequiredMixin, View):
    template_name = "qdrant/collections.html"

    def _render(
        self,
        request,
        search_query="",
        search_response=None,
        search_options=None,
    ):
        search_options = search_options or {}
        search_results = (
            search_response.get("results", []) if search_response else []
        )
        search_display_results = []
        if search_response:
            threshold_percent = max(
                0,
                min(100, float(search_response["threshold"]) * 100),
            )
            for result in search_results:
                preview, has_more = _search_excerpt(result["text"])
                search_display_results.append(
                    {
                        **result,
                        "text_preview": preview,
                        "has_more": has_more,
                        "score_percent": max(
                            0,
                            min(100, float(result["score"]) * 100),
                        ),
                        "threshold_percent": threshold_percent,
                    }
                )
        active_name = qdrant_admin.active_collection_name()
        collections = []
        active = None
        expected_dimension = None
        indexed_ids = set()
        qdrant_available = False
        index_data_available = False
        dimension_warning = ""
        try:
            try:
                active_status = qdrant_admin.ensure_active_collection()
                expected_dimension = active_status["expected_dimension"]
            except CollectionSchemaMismatch as exc:
                dimension_warning = str(exc)

            collections = [
                _display_collection(item)
                for item in qdrant_admin.list_collections()
            ]
            active = next(
                (item for item in collections if item["name"] == active_name),
                None,
            )
            qdrant_available = True
            if active:
                indexed_ids = qdrant_admin.indexed_document_ids(active_name)
                index_data_available = True
        except Exception:
            qdrant_available = False
            index_data_available = False
            indexed_ids = set()
            logger.exception("Could not list Qdrant collections")
            messages.error(
                request,
                "Impossible de joindre Qdrant. Vérifiez la connexion et les identifiants.",
            )

        documents = list(
            Document.objects.only("idDocument", "titreDocument", "fichier").iterator()
        )
        documents_without_file = [
            {"id": document.pk, "title": document.titreDocument}
            for document in documents
            if not document.fichier or not document.fichier.name
        ]
        documents_with_file = [
            {"id": document.pk, "title": document.titreDocument}
            for document in documents
            if document.fichier and document.fichier.name
        ]
        if dimension_warning:
            messages.warning(request, dimension_warning)

        return render(
            request,
            self.template_name,
            {
                "collections": collections,
                "other_collections": [
                    item for item in collections if item["name"] != active_name
                ],
                "active_collection": active_name,
                "active": active,
                "active_present": active is not None,
                "expected_dimension": expected_dimension,
                "dimension_warning": dimension_warning,
                "qdrant_available": qdrant_available,
                "index_data_available": index_data_available,
                "documents_count": len(documents),
                "indexed_documents_count": (
                    len(indexed_ids) if index_data_available else None
                ),
                "unindexed_documents": (
                    [
                        document
                        for document in documents_with_file
                        if document["id"] not in indexed_ids
                    ]
                    if index_data_available
                    else []
                ),
                "documents_without_file": documents_without_file,
                "search_query": search_query,
                "search_response": search_response,
                "search_display_results": search_display_results,
                "search_document_count": len(
                    {result["document_id"] for result in search_results}
                ),
                "search_top_k": search_options.get("top_k", 5),
                "search_top_k_choices": (3, 5, 10),
                "search_type_document": search_options.get("type_document", ""),
                "search_thematique": search_options.get("thematique", ""),
                "search_ignore_threshold": search_options.get(
                    "ignore_threshold", False
                ),
                "type_document_choices": Document.TypeDocument.choices,
                "thematique_choices": Document.Thematique.choices,
            },
        )

    def get(self, request):
        return self._render(request)

    def post(self, request):
        query = request.POST.get("query", "").strip()
        try:
            top_k = int(request.POST.get("top_k", "5"))
        except (TypeError, ValueError):
            top_k = None
        type_document = request.POST.get("type_document", "")
        thematique = request.POST.get("thematique", "")
        ignore_threshold = request.POST.get("ignore_threshold") == "on"
        search_options = {
            "top_k": top_k,
            "type_document": type_document,
            "thematique": thematique,
            "ignore_threshold": ignore_threshold,
        }
        search_response = None
        if not 1 <= len(query) <= 500:
            messages.error(
                request,
                "La requête doit contenir de 1 à 500 caractères.",
            )
        elif not _valid_search_options(type_document, thematique, top_k):
            messages.error(request, "Les filtres ou le nombre de résultats sont invalides.")
        else:
            try:
                search_response = _admin_search_response(
                    query,
                    top_k=top_k,
                    type_document=type_document,
                    thematique=thematique,
                    ignore_threshold=ignore_threshold,
                )
            except rag_search.QDRANT_ERRORS:
                logger.error("Qdrant search failed for the active collection")
                messages.error(
                    request,
                    "La recherche a échoué : Qdrant est injoignable ou "
                    "la collection active ne peut pas être interrogée.",
                )
        return self._render(
            request,
            search_query=query,
            search_response=search_response,
            search_options=search_options,
        )


class QdrantSearchView(AdminRequiredMixin, View):
    def post(self, request):
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {"status": "error", "message": "Le corps JSON est invalide."},
                status=400,
            )
        if not isinstance(payload, dict):
            return JsonResponse(
                {"status": "error", "message": "La requête doit être un objet JSON."},
                status=400,
            )

        question = payload.get("question")
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
            return JsonResponse(
                {
                    "status": "error",
                    "message": "La question doit contenir de 1 à 500 caractères.",
                },
                status=400,
            )
        question = question.strip()
        top_k = payload.get("top_k")
        type_document = payload.get("type_document", "")
        thematique = payload.get("thematique", "")
        ignore_threshold = payload.get("ignore_threshold", False)
        if not _valid_search_options(type_document, thematique, top_k):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Le nombre de résultats ou les filtres sont invalides.",
                },
                status=400,
            )
        if not isinstance(ignore_threshold, bool):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "La valeur du seuil doit être vraie ou fausse.",
                },
                status=400,
            )

        try:
            response = _admin_search_response(
                question,
                top_k=top_k,
                type_document=type_document,
                thematique=thematique,
                ignore_threshold=ignore_threshold,
            )
        except rag_search.QDRANT_ERRORS:
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Qdrant est temporairement indisponible.",
                },
                status=503,
            )
        return JsonResponse(response)


class QdrantCollectionDetailView(AdminRequiredMixin, View):
    template_name = "qdrant/detail.html"

    def _render(self, request, name, offset=0, search_results=None, search_query=""):
        context = {
            "collection": None,
            "points": [],
            "offset": offset,
            "previous_offset": max(offset - POINTS_PER_PAGE, 0),
            "next_offset": None,
            "active_collection": qdrant_admin.active_collection_name(),
            "search_query": search_query,
            "search_results": search_results or [],
        }
        try:
            collection = qdrant_admin.collection_details(name)
            collection = _display_collection(collection)
            page = qdrant_admin.sample_points(name, POINTS_PER_PAGE, offset)
            context.update(
                {
                    "collection": collection,
                    "points": [
                        {**point, "payload_preview": _payload_preview(point["payload"])}
                        for point in page["points"]
                    ],
                    "next_offset": page["next_offset"],
                }
            )
        except Exception:
            logger.exception("Could not load Qdrant collection %s", name)
            messages.error(
                request,
                "Impossible de joindre Qdrant ou de charger cette collection. "
                "Vérifiez la connexion et les identifiants.",
            )
        return render(request, self.template_name, context)

    def get(self, request, name):
        try:
            offset = int(request.GET.get("offset", "0"))
            if offset < 0:
                raise ValueError
        except (TypeError, ValueError):
            messages.error(request, "L’offset de pagination est invalide.")
            offset = 0
        return self._render(request, name, offset)

    def post(self, request, name):
        query = request.POST.get("query", "").strip()
        results = []
        if not query:
            messages.error(request, "Saisissez une requête à rechercher.")
        else:
            try:
                results = qdrant_admin.search(name, query, top_k=50)
                results.sort(
                    key=lambda result: rag_search.section_ranking_order(
                        query,
                        (result.get("payload") or {}).get("section"),
                        str((result.get("payload") or {}).get("text") or ""),
                        float(result["score"]),
                    ),
                    reverse=True,
                )
                results = results[:5]
                results = [
                    {
                        "score": result["score"],
                        "section": (result.get("payload") or {}).get("section"),
                        "text": _safe_payload_text(result.get("payload") or {}),
                    }
                    for result in results
                ]
            except Exception:
                logger.exception("Qdrant search failed for collection %s", name)
                messages.error(
                    request,
                    "La recherche a échoué : Qdrant est injoignable ou "
                    "la collection ne peut pas être interrogée.",
                )
        return self._render(
            request,
            name,
            search_results=results,
            search_query=query,
        )


class QdrantCollectionActionView(AdminRequiredMixin, View):
    def post(self, request, name):
        action = request.POST.get("action", "")
        if action != "reindex":
            messages.error(
                request,
                "Action inconnue. Seule la réindexation est autorisée.",
            )
            return redirect("DocumentApp:qdrant_collections")

        if name != qdrant_admin.active_collection_name():
            messages.error(
                request,
                "La réindexation est autorisée uniquement sur la collection active.",
            )
            return redirect("DocumentApp:qdrant_collections")

        try:
            qdrant_admin.ensure_active_collection()
        except Exception:
            logger.exception("Could not verify the active Qdrant collection")
            messages.error(
                request,
                "Impossible de réindexer : Qdrant est injoignable ou la collection "
                "active présente une configuration incompatible.",
            )
            return redirect("DocumentApp:qdrant_collections")

        successes = 0
        errors = 0
        first_error_message = None
        for document in Document.objects.iterator():
            try:
                index_document(document)
            except Exception as exc:
                errors += 1
                error_message = _reindex_error_message(document.pk, exc)
                if first_error_message is None:
                    first_error_message = error_message
                logger.error("Qdrant reindexing failed: %s", error_message)
            else:
                successes += 1
        if errors:
            messages.error(
                request,
                f"Réindexation terminée : {successes} réussite(s), {errors} erreur(s). "
                f"{first_error_message}",
            )
        else:
            messages.success(
                request,
                f"Réindexation terminée : {successes} réussite(s), 0 erreur.",
            )
        return redirect("DocumentApp:qdrant_collections")
