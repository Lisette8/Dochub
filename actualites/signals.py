import logging
import threading

from django.db import connection, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from . import semantique
from .models import Actualite

from django.contrib.auth import get_user_model
from django.urls import reverse

from notifications.models import Notification
from notifications.service import noter

logger = logging.getLogger(__name__)


def _indexer(actualite_id):
    try:
        actualite = Actualite.objects.filter(pk=actualite_id).first()
        if actualite:
            semantique.indexer_une(actualite)
    except Exception:
        logger.exception("Indexation de l'actualite %s impossible.", actualite_id)
    finally:
        connection.close()


@receiver(post_save, sender=Actualite, dispatch_uid="actualites.indexer")
def actualite_enregistree(sender, instance, raw=False, **kwargs):
    if raw:
        return
    if instance.statut != Actualite.Statut.PUBLIE:
        try:
            semantique.retirer(instance.pk)  # un brouillon n'est jamais indexé
        except Exception:
            logger.exception("Retrait du vecteur impossible pour %s.", instance.pk)
        return
    if semantique.actif():
        pk = instance.pk
        transaction.on_commit(lambda: threading.Thread(target=_indexer, args=(pk,), daemon=True).start())

def _notifier(actualite_id, auteur_id):
    try:
        actualite = Actualite.objects.filter(pk=actualite_id, statut=Actualite.Statut.PUBLIE).first()
        if actualite is None:
            return
        lien = reverse("actualites:detail", args=[actualite_id])
        destinataires = get_user_model().objects.filter(is_active=True)
        if auteur_id:
            destinataires = destinataires.exclude(pk=auteur_id)
        for utilisateur in destinataires:
            noter(utilisateur, f"Nouvelle actualité : {actualite.titre}", lien, Notification.Niveau.INFO)
    except Exception:
        logger.exception("Notification de l'actualite %s impossible.", actualite_id)


@receiver(post_save, sender=Actualite, dispatch_uid="actualites.notifier")
def actualite_publiee(sender, instance, raw=False, **kwargs):
    if raw or instance.statut != Actualite.Statut.PUBLIE or instance.notifiee:
        return
    # Réservation : une seule diffusion par actualité, même après dépublication puis republication.
    if not Actualite.objects.filter(pk=instance.pk, notifiee=False).update(notifiee=True):
        return
    instance.notifiee = True  # garde l'objet en mémoire cohérent avec la base
    auteur = getattr(instance, "_publie_par", None)
    pk, auteur_id = instance.pk, getattr(auteur, "pk", None)
    transaction.on_commit(lambda: _notifier(pk, auteur_id))