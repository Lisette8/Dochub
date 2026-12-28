import csv
import io
import json
import urllib.error
from datetime import date, timedelta
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone

from users.testing import PASSWORD, make_email

from .middleware import ActiviteMiddleware
from . import ia
from .models import Activite, Rapport
from .services import (
    FICHES, comparaison, compteurs_globaux, constats, fiche_action, granularite_depuis_requete, granularites_possibles, moyenne_mobile, periode_depuis_requete,
    tableau_de_bord, variation,
)


def creer_user(label, role="UTILISATEUR"):
    return get_user_model().objects.create_user(email=make_email(label), password=PASSWORD, role=role)


def activite(type_, user=None, objet_id=None, il_y_a=0):
    a = Activite.objects.create(type=type_, utilisateur=user, objet_id=objet_id)
    if il_y_a:
        Activite.objects.filter(pk=a.pk).update(created_at=timezone.now() - timedelta(days=il_y_a))
    return a


def ticket(auteur, statut="OUVERT", il_y_a=0):
    Ticket = apps.get_model("support", "Ticket")
    t = Ticket.objects.create(titre="Test", description="Description de test", auteur=auteur, statut=statut)
    if il_y_a:
        Ticket.objects.filter(pk=t.pk).update(created_at=timezone.now() - timedelta(days=il_y_a))
    return t


class ActiviteTests(TestCase):
    def test_connexion_enregistree(self):
        creer_user("connexion")
        self.assertTrue(self.client.login(email=make_email("connexion"), password=PASSWORD))
        self.assertEqual(Activite.objects.filter(type=Activite.Type.CONNEXION).count(), 1)


class MiddlewareTests(TestCase):
    """F1 et F6 : ce qui est journalisé, et la règle de dédoublonnage."""

    def passer(self, url, user, statut=200):
        request = RequestFactory().get(url)
        request.user = user
        request.resolver_match = resolve(url)
        ActiviteMiddleware(lambda r: HttpResponse(status=statut))(request)

    def test_fiche_document_admin_non_journalisee(self):
        admin = creer_user("admin", role="ADMIN")
        self.passer(reverse("DocumentApp:gestion_detail", args=[1]), admin)
        self.passer(reverse("DocumentApp:detail", args=[1]), admin)
        self.assertEqual(Activite.objects.count(), 0)

    def test_chaque_telechargement_reussi_compte(self):
        u = creer_user("u")
        url = reverse("DocumentApp:telecharger", args=[1])
        self.passer(url, u)
        self.passer(url, u)
        self.passer(url, u, statut=404)  # échec : rien
        self.assertEqual(Activite.objects.filter(type=Activite.Type.TELECHARGEMENT).count(), 2)

    def test_lecture_dedoublonnee_30_minutes(self):
        u, v = creer_user("u"), creer_user("v")
        url = reverse("actualites:detail", args=[7])
        self.passer(url, u)
        self.passer(url, u)  # rechargement : ignoré
        self.passer(url, v)  # autre lecteur : compté
        self.passer(reverse("actualites:detail", args=[8]), u)  # autre actualité : comptée
        Activite.objects.update(created_at=timezone.now() - timedelta(minutes=31))
        self.passer(url, u)  # plus de 30 minutes après : compté
        self.assertEqual(Activite.objects.filter(type=Activite.Type.CONSULTATION_ACTUALITE).count(), 4)


class PeriodeTests(TestCase):
    def test_periode_par_defaut_30_jours(self):
        debut, fin, cle = periode_depuis_requete({})
        self.assertEqual(cle, "30")
        self.assertEqual((fin - debut).days, 29)

    def test_dates_inversees_et_futur(self):
        aujourd_hui = timezone.localdate()
        debut, fin, cle = periode_depuis_requete({
            "du": (aujourd_hui + timedelta(days=10)).isoformat(),
            "au": (aujourd_hui - timedelta(days=5)).isoformat(),
        })
        self.assertEqual(cle, "perso")
        self.assertLessEqual(debut, fin)
        self.assertLessEqual(fin, aujourd_hui)

    def test_granularite_par_defaut_selon_la_periode(self):
        for cle, attendu in (("7", "jour"), ("30", "semaine"), ("90", "semaine"), ("365", "mois")):
            debut, fin, c = periode_depuis_requete({"periode": cle})
            self.assertEqual(granularite_depuis_requete({}, debut, fin, c), attendu, cle)

    def test_granularite_periode_personnalisee_et_choix_manuel(self):
        fin = date(2026, 12, 5)
        self.assertEqual(granularite_depuis_requete({}, fin - timedelta(days=9), fin, "perso"), "jour")
        self.assertEqual(granularite_depuis_requete({}, fin - timedelta(days=60), fin, "perso"), "semaine")
        self.assertEqual(granularite_depuis_requete({}, fin - timedelta(days=300), fin, "perso"), "mois")
        self.assertEqual(granularite_depuis_requete({"g": "jour"}, fin - timedelta(days=20), fin, "perso"), "jour")
        self.assertEqual(granularite_depuis_requete({"g": "nimporte"}, fin - timedelta(days=6), fin, "7"), "jour")

    def test_granularites_proposees_selon_la_duree(self):
        """G1 : Jour jusqu'à 31 jours, Semaine dès 14 jours, Mois dès 3 mois complets."""
        fin = date(2026, 12, 6)
        p7, p30, p90, p365 = (granularites_possibles(fin - timedelta(days=n - 1), fin) for n in (7, 30, 90, 365))
        self.assertEqual(p7, {"jour": True, "semaine": False, "mois": False})
        self.assertEqual(p30, {"jour": True, "semaine": True, "mois": False})
        self.assertEqual(p90, {"jour": False, "semaine": True, "mois": False})  # 2 mois complets seulement
        self.assertEqual(p365, {"jour": False, "semaine": True, "mois": True})
        self.assertTrue(granularites_possibles(date(2026, 8, 1), date(2026, 10, 31))["mois"])
        # Un choix illisible demandé dans l'URL retombe sur la granularité par défaut
        self.assertEqual(granularite_depuis_requete({"g": "jour"}, fin - timedelta(days=364), fin, "365"), "mois")
        self.assertEqual(granularite_depuis_requete({"g": "mois"}, fin - timedelta(days=29), fin, "30"), "semaine")

    def test_toutes_les_granularites_alignent_series_et_labels(self):
        user = creer_user("serie")
        activite(Activite.Type.CONNEXION, user)
        for cle in ("7", "30", "90", "365"):
            for g in ("jour", "semaine", "mois"):
                debut, fin, _ = periode_depuis_requete({"periode": cle})
                d = tableau_de_bord(debut, fin, g)
                n = len(d["labels"])
                for liste in ("titres", "notes", "notes_activite", "partiels", "partiels_activite"):
                    self.assertEqual(len(d[liste]), n)
                for groupe in d["series"].values():
                    for _, valeurs in groupe:
                        self.assertEqual(len(valeurs), n)
                self.assertEqual(d["totaux"]["Connexions"], 1, (cle, g))
                if g == "jour":
                    self.assertEqual(len(d["moyenne_mobile"]), n)
                else:
                    self.assertIsNone(d["moyenne_mobile"])

    def test_semaines_partielles_signalees(self):
        fin = date(2026, 12, 5)  # un samedi : la dernière semaine (lundi 30/11) n'est pas finie
        d = tableau_de_bord(fin - timedelta(days=29), fin, "semaine")
        self.assertTrue(d["partiels"][-1])
        self.assertTrue(d["partiels"][0])  # le 06/11 n'est pas un lundi
        self.assertFalse(any(d["partiels"][1:-1]))
        self.assertEqual(d["notes"][0], "Période incomplète : du 06/11 au 08/11 seulement")
        self.assertEqual(d["titres"][1], "Semaine du 09/11 au 15/11")

    def test_jour_en_cours_partiel(self):
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        d = tableau_de_bord(debut, fin, "jour")
        self.assertTrue(d["partiels"][-1])
        self.assertEqual(d["notes"][-1], "Journée en cours")
        self.assertFalse(any(d["partiels"][:-1]))


class CalculsTests(TestCase):
    def test_utilisateurs_actifs_distincts_hors_fiches_admin(self):
        a, b, c = creer_user("a"), creer_user("b"), creer_user("c")
        for _ in range(5):
            activite(Activite.Type.CONNEXION, a)
        activite(Activite.Type.CONSULTATION_ACTUALITE, b, 1)
        activite(Activite.Type.CONSULTATION_DOCUMENT, c, 1)  # ancienne ligne de fiche admin : ignorée
        activite(Activite.Type.CONNEXION, None)
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        k = tableau_de_bord(debut, fin)["kpis"]
        self.assertEqual(k["actifs"]["valeur"], 2)
        self.assertEqual(k["connexions"]["valeur"], 6)
        self.assertEqual(k["lectures"]["valeur"], 1)
        self.assertEqual(Activite.objects.count(), 8)  # l'historique n'est pas modifié

    def test_part_des_comptes_ouverts_et_admins(self):
        """F7 / F12 : admins comptés et précisés ; même population au numérateur et au dénominateur."""
        admin, u = creer_user("admin", role="ADMIN"), creer_user("u")
        ferme = creer_user("ferme")
        get_user_model().objects.filter(pk=ferme.pk).update(statut="FERME")
        creer_user("inactif")
        for x in (admin, u, ferme):
            activite(Activite.Type.CONNEXION, x)
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        c = tableau_de_bord(debut, fin)["comptes"]
        self.assertEqual((c["comptes"], c["actifs"], c["admins"], c["pct"]), (3, 2, 1, 67))

    def test_taux_de_traitement_des_tickets_crees(self):
        auteur = creer_user("auteur")
        for statut in ("RESOLU", "FERME", "OUVERT"):
            ticket(auteur, statut)
        ticket(auteur, "RESOLU", il_y_a=40)
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        d = tableau_de_bord(debut, fin)
        k = d["kpis"]
        self.assertEqual(k["tickets_crees"]["valeur"], 3)
        self.assertEqual(k["tickets_traites"]["valeur"], 2)
        self.assertEqual(k["taux_traitement"]["valeur"], 67)
        self.assertIn("1 reste à traiter", constats(d)["tickets"])
        # Le graphique par statut et la série suivent la période (le ticket ancien n'y est pas)
        self.assertEqual(d["repartitions"]["tickets_total"], 3)
        self.assertEqual(sum(d["series"]["tickets"][0][1]), 3)
        self.assertEqual(sum(d["series"]["tickets"][1][1]), 2)

    def test_variation_stable_et_sans_comparaison(self):
        """F3 : 0 contre 0 = stable ; rien avant = pas de pourcentage."""
        self.assertEqual(variation(0, 0), 0)
        self.assertIsNone(variation(5, 0))
        self.assertEqual(variation(120, 100), 20)
        self.assertEqual(variation(50, 100), -50)
        self.assertEqual(moyenne_mobile([7, 0, 0, 0, 0, 0, 0, 7], 7), [1.0, 1.0])
        self.assertEqual(moyenne_mobile([None, 1, 1, 1, 1, 1, 1, 1], 7), [None, 1.0])

    def test_pas_de_comparaison_ni_de_courbe_avant_le_journal(self):
        """F4 / F5 : journal commencé il y a 3 jours."""
        u = creer_user("u")
        activite(Activite.Type.CONNEXION, u, il_y_a=3)
        activite(Activite.Type.CONNEXION, u)
        ticket(u, il_y_a=40)
        debut, fin, _ = periode_depuis_requete({"periode": "30"})
        d = tableau_de_bord(debut, fin, "jour")
        k = d["kpis"]
        self.assertFalse(k["actifs"]["comparable"])
        self.assertIsNone(k["actifs"]["variation"])
        self.assertTrue(k["tickets_crees"]["comparable"])  # les tickets ont leurs vraies dates
        self.assertEqual(d["comparable_le"], d["debut_journal"] + timedelta(days=30))
        connexions = d["series"]["activite"][0][1]
        self.assertEqual(connexions[:26], [None] * 26)  # rien n'était mesuré
        self.assertEqual(connexions[26], 1)
        self.assertEqual(d["series"]["tickets"][0][1][0], 0)  # les tickets, eux, valent bien 0

    def test_moyenne_et_pic_sur_les_periodes_completes(self):
        """F9 : les semaines coupées ne tirent pas la moyenne vers le bas."""
        u = creer_user("u")
        fin = date(2026, 12, 5)  # samedi
        debut = fin - timedelta(days=29)  # vendredi 06/11
        Activite.objects.bulk_create([Activite(type=Activite.Type.CONNEXION, utilisateur=u,
                                               created_at=timezone.make_aware(timezone.datetime(2026, 10, 1, 12)))])
        jours = [debut + timedelta(days=i) for i in range(30)]
        Activite.objects.bulk_create([
            Activite(type=Activite.Type.CONNEXION, utilisateur=u,
                     created_at=timezone.make_aware(timezone.datetime(j.year, j.month, j.day, 12)))
            for j in jours for _ in range(2)])
        d = tableau_de_bord(debut, fin, "semaine")
        self.assertIn("En moyenne 14 connexions par semaine complète", constats(d)["activite"])
        self.assertIn("Pic de connexions parmi les semaines complètes : semaine du", constats(d)["activite"])
        # Aucune semaine complète : pas de moyenne inventée
        d = tableau_de_bord(date(2026, 12, 2), date(2026, 12, 5), "semaine")
        self.assertIn("aucune semaine complète", constats(d)["activite"])

    def test_classements_et_participations(self):
        """C1 : documents classés par téléchargements ; participation aux événements (modèle Participation)."""
        Document = apps.get_model("DocumentApp", "Document")
        Document.objects.bulk_create([Document(titreDocument="Guide A"), Document(titreDocument="Guide B")])
        a, b = Document.objects.order_by("pk")
        u = creer_user("u")
        for _ in range(3):
            activite(Activite.Type.TELECHARGEMENT, u, b.pk)
        activite(Activite.Type.TELECHARGEMENT, u, a.pk)
        activite(Activite.Type.CONSULTATION_DOCUMENT, u, a.pk)
        activite(Activite.Type.CONSULTATION_DOCUMENT, u, a.pk)
        Evenement = apps.get_model("evenements", "Evenement")
        Participation = apps.get_model("evenements", "Participation")
        e = Evenement.objects.create(titre="Atelier", statut="PUBLIE", capacite=10,
                                     date_evenement=timezone.now() - timedelta(days=2))
        Evenement.objects.create(titre="Annulé", statut="ANNULE", capacite=10, date_evenement=timezone.now())
        for i, statut in enumerate(["CONFIRMEE"] * 3 + ["LISTE_ATTENTE", "ANNULEE"]):
            Participation.objects.create(evenement=e, utilisateur=creer_user(f"p{i}"), statut=statut)
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        d = tableau_de_bord(debut, fin)
        self.assertEqual([(o["titre"], o["n"], o["pct"]) for o in d["top_documents"]],
                         [("Guide B", 3, 100), ("Guide A", 1, 33)])
        p = d["participations"]
        self.assertEqual((p["nb"], p["confirmees"], p["capacite"], p["taux"]), (1, 3, 10, 30))
        self.assertEqual(p["lignes"][0]["attente"], 1)

    def test_taux_de_remplissage_hors_evenements_sans_limite(self):
        """Le taux ne porte que sur les événements à capacité limitée ; les illimités sont comptés à part."""
        Evenement = apps.get_model("evenements", "Evenement")
        Participation = apps.get_model("evenements", "Participation")
        hier = timezone.now() - timedelta(days=1)
        limite = Evenement.objects.create(titre="Atelier", statut="PUBLIE", capacite=10, date_evenement=hier)
        libre = Evenement.objects.create(titre="Conférence", statut="PUBLIE", capacite=None, date_evenement=hier)
        for i in range(3):
            Participation.objects.create(evenement=limite, utilisateur=creer_user(f"l{i}"), statut="CONFIRMEE")
        for i in range(5):
            Participation.objects.create(evenement=libre, utilisateur=creer_user(f"s{i}"), statut="CONFIRMEE")
        debut, fin, _ = periode_depuis_requete({"periode": "7"})
        d = tableau_de_bord(debut, fin)
        p = d["participations"]
        self.assertEqual((p["nb_limites"], p["confirmees_limites"], p["capacite"], p["taux"]), (1, 3, 10, 30))
        self.assertEqual((p["nb_illimites"], p["confirmees_illimites"]), (1, 5))
        self.assertIsNone(next(l for l in p["lignes"] if l["titre"] == "Conférence")["taux"])
        phrase = constats(d)["participations"]
        self.assertIn("taux de remplissage de 30 %", phrase)
        self.assertIn("5 inscriptions confirmées, hors taux de remplissage", phrase)


class AxeTests(TestCase):
    def test_libelles_couvrent_exactement_la_plage_choisie(self):
        """Régression : plage du 05/11 au 06/12, l'axe commençait au lundi 02/11 et finissait au 30/11."""
        d = tableau_de_bord(date(2026, 11, 5), date(2026, 12, 6), "semaine")
        self.assertEqual(d["labels"], ["05/11–08/11", "09/11–15/11", "16/11–22/11", "23/11–29/11", "30/11–06/12"])
        d = tableau_de_bord(date(2026, 11, 5), date(2026, 11, 20), "jour")
        self.assertEqual((d["labels"][0], d["labels"][-1], len(d["labels"])), ("05/11", "20/11", 16))
        d = tableau_de_bord(date(2026, 8, 15), date(2026, 12, 6), "mois")
        self.assertEqual(d["labels"], ["15–31 août 2026", "sept. 2026", "oct. 2026", "nov. 2026", "1–6 déc. 2026"])


class DemoTests(TestCase):
    def test_demo_puis_reset_sans_toucher_aux_vraies_donnees(self):
        vrai = creer_user("vrai")
        activite(Activite.Type.CONNEXION, vrai)
        call_command("generer_activite_demo", jours=30)
        User = get_user_model()
        self.assertGreater(User.objects.filter(email__endswith="@demo.dochub.test").count(), 0)
        self.assertGreater(Activite.objects.count(), 1)
        # F2 : la démo ne crée que des actions possibles pour un utilisateur
        self.assertFalse(Activite.objects.filter(type=Activite.Type.CONSULTATION_DOCUMENT).exists())
        self.assertTrue(apps.get_model("evenements", "Participation").objects.exists())
        self.verifier_regles_participation()
        call_command("generer_activite_demo", reset=True)
        self.assertEqual(User.objects.filter(email__endswith="@demo.dochub.test").count(), 0)
        self.assertTrue(User.objects.filter(pk=vrai.pk).exists())
        self.assertEqual(Activite.objects.count(), 1)
        self.assertFalse(apps.get_model("evenements", "Participation").objects.exists())


    def verifier_regles_participation(self):
        """Démo réaliste : capacité respectée, liste d'attente seulement si complet, dates cohérentes."""
        Evenement = apps.get_model("evenements", "Evenement")
        for e in Evenement.objects.prefetch_related("participations__utilisateur"):
            parts = list(e.participations.all())
            self.assertEqual(len({p.utilisateur_id for p in parts}), len(parts))
            confirmees = sum(p.statut == "CONFIRMEE" for p in parts)
            attente = sum(p.statut == "LISTE_ATTENTE" for p in parts)
            if e.capacite is None:
                self.assertEqual(attente, 0)
            else:
                self.assertLessEqual(confirmees, e.capacite)
                if attente:
                    self.assertEqual(confirmees, e.capacite)
            for p in parts:
                self.assertLessEqual(p.date_inscription, min(e.date_evenement, timezone.now()))
                self.assertGreaterEqual(p.date_inscription, max(e.created_at, p.utilisateur.date_joined))


class VerificationTests(TestCase):
    def test_commande_de_verification_sans_ecart(self):
        from io import StringIO
        call_command("generer_activite_demo", jours=40)
        sortie = StringIO()
        call_command("verifier_statistiques", stdout=sortie)
        self.assertIn("Tout est cohérent.", sortie.getvalue())

    def test_participations_sans_group_by_sur_un_texte(self):
        """Régression ORA-22848 : aucun GROUP BY ne doit inclure la description (NCLOB sous Oracle)."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .services import _participations
        call_command("generer_activite_demo", jours=40)
        aujourd_hui = timezone.localdate()
        with CaptureQueriesContext(connection) as requetes:
            resultat = _participations(apps.get_model("evenements", "Evenement"),
                                       aujourd_hui - timedelta(days=40), aujourd_hui + timedelta(days=40))
        self.assertGreater(resultat["nb"], 0)
        self.assertGreater(resultat["confirmees"], 0)
        for q in requetes.captured_queries:
            sql = q["sql"].upper()
            if "GROUP BY" in sql:
                self.assertNotIn("DESCRIPTION", sql.split("GROUP BY", 1)[1], q["sql"])

    def test_commande_echoue_si_une_requete_a_echoue(self):
        """Une erreur rattrapée par le tableau de bord ne doit jamais finir par « Tout est cohérent »."""
        from io import StringIO
        from unittest import mock
        from django.core.management.base import CommandError
        from . import services

        def en_echec(*args):
            try:
                raise RuntimeError("ORA-22848 simulée")
            except RuntimeError:
                services.logger.exception("Statistiques : lecture des participations impossible")
            return {"lignes": [], "nb": 0, "confirmees": 0, "capacite": 0, "taux": None}

        sortie = StringIO()
        with mock.patch.object(services, "_participations", en_echec), self.assertRaises(CommandError):
            call_command("verifier_statistiques", stdout=sortie)
        self.assertIn("ORA-22848 simulée", sortie.getvalue())
        self.assertNotIn("Tout est cohérent.", sortie.getvalue())


class VuesTests(TestCase):
    def setUp(self):
        creer_user("admin", role="ADMIN")
        self.client.login(email=make_email("admin"), password=PASSWORD)

    def test_tableau_de_bord_toutes_periodes_et_granularites(self):
        call_command("generer_activite_demo", jours=60)
        url = reverse("statistiques:compteurs")
        for params in ({}, {"periode": "7"}, {"periode": "90", "g": "jour"}, {"periode": "365"},
                       {"periode": "365", "g": "semaine"}, {"du": "2026-10-01", "au": "2026-10-20"},
                       {"periode": "30", "g": "mois"}, {"du": "2020-01-01", "au": "2020-01-31"}):
            r = self.client.get(url, params)
            self.assertEqual(r.status_code, 200, params)
            self.assertContains(r, 'id="stats-data"')
            self.assertContains(r, "Utilisateurs actifs")
            self.assertContains(r, "Rapport statistique")  # en-tête du PDF
            self.assertNotContains(r, "nouveau</span>")

    def test_evolution_des_kpi_lisible_et_non_ambigue(self):
        """Cartes KPI simplifiées : badge avec la valeur précédente, plus de lectures dans la carte Téléchargements."""
        u = creer_user("u")
        Activite.objects.create(type=Activite.Type.TELECHARGEMENT, utilisateur=u, objet_id=1)
        avant = Activite.objects.create(type=Activite.Type.TELECHARGEMENT, utilisateur=u, objet_id=1)
        Activite.objects.filter(pk=avant.pk).update(created_at=timezone.now() - timedelta(days=45))
        debut = Activite.objects.create(type=Activite.Type.CONNEXION, utilisateur=u)  # journal ouvert bien avant
        Activite.objects.filter(pk=debut.pk).update(created_at=timezone.now() - timedelta(days=100))
        r = self.client.get(reverse("statistiques:compteurs"), {"periode": "30"})
        self.assertContains(r, "contre 1 avant")  # badge : variation et valeur précédente lisible sur papier
        self.assertNotContains(r, ">vs ")
        self.assertNotContains(r, "À part")             # les lectures ne sont plus dans la carte Téléchargements
        self.assertNotContains(r, "survol")
        self.assertNotContains(r, "ointillés")          # périodes incomplètes : zone colorée + astérisque
        self.assertContains(r, 'role="progressbar"')    # jauge du taux de traitement

    def test_periode_vide_affiche_stable(self):
        r = self.client.get(reverse("statistiques:compteurs"), {"du": "2020-01-01", "au": "2020-01-31"})
        self.assertContains(r, "Aucun nouveau contenu ni compte sur la période.")
        self.assertContains(r, "tickets à traiter")
        self.assertContains(r, "toutes dates, dont")

    def test_export_csv(self):
        u = creer_user("u")
        activite(Activite.Type.CONNEXION, u, il_y_a=100)
        activite(Activite.Type.TELECHARGEMENT, u, 1)
        r = self.client.get(reverse("statistiques:export_csv"), {"periode": "90"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        contenu = r.content.decode("utf-8-sig")
        for texte in ("Utilisateurs actifs", "Connexions", "Taux de traitement", "Lectures d'actualités",
                      "Événements de la période", "Documents les plus téléchargés"):
            self.assertIn(texte, contenu)
        self.assertNotIn("None", contenu)
        self.assertNotIn("Taux de résolution", contenu)
        ligne = next(l for l in contenu.splitlines() if l.startswith("Tickets traités"))
        self.assertTrue(ligne.endswith(";;"))  # pas d'évolution exportée (comme à l'écran)

    def test_utilisateur_simple_refuse(self):
        self.client.logout()
        creer_user("simple")
        self.client.login(email=make_email("simple"), password=PASSWORD)
        for nom in ("statistiques:compteurs", "statistiques:export_csv"):
            self.assertEqual(self.client.get(reverse(nom)).status_code, 302)
        for nom in ("rapport_detail", "rapport_csv", "rapport_pdf"):
            self.assertEqual(self.client.get(reverse(f"statistiques:{nom}", args=[1])).status_code, 302)
        for nom in ("rapport_calculer", "rapport_resume", "rapport_priorites"):
            self.assertEqual(self.client.post(reverse(f"statistiques:{nom}", args=[1])).status_code, 302)


class RapportIntelligentTests(TestCase):
    """Sprint 3 : US-15, US-50, US-54, US-98 et US-99."""

    def setUp(self):
        self.admin = creer_user("admin", role="ADMIN")
        self.u = creer_user("u")
        self.client.login(email=make_email("admin"), password=PASSWORD)
        self.auj = timezone.localdate()

    # ---- outils
    def rapport(self, jours=30, **champs):
        r = Rapport(titre="Bilan", date_debut=self.auj - timedelta(days=jours - 1), date_fin=self.auj, **champs)
        r.figer()
        r.save()
        return r

    def document(self, titre="Guide", il_y_a=0):
        Document = apps.get_model("DocumentApp", "Document")
        d = Document.objects.create(titreDocument=titre, auteur=self.u)
        if il_y_a:
            Document.objects.filter(pk=d.pk).update(created_at=timezone.now() - timedelta(days=il_y_a))
        return d

    def actualite(self, titre="Info", statut="PUBLIE"):
        return apps.get_model("actualites", "Actualite").objects.create(titre=titre, description="Texte", statut=statut)

    def evenement(self, capacite, confirmes=0, dans=5, statut="PUBLIE"):
        Evenement = apps.get_model("evenements", "Evenement")
        e = Evenement.objects.create(titre=f"Atelier {capacite}", statut=statut, capacite=capacite, cree_par=self.admin,
                                     date_evenement=timezone.now() + timedelta(days=dans))
        Participation = Evenement._meta.get_field("participations").related_model
        n = get_user_model().objects.count()
        for i in range(confirmes):
            Participation.objects.create(evenement=e, utilisateur=creer_user(f"p{n + i}"), statut="CONFIRMEE")
        return e

    def actions(self, r):
        return {a["cle"]: a for a in r.donnees["actions"]}

    def poster(self, nom, r, **donnees):
        reponse = self.client.post(reverse(f"statistiques:{nom}", args=[r.pk]), donnees, follow=True)
        r.refresh_from_db()
        return reponse

    # ---- US-15
    def test_compteurs_identiques_au_tableau_de_bord(self):
        self.document()
        self.actualite()
        self.actualite(statut="BROUILLON")
        self.evenement(10)
        self.evenement(10, statut="ANNULE")
        for statut in ("OUVERT", "EN_COURS", "EN_ATTENTE", "RESOLU"):
            ticket(self.u, statut)
        r = self.rapport()
        valeurs = {c["cle"]: c["valeur"] for c in r.donnees["compteurs"]}
        self.assertEqual(valeurs, {"utilisateurs": 2, "documents": 1, "actualites": 1, "evenements": 1, "tickets_a_traiter": 3})
        stats = self.client.get(reverse("statistiques:compteurs")).context["stats"]
        self.assertEqual(valeurs, {cle: stats[cle] for cle in valeurs})
        self.assertEqual(valeurs["documents"], compteurs_globaux()["documents"])

    def test_indicateurs_identiques_au_tableau_de_bord(self):
        activite(Activite.Type.CONNEXION, self.u, il_y_a=100)
        for il_y_a in (0, 2, 40):
            activite(Activite.Type.TELECHARGEMENT, self.u, 1, il_y_a=il_y_a)
        ticket(self.u, "RESOLU")
        r = self.rapport()
        kpis = tableau_de_bord(r.date_debut, r.date_fin)["kpis"]
        for i in r.donnees["indicateurs"]:
            self.assertEqual(i["valeur"], kpis[i["cle"]]["valeur"], i)
            if i["cle"] != "tickets_traites":
                self.assertEqual((i["precedent"], i["variation"]), (kpis[i["cle"]]["precedent"], kpis[i["cle"]]["variation"]))
        self.assertEqual(r.donnees["taux_traitement"], 100)

    def test_chiffres_figes_apres_enregistrement(self):
        self.client.post(reverse("statistiques:rapport_generer"),
                         {"titre": "Bilan du mois", "date_debut": self.auj - timedelta(days=9), "date_fin": self.auj})
        r = Rapport.objects.get()
        avant = r.donnees
        self.document()
        ticket(self.u)
        self.poster("rapport_calculer", r)  # un rapport déjà calculé ne bouge pas
        self.client.post(reverse("statistiques:rapport_modifier", args=[r.pk]),
                         {"titre": "Autre titre", "date_debut": r.date_debut, "date_fin": r.date_fin})
        r.refresh_from_db()
        self.assertEqual((r.titre, r.donnees), ("Autre titre", avant))

    def test_periode_precedente_vide_et_base_vide(self):
        activite(Activite.Type.CONNEXION, self.u)  # journal ouvert aujourd'hui : pas de période précédente
        r = self.rapport()
        connexions = next(i for i in r.donnees["indicateurs"] if i["cle"] == "connexions")
        self.assertEqual((connexions["precedent"], connexions["variation"]), (None, None))
        Activite.objects.all().delete()
        for r in (self.rapport(), self.rapport(jours=1), self.rapport(jours=9000)):
            self.assertIsNone(r.donnees["taux_traitement"])  # 0 ticket créé : pas de division par zéro
            page = self.client.get(reverse("statistiques:rapport_detail", args=[r.pk]))
            self.assertContains(page, "non comparé")
            self.assertContains(page, "Aucune activité n'a encore été enregistrée.", html=False)
            self.assertEqual(self.client.get(reverse("statistiques:rapport_pdf", args=[r.pk])).status_code, 200)

    def test_ancien_rapport_garde_son_texte(self):
        r = Rapport.objects.create(titre="Ancien", contenu="SYNTHÈSE D'ORIGINE", date_debut=self.auj, date_fin=self.auj)
        page = self.client.get(reverse("statistiques:rapport_detail", args=[r.pk]))
        self.assertContains(page, "Calculer les chiffres")
        self.assertContains(self.client.get(reverse("statistiques:rapport_list")), "À calculer")
        self.assertEqual(self.client.get(reverse("statistiques:rapport_pdf", args=[r.pk])).status_code, 302)
        self.poster("rapport_calculer", r)
        self.assertTrue(r.donnees)
        self.assertEqual(r.contenu, "SYNTHÈSE D'ORIGINE")

    # ---- US-50
    def test_tickets_sans_reponse_comme_la_liste_du_support(self):
        Commentaire = apps.get_model("support", "Commentaire")
        repondu, interne, relance = ticket(self.u), ticket(self.u), ticket(self.u)
        Commentaire.objects.create(ticket=repondu, auteur=self.admin, contenu="Bonjour")
        Commentaire.objects.create(ticket=interne, auteur=self.admin, contenu="Note", interne=True)
        Commentaire.objects.create(ticket=relance, auteur=self.u, contenu="Toujours en panne")
        ticket(self.u, "RESOLU")
        ticket(self.u, il_y_a=60)  # hors période
        r = self.rapport()
        self.assertEqual(self.actions(r)["tickets"]["nombre"], 2)
        page = self.client.get(reverse("statistiques:rapport_detail", args=[r.pk]))
        lien = page.context["actions"][0]["url"]
        self.assertEqual({t.pk for t in self.client.get(lien).context["tickets"]}, {interne.pk, relance.pk})

    def test_documents_jamais_telecharges_et_non_pas_sur_la_periode(self):
        ancien, jamais = self.document("Ancien", il_y_a=200), self.document("Jamais", il_y_a=200)
        activite(Activite.Type.TELECHARGEMENT, self.u, ancien.pk, il_y_a=90)  # téléchargé, mais avant la période
        activite(Activite.Type.CONSULTATION_ACTUALITE, self.u, jamais.pk)  # même numéro, autre type : ne compte pas
        r = self.rapport()
        action = self.actions(r)["documents"]
        self.assertEqual((action["nombre"], action["elements"]), (1, [{"pk": jamais.pk, "titre": "Jamais"}]))
        self.assertEqual(r.actions[0]["titre"], "1 document sans téléchargement enregistré")

    def test_actualites_jamais_lues_publiees_seulement(self):
        lue, jamais = self.actualite("Lue"), self.actualite("Jamais")
        self.actualite("Brouillon", statut="BROUILLON")
        activite(Activite.Type.CONSULTATION_ACTUALITE, self.u, lue.pk)
        self.assertEqual(self.actions(self.rapport())["actualites"]["elements"], [{"pk": jamais.pk, "titre": "Jamais"}])

    def test_journal_vide_rien_n_est_dit_jamais_utilise(self):
        Activite.objects.all().delete()
        self.document()
        self.actualite()
        self.assertEqual(self.rapport().donnees["actions"], [])

    def test_evenements_peu_remplis(self):
        peu = self.evenement(4, confirmes=1)
        self.evenement(2, confirmes=1)          # exactement 50 % : pas signalé
        self.evenement(None)                    # sans limite de places
        self.evenement(0)                       # capacité nulle : pas de division par zéro
        self.evenement(10, dans=-2)             # passé
        self.evenement(10, statut="BROUILLON")
        self.assertEqual([e["pk"] for e in self.actions(self.rapport())["evenements"]["elements"]], [peu.pk])

    def test_aucune_action_et_liens_valides(self):
        Activite.objects.all().delete()
        r = self.rapport()
        self.assertContains(self.client.get(reverse("statistiques:rapport_detail", args=[r.pk])), "Aucune action nécessaire")
        activite(Activite.Type.CONNEXION, self.u)
        ticket(self.u)
        self.document()
        self.actualite()
        self.evenement(10)
        r = self.rapport()
        page = self.client.get(reverse("statistiques:rapport_detail", args=[r.pk]))
        self.assertEqual(len(page.context["actions"]), 4)
        for a in page.context["actions"]:
            for url in [a["url"]] + [e["url"] for e in a["elements"]]:
                self.assertEqual(self.client.get(url).status_code, 200, url)

    # ---- US-54
    def test_exports_identiques_aux_chiffres_enregistres(self):
        from pypdf import PdfReader
        activite(Activite.Type.CONNEXION, self.u, il_y_a=100)
        for _ in range(3):
            activite(Activite.Type.TELECHARGEMENT, self.u, 999)
        self.document("A & <b>B</b>")
        r = self.rapport(description="Texte <i> & suite")
        r.titre = "=Bilan & <test> 😀"
        r.resume_ia = "Proposition secrète"
        r.save()
        ticket(self.u)  # après le calcul : ne doit apparaître nulle part
        lignes = list(csv.reader(io.StringIO(self.client.get(reverse("statistiques:rapport_csv", args=[r.pk]))
                                             .content.decode("utf-8-sig")), delimiter=";"))
        self.assertTrue(all(len(l) == 5 for l in lignes))
        self.assertEqual(lignes[1][2][:2], "'=")
        for groupe, rubrique in (("compteurs", "Chiffres clés de la plateforme"), ("indicateurs", "Indicateurs de la période")):
            for c in r.donnees[groupe]:
                self.assertIn([rubrique, c["libelle"], str(c["valeur"])], [l[:3] for l in lignes])
        reponse = self.client.get(reverse("statistiques:rapport_pdf", args=[r.pk]))
        self.assertEqual(reponse["Content-Type"], "application/pdf")
        texte = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(reponse.content)).pages)
        for attendu in ["=Bilan & <test>", "1 document sans téléchargement", "Comment lire ce rapport", "A & <b>B</b>"] + [c["libelle"] for c in r.donnees["indicateurs"]]:
            self.assertIn(attendu, texte)
        self.assertNotIn("secrète", texte)  # une proposition non validée ne sort jamais

    # ---- US-98
    def test_resume_generer_modifier_valider_regenerer(self):
        r = self.rapport()
        with patch("statistiques.ia.active", return_value=True), patch("statistiques.ia.demander") as demander:
            demander.return_value = "Le rapport compte 2\u202futilisateurs et 777 connexions."
            page = self.poster("rapport_resume", r, action="generer")
            self.assertEqual(r.resume, "")
            self.assertContains(page, "non validée")
            self.assertEqual(page.context["nombres_inconnus"], ["777"])
            page = self.poster("rapport_resume", r, action="valider", resume="Texte corrigé, 2 utilisateurs.")
            self.assertContains(page, "Résumé validé et enregistré")
            self.assertNotContains(page, "<textarea")
            page = self.poster("rapport_resume", r, action="valider", resume="Modifié après coup.")  # refusé aussi côté serveur
            self.assertContains(page, "plus modifiable")
            self.assertEqual(r.resume, "Texte corrigé, 2 utilisateurs.")
            self.assertEqual((r.resume, r.resume_ia), ("Texte corrigé, 2 utilisateurs.", ""))
            demander.return_value = "Nouvelle proposition."
            page = self.poster("rapport_resume", r, action="generer")
            self.assertEqual((r.resume, r.resume_ia), ("Texte corrigé, 2 utilisateurs.", "Nouvelle proposition."))
            self.assertContains(page, "Résumé validé actuel")
            self.poster("rapport_resume", r, action="valider", resume="   ")
            self.assertEqual(r.resume, "Texte corrigé, 2 utilisateurs.")
            self.poster("rapport_resume", r, action="retirer")
            self.assertEqual((r.resume, r.resume_ia), ("Texte corrigé, 2 utilisateurs.", ""))

    def test_ia_en_panne_rapport_complet(self):
        r = self.rapport()
        with patch("statistiques.ia.active", return_value=True):
            for effet in ({"side_effect": ia.IAIndisponible("délai")}, {"return_value": ""}, {"return_value": None},
                          {"return_value": "x" * 2001}):
                with patch("statistiques.ia.demander", **effet):
                    page = self.poster("rapport_resume", r, action="generer")
                self.assertContains(page, "Le rapport reste complet")
                self.assertContains(page, "Chiffres clés de la plateforme")
                self.assertEqual(r.resume_ia, "")
        with patch("statistiques.ia.active", return_value=False):
            self.assertContains(self.client.get(reverse("statistiques:rapport_detail", args=[r.pk])), "pas configurée")

    @override_settings(GROQ_API_KEY="cle-test", GROQ_MODEL="openai/gpt-oss-20b")
    def test_appel_ia_reflexion_courte_et_cause_affichee(self):
        def reponse(texte):
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": texte}}]}).encode())

        r = self.rapport()
        with patch("urllib.request.urlopen") as urlopen, self.assertLogs("statistiques.ia", "WARNING") as logs:
            urlopen.side_effect = [reponse(""), reponse("Bonne période.")]  # texte vide : un second essai
            self.poster("rapport_resume", r, action="generer")
            self.assertEqual(r.resume_ia, "Bonne période.")
            self.assertEqual(json.loads(urlopen.call_args.args[0].data)["reasoning_effort"], "low")
            for panne, message in (
                (urllib.error.HTTPError("u", 429, "", {}, io.BytesIO(b"quota")), "est atteinte"),
                (urllib.error.HTTPError("u", 400, "", {}, io.BytesIO(b"")), "erreur 400"),
                (TimeoutError("timed out"), "pas répondu à temps"),
            ):
                urlopen.reset_mock()
                urlopen.side_effect = panne
                self.assertContains(self.poster("rapport_resume", r, action="generer"), message)
                self.assertEqual(urlopen.call_count, 1)
        self.assertNotIn("cle-test", " ".join(logs.output))

    # ---- US-32 : rapport du mois en un clic
    def test_rapport_du_mois(self):
        def cliquer(jour, **ia_simulee):
            with patch("statistiques.views.timezone.localdate", return_value=jour), \
                    patch("statistiques.ia.demander", **ia_simulee) as demander:
                page = self.client.post(reverse("statistiques:rapport_du_mois"), follow=True)
            return page, demander.call_count

        page, _ = cliquer(date(2026, 8, 20), return_value="Le mois est calme.")
        r = Rapport.objects.get()
        self.assertEqual((r.titre, r.date_debut, r.date_fin), ("Rapport d'août 2026", date(2026, 8, 1), date(2026, 8, 20)))
        self.assertTrue(r.donnees and r.resume_ia.startswith("Le mois est calme."))
        self.assertEqual(r.resume, "")  # jamais validé tout seul
        self.assertContains(page, "non validée")

        page, appels = cliquer(date(2026, 8, 25), return_value="Autre texte.")  # second clic : ni doublon ni écrasement
        self.assertContains(page, "existe déjà")
        self.assertContains(page, "change sa date de fin")
        self.assertEqual((Rapport.objects.count(), appels), (1, 0))

        page, _ = cliquer(date(2026, 10, 1), side_effect=ia.IAIndisponible("L'IA est en panne."))  # le 1er : mois terminé
        r = Rapport.objects.get(titre="Rapport de septembre 2026")
        self.assertEqual((r.date_debut, r.date_fin, r.resume_ia), (date(2026, 9, 1), date(2026, 9, 30), ""))
        self.assertTrue(r.donnees)
        self.assertContains(page, "mais sans résumé")

        self.assertEqual(self.client.get(reverse("statistiques:rapport_du_mois")).status_code, 405)
        self.client.force_login(self.u)
        self.client.post(reverse("statistiques:rapport_du_mois"))
        self.assertEqual(Rapport.objects.count(), 2)

    def test_aucune_donnee_personnelle_envoyee(self):
        activite(Activite.Type.CONNEXION, self.u)
        self.document("Contrat de Madame Secret")
        self.evenement(10)
        ticket(self.u)
        r = self.rapport(description="Confidentiel", note="Note interne")
        with patch("statistiques.ia.demander", return_value="Résumé.") as demander:
            ia.rediger_resume(r.donnees)
        envoye = json.dumps(demander.call_args.args, ensure_ascii=False)
        for interdit in ("Secret", "Atelier", self.u.email, "Confidentiel", "Note interne", "Bilan"):
            self.assertNotIn(interdit, envoye)

    def test_faits_envoyes_a_l_ia_lisibles(self):
        ticket(self.u)
        ticket(self.u, il_y_a=60)
        d = self.rapport().donnees
        with patch("statistiques.ia.demander", return_value="Du 2026-12-05 au 5 mars.") as demander:
            self.assertEqual(ia.rediger_resume(d), "Du 05/12/2026 au 5 mars.\n\nActions prioritaires :\n"
                             "• Répondre au ticket sans réponse.")
            self.assertEqual(ia.rediger_resume({**d, "actions": []}), "Du 05/12/2026 au 5 mars.")  # rien à signaler
            trois = [{"cle": cle, "nombre": 3, "elements": []} for cle in FICHES]
            self.assertIn("• Relancer les inscriptions aux 3 événements peu remplis.\n",
                          ia.rediger_resume({**d, "actions": trois}))
        envoye = demander.call_args.args[0][1]["content"]
        self.assertNotRegex(envoye, r"\d{4}-\d{2}-\d{2}")
        self.assertNotIn("null", envoye)
        self.assertEqual(json.loads(envoye)["tickets"], {"crees": 1, "restent_a_traiter": 1})
        page = self.client.get(reverse("statistiques:rapport_detail", args=[Rapport.objects.get().pk]))
        self.assertContains(page, "Tickets à traiter : 1 créé sur la période, 2 au total.")

    def test_resume_en_vraies_phrases(self):
        d = self.rapport().donnees
        for i, (valeur, evolution) in zip(d["indicateurs"], [(46, 31), (122, 34), (98, 42), (96, 71), (12, -33), (1, None)]):
            i.update(valeur=valeur, variation=evolution)
        d.update(debut="2026-12-22", fin="2026-12-28", actions=[], taux_traitement=8)
        faits = ia._faits(d)
        self.assertEqual(faits["periode"], "du 22 au 28 décembre 2026")
        self.assertEqual(faits["activite"], {"tendance": "en hausse", "evolutions": [
            "lectures d'actualités (+71 %)", "téléchargements de documents (+42 %)", "connexions (+34 %)"]})
        midi = "2027-01-04T11:00:00+00:00"
        c = comparaison({"calcule_le": midi, "debut": "2026-12-22", "fin": "2026-12-28", "debut_precedent": "2026-12-15", "fin_precedent": "2026-12-21"})
        self.assertEqual(c, {"periode": "22 au 28/12", "avant": "15 au 21/12",
                             "phrase": "Cette période comparée aux 7 jours juste avant, du 15/12/2026 au 21/12/2026.", "incomplete": ""})
        c = comparaison({"calcule_le": midi, "debut": "2027-01-01", "fin": "2027-01-04", "debut_precedent": "2026-12-28", "fin_precedent": "2026-12-31"})
        self.assertEqual((c["periode"], c["avant"]), ("01 au 04/01", "28 au 31/12"))
        self.assertRegex(c["incomplete"], r"La journée du 04/01/2027 est incomplète : les chiffres s'arrêtent à \d\d:00\.")
        c = comparaison({"calcule_le": midi, "debut": "2027-01-01", "fin": "2027-01-01", "debut_precedent": "2026-12-31", "fin_precedent": "2026-12-31"})
        self.assertEqual((c["periode"], c["phrase"]), ("01/01", "Cette journée comparée à la veille, le 31/12/2026."))
        for debut, fin, attendu in [("2026-11-29", "2026-12-28", "du 29 novembre au 28 décembre 2026"),
                                    ("2026-12-29", "2027-01-04", "du 29 décembre 2026 au 4 janvier 2027"),
                                    ("2026-12-28", "2026-12-28", "le 28 décembre 2026")]:
            self.assertEqual(ia._periode({"debut": debut, "fin": fin}), attendu)
        # texte réellement renvoyé par Groq le 28/12/2026 : une énumération, redemandée une fois
        liste = ("du 22 décembre 2026 au 28 décembre 2026 : Utilisateurs actifs 46 (+31 %), Connexions 122 (+34 %), Téléchargements de "
                 "documents 98 (+42 %), Lectures d'actualités 96 (+71 %) ;\nTickets créés 12 (-33 %) et 8 % ont été traités.")
        phrases = ("Du 22 au 28 décembre 2026, l'activité progresse : lectures d'actualités (+71 %) et connexions (+34 %).\n"
                   "Le nombre de tickets créés diminue de 33 %, mais seulement 1 des 12 tickets a été traité.")
        for reponses, attendu in [([liste, phrases], phrases), ([phrases], phrases), ([liste, liste], "D" + liste[1:]), ([liste, ""], "D" + liste[1:])]:
            with patch("statistiques.ia.demander", side_effect=reponses) as demander:
                self.assertEqual(ia.rediger_resume(d), attendu)
                self.assertEqual(demander.call_count, len(reponses))
        self.assertEqual(ia.nombres_inconnus(phrases + liste, d), [])
        for brut, propre in [("Le nombre de tickets créés diminue de -33 % : 12 créés.", "Le nombre de tickets créés diminue de 33 % : 12 créés."),
                             ("Connexions (-33 %), une évolution de -33 %.", "Connexions (-33 %), une évolution de -33 %.")]:
            self.assertEqual(ia._nettoyer(brut), propre)
            self.assertEqual(ia.nombres_inconnus(propre, d), [])

    def test_faits_hausse_baisse_stabilite_absence(self):
        d = self.rapport().donnees

        def activite_envoyee(*variations, valeur=5):
            for i, v in zip(d["indicateurs"], variations):
                i.update(valeur=valeur, variation=v)
            return ia._faits(d)["activite"]

        baisse = activite_envoyee(-10, -20, -30, -40)
        self.assertEqual((baisse["tendance"], len(baisse["evolutions"])), ("en baisse", 3))
        # la seule baisse est toujours citée, même si c'est la plus petite évolution
        contraste = activite_envoyee(-2, 20, 30, 40)
        self.assertEqual(contraste, {"tendance": "contrastée", "evolutions": [
            "lectures d'actualités (+40 %)", "téléchargements de documents (+30 %)", "utilisateurs actifs (-2 %)"]})
        self.assertEqual(activite_envoyee(0, 0, 0, 0), {"tendance": "stable"})
        self.assertEqual(activite_envoyee(None, None, None, None)["valeurs_sans_comparaison"][0], "utilisateurs actifs : 5")
        self.assertEqual(activite_envoyee(None, None, 0, 0, valeur=0), {"tendance": "aucune activité enregistrée"})

    def test_resume_80_mots_maximum(self):
        ticket(self.u)
        r = self.rapport()
        long, court = "Mot " * 78 + "fin.", "Activité stable."
        with patch("statistiques.ia.active", return_value=True), patch("statistiques.ia.demander") as demander:
            demander.side_effect = [long, court]  # la liste des actions compte dans la limite
            self.assertNotContains(self.poster("rapport_resume", r, action="generer"), "À raccourcir")
            self.assertTrue(r.resume_ia.startswith(court))
            demander.side_effect = [long, long]
            self.assertContains(self.poster("rapport_resume", r, action="generer"), "À raccourcir : 86 mots")
        # avec les quatre actions, il reste au moins les 45 mots demandés à l'IA
        d = {**r.donnees, "actions": [{"cle": c, "nombre": 30, "elements": []} for c in FICHES]}
        self.assertLessEqual(ia.nombre_de_mots(ia._actions(d)) + 45, ia.MOTS_MAX)

    def test_fiches_action_et_rapport_enregistre_avant(self):
        activite(Activite.Type.CONNEXION, self.u)
        r = self.rapport()
        for n in (1, 3):
            for cle in FICHES:
                f = fiche_action({"cle": cle, "nombre": n, "elements": []}, r.donnees)
                self.assertTrue(f["titre"].startswith(f"{n} "))
                self.assertIn(f["priorite"], ia.PRIORITES.values())
                self.assertFalse(any(t in " ".join(map(str, f.values())) for t in ("{", "None")), f)
        # format enregistré avant : titre, conseil et justification de l'IA en plus
        r.donnees["actions"] = [{"cle": "documents", "nombre": 3, "titre": "3 documents jamais téléchargés", "conseil": "Ancien conseil.",
                                 "elements": [{"pk": 1, "titre": "Guide"}]}]
        r.priorites = [{"cle": "documents", "priorite": "Moyenne", "justification": "Ancien avis."}]
        r.resume, r.resume_valide_le = "Résumé validé : 3 documents jamais téléchargés.", timezone.now()
        r.save()
        avant = r.donnees
        page = self.client.get(reverse("statistiques:rapport_detail", args=[r.pk]))
        for attendu in ("3 documents sans téléchargement enregistré", "Priorité moyenne", "Constat", "Objectif", "Guide", r.resume):
            self.assertContains(page, attendu)
        self.assertEqual(self.client.get(reverse("statistiques:rapport_pdf", args=[r.pk])).status_code, 200)
        r.refresh_from_db()
        self.assertEqual(r.donnees, avant)

    def test_nombres_du_texte_verifies(self):
        for _ in range(3):  # plus la connexion de l'administrateur
            activite(Activite.Type.CONNEXION, self.u)
        d = self.rapport().donnees
        self.assertEqual(ia.nombres_inconnus(f"4 connexions, 2 utilisateurs, en {self.auj.year}.", d), [])
        self.assertEqual(ia.nombres_inconnus("1 200 connexions et 45,5 % de hausse", d), ["1 200", "45,5"])

    def test_dates_modifiees_resume_valide_conserve_mais_a_revoir(self):
        r = self.rapport(resume="Résumé validé", resume_valide_le=timezone.now() - timedelta(minutes=1))
        self.client.post(reverse("statistiques:rapport_modifier", args=[r.pk]),
                         {"titre": "Bilan", "date_debut": r.date_debut - timedelta(days=5), "date_fin": r.date_fin})
        r.refresh_from_db()
        self.assertEqual((r.resume, r.resume_a_revoir), ("Résumé validé", True))
        self.assertEqual(r.donnees["debut"], r.date_debut.isoformat())
        self.assertContains(self.client.get(reverse("statistiques:rapport_detail", args=[r.pk])), "à revoir")

    # ---- US-99
    def test_priorites_suggerees_ou_ordre_normal(self):
        from pypdf import PdfReader
        activite(Activite.Type.CONNEXION, self.u)
        ticket(self.u)
        self.document()
        r = self.rapport()
        normal = [a["cle"] for a in r.actions]
        self.assertEqual(normal, ["tickets", "documents"])

        def ligne(cle, priorite="ELEVEE"):
            return {"cle": cle, "priorite": priorite}

        refusees = ["pas du json", "[]", None, {"actions": [ligne("tickets")]},
                    {"actions": [ligne("tickets"), ligne("tickets")]}, {"actions": [ligne("tickets"), ligne("inventee")]},
                    {"actions": [ligne("tickets", "URGENT"), ligne("documents")]}]
        with patch("statistiques.ia.active", return_value=True), patch("statistiques.ia.demander") as demander:
            for reponse in refusees:
                demander.return_value = json.dumps(reponse) if isinstance(reponse, dict) else reponse
                page = self.poster("rapport_priorites", r, action="suggerer")
                self.assertIsNone(r.priorites, reponse)
                self.assertContains(page, "ordre actuel est conservé")
            demander.reset_mock()
            demander.side_effect = ia.IAIndisponible("délai")
            self.poster("rapport_priorites", r, action="suggerer")
            self.assertEqual(demander.call_count, 1)  # une panne n'est pas réessayée
            bonne = json.dumps({"actions": [ligne("documents"), ligne("tickets", "FAIBLE")]})
            demander.side_effect = ["pas du json", bonne]  # une réponse inutilisable l'est une fois
            page = self.poster("rapport_priorites", r, action="suggerer")
        self.assertEqual([(a["cle"], a["priorite"], a["nombre"]) for a in r.actions], [("documents", "Élevée", 1), ("tickets", "Faible", 1)])
        self.assertContains(page, "Priorités suggérées par l'IA", html=False)
        pdf = PdfReader(io.BytesIO(self.client.get(reverse("statistiques:rapport_pdf", args=[r.pk])).content))
        self.assertIn("priorités suggérés par l'IA", " ".join(p.extract_text() for p in pdf.pages))
        self.poster("rapport_priorites", r, action="retirer")
        self.assertEqual([a["cle"] for a in r.actions], normal)
