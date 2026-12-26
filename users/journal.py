"""US-42 : journal des connexions et des actions sensibles (sans secrets ni doublons)."""
import logging
from datetime import datetime, time
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth.signals import user_login_failed
from django.core.exceptions import ValidationError
from django.core.validators import validate_ipv46_address
from django.db.models import Q
from django.dispatch import receiver
from django.utils import timezone

from .models import JournalSecurite, User

logger = logging.getLogger(__name__)


def ip_depuis_requete(request):
    """Extrait l'adresse IP cliente si elle est valide, sinon None."""
    if request is None:
        return None
    brut = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
    if not brut:
        brut = request.META.get("REMOTE_ADDR", "").strip()
    if not brut:
        return None
    try:
        validate_ipv46_address(brut)
        return brut
    except ValidationError:
        return None


def enregistrer_evenement(action, *, request=None, utilisateur=None, auteur=None, email_cible="", details=""):
    """Enregistre une action sensible ou une tentative de connexion échouée.

    Ne stocke jamais de mot de passe, code de vérification ou secret TOTP.
    """
    if auteur is None and request is not None:
        req_user = getattr(request, "user", None)
        if req_user is not None and getattr(req_user, "is_authenticated", False):
            auteur = req_user
    if not email_cible and utilisateur is not None:
        email_cible = utilisateur.email
    try:
        return JournalSecurite.objects.create(
            action=action,
            utilisateur=utilisateur,
            auteur=auteur,
            email_cible=(email_cible or "")[:254],
            adresse_ip=ip_depuis_requete(request),
            details=(details or "")[:255],
        )
    except Exception:
        logger.exception("Impossible d'enregistrer l'événement de sécurité %s", action)
        return None


@receiver(user_login_failed)
def _journaliser_echec_connexion(sender, credentials, request=None, **kwargs):
    """Enregistre toute tentative de connexion échouée sans jamais stocker le mot de passe."""
    identifiant = (credentials.get("email") or credentials.get("username") or "").strip().lower()
    compte = User.objects.filter(email__iexact=identifiant).first() if identifiant else None
    enregistrer_evenement(
        JournalSecurite.Action.CONNEXION_ECHOUEE,
        request=request,
        utilisateur=compte,
        email_cible=identifiant,
        details="Identifiants invalides ou compte inactif",
    )


def _bornes_periode(date_debut, date_fin):
    tz = timezone.get_current_timezone()
    debut_dt = timezone.make_aware(datetime.combine(date_debut, time.min), tz) if date_debut else None
    fin_dt = timezone.make_aware(datetime.combine(date_fin, time.max), tz) if date_fin else None
    return debut_dt, fin_dt


def _entree_unifiee(*, cree_le, action, action_label, utilisateur, auteur, email_cible, adresse_ip, details):
    return SimpleNamespace(
        cree_le=cree_le,
        action=action,
        action_label=action_label,
        utilisateur=utilisateur,
        auteur=auteur,
        email_cible=email_cible,
        adresse_ip=adresse_ip,
        details=details,
    )


def rechercher_journal(*, utilisateur_id=None, q="", action="", date_debut=None, date_fin=None):
    """Fusionne JournalSecurite et les connexions de statistiques.Activite (sans duplication)."""
    debut_dt, fin_dt = _bornes_periode(date_debut, date_fin)
    entrees = []

    if action != JournalSecurite.Action.CONNEXION_REUSSIE:
        qs = (
            JournalSecurite.objects
            .exclude(action=JournalSecurite.Action.CONNEXION_REUSSIE)
            .select_related("utilisateur", "auteur")
        )
        if action:
            qs = qs.filter(action=action)
        if utilisateur_id:
            qs = qs.filter(Q(utilisateur_id=utilisateur_id) | Q(auteur_id=utilisateur_id))
        if debut_dt:
            qs = qs.filter(cree_le__gte=debut_dt)
        if fin_dt:
            qs = qs.filter(cree_le__lte=fin_dt)
        for mot in q.split():
            qs = qs.filter(
                Q(email_cible__icontains=mot)
                | Q(details__icontains=mot)
                | Q(utilisateur__first_name__icontains=mot)
                | Q(utilisateur__last_name__icontains=mot)
                | Q(auteur__email__icontains=mot)
            )
        for item in qs:
            entrees.append(_entree_unifiee(
                cree_le=item.cree_le,
                action=item.action,
                action_label=item.get_action_display(),
                utilisateur=item.utilisateur,
                auteur=item.auteur,
                email_cible=item.email_cible,
                adresse_ip=item.adresse_ip,
                details=item.details,
            ))

    if not action or action == JournalSecurite.Action.CONNEXION_REUSSIE:
        try:
            Activite = apps.get_model("statistiques", "Activite")
        except LookupError:
            Activite = None
        if Activite is not None:
            conn_qs = Activite.objects.filter(type="CONNEXION").select_related("utilisateur")
            if utilisateur_id:
                conn_qs = conn_qs.filter(utilisateur_id=utilisateur_id)
            if debut_dt:
                conn_qs = conn_qs.filter(created_at__gte=debut_dt)
            if fin_dt:
                conn_qs = conn_qs.filter(created_at__lte=fin_dt)
            for mot in q.split():
                conn_qs = conn_qs.filter(
                    Q(utilisateur__email__icontains=mot)
                    | Q(utilisateur__first_name__icontains=mot)
                    | Q(utilisateur__last_name__icontains=mot)
                )
            for act in conn_qs:
                entrees.append(_entree_unifiee(
                    cree_le=act.created_at,
                    action=JournalSecurite.Action.CONNEXION_REUSSIE,
                    action_label=JournalSecurite.Action.CONNEXION_REUSSIE.label,
                    utilisateur=act.utilisateur,
                    auteur=act.utilisateur,
                    email_cible=act.utilisateur.email if act.utilisateur else "",
                    adresse_ip=None,
                    details="Connexion enregistrée (statistiques)",
                ))

    entrees.sort(key=lambda e: e.cree_le, reverse=True)
    return entrees
