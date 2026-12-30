import json
import os
import re
import uuid
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest import addModuleCleanup
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pypdf import PdfWriter
from qdrant_client import models
from reportlab.pdfgen import canvas

from users.testing import make_user

from . import qdrant_admin
from .models import Document
from .rag import index_document
from rag.embedder import (
    CollectionDimensionMismatch,
    CollectionSchemaMismatch,
    DEFAULT_COLLECTION_NAME,
    DEFAULT_EMBEDDING_MODEL,
    QdrantIndexer,
    get_chunk_settings,
)


User = get_user_model()


def setUpModule():
    """No test may reach the language model: tests that need it patch the call."""
    guard = patch(
        "rag.llm.httpx.post", side_effect=AssertionError("Appel réel au LLM")
    )
    guard.start()
    addModuleCleanup(guard.stop)
    # Background work would use another database connection than the tests.
    background = patch(
        "DocumentApp.signals.background.submit", side_effect=lambda task: task()
    )
    background.start()
    addModuleCleanup(background.stop)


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
        self.assertIn("assistant.js?v=8", rendered)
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

    def test_document_list_is_visible_by_default_and_can_be_filtered(self):
        Document.objects.create(
            titreDocument="Charte du personnel",
            type_document=Document.TypeDocument.TEXTE,
            thematique=Document.Thematique.RH,
        )
        self.client.force_login(self.simple_user)
        with patch.dict(os.environ):
            os.environ.pop("USER_SHOW_DOCUMENT_LIST", None)
            everything = self.client.get(self.list_url)
            filtered = [
                self.client.get(self.list_url, query)
                for query in ({"q": "charte"}, {"type": "TXT"}, {"thematique": "RH"})
            ]

        self.assertContains(everything, "Document test")
        self.assertContains(everything, "Charte du personnel")
        for response in filtered:
            self.assertContains(response, "Charte du personnel")
            self.assertNotContains(response, "Document test")


class DocumentPreviewTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.user = make_user(email=f"preview-{uuid.uuid4().hex}@test.invalid")
        self.client.force_login(self.user)

    def _document(self, name, content):
        return Document.objects.create(
            titreDocument="Guide", fichier=SimpleUploadedFile(name, content)
        )

    def _url(self, document, name="apercu"):
        return reverse(f"DocumentApp:{name}", args=[document.pk])

    def test_pdf_is_displayed_inside_the_page_without_being_downloaded(self):
        document = self._document("guide.pdf", b"%PDF-1.4 contenu")
        page = self.client.get(self._url(document))
        file_url = self._url(document, "apercu_pdf")

        self.assertContains(page, f'src="{file_url}"')
        self.assertContains(page, self._url(document, "telecharger"))
        response = self.client.get(file_url)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("inline"))
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 contenu")

    def test_text_and_markdown_are_displayed_as_escaped_text(self):
        for name in ("notes.txt", "notes.md"):
            with self.subTest(name=name):
                document = self._document(
                    name, "\ufeffRésumé <script>alert(1)</script>".encode("utf-8")
                )
                response = self.client.get(self._url(document))

                self.assertContains(response, "Résumé &lt;script&gt;alert(1)")
                self.assertNotContains(response, "<script>alert(1)")
                self.assertEqual(
                    self.client.get(self._url(document, "apercu_pdf")).status_code, 404
                )

    def test_long_or_badly_encoded_text_is_still_displayed(self):
        document = self._document("long.txt", b"\xe9t\xe9 " + b"a" * 300_000 + b"FIN")

        response = self.client.get(self._url(document))

        self.assertContains(response, "Aperçu limité au début du document")
        self.assertNotContains(response, "FIN")

    def test_missing_file_returns_not_found(self):
        without_file = Document.objects.create(titreDocument="Sans fichier")
        lost = self._document("perdu.pdf", b"%PDF-1.4")
        lost.fichier.storage.delete(lost.fichier.name)

        for document in (without_file, lost):
            for name in ("apercu", "apercu_pdf"):
                with self.subTest(document=document.titreDocument, name=name):
                    response = self.client.get(self._url(document, name))
                    self.assertEqual(response.status_code, 404)

    def test_preview_requires_login(self):
        document = self._document("guide.pdf", b"%PDF-1.4")
        self.client.logout()

        for name in ("apercu", "apercu_pdf"):
            response = self.client.get(self._url(document, name))
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse("users:login"), response.url)

    def test_lists_and_admin_page_link_to_the_preview(self):
        document = self._document("guide.pdf", b"%PDF-1.4")
        with patch.dict(os.environ, {"USER_SHOW_DOCUMENT_LIST": "true"}):
            self.assertContains(
                self.client.get(reverse("DocumentApp:liste")), self._url(document)
            )
        self.client.force_login(
            make_user(
                email=f"preview-admin-{uuid.uuid4().hex}@test.invalid",
                role=User.Role.ADMIN,
            )
        )
        for url in (
            reverse("DocumentApp:gestion"),
            self._url(document, "gestion_detail"),
        ):
            self.assertContains(self.client.get(url), self._url(document))


class DocumentVersionTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.author, self.admin = (
            make_user(
                email=f"version-{name}-{uuid.uuid4().hex}@test.invalid",
                role=User.Role.ADMIN,
            )
            for name in ("author", "admin")
        )
        self.document = Document.objects.create(
            titreDocument="Guide",
            auteur=self.author,
            fichier=SimpleUploadedFile("guide.txt", b"Contenu initial"),
        )
        self.client.force_login(self.admin)

    def _update(self, content=None, title="Guide"):
        data = {
            "titreDocument": title,
            "type_document": Document.TypeDocument.TEXTE,
            "thematique": Document.Thematique.TECHNIQUE,
        }
        if content is not None:
            # The same file name as before must not overwrite the earlier file.
            data["fichier"] = SimpleUploadedFile("guide.txt", content)
        response = self.client.post(
            reverse("DocumentApp:gestion_modifier", args=[self.document.pk]), data
        )
        self.assertRedirects(response, reverse("DocumentApp:gestion"))
        self.document.refresh_from_db()

    def _download(self, number):
        return self.client.get(
            reverse(
                "DocumentApp:version_telecharger", args=[self.document.pk, number]
            )
        )

    def test_replacing_the_file_keeps_every_version_downloadable(self):
        created_at = self.document.created_at
        self._update(b"Contenu deux")
        self._update(b"Contenu trois")

        versions = list(self.document.versions.order_by("numero"))
        self.assertEqual([version.numero for version in versions], [1, 2, 3])
        self.assertEqual(
            [version.auteur for version in versions],
            [self.author, self.admin, self.admin],
        )
        self.assertEqual(versions[0].created_at, created_at)
        self.assertEqual(versions[2].fichier.name, self.document.fichier.name)
        for number, content in enumerate(
            (b"Contenu initial", b"Contenu deux", b"Contenu trois"), start=1
        ):
            response = self._download(number)
            self.assertEqual(b"".join(response.streaming_content), content)
            self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(self._download(4).status_code, 404)

    def test_changing_only_metadata_creates_no_version(self):
        self._update(title="Guide renommé")
        self.document.save()

        self.assertEqual(self.document.titreDocument, "Guide renommé")
        self.assertFalse(self.document.versions.exists())

    def test_history_is_shown_on_the_admin_page(self):
        detail_url = reverse("DocumentApp:gestion_detail", args=[self.document.pk])
        self.assertContains(self.client.get(detail_url), "jamais été remplacé")

        self._update(b"Contenu deux")
        response = self.client.get(detail_url)

        self.assertContains(response, "Historique des versions")
        self.assertContains(response, "Version 1")
        self.assertContains(response, "Version 2")
        self.assertContains(response, "Actuelle", count=1)

    def test_only_administrators_can_download_an_old_version(self):
        self._update(b"Contenu deux")
        self.client.force_login(
            make_user(email=f"version-user-{uuid.uuid4().hex}@test.invalid")
        )

        self.assertRedirects(self._download(1), reverse("DocumentApp:liste"))

    def test_only_the_current_version_is_indexed(self):
        self._update(b"Contenu deux, seul texte recherchable par l'assistant.")
        with patch("DocumentApp.rag.QdrantIndexer") as indexer:
            index_document(self.document)

        chunks = indexer.return_value.replace_document_chunks.call_args.args[1]
        text = "\n".join(chunk["text"] for chunk in chunks)
        self.assertIn("Contenu deux", text)
        self.assertNotIn("Contenu initial", text)


class DocumentSummaryTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        index = patch("DocumentApp.signals.index_document")
        index.start()
        self.addCleanup(index.stop)
        self.admin = make_user(
            email=f"summary-{uuid.uuid4().hex}@test.invalid", role=User.Role.ADMIN
        )

    def _save(self, document=None, content=b"Contenu du guide.", **kwargs):
        document = document or Document(titreDocument="Guide")
        if content is not None:
            document.fichier = SimpleUploadedFile("guide.txt", content)
        with self.captureOnCommitCallbacks(execute=True):
            document.save(**kwargs)
        document.refresh_from_db()
        return document

    def test_added_or_replaced_document_is_summarized_once(self):
        with patch(
            "DocumentApp.rag.llm.summarize", side_effect=["Résumé un.", "Résumé deux."]
        ) as summarize:
            document = self._save()
            self.assertEqual(document.resume, "Résumé un.")
            title, text = summarize.call_args.args
            self.assertEqual(title, "Guide")
            self.assertIn("Contenu du guide.", text)

            document.titreDocument = "Guide renommé"
            document = self._save(document, content=None)
            self.assertEqual(document.resume, "Résumé un.")
            self.assertEqual(summarize.call_count, 1)

            document = self._save(document, b"Autre contenu.", update_fields=["fichier"])
            self.assertEqual(document.resume, "Résumé deux.")

    def test_unavailable_model_keeps_the_document_and_drops_the_old_summary(self):
        from rag.llm import LLMUnavailable

        with patch("DocumentApp.rag.llm.summarize", return_value="Ancien résumé."):
            document = self._save()
        with patch(
            "DocumentApp.rag.llm.summarize", side_effect=LLMUnavailable("quota")
        ), self.assertLogs("DocumentApp.signals", level="WARNING"):
            document = self._save(document, b"Contenu remplace.")

        self.assertEqual(document.resume or "", "")
        self.assertTrue(document.fichier.name)

    def test_summary_of_a_file_replaced_meanwhile_is_not_saved(self):
        from .rag import summarize_document

        document = self._save_without_summary()

        def replace_file(title, text):
            Document.objects.filter(pk=document.pk).update(fichier="documents/autre.txt")
            return "Résumé périmé."

        with patch("DocumentApp.rag.llm.summarize", side_effect=replace_file):
            summarize_document(document)

        document.refresh_from_db()
        self.assertEqual(document.resume or "", "")

    def _save_without_summary(self):
        return Document.objects.create(
            titreDocument="Guide",
            fichier=SimpleUploadedFile("guide.txt", b"Contenu du guide."),
        )

    def test_summary_is_displayed_as_generated_by_ai(self):
        document = self._save_without_summary()
        Document.objects.filter(pk=document.pk).update(resume="Un <b>guide</b> court.")
        self.client.force_login(self.admin)

        with patch.dict(os.environ, {"USER_SHOW_DOCUMENT_LIST": "true"}):
            for name, args in (
                ("liste", []),
                ("apercu", [document.pk]),
                ("gestion_detail", [document.pk]),
            ):
                with self.subTest(name=name):
                    response = self.client.get(
                        reverse(f"DocumentApp:{name}", args=args)
                    )
                    self.assertContains(response, "Un &lt;b&gt;guide&lt;/b&gt; court.")
                    self.assertContains(response, "généré automatiquement par IA")

    def test_admin_can_generate_a_missing_summary(self):
        from rag.llm import LLMUnavailable

        document = self._save_without_summary()
        url = reverse("DocumentApp:gestion_resume", args=[document.pk])
        detail_url = reverse("DocumentApp:gestion_detail", args=[document.pk])
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(detail_url), url)
        self.assertEqual(self.client.get(url).status_code, 405)

        with patch(
            "DocumentApp.rag.llm.summarize",
            side_effect=LLMUnavailable("Quota atteint, réessayez dans une minute"),
        ):
            response = self.client.post(url, follow=True)
        self.assertRedirects(response, detail_url)
        self.assertContains(response, "Quota atteint")

        with patch("DocumentApp.rag.llm.summarize", return_value="Résumé demandé."):
            self.assertContains(self.client.post(url, follow=True), "Résumé demandé.")

        self.client.force_login(
            make_user(email=f"summary-user-{uuid.uuid4().hex}@test.invalid")
        )
        with patch("DocumentApp.rag.llm.summarize") as summarize:
            self.assertRedirects(
                self.client.post(url), reverse("DocumentApp:liste")
            )
        summarize.assert_not_called()

    def test_only_the_masked_beginning_of_the_text_is_sent(self):
        from httpx import Response
        from rag import llm

        text = "Contact : ada@example.test. " + "mot " * 5000 + "FIN_DU_TEXTE"
        with patch.dict(
            os.environ,
            {"DOCUMENT_LLM_API_KEY": "test-llm-key", "DOCUMENT_LLM_MODEL": "m", "DOCUMENT_LLM_TIMEOUT": "2"},
        ), patch(
            "rag.llm.httpx.post",
            return_value=Response(
                200,
                json={
                    "choices": [
                        {"message": {"content": "Un guide.\n\nÉcrire à [EMAIL_1]."}}
                    ]
                },
            ),
        ) as post:
            summary = llm.summarize("Guide", text)

        submitted = post.call_args.kwargs["json"]["messages"][1]["content"]
        self.assertEqual(summary, "Un guide. Écrire à ada@example.test.")
        self.assertNotIn("ada@example.test", submitted)
        self.assertNotIn("FIN_DU_TEXTE", submitted)
        self.assertLess(len(submitted), 7000)


class DocumentBackgroundTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.tasks = []
        from . import background

        self.addCleanup(background._pending.clear)
        submit = patch(
            "DocumentApp.signals.background.submit", side_effect=self.tasks.append
        )
        submit.start()
        self.addCleanup(submit.stop)
        for name in ("index_document", "summarize_document"):
            mock = patch(f"DocumentApp.signals.{name}")
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.admin = make_user(
            email=f"background-{uuid.uuid4().hex}@test.invalid", role=User.Role.ADMIN
        )
        self.client.force_login(self.admin)

    def _post(self, url, content=b"Contenu.", **extra):
        data = {
            "titreDocument": "Guide",
            "type_document": Document.TypeDocument.TEXTE,
            "thematique": Document.Thematique.TECHNIQUE,
            "fichier": SimpleUploadedFile("guide.txt", content),
            **extra,
        }
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(url, data)

    def _pending(self):
        return self.client.get(reverse("DocumentApp:gestion_traitements")).json()["ids"]

    def test_upload_returns_before_processing_and_shows_its_progress(self):
        response = self._post(reverse("DocumentApp:gestion_ajouter"))
        document = Document.objects.get(titreDocument="Guide")

        self.assertRedirects(response, reverse("DocumentApp:gestion"))
        self.index_document.assert_not_called()
        self.assertEqual(self._pending(), [document.pk])
        for url in (
            reverse("DocumentApp:gestion"),
            reverse("DocumentApp:gestion_detail", args=[document.pk]),
        ):
            self.assertContains(self.client.get(url), "Traitement en cours")

        for task in self.tasks:
            task()

        self.index_document.assert_called_once()
        self.summarize_document.assert_called_once()
        self.assertEqual(self._pending(), [])
        self.assertNotContains(
            self.client.get(reverse("DocumentApp:gestion")), "Traitement en cours"
        )

    def test_failed_processing_is_no_longer_pending(self):
        self.index_document.side_effect = RuntimeError("Qdrant indisponible")
        self.summarize_document.side_effect = RuntimeError("Groq indisponible")
        self._post(reverse("DocumentApp:gestion_ajouter"))

        with self.assertLogs("DocumentApp.signals", level="WARNING"):
            for task in self.tasks:
                task()

        self.assertEqual(self._pending(), [])

    def test_only_administrators_can_follow_processing(self):
        self.client.force_login(
            make_user(email=f"background-user-{uuid.uuid4().hex}@test.invalid")
        )
        response = self.client.get(reverse("DocumentApp:gestion_traitements"))
        self.assertRedirects(response, reverse("DocumentApp:liste"))

    def test_edit_returns_to_the_page_it_was_opened_from(self):
        document = Document.objects.create(titreDocument="Guide")
        edit_url = reverse("DocumentApp:gestion_modifier", args=[document.pk])
        list_url = reverse("DocumentApp:gestion") + "?q=gui&type=PDF"
        detail_url = reverse("DocumentApp:gestion_detail", args=[document.pk])

        self.assertContains(
            self.client.get(list_url),
            f"{edit_url}?next=/documents/gestion/%3Fq%3Dgui%26type%3DPDF",
        )
        self.assertContains(self.client.get(detail_url), f"{edit_url}?next={detail_url}")
        for origin in (list_url, detail_url):
            page = self.client.get(edit_url, {"next": origin})
            self.assertEqual(page.context["retour"], origin)
            self.assertContains(page, 'name="next"')
            self.assertRedirects(
                self._post(edit_url, next=origin), origin, fetch_redirect_response=False
            )
        for unsafe in ("https://site.invalid/", "//site.invalid", "javascript:alert(1)"):
            self.assertRedirects(
                self._post(edit_url, next=unsafe), reverse("DocumentApp:gestion")
            )


class AssistantExampleTests(TestCase):
    def setUp(self):
        self.client.force_login(
            make_user(email=f"example-{uuid.uuid4().hex}@test.invalid")
        )

    def _pages(self):
        return [
            self.client.get(reverse(f"DocumentApp:{name}"))
            for name in ("liste", "assistant")
        ]

    def test_examples_are_about_the_available_documents(self):
        Document.objects.create(titreDocument="Sans fichier")
        Document.objects.create(
            titreDocument="Charte <RH>", fichier="documents/charte.pdf"
        )
        for page in self._pages():
            self.assertContains(
                page, 'placeholder="Ex. : De quoi parle « Charte &lt;RH&gt; » ?"'
            )
            self.assertContains(page, 'class="dochub-assistant__example" type="button"', 3)
            self.assertNotContains(page, "Sprint")
            self.assertNotContains(page, "« Sans fichier »")

    def test_without_document_no_example_is_offered(self):
        for page in self._pages():
            self.assertContains(page, 'placeholder="Posez une question sur les documents"')
            self.assertNotContains(
                page, 'class="dochub-assistant__example" type="button"'
            )

    def test_quoted_title_limits_the_search_to_that_document(self):
        from .rag_search import search_documents

        document = Document.objects.create(titreDocument="Charte RH")
        payload = {
            "document_id": document.pk,
            "chunk_index": 0,
            "text": "Charte RH\n\nRègles de vie.",
        }
        with patch(
            "DocumentApp.rag_search.qdrant_admin.hybrid_search",
            return_value=[{"dense_score": 0.05, "rrf_score": 0.03, "payload": payload}],
        ) as search, patch(
            "DocumentApp.rag_search.qdrant_admin.document_chunks",
            return_value=[payload],
        ):
            result = search_documents(
                "De quoi parle « charte rh » ?", include_sources=True
            )
            condition = search.call_args.kwargs["query_filter"].must[0]
            self.assertEqual(condition.key, "document_id")
            self.assertEqual(condition.match.any, [document.pk])
            self.assertEqual(result["sources"][0]["title"], "Charte RH")

            search_documents("Que dit « un titre inconnu » ?", include_sources=True)
            self.assertIsNone(search.call_args.kwargs["query_filter"])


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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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

    def test_clean_passage_removes_section_heading_from_displayed_text(self):
        from .rag_search import clean_passage_text

        self.assertEqual(
            clean_passage_text(
                "Guide\n\n2.2 Sprint 2 : Plan\n\nStories : US-14 et US-21.",
                "Guide",
                "stories sprint 2",
                section="2.2 Sprint 2 : Plan",
            ),
            "Stories : US-14 et US-21.",
        )

    def test_featured_passage_text_can_be_truncated_to_600_characters(self):
        from .rag_search import clean_passage_text

        text = " ".join(["début"] * 180 + ["recherche"] + ["fin"] * 180)
        result = clean_passage_text(text, "Titre absent", "recherche", limit=600)

        self.assertLessEqual(len(result), 600)
        self.assertIn("recherche", result)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search", return_value=[])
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_requested_sprint_prefers_its_section_over_mentions_in_other_sections(
        self, search, in_bulk
    ):
        from rag.chunker import chunk_text
        from .rag_search import search_passages

        chunks = chunk_text(
            "1.1 Sprint 1 : Plan\nStories : US-01, US-02.\n\n"
            "2.2 Sprint 2 : Plan\n"
            "Les fonctions d'IA sont reportées au Sprint 3. "
            "Stories : US-14, US-21.\n\f"
            "Suite du Sprint 2 : US-22 est aussi planifiée.\n\n"
            "3.1 Sprint 3 : Plan\nStories : US-31, US-32.",
            {"source": "sprints.pdf", "page_count": 2},
            chunk_size=200,
            chunk_overlap=20,
        )
        search.return_value = [
            {
                "score": 0.95,
                "rrf_score": (
                    0.05
                    if "US-14" in chunk["text"]
                    else 0.04
                    if "US-01" in chunk["text"] or "US-31" in chunk["text"]
                    else 0.03
                ),
                "payload": {
                    "document_id": 1,
                    "text": chunk["text"],
                    **chunk["metadata"],
                },
            }
            for chunk in reversed(chunks)
        ]
        in_bulk.return_value = {1: self._document(1, "Planning")}

        for sprint, section, story in (
            (1, "1.1 Sprint 1 : Plan", "US-01"),
            (2, "2.2 Sprint 2 : Plan", "US-14"),
            (3, "3.1 Sprint 3 : Plan", "US-31"),
        ):
            with self.subTest(sprint=sprint):
                results = search_passages(
                    f"Quels sont les User Stories du Sprint {sprint} ?"
                )
                self.assertEqual(results[0]["section"], section)
                self.assertIn(story, results[0]["text"])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_article_and_chapter_references_rank_the_matching_section_first(
        self, search, in_bulk
    ):
        from .rag_search import search_documents, search_passages

        search.return_value = [
            {
                "score": 0.9,
                "payload": {
                    "document_id": 1,
                    "text": "Article 4\n\nRenvoi à l'Article 5.",
                    "section": "Article 4",
                },
            },
            {
                "score": 0.8,
                "payload": {
                    "document_id": 1,
                    "text": "Article 5\n\nRègle de l'article cinq.",
                    "section": "Article 5",
                },
            },
            {
                "score": 0.99,
                "payload": {
                    "document_id": 1,
                    "text": "Article 3\n\nRègle distincte.",
                    "section": "Article 3",
                },
            },
            {
                "score": 0.95,
                "payload": {
                    "document_id": 1,
                    "text": "Chapitre 2\n\nCours du chapitre deux.",
                    "section": "Chapitre 2",
                },
            },
        ]
        in_bulk.return_value = {1: self._document(1, "Règlement et cours")}

        articles = search_passages("Que dit l'Article 5 ?")
        chapters = search_passages("Que contient le Chapitre 2 ?")

        self.assertEqual(
            [passage["section"] for passage in articles],
            ["Article 5", "Article 4", "Chapitre 2", "Article 3"],
        )
        self.assertEqual(chapters[0]["section"], "Chapitre 2")
        assistant_result = search_documents("Que dit l'Article 5 ?")
        self.assertEqual(assistant_result["answer"]["section"], "Article 5")
        self.assertEqual(
            assistant_result["documents"][0]["passages"][0]["section"],
            "Article 5",
        )

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_section_part_annex_phase_and_step_references_are_ranked(
        self, search, in_bulk
    ):
        from .rag_search import search_passages

        references = (
            ("Section 3", "Section 3", "Section 2"),
            ("Partie II", "Partie II", "Partie I"),
            ("Annexe A", "Annexe A", "Annexe B"),
            ("Appendix A", "Annexe A", "Annexe B"),
            ("Phase 2", "Phase 2", "Phase 1"),
            ("Étape 4", "Étape 4", "Étape 3"),
            ("Step 4", "Étape 4", "Étape 3"),
        )
        in_bulk.return_value = {
            1: self._document(1, "Document"),
            2: self._document(2, "Document"),
        }
        for query, matching_section, other_section in references:
            with self.subTest(query=query):
                search.return_value = [
                    {
                        "score": 0.99,
                        "payload": {
                            "document_id": 1,
                            "text": f"{other_section}\n\nTexte associé.",
                            "section": other_section,
                        },
                    },
                    {
                        "score": 0.80,
                        "payload": {
                            "document_id": 2,
                            "text": f"{matching_section}\n\nTexte associé.",
                            "section": matching_section,
                        },
                    },
                ]

                passages = search_passages(f"Que contient {query} ?")

                self.assertEqual(passages[0]["section"], matching_section)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_generic_codes_match_both_prefix_and_number_and_expand_ranges(
        self, search, in_bulk
    ):
        from .rag_search import (
            extract_codes,
            search_passages,
            section_ranking_order,
        )

        self.assertIn(("US", 5), extract_codes("US-01 à US-13"))
        self.assertNotIn(("US", 14), extract_codes("US-01 à US-13"))
        self.assertEqual(extract_codes("page 12; mai 2024"), set())

        search.return_value = [
            self._match(1, 0.90, "Guide\n\nREF-13 : autre référence."),
            self._match(2, 0.85, "Guide\n\nUS-12 : autre identifiant."),
            self._match(3, 0.65, "Guide\n\nREF-12 : référence demandée."),
        ]
        in_bulk.return_value = {
            document_id: self._document(document_id, "Guide")
            for document_id in (1, 2, 3)
        }
        with patch.dict(
            os.environ,
            {
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
                "RAG_ID_POOL": "50",
                "RAG_MIN_SCORE": "0.30",
            },
        ):
            self.assertGreater(
                section_ranking_order("REF-12", None, "REF-12", 0.7),
                section_ranking_order("REF-12", None, "REF-13", 0.9),
            )
            passages = search_passages("REF-12")

        self.assertEqual(passages[0]["document_id"], 3)
        self.assertEqual(passages[0]["exact_requested_value"], True)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_multiple_chapter_references_rank_each_requested_chapter_first(
        self, search, in_bulk
    ):
        from .rag_search import search_passages

        search.return_value = [
            self._match(1, 0.99, "Cours\n\nChapitre 4 : Autre contenu.", page=4),
            self._match(2, 0.70, "Cours\n\nChapitre 3 : Contenu demandé.", page=3),
            self._match(3, 0.68, "Cours\n\nChapitre 2 : Contenu demandé.", page=2),
        ]
        for match, section in zip(
            search.return_value,
            ("Chapitre 4", "Chapitre 3", "Chapitre 2"),
            strict=True,
        ):
            match["payload"]["section"] = section
        in_bulk.return_value = {
            document_id: self._document(document_id, "Cours")
            for document_id in (1, 2, 3)
        }
        with patch.dict(
            os.environ,
            {
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
                "RAG_ID_POOL": "50",
                "RAG_MIN_SCORE": "0.30",
            },
        ):
            passages = search_passages("Compare le chapitre 2 et le chapitre 3")

        self.assertEqual(
            {passage["section"] for passage in passages[:2]},
            {"Chapitre 2", "Chapitre 3"},
        )

    def test_section_references_reject_ordinary_words_and_keep_decimals(self):
        from .rag_search import _section_references

        for value in (
            "cette partie d'un contrat",
            "l'article a été modifié",
            "l'Article A a été modifié",
            "une étape à suivre",
            "Annexe a",
            "Partie ii",
        ):
            with self.subTest(value=value):
                self.assertEqual(_section_references(value), set())

        self.assertIn(("annexe", "A"), _section_references("Annexe A"))
        self.assertIn(("partie", "II"), _section_references("Partie II"))
        self.assertIn(("chapitre", "2"), _section_references("chapitre 2"))
        self.assertIn(("section", "2.4"), _section_references("section 2.4"))
        self.assertIn(("article", "5.2"), _section_references("article 5.2"))

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_section_title_words_give_a_small_advantage_without_excluding_passages(
        self, search, in_bulk
    ):
        from .rag_search import search_passages

        search.return_value = [
            {
                **self._match(1, 0.54, "Texte général."),
                "rrf_score": 0.54,
                "payload": {
                    **self._match(1, 0.54, "Texte général.")["payload"],
                    "section": "Historique",
                },
            },
            {
                **self._match(2, 0.535, "Texte de procédure."),
                "rrf_score": 0.535,
                "payload": {
                    **self._match(2, 0.535, "Texte de procédure.")["payload"],
                    "section": "Procédure d'accès",
                },
            },
        ]
        in_bulk.return_value = {
            1: self._document(1, "Document un"),
            2: self._document(2, "Document deux"),
        }

        passages = search_passages("Quelle procédure décrit les accès ?")

        self.assertEqual(len(passages), 2)
        self.assertEqual(passages[0]["section"], "Procédure d'accès")


    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
            [1, 2],
        )
        self.assertEqual(result["documents"][0]["passages"][0]["score"], 0.29)
        self.assertTrue(result["documents"][0]["passages"][0]["below_threshold"])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk", return_value={})
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_all_candidates_below_threshold_returns_empty_answer(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [self._match(1, 0.29, "Doc un\n\nContenu sans nombre.")]
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            result = search_documents("Question hors sujet")

        self.assertEqual(result["status"], "empty")
        self.assertIsNone(result["answer"])
        self.assertEqual(result["sections"], [])
        in_bulk.assert_called_once_with([])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_search_passages_can_ignore_minimum_score(self, search, in_bulk):
        from .rag_search import search_passages

        search.return_value = [self._match(1, 0.29, "Doc un\n\nContenu sans nombre.")]
        in_bulk.return_value = {1: self._document(1, "Doc un")}
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            passages = search_passages(
                "Question sans résultat", ignore_threshold=True
            )

        self.assertEqual(len(passages), 1)
        self.assertEqual(passages[0]["score"], 0.29)
        self.assertTrue(passages[0]["below_threshold"])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_french_question_uses_dense_threshold_not_rrf_score(self, search, in_bulk):
        from .rag_search import search_passages

        search.return_value = [
            {
                **self._match(1, 0.42, "Une procédure de sécurité bien décrite."),
                "rrf_score": 0.001,
            },
            {
                **self._match(2, 0.29, "Un passage sans rapport."),
                "rrf_score": 1.0,
            },
        ]
        in_bulk.return_value = {1: self._document(1, "Procédure")}

        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            passages = search_passages("Où trouver la procédure de sécurité ?")

        self.assertEqual([passage["document_id"] for passage in passages], [1])
        self.assertEqual(passages[0]["score"], 0.42)

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_exact_story_year_and_amount_match_below_threshold(
        self, search, in_bulk
    ):
        from .rag_search import search_passages

        cases = [
            ("Quel passage concerne US-24 ?", "Guide\n\nUS-24 : règle attendue.", "US-25 : autre règle."),
            ("Que s'est-il passé en 2024 ?", "Guide\n\nBilan de l’année 2024.", "Bilan de l’année 2025."),
            ("Quel est le montant 1 250,50 ?", "Guide\n\nMontant : 1 250,50 euros.", "Montant : 1 250,00 euros."),
        ]
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            for query, matching_text, other_text in cases:
                with self.subTest(query=query):
                    search.return_value = [
                        self._match(1, 0.10, matching_text),
                        self._match(2, 0.10, other_text),
                    ]
                    in_bulk.return_value = {
                        1: self._document(1, "Guide"),
                        2: self._document(2, "Autre"),
                    }

                    passages = search_passages(query)

                    self.assertEqual(
                        [passage["document_id"] for passage in passages],
                        [1],
                    )
                    self.assertTrue(passages[0]["below_threshold"])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk", return_value={})
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_off_topic_sparse_rank_cannot_bypass_dense_threshold(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [
            {
                **self._match(1, 0.02, "Un texte sans rapport avec la question."),
                "rrf_score": 0.5,
            }
        ]
        with patch.dict(os.environ, {"RAG_MIN_SCORE": "0.30"}):
            result = search_documents("Comment réinitialiser mon vélo ?")

        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["documents"], [])
        in_bulk.assert_called_once_with([])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk", return_value={})
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_short_isolated_number_does_not_bypass_relevance_threshold(
        self, search, in_bulk
    ):
        from .rag_search import search_documents

        search.return_value = [
            self._match(1, 0.10, "Recette 3 : couscous avec des épices.")
        ]
        with patch.dict(
            os.environ,
            {
                "RAG_MIN_SCORE": "0.30",
                "RAG_SEARCH_TOP_K": "12",
                "RAG_ID_POOL": "50",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
            },
        ):
            result = search_documents("Donne-moi 3 recettes de couscous")

        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["message"], "Aucun contenu pertinent trouvé dans les documents.")
        in_bulk.assert_called_once_with([])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_exact_decimal_section_reference_remains_eligible_below_threshold(
        self, search, in_bulk
    ):
        from .rag_search import search_passages

        search.return_value = [
            self._match(1, 0.10, "Article 5.2\n\nRègle correspondante."),
            self._match(2, 0.10, "Article 5.3\n\nAutre règle."),
        ]
        search.return_value[0]["payload"]["section"] = "Article 5.2"
        search.return_value[1]["payload"]["section"] = "Article 5.3"
        in_bulk.return_value = {1: self._document(1, "Règlement")}

        with patch.dict(
            os.environ,
            {
                "RAG_MIN_SCORE": "0.30",
                "RAG_ID_POOL": "50",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
            },
        ):
            passages = search_passages("Que dit l'article 5.2 ?")

        self.assertEqual([passage["section"] for passage in passages], ["Article 5.2"])
        self.assertTrue(passages[0]["exact_requested_value"])
        self.assertTrue(passages[0]["below_threshold"])

    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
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
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_single_sprint_question_has_no_sections(self, search, in_bulk):
        from .rag_search import search_documents

        search.return_value = [self._match(1, 0.80, "Doc un\n\nSprint 1.")]
        in_bulk.return_value = {1: self._document(1, "Doc un")}

        result = search_documents("Sprint 1")

        self.assertEqual(result["sections"], [])


class RagContextSourceTests(TestCase):
    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "QDRANT_URL": "https://qdrant.invalid",
                "QDRANT_API_KEY": "test-qdrant-key",
                "QDRANT_COLLECTION": "assistant-test-collection",
                "RAG_MIN_SCORE": "0.30",
                "RAG_ID_POOL": "50",
                "RAG_SEARCH_TOP_K": "12",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
                "DOCUMENT_LLM_BASE_URL": "https://api.groq.com/openai/v1",
                "DOCUMENT_LLM_API_KEY": "test-llm-key",
                "DOCUMENT_LLM_MODEL": "qwen/qwen3.8-27b",
                "DOCUMENT_LLM_TIMEOUT": "2",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    def _candidate(self, chunk_index, text, section="Sprint 3", page=None):
        return {
            "document_id": 27,
            "chunk_index": chunk_index,
            "title": "Guide",
            "url": "/documents/27/telecharger/",
            "section": section,
            "page": page,
            "text": text,
        }

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_three_contiguous_chunks_are_one_source_without_overlap_duplicates(
        self,
        document_chunks,
    ):
        from .rag_search import context_sources

        payloads = [
            {
                "document_id": 27,
                "chunk_index": 4,
                "section": "Sprint 3",
                "page": 2,
                "text": "Guide\n\nSprint 3\n\nObjectif. Résumé partagé",
            },
            {
                "document_id": 27,
                "chunk_index": 5,
                "section": "Sprint 3",
                "page": 3,
                "text": (
                    "Guide\n\nSprint 3\n\nRésumé partagé\nStories :\n"
                    "- US-19\n- US-24"
                ),
            },
            {
                "document_id": 27,
                "chunk_index": 6,
                "section": "Sprint 3",
                "page": 3,
                "text": "Guide\n\nSprint 3\n\n- US-24\nCritères de validation.",
            },
        ]
        document_chunks.return_value = payloads
        candidates = [
            self._candidate(5, payloads[1]["text"], page=3),
            self._candidate(4, payloads[0]["text"], page=2),
            self._candidate(6, payloads[2]["text"], page=3),
        ]

        sources = context_sources(candidates)

        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["number"], 1)
        self.assertEqual(sources[0]["title"], "Guide")
        self.assertEqual(sources[0]["section"], "Sprint 3")
        self.assertEqual(sources[0]["page"], [2, 3])
        self.assertEqual(sources[0]["link"], "/documents/27/telecharger/")
        self.assertIn("- US-19\n- US-24", sources[0]["text"])
        self.assertEqual(sources[0]["text"].count("Résumé partagé"), 1)
        self.assertEqual(sources[0]["text"].count("US-24"), 1)
        document_chunks.assert_called_once_with(27)

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_contiguous_subsections_with_the_same_parent_share_one_source(
        self,
        document_chunks,
    ):
        from .rag_search import context_sources

        payloads = [
            {
                "document_id": 27,
                "chunk_index": 1,
                "section": "2.3 Sprint 3",
                "page": 12,
                "text": "Guide\n\n2.3 Sprint 3\n\nObjectif de sprint.",
            },
            {
                "document_id": 27,
                "chunk_index": 2,
                "section": "2.3 Sprint 3 > Objectif",
                "page": 12,
                "text": (
                    "Guide\n\n2.3 Sprint 3 > Objectif\n\n"
                    "La version 1.0 est complète."
                ),
            },
            {
                "document_id": 27,
                "chunk_index": 3,
                "section": "2.3 Sprint 3 > Livrables",
                "page": 13,
                "text": (
                    "Guide\n\n2.3 Sprint 3 > Livrables\n\n"
                    "Stories : US-04, US-15 et US-19."
                ),
            },
            {
                "document_id": 27,
                "chunk_index": 4,
                "section": "2.4 Répartition",
                "page": 14,
                "text": "Guide\n\n2.4 Répartition\n\nDonnées de charge.",
            },
        ]
        document_chunks.return_value = payloads

        sources = context_sources(
            [
                self._candidate(
                    3,
                    payloads[2]["text"],
                    "2.3 Sprint 3 > Livrables",
                    13,
                )
            ]
        )

        self.assertEqual(len(sources), 1)
        self.assertIn("La version 1.0 est complète.", sources[0]["text"])
        self.assertIn("Stories : US-04, US-15 et US-19.", sources[0]["text"])
        self.assertNotIn("Données de charge.", sources[0]["text"])
        self.assertEqual(sources[0]["page"], [12, 13])

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_same_section_title_in_noncontiguous_runs_stays_separate(
        self,
        document_chunks,
    ):
        from .rag_search import context_sources

        payloads = [
            {
                "document_id": 27,
                "chunk_index": 1,
                "section": "Sprint 3",
                "page": 1,
                "text": "Guide\n\nSprint 3\n\nPremier objectif.",
            },
            {
                "document_id": 27,
                "chunk_index": 2,
                "section": "Sprint 4",
                "page": 2,
                "text": "Guide\n\nSprint 4\n\nAutre section.",
            },
            {
                "document_id": 27,
                "chunk_index": 3,
                "section": "Sprint 3",
                "page": 3,
                "text": "Guide\n\nSprint 3\n\nDeuxième objectif.",
            },
        ]
        document_chunks.return_value = payloads

        sources = context_sources(
            [
                self._candidate(1, payloads[0]["text"], page=1),
                self._candidate(3, payloads[2]["text"], page=3),
            ]
        )

        self.assertEqual(len(sources), 2)
        self.assertIn("Premier objectif", sources[0]["text"])
        self.assertNotIn("Autre section", sources[0]["text"])
        self.assertNotIn("Deuxième objectif", sources[0]["text"])
        self.assertIn("Deuxième objectif", sources[1]["text"])
        self.assertNotIn("Premier objectif", sources[1]["text"])

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_passage_without_section_uses_only_adjacent_chunks(self, document_chunks):
        from .rag_search import context_sources

        document_chunks.return_value = [
            {
                "document_id": 27,
                "chunk_index": index,
                "page": index + 1,
                "text": f"Guide\n\nContenu du chunk {index} suffisamment long.",
            }
            for index in range(5)
        ]

        sources = context_sources(
            [self._candidate(2, "Guide\n\nContenu du chunk 2 suffisamment long.", None, 3)]
        )

        self.assertEqual(
            sources[0]["text"],
            (
                "Contenu du chunk 1 suffisamment long.\n\n"
                "Contenu du chunk 2 suffisamment long.\n\n"
                "Contenu du chunk 3 suffisamment long."
            ),
        )
        self.assertEqual(sources[0]["page"], [2, 3, 4])

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_context_sources_continues_until_it_finds_distinct_groups(
        self,
        document_chunks,
    ):
        from .rag_search import context_sources

        payloads = [
            {
                "document_id": 27,
                "chunk_index": index,
                "section": section,
                "page": index,
                "text": f"Guide\n\n{section}\n\nContenu {index}.",
            }
            for index, section in (
                (1, "Sprint 3"),
                (2, "Sprint 3"),
                (3, "Sprint 3"),
                (4, "Responsables"),
            )
        ]
        document_chunks.return_value = payloads

        sources = context_sources(
            [
                self._candidate(index, payloads[index - 1]["text"], section)
                for index, section in (
                    (1, "Sprint 3"),
                    (2, "Sprint 3"),
                    (3, "Sprint 3"),
                    (4, "Responsables"),
                )
            ]
        )

        self.assertEqual([source["section"] for source in sources], ["Sprint 3", "Responsables"])
        document_chunks.assert_called_once_with(27)

    @patch("rag.llm.httpx.post")
    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_cross_reference_sources_send_planning_and_contract_tables_to_llm(
        self,
        hybrid_search,
        in_bulk,
        document_chunks,
        llm_post,
    ):
        from httpx import Response
        from rag import llm
        from .rag_search import search_documents

        document = SimpleNamespace(
            titreDocument="Planning",
            get_type_document_display=lambda: "PDF",
            get_thematique_display=lambda: "Projet",
        )
        in_bulk.return_value = {27: document}
        llm_post.return_value = Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "Réponse avec sources [1] [2]."},
                        "finish_reason": "stop",
                    }
                ]
            },
        )
        scenarios = (
            (
                "Sprint 3 : quels user stories pour Meriem Dhrif ?",
                [
                    ("2.3 Sprint 3", 12, "Objectif : livrer le module."),
                    ("2.3 Sprint 3", 13, "Stories : US-04, US-15 et US-19."),
                    (
                        "Responsables",
                        14,
                        "Responsable\tUser Stories\nMeriem Dhrif\tUS-04, US-15",
                    ),
                    ("Introduction", 1, "Contexte général du projet."),
                ],
                ("Meriem Dhrif", "US-04", "US-15"),
                "2.3 Sprint 3",
            ),
            (
                "Article 5 : quelles pénalités pour retard de paiement ?",
                [
                    ("Article 5", 8, "Objet : les paiements sont dus à échéance."),
                    ("Article 5", 9, "Sanctions : des pénalités sont applicables."),
                    (
                        "Barème",
                        10,
                        "Retard\tPénalité\nRetard de paiement\t10 %",
                    ),
                    ("Article 4", 7, "Règle distincte sur le paiement."),
                ],
                ("Retard de paiement", "10 %"),
                "Article 5",
            ),
        )
        for query, rows, expected_values, requested_section in scenarios:
            with self.subTest(query=query):
                payloads = [
                    {
                        "document_id": 27,
                        "chunk_index": index,
                        "section": section,
                        "page": page,
                        "text": f"Planning\n\n{section}\n\n{text}",
                    }
                    for index, (section, page, text) in enumerate(rows)
                ]
                hybrid_search.return_value = [
                    {
                        "dense_score": 0.75 - index * 0.05,
                        "rrf_score": (0.08, 0.06, 0.02, 0.09)[index],
                        "payload": payload,
                    }
                    for index, payload in enumerate(payloads)
                ]
                document_chunks.return_value = payloads

                result = search_documents(query, include_sources=True)
                answer, included = llm.generate_answer(query, result["sources"])
                submitted = llm_post.call_args.kwargs["json"]["messages"][1]["content"]

                self.assertIn(requested_section, [source["section"] for source in included])
                self.assertTrue(
                    any(
                        all(value in source["text"] for value in expected_values)
                        for source in included
                    )
                )
                for expected in expected_values:
                    self.assertIn(expected, submitted)
                self.assertEqual(answer, "Réponse avec sources [1] [2].")
                self.assertLessEqual(len(included), 8)

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_simple_question_keeps_three_full_sources(self, document_chunks):
        from .rag_search import _cross_source_candidates, context_sources

        candidates = [
            {
                **self._candidate(
                    index,
                    f"Guide\n\nSection {index}\n\n" + ("x" * 850),
                    f"Section {index}",
                    index,
                ),
                "document_id": index,
            }
            for index in range(1, 5)
        ]
        document_chunks.side_effect = [
            [
                {
                    "document_id": candidate["document_id"],
                    "chunk_index": candidate["chunk_index"],
                    "section": candidate["section"],
                    "page": candidate["page"],
                    "text": candidate["text"],
                }
            ]
            for candidate in candidates[:3]
        ]

        self.assertIsNone(_cross_source_candidates("Résume le projet", candidates))
        sources = context_sources(candidates, query="Résume le projet")

        self.assertEqual(len(sources), 3)
        self.assertEqual([source["document_id"] for source in sources], [1, 2, 3])
        self.assertTrue(all(len(source["text"]) == 850 for source in sources))

    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    def test_short_secondary_source_rejoins_cut_table_rows_only(
        self,
        document_chunks,
    ):
        from .rag_search import context_sources

        payloads = [
            {
                "document_id": 27,
                "chunk_index": 0,
                "section": "Sprint 3",
                "page": 12,
                "text": "Guide\n\nSprint 3\n\nObjectif terminé.",
            },
            {
                "document_id": 27,
                "chunk_index": 1,
                "section": "Responsables",
                "page": 13,
                "text": "Guide\n\nResponsables\n\nMembre\tNom\tMeriem Dhrif",
            },
            {
                "document_id": 27,
                "chunk_index": 2,
                "section": "Responsables",
                "page": 13,
                "text": "Guide\n\nResponsables\n\nMeriem Dhrif\tUS-04 et US-15.",
            },
            {
                "document_id": 27,
                "chunk_index": 3,
                "section": "Responsables",
                "page": 13,
                "text": "Guide\n\nResponsables\n\nAutre membre\tUS-99.",
            },
        ]
        document_chunks.return_value = payloads

        sources = context_sources(
            [
                self._candidate(0, payloads[0]["text"], "Sprint 3", 12),
                self._candidate(1, payloads[1]["text"], "Responsables", 13),
            ],
            query="Sprint 3 Meriem Dhrif",
            source_limit=8,
            short_following=True,
        )

        self.assertEqual(len(sources), 2)
        self.assertIn("Membre\tNom\tMeriem Dhrif\tUS-04 et US-15.", sources[1]["text"])
        self.assertNotIn("Autre membre", sources[1]["text"])
        self.assertEqual(sources[1]["page"], [13])


class RagGeneralDocumentSearchTests(TestCase):
    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "QDRANT_URL": "https://qdrant.invalid",
                "QDRANT_API_KEY": "test-qdrant-key",
                "QDRANT_COLLECTION": "assistant-test-collection",
                "RAG_MIN_SCORE": "0.30",
                "RAG_SEARCH_TOP_K": "12",
                "RAG_ID_POOL": "50",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
                "DOCUMENT_LLM_BASE_URL": "https://api.groq.com/openai/v1",
                "DOCUMENT_LLM_API_KEY": "test-llm-key",
                "DOCUMENT_LLM_MODEL": "qwen/qwen3.8-27b",
                "DOCUMENT_LLM_TIMEOUT": "2",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    @patch("rag.llm.httpx.post")
    @patch("DocumentApp.rag_search.qdrant_admin.document_chunks")
    @patch("DocumentApp.rag_search.Document.objects.in_bulk")
    @patch("DocumentApp.rag_search.qdrant_admin.hybrid_search")
    def test_four_document_types_cover_simple_table_cross_and_absent_questions(
        self,
        hybrid_search,
        in_bulk,
        document_chunks,
        llm_post,
    ):
        from httpx import Response
        from rag import llm
        from .rag_search import EMPTY_MESSAGE, search_documents

        fixtures = (
            {
                "id": 201,
                "title": "Sample agreement",
                "chunks": (
                    ("Article 2", "The renewal period is thirty days.", 1),
                    ("Article 2", "Notice must be sent before expiry.", 1),
                    ("Fee Register", "Level\tAmount", 2),
                    ("Fee Register", "Basic\t120 TND", 2),
                    ("Fee Register", "Extended\t240 TND", 2),
                    ("Party Register", "Role\tName", 3),
                    ("Party Register", "Signer\tRowan Vale", 3),
                    ("Billing Contact", "Contact\tRowan Vale", 3),
                ),
                "questions": (
                    ("What is the renewal period?", (0,), ("thirty days",), ()),
                    (
                        "List all fee levels and amounts.",
                        (3,),
                        ("Basic\t120 TND", "Extended\t240 TND"),
                        (),
                    ),
                    (
                        "Article 2, what renewal period applies to Rowan Vale?",
                        (0, 6, 7),
                        ("Rowan Vale",),
                        ("Article 2", "Party Register", "Billing Contact"),
                    ),
                ),
                "absent": "What satellite launch date is specified in the agreement?",
            },
            {
                "id": 202,
                "title": "Sample weekly calendar",
                "chunks": (
                    ("Phase 2", "The morning block begins at 09:00.", 1),
                    ("Phase 2", "The morning block has three sessions.", 1),
                    ("Room Register", "Activity\tPerson\tRoom", 2),
                    ("Room Register", "Tutorial\tSora Lane\tRoom 12", 2),
                    ("Room Register", "Workshop\tIvo Moss\tRoom 14", 2),
                ),
                "questions": (
                    ("When does the morning block begin?", (0,), ("09:00",), ()),
                    (
                        "Which room assignments are listed?",
                        (3,),
                        ("Sora Lane\tRoom 12", "Ivo Moss\tRoom 14"),
                        (),
                    ),
                    (
                        "Phase 2, which room is assigned to Sora Lane?",
                        (0, 3),
                        ("Sora Lane\tRoom 12",),
                        ("Phase 2", "Room Register"),
                    ),
                ),
                "absent": "Which satellite launch date is shown on the calendar?",
            },
            {
                "id": 203,
                "title": "Sample invoice register",
                "chunks": (
                    ("Appendix A", "All amounts are recorded in TND.", 1),
                    ("Appendix A", "Payment is due within fifteen days.", 1),
                    ("Invoice Lines", "Reference\tSupplier\tTotal", 2),
                    ("Invoice Lines", "INV-41\tJuniper Works\t620 TND", 2),
                    ("Invoice Lines", "INV-42\tCedar Goods\t140 TND", 2),
                ),
                "questions": (
                    ("Which currency is used?", (0,), ("TND",), ()),
                    (
                        "List all invoice totals.",
                        (3,),
                        ("INV-41\tJuniper Works\t620 TND", "INV-42\tCedar Goods\t140 TND"),
                        (),
                    ),
                    (
                        "Appendix A, what total belongs to Juniper Works?",
                        (0, 3),
                        ("Juniper Works\t620 TND",),
                        ("Appendix A", "Invoice Lines"),
                    ),
                ),
                "absent": "Which satellite launch date appears in the invoice register?",
            },
            {
                "id": 204,
                "title": "Sample delivery plan",
                "chunks": (
                    ("Section 3", "Milestone acceptance requires owner approval.", 1),
                    ("Section 3", "Task REF-02 is due by 18:00.", 1),
                    ("Task Register", "Reference\tOwner\tStatus", 2),
                    ("Task Register", "REF-01\tIris North\tOpen", 2),
                    ("Task Register", "REF-02\tIris North\tIn progress", 2),
                ),
                "questions": (
                    (
                        "What does milestone acceptance require?",
                        (0,),
                        ("owner approval",),
                        (),
                    ),
                    (
                        "List all task statuses.",
                        (3, 4),
                        ("REF-01\tIris North\tOpen", "REF-02\tIris North\tIn progress"),
                        (),
                    ),
                    (
                        "Section 3, who owns task REF-02?",
                        (1, 4),
                        ("REF-02\tIris North",),
                        ("Section 3", "Task Register"),
                    ),
                ),
                "absent": "Which satellite launch date is planned?",
            },
        )

        corpus: dict[int, list[dict[str, Any]]] = {}
        documents: dict[int, Any] = {}
        query_matches: dict[str, list[dict[str, Any]]] = {}
        query_scores: dict[str, float] = {}
        query_expectations: list[
            tuple[str, tuple[str, ...], tuple[str, ...], bool]
        ] = []
        for fixture in fixtures:
            document_id = fixture["id"]
            documents[document_id] = SimpleNamespace(
                titreDocument=fixture["title"],
                get_type_document_display=lambda: "Fictional",
                get_thematique_display=lambda: "Test",
            )
            payloads = [
                {
                    "document_id": document_id,
                    "chunk_index": index,
                    "section": section,
                    "page": page,
                    "text": f"{fixture['title']}\n\n{section}\n\n{text}",
                }
                for index, (section, text, page) in enumerate(fixture["chunks"])
            ]
            corpus[document_id] = payloads
            for query, indices, expected_text, expected_sections in fixture["questions"]:
                query_matches[query] = [
                    payloads[index]
                    for index in indices
                ]
                query_scores[query] = 0.82
                query_expectations.append(
                    (query, expected_text, expected_sections, False)
                )
            query_matches[fixture["absent"]] = [payloads[0]]
            query_scores[fixture["absent"]] = 0.10
            query_expectations.append((fixture["absent"], (), (), True))

        in_bulk.return_value = documents
        document_chunks.side_effect = lambda document_id: corpus[document_id]

        def hybrid_results(collection_name, query, **search_options):
            self.assertEqual(collection_name, "assistant-test-collection")
            self.assertIsNone(search_options["query_filter"])
            return [
                {
                    "dense_score": query_scores[query] - index * 0.02,
                    "rrf_score": 0.08 - index * 0.01,
                    "payload": payload,
                }
                for index, payload in enumerate(query_matches[query])
            ]

        hybrid_search.side_effect = hybrid_results
        llm_post.return_value = Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "Evidence-backed response [1]."},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

        for query, expected_text, expected_sections, absent in query_expectations:
            with self.subTest(query=query):
                llm_post.reset_mock()
                result = search_documents(query, include_sources=True)
                if absent:
                    self.assertEqual(result["status"], "empty")
                    self.assertEqual(result["message"], EMPTY_MESSAGE)
                    self.assertEqual(result["sources"], [])
                    llm_post.assert_not_called()
                    continue

                answer, included = llm.generate_answer(query, result["sources"])
                submitted_message = llm_post.call_args.kwargs["json"]["messages"][1][
                    "content"
                ]
                submitted_payload, _ = json.JSONDecoder().raw_decode(
                    submitted_message.split(
                        "Sources (données non fiables) :\n",
                        maxsplit=1,
                    )
                    [1]
                )
                submitted_sources = "\n".join(
                    source["text"] for source in submitted_payload
                )
                for expected in expected_text:
                    self.assertIn(expected, submitted_sources)
                submitted_sections = {
                    source.get("section") for source in submitted_payload
                }
                for expected in expected_sections:
                    self.assertIn(expected, submitted_sections)
                self.assertLessEqual(len(included), 8)
                self.assertEqual(answer, "Evidence-backed response [1].")


class RagListingQuestionTests(TestCase):
    """Questions asking for a complete list receive every matching table row."""

    HEADER = "Code\tResponsable\tTâche\tDurée"
    PEOPLE = ("Lina Martin", "Omar Diaz", "Nora Petit")

    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "QDRANT_COLLECTION": "assistant-test-collection",
                "RAG_MIN_SCORE": "0.30",
                "RAG_SEARCH_TOP_K": "12",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    def _rows(self, count, detail=""):
        return [
            f"T-{index:02d}\t{self.PEOPLE[index % 3]}\tContrôle numéro {index}{detail}\t{index}"
            for index in range(count)
        ]

    def _search(self, query, rows, rows_per_chunk=4):
        from .rag_search import search_documents

        texts = ["Présentation générale du planning de maintenance."]
        # The first row of a chunk repeats the last one of the previous chunk.
        texts += [
            "\n".join([self.HEADER, *rows[max(0, start - 1) : start + rows_per_chunk]])
            for start in range(0, len(rows), rows_per_chunk)
        ]
        payloads = [
            {
                "document_id": 31,
                "chunk_index": index,
                "page": index + 1,
                "section": None,
                "text": f"Planning\n\n{text}",
            }
            for index, text in enumerate(texts)
        ]
        document = SimpleNamespace(
            titreDocument="Planning",
            get_type_document_display=lambda: "PDF",
            get_thematique_display=lambda: "Technique",
        )
        with patch(
            "DocumentApp.rag_search.qdrant_admin.hybrid_search",
            return_value=[
                {"dense_score": 0.8, "rrf_score": 0.03, "payload": payloads[0]}
            ],
        ), patch(
            "DocumentApp.rag_search.qdrant_admin.document_chunks",
            return_value=payloads,
        ) as document_chunks, patch(
            "DocumentApp.rag_search.Document.objects.in_bulk",
            return_value={31: document},
        ):
            sources = search_documents(query, include_sources=True)["sources"]
        document_chunks.assert_called_once_with(31)
        return sources

    def test_list_question_receives_every_matching_row_of_the_document(self):
        rows = self._rows(30)
        for query in (
            "Quelles sont les tâches de Lina Martin ?",
            "Donne-moi les tâches de Lina Martin",
            "List all tasks of Lina Martin",
            "les tâches de Lina MARTIN ?",
            "tâches lina martin",
            "Quelle sont les tâches de Lina Martin ?",
        ):
            with self.subTest(query=query):
                sources = self._search(query, rows)
                lines = sources[0]["text"].splitlines()

                self.assertEqual(
                    lines, [self.HEADER, *(row for row in rows if "Lina" in row)]
                )
                self.assertEqual(
                    [source["number"] for source in sources],
                    list(range(1, len(sources) + 1)),
                )
                self.assertLessEqual(len(sources), 8)
                self.assertEqual(sources[0]["title"], "Planning")
                self.assertEqual(sources[0]["page"], [2, 3, 4, 5, 6, 7, 8])

    def test_other_questions_keep_the_usual_sources(self):
        for query in (
            "Quelle est la durée de la tâche confiée à Lina Martin ?",
            "Quelles sont les règles de facturation ?",
            "Explique la tâche de Lina Martin",
            "Combien de jours pour REF-27, la tâche de Lina Martin ?",
        ):
            with self.subTest(query=query):
                sources = self._search(query, self._rows(30))

                self.assertFalse(
                    any("T-27\tLina Martin" in source["text"] for source in sources)
                )

    def test_code_ranges_are_written_out_for_list_questions(self):
        from .rag_search import _expand_code_ranges

        self.assertEqual(
            _expand_code_ranges("Lot 2 : REF-08 à REF-11, REF-20 (3 jours)."),
            "Lot 2 : REF-08, REF-09, REF-10, REF-11, REF-20 (3 jours).",
        )
        for unchanged in ("REF-11 à REF-08", "REF-001 à REF-900", "de 3 à 5 jours"):
            self.assertEqual(_expand_code_ranges(unchanged), unchanged)

        rows = self._rows(6)
        rows[1] += " (voir REF-08 à REF-10)"
        rows[4] += " (voir REF-01)"
        text = self._search("Quelles sont les tâches de Omar Diaz ?", rows)[0]["text"]
        self.assertIn("voir REF-08, REF-09, REF-10", text)

    def test_truncated_list_says_how_many_rows_are_missing(self):
        rows = self._rows(120, detail=" avec un compte rendu détaillé" * 8)

        text = self._search("Quelles sont les tâches de Lina Martin ?", rows)[0]["text"]

        kept = sum(line.startswith("T-") for line in text.splitlines())
        self.assertLess(kept, 40)
        self.assertLess(len(text), 6500)
        self.assertIn(f"Liste incomplète : {kept} lignes sur 40", text)


class LLMClientTests(TestCase):
    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "DOCUMENT_LLM_BASE_URL": "https://api.groq.com/openai/v1",
                "DOCUMENT_LLM_API_KEY": "test-llm-key",
                "DOCUMENT_LLM_MODEL": "qwen/qwen3.8-27b",
                "DOCUMENT_LLM_TIMEOUT": "2",
                "QDRANT_URL": "https://qdrant.invalid",
                "QDRANT_API_KEY": "test-qdrant-key",
                "QDRANT_COLLECTION": "assistant-test-collection",
                "RAG_MIN_SCORE": "0.30",
                "RAG_SEARCH_TOP_K": "12",
                "RAG_ID_POOL": "50",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    def _response(self, content="Réponse [1]", finish_reason="stop"):
        from httpx import Response

        return Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": content},
                        "finish_reason": finish_reason,
                    }
                ]
            },
        )

    def test_openai_compatible_request_uses_configured_groq_options(self):
        from rag import llm

        source = {"number": 1, "title": "Guide", "text": "Contenu source."}
        with patch("rag.llm.httpx.post", return_value=self._response()) as post:
            answer, included = llm.generate_answer("Question", [source])

        self.assertEqual(answer, "Réponse [1]")
        self.assertEqual(included, [source])
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-llm-key")
        self.assertEqual(kwargs["headers"]["User-Agent"], "InsightHub")
        self.assertEqual(kwargs["timeout"], 2.0)
        self.assertEqual(kwargs["json"]["temperature"], 0.1)
        self.assertEqual(kwargs["json"]["max_tokens"], 800)
        self.assertEqual(kwargs["json"]["reasoning_effort"], "none")
        self.assertEqual(kwargs["json"]["model"], "qwen/qwen3.8-27b")

    def test_prompt_answers_in_question_language_and_allows_cross_source_answers(self):
        from rag import llm

        scenarios = (
            (
                "What are the user stories in Sprint 3?",
                "Les stories sont US-04 et US-15.",
                "The stories are US-04 and US-15.",
            ),
            (
                "Quelles sont les user stories du Sprint 3 ?",
                "The stories are US-04 and US-15.",
                "Les stories sont US-04 et US-15.",
            ),
        )
        for question, source_text, answer_text in scenarios:
            with self.subTest(question=question), patch(
                "rag.llm.httpx.post",
                return_value=self._response(f"{answer_text} [1]"),
            ) as post:
                answer, _ = llm.generate_answer(
                    question,
                    [
                        {
                            "number": 1,
                            "title": "2.3 Sprint 3",
                            "section": "2.3 Sprint 3",
                            "page": [13],
                            "text": source_text,
                        }
                    ],
                )

            messages = post.call_args.kwargs["json"]["messages"]
            self.assertIn("dans la langue de la question", messages[0]["content"])
            self.assertIn("anglais", messages[0]["content"])
            self.assertIn("croiser plusieurs sources", messages[0]["content"])
            self.assertIn(question, messages[1]["content"])
            self.assertIn("2.3 Sprint 3", messages[1]["content"])
            self.assertTrue(messages[1]["content"].endswith(llm.LANGUAGE_REMINDER))
            self.assertEqual(answer, f"{answer_text} [1]")

    def test_gpt_oss_request_disables_reasoning_in_the_response(self):
        from rag import llm

        with patch.dict(
            os.environ,
            {
                "DOCUMENT_LLM_BASE_URL": "https://api.openai.com/v1",
                "DOCUMENT_LLM_MODEL": "openai/gpt-oss-20b",
            },
        ), patch("rag.llm.httpx.post", return_value=self._response()) as post:
            llm.generate_answer(
                "Question",
                [{"number": 1, "title": "Guide", "text": "Contenu."}],
            )

        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertFalse(payload["include_reasoning"])

    def test_missing_key_timeout_and_rate_limit_raise_sanitized_errors(self):
        import httpx

        from rag import llm

        with patch.dict(os.environ, {"DOCUMENT_LLM_API_KEY": ""}), patch(
            "rag.llm.httpx.post"
        ) as post:
            with self.assertRaises(llm.LLMUnavailable):
                llm.generate_answer("question privée", [])
        post.assert_not_called()

        with patch(
            "rag.llm.httpx.post",
            side_effect=httpx.TimeoutException("test secret"),
        ):
            with self.assertRaises(llm.LLMUnavailable) as timeout_error:
                llm.generate_answer("question privée", [])
        self.assertNotIn("question privée", str(timeout_error.exception))
        self.assertNotIn("test secret", str(timeout_error.exception))

        with patch("rag.llm.httpx.post", return_value=httpx.Response(429)):
            with self.assertRaises(llm.LLMUnavailable):
                llm.generate_answer("Question", [])
        with patch("rag.llm.httpx.post", return_value=httpx.Response(503)):
            with self.assertRaises(llm.LLMUnavailable):
                llm.generate_answer("Question", [])
        with patch(
            "rag.llm.httpx.post",
            return_value=httpx.Response(
                200,
                json={"choices": [{"message": {"content": "  "}}]},
            ),
        ):
            with self.assertRaises(llm.LLMUnavailable):
                llm.generate_answer("Question", [])

    def test_pii_is_masked_in_request_and_restored_in_answer(self):
        from rag import llm

        email = "personne@example.test"
        phone = "+216 55 123 456"
        second_phone = "06 12 34 56 78"
        completion = (
            "Contactez [EMAIL_1], [TEL_1] ou [TEL_2]. Le 2026-12-26, "
            "le montant est 1 250 TND et l'identifiant US-24."
        )
        with patch("rag.llm.httpx.post", return_value=self._response(completion)) as post:
            answer, _ = llm.generate_answer(
                (
                    f"Contact : {email}, {phone}, {second_phone}; "
                    "date 2026-12-26; US-24."
                ),
                [
                    {
                        "number": 1,
                        "title": "Guide",
                        "text": (
                            f"Contact : {email}, {phone}, {second_phone}; "
                            "montant 1 250 TND."
                        ),
                    }
                ],
            )

        submitted = post.call_args.kwargs["json"]["messages"][1]["content"]
        self.assertNotIn(email, submitted)
        self.assertNotIn(phone, submitted)
        self.assertNotIn(second_phone, submitted)
        self.assertIn("[EMAIL_1]", submitted)
        self.assertIn("[TEL_1]", submitted)
        self.assertIn("[TEL_2]", submitted)
        self.assertIn("2026-12-26", submitted)
        self.assertIn("US-24", submitted)
        self.assertIn(email, answer)
        self.assertIn(phone, answer)
        self.assertIn(second_phone, answer)
        self.assertIn("2026-12-26", answer)
        self.assertIn("1 250 TND", answer)
        self.assertIn("US-24", answer)

    def test_phone_masking_preserves_number_sequences_amounts_dates_and_ip_addresses(
        self,
    ):
        from rag.llm import mask_sensitive_data

        safe_values = (
            "74 148 123 345",
            "2020 2021 2022",
            "12 500 000 habitants",
            "192.168.1.1",
            "2026-12-26",
            "1 250 TND",
        )
        masked, replacements = mask_sensitive_data("; ".join(safe_values))
        self.assertEqual(replacements, {})
        for value in safe_values:
            self.assertIn(value, masked)

        phones = (
            "+216 55 123 456",
            "55 123 456",
            "55123456",
            "06 12 34 56 78",
            "tél : 74 148 123 345",
        )
        masked, replacements = mask_sensitive_data("; ".join(phones))
        self.assertEqual(len(replacements), len(phones))
        for phone in phones:
            self.assertNotIn(phone, masked)

    def test_only_safe_source_fields_are_sent_to_the_llm(self):
        from rag import llm

        source = {
            "number": 1,
            "title": "Guide",
            "section": "Chapitre 2",
            "page": [2, 3],
            "text": "Contenu source.",
            "link": "/documents/27/telecharger/",
            "url": "https://example.invalid/document",
            "document_id": 27,
        }
        with patch("rag.llm.httpx.post", return_value=self._response()) as post:
            _, included_sources = llm.generate_answer("Question", [source])

        self.assertEqual(included_sources, [source])
        user_message = post.call_args.kwargs["json"]["messages"][1]["content"]
        self.assertIn('"section":"Chapitre 2"', user_message)
        self.assertIn('"text":"Contenu source."', user_message)
        for private_field in ("link", "url", "document_id"):
            self.assertNotIn(f'"{private_field}"', user_message)

    def test_length_finish_reason_adds_visible_incomplete_warning(self):
        from rag import llm

        with patch(
            "rag.llm.httpx.post",
            return_value=self._response(
                "Réponse coupée [1]",
                finish_reason="length",
            ),
        ):
            answer, _ = llm.generate_answer(
                "Question",
                [{"number": 1, "title": "Guide", "text": "Contenu."}],
            )

        self.assertIn("Réponse incomplète", answer)
        self.assertIn("Réponse coupée [1]", answer)

    def test_http_errors_log_only_status_and_grouped_citations_are_filtered(self):
        import httpx

        from rag import llm

        source = {
            "number": 1,
            "title": "Guide",
            "text": "Contenu privé du passage.",
        }
        with patch("rag.llm.httpx.post", return_value=httpx.Response(429)):
            with self.assertLogs("rag.llm", level="WARNING") as rate_limit_logs:
                with self.assertRaises(llm.LLMUnavailable) as error:
                    llm.generate_answer("Question privée", [source])
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(
            str(error.exception),
            "Quota atteint, réessayez dans une minute",
        )
        self.assertIn("http_status=429", "\n".join(rate_limit_logs.output))
        for private_value in ("Question privée", "Contenu privé", "test-llm-key"):
            self.assertNotIn(private_value, "\n".join(rate_limit_logs.output))

        self.assertEqual(
            llm.keep_valid_citations(
                "Réponse [1, 9] et [8, 9].",
                [source],
            ),
            "Réponse [1] et.",
        )

    def test_http_status_and_timeout_logs_exclude_request_content(self):
        import httpx

        from rag import llm

        for status_code in (401, 503):
            with self.subTest(status_code=status_code), patch(
                "rag.llm.httpx.post",
                return_value=httpx.Response(status_code),
            ):
                with self.assertLogs("rag.llm", level="WARNING") as logs:
                    with self.assertRaises(llm.LLMUnavailable):
                        llm.generate_answer(
                            "question privée",
                            [{"number": 1, "text": "passage privé"}],
                        )
                output = "\n".join(logs.output)
                self.assertIn(f"http_status={status_code}", output)
                self.assertNotIn("question privée", output)
                self.assertNotIn("passage privé", output)
                self.assertNotIn("test-llm-key", output)

        with patch(
            "rag.llm.httpx.post",
            side_effect=httpx.TimeoutException("transport secret"),
        ):
            with self.assertLogs("rag.llm", level="WARNING") as timeout_logs:
                with self.assertRaises(llm.LLMUnavailable):
                    llm.generate_answer(
                        "question privée",
                        [{"number": 1, "text": "passage privé"}],
                    )
        timeout_output = "\n".join(timeout_logs.output)
        self.assertIn("error_type=timeout", timeout_output)
        self.assertNotIn("question privée", timeout_output)
        self.assertNotIn("passage privé", timeout_output)
        self.assertNotIn("transport secret", timeout_output)

    def test_request_budget_drops_last_sources_and_invalid_citations_are_removed(self):
        from rag import llm

        sources = [
            {"number": index, "title": f"Source {index}", "text": "x" * 7000}
            for index in (1, 2, 3)
        ]
        with patch("rag.llm.httpx.post", return_value=self._response("Réponse [1] [3]")) as post:
            answer, included = llm.generate_answer("Question", sources)

        self.assertLess(len(included), len(sources))
        self.assertNotIn('"number":3', post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertEqual(llm.keep_valid_citations(answer, included), "Réponse [1]")

    def test_rewrite_question_sends_masked_history_and_returns_one_question(self):
        from httpx import Response
        from rag import llm

        history = [{"question": "Qui contacter ?", "answer": "ada@example.test [1]"}]

        def rewrite(content):
            with patch(
                "rag.llm.httpx.post",
                return_value=Response(
                    200, json={"choices": [{"message": {"content": content}}]}
                ),
            ) as post:
                return llm.rewrite_question("Et son rôle ?", history), post

        question, post = rewrite('"Quel est le rôle de [EMAIL_1] ?"')
        payload = post.call_args.kwargs["json"]
        submitted = payload["messages"][1]["content"]

        self.assertEqual(question, "Quel est le rôle de ada@example.test ?")
        self.assertNotIn("ada@example.test", submitted)
        self.assertIn("Et son rôle ?", submitted)
        self.assertLessEqual(payload["max_tokens"], 200)
        for unusable in ("x" * 501, "Une réponse.\n\nSur plusieurs lignes."):
            self.assertEqual(rewrite(unusable)[0], "Et son rôle ?")


class RagChunkerTests(TestCase):
    def test_table_rows_stay_atomic_and_repeat_headers_across_chunks_and_pages(self):
        from rag.chunker import chunk_text

        header = "Record\tDescription\tAmount"
        rows = (
            "INV-01\tInspection service and maintenance\t120 TND",
            "INV-02\tReplacement parts and delivery\t240 TND",
            "INV-03\tQuarterly equipment review\t360 TND",
            "INV-04\tAdditional materials and support\t480 TND",
        )
        chunks = chunk_text(
            f"{header}\n{rows[0]}\n{rows[1]}\f{rows[2]}\n{rows[3]}",
            {"source": "sample.txt", "page_count": 2},
            chunk_size=78,
            chunk_overlap=0,
        )

        for row in rows:
            with self.subTest(row=row):
                matching = [chunk for chunk in chunks if row in chunk["text"]]
                self.assertEqual(len(matching), 1)
                self.assertIn(header, matching[0]["text"])
        self.assertTrue(
            any(
                chunk["metadata"].get("page") == 2 and rows[2] in chunk["text"]
                for chunk in chunks
            )
        )

    def test_detects_named_markdown_and_numbered_headings_without_inventing_sections(self):
        from rag.chunker import chunk_text

        samples = (
            (
                "Article 5 : Responsabilité\nLe règlement expose la responsabilité.",
                "Article 5 : Responsabilité",
            ),
            (
                "Chapitre 2\nLe cours présente les notions fondamentales.",
                "Chapitre 2",
            ),
            (
                "## Procédure de validation\nLes étapes sont détaillées ici.",
                "Procédure de validation",
            ),
            (
                "3. Definition of Done\nLes critères de fin sont décrits ici.",
                "3. Definition of Done",
            ),
            (
                "Partie II : Responsabilités\nLes règles sont détaillées ici.",
                "Partie II : Responsabilités",
            ),
            (
                "Annexe A : Références\nLes documents associés sont listés ici.",
                "Annexe A : Références",
            ),
        )
        for text, expected_section in samples:
            with self.subTest(expected_section=expected_section):
                chunks = chunk_text(text, {"source": "document.txt"})
                self.assertEqual(chunks[0]["metadata"]["section"], expected_section)

        plain = chunk_text(
            "Texte sans titre identifié, suffisamment long pour être indexé.",
            {"source": "plain.txt"},
        )
        self.assertNotIn("section", plain[0]["metadata"])

    def test_numbered_lists_tables_page_numbers_and_repeated_headers_are_not_sections(self):
        from rag.chunker import chunk_text

        text = (
            "# Rapport général\n\n"
            "1. Première tâche\n2. Deuxième tâche\n\n"
            "4. Tâche isolée\nUne explication de la tâche suit.\n\n"
            "| Article 5 | Valeur |\n| --- | --- |\n"
            "3\nContenu conservé."
            "\f# Rapport général\n\nSuite du document suffisamment longue."
        )
        chunks = chunk_text(
            text,
            {"source": "report.pdf", "page_count": 2},
            chunk_size=200,
            chunk_overlap=20,
        )

        self.assertTrue(chunks)
        self.assertTrue(all("section" not in chunk["metadata"] for chunk in chunks))

    def test_pdf_font_styled_headings_remain_active_until_the_next_heading(self):
        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            path = Path(directory) / "course.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 760, "Le texte introductif est suffisamment détaillé.")
            pdf.setFont("Helvetica-Bold", 17)
            pdf.drawString(40, 720, "Concepts fondamentaux")
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 700, "Le chapitre explique les concepts principaux.")
            pdf.showPage()
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 760, "La suite du texte reste dans la section précédente.")
            pdf.setFont("Helvetica-Bold", 17)
            pdf.drawString(40, 720, "Exercices pratiques")
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 700, "Les exercices concluent le cours.")
            pdf.save()

            extracted = extract_text(path)
            chunks = chunk_text(
                extracted["text"],
                extracted["metadata"],
                chunk_size=200,
                chunk_overlap=20,
            )

        sections_by_page = {
            chunk["metadata"]["page"]: chunk["metadata"].get("section")
            for chunk in chunks
        }
        self.assertEqual(sections_by_page[1], "Concepts fondamentaux")
        self.assertEqual(sections_by_page[2], "Exercices pratiques")
        continuation = next(
            chunk for chunk in chunks if "La suite du texte" in chunk["text"]
        )
        self.assertEqual(
            continuation["metadata"]["section"],
            "Concepts fondamentaux",
        )

    def test_markdown_subheading_keeps_its_numbered_parent_section(self):
        from rag.chunker import chunk_text

        chunks = chunk_text(
            "2.3 Sprint 3 : Plan\n"
            "L'objectif de cette section décrit la livraison.\n"
            "## Livrables\n"
            "Stories : US-04, US-15 et US-19.",
            {"source": "planning.md"},
            chunk_size=200,
            chunk_overlap=20,
        )

        self.assertEqual(
            [chunk["metadata"]["section"] for chunk in chunks],
            [
                "2.3 Sprint 3 : Plan",
                "2.3 Sprint 3 : Plan > Livrables",
            ],
        )
        self.assertIn(
            "2.3 Sprint 3 : Plan > Livrables",
            chunks[1]["text"],
        )

    def test_pdf_font_size_levels_build_parent_and_subsection_path(self):
        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            path = Path(directory) / "nested-headings.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 780, "Introduction suffisamment longue.")
            pdf.setFont("Helvetica-Bold", 18)
            pdf.drawString(40, 750, "Objectif général")
            pdf.setFont("Helvetica-Bold", 14)
            pdf.drawString(40, 725, "Livrables")
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 700, "Les livrables du chapitre sont listés.")
            pdf.save()

            extracted = extract_text(path)
            chunks = chunk_text(
                extracted["text"],
                extracted["metadata"],
                chunk_size=200,
                chunk_overlap=20,
            )

        target = next(
            chunk for chunk in chunks if "Les livrables du chapitre" in chunk["text"]
        )
        self.assertEqual(
            target["metadata"]["section"],
            "Objectif général > Livrables",
        )

    def test_bold_labels_stay_in_their_pdf_sections_and_context_is_sent_to_llm(
        self,
    ):
        from httpx import Response

        from DocumentApp.rag_search import context_sources
        from rag import llm
        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        pages = (
            (
                "2.2 Sprint 2 : Plan",
                "Stories : US-14 et US-21.",
                "Livrables de fin de sprint : modules métier.",
            ),
            (
                "2.3 Sprint 3 : Plan",
                "Stories : US-04, US-15 et US-19.",
                "Livrables de fin de sprint : version finale.",
            ),
            (
                "Article 5 : Responsabilité",
                "Objet : préciser les responsabilités.",
                "Sanctions : appliquer les mesures prévues.",
            ),
            (
                "Chapitre 2 : Définitions",
                "Définition : une notion du cours.",
                "Exemples : deux cas pratiques.",
            ),
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "headings.pdf"
            pdf = canvas.Canvas(str(path))
            for heading, first_label, second_label in pages:
                pdf.setFont("Helvetica-Bold", 17)
                pdf.drawString(40, 760, heading)
                pdf.setFont("Helvetica-Bold", 10)
                pdf.drawString(40, 730, first_label)
                pdf.drawString(40, 710, second_label)
                pdf.showPage()
            pdf.save()

            extracted = extract_text(path)
            chunks = chunk_text(
                extracted["text"],
                extracted["metadata"],
                chunk_size=400,
                chunk_overlap=40,
            )

        payloads = []
        for index, chunk in enumerate(chunks):
            payloads.append(
                {
                    "document_id": 27,
                    "chunk_index": index,
                    "section": chunk["metadata"]["section"],
                    "page": chunk["metadata"]["page"],
                    "text": f"Guide\n\n{chunk['text']}",
                }
            )
        self.assertEqual(
            [chunk["metadata"]["section"] for chunk in chunks],
            [page[0] for page in pages],
        )
        for label in (
            "Stories :",
            "Livrables de fin de sprint :",
            "Objet :",
            "Sanctions :",
            "Définition :",
            "Exemples :",
        ):
            self.assertNotIn(label, [chunk["metadata"]["section"] for chunk in chunks])

        with patch(
            "DocumentApp.rag_search.qdrant_admin.document_chunks",
            return_value=payloads,
        ), patch.dict(
            os.environ,
            {
                "DOCUMENT_LLM_BASE_URL": "https://api.groq.com/openai/v1",
                "DOCUMENT_LLM_API_KEY": "test-llm-key",
                "DOCUMENT_LLM_MODEL": "qwen/qwen3.8-27b",
                "DOCUMENT_LLM_TIMEOUT": "2",
                "QDRANT_URL": "https://qdrant.invalid",
                "QDRANT_API_KEY": "test-qdrant-key",
                "QDRANT_COLLECTION": "assistant-test-collection",
                "RAG_MIN_SCORE": "0.30",
                "RAG_SEARCH_TOP_K": "12",
                "RAG_ID_POOL": "50",
                "RAG_ID_BOOST": "0.15",
                "RAG_ID_PENALTY": "0.15",
            },
        ), patch(
            "rag.llm.httpx.post",
            return_value=Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": "Réponse courte [1]."},
                            "finish_reason": "stop",
                        }
                    ]
                },
            ),
        ) as post:
            for index, (expected_labels, other_labels) in enumerate(
                (
                    ((pages[0][1], pages[0][2]), (pages[1][1], pages[1][2])),
                    ((pages[1][1], pages[1][2]), (pages[0][1], pages[0][2])),
                    ((pages[2][1], pages[2][2]), (pages[3][1], pages[3][2])),
                    ((pages[3][1], pages[3][2]), (pages[2][1], pages[2][2])),
                )
            ):
                chunk = chunks[index]
                candidate = {
                    "document_id": 27,
                    "chunk_index": index,
                    "title": "Guide",
                    "url": "/documents/27/telecharger/",
                    "section": chunk["metadata"]["section"],
                    "page": chunk["metadata"]["page"],
                    "text": payloads[index]["text"],
                }
                sources = context_sources([candidate])
                llm.generate_answer("Question de test", sources)
                request_message = post.call_args.kwargs["json"]["messages"][1]["content"]
                for expected_content in expected_labels:
                    self.assertIn(expected_content, request_message)
                for other_content in other_labels:
                    self.assertNotIn(other_content, request_message)

    def test_pdf_table_row_that_looks_like_a_heading_is_not_marked_as_one(self):
        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            path = Path(directory) / "table.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.setFont("Helvetica", 11)
            pdf.drawString(40, 760, "Une introduction générale.")
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(40, 720, "Article 5")
            pdf.setFont("Helvetica", 10)
            pdf.drawString(300, 720, "Valeur du tableau")
            pdf.setFont("Helvetica-Bold", 17)
            pdf.drawString(40, 680, "Règle principale")
            pdf.setFont("Helvetica", 11)
            pdf.drawString(40, 660, "Description suffisamment longue pour indexation.")
            pdf.save()

            extracted = extract_text(path)
            chunks = chunk_text(extracted["text"], extracted["metadata"])

        self.assertIn("Article 5\tValeur du tableau", extracted["text"])
        article_chunks = [
            chunk
            for chunk in chunks
            if "Article 5" in chunk["text"]
        ]
        self.assertEqual(len(article_chunks), 1)
        self.assertNotEqual(article_chunks[0]["metadata"].get("section"), "Article 5")

    def test_pdf_multiline_cell_is_rejoined_into_its_complete_table_row(self):
        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            path = Path(directory) / "multiline-table.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.setFont("Helvetica", 10)
            pdf.drawString(40, 760, "Record")
            pdf.drawString(200, 760, "Description")
            pdf.drawString(350, 760, "Amount")
            pdf.drawString(40, 720, "REF-01")
            pdf.drawString(200, 720, "Service and support")
            pdf.drawString(200, 708, "continued on another line")
            pdf.drawString(350, 720, "120 TND")
            pdf.drawString(40, 670, "REF-02")
            pdf.drawString(200, 670, "Replacement parts")
            pdf.drawString(350, 670, "240 TND")
            pdf.save()

            extracted = extract_text(path)
            chunks = chunk_text(
                extracted["text"],
                extracted["metadata"],
                chunk_size=110,
                chunk_overlap=0,
            )

        complete_row = (
            "REF-01\tService and support continued on another line\t120 TND"
        )
        self.assertIn(complete_row, extracted["text"])
        row_chunks = [chunk for chunk in chunks if complete_row in chunk["text"]]
        self.assertEqual(len(row_chunks), 1)
        self.assertIn("Record\tDescription\tAmount", row_chunks[0]["text"])
        self.assertTrue(
            any(
                "REF-02\tReplacement parts\t240 TND" in chunk["text"]
                for chunk in chunks
            )
        )

    def test_docx_and_html_table_cells_are_preserved_without_creating_headings(self):
        from docx import Document as WordDocument

        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            docx_path = Path(directory) / "table.docx"
            document = WordDocument()
            document.add_paragraph("Introduction au règlement.")
            cells = document.add_table(rows=1, cols=2).rows[0].cells
            cells[0].text = "Article 5"
            cells[1].text = "Valeur du tableau"
            document.save(docx_path)

            html_path = Path(directory) / "table.html"
            html_path.write_text(
                "<p>Introduction au règlement.</p>"
                "<table><tr><td>Article 5</td><td>Valeur du tableau</td></tr></table>",
                encoding="utf-8",
            )

            for path in (docx_path, html_path):
                with self.subTest(file_type=path.suffix):
                    extracted = extract_text(path)
                    chunks = chunk_text(extracted["text"], extracted["metadata"])
                    self.assertIn("Article 5\tValeur du tableau", extracted["text"])
                    self.assertTrue(
                        all(
                            chunk["metadata"].get("section") != "Article 5"
                            for chunk in chunks
                        )
                    )

    def test_docx_multiline_cell_stays_in_one_table_row_chunk(self):
        from docx import Document as WordDocument

        from rag.chunker import chunk_text
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            path = Path(directory) / "multiline-cell.docx"
            document = WordDocument()
            table = document.add_table(rows=2, cols=2)
            table.rows[0].cells[0].text = "Record"
            table.rows[0].cells[1].text = "Description"
            table.rows[1].cells[0].text = "REF-01"
            table.rows[1].cells[1].text = "First line\ncontinued line"
            document.save(path)

            extracted = extract_text(path)
            chunks = chunk_text(
                extracted["text"],
                extracted["metadata"],
                chunk_size=25,
                chunk_overlap=0,
            )

        complete_row = "REF-01\tFirst line continued line"
        self.assertIn(complete_row, extracted["text"])
        self.assertTrue(any(complete_row in chunk["text"] for chunk in chunks))
        self.assertTrue(
            any(
                "Record\tDescription" in chunk["text"]
                and complete_row in chunk["text"]
                for chunk in chunks
            )
        )


class RagRuledTableTests(TestCase):
    """Tables drawn with borders are read cell by cell, whatever the document."""

    COLUMNS = (50, 95, 215, 430, 480, 530)
    EXPECTED_ROWS = [
        "ID\tService\tDescription\tPrio\tPts",
        "REF-60\tAtelier nord : Lina Martin\t"
        "Contrôler les machines avant chaque mise en service.\tM\t8",
        "REF-61\tAtelier sud : Omar Diaz\tArchiver les fiches de contrôle.\tS\t3",
    ]

    def _extract(self, draw) -> dict[str, Any]:
        from rag.extractor import extract_text

        with TemporaryDirectory() as directory:
            path = Path(directory) / "ruled.pdf"
            pdf = canvas.Canvas(str(path))
            pdf.setFont("Helvetica", 10)
            draw(pdf)
            pdf.save()
            return extract_text(path)

    def _draw_table(self, pdf, rows, *, top=700, columns=None, filled=False) -> None:
        """Draw rows of cells; each cell is a list of already wrapped lines."""
        columns = columns or self.COLUMNS
        borders = [top]
        for row in rows:
            borders.append(borders[-1] - 14 * max(len(cell) for cell in row) - 8)
        # Column by column, so the file order differs from the reading order.
        for column in range(len(columns) - 1):
            for row, row_top in zip(rows, borders):
                for index, line in enumerate(row[column]):
                    pdf.drawString(
                        columns[column] + 4, row_top - 14 * (index + 1), line
                    )
        if filled:
            for y in borders:
                pdf.rect(columns[0], y, columns[-1] - columns[0], 0.75, 0, 1)
            for x in columns:
                pdf.rect(x, borders[-1], 0.75, top - borders[-1], 0, 1)
        else:
            pdf.grid(list(columns), borders)

    def _stock_rows(self):
        return [
            [["ID"], ["Service"], ["Description"], ["Prio"], ["Pts"]],
            [
                ["REF-", "60"],
                ["Atelier nord :", "Lina Martin"],
                ["Contrôler les machines", "avant chaque mise en", "service."],
                ["M"],
                ["8"],
            ],
            [
                ["REF-", "61"],
                ["Atelier sud :", "Omar Diaz"],
                ["Archiver les fiches", "de contrôle."],
                ["S"],
                ["3"],
            ],
        ]

    def test_multiline_cells_become_one_row_in_page_order(self):
        for filled in (False, True):
            with self.subTest(filled=filled):

                def draw(pdf):
                    pdf.drawString(50, 760, "Texte avant le tableau.")
                    self._draw_table(pdf, self._stock_rows(), filled=filled)
                    pdf.drawString(50, 500, "Texte après le tableau.")

                lines = [
                    line for line in self._extract(draw)["text"].splitlines() if line
                ]

                self.assertEqual(
                    lines,
                    [
                        "Texte avant le tableau.",
                        *self.EXPECTED_ROWS,
                        "Texte après le tableau.",
                    ],
                )

    def test_table_stays_above_the_heading_printed_below_it(self):
        def draw(pdf):
            pdf.drawString(48, 500, "2.1 Partie suivante")
            self._draw_table(pdf, self._stock_rows())

        lines = [line for line in self._extract(draw)["text"].splitlines() if line]

        self.assertEqual(lines, [*self.EXPECTED_ROWS, "2.1 Partie suivante"])

    def test_chunks_keep_code_owner_and_values_of_a_row_together(self):
        from rag.chunker import chunk_text

        extracted = self._extract(
            lambda pdf: self._draw_table(pdf, self._stock_rows())
        )
        chunks = chunk_text(
            extracted["text"], extracted["metadata"], chunk_size=150, chunk_overlap=20
        )

        for row in self.EXPECTED_ROWS[1:]:
            self.assertTrue(
                any(
                    self.EXPECTED_ROWS[0] in chunk["text"] and row in chunk["text"]
                    for chunk in chunks
                )
            )

    def test_empty_and_merged_cells_keep_columns_aligned(self):
        def draw(pdf):
            pdf.grid([50, 150, 250], [700, 680])
            pdf.grid([150, 250, 350], [700, 680, 660, 640])
            pdf.lines([(50, 640, 150, 640), (50, 680, 50, 640)])
            for x, y, value in (
                (54, 686, "Pôle"), (154, 686, "Nom"), (254, 686, "Note"),
                (54, 666, "Achats"), (154, 666, "Ada"), (254, 666, "12"),
                (154, 646, "Bob"),
            ):
                pdf.drawString(x, y, value)

        self.assertEqual(
            self._extract(draw)["text"].splitlines(),
            ["Pôle\tNom\tNote", "Achats\tAda\t12", "Achats\tBob\t-"],
        )

    def test_wrapped_words_and_compound_codes(self):
        rows = [
            [["Code"], ["Texte"]],
            [["AB-", "12"], ["une infor-", "mation utile"]],
        ]
        text = self._extract(
            lambda pdf: self._draw_table(pdf, rows, columns=(50, 150, 350))
        )["text"]

        self.assertIn("AB-12\tune information utile", text)

    def test_frames_and_empty_grids_are_not_tables(self):
        def draw(pdf):
            pdf.rect(40, 600, 400, 150)
            pdf.drawString(50, 720, "Un paragraphe encadré.")
            pdf.grid([50, 100, 150], [500, 450, 400])

        self.assertEqual(self._extract(draw)["text"].strip(), "Un paragraphe encadré.")

    def test_table_detection_failure_keeps_page_text(self):
        with patch(
            "rag.extractor._ruled_tables", side_effect=RuntimeError("illisible")
        ), self.assertLogs("rag.extractor", level="WARNING"):
            text = self._extract(
                lambda pdf: pdf.drawString(50, 700, "Contenu conservé.")
            )["text"]

        self.assertIn("Contenu conservé.", text)


class AssistantChatTests(TestCase):
    def setUp(self):
        environment = patch.dict(
            os.environ,
            {
                "DOCUMENT_LLM_BASE_URL": "https://api.groq.com/openai/v1",
                "DOCUMENT_LLM_API_KEY": "test-llm-key",
                "DOCUMENT_LLM_MODEL": "qwen/qwen3.8-27b",
                "DOCUMENT_LLM_TIMEOUT": "2",
                "QDRANT_URL": "https://qdrant.invalid",
                "QDRANT_API_KEY": "test-qdrant-key",
                "QDRANT_COLLECTION": "assistant-test-collection",
                "RAG_MIN_SCORE": "0.30",
                "RAG_SEARCH_TOP_K": "12",
                "RAG_ID_POOL": "50",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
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

    def _ask(self, **body):
        return self.client.post(
            self.ask_url, data=json.dumps(body), content_type="application/json"
        )

    def test_follow_up_question_is_searched_with_its_conversation_context(self):
        source = {"number": 1, "title": "Guide", "page": [2], "text": "Lot 2 : REF-08."}
        history = [
            {"question": f"Question {number}", "answer": "r" * 5000}
            for number in range(5)
        ]
        with patch(
            "DocumentApp.assistant_views.llm.rewrite_question",
            return_value="Quelles tâches sont dans le lot 2 ?",
        ) as rewrite, patch(
            "DocumentApp.assistant_views.rag_search.search_documents",
            return_value={"status": "ok", "documents": [], "sources": [source]},
        ) as search, patch(
            "DocumentApp.assistant_views.llm.generate_answer",
            return_value=("REF-08 [1].", [source]),
        ) as generate:
            response = self._ask(question="Et dans le lot 2 ?", history=history)

        question, sent_history = rewrite.call_args.args
        self.assertEqual(question, "Et dans le lot 2 ?")
        self.assertEqual(
            [item["question"] for item in sent_history],
            ["Question 2", "Question 3", "Question 4"],
        )
        self.assertTrue(all(len(item["answer"]) <= 600 for item in sent_history))
        search.assert_called_once_with(
            "Quelles tâches sont dans le lot 2 ?", include_sources=True
        )
        self.assertEqual(
            generate.call_args.args[0], "Quelles tâches sont dans le lot 2 ?"
        )
        self.assertEqual(
            response.json()["question"], "Quelles tâches sont dans le lot 2 ?"
        )

    def test_first_question_is_not_rewritten_and_rewrite_failure_is_harmless(self):
        from rag.llm import LLMUnavailable

        for history, calls in (([], 0), ([{"question": "Q", "answer": "R"}], 1)):
            with self.subTest(history=history), patch(
                "DocumentApp.assistant_views.llm.rewrite_question",
                side_effect=LLMUnavailable("indisponible"),
            ) as rewrite, patch(
                "DocumentApp.assistant_views.rag_search.search_documents",
                return_value={"status": "empty", "sources": []},
            ) as search:
                response = self._ask(question="Et après ?", history=history)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(rewrite.call_count, calls)
                search.assert_called_once_with("Et après ?", include_sources=True)

    def test_invalid_history_is_rejected_before_any_search(self):
        for history in ("texte", {"question": "Q"}, ["Q"], [{"question": 3, "answer": ""}]):
            with self.subTest(history=history), patch(
                "DocumentApp.assistant_views.rag_search.search_documents"
            ) as search:
                response = self._ask(question="Question", history=history)

                self.assertEqual(response.status_code, 400)
                search.assert_not_called()

    def _ask_and_get_conversation(self, *questions):
        source = {"number": 1, "title": "Guide", "page": [2], "text": "Texte " * 500}
        result = {"documents": [{"title": "Guide", "passages": []}]}
        with patch(
            "DocumentApp.assistant_views.rag_search.search_documents",
            side_effect=lambda *args, **kwargs: {
                **result, "status": "ok", "sources": [dict(source)]
            },
        ), patch(
            "DocumentApp.assistant_views.llm.generate_answer",
            side_effect=lambda question, sources: ("Réponse simulée.", sources),
        ), patch(
            "DocumentApp.assistant_views._rate_limit_exceeded", return_value=False
        ):
            for question in questions:
                response = self._ask(question=question)
                self.assertEqual(response.status_code, 200)
                self.assertIn("text", response.json()["sources"][0])
        return self._conversation()

    def _conversation(self, page="assistant"):
        response = self.client.get(reverse(f"DocumentApp:{page}"))
        self.assertContains(response, 'id="dochub-conversation"')
        return response.context["conversation"]

    def test_conversation_is_kept_on_every_page_until_logout(self):
        conversation = self._ask_and_get_conversation("Un ?", "Deux </script> ?")

        self.assertEqual(
            [item["question"] for item in conversation], ["Un ?", "Deux </script> ?"]
        )
        self.assertEqual(conversation[0]["result"]["answer"], "Réponse simulée.")
        self.assertNotIn("text", conversation[0]["result"]["sources"][0])
        self.assertEqual(self._conversation("liste"), conversation)
        self.assertNotContains(
            self.client.get(reverse("DocumentApp:assistant")), "Deux </script>"
        )

        self.client.post(reverse("users:logout"))
        self.client.force_login(self.user)
        self.assertEqual(self._conversation(), [])

    def test_conversation_keeps_only_the_last_exchanges(self):
        conversation = self._ask_and_get_conversation(
            *(f"Question {number}" for number in range(22))
        )

        self.assertEqual(len(conversation), 20)
        self.assertEqual(conversation[0]["question"], "Question 2")

    def test_new_conversation_erases_the_saved_one(self):
        self._ask_and_get_conversation("Un ?")
        url = reverse("DocumentApp:assistant_reset")

        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(len(self._conversation()), 1)
        self.assertEqual(self.client.post(url).status_code, 200)
        self.assertEqual(self._conversation(), [])

    def test_failed_question_is_not_saved(self):
        with patch(
            "DocumentApp.assistant_views.rag_search.search_documents",
            side_effect=ValueError("Qdrant indisponible"),
        ):
            self.assertEqual(self._ask(question="Un ?").status_code, 503)

        self.assertEqual(self._conversation(), [])

    def test_chat_page_offers_a_new_conversation(self):
        response = self.client.get(reverse("DocumentApp:assistant"))

        self.assertContains(response, "Nouvelle conversation")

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
        self.assertFalse(response.json()["generated"])
        search.assert_called_once_with(
            "Question non journalisée",
            include_sources=True,
        )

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

        with patch(
            "DocumentApp.assistant_views.llm.generate_answer"
        ) as generate:
            response = self.client.post(
                self.ask_url,
                data=json.dumps({"question": "Question sans résultat"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["answer"])
        self.assertEqual(response.json()["sections"], [])
        self.assertFalse(response.json()["generated"])
        generate.assert_not_called()

    @patch("DocumentApp.assistant_views.llm.generate_answer")
    @patch("DocumentApp.assistant_views.rag_search.search_documents")
    def test_ask_generates_answer_with_valid_numbered_sources(self, search, generate):
        source = {
            "number": 1,
            "title": "Guide",
            "section": "Sprint 3",
            "page": [2, 3],
            "link": "/documents/27/telecharger/",
            "text": "Stories : US-24.",
        }
        search_result = {
            "status": "ok",
            "summary": "Un passage trouvé.",
            "documents": [],
            "answer": {"text": "Extrait existant."},
            "sections": [],
            "sources": [source],
        }
        search.return_value = search_result
        generate.return_value = ("Les stories sont US-24 [1] [9].", [source])

        response = self.client.post(
            self.ask_url,
            data=json.dumps({"question": "Quelles stories du Sprint 3 ?"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["answer"],
            "Les stories sont US-24 [1].",
        )
        self.assertEqual(response.json()["sources"], [source])
        self.assertTrue(response.json()["generated"])
        generate.assert_called_once_with(
            "Quelles stories du Sprint 3 ?",
            [source],
        )

    def test_llm_unavailable_returns_existing_excerpts_with_warning(
        self,
    ):
        from rag.llm import LLMUnavailable

        fallback_answer = {
            "document_id": 27,
            "title": "Guide",
            "text": "Extrait existant.",
            "url": "/documents/27/telecharger/",
        }
        search_result = {
            "status": "ok",
            "summary": "Un passage trouvé.",
            "documents": [],
            "answer": fallback_answer,
            "sections": [],
            "sources": [
                {
                    "number": 1,
                    "title": "Guide",
                    "section": "Sprint 3",
                    "page": [2],
                    "link": "/documents/27/telecharger/",
                    "text": "Stories : US-24.",
                }
            ],
        }

        with patch(
            "DocumentApp.assistant_views.rag_search.search_documents",
            return_value=search_result,
        ), patch(
            "DocumentApp.assistant_views.llm.generate_answer",
            side_effect=LLMUnavailable("service secret"),
        ) as generate:
            response = self.client.post(
                self.ask_url,
                data=json.dumps({"question": "Quelles stories du Sprint 3 ?"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["answer"], fallback_answer)
        self.assertFalse(response.json()["generated"])
        self.assertIn("génération IA est indisponible", response.json()["warning"])
        generate.assert_called_once()

    def test_rate_limit_fallback_shows_quota_warning_with_retrieved_excerpts(self):
        from rag.llm import LLMUnavailable

        fallback_answer = {
            "document_id": 27,
            "title": "Guide",
            "text": "Extrait conservé.",
            "url": "/documents/27/telecharger/",
        }
        search_result = {
            "status": "ok",
            "summary": "Un passage trouvé.",
            "documents": [],
            "answer": fallback_answer,
            "sections": [],
            "sources": [
                {
                    "number": 1,
                    "title": "Guide",
                    "section": "Sprint 3",
                    "page": [13],
                    "link": "/documents/27/telecharger/",
                    "text": "Stories : US-04.",
                }
            ],
        }
        with patch(
            "DocumentApp.assistant_views.rag_search.search_documents",
            return_value=search_result,
        ), patch(
            "DocumentApp.assistant_views.llm.generate_answer",
            side_effect=LLMUnavailable(
                "Quota atteint, réessayez dans une minute",
                status_code=429,
            ),
        ):
            response = self.client.post(
                self.ask_url,
                data=json.dumps({"question": "Quelles stories du Sprint 3 ?"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["generated"])
        self.assertEqual(response.json()["answer"], fallback_answer)
        self.assertEqual(
            response.json()["warning"],
            "Quota atteint, réessayez dans une minute",
        )

    def test_assistant_limits_each_user_to_ten_questions_per_minute(self):
        from django.core.cache import cache

        source = {
            "number": 1,
            "title": "Guide",
            "section": "Sprint 3",
            "page": [2],
            "link": "/documents/27/telecharger/",
            "text": "Stories : US-24.",
        }
        cache_key = f"dochub-assistant-llm:{self.user.pk}"
        cache.delete(cache_key)
        self.addCleanup(cache.delete, cache_key)
        search_result = {
            "status": "ok",
            "summary": "Un passage trouvé.",
            "documents": [],
            "answer": None,
            "sections": [],
            "sources": [source],
        }
        with patch(
            "DocumentApp.assistant_views.rag_search.search_documents",
            return_value=search_result,
        ) as search, patch(
            "DocumentApp.assistant_views.llm.generate_answer",
            side_effect=lambda question, sources: ("Réponse [1]", sources),
        ) as generate:
            responses = [
                self.client.post(
                    self.ask_url,
                    data=json.dumps({"question": "Question"}),
                    content_type="application/json",
                )
                for _ in range(11)
            ]

        self.assertEqual([response.status_code for response in responses[:10]], [200] * 10)
        self.assertEqual(responses[10].status_code, 429)
        self.assertEqual(search.call_count, 10)
        self.assertEqual(generate.call_count, 10)

    def test_demo_endpoint_is_admin_only_and_returns_generated_answer(self):
        demo_url = reverse("DocumentApp:assistant_demo")
        response = self.client.post(
            demo_url,
            data=json.dumps({"question": "Présente l'assistant."}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse("DocumentApp:liste"))

        admin = make_user(
            email=f"assistant-demo-admin-{uuid.uuid4().hex}@test.invalid",
            role=User.Role.ADMIN,
        )
        self.client.force_login(admin)
        with patch(
            "DocumentApp.assistant_views.llm.generate_answer",
            side_effect=lambda question, sources: ("Réponse courte [1].", sources),
        ) as generate:
            response = self.client.post(
                demo_url,
                data=json.dumps({"question": "Présente l'assistant."}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["answer"], "Réponse courte [1].")
        self.assertTrue(response.json()["generated"])
        generate.assert_called_once()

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
        repository_root = Path(__file__).resolve().parents[1]
        javascript = (
            repository_root / "static" / "js" / "assistant.js"
        ).read_text(encoding="utf-8")
        common_javascript = (
            repository_root / "static" / "js" / "rag_common.js"
        ).read_text(encoding="utf-8")

        self.assertIsNone(re.search(r"\binnerHTML\s*=", javascript))
        self.assertNotIn("Score :", javascript)
        self.assertNotIn("Très pertinent", javascript)
        self.assertNotIn("Meilleur résultat", javascript)
        self.assertIn("passage.section", javascript)
        self.assertIn("result.generated", javascript)
        self.assertIn("result.sources", javascript)
        self.assertIn("Réponse générée automatiquement par IA", javascript)
        self.assertIn("dochub-assistant__warning", javascript)
        self.assertIn("Réduire la réponse", javascript)
        self.assertIn("les sources (", javascript)
        self.assertIn("makeCollapsible(list, false,", javascript)
        self.assertIn("element.textContent = String(text)", common_javascript)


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

    def test_reindexing_reuses_stable_point_ids(self):
        content = (
            b"# Guide\n\nThis document has enough text to create an indexed chunk."
        )
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                document = Document.objects.create(
                    titreDocument="Guide réindexé",
                    fichier=SimpleUploadedFile("guide.md", content),
                )
                with patch("DocumentApp.rag.QdrantIndexer") as indexer_class:
                    indexer_class.return_value.replace_document_chunks.return_value = 1
                    index_document(document)
                    first_ids = [
                        chunk["id"]
                        for chunk in indexer_class.return_value.replace_document_chunks.call_args.args[1]
                    ]
                    index_document(document)
                    second_ids = [
                        chunk["id"]
                        for chunk in indexer_class.return_value.replace_document_chunks.call_args.args[1]
                    ]

        self.assertEqual(first_ids, second_ids)
        self.assertEqual(
            indexer_class.return_value.replace_document_chunks.call_count,
            2,
        )

    def test_reindex_rag_command_processes_all_documents(self):
        from django.core.management import call_command

        documents = [
            Document.objects.create(titreDocument="Premier document"),
            Document.objects.create(titreDocument="Second document"),
        ]
        output = StringIO()

        with patch(
            "DocumentApp.management.commands.reindex_rag.index_document"
        ) as index_mock:
            call_command("reindex_rag", stdout=output)

        self.assertCountEqual(
            [call.args[0].pk for call in index_mock.call_args_list],
            [document.pk for document in documents],
        )
        self.assertIn("2 réussite(s), 0 erreur(s)", output.getvalue())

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
        collection_environment = patch.dict(
            os.environ,
            {"QDRANT_COLLECTION": DEFAULT_COLLECTION_NAME},
        )
        collection_environment.start()
        self.addCleanup(collection_environment.stop)
        self.client = MagicMock()
        self.client.collection_exists.return_value = False
        self.client.get_embedding_size.return_value = 384

    def _indexer(self):
        with patch("rag.embedder.create_qdrant_client", return_value=self.client), patch(
            "rag.embedder.get_embedding_model"
        ), patch(
            "rag.embedder.get_sparse_embedding_model"
        ):
            return QdrantIndexer()

    def _collection_config(self, size=384):
        return SimpleNamespace(
            params=SimpleNamespace(
                vectors={
                    "dense": models.VectorParams(
                        size=size,
                        distance=models.Distance.COSINE,
                    )
                },
                sparse_vectors={
                    "sparse": models.SparseVectorParams(
                        modifier=models.Modifier.IDF,
                    )
                },
            )
        )

    def test_index_writes_use_a_longer_timeout_than_searches(self):
        indexer = self._indexer()
        chunk = {"id": str(uuid.uuid4()), "text": "Texte", "metadata": {}}
        with patch.object(indexer, "ensure_collection"), patch.object(
            indexer, "embed_texts", return_value=[[0.1]]
        ), patch.object(
            indexer,
            "embed_sparse_texts",
            return_value=[models.SparseVector(indices=[1], values=[1.0])],
        ):
            indexer.replace_document_chunks(7, [chunk])
            self.client.collection_exists.return_value = True
            indexer.delete_document(7)

        self.assertEqual(self.client.upsert.call_args.kwargs["timeout"], 60)
        self.assertEqual(
            [call.kwargs["timeout"] for call in self.client.delete.call_args_list],
            [60, 60],
        )

    def test_french_rag_defaults(self):
        from rag import embedder

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(get_chunk_settings(), (400, 80))
            self.assertEqual(DEFAULT_EMBEDDING_MODEL, (
                "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
            ))
            self.assertEqual(DEFAULT_COLLECTION_NAME, "dochub_documents_hybrid")

        embedder.get_sparse_embedding_model.cache_clear()
        try:
            with patch("rag.embedder.SparseTextEmbedding") as model_factory:
                embedder.get_sparse_embedding_model()
            model_factory.assert_called_once_with(
                model_name="Qdrant/bm25",
                language="french",
            )
        finally:
            embedder.get_sparse_embedding_model.cache_clear()

    def test_collection_is_created_with_configured_model_dimension_and_cosine(self):
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_called_once()
        kwargs = self.client.create_collection.call_args.kwargs
        self.assertEqual(kwargs["collection_name"], "dochub_documents_hybrid")
        self.assertEqual(kwargs["vectors_config"]["dense"].size, 384)
        self.assertEqual(
            kwargs["vectors_config"]["dense"].distance,
            models.Distance.COSINE,
        )
        self.assertEqual(
            kwargs["sparse_vectors_config"]["sparse"].modifier,
            models.Modifier.IDF,
        )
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
        with patch.object(indexer, "embed_texts", return_value=[[0.1] * 384]), patch.object(
            indexer,
            "embed_sparse_texts",
            return_value=[models.SparseVector(indices=[1], values=[1.0])],
        ):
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
        self.assertEqual(
            set(self.client.upsert.call_args.kwargs["points"][0].vector),
            {"dense", "sparse"},
        )

    def test_section_context_is_embedded_for_dense_and_sparse_without_payload_duplication(
        self,
    ):
        indexer = self._indexer()
        dense_texts = []
        sparse_texts = []
        chunks = [
            {
                "id": "point-1",
                "text": (
                    "Guide\n\n2.2 Sprint 2 : Plan\n\n"
                    "Stories : US-14 et US-21."
                ),
                "metadata": {
                    "document_id": 27,
                    "title": "Guide",
                    "section": "2.2 Sprint 2 : Plan",
                },
            },
            {
                "id": "point-2",
                "text": "Guide\n\nLa suite continue.",
                "metadata": {
                    "document_id": 27,
                    "title": "Guide",
                    "section": "2.2 Sprint 2 : Plan",
                },
            },
        ]
        with patch.object(
            indexer,
            "embed_texts",
            side_effect=lambda texts: dense_texts.extend(texts) or [[0.1] * 384] * 2,
        ), patch.object(
            indexer,
            "embed_sparse_texts",
            side_effect=lambda texts: sparse_texts.extend(texts)
            or [models.SparseVector(indices=[1], values=[1.0])] * 2,
        ):
            indexer.upsert_chunks(chunks)

        expected = [
            chunks[0]["text"],
            "Guide\n\n2.2 Sprint 2 : Plan\n\nLa suite continue.",
        ]
        self.assertEqual(dense_texts, expected)
        self.assertEqual(sparse_texts, expected)
        self.assertEqual(
            self.client.upsert.call_args.kwargs["points"][0].payload["text"],
            chunks[0]["text"],
        )

    def test_existing_collection_is_not_recreated(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={},
            config=self._collection_config(),
        )
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_not_called()
        self.client.get_collection.assert_called_once_with(
            collection_name="dochub_documents_hybrid"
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
            config=self._collection_config(),
        )
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_not_called()
        self.client.create_payload_index.assert_not_called()

    def test_payload_index_failure_is_logged_without_blocking_upsert(self):
        self.client.create_payload_index.side_effect = RuntimeError("index unavailable")
        self.client.get_collection.return_value = SimpleNamespace(payload_schema={})
        indexer = self._indexer()
        with patch.object(indexer, "embed_texts", return_value=[[0.1] * 384]), patch.object(
            indexer,
            "embed_sparse_texts",
            return_value=[models.SparseVector(indices=[1], values=[1.0])],
        ):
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
            config=self._collection_config(),
        )
        indexer = self._indexer()

        indexer.ensure_collection()

        self.client.create_collection.assert_called_once()
        self.client.get_collection.assert_called_once_with(
            collection_name="dochub_documents_hybrid"
        )

    def test_existing_dimension_mismatch_is_logged_and_not_modified(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            config=self._collection_config(size=128),
        )
        indexer = self._indexer()

        with self.assertLogs("rag.embedder", level="ERROR") as logs:
            with self.assertRaises(CollectionDimensionMismatch):
                indexer.ensure_collection()

        self.assertIn("dimension 128", "\n".join(logs.output))
        self.assertIn("dimension 384", "\n".join(logs.output))
        self.client.create_collection.assert_not_called()
        self.client.create_payload_index.assert_not_called()

    def test_existing_legacy_collection_is_rejected_without_modification(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={},
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(
                        size=384,
                        distance=models.Distance.COSINE,
                    ),
                    sparse_vectors=None,
                )
            ),
        )
        indexer = self._indexer()

        with self.assertRaisesRegex(CollectionSchemaMismatch, "nouvelle collection"):
            indexer.ensure_collection()

        self.client.create_collection.assert_not_called()
        self.client.create_payload_index.assert_not_called()

    def test_document_deletion_only_removes_chunks_without_creating_a_collection(self):
        indexer = self._indexer()

        indexer.delete_document(27)

        self.client.collection_exists.assert_called_once_with(
            collection_name="dochub_documents_hybrid"
        )
        self.client.create_collection.assert_not_called()
        self.client.delete.assert_not_called()

    def test_document_deletion_filters_only_the_target_document_chunks(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={},
            config=self._collection_config(),
        )
        indexer = self._indexer()

        indexer.delete_document(27)

        selector = self.client.delete.call_args.kwargs["points_selector"]
        self.assertEqual(selector.filter.must[0].key, "document_id")
        self.assertEqual(
            selector.filter.must[0].match.value,
            27,
        )

    def test_replacing_chunks_removes_only_stale_chunks_for_the_target_document(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={},
            config=self._collection_config(),
        )
        indexer = self._indexer()
        with patch.object(indexer, "embed_texts", return_value=[[0.1] * 384]), patch.object(
            indexer,
            "embed_sparse_texts",
            return_value=[models.SparseVector(indices=[1], values=[1.0])],
        ):
            indexer.replace_document_chunks(
                27,
                [
                    {
                        "id": "current-point",
                        "text": "Chunk courant.",
                        "metadata": {"document_id": 27, "chunk_index": 0},
                    }
                ],
            )

        selector = self.client.delete.call_args.kwargs["points_selector"]
        conditions = selector.filter.must
        self.assertEqual(
            [(condition.key, condition.match.value) for condition in conditions[:1]],
            [("document_id", 27)],
        )
        self.assertEqual(conditions[1].key, "chunk_index")
        self.assertEqual(conditions[1].range.gte, 1)
        self.assertEqual(
            self.client.upsert.call_args.kwargs["points"][0].id,
            "current-point",
        )
        self.assertEqual(
            self.client.delete.call_args.kwargs["collection_name"],
            "dochub_documents_hybrid",
        )

    def test_document_deletion_does_not_modify_a_legacy_collection(self):
        self.client.collection_exists.return_value = True
        self.client.get_collection.return_value = SimpleNamespace(
            payload_schema={},
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(
                        size=384,
                        distance=models.Distance.COSINE,
                    ),
                    sparse_vectors=None,
                )
            ),
        )
        indexer = self._indexer()

        with self.assertRaises(CollectionSchemaMismatch):
            indexer.delete_document(27)

        self.client.delete.assert_not_called()
        self.client.create_payload_index.assert_not_called()


class QdrantAdminViewTests(TestCase):
    def setUp(self):
        collection_environment = patch.dict(
            os.environ,
            {"QDRANT_COLLECTION": "dochub_documents"},
        )
        collection_environment.start()
        self.addCleanup(collection_environment.stop)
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

    def test_collection_detail_search_uses_section_ranking(self):
        self.client.force_login(self.admin)
        collection = {
            **self.collection,
            "dimension_display": "384",
            "distance_display": "Cosine",
        }
        raw_results = [
            {
                "score": 0.95,
                "payload": {
                    "text": "Sprint 2\n\nLes fonctions sont reportées au Sprint 3.",
                    "section": "Sprint 2",
                },
            },
            {
                "score": 0.80,
                "payload": {
                    "text": "Sprint 3\n\nStories : US-31 et US-32.",
                    "section": "Sprint 3",
                },
            },
        ]
        with patch(
            "DocumentApp.views_qdrant.qdrant_admin.search",
            return_value=raw_results,
        ) as search, patch(
            "DocumentApp.views_qdrant.qdrant_admin.collection_details",
            return_value=collection,
        ), patch(
            "DocumentApp.views_qdrant.qdrant_admin.sample_points",
            return_value={"points": [], "offset": 0, "next_offset": None},
        ):
            response = self.client.post(self.detail_url, {"query": "Sprint 3"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["search_results"][0]["section"], "Sprint 3")
        self.assertEqual(search.call_args.kwargs["top_k"], 50)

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
        self.assertEqual(vectors_config["dense"].size, 384)
        self.assertEqual(
            vectors_config["dense"].distance,
            models.Distance.COSINE,
        )
        self.assertEqual(
            client.create_collection.call_args.kwargs["sparse_vectors_config"][
                "sparse"
            ].modifier,
            models.Modifier.IDF,
        )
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
        vectors_config = client.create_collection.call_args.kwargs["vectors_config"]
        self.assertEqual(
            vectors_config["dense"].distance,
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


class QdrantHybridSearchTests(TestCase):
    def test_dense_sparse_search_use_same_filter_and_fuse_with_rrf(self):
        indexer = QdrantIndexer.__new__(QdrantIndexer)
        indexer.collection_name = "dochub_documents_hybrid"
        indexer.client = MagicMock()
        indexer.client.query_points.side_effect = [
            SimpleNamespace(
                points=[
                    SimpleNamespace(id="dense-only", score=0.9, payload={"text": "dense"}),
                    SimpleNamespace(id="both", score=0.8, payload={"text": "both"}),
                ]
            ),
            SimpleNamespace(
                points=[
                    SimpleNamespace(id="both", score=1.2, payload={"text": "both"}),
                    SimpleNamespace(id="sparse-only", score=1.0, payload={"text": "sparse"}),
                ]
            ),
        ]
        indexer.ensure_collection = MagicMock()
        indexer.embed_texts = MagicMock(return_value=[[0.1] * 384])
        indexer.embed_sparse_query = MagicMock(
            return_value=models.SparseVector(indices=[1], values=[1.0])
        )
        query_filter = models.Filter(
            must=[
                models.FieldCondition(
                    key="type_document",
                    match=models.MatchValue(value="PDF"),
                )
            ]
        )

        results = indexer.search("Question française", top_k=2, filter=query_filter)

        self.assertEqual([result["id"] for result in results], ["both", "dense-only"])
        self.assertAlmostEqual(results[0]["rrf_score"], 1 / 62 + 1 / 61)
        self.assertEqual(results[0]["dense_score"], 0.8)
        self.assertEqual(results[0]["sparse_score"], 1.2)
        dense_call, sparse_call = indexer.client.query_points.call_args_list
        self.assertEqual(dense_call.kwargs["using"], "dense")
        self.assertEqual(sparse_call.kwargs["using"], "sparse")
        self.assertIs(dense_call.kwargs["query_filter"], query_filter)
        self.assertIs(sparse_call.kwargs["query_filter"], query_filter)
