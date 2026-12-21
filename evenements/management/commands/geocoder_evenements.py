import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from evenements import geocodage
from evenements.models import Evenement


class Command(BaseCommand):
    help = "Calcule la position (latitude, longitude) des événements en présentiel qui n'en ont pas (EV-12)."

    def handle(self, *args, **options):
        if not settings.EVENEMENTS_GEOCODAGE_ACTIF:
            raise CommandError("Géocodage désactivé (EVENEMENTS_GEOCODAGE_ACTIF=False).")
        a_traiter = Evenement.objects.exclude(mode=Evenement.Mode.EN_LIGNE).exclude(lieu="").filter(latitude__isnull=True)
        trouves = 0
        for evenement in a_traiter:
            if geocodage.completer_position(evenement):
                trouves += 1
                self.stdout.write(f"{evenement.titre} : {evenement.latitude}, {evenement.longitude}")
            else:
                self.stdout.write(self.style.WARNING(f"{evenement.titre} : adresse introuvable ({evenement.lieu})"))
            time.sleep(1.1)
        self.stdout.write(self.style.SUCCESS(f"{trouves} événement(s) placé(s) sur la carte."))
