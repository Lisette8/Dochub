import codecs
import logging
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from . import background
from .forms import AdminDocumentForm, DocumentForm
from .models import Document, DocumentVersion
from .rag import summarize_document
from rag.llm import LLMUnavailable

logger = logging.getLogger(__name__)

# Champs minimaux garantis d'exister même sur une table non encore migrée
LEGACY_FIELDS = ("idDocument", "titreDocument", "descDocument", "created_at", "updated_at")


# Taille maximale lue pour l'aperçu d'un fichier texte ou Markdown
PREVIEW_MAX_BYTES = 200_000


def _is_missing_column_error(e):
    err = str(e).upper()
    return "ORA-00904" in err or "AUTEUR_ID" in err or "NO SUCH COLUMN" in err


def exemples_questions():
    """Questions proposées par l'assistant, sur les derniers documents déposés."""
    titres = [
        document.titreDocument
        for document in Document.objects.order_by("-created_at")[:10]
        if document.fichier and not set(document.titreDocument) & set('«»“”"')
    ][:3]
    modeles = (
        "De quoi parle « {} » ?",
        "Quels sont les points principaux de « {} » ?",
        "À quoi sert le document « {} » ?",
    )
    if not titres:
        return []
    return [
        modele.format(titres[index % len(titres)])
        for index, modele in enumerate(modeles)
    ]


ASSISTANT_CONVERSATION_KEY = "assistant_conversation"


def contexte_assistant(request):
    """Exemples et conversation de la session, affichés par le bloc assistant."""
    return {
        "exemples": exemples_questions(),
        "conversation": request.session.get(ASSISTANT_CONVERSATION_KEY, []),
    }


class AdminRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Vérifie que l'utilisateur est authentifié et administrateur DocHub."""
    def test_func(self):
        user = self.request.user
        return getattr(user, "is_admin", False) or user.is_staff or user.is_superuser

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            messages.error(self.request, "Accès réservé aux administrateurs.")
            return redirect("DocumentApp:liste")
        return super().handle_no_permission()


# ==============================================================================
# Interface Administrateur DocHub (Gestion, Dépôt, Modification, Suppression)
# ==============================================================================

class AdminDocumentListView(AdminRequiredMixin, ListView):
    """Liste d'administration avec recherche multi-mots, filtrage par type et thématique."""
    model = Document
    template_name = "DocumentApp/gestion_liste.html"
    context_object_name = "documents"
    paginate_by = 10

    def get_queryset(self):
        qs = Document.objects.all()

        # Vérification préventive pour Oracle : si les nouvelles colonnes ne sont pas encore migrées
        try:
            list(qs[:1])
            is_migrated = True
        except Exception as e:
            if _is_missing_column_error(e):
                qs = Document.objects.only(*LEGACY_FIELDS)
                is_migrated = False
            else:
                raise

        q = self.request.GET.get("q", "").strip()
        type_doc = self.request.GET.get("type", "").strip()
        thematique = self.request.GET.get("thematique", "").strip()

        if q:
            for word in q.split():
                if is_migrated:
                    qs = qs.filter(
                        Q(titreDocument__icontains=word)
                        | Q(descDocument__icontains=word)
                        | Q(fichier__icontains=word)
                    )
                else:
                    qs = qs.filter(
                        Q(titreDocument__icontains=word)
                        | Q(descDocument__icontains=word)
                    )

        if is_migrated:
            if type_doc and type_doc in Document.TypeDocument.values:
                qs = qs.filter(type_document=type_doc)
            if thematique and thematique in Document.Thematique.values:
                qs = qs.filter(thematique=thematique)

        return qs.order_by("-created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = {
            "q": self.request.GET.get("q", "").strip(),
            "type": self.request.GET.get("type", "").strip(),
            "thematique": self.request.GET.get("thematique", "").strip(),
        }
        context["params"] = params
        context["types"] = Document.TypeDocument.choices
        context["thematiques"] = Document.Thematique.choices
        context["total"] = context["paginator"].count
        context["filtered"] = bool(params["q"] or params["type"] or params["thematique"])
        context["traitements"] = background.pending_ids()
        return context


class AdminDocumentProcessingView(AdminRequiredMixin, View):
    """Documents encore en cours d'indexation ou de résumé, pour le chargement."""

    def get(self, request):
        return JsonResponse({"ids": background.pending_ids()})


class AdminDocumentCreateView(AdminRequiredMixin, CreateView):
    """Dépôt d'un document (PDF, Markdown, texte) avec métadonnées complètes."""
    model = Document
    form_class = AdminDocumentForm
    template_name = "DocumentApp/gestion_form.html"

    def form_valid(self, form):
        try:
            form.instance.auteur = self.request.user
        except Exception:
            pass
        return super().form_valid(form)

    def get_success_url(self):
        return reverse("DocumentApp:gestion")


class AdminDocumentUpdateView(AdminRequiredMixin, UpdateView):
    """Modification des métadonnées d'un document existant."""
    model = Document
    form_class = AdminDocumentForm
    template_name = "DocumentApp/gestion_form.html"
    pk_url_kwarg = "pk"

    def form_valid(self, form):
        form.instance.remplace_par = self.request.user
        return super().form_valid(form)

    def _retour(self):
        """Page d'où vient l'administrateur, si elle appartient bien au site."""
        url = self.request.POST.get("next") or self.request.GET.get("next", "")
        if url_has_allowed_host_and_scheme(
            url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return url
        return reverse("DocumentApp:gestion")

    def get_context_data(self, **kwargs):
        return super().get_context_data(retour=self._retour(), **kwargs)

    def get_success_url(self):
        return self._retour()


class AdminDocumentDetailView(AdminRequiredMixin, DetailView):
    """Fiche détaillée d'un document avec prévisualisation et actions admin."""
    model = Document
    template_name = "DocumentApp/gestion_detail.html"
    context_object_name = "document"
    pk_url_kwarg = "pk"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["en_traitement"] = self.object.pk in background.pending_ids()
        return context


class AdminDocumentSummaryView(AdminRequiredMixin, View):
    """US-39 : (re)génère le résumé, par exemple après une panne du service IA."""

    def post(self, request, pk):
        document = get_object_or_404(Document, pk=pk)
        try:
            resume = summarize_document(document) if document.fichier else ""
        except LLMUnavailable as error:
            messages.error(request, str(error))
        except Exception:
            logger.exception("Summary failed for document %s", pk)
            messages.error(request, "Le résumé n'a pas pu être généré.")
        else:
            if resume:
                messages.success(request, "Résumé généré.")
            else:
                messages.error(request, "Aucun texte à résumer dans ce document.")
        return redirect("DocumentApp:gestion_detail", pk=pk)


class AdminDocumentVersionDownloadView(AdminRequiredMixin, View):
    """US-24 : téléchargement d'une version de l'historique."""

    def get(self, request, pk, numero):
        version = get_object_or_404(DocumentVersion, document_id=pk, numero=numero)
        try:
            return FileResponse(
                version.fichier.open("rb"),
                as_attachment=True,
                filename=version.nom_fichier,
            )
        except OSError:
            raise Http404("Le fichier demandé est introuvable sur le serveur.") from None


class AdminDocumentDeleteView(AdminRequiredMixin, DeleteView):
    """Suppression sécurisée d'un document avec page de confirmation."""
    model = Document
    pk_url_kwarg = "pk"
    template_name = "DocumentApp/gestion_confirm_delete.html"
    success_url = reverse_lazy("DocumentApp:gestion")

@login_required
def document_download(request, pk):
    """Téléchargement direct et sécurisé du fichier document."""
    doc = get_object_or_404(Document, pk=pk)
    fichier = getattr(doc, "fichier", None)
    if not fichier:
        raise Http404("Aucun fichier attaché à ce document.")
    try:
        return FileResponse(fichier.open(), as_attachment=True, filename=doc.nom_fichier)
    except Exception:
        raise Http404("Le fichier demandé est introuvable sur le serveur.")


def _document_file_or_404(pk):
    """Retourne le document et son fichier ouvert, ou une erreur 404."""
    doc = get_object_or_404(Document, pk=pk)
    if not doc.fichier:
        raise Http404("Aucun fichier attaché à ce document.")
    try:
        return doc, doc.fichier.open("rb")
    except OSError:
        raise Http404("Le fichier demandé est introuvable sur le serveur.") from None


@login_required
def document_preview(request, pk):
    """US-44 : aperçu d'un document avant de le télécharger."""
    doc, fichier = _document_file_or_404(pk)
    context = {"document": doc, "is_pdf": doc.extension == "PDF"}
    with fichier:
        if not context["is_pdf"]:
            data = fichier.read(PREVIEW_MAX_BYTES + 1)
            context["truncated"] = len(data) > PREVIEW_MAX_BYTES
            data = data[:PREVIEW_MAX_BYTES]
            try:
                # Le décodeur incrémental tolère un caractère coupé à la limite.
                context["text"] = codecs.getincrementaldecoder("utf-8-sig")().decode(data)
            except UnicodeDecodeError:
                context["text"] = data.decode("cp1252", errors="replace")
    return render(request, "DocumentApp/apercu_document.html", context)


@login_required
@xframe_options_sameorigin
def document_preview_pdf(request, pk):
    """Fichier PDF affiché dans le cadre de la page d'aperçu."""
    doc, fichier = _document_file_or_404(pk)
    if doc.extension != "PDF":
        fichier.close()
        raise Http404("Ce document n'est pas un PDF.")
    return FileResponse(
        fichier, filename=doc.nom_fichier, content_type="application/pdf"
    )


# ==============================================================================
# Interface Utilisateur / Rétro-compatibilité
# ==============================================================================

class DocumentListView(LoginRequiredMixin, ListView):
    """Vue publique/utilisateur de la liste des documents avec filtres."""
    model = Document
    template_name = "DocumentApp/liste_documents.html"
    context_object_name = "documents"
    paginate_by = 12

    def get_queryset(self):
        qs = Document.objects.all()

        # Vérification préventive pour Oracle : si les nouvelles colonnes ne sont pas encore migrées
        try:
            list(qs[:1])
            is_migrated = True
        except Exception as e:
            if _is_missing_column_error(e):
                qs = Document.objects.only(*LEGACY_FIELDS)
                is_migrated = False
            else:
                raise

        q = self.request.GET.get("q", "").strip()
        type_doc = self.request.GET.get("type", "").strip()
        thematique = self.request.GET.get("thematique", "").strip()

        if q:
            for word in q.split():
                if is_migrated:
                    qs = qs.filter(
                        Q(titreDocument__icontains=word)
                        | Q(descDocument__icontains=word)
                        | Q(fichier__icontains=word)
                    )
                else:
                    qs = qs.filter(
                        Q(titreDocument__icontains=word)
                        | Q(descDocument__icontains=word)
                    )

        if is_migrated:
            if type_doc and type_doc in Document.TypeDocument.values:
                qs = qs.filter(type_document=type_doc)
            if thematique and thematique in Document.Thematique.values:
                qs = qs.filter(thematique=thematique)

        return qs.order_by("-created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = {
            "q": self.request.GET.get("q", "").strip(),
            "type": self.request.GET.get("type", "").strip(),
            "thematique": self.request.GET.get("thematique", "").strip(),
        }
        context["params"] = params
        context["types"] = Document.TypeDocument.choices
        context["thematiques"] = Document.Thematique.choices
        context["total"] = context["paginator"].count
        context["filtered"] = bool(params["q"] or params["type"] or params["thematique"])
        context.update(contexte_assistant(self.request))
        context["show_document_list"] = os.environ.get(
            "USER_SHOW_DOCUMENT_LIST", "true"
        ).strip().lower() in {"1", "true", "yes", "on"}
        return context


# Alias et classes conservés pour rétrocompatibilité
DocumentDetailView = AdminDocumentDetailView
DocumentCreateView = AdminDocumentCreateView
DocumentUpdateView = AdminDocumentUpdateView
DocumentDeleteView = AdminDocumentDeleteView
liste_documents = DocumentListView.as_view()
