"""EV-02 / EV-07 — Inscriptions et liste d'attente intelligente.

Toute la logique métier des inscriptions est ici (et non dans les vues),
pour être testée unitairement et réutilisée par l'admin et les commandes.

Machine à états d'une Participation :

    (inscription, place libre) ─────────────► CONFIRMEE ──(désinscription)──► ANNULEE
    (inscription, complet) ──► LISTE_ATTENTE                                      ▲
                                   │  (une place se libère, ordre d'arrivée)      │
                                   ▼                                              │
                                PROPOSEE ──(confirme avant 24 h)──► CONFIRMEE     │
                                   └──────(refuse ou 24 h dépassées)──────────────┘
                                          → la place est proposée au suivant

Règles garanties :
- le nombre de places occupées (CONFIRMEE + PROPOSEE) ne dépasse jamais la capacité ;
- les places libérées sont proposées dans l'ordre d'arrivée (date d'inscription) ;
- chaque opération verrouille la ligne de l'événement (select_for_update) :
  deux actions simultanées ne peuvent pas attribuer la même place.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import services
from .models import Evenement, Notification, Participation

DELAI_CONFIRMATION = timedelta(hours=24)

S = Participation.Statut


class InscriptionImpossible(Exception):
    """Action refusée : le message est affiché tel quel à l'utilisateur."""


# ----------------------------------------------------------------------
# Outils internes (à appeler dans une transaction, événement verrouillé)
# ----------------------------------------------------------------------
def _verrouiller(evenement_id):
    """Relit l'événement en verrouillant sa ligne jusqu'à la fin de la transaction."""
    return Evenement.objects.select_for_update().get(pk=evenement_id)


def _participation_verrouillee(**filtres):
    """Participation active correspondant aux filtres, verrouillée jusqu'à la fin de la transaction.

    Oracle refuse select_for_update() avec LIMIT / OFFSET : on n'utilise donc ni
    .first() ni de découpage [:n]. Il ne peut y avoir qu'une ligne au plus
    (contrainte d'unicité événement / utilisateur) : on lit simplement la liste.
    """
    lignes = list(Participation.objects.select_for_update().filter(**filtres).order_by())
    return lignes[0] if lignes else None


def _places_occupees(evenement):
    return evenement.participations.filter(statut__in=[S.CONFIRMEE, S.PROPOSEE]).count()


def _file_attente(evenement):
    """Liste d'attente dans l'ordre d'arrivée."""
    return evenement.participations.filter(statut=S.LISTE_ATTENTE).order_by("date_inscription", "pk")


def _remplir_places(evenement, maintenant):
    """Propose les places libres aux premières personnes de la liste d'attente.

    Renvoie la liste des participations passées à PROPOSEE.
    """
    if not evenement.est_publie or not evenement.date_evenement or evenement.date_evenement <= maintenant:
        return []
    attente = _file_attente(evenement)
    if evenement.capacite is None:
        candidats = list(attente)
    else:
        libres = evenement.capacite - _places_occupees(evenement)
        if libres <= 0:
            return []
        candidats = list(attente[:libres])

    # La proposition expire au bout de 24 h, et au plus tard au début de l'événement
    expiration = min(maintenant + DELAI_CONFIRMATION, evenement.date_evenement)
    for participation in candidats:
        participation.statut = S.PROPOSEE
        participation.expiration_proposition = expiration
        participation.save(update_fields=["statut", "expiration_proposition"])
    return candidats


def _date(valeur):
    return timezone.localtime(valeur).strftime("%d/%m/%Y à %H:%M") if valeur else "—"


# ----------------------------------------------------------------------
# Notifications (envoyées APRÈS la transaction)
# ----------------------------------------------------------------------
def _notifier_propositions(participations):
    for p in participations:
        evt = p.evenement
        services.notifier(
            [p.utilisateur], evt, Notification.Type.PLACE_PROPOSEE,
            f"Une place s'est libérée : {evt.titre}",
            f"Bonne nouvelle : une place s'est libérée pour « {evt.titre} ». "
            f"Confirmez-la avant le {_date(p.expiration_proposition)} depuis la page de l'événement ; "
            "sans réponse, elle sera proposée à la personne suivante.",
        )


def _notifier_expirations(participations):
    for p in participations:
        evt = p.evenement
        services.notifier(
            [p.utilisateur], evt, Notification.Type.PLACE_EXPIREE,
            f"Proposition expirée : {evt.titre}",
            f"La place qui vous était proposée pour « {evt.titre} » n'a pas été confirmée à temps : "
            "elle a été proposée à la personne suivante. Vous pouvez rejoindre de nouveau la liste d'attente.",
        )


def _notifier_liste_attente(participation):
    evt = participation.evenement
    services.notifier(
        [participation.utilisateur], evt, Notification.Type.LISTE_ATTENTE,
        f"Liste d'attente : {evt.titre}",
        f"« {evt.titre} » est complet : vous êtes en position {participation.position_attente} "
        "sur la liste d'attente. Si une place se libère, elle vous sera proposée et vous aurez "
        "24 heures pour la confirmer.",
    )


# ----------------------------------------------------------------------
# Actions publiques
# ----------------------------------------------------------------------
def inscrire(evenement_id, utilisateur):
    """Inscrit l'utilisateur, ou le place en liste d'attente si l'événement est complet.

    Renvoie la Participation (statut CONFIRMEE ou LISTE_ATTENTE).
    Lève InscriptionImpossible avec un message lisible sinon.
    """
    if getattr(utilisateur, "is_admin", False):
        raise InscriptionImpossible(
            "En tant qu'administrateur, vous organisez les événements : vous ne pouvez pas vous y inscrire."
        )
    maintenant = timezone.now()
    with transaction.atomic():
        evenement = _verrouiller(evenement_id)
        if evenement.est_brouillon:
            raise Evenement.DoesNotExist
        if evenement.est_annule:
            raise InscriptionImpossible("Impossible de s'inscrire : cet événement est annulé.")
        if not evenement.date_evenement or evenement.date_evenement < maintenant:
            raise InscriptionImpossible("Impossible de s'inscrire : cet événement a déjà commencé.")

        participation = Participation.objects.filter(evenement=evenement, utilisateur=utilisateur).first()
        if participation and participation.statut == S.CONFIRMEE:
            raise InscriptionImpossible("Vous êtes déjà inscrit à cet événement.")
        if participation and participation.statut == S.LISTE_ATTENTE:
            raise InscriptionImpossible(
                f"Vous êtes déjà sur la liste d'attente (position {participation.position_attente})."
            )
        if participation and participation.statut == S.PROPOSEE:
            raise InscriptionImpossible(
                "Une place vous est déjà proposée : cliquez sur « Confirmer ma place »."
            )

        # Des places libres non encore proposées ? On sert d'abord la liste d'attente.
        promus = _remplir_places(evenement, maintenant)
        complet = evenement.capacite is not None and _places_occupees(evenement) >= evenement.capacite
        statut = S.LISTE_ATTENTE if (complet or _file_attente(evenement).exists()) else S.CONFIRMEE

        if participation is None:
            participation = Participation.objects.create(
                evenement=evenement, utilisateur=utilisateur, statut=statut,
            )
        else:
            # Réinscription après une annulation : on réutilise la ligne (unicité)
            participation.statut = statut
            participation.date_inscription = maintenant
            participation.expiration_proposition = None
            participation.present = False
            participation.rappel_j1_envoye = False
            participation.rappel_h2_envoye = False
            participation.save()

    _notifier_propositions(promus)
    if statut == S.CONFIRMEE:
        services.notifier_inscription(participation)
    else:
        _notifier_liste_attente(participation)
    return participation


def desinscrire(evenement_id, utilisateur, par_admin=False):
    """Annule la participation (inscription, liste d'attente ou place proposée).

    Une place confirmée ou proposée libérée est aussitôt proposée à la personne
    suivante de la liste d'attente. Renvoie l'ancien statut, ou None si
    l'utilisateur n'avait rien à annuler.
    """
    maintenant = timezone.now()
    with transaction.atomic():
        evenement = _verrouiller(evenement_id)
        if not par_admin and evenement.date_evenement and evenement.date_evenement < maintenant:
            raise InscriptionImpossible("Impossible d'annuler : cet événement a déjà commencé.")
        participation = _participation_verrouillee(
            evenement=evenement, utilisateur=utilisateur,
            statut__in=[S.CONFIRMEE, S.LISTE_ATTENTE, S.PROPOSEE],
        )
        if participation is None:
            return None
        ancien = participation.statut
        participation.statut = S.ANNULEE
        participation.expiration_proposition = None
        participation.save(update_fields=["statut", "expiration_proposition"])
        promus = _remplir_places(evenement, maintenant) if ancien in (S.CONFIRMEE, S.PROPOSEE) else []

    _notifier_propositions(promus)
    services.notifier_desinscription(utilisateur, evenement, par_admin=par_admin, statut=ancien)
    return ancien


def confirmer(evenement_id, utilisateur):
    """La personne accepte la place qui lui est proposée (PROPOSEE -> CONFIRMEE)."""
    maintenant = timezone.now()
    with transaction.atomic():
        evenement = _verrouiller(evenement_id)
        participation = _participation_verrouillee(
            evenement=evenement, utilisateur=utilisateur, statut=S.PROPOSEE,
        )
        if participation is None:
            raise InscriptionImpossible("Aucune place ne vous est proposée pour cet événement.")
        if participation.expiration_proposition and participation.expiration_proposition <= maintenant:
            raise InscriptionImpossible(
                "Le délai de confirmation est dépassé : la place a été proposée à la personne suivante."
            )
        if evenement.est_annule:
            raise InscriptionImpossible("Impossible de confirmer : cet événement est annulé.")
        participation.statut = S.CONFIRMEE
        participation.expiration_proposition = None
        participation.save(update_fields=["statut", "expiration_proposition"])

    services.notifier_inscription(participation)
    return participation


def refuser(evenement_id, utilisateur):
    """La personne refuse la place proposée : elle passe au suivant."""
    return desinscrire(evenement_id, utilisateur)


def remplir_places(evenement_id):
    """À appeler quand des places se libèrent hors désinscription
    (capacité augmentée, événement rétabli). Renvoie le nombre de places proposées."""
    with transaction.atomic():
        evenement = _verrouiller(evenement_id)
        promus = _remplir_places(evenement, timezone.now())
    _notifier_propositions(promus)
    return len(promus)


def expirer_propositions(maintenant=None):
    """Annule les propositions non confirmées à temps et propose la place au suivant.

    Appelée par la commande `envoyer_rappels` et à l'ouverture des pages du module.
    Renvoie le nombre de propositions expirées.
    """
    maintenant = maintenant or timezone.now()
    ids_evenements = set(
        Participation.objects.filter(statut=S.PROPOSEE, expiration_proposition__lte=maintenant)
        .values_list("evenement_id", flat=True)
    )
    nb = 0
    for evenement_id in ids_evenements:
        with transaction.atomic():
            evenement = _verrouiller(evenement_id)
            # Pas de select_related ici : le verrou ne porte que sur les participations
            expirees = list(
                Participation.objects.select_for_update()
                .filter(evenement=evenement, statut=S.PROPOSEE, expiration_proposition__lte=maintenant)
                .order_by()
            )
            for p in expirees:
                p.statut = S.ANNULEE
                p.expiration_proposition = None
                p.save(update_fields=["statut", "expiration_proposition"])
            promus = _remplir_places(evenement, maintenant)
        _notifier_expirations(expirees)
        _notifier_propositions(promus)
        nb += len(expirees)
    return nb
