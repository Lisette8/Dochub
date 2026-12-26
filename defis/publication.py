from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from evenements.models import Participation
from notifications.models import Notification
from notifications.service import noter

from .models import ConfigurationDefis, Defi, JournalDefi, Question, ReferenceDefi
from .participation import ActionImpossible

S = Defi.Statut


def noter_action(defi, action, utilisateur, detail=""):
    JournalDefi.objects.create(defi=defi, action=action, auteur=utilisateur, detail=detail[:500])


def publier(evenement, ids, utilisateur):
    publies = []
    with transaction.atomic():
        config = next(iter(ConfigurationDefis.objects.select_for_update().filter(evenement=evenement)), None)
        if config is None or not config.active:
            raise ActionImpossible("Activez les défis de cet événement avant de publier.")
        defis = Defi.objects.select_for_update().filter(evenement=evenement, pk__in=ids, statut=S.BROUILLON)
        for defi in defis:
            if not defi.questions.exists():
                continue
            defi.statut = S.PUBLIE
            defi.publie_le = timezone.now()
            defi.save(update_fields=["statut", "publie_le", "updated_at"])
            noter_action(defi, "Publié", utilisateur)
            for ancienne in Defi.objects.filter(famille=defi.famille, statut__in=[S.PUBLIE, S.DESACTIVE]).exclude(pk=defi.pk):
                ancienne.statut = S.ARCHIVE
                ancienne.save(update_fields=["statut", "updated_at"])
                noter_action(ancienne, "Archivé", utilisateur, f"Remplacé par la version {defi.version}")
            publies.append(defi)
    if publies and evenement.est_publie:
        nombre = len(publies)
        titre = (f"Nouveau défi : « {publies[0].titre} »" if nombre == 1 else f"{nombre} nouveaux défis") + f" · {evenement.titre}"
        lien = reverse("defis:evenement", args=[evenement.pk])
        for p in evenement.participations.filter(statut=Participation.Statut.CONFIRMEE).select_related("utilisateur"):
            noter(p.utilisateur, titre, lien, Notification.Niveau.EVENEMENT)
    return publies


TRANSITIONS = {
    "refuser": ({S.BROUILLON}, S.REFUSE, "Refusé"),
    "reprendre": ({S.REFUSE}, S.BROUILLON, "Remis en brouillon"),
    "desactiver": ({S.PUBLIE}, S.DESACTIVE, "Désactivé"),
    "reactiver": ({S.DESACTIVE}, S.PUBLIE, "Réactivé"),
    "archiver": ({S.DESACTIVE}, S.ARCHIVE, "Archivé"),
}


def changer(defi, action, utilisateur):
    origines, cible, libelle = TRANSITIONS[action]
    with transaction.atomic():
        defi = Defi.objects.select_for_update().get(pk=defi.pk)
        if defi.statut not in origines:
            raise ActionImpossible("Cette action n'est plus possible pour ce défi.")
        defi.statut = cible
        defi.save(update_fields=["statut", "updated_at"])
        noter_action(defi, libelle, utilisateur)
    return defi


def supprimer(defi):
    if defi.statut not in (S.BROUILLON, S.REFUSE) or defi.tentatives.exists():
        raise ActionImpossible("Seul un brouillon peut être supprimé : désactivez ce défi.")
    defi.delete()


def copier(defi, utilisateur, nouvelle_version=False):
    champs = [
        "type", "titre", "consigne", "contexte", "difficulte", "langue", "explication", "duree", "duree_limitee",
        "tentatives_max", "moment", "description_seule", "confiance",
    ]
    with transaction.atomic():
        copie = Defi(evenement=defi.evenement, cree_par=utilisateur, **{c: getattr(defi, c) for c in champs})
        if nouvelle_version:
            existante = Defi.objects.filter(famille=defi.famille, statut=S.BROUILLON).first()
            if existante is not None:
                return existante
            copie.famille = defi.famille
            copie.version = defi.prochaine_version()
        else:
            copie.titre = f"{defi.titre[:190]} (copie)"
        copie.save()
        for q in defi.questions.all():
            Question.objects.create(defi=copie, **{
                c: getattr(q, c)
                for c in ("ordre", "type", "enonce", "options", "solution", "criteres", "explication", "notion", "points")
            })
        for r in defi.references.all():
            ReferenceDefi.objects.create(
                defi=copie, ressource=r.ressource, source=r.source, repere=r.repere, citation=r.citation,
            )
        noter_action(copie, "Nouvelle version" if nouvelle_version else "Dupliqué", utilisateur,
                     f"D'après « {defi.titre} », version {defi.version}")
    return copie
