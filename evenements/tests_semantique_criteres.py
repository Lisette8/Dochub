from datetime import timedelta

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from . import semantique
from .models import Evenement

C = Evenement.Categorie

EVENEMENTS = [
    ("Initiation à Scikit-learn", C.ATELIER, "Premiers modèles de classification et de régression en Python : préparation des données, entraînement, validation croisée.", "Lab 3"),
    ("Atelier Docker : premiers conteneurs", C.ATELIER, "Créer une image, lancer des conteneurs, docker compose et volumes.", "Salle B12"),
    ("Tournoi de football inter-services", C.SOCIAL, "Matchs à cinq sur le terrain du campus, équipes mixtes, remise de coupe.", "Terrain synthétique"),
    ("Formation premiers secours", C.FORMATION, "Gestes qui sauvent : massage cardiaque, défibrillateur, position latérale de sécurité.", "Salle polyvalente"),
    ("Conférence cybersécurité : protéger ses données", C.CONFERENCE, "Mots de passe, double authentification, hameçonnage et sauvegardes.", "Amphi A"),
    ("Afterwork de fin d'année", C.SOCIAL, "Musique, jeux et buffet pour célébrer l'année avec toute l'équipe.", "Terrasse, bâtiment C"),
    ("Réunion budgétaire du trimestre", C.REUNION, "Revue des dépenses, prévisions financières et arbitrages des investissements.", "Salle du conseil"),
    ("Atelier prise de parole en public", C.ATELIER, "Gérer son stress, structurer une présentation orale et captiver son auditoire.", "Salle B4"),
    ("Hackathon applications mobiles", C.HACKATHON, "24 heures pour développer une application Android ou iOS en équipe.", "Lab 3 + en ligne"),
    ("Séance de yoga et relaxation", C.SOCIAL, "Étirements, respiration et méditation pour réduire les tensions.", "Salle de sport"),
    ("Formation Excel avancé", C.FORMATION, "Tableaux croisés dynamiques, RECHERCHEX et graphiques.", "Salle informatique"),
    ("Conférence sur le recrutement des talents", C.CONFERENCE, "Marque employeur, entretiens d'embauche et intégration des nouveaux collaborateurs.", "Amphi B"),
    ("Collecte de sang solidaire", C.AUTRE, "Don du sang avec le centre national de transfusion.", "Hall d'accueil"),
    ("Atelier rédaction de CV", C.ATELIER, "Mettre en valeur son parcours et ses compétences pour candidater.", "Salle B7"),
    ("Visite du musée du Bardo", C.AUTRE, "Découverte des mosaïques romaines avec un guide.", "Musée national du Bardo"),
]

REQUETES = [
    ("atelier pour débuter en machine learning", "Initiation à Scikit-learn"),
    ("apprendre à déployer des applications avec kubernetes", "Atelier Docker : premiers conteneurs"),
    ("match de foot entre collègues", "Tournoi de football inter-services"),
    ("que faire en cas d'arrêt cardiaque", "Formation premiers secours"),
    ("se protéger contre le piratage informatique", "Conférence cybersécurité : protéger ses données"),
    ("fête avec les collègues", "Afterwork de fin d'année"),
    ("point sur les finances", "Réunion budgétaire du trimestre"),
    ("vaincre le trac avant un exposé", "Atelier prise de parole en public"),
    ("méditation pour évacuer le stress", "Séance de yoga et relaxation"),
    ("préparer mon curriculum vitae", "Atelier rédaction de CV"),
]


def modele_disponible():
    with override_settings(EVENEMENTS_IA_ACTIVE=True):
        try:
            return semantique.encoder(["test"]) is not None
        except Exception:
            return False


@override_settings(EVENEMENTS_IA_ACTIVE=True)
class CriteresAcceptationIA01Tests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not modele_disponible():
            cls.skipTest(cls, "modèle d'embeddings absent")

    @classmethod
    def setUpTestData(cls):
        debut = timezone.now() + timedelta(days=3)
        for i, (titre, categorie, description, lieu) in enumerate(EVENEMENTS):
            Evenement.objects.create(
                titre=titre, categorie=categorie, description=description, lieu=lieu,
                date_evenement=debut + timedelta(days=i), date_fin=debut + timedelta(days=i, hours=2),
                capacite=30, statut=Evenement.Statut.PUBLIE,
            )

    def classement(self, requete):
        evenements = list(Evenement.objects.all())
        scores = semantique.scores(requete, evenements)
        self.assertIsNotNone(scores)
        titres = {e.pk: e.titre for e in evenements}
        return [titres[pk] for pk, _ in sorted(scores.items(), key=lambda x: -x[1])]

    def test_huit_requetes_sur_dix_dans_le_top_3(self):
        reussites = []
        for requete, attendu in REQUETES:
            if attendu in self.classement(requete)[:3]:
                reussites.append(requete)
        self.assertGreaterEqual(len(reussites), 8, f"{len(reussites)}/10 : {reussites}")

    def test_exemple_du_cahier_des_charges(self):
        self.assertEqual(self.classement("atelier pour débuter en machine learning")[0], "Initiation à Scikit-learn")

    def test_requete_hors_sujet_sans_resultat(self):
        self.assertEqual(self.classement("recette de couscous au poisson"), [])
