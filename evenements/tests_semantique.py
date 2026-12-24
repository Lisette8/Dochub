from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

import numpy as np
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from users.models import User
from users.testing import make_password

from . import semantique
from .models import Evenement, EvenementEmbedding

CONCEPTS = [
    ("docker", "conteneur", "conteneurs", "kubernetes"),
    ("machine", "learning", "scikit", "apprentissage", "ia"),
    ("football", "match", "tournoi", "sport"),
    ("musique", "concert", "chorale"),
]


class ModeleFactice:
    def __init__(self):
        self.appels = 0

    def embed(self, textes, batch_size=32):
        for texte in textes:
            self.appels += 1
            mots = semantique._normaliser(texte).replace(",", " ").replace("·", " ").split()
            vecteur = np.full(len(CONCEPTS) + 1, 0.05, dtype=np.float32)
            for i, concept in enumerate(CONCEPTS):
                vecteur[i] += sum(m in concept for m in mots)
            yield vecteur


def creer_evenement(**kwargs):
    debut = timezone.now() + timedelta(days=5)
    valeurs = {
        "titre": "Atelier",
        "description": "",
        "date_evenement": debut,
        "date_fin": debut + timedelta(hours=2),
        "lieu": "Salle B12",
        "capacite": 20,
        "categorie": Evenement.Categorie.ATELIER,
        "statut": Evenement.Statut.PUBLIE,
    }
    valeurs.update(kwargs)
    return Evenement.objects.create(**valeurs)


class BaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        mdp = make_password()
        cls.admin = User.objects.create_user(
            email="admin@dochub.test", password=mdp, first_name="Ada", last_name="Admin", role=User.Role.ADMIN,
        )
        cls.alice = User.objects.create_user(
            email="alice@dochub.test", password=mdp, first_name="Alice", last_name="Martin",
        )

    def setUp(self):
        cache.clear()


@override_settings(EVENEMENTS_IA_ACTIVE=True, EVENEMENTS_IA_SEUIL=0.30)
class RechercheSemantiqueTests(BaseTests):
    def setUp(self):
        super().setUp()
        self.modele = ModeleFactice()
        semantique._vecteur_requete.cache_clear()
        patch = mock.patch.object(semantique, "_charger", return_value=self.modele)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(semantique._vecteur_requete.cache_clear)
        self.docker = creer_evenement(titre="Atelier Docker", description="Images et conteneurs pas à pas")
        self.ml = creer_evenement(titre="Initiation à Scikit-learn", description="Machine learning pour débuter")
        self.foot = creer_evenement(titre="Tournoi de football", categorie=Evenement.Categorie.SOCIAL)
        self.client.force_login(self.alice)

    def titres(self, reponse):
        return [e.titre for e in reponse.context["evenements"]]

    def test_trouve_sans_mot_commun(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=apprendre+les+conteneurs")
        self.assertEqual(self.titres(rep), ["Atelier Docker"])

    def test_classement_par_pertinence(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=machine+learning+docker")
        self.assertEqual(rep.context["r"].tri, "pertinence")
        self.assertTrue(rep.context["par_pertinence"])
        self.assertEqual(self.titres(rep)[0], "Initiation à Scikit-learn")
        self.assertNotIn("Tournoi de football", self.titres(rep))

    def test_option_pertinence_seulement_avec_recherche(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste")
        self.assertNotIn("pertinence", [code for code, _ in rep.context["tris"]])
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=sport")
        self.assertIn("pertinence", [code for code, _ in rep.context["tris"]])

    def test_tri_explicite_respecte(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=docker&tri=date")
        self.assertEqual(rep.context["r"].tri, "date")
        self.assertFalse(rep.context["par_pertinence"])

    def test_suggestions_semantiques(self):
        rep = self.client.get(reverse("evenements:suggestions") + "?q=apprentissage+automatique")
        self.assertEqual(rep.json()["resultats"][0]["titre"], "Initiation à Scikit-learn")

    def test_calendrier_filtre_aussi(self):
        mois = timezone.localtime(self.docker.date_evenement).strftime("%Y-%m")
        rep = self.client.get(reverse("evenements:liste") + f"?mois={mois}&q=kubernetes")
        self.assertContains(rep, "Atelier Docker")
        self.assertNotContains(rep, "Tournoi de football")

    def test_brouillon_invisible_pour_utilisateur(self):
        creer_evenement(titre="Docker avancé", statut=Evenement.Statut.BROUILLON)
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=conteneurs")
        self.assertNotIn("Docker avancé", self.titres(rep))

    def test_embeddings_stockes_et_reutilises(self):
        self.client.get(reverse("evenements:liste") + "?vue=liste&q=docker")
        self.assertEqual(EvenementEmbedding.objects.count(), 3)
        appels = self.modele.appels
        self.client.get(reverse("evenements:liste") + "?vue=liste&q=football")
        self.assertEqual(self.modele.appels, appels + 1)

    def test_embedding_recalcule_si_texte_modifie(self):
        semantique.indexer([self.foot])
        ancienne = EvenementEmbedding.objects.get(evenement=self.foot).empreinte
        self.foot.titre = "Concert de la chorale"
        self.foot.save()
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=musique")
        self.assertEqual(self.titres(rep), ["Concert de la chorale"])
        self.assertNotEqual(EvenementEmbedding.objects.get(evenement=self.foot).empreinte, ancienne)

    def test_mot_exact_toujours_trouve(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=B12")
        self.assertEqual(len(self.titres(rep)), 3)

    def test_commande_indexer(self):
        sortie = StringIO()
        call_command("indexer_evenements", stdout=sortie)
        self.assertIn("3 événement(s) indexé(s)", sortie.getvalue())
        self.assertEqual(EvenementEmbedding.objects.count(), 3)

    def test_indexation_a_la_creation_et_modification(self):
        evenement = creer_evenement(titre="Initiation à Scikit-learn")

        class ThreadImmediat:
            def __init__(self, target, args, daemon):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with mock.patch.object(semantique.threading, "Thread", ThreadImmediat), \
                mock.patch.object(semantique.connection, "close"):
            with self.captureOnCommitCallbacks(execute=True):
                semantique.indexer_en_arriere_plan(evenement.pk)
        stocke = EvenementEmbedding.objects.get(evenement=evenement)
        self.assertEqual(stocke.empreinte, semantique.empreinte(evenement))

    def test_mots_vides_ignores(self):
        evenement = creer_evenement(titre="Atelier Docker", description="conteneurs")
        self.assertEqual(semantique.score_mots("recette de couscous au poisson", evenement), 0)
        self.assertEqual(semantique.score_mots("des conteneurs", evenement), 1)


@override_settings(EVENEMENTS_IA_ACTIVE=True)
class ModeDegradeTests(BaseTests):
    def setUp(self):
        super().setUp()
        semantique._vecteur_requete.cache_clear()
        creer_evenement(titre="Atelier Docker", description="conteneurs")
        creer_evenement(titre="Tournoi de football")
        self.client.force_login(self.alice)

    def test_modele_indisponible_recherche_classique(self):
        with mock.patch.object(semantique, "_charger", return_value=None):
            rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=docker")
        self.assertEqual([e.titre for e in rep.context["evenements"]], ["Atelier Docker"])
        self.assertEqual(rep.context["r"].semantique, False)
        self.assertFalse(rep.context["par_pertinence"])

    def test_erreur_du_modele_recherche_classique(self):
        modele = mock.Mock()
        modele.embed.side_effect = RuntimeError("panne")
        with mock.patch.object(semantique, "_charger", return_value=modele), \
                self.assertLogs("evenements.semantique", level="ERROR"):
            rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=football")
        self.assertEqual([e.titre for e in rep.context["evenements"]], ["Tournoi de football"])

    @override_settings(EVENEMENTS_IA_ACTIVE=False)
    def test_ia_desactivee(self):
        with mock.patch.object(semantique, "_charger") as charger:
            rep = self.client.get(reverse("evenements:liste") + "?vue=liste&q=docker")
        charger.assert_not_called()
        self.assertEqual([e.titre for e in rep.context["evenements"]], ["Atelier Docker"])

    @override_settings(EVENEMENTS_IA_ACTIVE=False)
    def test_commande_indexer_desactivee(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("indexer_evenements", stdout=StringIO())


class FormulaireLieuTests(BaseTests):
    def donnees(self, **kwargs):
        debut = timezone.localtime(timezone.now() + timedelta(days=3)).replace(second=0, microsecond=0)
        donnees = {
            "titre": "Atelier carte",
            "categorie": Evenement.Categorie.ATELIER,
            "description": "Découverte",
            "date_evenement": debut.strftime("%Y-%m-%dT%H:%M"),
            "date_fin": (debut + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
            "mode": Evenement.Mode.PRESENTIEL,
            "lieu": "ESPRIT, Ariana",
            "latitude": "36.8992817",
            "longitude": "10.1898232",
            "capacite": "30",
            "action": "publier",
        }
        donnees.update(kwargs)
        return donnees

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def test_position_enregistree(self):
        self.client.post(reverse("evenements:creer"), self.donnees())
        evt = Evenement.objects.get(titre="Atelier carte")
        self.assertEqual(evt.latitude, Decimal("36.899282"))
        self.assertEqual(evt.longitude, Decimal("10.189823"))

    def test_evenement_en_ligne_sans_position(self):
        self.client.post(reverse("evenements:creer"), self.donnees(
            mode=Evenement.Mode.EN_LIGNE, lien_visio="https://meet.example.org/x", lieu="",
        ))
        evt = Evenement.objects.get(titre="Atelier carte")
        self.assertIsNone(evt.latitude)
        self.assertIsNone(evt.longitude)

    def test_position_incomplete_ignoree(self):
        self.client.post(reverse("evenements:creer"), self.donnees(longitude=""))
        evt = Evenement.objects.get(titre="Atelier carte")
        self.assertIsNone(evt.latitude)

    def test_lieu_modifie_a_la_main_efface_la_position(self):
        evt = creer_evenement(titre="Atelier carte", lieu="ESPRIT, Ariana",
                              latitude=Decimal("36.899282"), longitude=Decimal("10.189823"))
        donnees = self.donnees(lieu="Salle B12", latitude="36.899282", longitude="10.189823", action="enregistrer")
        self.client.post(reverse("evenements:modifier", args=[evt.pk]), donnees)
        evt.refresh_from_db()
        self.assertEqual(evt.lieu, "Salle B12")
        self.assertIsNone(evt.latitude)

    @override_settings(GOOGLE_MAPS_API_KEY="cle-test", GOOGLE_MAPS_MAP_ID="carte-test")
    def test_bouton_carte_avec_cle(self):
        rep = self.client.get(reverse("evenements:creer"))
        self.assertContains(rep, 'id="ev-ouvrir-carte"')
        self.assertContains(rep, 'id="ev-carte-dialog"')
        self.assertContains(rep, '"cle-test"')
        self.assertContains(rep, 'id="ev-carte-recherche"')
        self.assertNotContains(rep, "vendor/leaflet/leaflet.js")

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_carte_openstreetmap_sans_cle(self):
        rep = self.client.get(reverse("evenements:creer"))
        self.assertContains(rep, 'id="ev-ouvrir-carte"')
        self.assertContains(rep, 'id="ev-carte-form"')
        self.assertContains(rep, "vendor/leaflet/leaflet.js")
        self.assertNotContains(rep, 'id="ev-carte-recherche"')


class FicheCarteTests(BaseTests):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)

    @override_settings(GOOGLE_MAPS_API_KEY="cle-test")
    def test_carte_avec_position(self):
        evt = creer_evenement(lieu="ESPRIT, Ariana", latitude=Decimal("36.899282"), longitude=Decimal("10.189823"))
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "https://www.google.com/maps/embed/v1/place?key=cle-test&amp;q=36.899282%2C10.189823")
        self.assertContains(rep, "destination=36.899282%2C10.189823")

    @override_settings(GOOGLE_MAPS_API_KEY="cle-test")
    def test_carte_avec_adresse_seule(self):
        evt = creer_evenement(lieu="Amphi A, Ariana")
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "q=Amphi%20A%2C%20Ariana")

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_sans_cle_liens_seulement(self):
        evt = creer_evenement(lieu="Amphi A")
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "Lieu de l'événement")
        self.assertContains(rep, "https://www.google.com/maps/search/?api=1&amp;query=Amphi%20A")
        self.assertNotContains(rep, "maps/embed")

    @override_settings(GOOGLE_MAPS_API_KEY="cle-test")
    def test_evenement_en_ligne_sans_carte(self):
        evt = creer_evenement(mode=Evenement.Mode.EN_LIGNE, lieu="", lien_visio="https://meet.example.org/x")
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertNotContains(rep, "Lieu de l'événement")
