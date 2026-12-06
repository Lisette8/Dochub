from datetime import date, timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from users.testing import PASSWORD, make_email

from .middleware import ActiviteMiddleware
from .models import Activite
from .services import (
    constats, granularite_depuis_requete, granularites_possibles, moyenne_mobile, periode_depuis_requete,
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
