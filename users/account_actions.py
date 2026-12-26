"""Actions sur les comptes (promouvoir, suspendre, bloquer...).

Utilisées à la fois par l'admin Django (users/admin.py) et par les pages DocHub
« Utilisateurs » (users/account_views.py) : mêmes règles et mêmes messages partout.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.db import transaction
from django.utils import timezone

from . import double_auth
from .journal import enregistrer_evenement
from .models import JournalSecurite, User
from .reinitialisation import prevenir_changement
from .services import send_activation_email


class AccountAction:
    """`changes` : fonction qui renvoie les champs à modifier.
    `forbidden_on_self` : verbe affiché quand l'admin se l'applique à lui-même (interdit)."""

    def __init__(self, label, done, changes, forbidden_on_self=None):
        self.label, self.done, self.changes = label, done, changes
        self.forbidden_on_self = forbidden_on_self

    def would_change(self, compte):
        """Faux si le compte a déjà ce rôle / ce statut (inutile de proposer l'action)."""
        target = self.changes()
        return any(getattr(compte, field) != target[field] for field in ("role", "statut") if field in target)


ACCOUNT_ACTIONS = {
    "promouvoir_admin": AccountAction(
        "Promouvoir en Administrateur", "promu(s) Administrateur", lambda: {"role": User.Role.ADMIN}),
    "retrograder_utilisateur": AccountAction(
        "Rétrograder en Utilisateur", "rétrogradé(s) Utilisateur", lambda: {"role": User.Role.UTILISATEUR},
        "rétrograder"),
    "suspendre": AccountAction(
        f"Suspendre {settings.SUSPENSION_JOURS} jours", f"suspendu(s) pour {settings.SUSPENSION_JOURS} jours",
        lambda: {"statut": User.Statut.SUSPENDU,
                 "suspendu_jusqua": timezone.now() + timedelta(days=settings.SUSPENSION_JOURS)},
        "suspendre"),
    "bloquer": AccountAction("Bloquer", "bloqué(s)", lambda: {"statut": User.Statut.BLOQUE}, "bloquer"),
    "fermer": AccountAction("Fermer (désactiver)", "fermé(s)", lambda: {"statut": User.Statut.FERME}, "fermer"),
    "rouvrir": AccountAction("Rouvrir", "rouvert(s)", lambda: {"statut": User.Statut.OUVERT}),
}
RENVOYER_ACTIVATION = "renvoyer_activation"
REINITIALISER_2FA = "reinitialiser_2fa"  # téléphone perdu : l'utilisateur se reconnecte avec son seul mot de passe

# Libellés de toutes les actions, dans l'ordre d'affichage
ACTION_LABELS = {
    **{key: a.label for key, a in ACCOUNT_ACTIONS.items()},
    RENVOYER_ACTIVATION: "Renvoyer l'e-mail d'activation",
    REINITIALISER_2FA: "Réinitialiser la double authentification",
}


def available_actions(compte, acting_user):
    """Actions utiles pour ce compte : liste de (clé, libellé) pour les boutons de sa fiche."""
    is_self = compte.pk == acting_user.pk
    keys = [k for k, a in ACCOUNT_ACTIONS.items()
            if a.would_change(compte) and not (is_self and a.forbidden_on_self)]
    if compte.est_en_attente_activation:
        keys.append(RENVOYER_ACTIVATION)
    if compte.totp_actif:
        keys.append(REINITIALISER_2FA)
    return [(k, ACTION_LABELS[k]) for k in keys]


def exclude_self(request, queryset, what):
    """Retire l'admin connecté de la sélection (il ne peut pas se l'appliquer)."""
    if queryset.filter(pk=request.user.pk).exists():
        messages.warning(request, f"Votre propre compte a été ignoré : vous ne pouvez pas vous {what}.")
    return queryset.exclude(pk=request.user.pk)


def run_account_action(request, key, queryset):
    """Applique l'action `key` aux comptes de `queryset` et prépare les messages pour l'admin."""
    if key == RENVOYER_ACTIVATION:
        _resend_activation(request, queryset)
        return
    if key == REINITIALISER_2FA:
        _reset_double_auth(request, queryset)
        return
    action = ACCOUNT_ACTIONS[key]
    if action.forbidden_on_self:
        queryset = exclude_self(request, queryset, action.forbidden_on_self)
    users = list(queryset)
    if not users:
        return
    with transaction.atomic():
        # save() sur chaque compte (et non queryset.update) pour garder is_staff / is_active cohérents.
        for user in users:
            for field, value in action.changes().items():
                setattr(user, field, value)
            user.save()
        LogEntry.objects.log_actions(request.user.pk, users, CHANGE, f"Action : {action.label}.")
    for user in users:
        enregistrer_evenement(
            JournalSecurite.Action.ACTION_ADMIN,
            request=request,
            utilisateur=user,
            details=action.label,
        )
    messages.success(request, f"{len(users)} compte(s) {action.done}.")


def _resend_activation(request, queryset):
    users = list(queryset)
    pending = [u for u in users if u.est_en_attente_activation]
    envoyes = sum(1 for user in pending if send_activation_email(request, user))
    if envoyes:
        messages.success(request, f"E-mail d'activation renvoyé à {envoyes} compte(s).")
    if envoyes < len(pending):
        messages.warning(request, f"{len(pending) - envoyes} e-mail(s) non envoyé(s) : erreur du serveur d'envoi.")
    skipped = len(users) - len(pending)
    if skipped:
        messages.info(request, f"{skipped} compte(s) ignoré(s) : mot de passe déjà choisi.")


def _reset_double_auth(request, queryset):
    users = list(queryset.filter(totp_actif=True))
    if not users:
        messages.info(request, "Aucun des comptes choisis n'a la double authentification activée.")
        return
    with transaction.atomic():
        for user in users:
            double_auth.desactiver(user)
        LogEntry.objects.log_actions(request.user.pk, users, CHANGE, f"Action : {ACTION_LABELS[REINITIALISER_2FA]}.")
    for user in users:
        prevenir_changement(user, "réglage de double authentification")
        enregistrer_evenement(
            JournalSecurite.Action.DOUBLE_AUTH_DESACTIVEE,
            request=request,
            utilisateur=user,
            details="Réinitialisation par l'administrateur",
        )
    messages.success(request, f"Double authentification réinitialisée pour {len(users)} compte(s).")
