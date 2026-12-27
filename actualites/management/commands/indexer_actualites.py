from django.core.management.base import BaseCommand

from actualites import semantique
from actualites.models import Actualite


class Command(BaseCommand):
    help = "Indexe les actualités publiées pour la recherche par le sens."

    def handle(self, *args, **options):
        if not semantique.actif():
            self.stderr.write("Recherche par le sens inactive ou modele indisponible.")
            return
        total = indexees = 0
        for actualite in Actualite.objects.all():
            total += 1
            if semantique.indexer_une(actualite):
                indexees += 1
        self.stdout.write(f"{indexees} actualite(s) indexee(s) sur {total}.")