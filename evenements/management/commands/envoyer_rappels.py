"""EV-04 / EV-07 — rappels automatiques (J-1 et H-2) et expiration des places proposées.

À chaque passage :
- les places proposées à la liste d'attente non confirmées à temps (24 h) sont
  annulées et proposées à la personne suivante ;
- les rappels J-1 et H-2 sont envoyés aux inscrits confirmés.

Utilisation :
    python manage.py envoyer_rappels                 # un passage (à lancer par cron / planificateur)
    python manage.py envoyer_rappels --boucle        # tourne en continu, un passage toutes les 5 min
    python manage.py envoyer_rappels --boucle --intervalle 60

Avec Docker :
    docker compose exec web python manage.py envoyer_rappels --boucle
"""

import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from evenements.inscriptions import expirer_propositions
from evenements.services import envoyer_rappels


class Command(BaseCommand):
    help = ("Envoie les rappels J-1 et H-2 aux inscrits et fait expirer les places "
            "proposées non confirmées (liste d'attente).")

    def add_arguments(self, parser):
        parser.add_argument(
            "--boucle", action="store_true",
            help="Tourne en continu (Ctrl+C pour arrêter).",
        )
        parser.add_argument(
            "--intervalle", type=int, default=300,
            help="Secondes entre deux passages avec --boucle (défaut : 300).",
        )

    def handle(self, *args, **options):
        intervalle = max(options["intervalle"], 10)
        while True:
            expirees = expirer_propositions()
            resultat = envoyer_rappels()
            self.stdout.write(
                f"[{timezone.localtime():%d/%m/%Y %H:%M:%S}] "
                f"rappels J-1 : {resultat['j1']} · rappels H-2 : {resultat['h2']} · "
                f"places expirées : {expirees}"
            )
            if not options["boucle"]:
                break
            try:
                time.sleep(intervalle)
            except KeyboardInterrupt:
                self.stdout.write("Arrêt demandé.")
                break
