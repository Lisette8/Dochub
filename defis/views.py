from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from evenements.models import Evenement

from . import participation, presentation, statistiques
from .forms import PseudonymeForm
from .models import ConfigurationDefis, Defi, ProfilDefis, Tentative
from .participation import ActionImpossible
from .permissions import participe, peut_gerer

ST = Tentative.Statut


def _tentative(request, pk):
    return get_object_or_404(
        Tentative.objects.select_related("defi__evenement"), pk=pk, utilisateur=request.user,
    )


def _participable(request, tentative):
    evenement = tentative.defi.evenement
    if not (participation.defis_actifs(evenement) and participe(request.user, evenement)):
        raise Http404


@login_required
@require_GET
def mes_defis(request):
    if request.user.is_admin:
        return redirect("evenements:gestion")
    groupes = []
    for evenement in participation.evenements_accessibles(request.user):
        lignes = participation.liste(evenement, request.user)
        termines = sum(l["code"] in ("corrige", "termine", "soumis", "verifier") for l in lignes)
        groupes.append({
            "evenement": evenement, "lignes": lignes, "termines": termines, "total": len(lignes),
            "part": round(termines * 100 / len(lignes)) if lignes else 0,
        })
    return render(request, "defis/mes_defis.html", {"groupes": groupes})


@login_required
@require_GET
def evenement(request, pk):
    evt = get_object_or_404(Evenement, pk=pk)
    if not (participation.defis_actifs(evt) and participe(request.user, evt)):
        raise Http404
    config = evt.configuration_defis
    profil = ProfilDefis.objects.filter(evenement=evt, utilisateur=request.user).first()
    return render(request, "defis/evenement.html", {
        "evenement": evt, "lignes": participation.liste(evt, request.user),
        "classement": participation.peut_voir_classement(request.user, evt, config),
        "pseudo_actif": config.classement, "profil": profil,
    })


@login_required
@require_POST
def pseudonyme(request, pk):
    evt = get_object_or_404(Evenement, pk=pk)
    if not (participation.defis_actifs(evt) and participe(request.user, evt)):
        raise Http404
    form = PseudonymeForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Le pseudonyme doit contenir entre 3 et 40 caractères.")
    else:
        choisi = form.cleaned_data["pseudonyme"]
        pris = {
            p.casefold() for p in ProfilDefis.objects.filter(evenement=evt).exclude(utilisateur=request.user)
            .values_list("pseudonyme", flat=True)
        }
        if choisi.casefold() in pris:
            messages.error(request, "Ce pseudonyme est déjà pris.")
        else:
            profil = participation.profil(evt, request.user)
            profil.pseudonyme = choisi
            profil.save(update_fields=["pseudonyme"])
            messages.success(request, "Pseudonyme enregistré.")
    return redirect("defis:evenement", pk=pk)


@login_required
@require_GET
def classement(request, pk):
    evt = get_object_or_404(Evenement, pk=pk)
    config = ConfigurationDefis.objects.filter(evenement=evt).first()
    if not participation.peut_voir_classement(request.user, evt, config):
        raise Http404
    lignes = statistiques.classement(evt, config.classement_temps)
    for ligne in lignes:
        ligne["moi"] = ligne["utilisateur_id"] == request.user.pk
    return render(request, "defis/classement.html", {
        "evenement": evt, "lignes": lignes, "avec_temps": config.classement_temps,
        "gestion": peut_gerer(request.user, evt), "participant": participe(request.user, evt),
    })


@login_required
@require_POST
def commencer(request, pk):
    defi = participation.defi_accessible(request.user, pk)
    if defi is None:
        raise Http404
    try:
        tentative = participation.commencer(defi, request.user)
    except ActionImpossible as exc:
        messages.error(request, str(exc))
        return redirect("defis:evenement", pk=defi.evenement_id)
    return redirect("defis:repondre", pk=tentative.pk)


@login_required
@require_GET
@never_cache
def repondre(request, pk):
    participation.cloturer_expirees(pk=pk, utilisateur=request.user)
    tentative = _tentative(request, pk)
    if not tentative.est_en_cours:
        return redirect("defis:resultat", pk=pk)
    _participable(request, tentative)
    questions = [
        presentation.question(r.question, r.contenu, f"{tentative.pk}-{r.question_id}")
        for r in tentative.reponses.select_related("question")
    ]
    restant = max(0, int((tentative.limite_le - timezone.now()).total_seconds())) if tentative.limite_le else None
    return render(request, "defis/repondre.html", {
        "tentative": tentative, "defi": tentative.defi, "evenement": tentative.defi.evenement, "questions": questions,
        "restant": restant,
    })


@login_required
@require_POST
def enregistrer(request, pk):
    tentative = _tentative(request, pk)
    _participable(request, tentative)
    try:
        participation.sauvegarder(tentative, request.POST)
    except ActionImpossible as exc:
        return JsonResponse({"ok": False, "erreur": str(exc)}, status=409)
    return JsonResponse({"ok": True})


@login_required
@require_POST
def soumettre(request, pk):
    tentative = _tentative(request, pk)
    _participable(request, tentative)
    try:
        participation.soumettre(tentative, request.POST)
        messages.success(request, f"Défi « {tentative.defi.titre} » soumis.")
    except ActionImpossible as exc:
        messages.warning(request, str(exc))
    return redirect("defis:resultat", pk=pk)


@login_required
@require_GET
@never_cache
def resultat(request, pk):
    participation.cloturer_expirees(pk=pk, utilisateur=request.user)
    tentative = _tentative(request, pk)
    if tentative.est_en_cours:
        return redirect("defis:repondre", pk=pk)
    participation.debloquer(tentative.defi.evenement)
    tentative.refresh_from_db()
    defi = tentative.defi
    corrigee = tentative.statut == ST.CORRIGEE
    nombre = Tentative.objects.filter(defi=defi, utilisateur=request.user).count()
    encore = (
        defi.statut == Defi.Statut.PUBLIE and nombre < defi.tentatives_max
        and participation.disponibilite(defi)[0] == "ouvert"
        and participation.defi_accessible(request.user, defi.pk) is not None
    )
    lignes = []
    for r in tentative.reponses.select_related("question"):
        ligne = {"question": r.question, "reponse": presentation.reponse(r.question, r.contenu)}
        if corrigee:
            ligne.update(points=r.points, retour=r.retour, assistee=r.origine == r.Origine.IA)
            if not encore:
                ligne.update(solution=presentation.solution(r.question), explication=r.question.explication)
        lignes.append(ligne)
    return render(request, "defis/resultat.html", {
        "tentative": tentative, "defi": defi, "evenement": defi.evenement, "lignes": lignes, "corrigee": corrigee,
        "encore": encore, "restantes": defi.tentatives_max - nombre,
        "references": defi.references.all() if corrigee and not encore else [],
        "retour_possible": participation.defis_actifs(defi.evenement) and participe(request.user, defi.evenement),
        "en_correction": tentative.statut == ST.SOUMISE,
    })
