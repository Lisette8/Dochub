import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from users.models import User
from users.testing import make_password

from . import visio
from .models import Evenement
from .tests_carte import creer_evenement

FORMAT = "%Y-%m-%dT%H:%M"

ZOOM_OK = {"ZOOM_ACCOUNT_ID": "acc", "ZOOM_CLIENT_ID": "cid", "ZOOM_CLIENT_SECRET": "sec"}
TEAMS_OK = {
    "TEAMS_TENANT_ID": "tenant", "TEAMS_CLIENT_ID": "cid", "TEAMS_CLIENT_SECRET": "sec",
    "TEAMS_ORGANISATEUR": "orga@insight.tn",
}
AUCUNE = {
    "ZOOM_ACCOUNT_ID": "", "ZOOM_CLIENT_ID": "", "ZOOM_CLIENT_SECRET": "", "TEAMS_TENANT_ID": "",
    "TEAMS_CLIENT_ID": "", "TEAMS_CLIENT_SECRET": "", "TEAMS_ORGANISATEUR": "",
    "GOOGLE_MEET_COMPTE_SERVICE": "", "GOOGLE_MEET_ORGANISATEUR": "",
}


class DetectionTests(SimpleTestCase):
    def test_detection_par_domaine(self):
        self.assertEqual(visio.detecter_plateforme("https://meet.google.com/abc-defg-hij"), visio.GOOGLE_MEET)
        self.assertEqual(visio.detecter_plateforme("https://us06web.zoom.us/j/123?pwd=x"), visio.ZOOM)
        self.assertEqual(visio.detecter_plateforme("https://teams.microsoft.com/l/meetup-join/1"), visio.TEAMS)
        self.assertEqual(visio.detecter_plateforme("https://teams.live.com/meet/9"), visio.TEAMS)
        self.assertEqual(visio.detecter_plateforme("https://meet.example.com/abc"), "")
        self.assertEqual(visio.detecter_plateforme("https://faux-zoom.us.example.com/j/1"), "")
        self.assertEqual(visio.detecter_plateforme(""), "")

    def test_correspondance(self):
        self.assertTrue(visio.lien_correspond(visio.ZOOM, "https://zoom.us/j/1"))
        self.assertFalse(visio.lien_correspond(visio.ZOOM, "https://meet.google.com/abc"))
        self.assertTrue(visio.lien_correspond(visio.AUTRE, "https://meet.example.com/abc"))
        self.assertTrue(visio.lien_correspond("", "https://meet.example.com/abc"))

    def test_liens_de_creation_manuelle(self):
        self.assertEqual(visio.lien_creation_manuelle(visio.GOOGLE_MEET), "https://meet.google.com/new")
        self.assertEqual(visio.lien_creation_manuelle(visio.ZOOM), "https://zoom.us/meeting/schedule")
        debut = timezone.now().replace(year=2027, month=1, day=10, hour=9, minute=0, second=0, microsecond=0)
        lien = visio.lien_creation_manuelle(visio.TEAMS, "Atelier IA", debut, debut + timedelta(hours=2))
        self.assertTrue(lien.startswith("https://teams.microsoft.com/l/meeting/new?subject=Atelier%20IA"))
        self.assertIn("startTime=", lien)
        self.assertIn("endTime=", lien)

    @override_settings(**AUCUNE)
    def test_aucune_plateforme_configuree(self):
        self.assertEqual(visio.plateformes_configurees(), [])
        with self.assertRaises(visio.ErreurVisio):
            visio.creer_reunion(visio.ZOOM, "Atelier")


class CreationApiTests(SimpleTestCase):
    @override_settings(**{**AUCUNE, **ZOOM_OK})
    def test_zoom(self):
        reponses = [{"access_token": "jeton"}, {"join_url": "https://us06web.zoom.us/j/111"}]
        with mock.patch.object(visio, "_appel", side_effect=reponses) as appel:
            lien = visio.creer_reunion(visio.ZOOM, "Atelier Git")
        self.assertEqual(lien, "https://us06web.zoom.us/j/111")
        self.assertIn("account_id=acc", appel.call_args_list[0].args[0])
        self.assertEqual(appel.call_args_list[1].args[0], "https://api.zoom.us/v2/users/me/meetings")
        self.assertEqual(appel.call_args_list[1].kwargs["json_corps"]["topic"], "Atelier Git")

    @override_settings(**{**AUCUNE, **TEAMS_OK})
    def test_teams(self):
        reponses = [{"access_token": "jeton"}, {"joinWebUrl": "https://teams.microsoft.com/l/meetup-join/xyz"}]
        with mock.patch.object(visio, "_appel", side_effect=reponses) as appel:
            lien = visio.creer_reunion(visio.TEAMS, "Conférence")
        self.assertEqual(lien, "https://teams.microsoft.com/l/meetup-join/xyz")
        self.assertIn("/users/orga@insight.tn/onlineMeetings", appel.call_args_list[1].args[0])

    def test_google_meet(self):
        cle = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = cle.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ).decode()
        with tempfile.TemporaryDirectory() as dossier:
            fichier = Path(dossier) / "compte.json"
            fichier.write_text(json.dumps({
                "client_email": "robot@projet.iam.gserviceaccount.com", "private_key": pem,
                "token_uri": "https://oauth2.googleapis.com/token",
            }), encoding="utf-8")
            reglages = dict(AUCUNE, GOOGLE_MEET_COMPTE_SERVICE=str(fichier), GOOGLE_MEET_ORGANISATEUR="orga@insight.tn")
            reponses = [{"access_token": "jeton"}, {"hangoutLink": "https://meet.google.com/abc-defg-hij"}]
            with override_settings(**reglages), mock.patch.object(visio, "_appel", side_effect=reponses) as appel:
                lien = visio.creer_reunion(visio.GOOGLE_MEET, "Atelier")
        self.assertEqual(lien, "https://meet.google.com/abc-defg-hij")
        assertion = appel.call_args_list[0].kwargs["donnees"]["assertion"]
        contenu = jwt.decode(assertion, cle.public_key(), algorithms=["RS256"],
                             audience="https://oauth2.googleapis.com/token")
        self.assertEqual(contenu["sub"], "orga@insight.tn")
        self.assertIn("conferenceDataVersion=1", appel.call_args_list[1].args[0])

    @override_settings(**{**AUCUNE, **ZOOM_OK})
    def test_lien_renvoye_incoherent(self):
        with mock.patch.object(visio, "_appel", side_effect=[{"access_token": "j"}, {"join_url": "https://exemple.com/x"}]):
            with self.assertRaises(visio.ErreurVisio):
                visio.creer_reunion(visio.ZOOM, "Atelier")


class BaseVisioTests(TestCase):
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


class ModeleVisioTests(BaseVisioTests):
    def test_plateforme_detectee_a_l_enregistrement(self):
        evt = creer_evenement(description="Programme.", mode=Evenement.Mode.EN_LIGNE, lien_visio="https://zoom.us/j/42")
        evt.full_clean()
        self.assertEqual(evt.plateforme_visio, Evenement.PlateformeVisio.ZOOM)

    def test_lien_qui_ne_correspond_pas(self):
        evt = creer_evenement(description="Programme.", 
            mode=Evenement.Mode.EN_LIGNE, lien_visio="https://meet.google.com/abc",
            plateforme_visio=Evenement.PlateformeVisio.TEAMS,
        )
        with self.assertRaises(ValidationError) as ctx:
            evt.full_clean()
        self.assertIn("lien_visio", ctx.exception.message_dict)

    def test_autre_lien_accepte(self):
        evt = creer_evenement(description="Programme.", 
            mode=Evenement.Mode.EN_LIGNE, lien_visio="https://meet.example.com/abc",
            plateforme_visio=Evenement.PlateformeVisio.AUTRE,
        )
        evt.full_clean()
        self.assertEqual(evt.plateforme_visio, Evenement.PlateformeVisio.AUTRE)

    def test_presentiel_vide_la_plateforme(self):
        evt = creer_evenement(description="Programme.", lien_visio="https://zoom.us/j/1", plateforme_visio=Evenement.PlateformeVisio.ZOOM)
        evt.full_clean()
        self.assertEqual((evt.lien_visio, evt.plateforme_visio), ("", ""))


class VueVisioTests(BaseVisioTests):
    def donnees(self, **kwargs):
        debut = timezone.localtime() + timedelta(days=3)
        valeurs = {
            "plateforme": "ZOOM", "titre": "Atelier",
            "debut": debut.strftime(FORMAT), "fin": (debut + timedelta(hours=2)).strftime(FORMAT),
        }
        valeurs.update(kwargs)
        return valeurs

    def test_reserve_a_l_admin(self):
        self.client.force_login(self.alice)
        rep = self.client.post(reverse("evenements:visio_creer"), self.donnees())
        self.assertIn(rep.status_code, (302, 403))

    def test_get_refuse(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("evenements:visio_creer")).status_code, 405)

    def test_plateforme_inconnue(self):
        self.client.force_login(self.admin)
        rep = self.client.post(reverse("evenements:visio_creer"), self.donnees(plateforme="SKYPE"))
        self.assertEqual(rep.status_code, 400)
        self.assertFalse(rep.json()["ok"])

    @override_settings(**AUCUNE)
    def test_non_configuree_renvoie_le_lien_manuel(self):
        self.client.force_login(self.admin)
        rep = self.client.post(reverse("evenements:visio_creer"), self.donnees(plateforme="GOOGLE_MEET"))
        self.assertEqual(rep.json(), {"ok": False, "erreur": "", "ouvrir": "https://meet.google.com/new"})

    @override_settings(**{**AUCUNE, **ZOOM_OK})
    def test_creation_reussie(self):
        self.client.force_login(self.admin)
        with mock.patch.object(visio, "_appel", side_effect=[{"access_token": "j"}, {"join_url": "https://zoom.us/j/9"}]) as appel:
            rep = self.client.post(reverse("evenements:visio_creer"), self.donnees())
        self.assertEqual(rep.json(), {"ok": True, "lien": "https://zoom.us/j/9", "plateforme": "ZOOM"})
        self.assertEqual(appel.call_args_list[1].kwargs["json_corps"]["duration"], 120)

    @override_settings(**{**AUCUNE, **ZOOM_OK})
    def test_erreur_du_service(self):
        self.client.force_login(self.admin)
        with mock.patch.object(visio, "_appel", side_effect=visio.ErreurVisio("Le service a refusé la demande (HTTP 401).")):
            rep = self.client.post(reverse("evenements:visio_creer"), self.donnees())
        self.assertEqual(rep.status_code, 502)
        self.assertEqual(rep.json()["ouvrir"], "https://zoom.us/meeting/schedule")

    @override_settings(**{**AUCUNE, **ZOOM_OK})
    def test_formulaire_affiche_le_choix(self):
        self.client.force_login(self.admin)
        rep = self.client.get(reverse("evenements:creer"))
        self.assertContains(rep, 'name="plateforme_visio"')
        self.assertContains(rep, 'data-api="ZOOM"')
        self.assertContains(rep, reverse("evenements:visio_creer"))

    def test_creation_evenement_avec_plateforme(self):
        self.client.force_login(self.admin)
        debut = timezone.localtime() + timedelta(days=5)
        rep = self.client.post(reverse("evenements:creer"), {
            "titre": "Webinaire", "categorie": Evenement.Categorie.CONFERENCE, "description": "En ligne.",
            "date_evenement": debut.strftime(FORMAT), "date_fin": (debut + timedelta(hours=1)).strftime(FORMAT),
            "mode": Evenement.Mode.EN_LIGNE, "lieu": "", "plateforme_visio": "TEAMS",
            "lien_visio": "https://teams.microsoft.com/l/meetup-join/abc", "capacite": "40", "action": "publier",
        })
        evt = Evenement.objects.get(titre="Webinaire")
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertEqual(evt.plateforme_visio, "TEAMS")
        detail = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(detail, "Rejoindre sur Microsoft Teams")

    def test_creation_refusee_si_lien_incoherent(self):
        self.client.force_login(self.admin)
        debut = timezone.localtime() + timedelta(days=5)
        rep = self.client.post(reverse("evenements:creer"), {
            "titre": "Webinaire", "categorie": Evenement.Categorie.CONFERENCE, "description": "En ligne.",
            "date_evenement": debut.strftime(FORMAT), "date_fin": (debut + timedelta(hours=1)).strftime(FORMAT),
            "mode": Evenement.Mode.EN_LIGNE, "lieu": "", "plateforme_visio": "ZOOM",
            "lien_visio": "https://meet.google.com/abc-defg-hij", "capacite": "40", "action": "publier",
        })
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, "Ce lien n&#x27;est pas un lien Zoom.")
        self.assertFalse(Evenement.objects.filter(titre="Webinaire").exists())
