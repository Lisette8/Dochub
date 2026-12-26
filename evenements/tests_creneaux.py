from datetime import datetime, time, timedelta
from unittest import mock

from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from users.models import User

from . import creneaux
from .models import Evenement, Participation
from .tests import FORMAT, BaseEvenementTest, creer_evenement

C = Evenement.Categorie
M = Evenement.Mode
SAMEDI, MARDI = 5, 1


class BaseCreneaux(BaseEvenementTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.membres = [User.objects.create_user(
            email=f"m{i}@dochub.test", password=None, first_name="M", last_name=str(i)) for i in range(10)]

    def setUp(self):
        super().setUp()
        aujourd_hui = timezone.localdate()
        self.lundi = aujourd_hui + timedelta(days=7 + (7 - aujourd_hui.weekday()) % 7)

    def moment(self, semaine, jour, heure, minute=0):
        return timezone.make_aware(datetime.combine(
            self.lundi + timedelta(weeks=semaine, days=jour), time(heure, minute)))

    def passe(self, semaines, jour, heure, presents, inscrits=10, **kwargs):
        evenement = creer_evenement(date_evenement=self.moment(-1 - semaines, jour, heure), lieu="Ancienne salle", **kwargs)
        Participation.objects.bulk_create([
            Participation(evenement=evenement, utilisateur=u, present=i < presents)
            for i, u in enumerate(self.membres[:inscrits])
        ])
        return evenement

    def projet(self, **kwargs):
        valeurs = {"titre": "Atelier Python", "description": "Programmer en Python", "categorie": C.ATELIER, "lieu": "Salle A1"}
        return Evenement(**{**valeurs, **kwargs})

    def suggerer(self, projet=None, heures=2, du=None, au=None):
        du = du or self.lundi
        return creneaux.suggerer(projet or self.projet(), timedelta(hours=heures), du, au or du + timedelta(days=5))["creneaux"]


class HistoriqueTests(BaseCreneaux):
    def test_taux_par_jour_tranche_et_categorie(self):
        self.passe(3, SAMEDI, 10, 9)
        self.passe(4, SAMEDI, 11, 7)
        self.passe(3, MARDI, 18, 3, categorie=C.CONFERENCE)
        h = creneaux.lire_historique()
        cellule = h.cellules[C.ATELIER, SAMEDI, "MATIN"]
        self.assertEqual((cellule.presents, cellule.inscrits, cellule.evenements), (16, 20, 2))
        cellule = h.cellules[C.CONFERENCE, MARDI, "FIN_JOURNEE"]
        self.assertEqual((cellule.presents, cellule.inscrits), (3, 10))
        self.assertEqual(h.heures[SAMEDI, 10], 9)

    def test_donnees_exclues(self):
        self.passe(3, SAMEDI, 10, 9, statut=Evenement.Statut.ANNULE)
        self.passe(3, SAMEDI, 14, 0)
        attente = self.passe(4, SAMEDI, 10, 5)
        Participation.objects.filter(evenement=attente, present=False).update(statut=Participation.Statut.ANNULEE)
        futur = creer_evenement(date_evenement=self.moment(0, SAMEDI, 10))
        Participation.objects.create(evenement=futur, utilisateur=self.alice)
        h = creneaux.lire_historique()
        self.assertEqual((h.tout.presents, h.tout.inscrits, h.tout.evenements, h.ignores), (5, 5, 1, 1))

    def test_heure_locale_de_tunis(self):
        self.passe(3, SAMEDI, 0, 5)
        self.assertEqual(dict(creneaux.lire_historique().heures), {(SAMEDI, 0): 5})

    def test_generalisation_progressive(self):
        self.passe(3, SAMEDI, 10, 9)
        self.passe(4, SAMEDI, 10, 9)
        h = creneaux.lire_historique()
        self.assertEqual(h.estimer(C.ATELIER, SAMEDI, "MATIN")[1:], ("categorie", 2))
        self.assertEqual(h.estimer(C.CONFERENCE, SAMEDI, "MATIN")[1:], ("moment", 2))
        self.assertEqual(h.estimer(C.ATELIER, MARDI, "MATIN")[1:], ("categorie_seule", 2))
        self.assertEqual(h.estimer(C.CONFERENCE, MARDI, "MATIN")[1:], ("general", 2))
        self.assertEqual(creneaux.Historique().estimer(C.ATELIER, 0, "MATIN"), (None, "aucun", 0))


class ClassementTests(BaseCreneaux):
    def historique(self):
        for semaine in (3, 4):
            self.passe(semaine, SAMEDI, 10, 10)
            self.passe(semaine, MARDI, 14, 7)
            self.passe(semaine, 0, 9, 2)

    def test_trois_meilleurs_classes(self):
        self.historique()
        choix = self.suggerer()
        self.assertEqual(len(choix), 3)
        self.assertEqual((choix[0]["jour"], choix[0]["debut"].hour), (SAMEDI, 10))
        self.assertEqual([c["score"] for c in choix], sorted((c["score"] for c in choix), reverse=True))
        self.assertEqual(len({c["debut"].date() for c in choix}), 3)
        self.assertIn("meilleure présence que d'habitude le samedi matin", choix[0]["raisons"][0])
        self.assertNotIn(0, [c["jour"] for c in choix[:1]])
        self.assertEqual([c["debut"] for c in self.suggerer()], [c["debut"] for c in choix])

    def test_formule_du_score(self):
        self.historique()
        for c in self.suggerer():
            self.assertAlmostEqual(c["score"], 0.7 * c["presence"] + 0.3 * (1 - c["penalite"]))

    def test_sans_historique_aucun_taux_invente(self):
        choix = self.suggerer()
        self.assertEqual(len(choix), 3)
        self.assertTrue(all(c["presence"] is None for c in choix))
        self.assertIn("Aucun historique de présence", choix[0]["raisons"][0])

    def test_duree_prise_en_compte(self):
        for heures in (1, 3, 8):
            for c in self.suggerer(heures=heures):
                self.assertEqual(c["fin"] - c["debut"], timedelta(hours=heures))
                self.assertLessEqual(c["fin"], timezone.make_aware(datetime.combine(c["debut"].date(), time(22))))
        for c in self.suggerer(heures=32):
            self.assertEqual((c["fin"].date() - c["debut"].date()).days, 1)
            self.assertLessEqual(c["fin"].hour, 22)

    def test_jamais_dans_le_passe(self):
        hier = timezone.localdate() - timedelta(days=1)
        for c in self.suggerer(du=hier, au=hier + timedelta(days=4)):
            self.assertGreater(c["debut"], timezone.now())


class ConflitsTests(BaseCreneaux):
    def test_aucun_chevauchement_au_meme_lieu(self):
        for jour in range(6):
            creer_evenement(date_evenement=self.moment(0, jour, 9, 30), lieu="salle  a1", titre=f"Occupé {jour}")
        brouillon = creer_evenement(date_evenement=self.moment(0, 0, 14), lieu="Salle A1", statut=Evenement.Statut.BROUILLON)
        occupes = [(e.date_evenement, e.date_fin) for e in Evenement.objects.all()]
        with mock.patch.object(creneaux, "NB_CRENEAUX", 100):
            choix = self.suggerer()
        self.assertTrue(choix)
        for c in choix:
            for debut, fin in occupes:
                self.assertFalse(c["debut"] < fin and debut < c["fin"], (c["debut"], debut))
        brouillon.delete()

    def test_lieu_occupe_toute_la_periode(self):
        creer_evenement(date_evenement=self.moment(0, 0, 0), date_fin=self.moment(1, 6, 23), lieu="Salle A1")
        self.assertEqual(self.suggerer(), [])
        self.assertEqual(len(self.suggerer(self.projet(mode=M.EN_LIGNE, lieu=""))), 3)
        self.assertEqual(len(self.suggerer(self.projet(lieu="Salle A2"))), 3)

    def test_hybride_n_occupe_que_les_jours_en_presentiel(self):
        lundi, mardi = self.lundi, self.lundi + timedelta(days=1)
        evenement = creer_evenement(
            mode=M.HYBRIDE, date_evenement=self.moment(0, 0, 9), date_fin=self.moment(0, 1, 17), lieu="Salle A1",
            planning_hybride={lundi.isoformat(): "PRESENTIEL", mardi.isoformat(): "EN_LIGNE"})
        self.assertEqual(evenement.occupations(), [(self.moment(0, 0, 9), self.moment(0, 1, 0))])

    def test_penalite_proportionnelle(self):
        concurrent = creer_evenement(
            titre="Atelier Python", description="Programmer en Python", date_evenement=self.moment(0, 0, 10), lieu="Amphi")
        projet = self.projet()
        similarites = creneaux._similarites(projet, [concurrent])
        def penalite(heure, minute=0, jour=0):
            debut = self.moment(0, jour, heure, minute)
            return sum(c[0] for c in creneaux._conflits(debut, debut + timedelta(hours=2), [concurrent], similarites))
        self.assertGreater(penalite(10), penalite(11))
        self.assertGreater(penalite(11), penalite(16))
        self.assertGreater(penalite(16), 0)
        self.assertEqual(penalite(10, jour=1), 0)

    def test_public_similaire_dans_une_autre_categorie(self):
        cyber = creer_evenement(titre="Conférence", description="Autre", categorie=C.CONFERENCE,
                                public_cible="Étudiants développeurs", date_evenement=self.moment(0, 0, 10), lieu="Amphi")
        sport = creer_evenement(titre="Match", description="Football", categorie=C.SOCIAL,
                                date_evenement=self.moment(0, 0, 10), lieu="Stade")
        similarites = creneaux._similarites(self.projet(public_cible="étudiants, développeurs"), [cyber, sport])
        self.assertEqual(similarites, {cyber.pk: 1.0})

    def test_evenement_simultane_ailleurs_non_interdit(self):
        for jour in range(6):
            creer_evenement(date_evenement=self.moment(0, jour, 8), date_fin=self.moment(0, jour, 22), lieu="Amphi")
        choix = self.suggerer()
        self.assertEqual(len(choix), 3)
        self.assertIn("En même temps que « Atelier Django »", choix[0]["raisons"][1])


class ApiTests(BaseCreneaux):
    url = property(lambda self: reverse("evenements:suggerer_creneaux"))

    def donnees(self, **kwargs):
        return {
            "titre": "Atelier Python", "description": "Programmer", "categorie": C.ATELIER, "mode": M.PRESENTIEL,
            "lieu": "Salle A1", "duree": 90, "du": self.lundi.isoformat(),
            "au": (self.lundi + timedelta(days=10)).isoformat(), **kwargs,
        }

    def test_permissions(self):
        self.assertEqual(self.client.post(self.url, self.donnees()).status_code, 302)
        self.connecter(self.alice)
        self.assertEqual(self.client.post(self.url, self.donnees()).status_code, 403)
        self.connecter(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_reponse(self):
        self.connecter(self.admin)
        rep = self.client.post(self.url, self.donnees()).json()
        self.assertTrue(rep["ok"])
        self.assertEqual(len(rep["creneaux"]), 3)
        premier = rep["creneaux"][0]
        debut, fin = (datetime.strptime(premier[c], FORMAT) for c in ("debut", "fin"))
        self.assertEqual(fin - debut, timedelta(minutes=90))
        self.assertEqual(premier["duree"], "1 h 30")
        self.assertIsNone(premier["presence"])
        self.assertFalse(Evenement.objects.exists())

    def test_champs_manquants(self):
        self.connecter(self.admin)
        rep = self.client.post(self.url, self.donnees(titre="", description="", lieu="", categorie=C.AUTRE))
        self.assertEqual(rep.status_code, 400)
        self.assertEqual({c["champ"] for c in rep.json()["champs"]}, {"titre", "description", "lieu", "categorie_autre"})
        rep = self.client.post(self.url, self.donnees(lieu="", mode=M.EN_LIGNE))
        self.assertTrue(rep.json()["ok"])

    def test_parametres_invalides(self):
        self.connecter(self.admin)
        for cle, valeur in (("duree", 7), ("du", "x"), ("au", "2020-01-01"), ("au", "2199-01-01"), ("mode", M.HYBRIDE)):
            self.assertEqual(self.client.post(self.url, self.donnees(**{cle: valeur})).status_code, 400, cle)

    def test_periode_sans_creneau(self):
        creer_evenement(date_evenement=self.moment(0, 0, 0), date_fin=self.moment(3, 0, 0), lieu="Salle A1")
        self.connecter(self.admin)
        rep = self.client.post(self.url, self.donnees()).json()
        self.assertEqual(rep["creneaux"], [])
        self.assertEqual(rep["message"], "Aucun créneau libre sur cette période pour « Salle A1 ».")

    def test_panne(self):
        self.connecter(self.admin)
        with mock.patch.object(creneaux, "suggerer", side_effect=RuntimeError("panne")), \
                self.assertLogs("evenements.views", "ERROR"):
            self.assertEqual(self.client.post(self.url, self.donnees()).status_code, 503)

    def test_bouton_dans_le_formulaire(self):
        self.connecter(self.admin)
        self.assertContains(self.client.get(reverse("evenements:creer")), "Suggérer les meilleurs créneaux avec l'IA")
        publie, brouillon = creer_evenement(), creer_evenement(statut=Evenement.Statut.BROUILLON)
        self.assertNotContains(self.client.get(reverse("evenements:modifier", args=[publie.pk])), "ev-creneaux-lancer\"")
        self.assertContains(self.client.get(reverse("evenements:modifier", args=[brouillon.pk])), "ev-creneaux-lancer\"")


class VerificationALaCreationTests(BaseCreneaux):
    def formulaire(self, debut, **kwargs):
        local = timezone.localtime(debut)
        return {
            "titre": "Atelier Python", "categorie": C.ATELIER, "description": "Programmer", "mode": M.PRESENTIEL,
            "date_evenement": local.strftime(FORMAT), "date_fin": (local + timedelta(hours=2)).strftime(FORMAT),
            "lieu": "Salle A1", "capacite": "20", "action": "publier", **kwargs,
        }

    def test_creneau_pris_entre_temps(self):
        debut = self.suggerer()[0]["debut"]
        creer_evenement(titre="Arrivé avant", date_evenement=debut + timedelta(hours=1), lieu="SALLE A1")
        self.connecter(self.admin)
        rep = self.client.post(reverse("evenements:creer"), self.formulaire(debut))
        self.assertEqual(rep.status_code, 200)
        self.assertIn("est déjà occupé par « Arrivé avant »", rep.context["form"].errors["lieu"][0])
        self.assertEqual(Evenement.objects.count(), 1)

    def test_creneau_libre_ou_consecutif_accepte(self):
        debut = self.moment(0, 0, 10)
        creer_evenement(date_evenement=debut + timedelta(hours=2), lieu="Salle A1")
        self.connecter(self.admin)
        self.assertEqual(self.client.post(reverse("evenements:creer"), self.formulaire(debut)).status_code, 302)

    def test_brouillon_puis_publication(self):
        debut = self.moment(0, 0, 10)
        self.connecter(self.admin)
        self.client.post(reverse("evenements:creer"), self.formulaire(debut, action="brouillon"))
        brouillon = Evenement.objects.get()
        creer_evenement(date_evenement=debut, lieu="Salle A1")
        rep = self.client.post(reverse("evenements:publier", args=[brouillon.pk]))
        self.assertIn("est déjà occupé", str(list(get_messages(rep.wsgi_request))[-1]))
        brouillon.refresh_from_db()
        self.assertTrue(brouillon.est_brouillon)

    def test_retablissement_refuse(self):
        debut = self.moment(0, 0, 10)
        annule = creer_evenement(date_evenement=debut, lieu="Salle A1", statut=Evenement.Statut.ANNULE)
        creer_evenement(date_evenement=debut, lieu="Salle A1")
        self.connecter(self.admin)
        self.client.post(reverse("evenements:retablir", args=[annule.pk]))
        annule.refresh_from_db()
        self.assertTrue(annule.est_annule)

    def test_conflit_ancien_ne_bloque_pas_une_correction(self):
        debut = self.moment(0, 0, 10)
        a, b = (creer_evenement(titre=t, date_evenement=debut, lieu="Salle A1") for t in ("Premier", "Second"))
        a.description = "Texte corrigé"
        a.full_clean()
        a.date_fin += timedelta(minutes=30)
        with self.assertRaises(ValidationError) as erreur:
            a.full_clean()
        self.assertIn("lieu", erreur.exception.message_dict)

    def test_en_ligne_sans_conflit(self):
        debut = self.moment(0, 0, 10)
        creer_evenement(date_evenement=debut, lieu="En ligne", mode=M.EN_LIGNE)
        self.assertIsNone(self.projet(mode=M.EN_LIGNE, lieu="En ligne", date_evenement=debut).conflit_de_lieu())

    def test_actions_de_l_admin_django(self):
        racine = User.objects.create_superuser(email="root@dochub.test", password=None, first_name="R", last_name="T")
        self.connecter(racine)
        debut = self.moment(0, 0, 10)
        publie = creer_evenement(date_evenement=debut, lieu="Salle A1")
        brouillon = creer_evenement(date_evenement=debut, lieu="Salle A1", statut=Evenement.Statut.BROUILLON)
        suivant = creer_evenement(date_evenement=debut + timedelta(days=7), lieu="Salle A1")
        url = reverse("admin:evenements_evenement_changelist")
        self.client.post(url, {"action": "publier_evenements", "_selected_action": [brouillon.pk]})
        self.client.post(url, {"action": "reporter_d_une_semaine", "_selected_action": [publie.pk]})
        brouillon.refresh_from_db()
        publie.refresh_from_db()
        self.assertTrue(brouillon.est_brouillon)
        self.assertEqual(publie.date_evenement, debut)
        self.client.post(url, {"action": "reporter_d_une_semaine", "_selected_action": [publie.pk, suivant.pk]})
        publie.refresh_from_db()
        self.assertEqual(publie.date_evenement, debut + timedelta(days=7))
