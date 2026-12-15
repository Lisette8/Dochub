import shutil
import tempfile
from datetime import timedelta
from io import BytesIO
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from icalendar import Calendar
from PIL import Image

from users.models import User
from users.testing import make_password

from . import forms
from .models import Evenement, Participation
from .tests_carte import creer_evenement

MEDIA_TEST = tempfile.mkdtemp(prefix="dochub-media-test-")


def image_png(nom="couverture.png", taille=(32, 16)):
    tampon = BytesIO()
    Image.new("RGB", taille, (79, 70, 229)).save(tampon, format="PNG")
    return SimpleUploadedFile(nom, tampon.getvalue(), content_type="image/png")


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


class AgendaTests(BaseTests):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)
        self.debut = (timezone.now() + timedelta(days=5)).replace(microsecond=0)
        self.evt = creer_evenement(
            titre="Atelier Git & Scrum", description="Branches, revues et sprints.",
            date_evenement=self.debut, date_fin=self.debut + timedelta(hours=2), lieu="Salle B12",
        )

    def test_fichier_ics_valide(self):
        rep = self.client.get(reverse("evenements:ics", args=[self.evt.pk]))
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep["Content-Type"], "text/calendar; charset=utf-8")
        self.assertIn(f'filename="atelier-git-scrum-{self.evt.pk}.ics"', rep["Content-Disposition"])
        self.assertIn(b"\r\n", rep.content)
        calendrier = Calendar.from_ical(rep.content)
        self.assertEqual(str(calendrier["version"]), "2.0")
        self.assertTrue(str(calendrier["prodid"]))
        evenements = calendrier.walk("VEVENT")
        self.assertEqual(len(evenements), 1)
        vevent = evenements[0]
        self.assertEqual(str(vevent["summary"]), "Atelier Git & Scrum")
        self.assertEqual(str(vevent["location"]), "Salle B12")
        self.assertEqual(vevent.decoded("dtstart"), self.debut)
        self.assertEqual(vevent.decoded("dtend"), self.debut + timedelta(hours=2))
        url_fiche = "http://testserver" + reverse("evenements:detail", args=[self.evt.pk])
        self.assertEqual(str(vevent["url"]), url_fiche)
        self.assertIn(url_fiche, str(vevent["description"]))
        self.assertIn("Branches, revues et sprints.", str(vevent["description"]))
        self.assertTrue(str(vevent["uid"]).startswith(f"evenement-{self.evt.pk}@"))
        self.assertIn("dtstamp", vevent)
        self.assertEqual(rep.content.decode().splitlines()[0], "BEGIN:VCALENDAR")
        self.assertIn("DTSTART:", rep.content.decode())
        self.assertIn("Z\r\n", rep.content.decode())

    def test_ics_sans_fin_dure_une_heure(self):
        self.evt.date_fin = None
        self.evt.save()
        vevent = Calendar.from_ical(self.client.get(reverse("evenements:ics", args=[self.evt.pk])).content).walk("VEVENT")[0]
        self.assertEqual(vevent.decoded("dtend") - vevent.decoded("dtstart"), timedelta(hours=1))

    def test_ics_evenement_en_ligne(self):
        self.evt.mode = Evenement.Mode.EN_LIGNE
        self.evt.lieu = ""
        self.evt.lien_visio = "https://meet.example.org/x"
        self.evt.save()
        vevent = Calendar.from_ical(self.client.get(reverse("evenements:ics", args=[self.evt.pk])).content).walk("VEVENT")[0]
        self.assertEqual(str(vevent["location"]), "En ligne")

    def test_ics_evenement_annule(self):
        self.evt.statut = Evenement.Statut.ANNULE
        self.evt.save()
        vevent = Calendar.from_ical(self.client.get(reverse("evenements:ics", args=[self.evt.pk])).content).walk("VEVENT")[0]
        self.assertEqual(str(vevent["status"]), "CANCELLED")

    def test_ics_brouillon_invisible_et_sans_date(self):
        brouillon = creer_evenement(titre="Brouillon", statut=Evenement.Statut.BROUILLON)
        self.assertEqual(self.client.get(reverse("evenements:ics", args=[brouillon.pk])).status_code, 404)
        self.client.force_login(self.admin)
        sans_date = creer_evenement(titre="Sans date", statut=Evenement.Statut.BROUILLON, date_evenement=None, date_fin=None)
        self.assertEqual(self.client.get(reverse("evenements:ics", args=[sans_date.pk])).status_code, 404)

    def test_ics_connexion_requise(self):
        self.client.logout()
        rep = self.client.get(reverse("evenements:ics", args=[self.evt.pk]))
        self.assertEqual(rep.status_code, 302)

    def test_lien_google_agenda_sur_la_fiche(self):
        rep = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertContains(rep, "Ajouter à mon agenda")
        self.assertContains(rep, reverse("evenements:ics", args=[self.evt.pk]))
        lien = next(l for l in rep.content.decode().split('"') if l.startswith("https://calendar.google.com/"))
        params = parse_qs(urlparse(lien.replace("&amp;", "&")).query)
        self.assertEqual(params["action"], ["TEMPLATE"])
        self.assertEqual(params["text"], ["Atelier Git & Scrum"])
        attendu = f"{self.debut.astimezone(timezone.UTC):%Y%m%dT%H%M%SZ}/{(self.debut + timedelta(hours=2)).astimezone(timezone.UTC):%Y%m%dT%H%M%SZ}"
        self.assertEqual(params["dates"], [attendu])
        self.assertEqual(params["location"], ["Salle B12"])
        self.assertIn("http://testserver" + reverse("evenements:detail", args=[self.evt.pk]), params["details"][0])

    def test_pas_d_agenda_pour_un_evenement_termine(self):
        passe = creer_evenement(titre="Passé", date_evenement=timezone.now() - timedelta(days=3),
                                date_fin=timezone.now() - timedelta(days=3) + timedelta(hours=1))
        self.assertNotContains(self.client.get(reverse("evenements:detail", args=[passe.pk])), "Ajouter à mon agenda")

    def test_agenda_dans_mes_inscriptions(self):
        Participation.objects.create(evenement=self.evt, utilisateur=self.alice)
        rep = self.client.get(reverse("evenements:mes_inscriptions"))
        self.assertContains(rep, "Ajouter à mon agenda")
        self.assertContains(rep, reverse("evenements:ics", args=[self.evt.pk]))
        self.assertContains(rep, 'class="ev-inscr ')


@override_settings(MEDIA_ROOT=MEDIA_TEST)
class CouvertureTests(BaseTests):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TEST, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        debut = timezone.localtime(timezone.now() + timedelta(days=3)).replace(second=0, microsecond=0)
        self.donnees = {
            "titre": "Atelier illustré", "categorie": Evenement.Categorie.ATELIER, "description": "x",
            "date_evenement": debut.strftime("%Y-%m-%dT%H:%M"),
            "date_fin": (debut + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "mode": Evenement.Mode.PRESENTIEL, "lieu": "Salle B12", "capacite": "10", "action": "publier",
        }

    def test_creation_avec_image(self):
        rep = self.client.post(reverse("evenements:creer"), {**self.donnees, "image_couverture": image_png()})
        evt = Evenement.objects.get(titre="Atelier illustré")
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertTrue(evt.image_couverture.name.startswith("evenements/couvertures/"))
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(reverse("evenements:liste")), evt.image_couverture.url)
        self.assertContains(self.client.get(reverse("evenements:detail", args=[evt.pk])), 'class="ev-fiche-couverture"')

    def test_creation_sans_image(self):
        self.client.post(reverse("evenements:creer"), self.donnees)
        evt = Evenement.objects.get(titre="Atelier illustré")
        self.assertFalse(evt.image_couverture)
        self.client.force_login(self.alice)
        rep = self.client.get(reverse("evenements:liste"))
        self.assertContains(rep, 'class="ev-couverture-motif"')
        self.assertNotContains(self.client.get(reverse("evenements:detail", args=[evt.pk])), 'class="ev-fiche-couverture"')

    def test_fichier_non_image_refuse(self):
        faux = SimpleUploadedFile("couverture.png", b"pas une image", content_type="image/png")
        rep = self.client.post(reverse("evenements:creer"), {**self.donnees, "image_couverture": faux})
        self.assertEqual(rep.status_code, 200)
        self.assertTrue(rep.context["form"].errors.get("image_couverture"))
        self.assertFalse(Evenement.objects.filter(titre="Atelier illustré").exists())

    def test_format_refuse(self):
        tampon = BytesIO()
        Image.new("RGB", (8, 8)).save(tampon, format="GIF")
        gif = SimpleUploadedFile("couverture.gif", tampon.getvalue(), content_type="image/gif")
        rep = self.client.post(reverse("evenements:creer"), {**self.donnees, "image_couverture": gif})
        self.assertIn("Formats acceptés : JPG, PNG ou WebP.", rep.context["form"].errors["image_couverture"])

    def test_image_trop_lourde(self):
        with mock.patch.object(forms, "TAILLE_MAX_COUVERTURE", 10):
            rep = self.client.post(reverse("evenements:creer"), {**self.donnees, "image_couverture": image_png()})
        self.assertIn("L'image ne doit pas dépasser 5 Mo.", rep.context["form"].errors["image_couverture"])

    def test_modifier_puis_retirer_image(self):
        evt = creer_evenement(titre="Atelier illustré")
        url = reverse("evenements:modifier", args=[evt.pk])
        self.client.post(url, {**self.donnees, "image_couverture": image_png()})
        evt.refresh_from_db()
        self.assertTrue(evt.image_couverture)
        self.assertContains(self.client.get(url), "Retirer l'image")
        self.client.post(url, {**self.donnees, "image_couverture-clear": "on"})
        evt.refresh_from_db()
        self.assertFalse(evt.image_couverture)

    def test_formulaire_multipart(self):
        rep = self.client.get(reverse("evenements:creer"))
        self.assertContains(rep, 'enctype="multipart/form-data"')
        self.assertContains(rep, 'name="image_couverture"')


class PaginationGestionTests(BaseTests):
    def test_pagination(self):
        for i in range(23):
            creer_evenement(titre=f"Événement {i:02d}")
        self.client.force_login(self.admin)
        url = reverse("evenements:gestion")
        rep = self.client.get(url)
        self.assertEqual(len(rep.context["evenements"]), 10)
        self.assertContains(rep, "Page 1 / 3")
        self.assertContains(rep, "1–10 sur 23 événements")
        rep = self.client.get(url + "?filtre=a_venir&tri=titre&page=3")
        self.assertEqual([e.titre for e in rep.context["evenements"]], ["Événement 20", "Événement 21", "Événement 22"])
        self.assertContains(rep, "filtre=a_venir&amp;tri=titre&amp;page=2")
        self.assertEqual(len(self.client.get(url + "?page=99").context["evenements"]), 3)
