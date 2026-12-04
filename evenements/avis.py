"""EV-11 — Avis et note après l'événement.

Toute la logique métier des avis est ici (et non dans les vues), pour être
testée unitairement et réutilisée par la commande `envoyer_rappels`.

Règles de gestion :
- RG-20 : seul un utilisateur dont la participation est CONFIRMEE avec present=True
          peut donner un avis (ni absent, ni liste d'attente, ni administrateur) ;
- RG-21 : l'avis n'est possible qu'après la fin de l'événement (date_fin, ou date de
          début s'il n'y a pas de fin), jamais sur un événement annulé ou en brouillon ;
- RG-22 : un seul avis par participation : un second envoi met à jour le premier ;
- RG-23 : l'avis est modifiable et supprimable par son auteur pendant 7 jours
          après sa création, puis verrouillé ;
- RG-24 : note entière de 1 à 5 obligatoire, commentaire facultatif (1000 caractères) ;
- RG-25 : moyenne arrondie à 1 décimale avec le nombre d'avis, rien si aucun avis ;
- RG-26 : invitation « Donnez votre avis » envoyée une seule fois à chaque participant
          présent, à partir du lendemain de la fin de l'événement.
"""

from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Q
from django.utils import timezone

from . import services
from .models import AvisEvenement, Evenement, Notification, Participation, arrondir_note

S = Participation.Statut

# Les événements terminés depuis plus longtemps ne reçoivent plus d'invitation
# (évite d'inviter tout l'historique lors de la mise en service).
DELAI_MAX_INVITATION = timedelta(days=30)


class AvisImpossible(Exception):
    """Action refusée : le message est affiché tel quel à l'utilisateur."""


# ----------------------------------------------------------------------
# Contrôles
# ----------------------------------------------------------------------
def _evenement_visible(evenement_id):
    """Événement non brouillon (un brouillon est introuvable pour un utilisateur)."""
    evenement = Evenement.objects.get(pk=evenement_id)
    if evenement.est_brouillon:
        raise Evenement.DoesNotExist
    return evenement


def _participation_autorisee(evenement, utilisateur, maintenant):
    """Renvoie la participation qui permet de donner un avis, sinon lève AvisImpossible."""
    if getattr(utilisateur, "is_admin", False):
        raise AvisImpossible("Un administrateur ne peut pas donner d'avis sur un événement.")
    if evenement.est_annule:
        raise AvisImpossible("Impossible de donner un avis : cet événement est annulé.")
    if not evenement.est_publie:
        raise AvisImpossible("Impossible de donner un avis sur cet événement.")
    fin = evenement.fin_effective
    if fin is None or fin >= maintenant:
        raise AvisImpossible("Vous pourrez donner votre avis après la fin de l'événement.")
    participation = (
        Participation.objects.filter(evenement=evenement, utilisateur=utilisateur, statut=S.CONFIRMEE)
        .select_related("evenement").first()
    )
    if participation is None or not participation.present:
        raise AvisImpossible("Seuls les participants dont la présence a été validée peuvent donner un avis.")
    return participation


def _avis_de(participation):
    return AvisEvenement.objects.filter(participation=participation).first()


def peut_donner_avis(evenement, utilisateur, maintenant=None):
    """True si l'utilisateur peut créer (ou a pu créer) un avis sur cet événement."""
    try:
        _participation_autorisee(evenement, utilisateur, maintenant or timezone.now())
    except AvisImpossible:
        return False
    return True


# ----------------------------------------------------------------------
# Actions publiques
# ----------------------------------------------------------------------
def enregistrer_avis(evenement_id, utilisateur, note, commentaire=""):
    """Crée l'avis de l'utilisateur, ou met à jour celui qu'il a déjà donné.

    Renvoie (avis, cree) : cree vaut True pour un nouvel avis, False pour une modification.
    Lève Evenement.DoesNotExist (événement absent ou brouillon) ou AvisImpossible.
    """
    try:
        note = int(note)
    except (TypeError, ValueError):
        raise AvisImpossible("Choisissez une note de 1 à 5 étoiles.")
    if not AvisEvenement.NOTE_MIN <= note <= AvisEvenement.NOTE_MAX:
        raise AvisImpossible("Choisissez une note de 1 à 5 étoiles.")
    commentaire = (commentaire or "").strip()
    if len(commentaire) > AvisEvenement.LONGUEUR_COMMENTAIRE:
        raise AvisImpossible(
            f"Le commentaire ne doit pas dépasser {AvisEvenement.LONGUEUR_COMMENTAIRE} caractères."
        )

    maintenant = timezone.now()
    evenement = _evenement_visible(evenement_id)
    participation = _participation_autorisee(evenement, utilisateur, maintenant)

    avis = _avis_de(participation)
    if avis is not None:
        if not avis.est_modifiable(maintenant):
            raise AvisImpossible("Votre avis ne peut plus être modifié : le délai de 7 jours est dépassé.")
        avis.note = note
        avis.commentaire = commentaire
        avis.save(update_fields=["note", "commentaire", "updated_at"])
        return avis, False

    try:
        with transaction.atomic():
            avis = AvisEvenement.objects.create(participation=participation, note=note, commentaire=commentaire)
    except IntegrityError:
        # Deux envois simultanés : l'avis existe déjà, on le met à jour (jamais de doublon)
        avis = _avis_de(participation)
        if avis is None:
            raise
        avis.note = note
        avis.commentaire = commentaire
        avis.save(update_fields=["note", "commentaire", "updated_at"])
        return avis, False
    return avis, True


def supprimer_avis(evenement_id, utilisateur):
    """Supprime l'avis de l'utilisateur pendant les 7 jours qui suivent sa création."""
    if getattr(utilisateur, "is_admin", False):
        raise AvisImpossible("Un administrateur ne peut pas donner d'avis sur un événement.")
    evenement = _evenement_visible(evenement_id)
    avis = (
        AvisEvenement.objects.filter(
            participation__evenement=evenement, participation__utilisateur=utilisateur,
        ).first()
    )
    if avis is None:
        raise AvisImpossible("Vous n'avez pas donné d'avis sur cet événement.")
    if not avis.est_modifiable():
        raise AvisImpossible("Votre avis ne peut plus être supprimé : le délai de 7 jours est dépassé.")
    avis.delete()


# ----------------------------------------------------------------------
# Lecture : statistiques et liste des avis
# ----------------------------------------------------------------------
def statistiques(evenement):
    """Note moyenne (arrondie à 1 décimale), nombre d'avis et répartition 5★ -> 1★.

    Compatible Oracle : aggregate() sans GROUP BY, et répartition regroupée
    uniquement sur la note (jamais sur le commentaire, de type NCLOB).
    """
    avis = AvisEvenement.objects.filter(participation__evenement=evenement).order_by()
    agregats = avis.aggregate(moyenne=Avg("note"), nb=Count("pk"))
    nb = agregats["nb"] or 0
    par_note = {ligne["note"]: ligne["n"] for ligne in avis.values("note").annotate(n=Count("pk"))}
    repartition = []
    for note in range(AvisEvenement.NOTE_MAX, AvisEvenement.NOTE_MIN - 1, -1):
        n = par_note.get(note, 0)
        repartition.append({"note": note, "nb": n, "pct": round(n * 100 / nb) if nb else 0})
    return {
        "nb": nb,
        "moyenne": arrondir_note(agregats["moyenne"]) if nb else None,
        "repartition": repartition,
    }


def liste_avis(evenement):
    """Avis d'un événement, du plus récent au plus ancien, avec leur auteur (une requête)."""
    return list(
        AvisEvenement.objects.filter(participation__evenement=evenement)
        .select_related("participation__utilisateur")
        .order_by("-created_at", "-pk")
    )


def contexte_fiche(evenement, utilisateur):
    """Données du bloc « Avis » de la fiche d'un événement.

    - visible : événement publié et terminé (jamais pour un brouillon ou un annulé) ;
    - peut_noter : l'utilisateur est un participant présent (formulaire affiché) ;
    - mon_avis : son avis s'il en a déjà donné un.
    """
    if not (evenement.est_publie and evenement.est_termine):
        return {"visible": False}
    contexte = {
        "visible": True,
        "stats": statistiques(evenement),
        "liste": liste_avis(evenement),
        "peut_noter": False,
        "mon_avis": None,
    }
    if not getattr(utilisateur, "is_admin", False):
        contexte["peut_noter"] = peut_donner_avis(evenement, utilisateur)
        if contexte["peut_noter"]:
            contexte["mon_avis"] = next(
                (a for a in contexte["liste"] if a.participation.utilisateur_id == utilisateur.pk), None
            )
    return contexte


# ----------------------------------------------------------------------
# Invitation automatique (envoyer_rappels + déclenchement automatique)
# ----------------------------------------------------------------------
def _debut_du_jour(maintenant):
    """Aujourd'hui à 00:00, heure de Tunis."""
    jour = timezone.localtime(maintenant).date()
    return timezone.make_aware(datetime.combine(jour, time.min))


def envoyer_invitations_avis(maintenant=None):
    """Envoie « Donnez votre avis » aux participants présents, le lendemain de la fin.

    Une seule fois par participation (indicateur invitation_avis_envoyee).
    Renvoie le nombre d'invitations envoyées.
    """
    maintenant = maintenant or timezone.now()
    limite = _debut_du_jour(maintenant)        # fin la veille ou avant
    plancher = maintenant - DELAI_MAX_INVITATION
    fin_passee = (
        Q(evenement__date_fin__isnull=False, evenement__date_fin__lt=limite,
          evenement__date_fin__gte=plancher)
        | Q(evenement__date_fin__isnull=True, evenement__date_evenement__lt=limite,
            evenement__date_evenement__gte=plancher)
    )
    with transaction.atomic():
        dues = list(
            Participation.objects.select_related("evenement", "utilisateur")
            .filter(
                statut=S.CONFIRMEE, present=True, invitation_avis_envoyee=False,
                evenement__statut=Evenement.Statut.PUBLIE,
            )
            .filter(fin_passee)
        )
        nb = 0
        for p in dues:
            evt = p.evenement
            if p.avis_existant is not None:   # avis déjà donné : inutile d'inviter
                continue
            services.notifier(
                [p.utilisateur], evt, Notification.Type.AVIS_DEMANDE,
                f"Donnez votre avis : {evt.titre}",
                f"Vous avez participé à « {evt.titre} » le "
                f"{timezone.localtime(evt.date_evenement):%d/%m/%Y}. Notez l'événement de 1 à 5 étoiles "
                "et laissez un commentaire : votre avis reste modifiable pendant 7 jours.",
            )
            nb += 1
        if dues:
            Participation.objects.filter(pk__in=[p.pk for p in dues]).update(invitation_avis_envoyee=True)
    return nb