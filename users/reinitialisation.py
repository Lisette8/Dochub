"""« Mot de passe oublié » : code à 6 chiffres envoyé par e-mail.

Règles de sécurité :
- le code est tiré au hasard (module secrets) et seule son empreinte est enregistrée ;
- il expire après CODE_REINIT_MINUTES minutes et accepte CODE_REINIT_TENTATIVES essais ;
- demander un nouveau code annule le précédent, au plus un envoi toutes les CODE_REINIT_DELAI_RENVOI secondes ;
- la réponse est la même que l'adresse existe ou non (on ne révèle pas quels comptes existent) ;
- seuls les comptes « Ouvert » reçoivent un code : un compte bloqué, suspendu ou fermé ne peut pas
  se débloquer en changeant son mot de passe.
"""
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from .compte_forms import CODE_LONGUEUR
from .emails import envoyer_email
from .models import CodeReinitialisation, User

CODE_INVALIDE = "Code invalide ou expiré. Demandez un nouveau code."


def nouveau_code():
    return f"{secrets.randbelow(10 ** CODE_LONGUEUR):0{CODE_LONGUEUR}d}"


def compte_pour(email):
    """Le compte qui peut recevoir un code pour cette adresse, ou None."""
    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        return None
    user.lever_suspension_si_expiree()
    return user if user.is_active else None


def envoyer_code(email):
    """Crée un code et l'envoie par e-mail. Ne fait rien (en silence) si l'adresse n'a pas de compte actif,
    ou si un code vient déjà d'être envoyé."""
    user = compte_pour(email)
    if user is None:
        return
    recent = timezone.now() - timedelta(seconds=settings.CODE_REINIT_DELAI_RENVOI)
    if user.codes_reinitialisation.filter(cree_le__gt=recent, utilise=False).exists():
        return
    user.codes_reinitialisation.filter(utilise=False).delete()  # un seul code valable à la fois
    code = nouveau_code()
    CodeReinitialisation.objects.create(
        user=user, code_hash=make_password(code),
        expire_le=timezone.now() + timedelta(minutes=settings.CODE_REINIT_MINUTES),
    )
    envoyer_email(
        "Votre code Insight Hub pour changer de mot de passe",
        (
            f"Bonjour {user.first_name},\n\n"
            "Vous avez demandé à réinitialiser le mot de passe de votre compte DocHub.\n\n"
            f"Votre code : {code}\n\n"
            f"Il est valable {settings.CODE_REINIT_MINUTES} minutes et ne fonctionne qu'une seule fois.\n"
            "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message : "
            "votre mot de passe ne change pas.\n"
        ),
        user.email,
    )


def verifier_code(email, code):
    """Renvoie (compte, None) si le code est bon, sinon (None, message d'erreur).
    Chaque mauvais essai est compté ; le code est annulé après le dernier essai autorisé."""
    user = compte_pour(email)
    actif = None
    if user is not None:
        actif = user.codes_reinitialisation.filter(utilise=False, expire_le__gt=timezone.now()).first()
    if actif is None or actif.tentatives >= settings.CODE_REINIT_TENTATIVES:
        return None, CODE_INVALIDE
    if not check_password(code, actif.code_hash):
        actif.tentatives += 1
        actif.save(update_fields=["tentatives"])
        restants = settings.CODE_REINIT_TENTATIVES - actif.tentatives
        if restants <= 0:
            return None, "Trop d'essais : ce code est annulé. Demandez un nouveau code."
        return None, f"Code incorrect. Il vous reste {restants} essai{'s' if restants > 1 else ''}."
    user.codes_reinitialisation.filter(utilise=False).update(utilise=True)
    return user, None


def prevenir_changement(user, quoi, adresse=None):
    """E-mail de sécurité après un changement sensible (mot de passe, adresse e-mail)."""
    envoyer_email(
        f"Votre {quoi} Insight Hub a été modifié",
        (
            f"Bonjour {user.first_name},\n\n"
            f"Le {quoi} de votre compte Insight Hub vient d'être modifié.\n"
            "Si ce n'est pas vous, contactez immédiatement un administrateur.\n"
        ),
        adresse or user.email,
    )
