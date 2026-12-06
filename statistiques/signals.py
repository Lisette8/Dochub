import logging

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

from .models import Activite

logger = logging.getLogger(__name__)


@receiver(user_logged_in)
def enregistrer_connexion(sender, request, user, **kwargs):
    """US-14 : chaque connexion réussie est journalisée."""
    try:
        Activite.objects.create(type=Activite.Type.CONNEXION, utilisateur=user)
    except Exception:  # les statistiques ne doivent jamais bloquer une connexion
        logger.exception("Impossible d'enregistrer la connexion")
