from datetime import timedelta

from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from users.models import User
from users.testing import make_password

from .forms import EvenementForm
from .models import Evenement, Notification
from .tests_carte import creer_evenement

FORMAT = "%Y-%m-%dT%H:%M"


class CollaborationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        mdp = make_password()
        cls.jamie = User.objects.create_user(
            email="jamie@insight.test", password=mdp, first_name="Jamie", last_name="Jamie", role=User.Role.ADMIN,
        )
        cls.karima = User.objects.create_user(
            email="karima@insight.test", password=mdp, first_name="Karima", last_name="Ayari", role=User.Role.ADMIN,
        )
        cls.mehdi = User.objects.create_user(
            email="mehdi@insight.test", password=mdp, first_name="Mehdi", last_name="Gharbi", role=User.Role.ADMIN,
        )
        cls.inactif = User.objects.create_user(
            email="ancien@insight.test", password=mdp, first_name="Ancien", last_name="Admin", role=User.Role.ADMIN,
            statut=User.Statut.FERME,
        )
        cls.alice = User.objects.create_user(
            email="alice@insight.test", password=mdp, first_name="Alice", last_name="Martin",
        )

    def setUp(self):
        cache.clear()
        self.client.force_login(self.jamie)

    def donnees(self, **kwargs):
        debut = timezone.localtime() + timedelta(days=6)
        valeurs = {
            "titre": "Hackathon IA", "categorie": Evenement.Categorie.ATELIER, "description": "Deux jours de code.",
            "date_evenement": debut.strftime(FORMAT), "date_fin": (debut + timedelta(hours=3)).strftime(FORMAT),
            "mode": Evenement.Mode.PRESENTIEL, "lieu": "Amphi A", "lien_visio": "", "capacite": "60",
            "action": "publier",
        }
        valeurs.update(kwargs)
        return valeurs

    def test_liste_des_administrateurs_seulement(self):
        form = EvenementForm(utilisateur=self.jamie)
        choix = set(form.fields["co_organisateurs"].queryset)
        self.assertEqual(choix, {self.karima, self.mehdi})
        page = self.client.get(reverse("evenements:creer"))
        self.assertContains(page, "Karima Ayari")
        self.assertContains(page, "Mehdi Gharbi")
        self.assertNotContains(page, "alice@insight.test")
        self.assertNotContains(page, "ancien@insight.test")
        self.assertNotContains(page, 'value="%s"' % self.jamie.pk + ' id="id_co_organisateurs')

    def test_creation_en_collaboration(self):
        rep = self.client.post(reverse("evenements:creer"), self.donnees(co_organisateurs=[self.karima.pk]))
        evt = Evenement.objects.get(titre="Hackathon IA")
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertEqual(evt.cree_par, self.jamie)
        self.assertEqual(list(evt.co_organisateurs.all()), [self.karima])
        self.assertEqual(evt.organisateurs, [self.jamie, self.karima])
        notif = Notification.objects.get(destinataire=self.karima)
        self.assertEqual(notif.type, Notification.Type.COLLABORATION)
        self.assertIn("Jamie Jamie", notif.message)
        self.assertFalse(Notification.objects.filter(destinataire=self.jamie).exists())
        self.assertEqual(len(mail.outbox), 1)
        detail = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(detail, "Organisé en collaboration par")
        self.assertContains(detail, "Karima Ayari")

    def test_utilisateur_simple_refuse(self):
        rep = self.client.post(reverse("evenements:creer"), self.donnees(co_organisateurs=[self.alice.pk]))
        self.assertEqual(rep.status_code, 200)
        self.assertFalse(Evenement.objects.filter(titre="Hackathon IA").exists())
        self.assertTrue(rep.context["form"].errors.get("co_organisateurs"))

    def test_createur_ne_peut_pas_se_choisir(self):
        rep = self.client.post(reverse("evenements:creer"), self.donnees(co_organisateurs=[self.jamie.pk]))
        self.assertEqual(rep.status_code, 200)
        self.assertTrue(rep.context["form"].errors.get("co_organisateurs"))

    def test_modification_previent_seulement_les_nouveaux(self):
        evt = creer_evenement(titre="Forum entreprises", description="Rencontres.", cree_par=self.jamie)
        evt.co_organisateurs.add(self.karima)
        debut = timezone.localtime(evt.date_evenement)
        donnees = self.donnees(
            titre="Forum entreprises", description="Rencontres.", lieu=evt.lieu, capacite="20",
            date_evenement=debut.strftime(FORMAT), date_fin=timezone.localtime(evt.date_fin).strftime(FORMAT),
            co_organisateurs=[self.karima.pk, self.mehdi.pk], action="enregistrer",
        )
        rep = self.client.post(reverse("evenements:modifier", args=[evt.pk]), donnees)
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertEqual(set(evt.co_organisateurs.all()), {self.karima, self.mehdi})
        self.assertEqual(Notification.objects.filter(type=Notification.Type.COLLABORATION, destinataire=self.mehdi).count(), 1)
        self.assertFalse(Notification.objects.filter(type=Notification.Type.COLLABORATION, destinataire=self.karima).exists())

    def test_co_organisateur_modifie_l_evenement(self):
        evt = creer_evenement(titre="Forum entreprises", description="Rencontres.", cree_par=self.jamie)
        evt.co_organisateurs.add(self.karima)
        self.client.force_login(self.karima)
        page = self.client.get(reverse("evenements:modifier", args=[evt.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(set(page.context["form"].fields["co_organisateurs"].queryset), {self.karima, self.mehdi})

    def test_pdf_cite_les_organisateurs(self):
        from . import services

        evt = creer_evenement(titre="Forum entreprises", cree_par=self.jamie)
        evt.co_organisateurs.add(self.mehdi)
        self.assertEqual([u.pk for u in evt.organisateurs], [self.jamie.pk, self.mehdi.pk])
        contenu = services.export_pdf(evt, evt.participations.all())
        self.assertTrue(contenu.startswith(b"%PDF"))
