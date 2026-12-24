from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from users.models import User
from users.testing import make_password

from . import geocodage
from .models import Evenement


def creer_evenement(**kwargs):
    debut = timezone.now() + timedelta(days=4)
    valeurs = {
        "titre": "Atelier",
        "description": "",
        "date_evenement": debut,
        "date_fin": debut + timedelta(hours=2),
        "lieu": "ESPRIT, Ariana",
        "capacite": 20,
        "categorie": Evenement.Categorie.ATELIER,
        "statut": Evenement.Statut.PUBLIE,
    }
    valeurs.update(kwargs)
    return Evenement.objects.create(**valeurs)


class BaseCarteTests(TestCase):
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


class VueCarteTests(BaseCarteTests):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)
        self.place = creer_evenement(titre="Atelier placé", latitude=Decimal("36.899282"), longitude=Decimal("10.189823"))
        self.sans_position = creer_evenement(titre="Atelier sans position")
        self.en_ligne = creer_evenement(titre="Webinaire", mode=Evenement.Mode.EN_LIGNE, lieu="",
                                        lien_visio="https://meet.example.org/x",
                                        latitude=Decimal("1"), longitude=Decimal("1"))
        self.annule = creer_evenement(titre="Atelier annulé", statut=Evenement.Statut.ANNULE,
                                      latitude=Decimal("36.8"), longitude=Decimal("10.1"))

    def test_points_de_la_carte(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=carte")
        self.assertEqual(rep.status_code, 200)
        titres = [p["titre"] for p in rep.context["points_carte"]]
        self.assertEqual(titres, ["Atelier placé"])
        point = rep.context["points_carte"][0]
        self.assertEqual((point["lat"], point["lng"]), (36.899282, 10.189823))
        self.assertEqual(point["url"], reverse("evenements:detail", args=[self.place.pk]))
        self.assertContains(rep, 'id="ev-carte-evenements"')
        self.assertContains(rep, "vendor/leaflet/leaflet.markercluster.js")
        self.assertContains(rep, "unpkg.com/leaflet@1.9.4/dist/leaflet.js")
        self.assertContains(rep, "unpkg.com/leaflet.markercluster@1.5.3")
        self.assertContains(rep, 'referrerPolicy: "strict-origin-when-cross-origin"')
        self.assertContains(rep, "window.evFondCarte(carte)")

    def test_carte_sans_aucune_position(self):
        Evenement.objects.update(latitude=None, longitude=None)
        rep = self.client.get(reverse("evenements:liste") + "?vue=carte")
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.context["points_carte"], [])
        self.assertContains(rep, 'id="ev-carte-evenements"')
        self.assertContains(rep, "Aucun événement en présentiel à afficher.")

    def test_filtres_appliques(self):
        creer_evenement(titre="Conférence placée", categorie=Evenement.Categorie.CONFERENCE,
                        latitude=Decimal("36.85"), longitude=Decimal("10.2"))
        rep = self.client.get(reverse("evenements:liste") + "?vue=carte&categorie=CONFERENCE")
        self.assertEqual([p["titre"] for p in rep.context["points_carte"]], ["Conférence placée"])

    def test_onglet_carte(self):
        rep = self.client.get(reverse("evenements:liste"))
        self.assertContains(rep, "?vue=carte&amp;mois=")
        self.assertNotContains(rep, "vendor/leaflet/leaflet.js")

    def test_brouillon_invisible(self):
        creer_evenement(titre="Brouillon placé", statut=Evenement.Statut.BROUILLON,
                        latitude=Decimal("36.8"), longitude=Decimal("10.1"))
        rep = self.client.get(reverse("evenements:liste") + "?vue=carte")
        self.assertNotIn("Brouillon placé", [p["titre"] for p in rep.context["points_carte"]])


@override_settings(EVENEMENTS_GEOCODAGE_ACTIF=True, EVENEMENTS_GEOCODAGE_PAYS="tn")
class GeocodageTests(BaseCarteTests):
    def test_geocodage_et_cache(self):
        with mock.patch.object(geocodage, "_interroger", return_value=[{"lat": "36.8992817", "lon": "10.1898232"}]) as appel:
            self.assertEqual(geocodage.geocoder("ESPRIT, Ariana"), (36.899282, 10.189823))
            self.assertEqual(geocodage.geocoder("  esprit,   ariana "), (36.899282, 10.189823))
        self.assertEqual(appel.call_count, 1)

    def test_adresse_introuvable_mise_en_cache(self):
        with mock.patch.object(geocodage, "_interroger", return_value=[]) as appel:
            self.assertIsNone(geocodage.geocoder("Salle B12"))
            self.assertIsNone(geocodage.geocoder("Salle B12"))
        self.assertEqual(appel.call_count, 1)

    def test_erreur_reseau_non_mise_en_cache(self):
        with mock.patch.object(geocodage, "_interroger", side_effect=OSError("hors ligne")) as appel, \
                self.assertLogs("evenements.geocodage", level="WARNING"):
            self.assertIsNone(geocodage.geocoder("ESPRIT"))
            self.assertIsNone(geocodage.geocoder("ESPRIT"))
        self.assertEqual(appel.call_count, 2)

    def test_creation_geocode_le_lieu(self):
        self.client.force_login(self.admin)
        debut = timezone.localtime(timezone.now() + timedelta(days=3)).replace(second=0, microsecond=0)
        donnees = {
            "titre": "Atelier géocodé", "categorie": Evenement.Categorie.ATELIER, "description": "x",
            "date_evenement": debut.strftime("%Y-%m-%dT%H:%M"),
            "date_fin": (debut + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "mode": Evenement.Mode.PRESENTIEL, "lieu": "ESPRIT, Ariana", "capacite": "10", "action": "publier",
        }
        with mock.patch.object(geocodage, "_interroger", return_value=[{"lat": "36.9", "lon": "10.19"}]):
            self.client.post(reverse("evenements:creer"), donnees)
        evt = Evenement.objects.get(titre="Atelier géocodé")
        self.assertEqual((evt.latitude, evt.longitude), (Decimal("36.900000"), Decimal("10.190000")))

    def test_position_choisie_non_ecrasee(self):
        evt = creer_evenement(latitude=Decimal("36.1"), longitude=Decimal("10.1"))
        with mock.patch.object(geocodage, "_interroger") as appel:
            self.assertFalse(geocodage.completer_position(evt))
        appel.assert_not_called()

    def test_evenement_en_ligne_non_geocode(self):
        evt = creer_evenement(mode=Evenement.Mode.EN_LIGNE, lieu="En ligne", lien_visio="https://meet.example.org/x")
        with mock.patch.object(geocodage, "_interroger") as appel:
            self.assertFalse(geocodage.completer_position(evt))
        appel.assert_not_called()

    def test_commande_geocoder(self):
        creer_evenement(titre="A placer")
        sortie = StringIO()
        with mock.patch.object(geocodage, "_interroger", return_value=[{"lat": "36.8", "lon": "10.1"}]), \
                mock.patch("evenements.management.commands.geocoder_evenements.time.sleep"):
            call_command("geocoder_evenements", stdout=sortie)
        self.assertIn("1 événement(s) placé(s)", sortie.getvalue())
        self.assertIsNotNone(Evenement.objects.get(titre="A placer").latitude)

    @override_settings(EVENEMENTS_GEOCODAGE_ACTIF=False)
    def test_geocodage_desactive(self):
        with mock.patch.object(geocodage, "_interroger") as appel:
            self.assertIsNone(geocodage.geocoder("ESPRIT"))
        appel.assert_not_called()


class FicheCarteOsmTests(BaseCarteTests):
    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_carte_openstreetmap_sans_cle(self):
        self.client.force_login(self.alice)
        evt = creer_evenement(latitude=Decimal("36.899282"), longitude=Decimal("10.189823"))
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, 'id="ev-carte-fiche"')
        self.assertContains(rep, 'data-lat="36.899282"')
        self.assertNotContains(rep, "maps/embed")
        self.assertContains(rep, "unpkg.com/leaflet@1.9.4/dist/leaflet.js")


class Vue360Tests(BaseCarteTests):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)
        self.evt = creer_evenement(latitude=Decimal("36.899282"), longitude=Decimal("10.189823"))

    def detail(self, evt=None):
        return self.client.get(reverse("evenements:detail", args=[(evt or self.evt).pk]))

    @override_settings(GOOGLE_MAPS_API_KEY="")
    def test_sans_cle_ouvre_street_view_google(self):
        rep = self.detail()
        self.assertContains(rep, "Vue 360°")
        self.assertContains(rep, "map_action=pano&amp;viewpoint=36.899282,10.189823")
        self.assertNotContains(rep, 'id="ev-360-dialog"')

    @override_settings(GOOGLE_MAPS_API_KEY="cle-test")
    def test_avec_cle_vue_integree(self):
        rep = self.detail()
        self.assertContains(rep, 'id="ev-ouvrir-360"')
        self.assertContains(rep, 'id="ev-360-dialog"')
        self.assertContains(rep, "maps/embed/v1/streetview?key=cle-test&amp;location=36.899282,10.189823")
        self.assertNotContains(rep, "map_action=pano")

    @override_settings(GOOGLE_MAPS_API_KEY="cle-test")
    def test_sans_position_pas_de_vue_360(self):
        evt = creer_evenement(titre="Sans position")
        rep = self.detail(evt)
        self.assertContains(rep, "Lieu de l'événement")
        self.assertNotContains(rep, "Vue 360°")

    def test_en_ligne_pas_de_vue_360(self):
        evt = creer_evenement(mode=Evenement.Mode.EN_LIGNE, lieu="", lien_visio="https://meet.example.org/x")
        rep = self.detail(evt)
        self.assertNotContains(rep, "Vue 360°")
