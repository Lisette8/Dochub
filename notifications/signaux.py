from django.db.models.signals import post_save
from django.dispatch import receiver
from django.urls import reverse

from evenements.models import Notification as NotificationEvenement

from .models import Notification
from .service import noter

T = NotificationEvenement.Type
TYPES_RECUS = {
    T.RAPPEL_J1, T.RAPPEL_H2, T.MODIFICATION, T.ANNULATION, T.RETABLISSEMENT, T.SUPPRESSION,
    T.PLACE_PROPOSEE, T.PLACE_EXPIREE, T.AVIS_DEMANDE, T.COLLABORATION, T.PRECISIONS,
}


@receiver(post_save, sender=NotificationEvenement, dispatch_uid="notifications_depuis_evenements")
def recopier(sender, instance, created, **kwargs):
    if not created or instance.type not in TYPES_RECUS:
        return
    lien = reverse("evenements:detail", args=[instance.evenement_id]) if instance.evenement_id else ""
    noter(instance.destinataire, instance.titre, lien, Notification.Niveau.EVENEMENT)
