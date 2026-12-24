import logging

from django.utils.html import strip_tags

from .models import Notification

logger = logging.getLogger(__name__)

CONSERVATION = 100


def noter(utilisateur, titre, lien="", niveau=Notification.Niveau.SUCCES):
    titre = " ".join(strip_tags(str(titre)).split())[:255]
    if not titre or utilisateur is None or not getattr(utilisateur, "pk", None):
        return None
    try:
        notification = Notification.objects.create(
            utilisateur=utilisateur, titre=titre, lien=(lien or "")[:500], niveau=niveau,
        )
        anciennes = list(
            Notification.objects.filter(utilisateur=utilisateur).values_list("pk", flat=True)[CONSERVATION:]
        )
        if anciennes:
            Notification.objects.filter(pk__in=anciennes).delete()
        return notification
    except Exception:
        logger.exception("Notification impossible à enregistrer.")
        return None
