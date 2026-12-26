from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from users.permissions import admin_required

from . import correction, forms, generation, ia, participation, presentation, publication
from . import ressources as service
from . import statistiques
from .models import ConfigurationDefis, Defi, Question, Reponse, Ressource
from .participation import ActionImpossible
from .permissions import evenement_gere, peut_gerer

S = Defi.Statut


def _objet(request, modele, pk):
    objet = get_object_or_404(modele.objects.select_related("evenement"), pk=pk, evenement__isnull=False)
    if not peut_gerer(request.user, objet.evenement):
        raise PermissionDenied
    return objet


def _commun(evenement, onglet):
    return {
        "evenement": evenement, "onglet": onglet,
        "nb_ressources": evenement.ressources.count(),
        "nb_defis": evenement.defis.exclude(statut__in=[S.ARCHIVE, S.REFUSE]).count(),
        "nb_verifications": Reponse.objects.filter(
            tentative__defi__evenement=evenement, statut=Reponse.Statut.A_VERIFIER,
        ).count(),
    }


def _studio(request, evenement, form=None):
    config = generation.configuration(evenement)
    defis = list(evenement.defis.select_related("cree_par").prefetch_related("questions", "references"))
    conseille, raison = generation.recommandation(evenement)
    ressources = list(evenement.ressources.all())
    exploitables = sum(r.est_exploitable for r in ressources)
    suffisant = sum(len(l["texte"]) for l in generation.passages(evenement)) >= generation.TEXTE_MIN
    return render(request, "defis/studio.html", {
        **_commun(evenement, "studio"), "config": config, "form": form or forms.ConfigurationForm(instance=config),
        "ouvrir_configuration": form is not None or config.pk is None,
        "brouillons": [d for d in defis if d.statut == S.BROUILLON],
        "publies": [d for d in defis if d.statut in (S.PUBLIE, S.DESACTIVE)],
        "refuses": [d for d in defis if d.statut == S.REFUSE], "archives": [d for d in defis if d.statut == S.ARCHIVE],
        "nb_ranges": sum(d.statut in (S.REFUSE, S.ARCHIVE) for d in defis), "conseille": conseille, "raison": raison, "exploitables": exploitables, "suffisant": suffisant,
        "en_analyse": sum(r.en_analyse and r.active for r in ressources), "ia_configuree": ia.configuree(),
    }, status=400 if form is not None else 200)


@admin_required
@require_GET
def studio(request, pk):
    return _studio(request, evenement_gere(request.user, pk))


@admin_required
@require_GET
def etat(request, pk):
    evenement = evenement_gere(request.user, pk)
    config = ConfigurationDefis.objects.filter(evenement=evenement).first()
    return JsonResponse({
        "generation": bool(config and config.en_generation), "message": config.generation_message if config else "",
        "ressources": [
            {"id": r.pk, "etat": r.analyse, "libelle": r.get_analyse_display(), "en_cours": r.en_analyse}
            for r in evenement.ressources.all()
        ],
    })


@admin_required
@require_POST
def configurer(request, pk):
    evenement = evenement_gere(request.user, pk)
    form = forms.ConfigurationForm(request.POST, instance=generation.configuration(evenement))
    if not form.is_valid():
        return _studio(request, evenement, form)
    config = form.instance
    if config.pk is None:
        form.save()
    else:
        with transaction.atomic():
            ConfigurationDefis.objects.select_for_update().get(pk=config.pk)
            config.save(update_fields=list(form.fields) + ["updated_at"])
    messages.success(request, "Configuration enregistrée.")
    if request.POST.get("suite") == "generer":
        return _generer(request, evenement)
    return redirect("defis:studio", pk=pk)


def _generer(request, evenement):
    config = generation.configuration(evenement)
    if not config.active:
        messages.error(request, "Activez les défis de cet événement avant de lancer la génération.")
        return redirect("defis:studio", pk=evenement.pk)
    try:
        lancee = generation.demarrer(
            evenement, request.user, force=request.POST.get("force") == "1", remplacer=request.POST.get("remplacer") == "1",
        )
        if not lancee:
            messages.info(request, "Une génération est déjà en cours.")
    except ia.IAIndisponible as exc:
        messages.error(request, str(exc))
    return redirect("defis:studio", pk=evenement.pk)


@admin_required
@require_POST
def generer(request, pk):
    return _generer(request, evenement_gere(request.user, pk))


@admin_required
@require_POST
def publier(request, pk):
    evenement = evenement_gere(request.user, pk)
    ids = [int(i) for i in request.POST.getlist("defi") if i.isdigit()]
    if not ids:
        messages.error(request, "Sélectionnez au moins un défi.")
        return redirect("defis:studio", pk=pk)
    try:
        publies = publication.publier(evenement, ids, request.user)
    except ActionImpossible as exc:
        messages.error(request, str(exc))
        return redirect("defis:studio", pk=pk)
    nombre = len(publies)
    if nombre:
        messages.success(request, f"{nombre} défi{'s' if nombre > 1 else ''} publié{'s' if nombre > 1 else ''}.")
    else:
        messages.error(request, "Aucun défi publié.")
    return redirect("defis:studio", pk=pk)


@admin_required
def ressources(request, pk):
    evenement = evenement_gere(request.user, pk)
    erreurs = []
    if request.method == "POST":
        demandes, erreurs = service.lire_requete(request)
        if not demandes and not erreurs:
            erreurs = ["Ajoutez au moins un fichier ou un lien."]
        if demandes:
            try:
                creees = service.ajouter(demandes, request.user, evenement)
                nombre = len(creees)
                messages.success(request, f"{nombre} ressource{'s' if nombre > 1 else ''} ajoutée{'s' if nombre > 1 else ''}.")
            except service.RessourceInvalide as exc:
                erreurs.append(str(exc))
        if not erreurs:
            return redirect("defis:ressources", pk=pk)
    return render(request, "defis/ressources.html", {
        **_commun(evenement, "ressources"), "ressources": evenement.ressources.select_related("ajoutee_par"),
        "erreurs_ressources": erreurs, **service.contexte(),
    }, status=400 if erreurs else 200)


@admin_required
def ressource_modifier(request, pk):
    ressource = _objet(request, Ressource, pk)
    form = forms.RessourceForm(request.POST or None, request.FILES or None, instance=ressource)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            service.modifier(
                ressource, d["titre"], d["description"], d["type"], d.get("url", ""), d.get("texte_fourni", ""), d.get("fichier"),
            )
        except service.RessourceInvalide as exc:
            form.add_error("fichier" if ressource.fichier else "url", str(exc))
        else:
            messages.success(request, "Ressource modifiée.")
            return redirect("defis:ressources", pk=ressource.evenement_id)
    return render(request, "defis/ressource.html", {
        **_commun(ressource.evenement, "ressources"), "ressource": ressource, "form": form, "extraits": ressource.extraits.all()[:30],
        "total_extraits": ressource.extraits.count(),
    })


@admin_required
@require_POST
def ressource_action(request, pk):
    ressource = _objet(request, Ressource, pk)
    action = request.POST.get("action")
    if action == "supprimer":
        titre = ressource.titre
        ressource.delete()
        messages.success(request, f"Ressource « {titre} » supprimée.")
    elif action in ("activer", "desactiver"):
        ressource.active = action == "activer"
        ressource.save(update_fields=["active", "updated_at"])
        messages.success(request, f"Ressource « {ressource.titre} » {'activée' if ressource.active else 'désactivée'}.")
    elif action == "analyser":
        if ressource.en_analyse:
            messages.info(request, "Cette ressource est déjà en cours d'analyse.")
        else:
            service.planifier(ressource)
            messages.success(request, f"Analyse de « {ressource.titre} » relancée.")
    else:
        raise Http404
    return redirect("defis:ressources", pk=ressource.evenement_id)


@admin_required
@require_GET
def ressource_fichier(request, pk):
    ressource = _objet(request, Ressource, pk)
    if not ressource.fichier or not ressource.fichier.storage.exists(ressource.fichier.name):
        raise Http404
    reponse = FileResponse(
        ressource.fichier.open("rb"), as_attachment=True, filename=ressource.nom_original, content_type="application/octet-stream",
    )
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["Cache-Control"] = "private, no-store"
    return reponse


@admin_required
def defi_modifier(request, pk):
    defi = _objet(request, Defi, pk)
    modifiable = defi.statut == S.BROUILLON
    questions = list(defi.questions.all())
    form = forms.DefiForm(request.POST or None, instance=defi)
    erreurs = []
    if request.method == "POST":
        if not modifiable:
            raise PermissionDenied
        for question in questions:
            erreurs += forms.lire_question(question, request.POST)
        a_supprimer = {int(i) for i in request.POST.getlist("supprimer_question") if i.isdigit()}
        gardees = [q for q in questions if q.pk not in a_supprimer]
        if not gardees:
            erreurs.append("Un défi doit garder au moins une question.")
        if form.is_valid() and not erreurs:
            with transaction.atomic():
                verrou = Defi.objects.select_for_update().get(pk=pk)
                if verrou.statut != S.BROUILLON:
                    raise PermissionDenied
                form.save()
                Question.objects.filter(defi=defi, pk__in=a_supprimer).delete()
                for question in gardees:
                    question.save()
                publication.noter_action(defi, "Modifié", request.user)
            messages.success(request, "Brouillon enregistré.")
            return redirect("defis:defi_apercu", pk=pk)
    return render(request, "defis/defi_formulaire.html", {
        **_commun(defi.evenement, "studio"), "defi": defi, "form": form, "erreurs": erreurs, "modifiable": modifiable,
        "questions": [{
            "q": q, "lignes": forms.lignes_question(q), "acceptees": "\n".join(q.solution.get("acceptees") or []),
        } for q in questions],
        "references": defi.references.all(),
    }, status=400 if request.method == "POST" else 200)


@admin_required
@require_GET
def defi_apercu(request, pk):
    defi = _objet(request, Defi, pk)
    return render(request, "defis/apercu.html", {
        **_commun(defi.evenement, "studio"), "defi": defi,
        "questions": [
            {"vue": presentation.question(q, {}, f"apercu-{q.pk}"), "q": q, "solution": presentation.solution(q)}
            for q in defi.questions.all()
        ],
        "references": defi.references.all(), "journal": defi.journal.select_related("auteur")[:30],
        "versions": Defi.objects.filter(famille=defi.famille).exclude(pk=defi.pk).order_by("-version"),
    })


@admin_required
@require_POST
def defi_action(request, pk):
    defi = _objet(request, Defi, pk)
    action = request.POST.get("action")
    try:
        if action in publication.TRANSITIONS:
            defi = publication.changer(defi, action, request.user)
            messages.success(request, f"« {defi.titre} » : {defi.get_statut_display().lower()}.")
        elif action == "supprimer":
            publication.supprimer(defi)
            messages.success(request, f"« {defi.titre} » supprimé.")
        elif action in ("dupliquer", "version"):
            copie = publication.copier(defi, request.user, nouvelle_version=action == "version")
            return redirect("defis:defi_modifier", pk=copie.pk)
        elif action == "regenerer":
            if defi.statut != S.BROUILLON:
                raise ActionImpossible("Seul un brouillon peut être régénéré.")
            if not generation.demarrer(defi.evenement, request.user, force=True, defi=defi):
                messages.info(request, "Une génération est déjà en cours.")
        else:
            raise Http404
    except (ActionImpossible, ia.IAIndisponible) as exc:
        messages.error(request, str(exc))
    return redirect("defis:studio", pk=defi.evenement_id)


@admin_required
@require_GET
def verifications(request, pk):
    evenement = evenement_gere(request.user, pk)
    participation.debloquer(evenement)
    reponses = Reponse.objects.filter(
        tentative__defi__evenement=evenement, statut=Reponse.Statut.A_VERIFIER,
    ).select_related("tentative__utilisateur", "tentative__defi", "question").order_by("tentative__soumise_le", "question__ordre")
    return render(request, "defis/verifications.html", {
        **_commun(evenement, "verifications"),
        "reponses": [{"r": r, "attendu": presentation.solution(r.question)} for r in reponses[:50]],
    })


@admin_required
@require_POST
def reponse_valider(request, pk):
    reponse = get_object_or_404(Reponse.objects.select_related("tentative__defi__evenement", "question"), pk=pk)
    evenement = reponse.tentative.defi.evenement
    if not peut_gerer(request.user, evenement):
        raise PermissionDenied
    if reponse.statut != Reponse.Statut.A_VERIFIER:
        messages.info(request, "Cette réponse est déjà corrigée.")
        return redirect("defis:verifications", pk=evenement.pk)
    form = forms.CorrectionForm(request.POST, maximum=reponse.question.points)
    if form.is_valid():
        correction.valider(reponse, form.cleaned_data["points"], form.cleaned_data["retour"], request.user)
        messages.success(request, "Correction enregistrée.")
    else:
        messages.error(request, f"La note doit être comprise entre 0 et {reponse.question.points}.")
    return redirect("defis:verifications", pk=evenement.pk)


@admin_required
@require_GET
def resultats(request, pk):
    evenement = evenement_gere(request.user, pk)
    participation.debloquer(evenement)
    config = generation.configuration(evenement)
    return render(request, "defis/resultats.html", {
        **_commun(evenement, "resultats"), "config": config, "stats": statistiques.statistiques(evenement),
        "classement": statistiques.classement(evenement, config.classement_temps)[:20] if config.classement else [],
    })
