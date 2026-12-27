import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from . import background
from .models import Document
from .rag import delete_document_from_index, index_document, summarize_document


logger = logging.getLogger(__name__)


@receiver(post_save, sender=Document, dispatch_uid="documentapp.index_document")
def index_saved_document(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or (update_fields is not None and "fichier" not in update_fields):
        return

    document_id = instance.pk

    def process():
        try:
            document = Document.objects.filter(pk=document_id).first()
            if document is None:
                return  # Deleted before its turn.
            index(document)
            summarize(document)
        finally:
            background.mark_done(document_id)

    def index(document):
        try:
            index_document(document)
        except Exception:
            logger.exception("Qdrant indexing failed for document %s", document_id)

    def summarize(document):
        try:
            # save() clears the summary when the file changes.
            if document.fichier and not document.resume:
                summarize_document(document)
        except Exception as exc:
            logger.warning("Summary failed for document %s: %s", document_id, exc)

    def process_after_commit():
        background.mark_pending(document_id)
        background.submit(process)

    transaction.on_commit(process_after_commit)


@receiver(post_delete, sender=Document, dispatch_uid="documentapp.delete_document")
def delete_document_chunks(sender, instance, **kwargs):
    document_id = instance.pk

    def delete_after_commit():
        try:
            delete_document_from_index(document_id)
        except Exception:
            logger.exception("Qdrant deletion failed for document %s", document_id)

    transaction.on_commit(lambda: background.submit(delete_after_commit))
