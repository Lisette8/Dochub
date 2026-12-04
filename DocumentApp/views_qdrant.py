import json
import logging

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views import View

from . import qdrant_admin
from .models import Document
from .rag import index_document
from .views import AdminRequiredMixin
from rag.embedder import CollectionDimensionMismatch


logger = logging.getLogger(__name__)
PAYLOAD_PREVIEW_LENGTH = 1200
POINTS_PER_PAGE = 20


def _payload_preview(payload):
    preview = json.dumps(payload, ensure_ascii=False, default=str)
    if len(preview) > PAYLOAD_PREVIEW_LENGTH:
        return preview[:PAYLOAD_PREVIEW_LENGTH] + "…"
    return preview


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


class QdrantCollectionsView(AdminRequiredMixin, View):
    template_name = "qdrant/collections.html"

    def _render(self, request, search_query="", search_results=None):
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
            except CollectionDimensionMismatch as exc:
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
                "search_results": search_results or [],
            },
        )

    def get(self, request):
        return self._render(request)

    def post(self, request):
        query = request.POST.get("query", "").strip()
        results = []
        if not query:
            messages.error(request, "Saisissez une requête à rechercher.")
        else:
            try:
                results = qdrant_admin.search(
                    qdrant_admin.active_collection_name(),
                    query,
                    top_k=5,
                )
                results = [
                    {
                        **result,
                        "payload_preview": _payload_preview(result["payload"]),
                    }
                    for result in results
                ]
            except Exception:
                logger.exception("Qdrant search failed for the active collection")
                messages.error(
                    request,
                    "La recherche a échoué : Qdrant est injoignable ou "
                    "la collection active ne peut pas être interrogée.",
                )
        return self._render(request, search_query=query, search_results=results)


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
                results = qdrant_admin.search(name, query, top_k=5)
                results = [
                    {
                        **result,
                        "payload_preview": _payload_preview(result["payload"]),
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
        for document in Document.objects.iterator():
            try:
                index_document(document)
            except Exception:
                errors += 1
                logger.exception("Qdrant reindexing failed for document %s", document.pk)
            else:
                successes += 1
        if errors:
            messages.error(
                request,
                f"Réindexation terminée : {successes} réussite(s), {errors} erreur(s).",
            )
        else:
            messages.success(
                request,
                f"Réindexation terminée : {successes} réussite(s), 0 erreur.",
            )
        return redirect("DocumentApp:qdrant_collections")
