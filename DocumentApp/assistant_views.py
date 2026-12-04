"""Views for the document-passage chat assistant."""

import json

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render

from . import rag_search


@login_required
def assistant(request):
    return render(request, "DocumentApp/assistant.html")


@login_required
def assistant_ask(request):
    if request.method != "POST":
        return JsonResponse(
            {"status": "error", "message": "Méthode non autorisée."},
            status=405,
        )
    try:
        body = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse(
            {"status": "error", "message": "La question envoyée est invalide."},
            status=400,
        )
    question = body.get("question") if isinstance(body, dict) else None
    if not isinstance(question, str) or not question.strip():
        return JsonResponse(
            {"status": "error", "message": "Veuillez saisir une question."},
            status=400,
        )

    try:
        results = rag_search.search_documents(question.strip())
    except rag_search.QDRANT_ERRORS:
        return JsonResponse(
            {
                "status": "error",
                "message": "La recherche est temporairement indisponible.",
            },
            status=503,
        )
    return JsonResponse(results)
