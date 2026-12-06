"""Contrôle de cohérence du tableau de bord sur la vraie base (Oracle) — lecture seule.

    python manage.py verifier_statistiques

Compare, pour chaque période et chaque granularité proposée :
- les KPI (comptés par la base avec __date, donc avec le fuseau horaire converti par Oracle)
- et les séries des graphiques (dates converties en Python avec timezone.localtime).
Si les deux ne donnent pas les mêmes totaux, le fuseau horaire ou une agrégation est faux.
Toute erreur de base (même rattrapée et journalisée par le tableau de bord) fait échouer la commande.
Aucune donnée n'est créée, modifiée ni supprimée.
"""
import logging
from collections import Counter

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from statistiques.models import Activite
from statistiques.services import (
    PERIODES, TYPES_USAGE, _jour_local, granularites_possibles, periode_depuis_requete, tableau_de_bord,
)


class Command(BaseCommand):
    help = "Vérifie la cohérence des statistiques (KPI, graphiques, fuseau horaire) sur la base configurée."

    def handle(self, *args, **options):
        self.ecarts = 0
        # le tableau de bord rattrape les erreurs de requête pour ne pas casser la page : on les récupère ici
        erreurs = _Collecteur()
        journal = logging.getLogger("statistiques")
        journal.addHandler(erreurs)
        try:
            self.verifier()
        finally:
            journal.removeHandler(erreurs)
        for message in erreurs.messages:
            self.stdout.write(self.style.ERROR(f"  ERREUR  {message}"))
        if self.ecarts or erreurs.messages:
            raise CommandError(f"{self.ecarts} écart(s) et {len(erreurs.messages)} erreur(s) de requête trouvé(s).")
        self.stdout.write(self.style.SUCCESS("Tout est cohérent."))

    def verifier(self):
        self.stdout.write(f"Base : {connection.vendor} · TIME_ZONE = {settings.TIME_ZONE} · USE_TZ = {settings.USE_TZ}")
        self.stdout.write(f"Heure locale Django : {timezone.localtime():%d/%m/%Y %H:%M}")

        # 1. Dates : jour calculé par la base (__date) == jour calculé en Python, ligne par ligne
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        base = Counter(Activite.objects.filter(created_at__date__range=(debut, fin))
                       .values_list("created_at__date", flat=True))
        python = Counter(j for j in (_jour_local(dt) for dt in Activite.objects.filter(
            created_at__date__range=(debut, fin)).values_list("created_at", flat=True)))
        self.comparer("Jours calculés par la base et par Python (7 derniers jours)", dict(base), dict(python))

        # 2. KPI == somme des graphiques, pour chaque période et granularité proposée
        for cle in PERIODES:
            debut, fin, _ = periode_depuis_requete({"periode": cle})
            for g, possible in granularites_possibles(debut, fin).items():
                if not possible:
                    continue
                d = tableau_de_bord(debut, fin, g)
                k, s = d["kpis"], d["series"]
                nom = f"{PERIODES[cle]} / {g}"
                self.comparer(f"{nom} : connexions", k["connexions"]["valeur"], sum(v or 0 for v in s["activite"][0][1]))
                self.comparer(f"{nom} : lectures", k["lectures"]["valeur"], sum(v or 0 for v in s["activite"][1][1]))
                self.comparer(f"{nom} : téléchargements", k["telechargements"]["valeur"],
                              sum(v or 0 for v in s["activite"][2][1]))
                self.comparer(f"{nom} : tickets créés", k["tickets_crees"]["valeur"], sum(s["tickets"][0][1]))
                self.comparer(f"{nom} : tickets traités", k["tickets_traites"]["valeur"], sum(s["tickets"][1][1]))
                self.comparer(f"{nom} : tickets par statut", k["tickets_crees"]["valeur"],
                              d["repartitions"]["tickets_total"])

        # 3. Journal
        depuis = f"{d['debut_journal']:%d/%m/%Y}" if d["debut_journal"] else "journal vide"
        self.stdout.write(f"Journal d'activité depuis : {depuis} · "
                          f"{Activite.objects.filter(type__in=TYPES_USAGE).count()} actions d'usage enregistrées")

    def comparer(self, libelle, attendu, obtenu):
        if attendu == obtenu:
            self.stdout.write(f"  OK      {libelle}")
        else:
            self.ecarts += 1
            self.stdout.write(self.style.ERROR(f"  ÉCART   {libelle} : {attendu} contre {obtenu}"))


class _Collecteur(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.messages = []

    def emit(self, record):
        cause = f" : {record.exc_info[1]}" if record.exc_info else ""
        self.messages.append(f"{record.getMessage()}{cause}")
