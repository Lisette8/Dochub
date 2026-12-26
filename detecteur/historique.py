from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from evenements.models import Participation

from .models import CRITERES_EVALUATION, Critere, EvaluationParticipant

ANCIENNETE = timedelta(days=730)

AUCUN, FAVORABLE, NEUTRE, ISOLE, A_EXAMINER = "AUCUN", "FAVORABLE", "NEUTRE", "ISOLE", "A_EXAMINER"


def _participations_passees(utilisateur, exclure_evenement_id=None):
    maintenant = timezone.now()
    qs = (Participation.objects.filter(utilisateur=utilisateur, statut=Participation.Statut.CONFIRMEE)
          .filter(Q(evenement__date_fin__lt=maintenant) | Q(evenement__date_fin__isnull=True, evenement__date_evenement__lt=maintenant))
          .select_related("evenement"))
    if exclure_evenement_id:
        qs = qs.exclude(evenement_id=exclure_evenement_id)
    return list(qs)


def _evenements_pointes(evenement_ids):
    return set(
        Participation.objects.filter(evenement_id__in=evenement_ids, present=True)
        .values_list("evenement_id", flat=True).distinct()
    )


def analyser(utilisateur, exclure_evenement_id=None):
    maintenant = timezone.now()
    passees = _participations_passees(utilisateur, exclure_evenement_id)
    pointes = _evenements_pointes([p.evenement_id for p in passees])
    fiables = [p for p in passees if p.evenement_id in pointes]
    presences = sum(1 for p in fiables if p.present)
    absences = len(fiables) - presences

    evaluations = list(
        EvaluationParticipant.objects.filter(participation__utilisateur=utilisateur)
        .exclude(participation__evenement_id=exclure_evenement_id)
        .select_related("participation__evenement")
    )
    compteurs = {nom: {c.value: 0 for c in Critere} for nom, _ in CRITERES_EVALUATION}
    incidents = 0
    evenements_negatifs = set()
    poids_negatif = 0.0
    anciennes = 0
    for evaluation in evaluations:
        for nom, _ in CRITERES_EVALUATION:
            compteurs[nom][getattr(evaluation, nom)] += 1
        recente = maintenant - evaluation.modifie_le <= ANCIENNETE
        if not recente:
            anciennes += 1
        if evaluation.incident_documente:
            incidents += 1
        if evaluation.points_negatifs:
            evenements_negatifs.add(evaluation.participation.evenement_id)
            poids_negatif += 1.0 if recente else 0.5

    facteurs = []
    if passees:
        facteurs.append(f"{len(passees)} participation{'s' if len(passees) > 1 else ''} à des événements terminés")
    if fiables:
        facteurs.append(f"Présence pointée : {presences} sur {len(fiables)} événement{'s' if len(fiables) > 1 else ''} avec pointage")
    non_pointes = len(passees) - len(fiables)
    if non_pointes:
        facteurs.append(f"{non_pointes} événement{'s' if non_pointes > 1 else ''} sans pointage, non pris en compte pour la présence")
    if evaluations:
        facteurs.append(f"{len(evaluations)} évaluation{'s' if len(evaluations) > 1 else ''} d'organisateurs")
    for nom, libelle in CRITERES_EVALUATION:
        c = compteurs[nom]
        if c[Critere.NON] or c[Critere.PARTIEL]:
            facteurs.append(f"{libelle} : {c[Critere.OUI]} oui, {c[Critere.PARTIEL]} partiellement, {c[Critere.NON]} non")
    if incidents:
        facteurs.append(f"{incidents} incident{'s' if incidents > 1 else ''} documenté{'s' if incidents > 1 else ''}")
    if anciennes:
        facteurs.append(f"{anciennes} évaluation{'s' if anciennes > 1 else ''} de plus de 2 ans, pondérée{'s' if anciennes > 1 else ''} à moitié")

    taux = round(presences / len(fiables), 2) if fiables else None
    if not passees and not evaluations:
        etat = AUCUN
        explication = "Aucune participation passée : l'absence d'historique n'est pas un indice."
    elif len(evenements_negatifs) >= 2 and poids_negatif >= 1.5:
        etat = A_EXAMINER
        explication = (
            "Des points négatifs ont été relevés lors de plusieurs événements distincts. "
            "Consultez les faits avant toute décision."
        )
    elif evenements_negatifs:
        etat = ISOLE
        explication = "Un élément négatif isolé : il ne constitue pas à lui seul une preuve de comportement abusif."
    elif evaluations or (taux is not None and taux >= 0.7):
        etat = FAVORABLE
        explication = "Les participations passées et les évaluations disponibles ne signalent aucun problème."
    else:
        etat = NEUTRE
        explication = "Historique sans élément significatif."

    return {
        "etat": etat,
        "explication": explication,
        "facteurs": facteurs,
        "nb_participations": len(passees),
        "nb_pointees": len(fiables),
        "presences": presences,
        "absences": absences,
        "taux_presence": taux,
        "nb_evaluations": len(evaluations),
        "incidents": incidents,
        "evenements_negatifs": len(evenements_negatifs),
    }


def evaluations_visibles(utilisateur, lecteur):
    return (EvaluationParticipant.objects.filter(participation__utilisateur=utilisateur,
                                                 participation__evenement__cree_par=lecteur)
            .select_related("participation__evenement", "auteur").prefetch_related("rectifications"))
