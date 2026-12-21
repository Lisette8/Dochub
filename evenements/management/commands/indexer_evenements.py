from django.core.management.base import BaseCommand, CommandError

from evenements import semantique
from evenements.models import Evenement


class Command(BaseCommand):
    help = "Calcule les embeddings des événements pour la recherche sémantique (IA-01)."

    def handle(self, *args, **options):
        if not semantique.actif():
            raise CommandError("Recherche sémantique désactivée (EVENEMENTS_IA_ACTIVE=False).")
        nombre = semantique.indexer(Evenement.objects.all())
        if nombre is None:
            raise CommandError("Modèle d'embeddings indisponible : voir les journaux du conteneur.")
        self.stdout.write(self.style.SUCCESS(f"{nombre} événement(s) indexé(s) avec {semantique.nom_modele()}."))
