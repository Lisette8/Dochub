"""Views for the document-passage chat assistant."""

import json

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views import View

from .views import AdminRequiredMixin
from . import rag_search
from rag import llm


ASSISTANT_QUESTION_LIMIT = 500
ASSISTANT_REQUEST_LIMIT = 10
ASSISTANT_REQUEST_WINDOW = 60


def _rate_limit_exceeded(user_id: int) -> bool:
    key = f"dochub-assistant-llm:{user_id}"
    if cache.add(key, 1, timeout=ASSISTANT_REQUEST_WINDOW):
        return False
    try:
        return cache.incr(key) > ASSISTANT_REQUEST_LIMIT
    except ValueError:
        if cache.add(key, 1, timeout=ASSISTANT_REQUEST_WINDOW):
            return False
        return cache.incr(key) > ASSISTANT_REQUEST_LIMIT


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
    if (
        not isinstance(question, str)
        or not question.strip()
        or len(question.strip()) > ASSISTANT_QUESTION_LIMIT
    ):
        return JsonResponse(
            {
                "status": "error",
                "message": (
                    "La question doit contenir de 1 à "
                    f"{ASSISTANT_QUESTION_LIMIT} caractères."
                ),
            },
            status=400,
        )

    if _rate_limit_exceeded(request.user.pk):
        return JsonResponse(
            {
                "status": "error",
                "message": "Limite de 10 questions par minute atteinte.",
            },
            status=429,
        )

    try:
        results = rag_search.search_documents(
            question.strip(),
            include_sources=True,
        )
    except rag_search.QDRANT_ERRORS:
        return JsonResponse(
            {
                "status": "error",
                "message": "La recherche est temporairement indisponible.",
            },
            status=503,
        )

    if results.get("status") == "empty":
        results["generated"] = False
        return JsonResponse(results)

    sources = results.get("sources", [])
    if not sources:
        results["generated"] = False
        results["warning"] = (
            "La génération IA est indisponible; voici les extraits retrouvés."
        )
        return JsonResponse(results)

    try:
        answer, used_sources = llm.generate_answer(question.strip(), sources)
    except llm.LLMUnavailable as error:
        results["generated"] = False
        results["warning"] = (
            str(error)
            if error.status_code == 429
            else "La génération IA est indisponible; voici les extraits retrouvés."
        )
        return JsonResponse(results)

    results["answer"] = llm.keep_valid_citations(answer, used_sources)
    results["sources"] = used_sources
    results["generated"] = True
    return JsonResponse(results)


class AssistantLLMDemoView(AdminRequiredMixin, View):
    """Provide an admin-only LLM connectivity check without querying Qdrant."""

    def post(self, request):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JsonResponse(
                {"status": "error", "message": "La question envoyée est invalide."},
                status=400,
            )
        question = body.get("question") if isinstance(body, dict) else None
        if question is None:
            question = "Résume en une phrase la fonction de l'assistant."
        if (
            not isinstance(question, str)
            or not question.strip()
            or len(question.strip()) > ASSISTANT_QUESTION_LIMIT
        ):
            return JsonResponse(
                {
                    "status": "error",
                    "message": (
                        "La question doit contenir de 1 à "
                        f"{ASSISTANT_QUESTION_LIMIT} caractères."
                    ),
                },
                status=400,
            )
        if _rate_limit_exceeded(request.user.pk):
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Limite de 10 questions par minute atteinte.",
                },
                status=429,
            )
        demo_sources = [
            {
                "number": 1,
                "title": "Source de démonstration",
                "section": "Présentation",
                "page": [],
                "link": "",
                "url": "",
                "text": (
                    "InsightHub aide les utilisateurs à retrouver les informations "
                    "pertinentes dans leurs documents."
                ),
            }
        ]
        try:
            answer, used_sources = llm.generate_answer(
                "Réponds en une phrase courte. " + question.strip(),
                demo_sources,
            )
        except llm.LLMUnavailable:
            return JsonResponse(
                {
                    "status": "error",
                    "message": "Le service de génération IA est indisponible.",
                    "generated": False,
                },
                status=503,
            )
        return JsonResponse(
            {
                "status": "ok",
                "answer": llm.keep_valid_citations(answer, used_sources),
                "sources": used_sources,
                "generated": True,
            }
        )
