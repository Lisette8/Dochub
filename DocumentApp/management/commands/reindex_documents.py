import logging

from django.core.management.base import BaseCommand

from DocumentApp.models import Document
from DocumentApp.rag import index_document


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Réindexe tous les documents dans Qdrant."

    def handle(self, *args, **options):
        successes = 0
        errors = 0

        for document in Document.objects.iterator():
            try:
                index_document(document)
            except Exception:
                errors += 1
                logger.exception("Échec de la réindexation du document %s", document.pk)
                self.stderr.write(f"Échec du document {document.pk} : {document}")
            else:
                successes += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Réindexation terminée : {successes} réussite(s), {errors} erreur(s)."
            )
        )
