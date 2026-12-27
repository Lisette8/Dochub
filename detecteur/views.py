from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from evenements.models import Evenement, Participation
from users.permissions import admin_required

from . import historique, permissions, service
from .forms import DecisionForm, EvaluationForm, ExamenAlerteForm, PrecisionsForm, ReponseForm
from .models import (
    AlerteTechnique, AnalyseInscription, EvaluationParticipant, JournalAudit, RectificationEvaluation,
)

S = Participation.Statut
A = AnalyseInscription
NB_PAR_PAGE = 20
NB_CALCULS_PAR_PAGE = 30

FILTRES_STATUT = {
    "actives": ("Inscriptions actives", service.ACTIVES),
    "CONFIRMEE": ("Confirmées", [S.CONFIRMEE]),
    "LISTE_ATTENTE": ("Liste d'attente", [S.LISTE_ATTENTE, S.PROPOSEE]),
    "ANNULEE": ("Annulées", [S.ANNULEE]),
}
TRIS = {
    "recentes": ("Plus récentes", ["-date_inscription", "-pk"]),
    "coherence_basse": ("Cohérence la plus basse", ["analyse_ia__coherence_score", "-date_inscription"]),
    "coherence_haute": ("Cohérence la plus haute", ["-analyse_ia__coherence_score", "-date_inscription"]),
    "risque": ("Risque technique le plus élevé", ["-analyse_ia__risque_score", "-date_inscription"]),
}


def _participation_revisable(request, pk):
    participation = get_object_or_404(
        Participation.objects.select_related("evenement__cree_par", "utilisateur"), pk=pk,
    )
    if not permissions.peut_revoir(request.user, participation.evenement):
        raise PermissionDenied("Inscription d'un événement que vous n'organisez pas.")
    return participation


def _completer_analyses(participations):
    manquantes = [p for p in participations if not AnalyseInscription.objects.filter(participation=p).exists()]
    for p in manquantes[:NB_CALCULS_PAR_PAGE]:
        service.calculer(AnalyseInscription(participation=p), charger=False)


@admin_required
def revue(request):
    evenements = permissions.evenements_revisables(request.user).order_by("-date_evenement")
    qs = Participation.objects.filter(evenement__in=evenements).select_related("evenement", "utilisateur", "analyse_ia")

    evenement_id = request.GET.get("evenement", "")
    if evenement_id.isdigit():
        qs = qs.filter(evenement_id=int(evenement_id))
    statut = request.GET.get("statut", "actives")
    if statut not in FILTRES_STATUT:
        statut = "actives"
    qs = qs.filter(statut__in=FILTRES_STATUT[statut][1])
    _completer_analyses(list(qs.filter(analyse_ia__isnull=True)[:NB_CALCULS_PAR_PAGE]))
    coherence = request.GET.get("coherence", "")
    if coherence in A.Coherence.values:
        qs = qs.filter(analyse_ia__coherence=coherence)
    alerte = request.GET.get("alerte", "")
    if alerte == "oui":
        qs = qs.filter(analyse_ia__risque__in=[A.Risque.INHABITUEL, A.Risque.ELEVE])
    elif alerte == "non":
        qs = qs.filter(Q(analyse_ia__risque=A.Risque.FAIBLE) | Q(analyse_ia__isnull=True))
    traitement = request.GET.get("traitement", "")
    if traitement in A.Traitement.values:
        qs = qs.filter(analyse_ia__traitement=traitement)
    tri = request.GET.get("tri", "recentes")
    if tri not in TRIS:
        tri = "recentes"
    qs = qs.order_by(*TRIS[tri][1])

    page = Paginator(qs, NB_PAR_PAGE).get_page(request.GET.get("page"))
    _completer_analyses(list(page.object_list))
    lignes = list(Participation.objects.filter(pk__in=[p.pk for p in page.object_list])
                  .select_related("evenement", "utilisateur", "analyse_ia"))
    ordre = {p.pk: i for i, p in enumerate(page.object_list)}
    lignes.sort(key=lambda p: ordre[p.pk])

    analyses = AnalyseInscription.objects.filter(participation__evenement__in=evenements,
                                                 participation__statut__in=service.ACTIVES)
    alertes = (AlerteTechnique.objects.filter(evenement__in=evenements, statut=AlerteTechnique.Statut.OUVERTE)
               .select_related("evenement", "utilisateur")[:8])
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "detecteur/revue.html", {
        "page": page,
        "lignes": lignes,
        "evenements": evenements,
        "filtres": {
            "evenement": evenement_id, "statut": statut, "coherence": coherence, "alerte": alerte,
            "traitement": traitement, "tri": tri,
        },
        "filtres_statut": [(c, v[0]) for c, v in FILTRES_STATUT.items()],
        "coherences": A.Coherence.choices,
        "traitements": A.Traitement.choices,
        "tris": [(c, v[0]) for c, v in TRIS.items()],
        "stats": {
            "a_traiter": analyses.filter(traitement=A.Traitement.A_TRAITER).count(),
            "a_clarifier": analyses.filter(coherence__in=[A.Coherence.A_CLARIFIER, A.Coherence.INSUFFISANTE]).count(),
            "alertes": AlerteTechnique.objects.filter(evenement__in=evenements, statut=AlerteTechnique.Statut.OUVERTE).count(),
            "precisions": analyses.filter(traitement=A.Traitement.PRECISIONS).count(),
        },
        "alertes": alertes,
        "query_sans_page": params.urlencode(),
        "page_courante": request.get_full_path(),
    })


@admin_required
def detail(request, pk):
    participation = _participation_revisable(request, pk)
    analyse = service.obtenir(participation, recalculer=request.GET.get("recalculer") == "1")
    service.tracer(request.user, JournalAudit.Action.CONSULTATION, "Analyse consultée",
                   evenement=participation.evenement, participation=participation)
    fiche = service.fiche_de(participation.utilisateur)
    alertes = (AlerteTechnique.objects.filter(pk__in=[f["alerte_id"] for f in analyse.risque_details.get("facteurs", [])])
               .select_related("evenement"))
    return render(request, "detecteur/detail.html", {
        "participation": participation,
        "evenement": participation.evenement,
        "evt": participation.evenement,
        "candidat": participation.utilisateur,
        "analyse": analyse,
        "fiche": fiche,
        "coherence": analyse.coherence_details,
        "historique": analyse.historique_details,
        "risque": analyse.risque_details,
        "evaluations": historique.evaluations_visibles(participation.utilisateur, request.user),
        "alertes": alertes,
        "journal": JournalAudit.objects.filter(participation=participation).exclude(
            action=JournalAudit.Action.CONSULTATION).select_related("acteur")[:15],
        "form_decision": DecisionForm(initial={"decision": analyse.traitement if analyse.traitement in (
            A.Traitement.ACCEPTEE, A.Traitement.EN_ATTENTE, A.Traitement.REFUSEE) else None}),
        "form_precisions": PrecisionsForm(initial={"question": analyse.question}),
        "active": participation.statut in service.ACTIVES,
        "peut_evaluer": permissions.peut_evaluer(request.user, participation),
    })


@admin_required
@require_POST
def decision(request, pk):
    participation = _participation_revisable(request, pk)
    if participation.statut not in service.ACTIVES:
        messages.error(request, "Cette inscription n'est plus active.")
        return redirect("detecteur:detail", pk=pk)
    form = DecisionForm(request.POST)
    if not form.is_valid():
        for erreurs in form.errors.values():
            for erreur in erreurs:
                messages.error(request, erreur)
        return redirect("detecteur:detail", pk=pk)
    analyse = service.obtenir(participation)
    service.decider(analyse, request.user, form.cleaned_data["decision"], form.cleaned_data["motif"])
    messages.success(request, f"Décision enregistrée : {analyse.get_traitement_display()}.")
    return redirect("detecteur:detail", pk=pk)


@admin_required
@require_POST
def precisions(request, pk):
    participation = _participation_revisable(request, pk)
    if participation.statut not in service.ACTIVES:
        messages.error(request, "Cette inscription n'est plus active.")
        return redirect("detecteur:detail", pk=pk)
    form = PrecisionsForm(request.POST)
    if form.is_valid():
        service.demander_precisions(service.obtenir(participation), request.user, form.cleaned_data["question"])
        messages.success(request, "La question a été envoyée au participant.")
    return redirect("detecteur:detail", pk=pk)


@admin_required
@require_POST
def examiner_alerte(request, pk):
    alerte = get_object_or_404(AlerteTechnique.objects.select_related("evenement"), pk=pk)
    if not permissions.peut_revoir(request.user, alerte.evenement):
        raise PermissionDenied("Alerte d'un événement que vous n'organisez pas.")
    form = ExamenAlerteForm(request.POST)
    if form.is_valid():
        alerte.statut = form.cleaned_data["statut"]
        alerte.note_examen = form.cleaned_data["note"]
        alerte.examinee_par = request.user
        alerte.examinee_le = timezone.now()
        alerte.save(update_fields=["statut", "note_examen", "examinee_par", "examinee_le", "maj_le"])
        service.tracer(request.user, JournalAudit.Action.ALERTE_EXAMEN,
                       f"{alerte.libelle} · {alerte.get_statut_display()}", evenement=alerte.evenement,
                       motif=alerte.note_examen)
        comptes = {alerte.utilisateur_id} if alerte.utilisateur_id else set(alerte.details.get("comptes", []))
        service.actualiser(comptes)
        messages.success(request, "Alerte mise à jour.")
    suivant = request.POST.get("next", "")
    if suivant.startswith("/") and not suivant.startswith("//"):
        return redirect(suivant)
    return redirect("detecteur:revue")


@admin_required
def evaluation(request, pk):
    participation = get_object_or_404(
        Participation.objects.select_related("evenement__cree_par", "utilisateur"), pk=pk,
    )
    if participation.evenement.cree_par_id != request.user.pk:
        raise PermissionDenied("Seul le créateur de l'événement peut évaluer ses participants.")
    if not permissions.peut_evaluer(request.user, participation):
        messages.error(request, "L'évaluation est possible après l'événement, pour un participant pointé présent.")
        return redirect("evenements:participants", pk=participation.evenement_id)
    existante = EvaluationParticipant.objects.filter(participation=participation).first()
    form = EvaluationForm(request.POST or None, instance=existante)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if existante:
                avant = EvaluationParticipant.objects.get(pk=existante.pk).valeurs()
                evaluation_obj = form.save(commit=False)
                evaluation_obj.version += 1
                evaluation_obj.save()
                RectificationEvaluation.objects.create(
                    evaluation=evaluation_obj, auteur=request.user, avant=avant, apres=evaluation_obj.valeurs(),
                    motif=form.cleaned_data["motif_rectification"].strip(),
                )
                action, texte = JournalAudit.Action.RECTIFICATION, "Évaluation rectifiée"
            else:
                evaluation_obj = form.save(commit=False)
                evaluation_obj.participation = participation
                evaluation_obj.auteur = request.user
                evaluation_obj.save()
                action, texte = JournalAudit.Action.EVALUATION, "Évaluation enregistrée"
        service.tracer(request.user, action, texte, evenement=participation.evenement, participation=participation,
                       motif=form.cleaned_data.get("motif_rectification", ""))
        service.actualiser([participation.utilisateur_id])
        messages.success(request, f"{texte}.")
        return redirect("evenements:participants", pk=participation.evenement_id)
    return render(request, "detecteur/evaluation.html", {
        "participation": participation,
        "evenement": participation.evenement,
        "evt": participation.evenement,
        "candidat": participation.utilisateur,
        "form": form,
        "existante": existante,
        "rectifications": existante.rectifications.select_related("auteur") if existante else [],
    })


def _analyse_utilisateur(request, pk):
    if request.user.is_admin:
        raise PermissionDenied("Réservé aux participants.")
    participation = get_object_or_404(
        Participation.objects.select_related("evenement", "utilisateur"),
        evenement_id=pk, utilisateur=request.user, statut__in=service.ACTIVES,
    )
    analyse = AnalyseInscription.objects.filter(participation=participation).first()
    if analyse is None or not analyse.question_visible:
        raise Http404("Aucune question en attente.")
    analyse.participation = participation
    return analyse


@login_required
@require_POST
def repondre(request, pk):
    analyse = _analyse_utilisateur(request, pk)
    form = ReponseForm(request.POST)
    if form.is_valid():
        service.repondre(analyse, form.cleaned_data["reponse"], request.user)
        messages.success(request, "Merci, votre réponse a été transmise à l'organisateur.")
    else:
        messages.error(request, "Écrivez votre réponse avant de l'envoyer.")
    return redirect(reverse("evenements:detail", args=[pk]))


@login_required
@require_POST
def ignorer(request, pk):
    analyse = _analyse_utilisateur(request, pk)
    if analyse.clarification == A.Clarification.PROPOSEE:
        service.ignorer(analyse)
    return redirect(reverse("evenements:detail", args=[pk]))
