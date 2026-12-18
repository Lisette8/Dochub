import json
import os
import re
import uuid
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pypdf import PdfWriter
from qdrant_client import models

from users.testing import make_user

from . import qdrant_admin
from .models import Document
from .rag import index_document
from rag.embedder import CollectionDimensionMismatch, QdrantIndexer


User = get_user_model()


class DocumentPermissionTests(TestCase):
    def setUp(self):
        self.document = Document.objects.create(
            titreDocument="Document test",
            descDocument="Description test",
        )
        self.detail_url = reverse("DocumentApp:detail", args=[self.document.pk])
        self.create_url = reverse("DocumentApp:ajouter")
        self.update_url = reverse("DocumentApp:modifier", args=[self.document.pk])
        self.delete_url = reverse("DocumentApp:supprimer", args=[self.document.pk])
        self.list_url = reverse("DocumentApp:liste")
        self.simple_user = make_user(email=f"doc-user-{uuid.uuid4().hex}@test.invalid")
        self.admin = make_user(
            email=f"doc-admin-{uuid.uuid4().hex}@test.invalid",
            role=User.Role.ADMIN,
        )

    def test_anonymous_is_redirected_to_login(self):
        urls = (self.detail_url, self.create_url, self.update_url)
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(response, f"{reverse('users:login')}?next={url}")

        response = self.client.post(self.delete_url)
        self.assertRedirects(response, f"{reverse('users:login')}?next={self.delete_url}")

    def test_simple_user_is_refused_admin_views(self):
        self.client.force_login(self.simple_user)

        for url in (self.detail_url, self.create_url, self.update_url):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(response, self.list_url)

        response = self.client.post(self.delete_url)
        self.assertRedirects(response, self.list_url)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_admin_can_create_detail_update_and_delete_document(self):
        self.client.force_login(self.admin)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.post(
                    self.create_url,
                    {
                        "titreDocument": "Nouveau document",
                        "type_document": Document.TypeDocument.TEXTE,
                        "thematique": Document.Thematique.TECHNIQUE,
                        "descDocument": "Nouvelle description",
                        "fichier": SimpleUploadedFile("document.txt", b"Texte du document."),
                    },
                )
                created = Document.objects.get(titreDocument="Nouveau document")
                self.assertRedirects(response, reverse("DocumentApp:gestion"))
                self.assertEqual(
                    self.client.get(reverse("DocumentApp:detail", args=[created.pk])).status_code,
                    200,
                )

                response = self.client.post(
                    reverse("DocumentApp:modifier", args=[created.pk]),
                    {
                        "titreDocument": "Document modifié",
                        "type_document": Document.TypeDocument.TEXTE,
                        "thematique": Document.Thematique.TECHNIQUE,
                        "descDocument": "Description modifiée",
                    },
                )
                created.refresh_from_db()
                self.assertEqual(created.titreDocument, "Document modifié")
                self.assertRedirects(response, reverse("DocumentApp:gestion"))

                response = self.client.post(
                    reverse("DocumentApp:supprimer", args=[created.pk]),
                )
                self.assertRedirects(response, reverse("DocumentApp:gestion"))
                self.assertFalse(Document.objects.filter(pk=created.pk).exists())

    def test_simple_user_can_open_document_list(self):
        self.client.force_login(self.simple_user)
        with patch.dict(os.environ, {"USER_SHOW_DOCUMENT_LIST": "false"}):
            response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Assistant documentaire")
        self.assertContains(response, "dochub-assistant__form")
        self.assertNotContains(response, "Document test")
        self.assertNotContains(response, 'name="type"')
        self.assertNotContains(response, "dochub-assistant-disclosure")
        self.assertNotContains(response, "Ouvrir en grand")
        rendered = response.content.decode("utf-8")
        self.assertEqual(rendered.count("assistant.js"), 1)
        self.assertEqual(rendered.count("assistant.css"), 1)
        self.assertEqual(rendered.count("spinner.css"), 1)
        self.assertIn('role="status"', rendered)
        self.assertIn("spinner__sr-only", rendered)

    def test_document_list_is_rendered_when_enabled_by_environment(self):
        self.client.force_login(self.simple_user)
        with patch.dict(os.environ, {"USER_SHOW_DOCUMENT_LIST": "true"}):
            response = self.client.get(self.list_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Document test")
        self.assertContains(response, 'name="type"')


class RagSearchTests(TestCase):
    def _document(self, document_id, title):
        return SimpleNamespace(
            pk=document_id,
            titreDocument=title,
            get_type_document_display=lambda: "PDF",
            get_thematique_display=lambda: "Technique",
        )

    def _match(self, document_id, score, text="Titre\n\nPassage de recherche.", page=1):
        return {
            "score": score,
            "payload": {
                "document_id": document_id,
                "text": text,
                "page": page,
                "source_path": "private/path.pdf",
                "extracted_at": "2026-01-01",
            },
        }

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_groups_and_sorts_passages_and_marks_only_the_best(self, search, in_bulk):
        from . import rag_search

        search.return_value = [
            self._match(1, 0.91, "Doc un\n\nPremier.", 4),
            self._match(2, 0.75, "Doc deux\n\nSecond.", 8),
            self._match(1, 0.68, "Doc un\n\nTroisième.", 5),
            self._match(2, 0.95, "Doc deux\n\nMeilleur.", 7),
        ]
        in_bulk.return_value = {
            1: self._document(1, "Doc un"),
            2: self._document(2, "Doc deux"),
        }

        result = rag_search.search_documents("recherche")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"], "J'ai trouvé 4 passages dans 2 documents.")
        self.assertEqual([document["document_id"] for document in result["documents"]], [2, 1])
        self.assertEqual(
            [passage["score"] for passage in result["documents"][0]["passages"]],
            [0.95, 0.75],
        )
        self.assertTrue(result["documents"][0]["passages"][0]["is_best"])
        self.assertFalse(result["documents"][0]["passages"][1]["is_best"])
        self.assertFalse(result["documents"][1]["passages"][0]["is_best"])
        self.assertEqual(result["documents"][0]["passages"][0]["page"], 7)
        self.assertNotIn("source_path", json.dumps(result))
        self.assertNotIn("extracted_at", json.dumps(result))

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_summary_singular_and_relevance_thresholds(self, search, in_bulk):
        from . import rag_search

        search.return_value = [
            self._match(1, 0.9),
            self._match(2, 0.7),
            self._match(3, 0.4),
        ]
        in_bulk.return_value = {
            1: self._document(1, "Doc un"),
            2: self._document(2, "Doc deux"),
            3: self._document(3, "Doc trois"),
        }
        with patch.dict(
            os.environ,
            {"RAG_SCORE_HIGH": "0.8", "RAG_SCORE_MEDIUM": "0.5"},
        ):
            result = rag_search.search_documents("recherche")

        self.assertEqual(
            [document["relevance"] for document in result["documents"]],
            ["high", "medium", "low"],
        )
        search.return_value = [self._match(1, 0.9)]
        in_bulk.return_value = {1: self._document(1, "Doc un")}
        singular = rag_search.search_documents("recherche")
        self.assertEqual(singular["summary"], "J'ai trouvé 1 passage dans 1 document.")

    def test_clean_passage_removes_title_and_preserves_paragraphs(self):
        from .rag_search import clean_passage_text

        result = clean_passage_text(
            "Guide\n\nPremière   ligne\nsuite\n\nDeuxième paragraphe.",
            "Guide",
            "suite",
        )

        self.assertEqual(result, "Première ligne suite\n\nDeuxième paragraphe.")

    def test_clean_passage_truncates_at_word_boundary_around_query(self):
        from .rag_search import clean_passage_text

        long_text = " ".join(["début"] * 130 + ["recherche"] + ["fin"] * 130)
        result = clean_passage_text(long_text, "Titre absent", "recherche")

        self.assertLessEqual(len(result), 500)
        self.assertIn("recherche", result)
        self.assertTrue(result.startswith("…"))
        self.assertTrue(result.endswith("…"))
        self.assertTrue(result[1].isalpha())
        self.assertTrue(result[-2].isalpha())

    def test_featured_passage_text_can_be_truncated_to_600_characters(self):
        from .rag_search import clean_passage_text

        text = " ".join(["début"] * 180 + ["recherche"] + ["fin"] * 180)
        result = clean_passage_text(text, "Titre absent", "recherche", limit=600)

        self.assertLessEqual(len(result), 600)
        self.assertIn("recherche", result)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search", return_value=[])
    def test_empty_status_contains_expected_message(self, search, in_bulk):
        from .rag_search import EMPTY_MESSAGE, search_documents

        result = search_documents("sans résultat")

        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["message"], EMPTY_MESSAGE)
        self.assertEqual(result["summary"], EMPTY_MESSAGE)
        self.assertEqual(result["documents"], [])
        self.assertIsNone(result["answer"])
        self.assertEqual(result["sections"], [])
        in_bulk.assert_called_once_with([])

    def test_extract_identifiers_recognizes_sprints_and_stories(self):
        from .rag_search import extract_identifiers

        cases = {
            "sprint 1": {"sprints": [1], "stories": []},
            "Sprint1": {"sprints": [1], "stories": []},
            "spring 2": {"sprints": [2], "stories": []},
            "sprint : 3": {"sprints": [3], "stories": []},
            "US-37": {"sprints": [], "stories": [37]},
            "us 05": {"sprints": [], "stories": [5]},
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(extract_identifiers(text), expected)

        stories = extract_identifiers("US-01 à US-13")["stories"]
        self.assertIn(5, stories)
        self.assertNotIn(14, stories)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_identifier_ranking_boosts_requested_sprint_and_preserves_no_sprint(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [
            self._match(1, 0.90, "Doc un\n\nSprint 2."),
            self._match(2, 0.80, "Doc deux\n\nSprint 1."),
            self._match(3, 0.85, "Doc trois\n\nContenu sans sprint."),
        ]
        in_bulk.return_value = {
            1: self._document(1, "Doc un"),
            2: self._document(2, "Doc deux"),
            3: self._document(3, "Doc trois"),
        }

        result = search_documents("Sprint 1")

        self.assertEqual(
            [document["document_id"] for document in result["documents"]],
            [2, 3, 1],
        )
        self.assertEqual(result["documents"][1]["passages"][0]["ranking_score"], 0.85)
        search.assert_called_once()
        self.assertEqual(search.call_args.kwargs["top_k"], 50)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_story_identifier_ranking_boosts_matching_passage(self, search, in_bulk):
        from .rag_search import search_documents

        search.return_value = [
            self._match(1, 0.80, "Doc un\n\nUS-37 est à traiter."),
            self._match(2, 0.90, "Doc deux\n\nAutre story."),
        ]
        in_bulk.return_value = {
            1: self._document(1, "Doc un"),
            2: self._document(2, "Doc deux"),
        }

        result = search_documents("US-37")

        self.assertEqual(
            [document["document_id"] for document in result["documents"]],
            [1, 2],
        )

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_questions_without_identifiers_keep_three_times_top_k_pool(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [self._match(1, 0.80, "Doc un\n\nPassage.")]
        in_bulk.return_value = {1: self._document(1, "Doc un")}
        with patch.dict(os.environ, {"RAG_SEARCH_TOP_K": "12"}):
            search_documents("question sans identifiant")

        self.assertEqual(search.call_args.kwargs["top_k"], 36)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_identifier_question_threshold_uses_original_cosine_score(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [
            self._match(1, 0.29, "Doc un\n\nSprint 1."),
            self._match(2, 0.31, "Doc deux\n\nSprint 2."),
        ]
        in_bulk.return_value = {
            1: self._document(1, "Doc un"),
            2: self._document(2, "Doc deux"),
        }
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            result = search_documents("Sprint 1")

        self.assertEqual(
            [document["document_id"] for document in result["documents"]],
            [2],
        )
        self.assertEqual(result["documents"][0]["passages"][0]["score"], 0.31)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk", return_value={})
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_all_candidates_below_threshold_returns_empty_answer(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [self._match(1, 0.29, "Doc un\n\nSprint 1.")]
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            result = search_documents("Sprint 1")

        self.assertEqual(result["status"], "empty")
        self.assertIsNone(result["answer"])
        self.assertEqual(result["sections"], [])
        in_bulk.assert_called_once_with([])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_search_passages_can_ignore_minimum_score(self, search, in_bulk):
        from .rag_search import search_passages

        search.return_value = [self._match(1, 0.29, "Doc un\n\nSprint 1.")]
        in_bulk.return_value = {1: self._document(1, "Doc un")}
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            passages = search_passages("Sprint 1", ignore_threshold=True)

        self.assertEqual(len(passages), 1)
        self.assertEqual(passages[0]["score"], 0.29)
        self.assertTrue(passages[0]["below_threshold"])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_search_passages_transmits_top_k_and_payload_filters(self, search, in_bulk):
        from .rag_search import search_passages

        search.return_value = []
        in_bulk.return_value = {}
        type_document = Document.TypeDocument.values[0]
        thematique = Document.Thematique.values[0]

        search_passages(
            "Question sans identifiant",
            top_k=3,
            type_document=type_document,
            thematique=thematique,
        )

        self.assertEqual(search.call_args.kwargs["top_k"], 3)
        query_filter = search.call_args.kwargs["query_filter"]
        self.assertEqual(
            [(condition.key, condition.match.value) for condition in query_filter.must],
            [
                ("type_document", type_document),
                ("thematique", thematique),
            ],
        )

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_sprint_sections_preserve_question_order_and_missing_sprint(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [
            self._match(1, 0.80, "Doc un\n\nSprint 2."),
            self._match(2, 0.75, "Doc deux\n\nSprint 2, US-37."),
        ]
        in_bulk.return_value = {
            1: self._document(1, "Doc un"),
            2: self._document(2, "Doc deux"),
        }

        result = search_documents("Compare Sprint 1 et Sprint 2")

        self.assertEqual(
            [section["label"] for section in result["sections"]],
            ["Sprint 1", "Sprint 2"],
        )
        self.assertEqual(result["sections"][0]["passages"], [])
        self.assertEqual(len(result["sections"][1]["passages"]), 2)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_threshold_applies_to_sprint_sections(self, search, in_bulk):
        from .rag_search import search_documents

        search.return_value = [
            self._match(1, 0.29, "Doc un\n\nSprint 1."),
            self._match(2, 0.31, "Doc deux\n\nSprint 2."),
        ]
        in_bulk.return_value = {2: self._document(2, "Doc deux")}
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            result = search_documents("Sprint 1 et Sprint 2")

        self.assertEqual(result["sections"][0]["passages"], [])
        self.assertEqual(len(result["sections"][1]["passages"]), 1)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.search")
    def test_single_sprint_question_has_no_sections(self, search, in_bulk):
        from .rag_search import search_documents

        search.return_value = [self._match(1, 0.80, "Doc un\n\nSprint 1.")]
        in_bulk.return_value = {1: self._document(1, "Doc un")}

        result = search_documents("Sprint 1")

        self.assertEqual(result["sections"], [])


class AssistantChatTests(TestCase):
    def setUp(self):
        self.user = make_user(email=f"assistant-{uuid.uuid4().hex}@test.invalid")
        self.client.force_login(self.user)
        self.ask_url = reverse("DocumentApp:assistant_ask")

    def test_chat_page_renders_question_form_and_live_results_region(self):
        response = self.client.get(reverse("DocumentApp:assistant"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-live="polite"')
        self.assertContains(response, "dochub-assistant__examples-template")
        rendered = response.content.decode("utf-8")
        self.assertEqual(rendered.count("assistant.js"), 1)
        self.assertEqual(rendered.count("assistant.css"), 1)
        self.assertEqual(rendered.count("spinner.css"), 1)
        self.assertIn('role="status"', rendered)

    def test_spinner_supports_reduced_motion_and_scripts_avoid_inner_html(self):
        repository_root = Path(__file__).resolve().parent.parent
        spinner_css = (repository_root / "static" / "css" / "spinner.css").read_text(
            encoding="utf-8"
        )
        self.assertIn("prefers-reduced-motion: reduce", spinner_css)
        for script in (
            "assistant.js",
            "qdrant_search.js",
            "rag_common.js",
        ):
            content = (
                repository_root / "static" / "js" / script
            ).read_text(encoding="utf-8")
            self.assertNotRegex(content, r"\.innerHTML\s*=")

    def test_anonymous_is_redirected_and_authenticated_user_can_open_chat(self):
        self.client.logout()

        chat_url = reverse("DocumentApp:assistant")
        response = self.client.get(chat_url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("users:login"), response.url)

        self.client.force_login(self.user)
        response = self.client.get(chat_url)
        self.assertEqual(response.status_code, 200)

    def test_document_list_works_when_qdrant_is_unavailable_without_querying_it(self):
        with patch(
            "DocumentApp.rag_search.qdrant_admin._client",
            side_effect=RuntimeError("Qdrant indisponible"),
        ) as qdrant_client, patch(
            "DocumentApp.rag_search.search_documents"
        ) as search_documents:
            response = self.client.get(reverse("DocumentApp:liste"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Assistant documentaire")
        self.assertNotContains(response, "Qdrant indisponible")
        qdrant_client.assert_not_called()
        search_documents.assert_not_called()

    def test_admin_document_management_page_does_not_contain_chat_panel(self):
        admin = make_user(
            email=f"assistant-admin-{uuid.uuid4().hex}@test.invalid",
            role=User.Role.ADMIN,
        )
        self.client.force_login(admin)

        response = self.client.get(reverse("DocumentApp:gestion"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "dochub-assistant")
        self.assertNotContains(response, "assistant.js")

    def test_navigation_keeps_original_disabled_entry_without_chat_link(self):
        response = self.client.get(reverse("DocumentApp:liste"))
        html = response.content.decode("utf-8")
        navigation = re.search(
            r'<nav class="nav">(.*?)</nav>', html, flags=re.DOTALL
        )

        self.assertIsNotNone(navigation)
        self.assertIn(
            'class="disabled" title="Assistant IA — à venir"',
            navigation.group(1),
        )
        self.assertNotIn("assistant/", navigation.group(1))

    def test_ask_rejects_get_and_empty_questions(self):
        self.assertEqual(self.client.get(self.ask_url).status_code, 405)
        response = self.client.post(
            self.ask_url,
            data=json.dumps({"question": "  "}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_anonymous_ask_is_redirected_to_login(self):
        self.client.logout()

        response = self.client.post(
            self.ask_url,
            data=json.dumps({"question": "Question de test"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("users:login"), response.url)

    @patch("DocumentApp.assistant_views.rag_search.search_documents")
    def test_ask_returns_grouped_search_json(self, search):
        search.return_value = {
            "status": "ok",
            "summary": "J'ai trouvé 1 passage dans 1 document.",
            "documents": [],
            "answer": None,
            "sections": [],
        }
        response = self.client.post(
            self.ask_url,
            data=json.dumps({"question": "Question non journalisée"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertIn("answer", response.json())
        self.assertIn("sections", response.json())
        search.assert_called_once_with("Question non journalisée")

    @patch("DocumentApp.assistant_views.rag_search.search_documents")
    def test_ask_empty_response_has_null_answer_and_empty_sections(self, search):
        search.return_value = {
            "status": "empty",
            "message": "Aucun contenu pertinent trouvé dans les documents.",
            "summary": "Aucun contenu pertinent trouvé dans les documents.",
            "documents": [],
            "answer": None,
            "sections": [],
        }

        response = self.client.post(
            self.ask_url,
            data=json.dumps({"question": "Question sans résultat"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["answer"])
        self.assertEqual(response.json()["sections"], [])

    @patch(
        "DocumentApp.assistant_views.rag_search.search_documents",
        side_effect=ValueError("Qdrant indisponible"),
    )
    def test_ask_returns_service_unavailable_without_exposing_exception(self, search):
        response = self.client.post(
            self.ask_url,
            data=json.dumps({"question": "Question privée"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 503)
        self.assertNotIn("Question privée", response.content.decode("utf-8"))
        self.assertNotIn("Qdrant indisponible", response.content.decode("utf-8"))

    def test_assistant_javascript_does_not_assign_inner_html(self):
        javascript = (
            Path(__file__).resolve().parents[1] / "static" / "js" / "assistant.js"
        ).read_text(encoding="utf-8")

        self.assertIsNone(re.search(r"\binnerHTML\s*=", javascript))
        self.assertNotIn("Score :", javascript)
        self.assertNotIn("Très pertinent", javascript)
        self.assertNotIn("Meilleur résultat", javascript)


class DocumentRagIntegrationTests(TestCase):
    def test_local_qdrant_url_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "HTTPS endpoint"):
            QdrantIndexer(
                url="http://localhost:6333",
                api_key="test-key",
            )

    def test_upload_view_indexes_document_after_save(self):
        admin = make_user(
            email=f"rag-admin-{uuid.uuid4().hex}@test.invalid",
            role=User.Role.ADMIN,
        )
        self.client.force_login(admin)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                with patch("DocumentApp.signals.index_document") as index_document_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        response = self.client.post(
                            reverse("DocumentApp:gestion_ajouter"),
                            {
                                "titreDocument": "Guide de sécurité",
                                "type_document": Document.TypeDocument.TEXTE,
                                "thematique": Document.Thematique.TECHNIQUE,
                                "descDocument": "Procédure interne.",
                                "fichier": SimpleUploadedFile(
                                    "guide.txt",
                                    b"Document content for semantic indexing.",
                                ),
                            },
                        )

        document = Document.objects.get(titreDocument="Guide de sécurité")
        self.assertRedirects(response, reverse("DocumentApp:gestion"))
        index_document_mock.assert_called_once_with(document)

    def test_index_document_extracts_upload_and_replaces_qdrant_chunks(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                document = Document.objects.create(
                    titreDocument="Guide de sécurité",
                    descDocument="Procédure interne.",
                    type_document=Document.TypeDocument.TEXTE,
                    thematique=Document.Thematique.TECHNIQUE,
                    fichier=SimpleUploadedFile(
                        "guide.txt",
                        b"Document content for semantic indexing and retrieval.",
                    ),
                )
                with patch("DocumentApp.rag.QdrantIndexer") as indexer_class:
                    indexer_class.return_value.replace_document_chunks.return_value = 1
                    indexed = index_document(document)

        self.assertEqual(indexed, 1)
        document_id, chunks = (
            indexer_class.return_value.replace_document_chunks.call_args.args
        )
        self.assertEqual(document_id, document.pk)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["metadata"]["type_document"], "TXT")
        self.assertEqual(chunks[0]["metadata"]["document_id"], document.pk)
        self.assertIn("Document content", chunks[0]["text"])

    def test_index_document_extracts_and_indexes_markdown_upload(self):
        content = (
            b"# Guide\n\nThis markdown content is long enough to make a searchable chunk."
        )
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                document = Document.objects.create(
                    titreDocument="Guide Markdown",
                    fichier=SimpleUploadedFile("guide.markdown", content),
                )
                with patch("DocumentApp.rag.QdrantIndexer") as indexer_class:
                    indexer_class.return_value.replace_document_chunks.return_value = 1
                    indexed = index_document(document)

        self.assertEqual(indexed, 1)
        chunks = (
            indexer_class.return_value.replace_document_chunks.call_args.args[1]
        )
        self.assertEqual(chunks[0]["metadata"]["file_type"], "markdown")
        self.assertIn("searchable chunk", chunks[0]["text"])

    def test_index_document_without_file_deletes_existing_chunks_without_error(self):
        document = Document.objects.create(titreDocument="Sans fichier")

        with patch("DocumentApp.rag.QdrantIndexer") as indexer_class:
            for file_value in ("", None):
                document.fichier = file_value
                with self.assertNoLogs("DocumentApp.rag", level="ERROR"):
                    self.assertEqual(index_document(document), 0)

        self.assertEqual(indexer_class.return_value.delete_document.call_count, 2)
        indexer_class.return_value.delete_document.assert_called_with(document.pk)

    def test_index_document_without_extractable_pdf_text_warns_and_deletes_chunks(self):
        pdf = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.write(pdf)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                document = Document.objects.create(
                    titreDocument="PDF scanné",
                    fichier=SimpleUploadedFile(
                        "scanned.pdf",
                        pdf.getvalue(),
                        content_type="application/pdf",
                    ),
                )
                with patch("DocumentApp.rag.QdrantIndexer") as indexer_class:
                    with self.assertLogs("DocumentApp.rag", level="WARNING") as logs:
                        self.assertEqual(index_document(document), 0)

        self.assertIn(str(document.pk), "\n".join(logs.output))
        indexer_class.return_value.delete_document.assert_called_once_with(document.pk)


class DocumentIndexingSignalTests(TestCase):
    def test_creation_indexes_saved_document_after_commit(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                with patch("DocumentApp.signals.index_document") as index_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        document = Document.objects.create(
                            titreDocument="Document signal",
                            fichier=SimpleUploadedFile(
                                "signal.txt",
                                b"Content long enough to make a useful searchable chunk.",
                            ),
                        )

        index_mock.assert_called_once()
        indexed_document = index_mock.call_args.args[0]
        self.assertEqual(indexed_document.pk, document.pk)
        self.assertIsNot(indexed_document, document)

    def test_file_update_indexes_after_commit(self):
        document = Document.objects.create(titreDocument="Document modifié")
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                with patch("DocumentApp.signals.index_document") as index_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        document.fichier = SimpleUploadedFile(
                            "updated.txt",
                            b"Updated content long enough to index as a chunk.",
                        )
                        document.save(update_fields=["fichier"])

        index_mock.assert_called_once()
        self.assertEqual(index_mock.call_args.args[0].pk, document.pk)

    def test_metadata_update_without_file_is_not_indexed(self):
        document = Document.objects.create(titreDocument="Document initial")
        with patch("DocumentApp.signals.index_document") as index_mock:
            with self.captureOnCommitCallbacks(execute=True):
                document.titreDocument = "Document renommé"
                document.save(update_fields=["titreDocument"])

        index_mock.assert_not_called()

    def test_delete_removes_chunks_after_commit(self):
        document = Document.objects.create(titreDocument="Document à supprimer")
        document_id = document.pk
        with patch("DocumentApp.signals.delete_document_from_index") as delete_mock:
            with self.captureOnCommitCallbacks(execute=True):
                document.delete()

        delete_mock.assert_called_once_with(document_id)

    def test_indexing_failure_does_not_fail_document_save(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                with patch(
                    "DocumentApp.signals.index_document",
                    side_effect=RuntimeError("indexation indisponible"),
                ):
                    with self.assertLogs("DocumentApp.signals", level="ERROR"):
                        with self.captureOnCommitCallbacks(execute=True):
                            document = Document.objects.create(
                                titreDocument="Sauvegarde conservée",
                                fichier=SimpleUploadedFile(
                                    "failure.txt",
                                    b"Content long enough to trigger indexing.",
                                ),
                            )

        self.assertTrue(Document.objects.filter(pk=document.pk).exists())


class QdrantCollectionEnsureTests(TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.client.collection_exists.return_value = False
        self.client.get_embedding_size.return_value = 384

    def _indexer(self):
        with patch("rag.embedder.create_qdrant_client", return_value=self.client), patch(
            "rag.embedder.get_embedding_model"
        ):
            return QdrantIndexer()

    def test_collection_is_created_with_configured_model_dimension_and_cosine(self):
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_called_once()
        kwargs = self.client.create_collection.call_args.kwargs
        self.assertEqual(kwargs["collection_name"], "dochub_documents")
        self.assertEqual(kwargs["vectors_config"].size, 384)
        self.assertEqual(kwargs["vectors_config"].distance, models.Distance.COSINE)
        index_schemas = {
            call.kwargs["field_name"]: call.kwargs["field_schema"]
            for call in self.client.create_payload_index.call_args_list
        }
        self.assertEqual(
            index_schemas,
            {
                "document_id": models.PayloadSchemaType.INTEGER,
                "chunk_index": models.PayloadSchemaType.INTEGER,
                "type_document": models.PayloadSchemaType.KEYWORD,
                "thematique": models.PayloadSchemaType.KEYWORD,
            },
        )

    def test_first_chunk_upsert_automatically_creates_collection(self):
        indexer = self._indexer()
        with patch.object(indexer, "embed_texts", return_value=[[0.1] * 384]):
            indexed = indexer.upsert_chunks(
                [
                    {
                        "id": "point-1",
                        "text": "Contenu indexable.",
                        "metadata": {"document_id": 1},
                    }
                ]
            )

        self.assertEqual(indexed, 1)
        self.client.create_collection.assert_called_once()
        self.client.upsert.assert_called_once()

    def test_existing_collection_is_not_recreated(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={},
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(
                        size=384,
                        distance=models.Distance.COSINE,
                    )
                )
            )
        )
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_not_called()
        self.client.get_collection.assert_called_once_with(
            collection_name="dochub_documents"
        )
        self.assertEqual(self.client.create_payload_index.call_count, 4)

    def test_existing_payload_indexes_are_not_recreated(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={
                "document_id": SimpleNamespace(data_type="integer"),
                "chunk_index": SimpleNamespace(data_type="integer"),
                "type_document": SimpleNamespace(data_type="keyword"),
                "thematique": SimpleNamespace(data_type="keyword"),
            },
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(
                        size=384,
                        distance=models.Distance.COSINE,
                    )
                )
            ),
        )
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_not_called()
        self.client.create_payload_index.assert_not_called()

    def test_payload_index_failure_is_logged_without_blocking_upsert(self):
        self.client.create_payload_index.side_effect = RuntimeError("index unavailable")
        self.client.get_collection.return_value = SimpleNamespace(payload_schema={})
        indexer = self._indexer()
        with patch.object(indexer, "embed_texts", return_value=[[0.1] * 384]):
            with self.assertLogs("rag.embedder", level="ERROR") as logs:
                indexed = indexer.upsert_chunks(
                    [
                        {
                            "id": "point-1",
                            "text": "Contenu indexable.",
                            "metadata": {
                                "document_id": 1,
                                "chunk_index": 0,
                            },
                        }
                    ]
                )

        self.assertEqual(indexed, 1)
        self.client.upsert.assert_called_once()
        self.assertIn("field document_id", "\n".join(logs.output))

    def test_collection_already_exists_race_is_ignored(self):
        from qdrant_client.http.exceptions import UnexpectedResponse

        self.client.create_collection.side_effect = UnexpectedResponse(
            409,
            "Conflict",
            b"Collection already exists",
            {},
        )
        self.client.get_collection.return_value = SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(
                        size=384,
                        distance=models.Distance.COSINE,
                    )
                )
            )
        )
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_called_once()
        self.client.get_collection.assert_called_once_with(
            collection_name="dochub_documents"
        )

    def test_existing_dimension_mismatch_is_logged_and_not_modified(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(
                        size=128,
                        distance=models.Distance.COSINE,
                    )
                )
            )
        )
        indexer = self._indexer()

        with self.assertLogs("rag.embedder", level="ERROR") as logs:
            with self.assertRaises(CollectionDimensionMismatch):
                indexer.ensure_collection()

        self.assertIn("dimension 128", "\n".join(logs.output))
        self.assertIn("dimension 384", "\n".join(logs.output))
        self.client.create_collection.assert_not_called()

    def test_document_deletion_only_removes_chunks_without_creating_a_collection(self):
        indexer = self._indexer()

        indexer.delete_document(27)

        self.client.collection_exists.assert_called_once_with(
            collection_name="dochub_documents"
        )
        self.client.create_collection.assert_not_called()
        self.client.delete.assert_not_called()

    def test_document_deletion_filters_only_the_target_document_chunks(self):
        self.client.collection_exists.return_value = True
        indexer = self._indexer()

        indexer.delete_document(27)

        selector = self.client.delete.call_args.kwargs["points_selector"]
        self.assertEqual(selector.filter.must[0].key, "document_id")
        self.assertEqual(
            selector.filter.must[0].match.value,
            27,
        )


class QdrantAdminViewTests(TestCase):
    def setUp(self):
        self.admin = make_user(
            email=f"qdrant-admin-{uuid.uuid4().hex}@test.invalid",
            role=User.Role.ADMIN,
        )
        self.simple_user = make_user(
            email=f"qdrant-user-{uuid.uuid4().hex}@test.invalid",
        )
        self.collections_url = reverse("DocumentApp:qdrant_collections")
        self.detail_url = reverse(
            "DocumentApp:qdrant_detail",
            args=["dochub_documents"],
        )
        self.action_url = reverse(
            "DocumentApp:qdrant_action",
            args=["dochub_documents"],
        )
        self.search_url = reverse("DocumentApp:qdrant_search")
        self.collection = {
            "name": "dochub_documents",
            "points_count": 1,
            "dimension": 384,
            "distance": "Cosine",
            "status": "green",
            "vector_names": [],
        }

    def _mock_collection_control(self):
        return (
            patch(
                "DocumentApp.views_qdrant.qdrant_admin.ensure_active_collection",
                return_value={**self.collection, "expected_dimension": 384},
            ),
            patch(
                "DocumentApp.views_qdrant.qdrant_admin.list_collections",
                return_value=[self.collection],
            ),
            patch(
                "DocumentApp.views_qdrant.qdrant_admin.indexed_document_ids",
                return_value=set(),
            ),
        )

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.collections_url)
        self.assertRedirects(
            response,
            f"{reverse('users:login')}?next={self.collections_url}",
        )

    def test_simple_user_is_refused(self):
        self.client.force_login(self.simple_user)
        response = self.client.get(self.collections_url)
        self.assertRedirects(response, reverse("DocumentApp:liste"))

    def test_admin_can_open_collections_page(self):
        self.client.force_login(self.admin)
        ensure, collections, indexed = self._mock_collection_control()
        with ensure as ensure_mock, collections, indexed:
            response = self.client.get(self.collections_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Contrôle Qdrant")
        self.assertContains(response, "présente")
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        rendered = response.content.decode("utf-8")
        self.assertEqual(rendered.count("spinner.css"), 1)
        self.assertIn('role="status"', rendered)
        self.assertIn("qdrant-search-form", rendered)
        self.assertNotIn("<pre>", rendered)
        self.assertIsNotNone(
            re.search(
                r'<form method="post" action="[^"]+" class="qdrant-reindex-form">.*?'
                r'name="csrfmiddlewaretoken"',
                rendered,
                re.DOTALL,
            )
        )
        ensure_mock.assert_called_once()

    def _search_result(self, **overrides):
        result = {
            "document_id": 22,
            "title": "Document fictif",
            "url": "/documents/22/telecharger/",
            "page": 4,
            "chunk_index": 3,
            "total_chunks": 45,
            "type_document": "PDF",
            "thematique": "Technique",
            "text": "Un passage de test sur le Sprint 1.",
            "score": 0.28,
            "ranking_score": 0.43,
            "below_threshold": True,
            "source_path": "private/source.pdf",
            "extracted_at": "2026-01-01",
        }
        result.update(overrides)
        return result

    def _post_search(self, payload):
        return self.client.post(
            self.search_url,
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_search_route_checks_access_method_and_returns_passages(self):
        response = self._post_search({"question": "Sprint 1", "top_k": 3})
        self.assertRedirects(
            response,
            f"{reverse('users:login')}?next={self.search_url}",
        )

        self.client.force_login(self.simple_user)
        response = self._post_search({"question": "Sprint 1", "top_k": 3})
        self.assertRedirects(response, reverse("DocumentApp:liste"))

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.search_url).status_code, 405)
        with patch(
            "DocumentApp.views_qdrant.rag_search.search_passages",
            return_value=[self._search_result()],
        ):
            response = self._post_search(
                {
                    "question": "Quelles stories dans le Sprint 1 ?",
                    "top_k": 3,
                    "ignore_threshold": True,
                }
            )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["detected_identifiers"], ["Sprint 1"])
        self.assertIsInstance(data["elapsed_ms"], int)
        self.assertTrue(data["results"][0]["below_threshold"])
        self.assertNotIn("source_path", json.dumps(data))
        self.assertNotIn("extracted_at", json.dumps(data))
        self.assertNotIn("api_key", json.dumps(data).lower())
        self.assertNotIn("https://", json.dumps(data).lower())

    def test_search_route_validates_question_top_k_and_model_choices(self):
        self.client.force_login(self.admin)
        invalid_payloads = [
            {"question": "", "top_k": 3},
            {"question": "x" * 501, "top_k": 3},
            {"question": "test", "top_k": 4},
            {"question": "test", "top_k": 3, "type_document": "invalid"},
            {"question": "test", "top_k": 3, "thematique": "invalid"},
            {"question": "test", "top_k": 3, "ignore_threshold": "true"},
        ]
        with patch("DocumentApp.views_qdrant.rag_search.search_passages") as search:
            for payload in invalid_payloads:
                with self.subTest(payload=payload):
                    response = self._post_search(payload)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("message", response.json())
            search.assert_not_called()

    def test_search_route_forwards_filters_and_returns_empty_state(self):
        self.client.force_login(self.admin)
        type_document = Document.TypeDocument.values[0]
        thematique = Document.Thematique.values[0]
        with patch(
            "DocumentApp.views_qdrant.rag_search.search_passages",
            return_value=[],
        ) as search:
            response = self._post_search(
                {
                    "question": "Question",
                    "top_k": 5,
                    "type_document": type_document,
                    "thematique": thematique,
                    "ignore_threshold": False,
                }
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "empty")
        self.assertEqual(response.json()["results"], [])
        search.assert_called_once_with(
            "Question",
            ignore_threshold=False,
            top_k=5,
            type_document=type_document,
            thematique=thematique,
        )

    def test_collection_search_form_renders_readable_fallback_results(self):
        self.client.force_login(self.admin)
        passage = self._search_result(text="Passage " * 120)
        ensure, collections, indexed = self._mock_collection_control()
        with ensure, collections, indexed, patch(
            "DocumentApp.views_qdrant.rag_search.search_passages",
            return_value=[passage],
        ):
            response = self.client.post(
                self.collections_url,
                {
                    "query": "Question",
                    "top_k": "3",
                    "type_document": "",
                    "thematique": "",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Document fictif")
        self.assertContains(response, "Score cosinus")
        self.assertContains(response, "Classement")
        self.assertContains(response, "chunk 3/45")
        self.assertContains(response, "Voir plus")
        self.assertNotContains(response, "<pre>")
        self.assertNotContains(response, "private/source.pdf")

    def test_search_route_returns_service_unavailable_for_qdrant_errors(self):
        from httpx import TransportError

        self.client.force_login(self.admin)
        with patch(
            "DocumentApp.views_qdrant.rag_search.search_passages",
            side_effect=TransportError("offline"),
        ):
            response = self._post_search({"question": "Question", "top_k": 3})

        self.assertEqual(response.status_code, 503)
        self.assertIn("indisponible", response.json()["message"])

    def test_search_route_requires_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        payload = {"question": "Question", "top_k": 3}
        response = csrf_client.post(
            self.search_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

        ensure, collections, indexed = self._mock_collection_control()
        with ensure, collections, indexed:
            page = csrf_client.get(self.collections_url)
        self.assertEqual(page.status_code, 200)
        csrf_token = csrf_client.cookies["csrftoken"].value
        with patch(
            "DocumentApp.views_qdrant.rag_search.search_passages",
            return_value=[],
        ):
            response = csrf_client.post(
                self.search_url,
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=csrf_token,
            )
        self.assertEqual(response.status_code, 200)

    def test_collection_detail_renders_csrf_forms(self):
        self.client.force_login(self.admin)
        collection = {
            "name": "dochub_documents",
            "points_count": 1,
            "dimension": {"texte": 384},
            "distance": {"texte": "Cosine"},
            "dimension_display": "texte: 384",
            "distance_display": "texte: Cosine",
            "status": "green",
            "vector_names": ["texte"],
        }
        with patch(
            "DocumentApp.views_qdrant.qdrant_admin.collection_details",
            return_value=collection,
        ), patch(
            "DocumentApp.views_qdrant.qdrant_admin.sample_points",
            return_value={"points": [], "offset": 0, "next_offset": None},
        ):
            response = self.client.get(self.detail_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "texte: 384")
        page = response.content.decode()
        search_form = page.split(f'action="{self.detail_url}"', 1)[1].split("</form>", 1)[0]
        self.assertIn('name="csrfmiddlewaretoken"', search_form)

    def test_qdrant_unavailable_shows_message_instead_of_server_error(self):
        self.client.force_login(self.admin)
        with self.assertLogs("DocumentApp.views_qdrant", level="ERROR"):
            with patch(
                "DocumentApp.views_qdrant.qdrant_admin.ensure_active_collection",
                side_effect=RuntimeError("Qdrant indisponible"),
            ):
                response = self.client.get(self.collections_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Impossible de joindre Qdrant")

    def test_control_page_creates_missing_active_collection(self):
        self.client.force_login(self.admin)
        ensure, collections, indexed = self._mock_collection_control()
        with ensure as ensure_mock, collections, indexed:
            response = self.client.get(self.collections_url)

        self.assertEqual(response.status_code, 200)
        ensure_mock.assert_called_once()
        self.assertContains(response, "Collection active :")
        self.assertContains(response, "dochub_documents")
        self.assertContains(response, "présente")

    def test_documents_without_file_are_separate_from_unindexed_documents(self):
        self.client.force_login(self.admin)
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                with patch(
                    "DocumentApp.views_qdrant.qdrant_admin.ensure_active_collection",
                    return_value={**self.collection, "expected_dimension": 384},
                ), patch(
                    "DocumentApp.views_qdrant.qdrant_admin.list_collections",
                    return_value=[self.collection],
                ), patch(
                    "DocumentApp.views_qdrant.qdrant_admin.indexed_document_ids",
                    return_value=set(),
                ):
                    missing_file = Document.objects.create(
                        titreDocument="Document sans fichier"
                    )
                    with patch("DocumentApp.signals.index_document"):
                        unindexed = Document.objects.create(
                            titreDocument="Document non indexé",
                            fichier=SimpleUploadedFile(
                                "unindexed.txt",
                                b"Content long enough to make this a document.",
                            ),
                        )
                    response = self.client.get(self.collections_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["documents_without_file"][0]["id"], missing_file.pk)
        self.assertEqual(
            response.context["unindexed_documents"][0]["id"],
            unindexed.pk,
        )
        self.assertContains(response, "Document sans fichier")
        self.assertContains(response, "Document non indexé")

    def test_dimension_mismatch_is_shown_as_a_warning(self):
        self.client.force_login(self.admin)
        ensure, collections, indexed = self._mock_collection_control()
        with ensure as ensure_mock, collections, indexed:
            ensure_mock.side_effect = CollectionDimensionMismatch(
                "La collection active utilise une dimension incompatible."
            )
            response = self.client.get(self.collections_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "dimension incompatible")

    def test_invalid_collection_name_in_url_is_not_found(self):
        self.client.force_login(self.admin)
        response = self.client.get("/documents/qdrant/invalid.name/")
        self.assertEqual(response.status_code, 404)

    def test_control_page_has_no_collection_creation_form(self):
        self.client.force_login(self.admin)
        ensure, collections, indexed = self._mock_collection_control()
        with ensure, collections, indexed:
            response = self.client.get(self.collections_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Créer une collection")
        self.assertNotContains(response, "Vider")
        self.assertNotContains(response, "Supprimer")

    def test_reindex_route_refuses_get(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.action_url).status_code, 405)

    def test_reindex_error_message_shows_first_truncated_error_without_secrets(self):
        from django.contrib.messages import get_messages

        self.client.force_login(self.admin)
        document = Document.objects.create(titreDocument="Document à réindexer")
        api_key = "private-api-key"
        qdrant_url = "https://private.example/qdrant/collection"
        error_text = (
            f"Bad Request api_key={api_key} endpoint={qdrant_url} "
            + "details " * 80
        )
        with patch.dict(
            os.environ,
            {"QDRANT_API_KEY": api_key, "QDRANT_URL": qdrant_url},
        ), patch(
            "DocumentApp.views_qdrant.qdrant_admin.ensure_active_collection",
            return_value={"expected_dimension": 384},
        ), patch(
            "DocumentApp.views_qdrant.index_document",
            side_effect=RuntimeError(error_text),
        ):
            response = self.client.post(self.action_url, {"action": "reindex"})

        self.assertEqual(response.status_code, 302)
        result_message = str(list(get_messages(response.wsgi_request))[0])
        first_error = result_message.split("Première erreur : ", 1)[1]
        self.assertLessEqual(len("Première erreur : " + first_error), 200)
        self.assertIn(f"document {document.pk}", first_error)
        self.assertIn("RuntimeError", first_error)
        self.assertIn("Bad Request", first_error)
        self.assertNotIn(api_key, result_message)
        self.assertNotIn(qdrant_url, result_message)
        self.assertNotIn("https://private.example", result_message)

    def test_control_page_automatically_creates_absent_collection(self):
        self.client.force_login(self.admin)
        collection_state = {"exists": False, "vectors": None}
        client = MagicMock()
        client.get_embedding_size.return_value = 384
        client.collection_exists.side_effect = lambda **kwargs: collection_state["exists"]

        def create_collection(**kwargs):
            collection_state["exists"] = True
            collection_state["vectors"] = kwargs["vectors_config"]
            return True

        def get_collection(**kwargs):
            return SimpleNamespace(
                points_count=0,
                status="green",
                config=SimpleNamespace(
                    params=SimpleNamespace(
                        vectors=collection_state["vectors"],
                        sparse_vectors=None,
                    )
                ),
            )

        client.create_collection.side_effect = create_collection
        client.get_collection.side_effect = get_collection
        client.get_collections.return_value = SimpleNamespace(
            collections=[SimpleNamespace(name="dochub_documents")]
        )
        client.scroll.return_value = ([], None)

        with patch.dict(
            "os.environ",
            {
                "QDRANT_COLLECTION": "dochub_documents",
                "RAG_EMBEDDING_MODEL": "test-model",
            },
        ), patch("DocumentApp.qdrant_admin._client", return_value=client):
            response = self.client.get(self.collections_url)

        self.assertEqual(response.status_code, 200)
        client.create_collection.assert_called_once()
        vectors_config = client.create_collection.call_args.kwargs["vectors_config"]
        self.assertEqual(vectors_config.size, 384)
        self.assertEqual(vectors_config.distance, models.Distance.COSINE)
        self.assertContains(response, "Collection active :")
        self.assertContains(response, "dochub_documents")
        self.assertContains(response, "présente")


class QdrantAdminServiceTests(TestCase):
    def test_search_selects_named_vector_by_embedding_dimension(self):
        vector_configs = {
            "image": models.VectorParams(size=4, distance=models.Distance.COSINE),
            "texte": models.VectorParams(size=3, distance=models.Distance.COSINE),
        }
        collection = SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(vectors=vector_configs)
            )
        )
        point = SimpleNamespace(id="point-1", score=0.9, payload={"text": "contenu"})
        query_calls = []

        def query_points(**kwargs):
            query_calls.append(kwargs)
            return SimpleNamespace(points=[point])

        client = SimpleNamespace(
            get_collection=lambda **kwargs: collection,
            query_points=query_points,
        )
        embedding_model = SimpleNamespace(embed=lambda texts: [[0.1, 0.2, 0.3]])

        with patch("DocumentApp.qdrant_admin._client", return_value=client), patch(
            "DocumentApp.qdrant_admin.get_embedding_model",
            return_value=embedding_model,
        ) as model_factory:
            query_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="type_document",
                        match=models.MatchValue(value="PDF"),
                    )
                ]
            )
            first = qdrant_admin.search(
                "collection-1",
                "question",
                2,
                query_filter=query_filter,
            )
            second = qdrant_admin.search("collection-1", "question", 2)

        self.assertEqual(first[0]["payload"], {"text": "contenu"})
        self.assertEqual(second[0]["score"], 0.9)
        self.assertEqual(model_factory.call_count, 2)
        self.assertEqual(query_calls[0]["using"], "texte")
        self.assertIs(query_calls[0]["query_filter"], query_filter)
        self.assertIsNone(query_calls[1]["query_filter"])

    def test_sample_points_scrolls_without_vectors(self):
        point_a = SimpleNamespace(id=1, payload={"a": 1})
        point_b = SimpleNamespace(id=2, payload={"b": 2})
        calls = []

        def scroll(**kwargs):
            calls.append(kwargs)
            return [point_a, point_b], None

        client = SimpleNamespace(scroll=scroll)
        with patch("DocumentApp.qdrant_admin._client", return_value=client):
            page = qdrant_admin.sample_points("collection-1", limit=1, offset=0)

        self.assertEqual(page["points"], [{"id": 1, "payload": {"a": 1}}])
        self.assertEqual(page["next_offset"], 1)
        self.assertFalse(calls[0]["with_vectors"])

    def test_indexed_document_ids_scrolls_with_only_document_id_payload(self):
        calls = []
        batches = [
            ([SimpleNamespace(payload={"document_id": 4})], "next"),
            (
                [
                    SimpleNamespace(payload={"document_id": 4}),
                    SimpleNamespace(payload={"document_id": 9}),
                ],
                None,
            ),
        ]

        def scroll(**kwargs):
            calls.append(kwargs)
            return batches.pop(0)

        with patch(
            "DocumentApp.qdrant_admin._client",
            return_value=SimpleNamespace(scroll=scroll),
        ):
            document_ids = qdrant_admin.indexed_document_ids("dochub_documents")

        self.assertEqual(document_ids, {4, 9})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["with_payload"], ["document_id"])
        self.assertFalse(calls[0]["with_vectors"])

    def test_search_creates_missing_active_collection(self):
        collection = SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors={"texte": models.VectorParams(
                        size=3,
                        distance=models.Distance.COSINE,
                    )}
                )
            )
        )
        client = MagicMock()
        client.collection_exists.return_value = False
        client.get_embedding_size.return_value = 3
        client.get_collection.return_value = collection
        client.query_points.return_value = SimpleNamespace(points=[])
        embedding_model = SimpleNamespace(embed=lambda texts: [[0.1, 0.2, 0.3]])

        with patch.dict(
            "os.environ",
            {
                "QDRANT_COLLECTION": "collection-1",
                "RAG_EMBEDDING_MODEL": "test-model",
            },
        ), patch("DocumentApp.qdrant_admin._client", return_value=client), patch(
            "DocumentApp.qdrant_admin.get_embedding_model",
            return_value=embedding_model,
        ):
            qdrant_admin.search("collection-1", "question", 2)

        client.create_collection.assert_called_once()
        self.assertEqual(
            client.create_collection.call_args.kwargs["vectors_config"].distance,
            models.Distance.COSINE,
        )

    def test_embedding_model_instance_is_cached(self):
        from rag import embedder

        embedder._cached_embedding_model.cache_clear()
        try:
            with patch("rag.embedder.TextEmbedding") as model_factory:
                first = embedder.get_embedding_model("test-model")
                second = embedder.get_embedding_model("test-model")
            self.assertIs(first, second)
            model_factory.assert_called_once_with(model_name="test-model")
        finally:
            embedder._cached_embedding_model.cache_clear()
