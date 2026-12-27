"""Views for the document-passage chat assistant."""

import json

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views import View
from django.views.decorators.http import require_POST

from .views import (
    ASSISTANT_CONVERSATION_KEY,
    AdminRequiredMixin,
    contexte_assistant,
)
from . import rag_search
from rag import llm


ASSISTANT_QUESTION_LIMIT = 500
ASSISTANT_REQUEST_LIMIT = 10
ASSISTANT_REQUEST_WINDOW = 60
ASSISTANT_CONVERSATION_LIMIT = 20
ASSISTANT_HISTORY_LIMIT = 3
ASSISTANT_HISTORY_ANSWER_LENGTH = 600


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


def _conversation_history(value) -> list[dict[str, str]] | None:
    """Return the last exchanges sent by the page, or None when they are invalid."""
    if not isinstance(value, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("question"), str)
        and isinstance(item.get("answer"), str)
        for item in value
    ):
        return None
    return [
        {
            "question": item["question"][:ASSISTANT_QUESTION_LIMIT],
            "answer": item["answer"][:ASSISTANT_HISTORY_ANSWER_LENGTH],
        }
        for item in value[-ASSISTANT_HISTORY_LIMIT:]
    ]


@login_required
def assistant(request):
    return render(request, "DocumentApp/assistant.html", contexte_assistant(request))


@login_required
@require_POST
def assistant_reset(request):
    """Erase the conversation kept in the session."""
    request.session.pop(ASSISTANT_CONVERSATION_KEY, None)
    return JsonResponse({"status": "ok"})


def _remember_and_respond(request, question: str, results: dict) -> JsonResponse:
    """Keep the exchange in the session, which logging out erases."""
    kept = {
        **results,
        # The page only shows where a source comes from, not its long text.
        "sources": [
            {key: value for key, value in source.items() if key != "text"}
            for source in results.get("sources", [])
        ],
    }
    if results.get("generated"):
        kept["documents"] = []
    request.session[ASSISTANT_CONVERSATION_KEY] = [
        *request.session.get(ASSISTANT_CONVERSATION_KEY, []),
        {"question": question, "result": kept},
    ][-ASSISTANT_CONVERSATION_LIMIT:]
    return JsonResponse(results)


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
    history = _conversation_history(body.get("history", []))
    if history is None:
        return JsonResponse(
            {"status": "error", "message": "La conversation envoyée est invalide."},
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

    question = typed_question = question.strip()
    if history:
        try:
            question = llm.rewrite_question(question, history)
        except llm.LLMUnavailable:
            pass  # The question is then searched as it was typed.

    try:
        results = rag_search.search_documents(
            question,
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

    results["question"] = question
    if results.get("status") == "empty":
        results["generated"] = False
        return _remember_and_respond(request, typed_question, results)

    sources = results.get("sources", [])
    if not sources:
        results["generated"] = False
        results["warning"] = (
            "La génération IA est indisponible; voici les extraits retrouvés."
        )
        return _remember_and_respond(request, typed_question, results)

    try:
        answer, used_sources = llm.generate_answer(question, sources)
    except llm.LLMUnavailable as error:
        results["generated"] = False
        results["warning"] = (
            str(error)
            if error.status_code == 429
            else "La génération IA est indisponible; voici les extraits retrouvés."
        )
        return _remember_and_respond(request, typed_question, results)

    results["answer"] = llm.keep_valid_citations(answer, used_sources)
    results["sources"] = used_sources
    results["generated"] = True
    return _remember_and_respond(request, typed_question, results)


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
