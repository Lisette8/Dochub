import json
import logging

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views import View

from django.views.generic import CreateView, DetailView, ListView, UpdateView

from . import ia, similaires
from .forms import (
    AdminCommentaireForm, AdminTicketModifierForm, CommentaireForm, TicketFiltreForm, TicketForm,
)
from .models import Commentaire, ParametresSupport, Ticket

from django.db.models import Case, Count, Exists, IntegerField, OuterRef, Q, Value, When

from users.permissions import AdminRequiredMixin
from users.models import User


logger = logging.getLogger(__name__)

CLOS = [Ticket.Statut.RESOLU, Ticket.Statut.FERME]
CARTES = {  # statut: (libellé, icône, fond, texte, explication)
    "OUVERT": ("Ouverts", "support", "#F5E3DF", "#A3302A", "À traiter"),
    "EN_COURS": ("En cours", "clock", "#F6EBD3", "#B9781A", "Pris en charge"),
    "EN_ATTENTE": ("En attente", "users", "#E6E9F7", "#2338A8", "Réponse du client attendue"),
    "RESOLU": ("Résolus", "check", "#E4EEE4", "#2F6B3A", "Problème traité"),
}
# Aucune réponse publique d'un autre que l'auteur du ticket
SANS_REPONSE = ~Exists(
    Commentaire.objects.filter(ticket=OuterRef("pk"), interne=False).exclude(auteur=OuterRef("auteur"))
)

class TicketListView(LoginRequiredMixin, ListView):
    model = Ticket
    template_name = "support/liste.html"
    context_object_name = "tickets"

    def get_queryset(self):
        # Chaque utilisateur ne voit que ses propres tickets
        return Ticket.objects.filter(auteur=self.request.user)


class TicketCreateView(LoginRequiredMixin, CreateView):
    model = Ticket
    form_class = TicketForm
    template_name = "support/form.html"
    success_url = reverse_lazy("support:liste")

    def form_valid(self, form):
        # L'auteur est toujours l'utilisateur connecté
        form.instance.auteur = self.request.user
        messages.success(self.request, "Votre ticket a bien été créé.")
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        return super().get_context_data(ia_active=ia.suggestion_activee(), **kwargs)


def _titre_et_description(request):
    """Lit {titre, description} du corps JSON ; None si invalide ou trop court."""
    try:
        donnees = json.loads(request.body)
        titre, description = donnees["titre"].strip(), donnees["description"].strip()
    except (ValueError, KeyError, AttributeError, TypeError):
        return None
    if len(titre) < 5 or len(description) < 15:
        return None
    return titre[:200], description[:2000]


class TicketSuggestionView(LoginRequiredMixin, View):
    """US40 : suggère une catégorie et une priorité à partir du titre et de la description."""

    def post(self, request):
        texte = _titre_et_description(request)
        if texte is None:
            return JsonResponse({"message": "Requête invalide."}, status=400)
        if not ia.suggestion_activee():
            return JsonResponse({"message": "Suggestion désactivée."}, status=503)
        try:
            return JsonResponse(ia.suggerer_ticket(*texte))
        except ia.IAIndisponible:
            return JsonResponse({"message": "Suggestion indisponible pour le moment."}, status=503)


class TicketSimilairesView(LoginRequiredMixin, View):
    """US64 : ses tickets et les documents proches de la demande en cours de saisie."""

    def post(self, request):
        texte = _titre_et_description(request)
        if texte is None:
            return JsonResponse({"message": "Requête invalide."}, status=400)
        requete = " ".join(texte)
        resultat = {}
        for cle, chercher in (
            ("tickets", lambda: similaires.tickets_proches(request.user, requete)),
            ("documents", lambda: similaires.documents_proches(requete)),
        ):
            try:
                resultat[cle] = chercher()
            except Exception:  # Qdrant ou modèle indisponible : on n'affiche simplement rien
                logger.warning("Recherche de %s proches impossible", cle, exc_info=True)
                resultat[cle] = []
        return JsonResponse(resultat)


class TicketDetailView(LoginRequiredMixin, DetailView):
    model = Ticket
    template_name = "support/detail.html"
    context_object_name = "ticket"

    def get_queryset(self):
        # Un utilisateur ne peut ouvrir que ses propres tickets (sinon 404)
        return Ticket.objects.filter(auteur=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["commentaires"] = self.object.commentaires.filter(interne=False).select_related("auteur")
        context["form_reponse"] = CommentaireForm()
        return context


class TicketUpdateView(LoginRequiredMixin, UpdateView):
    model = Ticket
    form_class = TicketForm
    template_name = "support/form.html"

    def get_queryset(self):
        return Ticket.objects.filter(auteur=self.request.user)

    def get_object(self, queryset=None):
        ticket = super().get_object(queryset)
        # Modifiable seulement tant que le ticket est « Ouvert »
        if ticket.statut != Ticket.Statut.OUVERT:
            raise PermissionDenied("Ce ticket est déjà pris en charge, il n'est plus modifiable.")
        return ticket

    def get_success_url(self):
        return reverse("support:detail", args=[self.object.pk])

    def form_valid(self, form):
        messages.success(self.request, "Votre ticket a bien été modifié.")
        return super().form_valid(form)


class TicketReplyView(LoginRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        # Seul l'auteur du ticket peut y répondre (sinon 404)
        ticket = get_object_or_404(Ticket, pk=pk, auteur=request.user)

        if ticket.statut == Ticket.Statut.FERME or ticket.archive:
            messages.error(request, "Ce ticket est fermé ou archivé : vous ne pouvez plus y répondre.")
            return redirect("support:detail", pk=pk)

        form = CommentaireForm(request.POST)
        if form.is_valid():
            commentaire = form.save(commit=False)
            commentaire.ticket = ticket
            commentaire.auteur = request.user
            commentaire.save()
            ticket.maj_statut_apres_reponse(par_admin=False)
            messages.success(request, "Votre réponse a bien été envoyée.")
        else:
            err = form.errors.get("contenu", ["Votre message est invalide."])[0]
            messages.error(request, err)
        return redirect("support:detail", pk=pk)



class AdminTicketListView(AdminRequiredMixin, ListView):
    template_name = "support/admin_liste.html"
    context_object_name = "tickets"
    paginate_by = 15

    def get_queryset(self):
        qs = Ticket.objects.select_related("auteur", "assigne_a", "document")
        self.filtre = TicketFiltreForm(self.request.GET)
        if self.filtre.is_valid():
            d = self.filtre.cleaned_data
            if d["archives"] == "oui":
                qs = qs.filter(archive=True)
            elif d["archives"] != "tous":
                qs = qs.filter(archive=False)
            if d["q"]:
                qs = qs.filter(
                    Q(titre__icontains=d["q"])
                    | Q(description__icontains=d["q"])
                    | Q(auteur__email__icontains=d["q"])
                )
            if d["statut"]:
                qs = qs.filter(statut=d["statut"])
            if d["priorite"]:
                qs = qs.filter(priorite=d["priorite"])
            if d["categorie"]:
                qs = qs.filter(categorie=d["categorie"])
            if d["assigne"] == "none":
                qs = qs.filter(assigne_a__isnull=True)
            elif d["assigne"]:
                qs = qs.filter(assigne_a_id=d["assigne"])
            if d["depuis"]:
                qs = qs.filter(created_at__date__gte=d["depuis"])
            if d["jusqua"]:
                qs = qs.filter(created_at__date__lte=d["jusqua"])
            if d["sans_reponse"]:
                qs = qs.exclude(statut__in=CLOS).filter(SANS_REPONSE)
            if d["tri"] == "priorite":
                rang = Case(
                    *[When(priorite=p, then=Value(i)) for i, p in enumerate(Ticket.Priorite.values)],
                    output_field=IntegerField(),
                )
                return qs.annotate(rang=rang).order_by("-rang", "-created_at")
            if d["tri"] == "anciens":
                return qs.order_by("created_at")
            return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["filtre"] = self.filtre
        params = self.request.GET.copy()
        params.pop("page", None)
        context["querystring"] = params.urlencode()  # garde les filtres d'une page à l'autre
        par_statut = dict(Ticket.objects.filter(archive=False).order_by().values_list("statut").annotate(Count("id")))
        context["compteurs"] = [(valeur, *carte, par_statut.get(valeur, 0)) for valeur, carte in CARTES.items()]
        context["ia_cle"] = ia.active()
        context["suggestion_ia"] = ParametresSupport.charger().suggestion_ia
        context["nb_sans_reponse"] = Ticket.objects.exclude(statut__in=CLOS).filter(SANS_REPONSE).count()
        return context


class AdminTicketDetailView(AdminRequiredMixin, DetailView):
    queryset = Ticket.objects.select_related("auteur", "assigne_a", "document")
    template_name = "support/admin_detail.html"
    context_object_name = "ticket"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["commentaires"] = self.object.commentaires.select_related("auteur")
        context["form_reponse"] = AdminCommentaireForm()
        context["admins"] = User.objects.filter(role=User.Role.ADMIN)
        context["ia_cle"] = ia.active()
        return context


class AdminTicketPropositionView(AdminRequiredMixin, View):
    """US63 : brouillon de réponse écrit par l'IA ; l'admin le relit, le modifie puis l'envoie lui-même."""

    http_method_names = ["post"]

    def post(self, request, pk):
        ticket = get_object_or_404(Ticket, pk=pk)
        # Notes internes exclues : l'IA ne doit jamais pouvoir les recopier dans une réponse publique
        recents = ticket.commentaires.filter(interne=False).order_by("-created_at")[:6]
        messages_publics = [(c.auteur_id == ticket.auteur_id, c.contenu[:500]) for c in reversed(list(recents))]
        try:
            extraits = ia.extraits_documents(f"{ticket.titre} {ticket.description[:1000]}")
        except Exception:  # Qdrant indisponible : on propose quand même une réponse, sans documents
            logger.warning("Recherche documentaire impossible pour le ticket %s", pk, exc_info=True)
            extraits = []
        try:
            reponse = ia.proposer_reponse(ticket, messages_publics, extraits)
        except ia.IAIndisponible:
            return JsonResponse({"message": "Proposition indisponible pour le moment."}, status=503)
        return JsonResponse({
            "reponse": reponse,
            "sources": [{"titre": e["titre"], "url": e["url"]} for e in extraits],
        })


class AdminTicketReplyView(AdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        ticket = get_object_or_404(Ticket, pk=pk)

        if ticket.statut == Ticket.Statut.FERME or ticket.archive:
            messages.error(request, "Ce ticket est fermé ou archivé : rouvrez-le (ou désarchivez-le) avant de répondre.")
            return redirect("support:gestion_detail", pk=pk)

        form = AdminCommentaireForm(request.POST)
        if form.is_valid():
            commentaire = form.save(commit=False)
            commentaire.ticket = ticket
            commentaire.auteur = request.user
            commentaire.save()
            if commentaire.interne:
                messages.success(request, "Note interne enregistrée (invisible pour le client).")
            else:
                if ticket.assigne_a_id is None:
                    ticket.assigner(request.user)  # la première réponse vaut prise en charge
                if ticket.maj_statut_apres_reponse(par_admin=True):
                    messages.success(
                        request,
                        f"Réponse envoyée : le ticket passe à « {ticket.get_statut_display()} ».",
                    )
                else:
                    messages.success(request, "Réponse envoyée.")
        else:
            err = form.errors.get("contenu", ["Votre message est invalide."])[0]
            messages.error(request, err)
        return redirect("support:gestion_detail", pk=pk)


class AdminTicketModifierView(AdminRequiredMixin, UpdateView):
    """Permet à l'administrateur de modifier l'ensemble des champs d'un ticket."""
    model = Ticket
    form_class = AdminTicketModifierForm
    template_name = "support/admin_modifier.html"
    context_object_name = "ticket"

    def form_valid(self, form):
        ticket = form.save()
        messages.success(self.request, f"Le ticket #{ticket.pk} « {ticket.titre} » a été modifié avec succès.")
        return redirect("support:gestion_detail", pk=ticket.pk)


class AdminTicketStatutView(AdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        ticket = get_object_or_404(Ticket, pk=pk)
        if ticket.changer_statut(request.POST.get("statut")):
            messages.success(request, f"Le ticket passe à « {ticket.get_statut_display()} ».")
        else:
            messages.error(request, "Ce changement de statut n'est pas autorisé.")
        return redirect("support:gestion_detail", pk=pk)


class AdminTicketAssignerView(AdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        ticket = get_object_or_404(Ticket, pk=pk)
        choix = request.POST.get("assigne", "")
        admin = User.objects.filter(role=User.Role.ADMIN, pk=choix).first() if choix.isdigit() else None
        if choix and admin is None:
            messages.error(request, "Administrateur introuvable.")
            return redirect("support:gestion_detail", pk=pk)
        ticket.assigner(admin)
        messages.success(
            request,
            f"Ticket assigné à {admin.get_full_name()}." if admin else "Le ticket n'est plus assigné.",
        )
        return redirect("support:gestion_detail", pk=pk)


class AdminTicketArchiverView(AdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        ticket = get_object_or_404(Ticket, pk=pk)
        archiver = request.POST.get("archive") == "1"
        if ticket.archiver(archiver):
            messages.success(request, "Ticket archivé." if archiver else "Ticket désarchivé.")
        else:
            messages.error(request, "Seul un ticket résolu ou fermé peut être archivé.")
        return redirect("support:gestion_detail", pk=pk)


class AdminParametresView(AdminRequiredMixin, View):
    """Active ou désactive la suggestion IA pour tous les utilisateurs."""

    def post(self, request):
        parametres = ParametresSupport.charger()
        parametres.suggestion_ia = not parametres.suggestion_ia
        parametres.save(update_fields=["suggestion_ia"])
        etat = "activée" if parametres.suggestion_ia else "désactivée"
        messages.success(request, f"Suggestion IA {etat}.")
        return redirect("support:gestion")
