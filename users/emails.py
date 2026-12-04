"""Envoi des e-mails du module Utilisateurs.

Le serveur d'envoi (SMTP) se règle dans .env (EMAIL_HOST, EMAIL_HOST_USER, ...).
Sans réglage, les e-mails s'affichent dans le journal du serveur (docker compose logs web).

Une panne d'envoi (mauvais mot de passe SMTP, pas d'Internet...) ne fait pas planter la page :
l'erreur est écrite dans le journal et la fonction renvoie False.
"""
import logging
import smtplib

from django.core.mail import send_mail

logger = logging.getLogger(__name__)

ECHEC_ENVOI = "L'e-mail n'a pas pu être envoyé. Réessayez plus tard ou contactez un administrateur."


def envoyer_email(sujet, message, destinataire):
    """Envoie un e-mail texte à une adresse. Renvoie True s'il est parti, False sinon."""
    try:
        send_mail(subject=sujet, message=message, from_email=None, recipient_list=[destinataire])
    except (smtplib.SMTPException, OSError):
        logger.exception("Échec de l'envoi de l'e-mail « %s »", sujet)
        return False
    return True
