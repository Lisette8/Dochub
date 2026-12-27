import logging
import threading

from django.db import connection, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from . import semantique
from .models import Actualite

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