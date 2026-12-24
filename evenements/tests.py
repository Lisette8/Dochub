"""Tests du module Événements — EV-01 à EV-05, EV-07, EV-10 et EV-11.

Lancement :  python manage.py test evenements
(sans Oracle : DB_ENGINE=sqlite python manage.py test evenements)
"""

import csv
import io
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import StringIO

from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from users.models import User
from users.testing import make_password

from . import avis as avis_service
from . import inscriptions
from . import services
from .forms import EvenementForm
from .models import AvisEvenement, Evenement, Notification, Participation, avec_notes
from .templatetags.evenements_extras import etoiles, jusqua, note_fr

FORMAT = "%Y-%m-%dT%H:%M"


def creer_evenement(**kwargs):
    valeurs = {
        "titre": "Atelier Django",
        "description": "Initiation",
        "date_evenement": timezone.now() + timedelta(days=3),
        "lieu": "Salle B12",
        "capacite": 10,
        "categorie": Evenement.Categorie.ATELIER,
        "statut": Evenement.Statut.PUBLIE,
    }
    valeurs.update(kwargs)
    # Événement complet par défaut : fin 2 h après le début
    if "date_fin" not in kwargs and valeurs["date_evenement"]:
        valeurs["date_fin"] = valeurs["date_evenement"] + timedelta(hours=2)
    return Evenement.objects.create(**valeurs)


class BaseEvenementTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.mdp = make_password()
        cls.admin = User.objects.create_user(
            email="admin@dochub.test", password=cls.mdp, first_name="Ada", last_name="Admin",
            role=User.Role.ADMIN,
        )
        cls.alice = User.objects.create_user(
            email="alice@dochub.test", password=cls.mdp, first_name="Alice", last_name="Martin",
        )
        cls.bob = User.objects.create_user(
            email="bob@dochub.test", password=cls.mdp, first_name="Bob", last_name="Durand",
        )

    def setUp(self):
        cache.clear()

    def connecter(self, user):
        self.client.force_login(user)


# ----------------------------------------------------------------------
# EV-01 : CRUD enrichi et cycle de vie
# ----------------------------------------------------------------------
class CycleDeVieTests(BaseEvenementTest):
    def donnees_formulaire(self, **kwargs):
        donnees = {
            "titre": "Conférence IA",
            "categorie": Evenement.Categorie.CONFERENCE,
            "description": "Présentation des usages de l'IA.",
            "date_evenement": (timezone.localtime() + timedelta(days=5)).strftime(FORMAT),
            "date_fin": (timezone.localtime() + timedelta(days=5, hours=2)).strftime(FORMAT),
            "mode": Evenement.Mode.PRESENTIEL,
            "lieu": "Amphi A",
            "lien_visio": "",
            "capacite": "50",
        }
        donnees.update(kwargs)
        return donnees

    def test_creation_en_brouillon(self):
        self.connecter(self.admin)
        rep = self.client.post(reverse("evenements:creer"), self.donnees_formulaire(action="brouillon"))
        evt = Evenement.objects.get(titre="Conférence IA")
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertEqual(evt.statut, Evenement.Statut.BROUILLON)
        self.assertEqual(evt.cree_par, self.admin)

    def test_creation_publiee(self):
        self.connecter(self.admin)
        self.client.post(reverse("evenements:creer"), self.donnees_formulaire(action="publier"))
        self.assertEqual(Evenement.objects.get(titre="Conférence IA").statut, Evenement.Statut.PUBLIE)

    def test_utilisateur_ne_peut_pas_creer(self):
        self.connecter(self.alice)
        rep = self.client.post(reverse("evenements:creer"), self.donnees_formulaire(action="publier"))
        self.assertEqual(rep.status_code, 403)
        self.assertFalse(Evenement.objects.exists())

    def test_brouillon_invisible_pour_utilisateur(self):
        brouillon = creer_evenement(statut=Evenement.Statut.BROUILLON, titre="Secret")
        self.connecter(self.alice)
        self.assertEqual(self.client.get(reverse("evenements:detail", args=[brouillon.pk])).status_code, 404)
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste")
        self.assertNotContains(rep, "Secret")

    def test_brouillon_visible_pour_admin(self):
        brouillon = creer_evenement(statut=Evenement.Statut.BROUILLON, titre="Secret")
        self.connecter(self.admin)
        self.assertContains(self.client.get(reverse("evenements:detail", args=[brouillon.pk])), "Secret")

    def test_publier(self):
        evt = creer_evenement(statut=Evenement.Statut.BROUILLON)
        self.connecter(self.admin)
        self.client.post(reverse("evenements:publier", args=[evt.pk]))
        evt.refresh_from_db()
        self.assertTrue(evt.est_publie)

    def test_annuler_puis_retablir(self):
        evt = creer_evenement()
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.connecter(self.admin)
        self.client.post(reverse("evenements:annuler", args=[evt.pk]), {"motif": "Salle indisponible"})
        evt.refresh_from_db()
        self.assertTrue(evt.est_annule)
        self.assertEqual(evt.motif_annulation, "Salle indisponible")
        self.assertIsNotNone(evt.date_annulation)
        notif = Notification.objects.get(destinataire=self.alice, type=Notification.Type.ANNULATION)
        self.assertIn("Salle indisponible", notif.message)

        self.client.post(reverse("evenements:retablir", args=[evt.pk]))
        evt.refresh_from_db()
        self.assertTrue(evt.est_publie)
        self.assertTrue(Notification.objects.filter(
            destinataire=self.alice, type=Notification.Type.RETABLISSEMENT).exists())

    def test_etats_calcules(self):
        self.assertEqual(creer_evenement().etat, "À venir")
        self.assertEqual(creer_evenement(statut=Evenement.Statut.BROUILLON).etat, "Brouillon")
        self.assertEqual(creer_evenement(statut=Evenement.Statut.ANNULE).etat, "Annulé")
        passe = creer_evenement()
        Evenement.objects.filter(pk=passe.pk).update(
            date_evenement=timezone.now() - timedelta(days=1),
            date_fin=timezone.now() - timedelta(days=1) + timedelta(hours=2),
        )
        passe.refresh_from_db()
        self.assertEqual(passe.etat, "Terminé")

    def test_lien_visio_obligatoire_en_ligne(self):
        form = EvenementForm(self.donnees_formulaire(mode=Evenement.Mode.HYBRIDE))
        self.assertFalse(form.is_valid())
        self.assertIn("lien_visio", form.errors)

    def test_lieu_par_defaut_en_ligne(self):
        form = EvenementForm(self.donnees_formulaire(
            mode=Evenement.Mode.EN_LIGNE, lieu="", lien_visio="https://meet.example.com/abc"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().lieu, "En ligne")

    def test_lieu_obligatoire_en_presentiel(self):
        form = EvenementForm(self.donnees_formulaire(lieu=""))
        self.assertFalse(form.is_valid())
        self.assertIn("lieu", form.errors)

    def test_pas_de_retour_en_brouillon_avec_inscrits(self):
        evt = creer_evenement()
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        evt.statut = Evenement.Statut.BROUILLON
        with self.assertRaises(ValidationError):
            evt.full_clean()

    def test_capacite_sous_les_inscrits_refusee(self):
        evt = creer_evenement(capacite=2)
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        Participation.objects.create(evenement=evt, utilisateur=self.bob)
        self.connecter(self.admin)
        donnees = self.donnees_formulaire(
            titre=evt.titre, capacite="1",
            date_evenement=timezone.localtime(evt.date_evenement).strftime(FORMAT),
            date_fin=timezone.localtime(evt.date_evenement + timedelta(hours=2)).strftime(FORMAT),
        )
        rep = self.client.post(reverse("evenements:modifier", args=[evt.pk]), donnees)
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, "inférieure au nombre d")

    def test_filtres_gestion(self):
        creer_evenement(statut=Evenement.Statut.BROUILLON, titre="Mon brouillon")
        creer_evenement(statut=Evenement.Statut.ANNULE, titre="Mon annulé")
        self.connecter(self.admin)
        rep = self.client.get(reverse("evenements:gestion") + "?filtre=brouillons")
        self.assertContains(rep, "Mon brouillon")
        self.assertNotContains(rep, "Mon annulé")


# ----------------------------------------------------------------------
# EV-02 : inscription / désinscription
# ----------------------------------------------------------------------
class InscriptionTests(BaseEvenementTest):
    def test_inscription_ok_et_notification(self):
        evt = creer_evenement()
        self.connecter(self.alice)
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertTrue(Participation.objects.filter(evenement=evt, utilisateur=self.alice).exists())
        self.assertTrue(Notification.objects.filter(
            destinataire=self.alice, type=Notification.Type.INSCRIPTION).exists())
        self.assertEqual(len(mail.outbox), 1)

    def test_double_inscription_refusee(self):
        evt = creer_evenement()
        self.connecter(self.alice)
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertEqual(Participation.objects.filter(evenement=evt).count(), 1)

    def test_capacite_respectee(self):
        """Complet : la 2e personne n'est pas inscrite, elle passe en liste d'attente (EV-07)."""
        evt = creer_evenement(capacite=1)
        Participation.objects.create(evenement=evt, utilisateur=self.bob)
        self.connecter(self.alice)
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertEqual(evt.participations.filter(statut=Participation.Statut.CONFIRMEE).count(), 1)
        self.assertEqual(
            Participation.objects.get(evenement=evt, utilisateur=self.alice).statut,
            Participation.Statut.LISTE_ATTENTE,
        )

    def test_inscription_refusee_si_annule(self):
        evt = creer_evenement(statut=Evenement.Statut.ANNULE)
        self.connecter(self.alice)
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertFalse(evt.participations.exists())

    def test_inscription_refusee_si_brouillon(self):
        evt = creer_evenement(statut=Evenement.Statut.BROUILLON)
        self.connecter(self.alice)
        rep = self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertEqual(rep.status_code, 404)
        self.assertFalse(evt.participations.exists())

    def test_admin_ne_peut_pas_sinscrire(self):
        evt = creer_evenement()
        self.connecter(self.admin)
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertFalse(evt.participations.exists())

    def test_inscription_par_get_interdite(self):
        evt = creer_evenement()
        self.connecter(self.alice)
        self.assertEqual(self.client.get(reverse("evenements:inscription", args=[evt.pk])).status_code, 405)

    def test_desinscription(self):
        evt = creer_evenement()
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.connecter(self.alice)
        self.client.post(reverse("evenements:desinscription", args=[evt.pk]))
        # La ligne est gardée pour l'historique, au statut ANNULEE
        self.assertEqual(Participation.objects.get(evenement=evt).statut, Participation.Statut.ANNULEE)
        self.assertEqual(evt.nombre_participants, 0)
        # Réinscription possible (la même ligne est réutilisée)
        self.client.post(reverse("evenements:inscription", args=[evt.pk]))
        self.assertEqual(Participation.objects.get(evenement=evt).statut, Participation.Statut.CONFIRMEE)

    def test_mes_inscriptions(self):
        a_venir = creer_evenement(titre="Futur")
        passe = creer_evenement(titre="Ancien")
        Participation.objects.create(evenement=a_venir, utilisateur=self.alice)
        Participation.objects.create(evenement=passe, utilisateur=self.alice, present=True)
        Evenement.objects.filter(pk=passe.pk).update(date_evenement=timezone.now() - timedelta(days=2))
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:mes_inscriptions"))
        self.assertContains(rep, "Futur")
        self.assertContains(rep, "Ancien")
        self.assertEqual(len(rep.context["a_venir"]), 1)
        self.assertEqual(rep.context["nb_presences"], 1)


# ----------------------------------------------------------------------
# EV-03 : calendrier
# ----------------------------------------------------------------------
class CalendrierTests(BaseEvenementTest):
    def test_filtre_categorie(self):
        mois = timezone.localtime(timezone.now() + timedelta(days=3)).strftime("%Y-%m")
        creer_evenement(titre="Atelier Git", categorie=Evenement.Categorie.ATELIER)
        creer_evenement(titre="Hackathon IA", categorie=Evenement.Categorie.HACKATHON)
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:liste") + f"?vue=liste&mois={mois}&categorie=HACKATHON")
        self.assertContains(rep, "Hackathon IA")
        self.assertNotContains(rep, "Atelier Git")

    def test_couleur_par_categorie_et_inscrit_marque(self):
        evt = creer_evenement(date_evenement=timezone.now() + timedelta(hours=3),
                              categorie=Evenement.Categorie.FORMATION)
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.connecter(self.alice)
        mois = timezone.localtime(evt.date_evenement).strftime("%Y-%m")
        rep = self.client.get(reverse("evenements:liste") + f"?mois={mois}")
        self.assertContains(rep, "cat-formation")
        self.assertContains(rep, " inscrit")


# ----------------------------------------------------------------------
# EV-04 : notifications et rappels
# ----------------------------------------------------------------------
class NotificationsRappelsTests(BaseEvenementTest):
    def test_modification_du_lieu_previent_les_inscrits(self):
        evt = creer_evenement()
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.connecter(self.admin)
        donnees = {
            "titre": evt.titre, "categorie": evt.categorie, "description": "Initiation",
            "date_evenement": timezone.localtime(evt.date_evenement).strftime(FORMAT),
            "date_fin": timezone.localtime(evt.date_evenement + timedelta(hours=2)).strftime(FORMAT),
            "mode": Evenement.Mode.PRESENTIEL, "lieu": "Amphi B",
            "lien_visio": "", "capacite": "10", "action": "enregistrer",
        }
        self.client.post(reverse("evenements:modifier", args=[evt.pk]), donnees)
        notif = Notification.objects.get(destinataire=self.alice, type=Notification.Type.MODIFICATION)
        self.assertIn("Amphi B", notif.message)

    def test_modification_description_ne_notifie_pas(self):
        evt = creer_evenement()
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        avant = services.capturer(evt)
        evt.description = "Nouvelle description"
        evt.save()
        self.assertEqual(services.apres_enregistrement(avant, evt), 0)

    def test_suppression_previent_les_inscrits(self):
        evt = creer_evenement()
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.connecter(self.admin)
        self.client.post(reverse("evenements:supprimer", args=[evt.pk]))
        self.assertFalse(Evenement.objects.filter(pk=evt.pk).exists())
        self.assertTrue(Notification.objects.filter(
            destinataire=self.alice, type=Notification.Type.SUPPRESSION).exists())

    def test_rappel_j1_une_seule_fois(self):
        evt = creer_evenement(date_evenement=timezone.now() + timedelta(hours=20))
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.assertEqual(services.envoyer_rappels(), {"j1": 1, "h2": 0})
        self.assertEqual(services.envoyer_rappels(), {"j1": 0, "h2": 0})
        self.assertEqual(Notification.objects.filter(type=Notification.Type.RAPPEL_J1).count(), 1)

    def test_rappel_h2(self):
        evt = creer_evenement(date_evenement=timezone.now() + timedelta(minutes=90))
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.assertEqual(services.envoyer_rappels(), {"j1": 0, "h2": 1})
        p = Participation.objects.get(evenement=evt)
        self.assertTrue(p.rappel_h2_envoye and p.rappel_j1_envoye)

    def test_pas_de_rappel_si_annule_ou_lointain(self):
        loin = creer_evenement(date_evenement=timezone.now() + timedelta(days=5))
        annule = creer_evenement(date_evenement=timezone.now() + timedelta(hours=5),
                                 statut=Evenement.Statut.ANNULE)
        Participation.objects.create(evenement=loin, utilisateur=self.alice)
        Participation.objects.create(evenement=annule, utilisateur=self.alice)
        self.assertEqual(services.envoyer_rappels(), {"j1": 0, "h2": 0})

    def test_changement_de_date_reinitialise_les_rappels(self):
        evt = creer_evenement(date_evenement=timezone.now() + timedelta(hours=20))
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        services.envoyer_rappels()
        avant = services.capturer(evt)
        evt.date_evenement = timezone.now() + timedelta(days=10)
        evt.save()
        services.apres_enregistrement(avant, evt)
        self.assertFalse(Participation.objects.get(evenement=evt).rappel_j1_envoye)

    def test_commande_envoyer_rappels(self):
        evt = creer_evenement(date_evenement=timezone.now() + timedelta(hours=10))
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        sortie = StringIO()
        call_command("envoyer_rappels", stdout=sortie)
        self.assertIn("rappels J-1 : 1", sortie.getvalue())

    def test_page_notifications_et_lecture(self):
        evt = creer_evenement()
        services.notifier([self.alice], evt, Notification.Type.MODIFICATION, "Titre test", "Message test")
        notif = Notification.objects.get(destinataire=self.alice)
        self.connecter(self.alice)
        self.assertContains(self.client.get(reverse("evenements:notifications")), "Titre test")
        rep = self.client.post(reverse("evenements:notification_ouvrir", args=[notif.pk]))
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        notif.refresh_from_db()
        self.assertTrue(notif.lue)

    def test_notification_dun_autre_utilisateur_inaccessible(self):
        services.notifier([self.alice], None, Notification.Type.MODIFICATION, "Privé", "Privé")
        notif = Notification.objects.get(destinataire=self.alice)
        self.connecter(self.bob)
        rep = self.client.post(reverse("evenements:notification_ouvrir", args=[notif.pk]))
        self.assertEqual(rep.status_code, 404)

    def test_tout_marquer_comme_lu(self):
        services.notifier([self.alice, self.alice], None, Notification.Type.MODIFICATION, "A", "B")
        self.connecter(self.alice)
        self.client.post(reverse("evenements:notifications_tout_lire"))
        self.assertFalse(Notification.objects.filter(destinataire=self.alice, lue=False).exists())


# ----------------------------------------------------------------------
# EV-05 : liste des participants et exports
# ----------------------------------------------------------------------
class ParticipantsExportTests(BaseEvenementTest):
    def setUp(self):
        super().setUp()
        self.evt = creer_evenement(titre="Atelier Scrum")
        Participation.objects.create(evenement=self.evt, utilisateur=self.alice, present=True)
        Participation.objects.create(evenement=self.evt, utilisateur=self.bob)

    def test_page_participants_et_filtres(self):
        self.connecter(self.admin)
        url = reverse("evenements:participants", args=[self.evt.pk])
        rep = self.client.get(url)
        self.assertContains(rep, "alice@dochub.test")
        self.assertContains(rep, "bob@dochub.test")
        rep = self.client.get(url + "?presence=presents")
        self.assertContains(rep, "alice@dochub.test")
        self.assertNotContains(rep, "bob@dochub.test")
        rep = self.client.get(url + "?q=durand")
        self.assertContains(rep, "bob@dochub.test")
        self.assertNotContains(rep, "alice@dochub.test")

    def test_export_csv(self):
        self.connecter(self.admin)
        rep = self.client.get(reverse("evenements:export_participants", args=[self.evt.pk, "csv"]))
        self.assertEqual(rep.status_code, 200)
        self.assertIn("attachment", rep["Content-Disposition"])
        self.assertTrue(rep.content.startswith(b"\xef\xbb\xbf"))   # BOM UTF-8
        lignes = list(csv.reader(io.StringIO(rep.content.decode("utf-8-sig"))))
        # Tableau pur : en-têtes puis une ligne par participant, 6 colonnes partout
        self.assertEqual(lignes[0], ["N°", "Nom", "Prénom", "E-mail", "Inscrit le", "Présence"])
        self.assertEqual(len(lignes), 3)
        self.assertTrue(all(len(l) == 6 for l in lignes))
        self.assertIn(["alice@dochub.test", "Présent"], [[l[3], l[5]] for l in lignes])

    def test_export_csv_respecte_les_filtres(self):
        self.connecter(self.admin)
        url = reverse("evenements:export_participants", args=[self.evt.pk, "csv"])
        contenu = self.client.get(url + "?presence=absents").content.decode("utf-8-sig")
        self.assertIn("bob@dochub.test", contenu)
        self.assertNotIn("alice@dochub.test", contenu)

    def test_export_pdf(self):
        self.connecter(self.admin)
        rep = self.client.get(reverse("evenements:export_participants", args=[self.evt.pk, "pdf"]))
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep["Content-Type"], "application/pdf")
        self.assertTrue(rep.content.startswith(b"%PDF"))

    def test_impression_participants(self):
        url = reverse("evenements:imprimer_participants", args=[self.evt.pk])
        self.connecter(self.alice)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.connecter(self.admin)
        rep = self.client.get(url)
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, "alice@dochub.test")
        self.assertContains(rep, "Atelier Scrum")
        rep = self.client.get(url + "?presence=presents")
        self.assertNotContains(rep, "bob@dochub.test")

    def test_format_inconnu(self):
        self.connecter(self.admin)
        rep = self.client.get(reverse("evenements:export_participants", args=[self.evt.pk, "xls"]))
        self.assertEqual(rep.status_code, 404)

    def test_export_reserve_admin(self):
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:export_participants", args=[self.evt.pk, "csv"]))
        self.assertEqual(rep.status_code, 403)
        self.assertEqual(self.client.get(reverse("evenements:participants", args=[self.evt.pk])).status_code, 403)

    def test_presence_bascule(self):
        p = Participation.objects.get(utilisateur=self.bob)
        self.connecter(self.admin)
        self.client.post(reverse("evenements:presence", args=[p.pk]))
        p.refresh_from_db()
        self.assertTrue(p.present)

    def test_retirer_participant(self):
        p = Participation.objects.get(utilisateur=self.bob)
        self.connecter(self.admin)
        self.client.post(reverse("evenements:retirer", args=[p.pk]))
        p.refresh_from_db()
        self.assertEqual(p.statut, Participation.Statut.ANNULEE)
        self.assertTrue(Notification.objects.filter(
            destinataire=self.bob, type=Notification.Type.DESINSCRIPTION).exists())


# ----------------------------------------------------------------------
# Brouillon / publication, catégorie « Autre », programme hybride
# ----------------------------------------------------------------------
class FormulairePublicationTests(BaseEvenementTest):
    def setUp(self):
        super().setUp()
        self.connecter(self.admin)

    def jour(self, n, heure=10):
        """Date locale J+n à l'heure donnée, au format du navigateur."""
        d = timezone.localtime() + timedelta(days=n)
        return d.replace(hour=heure, minute=0, second=0, microsecond=0).strftime(FORMAT)

    def complet(self, **kwargs):
        donnees = {
            "titre": "Atelier complet", "categorie": Evenement.Categorie.ATELIER, "categorie_autre": "",
            "description": "Programme détaillé.", "date_evenement": self.jour(3, 9),
            "date_fin": self.jour(3, 12), "mode": Evenement.Mode.PRESENTIEL, "lieu": "Salle B12",
            "lien_visio": "", "capacite": "30", "action": "publier",
        }
        donnees.update(kwargs)
        return donnees

    # --- Brouillon : seul le titre est obligatoire ---
    def test_brouillon_avec_seulement_le_titre(self):
        rep = self.client.post(reverse("evenements:creer"), {
            "titre": "Idée d'atelier", "categorie": "AUTRE", "mode": "PRESENTIEL", "action": "brouillon",
        })
        evt = Evenement.objects.get(titre="Idée d'atelier")
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertTrue(evt.est_brouillon)
        self.assertIsNone(evt.date_evenement)
        # Les pages admin s'affichent avec un brouillon sans date
        self.assertEqual(self.client.get(reverse("evenements:detail", args=[evt.pk])).status_code, 200)
        self.assertContains(self.client.get(reverse("evenements:gestion")), "Idée d")
        self.assertEqual(self.client.get(reverse("evenements:liste") + "?vue=liste").status_code, 200)
        self.assertEqual(self.client.get(reverse("evenements:modifier", args=[evt.pk])).status_code, 200)

    def test_brouillon_sans_titre_refuse(self):
        rep = self.client.post(reverse("evenements:creer"), {
            "titre": "", "categorie": "AUTRE", "mode": "PRESENTIEL", "action": "brouillon",
        })
        self.assertEqual(rep.status_code, 200)
        self.assertFalse(Evenement.objects.exists())

    # --- Publication : tous les champs obligatoires ---
    def test_publier_incomplet_refuse(self):
        rep = self.client.post(reverse("evenements:creer"), {
            "titre": "Incomplet", "categorie": "ATELIER", "mode": "PRESENTIEL", "action": "publier",
        })
        self.assertEqual(rep.status_code, 200)
        self.assertFalse(Evenement.objects.exists())
        erreurs = rep.context["form"].errors
        for champ in ("description", "date_evenement", "date_fin", "lieu", "capacite"):
            self.assertIn(champ, erreurs, champ)

    def test_publier_complet(self):
        self.client.post(reverse("evenements:creer"), self.complet())
        evt = Evenement.objects.get(titre="Atelier complet")
        self.assertTrue(evt.est_publie)
        self.assertEqual(evt.capacite, 30)

    def test_publier_capacite_illimitee(self):
        self.client.post(reverse("evenements:creer"), self.complet(capacite="", capacite_illimitee="on"))
        evt = Evenement.objects.get(titre="Atelier complet")
        self.assertTrue(evt.est_publie)
        self.assertIsNone(evt.capacite)

    def test_publier_date_passee_refuse(self):
        evt = creer_evenement(statut=Evenement.Statut.BROUILLON, titre="Ancien brouillon")
        Evenement.objects.filter(pk=evt.pk).update(date_evenement=timezone.now() - timedelta(days=2))
        rep = self.client.post(reverse("evenements:modifier", args=[evt.pk]), self.complet(
            titre="Ancien brouillon", date_evenement=self.jour(-2, 9), date_fin=self.jour(3, 12)))
        self.assertIn("date_evenement", rep.context["form"].errors)
        evt.refresh_from_db()
        self.assertTrue(evt.est_brouillon)

    def test_brouillon_puis_publication_depuis_le_formulaire(self):
        self.client.post(reverse("evenements:creer"), {
            "titre": "Atelier complet", "categorie": "ATELIER", "mode": "PRESENTIEL", "action": "brouillon",
        })
        evt = Evenement.objects.get(titre="Atelier complet")
        # Publication incomplète : reste en brouillon
        rep = self.client.post(reverse("evenements:modifier", args=[evt.pk]), {
            "titre": "Atelier complet", "categorie": "ATELIER", "mode": "PRESENTIEL", "action": "publier",
        })
        self.assertEqual(rep.status_code, 200)
        evt.refresh_from_db()
        self.assertTrue(evt.est_brouillon)
        # Publication complète
        self.client.post(reverse("evenements:modifier", args=[evt.pk]), self.complet())
        evt.refresh_from_db()
        self.assertTrue(evt.est_publie)

    def test_bouton_publier_redirige_si_incomplet(self):
        evt = Evenement.objects.create(titre="Brouillon vide", statut=Evenement.Statut.BROUILLON)
        rep = self.client.post(reverse("evenements:publier", args=[evt.pk]))
        self.assertRedirects(rep, reverse("evenements:modifier", args=[evt.pk]))
        evt.refresh_from_db()
        self.assertTrue(evt.est_brouillon)

    def test_bouton_publier_si_complet(self):
        evt = creer_evenement(statut=Evenement.Statut.BROUILLON,
                              date_fin=timezone.now() + timedelta(days=3, hours=2))
        self.client.post(reverse("evenements:publier", args=[evt.pk]))
        evt.refresh_from_db()
        self.assertTrue(evt.est_publie)

    # --- Catégorie « Autre » ---
    def test_autre_sans_precision_refuse_a_la_publication(self):
        rep = self.client.post(reverse("evenements:creer"), self.complet(categorie="AUTRE"))
        self.assertIn("categorie_autre", rep.context["form"].errors)
        self.assertFalse(Evenement.objects.exists())

    def test_autre_sans_precision_accepte_en_brouillon(self):
        self.client.post(reverse("evenements:creer"), self.complet(categorie="AUTRE", action="brouillon"))
        self.assertTrue(Evenement.objects.filter(statut=Evenement.Statut.BROUILLON).exists())

    def test_autre_avec_precision(self):
        self.client.post(reverse("evenements:creer"), self.complet(
            categorie="AUTRE", categorie_autre="Portes ouvertes"))
        evt = Evenement.objects.get(titre="Atelier complet")
        self.assertEqual(evt.categorie_libelle, "Portes ouvertes")
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "Portes ouvertes")

    def test_precision_effacee_si_categorie_differente(self):
        self.client.post(reverse("evenements:creer"), self.complet(
            categorie="ATELIER", categorie_autre="Texte inutile"))
        self.assertEqual(Evenement.objects.get(titre="Atelier complet").categorie_autre, "")

    # --- Programme hybride ---
    def hybride(self, **planning):
        donnees = self.complet(mode="HYBRIDE", lien_visio="https://meet.example.com/abc",
                               date_evenement=self.jour(5, 9), date_fin=self.jour(7, 17))
        donnees.update(planning)
        return donnees

    def cles_jours(self):
        debut = (timezone.localtime() + timedelta(days=5)).date()
        return [(debut + timedelta(days=i)).isoformat() for i in range(3)]

    def test_hybride_programme_valide(self):
        j1, j2, j3 = self.cles_jours()
        self.client.post(reverse("evenements:creer"), self.hybride(**{
            f"jour_{j1}": "PRESENTIEL", f"jour_{j2}": "EN_LIGNE", f"jour_{j3}": "PRESENTIEL",
        }))
        evt = Evenement.objects.get(titre="Atelier complet")
        self.assertEqual(evt.planning_hybride, {j1: "PRESENTIEL", j2: "EN_LIGNE", j3: "PRESENTIEL"})
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "Programme")
        self.assertContains(rep, "mode-en_ligne")

    def test_hybride_jour_manquant(self):
        j1, j2, _ = self.cles_jours()
        rep = self.client.post(reverse("evenements:creer"), self.hybride(**{
            f"jour_{j1}": "PRESENTIEL", f"jour_{j2}": "EN_LIGNE",
        }))
        self.assertIn("planning_hybride", rep.context["form"].errors)
        self.assertFalse(Evenement.objects.exists())

    def test_hybride_sans_jour_en_ligne(self):
        j1, j2, j3 = self.cles_jours()
        rep = self.client.post(reverse("evenements:creer"), self.hybride(**{
            f"jour_{j1}": "PRESENTIEL", f"jour_{j2}": "PRESENTIEL", f"jour_{j3}": "PRESENTIEL",
        }))
        self.assertIn("planning_hybride", rep.context["form"].errors)

    def test_hybride_lieu_et_lien_obligatoires(self):
        j1, j2, j3 = self.cles_jours()
        rep = self.client.post(reverse("evenements:creer"), self.hybride(lieu="", lien_visio="", **{
            f"jour_{j1}": "PRESENTIEL", f"jour_{j2}": "EN_LIGNE", f"jour_{j3}": "PRESENTIEL",
        }))
        erreurs = rep.context["form"].errors
        self.assertIn("lieu", erreurs)
        self.assertIn("lien_visio", erreurs)

    def test_hybride_jours_hors_periode_ignores(self):
        j1, j2, j3 = self.cles_jours()
        self.client.post(reverse("evenements:creer"), self.hybride(**{
            f"jour_{j1}": "PRESENTIEL", f"jour_{j2}": "EN_LIGNE", f"jour_{j3}": "PRESENTIEL",
            "jour_2099-01-01": "EN_LIGNE", f"jour_{j1}x": "EN_LIGNE",
        }))
        evt = Evenement.objects.get(titre="Atelier complet")
        self.assertEqual(set(evt.planning_hybride), {j1, j2, j3})

    def test_programme_efface_si_mode_presentiel(self):
        j1, _, _ = self.cles_jours()
        self.client.post(reverse("evenements:creer"), self.complet(**{f"jour_{j1}": "EN_LIGNE"}))
        self.assertEqual(Evenement.objects.get(titre="Atelier complet").planning_hybride, {})

    def test_changement_de_programme_previent_les_inscrits(self):
        j1, j2, j3 = self.cles_jours()
        self.client.post(reverse("evenements:creer"), self.hybride(**{
            f"jour_{j1}": "PRESENTIEL", f"jour_{j2}": "EN_LIGNE", f"jour_{j3}": "PRESENTIEL",
        }))
        evt = Evenement.objects.get(titre="Atelier complet")
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.client.post(reverse("evenements:modifier", args=[evt.pk]), self.hybride(action="enregistrer", **{
            f"jour_{j1}": "EN_LIGNE", f"jour_{j2}": "PRESENTIEL", f"jour_{j3}": "PRESENTIEL",
        }))
        notif = Notification.objects.get(destinataire=self.alice, type=Notification.Type.MODIFICATION)
        self.assertIn("Programme hybride", notif.message)


class HybrideDeuxModesTests(BaseEvenementTest):
    """Un jour = présentiel OU en ligne ; « les deux » n'existe plus."""

    def setUp(self):
        super().setUp()
        self.connecter(self.admin)

    def donnees(self, debut, fin, **planning):
        d = timezone.localtime() + timedelta(days=5)
        donnees = {
            "titre": "Séminaire hybride", "categorie": "FORMATION", "description": "Programme.",
            "date_evenement": (d + timedelta(days=debut)).replace(hour=9, minute=0).strftime(FORMAT),
            "date_fin": (d + timedelta(days=fin)).replace(hour=17, minute=0).strftime(FORMAT),
            "mode": "HYBRIDE", "lieu": "Amphi A", "lien_visio": "https://meet.example.com/x",
            "capacite": "20", "action": "publier",
        }
        donnees.update(planning)
        return donnees

    def jour(self, n):
        return ((timezone.localtime() + timedelta(days=5 + n)).date()).isoformat()

    def test_les_deux_refuse(self):
        rep = self.client.post(reverse("evenements:creer"), self.donnees(0, 1, **{
            f"jour_{self.jour(0)}": "LES_DEUX", f"jour_{self.jour(1)}": "EN_LIGNE",
        }))
        self.assertIn("planning_hybride", rep.context["form"].errors)
        self.assertFalse(Evenement.objects.exists())

    def test_un_seul_jour_refuse(self):
        rep = self.client.post(reverse("evenements:creer"), self.donnees(0, 0, **{
            f"jour_{self.jour(0)}": "PRESENTIEL",
        }))
        self.assertIn("seule journée", str(rep.context["form"].errors["mode"]))
        self.assertFalse(Evenement.objects.exists())

    def test_deux_jours_un_de_chaque(self):
        self.client.post(reverse("evenements:creer"), self.donnees(0, 1, **{
            f"jour_{self.jour(0)}": "PRESENTIEL", f"jour_{self.jour(1)}": "EN_LIGNE",
        }))
        evt = Evenement.objects.get()
        self.assertTrue(evt.est_publie)
        self.assertEqual([j["libelle"] for j in evt.programme_hybride], ["Présentiel", "En ligne"])

    def test_formulaire_sans_option_les_deux(self):
        rep = self.client.get(reverse("evenements:creer"))
        self.assertNotContains(rep, "LES_DEUX")
        self.assertNotContains(rep, "Présentiel + en ligne")


# ----------------------------------------------------------------------
# EV-07 : liste d'attente intelligente
# ----------------------------------------------------------------------
from . import inscriptions as svc  # noqa: E402


class ListeAttenteTests(BaseEvenementTest):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.users = [
            User.objects.create_user(
                email=f"u{i}@dochub.test", password=cls.mdp, first_name=f"U{i}", last_name="Test",
            )
            for i in range(5)
        ]

    def evt(self, capacite=1, **kw):
        return creer_evenement(capacite=capacite, **kw)

    def statut(self, evt, user):
        return Participation.objects.get(evenement=evt, utilisateur=user).statut

    # --- Inscription ---
    def test_complet_place_en_liste_attente_dans_l_ordre(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        self.assertEqual(svc.inscrire(evt.pk, a).statut, S.CONFIRMEE)
        pb = svc.inscrire(evt.pk, b)
        pc = svc.inscrire(evt.pk, c)
        self.assertEqual((pb.statut, pc.statut), (S.LISTE_ATTENTE, S.LISTE_ATTENTE))
        self.assertEqual((pb.position_attente, pc.position_attente), (1, 2))
        self.assertTrue(Notification.objects.filter(destinataire=b, type=Notification.Type.LISTE_ATTENTE).exists())

    def test_double_demande_refusee(self):
        evt = self.evt(capacite=1)
        svc.inscrire(evt.pk, self.users[0])
        svc.inscrire(evt.pk, self.users[1])
        with self.assertRaises(svc.InscriptionImpossible):
            svc.inscrire(evt.pk, self.users[1])

    def test_admin_refuse(self):
        with self.assertRaises(svc.InscriptionImpossible):
            svc.inscrire(self.evt().pk, self.admin)

    # --- Promotion ---
    def test_desinscription_propose_la_place_au_premier(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        svc.desinscrire(evt.pk, a)
        self.assertEqual(self.statut(evt, a), S.ANNULEE)
        self.assertEqual(self.statut(evt, b), S.PROPOSEE)
        self.assertEqual(self.statut(evt, c), S.LISTE_ATTENTE)
        pb = Participation.objects.get(evenement=evt, utilisateur=b)
        delai = pb.expiration_proposition - timezone.now()
        self.assertTrue(timedelta(hours=23, minutes=59) < delai <= timedelta(hours=24))
        self.assertTrue(Notification.objects.filter(destinataire=b, type=Notification.Type.PLACE_PROPOSEE).exists())
        # c passe 1er de la file
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=c).position_attente, 1)

    def test_place_proposee_compte_comme_prise(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        svc.inscrire(evt.pk, a)
        svc.inscrire(evt.pk, b)
        svc.desinscrire(evt.pk, a)            # b : PROPOSEE
        pd = svc.inscrire(evt.pk, c)          # nouvel arrivant : pas de place libre
        self.assertEqual(pd.statut, S.LISTE_ATTENTE)
        evt.refresh_from_db()
        self.assertTrue(evt.est_complet)

    def test_confirmer(self):
        evt = self.evt(capacite=1)
        a, b = self.users[:2]
        svc.inscrire(evt.pk, a)
        svc.inscrire(evt.pk, b)
        svc.desinscrire(evt.pk, a)
        svc.confirmer(evt.pk, b)
        self.assertEqual(self.statut(evt, b), S.CONFIRMEE)
        self.assertIsNone(Participation.objects.get(evenement=evt, utilisateur=b).expiration_proposition)

    def test_refuser_passe_au_suivant(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        svc.desinscrire(evt.pk, a)
        svc.refuser(evt.pk, b)
        self.assertEqual(self.statut(evt, b), S.ANNULEE)
        self.assertEqual(self.statut(evt, c), S.PROPOSEE)

    def test_expiration_passe_au_suivant(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        svc.desinscrire(evt.pk, a)
        nb = svc.expirer_propositions(maintenant=timezone.now() + timedelta(hours=25))
        self.assertEqual(nb, 1)
        self.assertEqual(self.statut(evt, b), S.ANNULEE)
        self.assertEqual(self.statut(evt, c), S.PROPOSEE)
        self.assertTrue(Notification.objects.filter(destinataire=b, type=Notification.Type.PLACE_EXPIREE).exists())
        with self.assertRaises(svc.InscriptionImpossible):
            svc.confirmer(evt.pk, b)

    def test_confirmation_apres_delai_refusee(self):
        evt = self.evt(capacite=1)
        a, b = self.users[:2]
        svc.inscrire(evt.pk, a)
        svc.inscrire(evt.pk, b)
        svc.desinscrire(evt.pk, a)
        Participation.objects.filter(utilisateur=b).update(expiration_proposition=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(svc.InscriptionImpossible):
            svc.confirmer(evt.pk, b)

    def test_expiration_au_plus_tard_au_debut(self):
        evt = self.evt(capacite=1, date_evenement=timezone.now() + timedelta(hours=5))
        a, b = self.users[:2]
        svc.inscrire(evt.pk, a)
        svc.inscrire(evt.pk, b)
        svc.desinscrire(evt.pk, a)
        p = Participation.objects.get(evenement=evt, utilisateur=b)
        self.assertEqual(p.expiration_proposition, evt.date_evenement)

    def test_augmentation_capacite_sert_la_file(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        Evenement.objects.filter(pk=evt.pk).update(capacite=3)
        self.assertEqual(svc.remplir_places(evt.pk), 2)
        self.assertEqual((self.statut(evt, b), self.statut(evt, c)), (S.PROPOSEE, S.PROPOSEE))

    def test_reinscription_apres_annulation_va_en_fin_de_file(self):
        evt = self.evt(capacite=1)
        a, b, c = self.users[:3]
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        svc.desinscrire(evt.pk, b)            # b quitte la file
        pb = svc.inscrire(evt.pk, b)          # et revient : derrière c
        self.assertEqual(pb.position_attente, 2)

    # --- Critères d'acceptation ---
    def test_jamais_plus_de_confirmes_que_la_capacite(self):
        evt = self.evt(capacite=2)
        for u in self.users:
            svc.inscrire(evt.pk, u)
        for u in self.users[:3]:
            try:
                svc.desinscrire(evt.pk, u)
            except svc.InscriptionImpossible:
                pass
            for p in Participation.objects.filter(evenement=evt, statut=S.PROPOSEE):
                svc.confirmer(evt.pk, p.utilisateur)
            occupees = Participation.objects.filter(
                evenement=evt, statut__in=[S.CONFIRMEE, S.PROPOSEE]).count()
            self.assertLessEqual(occupees, 2)

    def test_ordre_de_promotion_respecte_l_ordre_d_arrivee(self):
        evt = self.evt(capacite=1)
        for u in self.users:
            svc.inscrire(evt.pk, u)
        servis = []
        for _ in range(len(self.users) - 1):
            confirme = Participation.objects.get(evenement=evt, statut=S.CONFIRMEE)
            svc.desinscrire(evt.pk, confirme.utilisateur)
            propose = Participation.objects.get(evenement=evt, statut=S.PROPOSEE)
            servis.append(propose.utilisateur)
            svc.confirmer(evt.pk, propose.utilisateur)
        self.assertEqual(servis, self.users[1:])

    # --- Pages ---
    def test_page_detail_liste_attente_et_confirmation(self):
        evt = self.evt(capacite=1)
        a, b = self.users[:2]
        svc.inscrire(evt.pk, a)
        self.client.force_login(b)
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "Rejoindre la liste d")
        toast = self.client.post(reverse("evenements:inscription", args=[evt.pk]), follow=True)
        self.assertContains(toast, 'class="ih-toast info notif"')
        self.assertContains(toast, "1re sur la liste d&#x27;attente")
        self.assertContains(toast, f'href="{reverse("evenements:notifications")}">Mes notifications</a>')
        self.assertContains(toast, "js/toasts.js")
        self.assertContains(self.client.get(reverse("evenements:notifications")), "Liste d")
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "Liste d'attente · 1re")
        svc.desinscrire(evt.pk, a)
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, "Confirmer ma place")
        self.client.post(reverse("evenements:confirmer_place", args=[evt.pk]))
        self.assertEqual(self.statut(evt, b), S.CONFIRMEE)

    def test_page_participants_admin_affiche_la_file(self):
        evt = self.evt(capacite=1)
        for u in self.users[:3]:
            svc.inscrire(evt.pk, u)
        self.connecter(self.admin)
        rep = self.client.get(reverse("evenements:participants", args=[evt.pk]))
        self.assertEqual(len(rep.context["attente"]), 2)
        self.assertContains(rep, "u2@dochub.test")

    def test_rappels_uniquement_aux_confirmes(self):
        evt = self.evt(capacite=1, date_evenement=timezone.now() + timedelta(hours=10))
        svc.inscrire(evt.pk, self.users[0])
        svc.inscrire(evt.pk, self.users[1])
        self.assertEqual(services.envoyer_rappels()["j1"], 1)

    def test_exports_avec_liste_attente(self):
        evt = self.evt(capacite=1)
        for u in self.users[:3]:
            svc.inscrire(evt.pk, u)
        self.connecter(self.admin)
        csv_ = self.client.get(reverse("evenements:export_participants", args=[evt.pk, "csv"]))
        lignes = list(csv.reader(io.StringIO(csv_.content.decode("utf-8-sig"))))
        self.assertEqual(len(lignes), 2)                      # en-tête + 1 confirmé
        xlsx = self.client.get(reverse("evenements:export_participants", args=[evt.pk, "xlsx"]))
        self.assertEqual(xlsx.status_code, 200)
        from openpyxl import load_workbook
        classeur = load_workbook(io.BytesIO(xlsx.content))
        self.assertEqual(classeur.sheetnames, ["Participants", "Liste d'attente"])
        pdf = self.client.get(reverse("evenements:export_participants", args=[evt.pk, "pdf"]))
        self.assertTrue(pdf.content.startswith(b"%PDF"))


S = Participation.Statut


# ----------------------------------------------------------------------
# Verrous compatibles Oracle (select_for_update sans LIMIT / OFFSET)
# ----------------------------------------------------------------------
class VerrouOracleTests(BaseEvenementTest):
    """Reproduit la règle d'Oracle : select_for_update() + LIMIT est refusé
    (NotSupportedError « LIMIT/OFFSET is not supported with select_for_update »)."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.users = [
            User.objects.create_user(email=f"v{i}@dochub.test", password=cls.mdp, first_name=f"V{i}", last_name="Test")
            for i in range(3)
        ]

    def comme_oracle(self):
        from unittest import mock

        from django.db import connection
        return [
            mock.patch.object(connection.features, "has_select_for_update", True),
            mock.patch.object(connection.features, "supports_select_for_update_with_limit", False),
            mock.patch.object(connection.ops, "for_update_sql", return_value=""),
        ]

    def executer(self, fonction, *args):
        patchs = self.comme_oracle()
        for p in patchs:
            p.start()
        try:
            return fonction(*args)
        finally:
            for p in reversed(patchs):
                p.stop()

    def test_desinscription_sans_erreur(self):
        evt = creer_evenement(capacite=1)
        a, b = self.users[:2]
        svc.inscrire(evt.pk, a)
        svc.inscrire(evt.pk, b)
        self.assertEqual(self.executer(svc.desinscrire, evt.pk, a), S.CONFIRMEE)
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=a).statut, S.ANNULEE)
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=b).statut, S.PROPOSEE)

    def test_confirmer_et_refuser_sans_erreur(self):
        evt = creer_evenement(capacite=1)
        a, b, c = self.users
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        self.executer(svc.desinscrire, evt.pk, a)
        self.executer(svc.confirmer, evt.pk, b)
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=b).statut, S.CONFIRMEE)
        self.executer(svc.desinscrire, evt.pk, b)
        self.executer(svc.refuser, evt.pk, c)
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=c).statut, S.ANNULEE)

    def test_expiration_sans_erreur(self):
        evt = creer_evenement(capacite=1)
        a, b, c = self.users
        for u in (a, b, c):
            svc.inscrire(evt.pk, u)
        self.executer(svc.desinscrire, evt.pk, a)
        self.assertEqual(self.executer(svc.expirer_propositions, timezone.now() + timedelta(days=2)), 1)
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=c).statut, S.PROPOSEE)

    def test_page_desinscription(self):
        evt = creer_evenement()
        svc.inscrire(evt.pk, self.alice)
        self.connecter(self.alice)
        rep = self.executer(self.client.post, reverse("evenements:desinscription", args=[evt.pk]))
        self.assertRedirects(rep, reverse("evenements:detail", args=[evt.pk]))
        self.assertEqual(Participation.objects.get(evenement=evt, utilisateur=self.alice).statut, S.ANNULEE)


# ----------------------------------------------------------------------
# Fenêtre de confirmation (plus aucun confirm() du navigateur)
# ----------------------------------------------------------------------
class FenetreConfirmationTests(BaseEvenementTest):
    def test_desinscription_utilise_la_fenetre(self):
        evt = creer_evenement(titre="Conférence IA générative")
        Participation.objects.create(evenement=evt, utilisateur=self.alice)
        self.connecter(self.alice)
        rep = self.client.get(reverse("evenements:detail", args=[evt.pk]))
        self.assertContains(rep, 'data-confirm-titre="Annuler votre inscription ?"')
        self.assertContains(rep, 'data-confirm-cible="Conférence IA générative"')
        self.assertNotContains(rep, "return confirm(")


# ----------------------------------------------------------------------
# Contrôle des dates : hybride impossible sur une seule journée
# ----------------------------------------------------------------------
class HybrideUneJourneeTests(BaseEvenementTest):
    def setUp(self):
        super().setUp()
        self.connecter(self.admin)

    def jour(self, n, heure=10):
        d = timezone.localtime() + timedelta(days=n)
        return d.replace(hour=heure, minute=0, second=0, microsecond=0).strftime(FORMAT)

    def complet(self, **kwargs):
        donnees = {
            "titre": "Atelier du matin", "categorie": Evenement.Categorie.ATELIER, "categorie_autre": "",
            "description": "Programme détaillé.", "date_evenement": self.jour(3, 9),
            "date_fin": self.jour(3, 12), "mode": Evenement.Mode.PRESENTIEL, "lieu": "Salle B12",
            "lien_visio": "", "capacite": "30", "action": "publier",
        }
        donnees.update(kwargs)
        return donnees

    def test_hybride_meme_jour_refuse_en_brouillon(self):
        rep = self.client.post(reverse("evenements:creer"), self.complet(
            mode="HYBRIDE", lien_visio="https://meet.example.com/x", action="brouillon"))
        self.assertIn("seule journée", str(rep.context["form"].errors["mode"]))
        self.assertFalse(Evenement.objects.exists())

    def test_hybride_meme_jour_refuse_a_la_publication(self):
        rep = self.client.post(reverse("evenements:creer"), self.complet(
            mode="HYBRIDE", lien_visio="https://meet.example.com/x"))
        self.assertIn("mode", rep.context["form"].errors)
        self.assertFalse(Evenement.objects.exists())

    def test_fin_avant_debut_le_meme_jour_refusee(self):
        rep = self.client.post(reverse("evenements:creer"), self.complet(
            date_evenement=self.jour(3, 10), date_fin=self.jour(3, 8)))
        self.assertIn("date_fin", rep.context["form"].errors)
        self.assertFalse(Evenement.objects.exists())

    def test_meme_jour_presentiel_ou_en_ligne_accepte(self):
        self.client.post(reverse("evenements:creer"), self.complet(titre="Matinée présentiel"))
        self.client.post(reverse("evenements:creer"), self.complet(
            titre="Matinée en ligne", mode="EN_LIGNE", lieu="", lien_visio="https://meet.example.com/y"))
        self.assertEqual(Evenement.objects.filter(statut=Evenement.Statut.PUBLIE).count(), 2)


# ----------------------------------------------------------------------
# Recherche et filtres de la page Événements
# ----------------------------------------------------------------------
class RechercheFiltresTests(BaseEvenementTest):
    def setUp(self):
        super().setUp()
        self.git = creer_evenement(titre="Atelier Git avancé", description="Branches et rebase",
                                   lieu="Salle B12", cree_par=self.admin)
        self.ia = creer_evenement(titre="Conférence IA", categorie=Evenement.Categorie.CONFERENCE,
                                  description="Modèles génératifs", lieu="Amphi A",
                                  mode=Evenement.Mode.EN_LIGNE, lien_visio="https://meet.example.com/ia")
        self.portes = creer_evenement(titre="Journée découverte", categorie=Evenement.Categorie.AUTRE,
                                      categorie_autre="Portes ouvertes", capacite=1)
        self.ceremonie = creer_evenement(titre="Remise des diplômes", categorie=Evenement.Categorie.AUTRE,
                                         categorie_autre="Cérémonie")
        self.passe = Evenement.objects.create(
            titre="Ancien meetup", categorie=Evenement.Categorie.SOCIAL, description="x", lieu="Cafétéria",
            date_evenement=timezone.now() - timedelta(days=10), date_fin=timezone.now() - timedelta(days=10, hours=-2),
            capacite=5, statut=Evenement.Statut.PUBLIE,
        )
        self.secret = creer_evenement(titre="Atelier secret", statut=Evenement.Statut.BROUILLON)
        Participation.objects.create(evenement=self.portes, utilisateur=self.bob)
        self.connecter(self.alice)

    def titres(self, query):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&" + query)
        self.assertEqual(rep.status_code, 200)
        return {e.titre for e in rep.context["evenements"]}

    def test_recherche_titre_description_lieu_organisateur(self):
        self.assertEqual(self.titres("q=rebase"), {"Atelier Git avancé"})
        self.assertEqual(self.titres("q=amphi"), {"Conférence IA"})
        self.assertEqual(self.titres("q=Admin"), {"Atelier Git avancé"})          # nom de l'organisateur
        self.assertEqual(self.titres("q=portes+ouvertes"), {"Journée découverte"})  # catégorie personnalisée

    def test_recherche_plusieurs_mots_et_categorie(self):
        self.assertEqual(self.titres("q=atelier+B12"), {"Atelier Git avancé"})
        self.assertEqual(self.titres("q=conference"), {"Conférence IA"})           # libellé sans accent

    def test_brouillon_jamais_trouve_par_un_utilisateur(self):
        self.assertNotIn("Atelier secret", self.titres("q=atelier"))
        rep = self.client.get(reverse("evenements:suggestions") + "?q=atelier")
        self.assertEqual([r["titre"] for r in rep.json()["resultats"]], ["Atelier Git avancé"])

    def test_suggestions(self):
        rep = self.client.get(reverse("evenements:suggestions") + "?q=IA")
        resultat = rep.json()["resultats"][0]
        self.assertEqual(resultat["titre"], "Conférence IA")
        self.assertEqual(resultat["url"], reverse("evenements:detail", args=[self.ia.pk]))
        self.assertEqual(self.client.get(reverse("evenements:suggestions") + "?q=a").json(), {"resultats": []})

    def test_categories_multiples_et_personnalisees(self):
        self.assertEqual(self.titres("categorie=ATELIER&categorie=CONFERENCE"),
                         {"Atelier Git avancé", "Conférence IA"})
        self.assertEqual(self.titres("perso=portes+ouvertes"), {"Journée découverte"})   # sans tenir compte de la casse
        self.assertEqual(self.titres("categorie=CONFERENCE&perso=Cérémonie"),
                         {"Conférence IA", "Remise des diplômes"})

    def test_puces_categories_personnalisees_depuis_la_base(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste")
        perso = {c["libelle"]: c["nombre"] for c in rep.context["categories_perso"]}
        self.assertEqual(perso, {"Cérémonie": 1, "Portes ouvertes": 1})
        self.assertNotIn("AUTRE", [c["code"] for c in rep.context["categories"]])
        self.assertContains(rep, "perso-")

    def test_mode_places_periode(self):
        self.assertEqual(self.titres("mode=EN_LIGNE"), {"Conférence IA"})
        self.assertEqual(self.titres("places=complet"), {"Journée découverte"})
        self.assertNotIn("Journée découverte", self.titres("places=dispo"))
        self.assertEqual(self.titres("periode=passes"), {"Ancien meetup"})
        self.assertNotIn("Ancien meetup", self.titres("periode=a_venir"))
        self.assertNotIn("Ancien meetup", self.titres("periode=semaine"))

    def test_mes_evenements(self):
        self.connecter(self.bob)
        self.assertEqual(self.titres("mes=1"), {"Journée découverte"})

    def test_tri(self):
        rep = self.client.get(reverse("evenements:liste") + "?vue=liste&tri=recent")
        dates = [e.date_evenement for e in rep.context["evenements"]]
        self.assertEqual(dates, sorted(dates, reverse=True))

    def test_filtres_gardes_dans_les_liens_du_calendrier(self):
        rep = self.client.get(reverse("evenements:liste") + "?q=git&mode=PRESENTIEL")
        self.assertEqual(rep.context["rq"], "&q=git&mode=PRESENTIEL")
        self.assertContains(rep, "Tout effacer")

    def test_admin_filtre_statut(self):
        self.connecter(self.admin)
        self.assertEqual(self.titres("statut=BROUILLON"), {"Atelier secret"})

    def test_valeurs_inconnues_ignorees(self):
        rep = self.client.get(reverse("evenements:liste") + "?mode=X&places=Y&periode=Z&tri=W&categorie=FOO")
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.context["r"].nb_actifs, 0)


# ----------------------------------------------------------------------
# EV-11 : avis et note après l'événement — EV-07 : compléments (Sprint 3)
# ----------------------------------------------------------------------
def utilisateur_avis(email, prenom="Prénom", nom="Nom", admin=False):
    return User.objects.create_user(
        email=email, password="MotDePasse-123", first_name=prenom, last_name=nom,
        role=User.Role.ADMIN if admin else User.Role.UTILISATEUR,
    )


def evenement_dates(debut, fin=None, statut=Evenement.Statut.PUBLIE, capacite=30, titre="Atelier Django"):
    """Création directe en base (sans clean()) : permet des dates passées."""
    return Evenement.objects.create(
        titre=titre, description="Description de test.", categorie=Evenement.Categorie.ATELIER,
        date_evenement=debut, date_fin=fin, mode=Evenement.Mode.PRESENTIEL, lieu="Salle B12",
        capacite=capacite, statut=statut,
    )


def messages_de(reponse):
    return [str(m) for m in get_messages(reponse.wsgi_request)]


class AvisEvenementTests(TestCase):
    """EV-11 — avis et note après l'événement."""

    def setUp(self):
        maintenant = timezone.now()
        self.admin = utilisateur_avis("admin@dochub.tn", "Sarra", "Ben Salah", admin=True)
        self.u1 = utilisateur_avis("u1@dochub.tn", "Yasmine", "Gharbi")
        self.u2 = utilisateur_avis("u2@dochub.tn", "Mehdi", "Jaziri")
        self.u3 = utilisateur_avis("u3@dochub.tn", "Ines", "Bouazizi")
        self.absent = utilisateur_avis("absent@dochub.tn", "Walid", "Hammami")
        self.attente = utilisateur_avis("attente@dochub.tn", "Nour", "Chaabane")
        # Événement terminé il y a 3 jours
        self.evt = evenement_dates(maintenant - timedelta(days=3, hours=3), maintenant - timedelta(days=3))
        self.p1 = Participation.objects.create(evenement=self.evt, utilisateur=self.u1, statut=S.CONFIRMEE, present=True)
        self.p2 = Participation.objects.create(evenement=self.evt, utilisateur=self.u2, statut=S.CONFIRMEE, present=True)
        self.p3 = Participation.objects.create(evenement=self.evt, utilisateur=self.u3, statut=S.CONFIRMEE, present=True)
        self.p_absent = Participation.objects.create(
            evenement=self.evt, utilisateur=self.absent, statut=S.CONFIRMEE, present=False,
        )
        self.p_attente = Participation.objects.create(
            evenement=self.evt, utilisateur=self.attente, statut=S.LISTE_ATTENTE,
        )
        self.url_detail = reverse("evenements:detail", args=[self.evt.pk])
        self.url_avis = reverse("evenements:avis_enregistrer", args=[self.evt.pk])
        self.url_suppr = reverse("evenements:avis_supprimer", args=[self.evt.pk])

    # ---------------- CA1 : absent ----------------
    def test_ca1_absent_ne_voit_pas_le_bloc_votre_avis(self):
        self.client.force_login(self.absent)
        reponse = self.client.get(self.url_detail)
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, "Avis des participants")
        self.assertNotContains(reponse, "Votre avis")
        self.assertNotContains(reponse, self.url_avis)

    def test_ca1_absent_refuse_par_url_directe(self):
        self.client.force_login(self.absent)
        reponse = self.client.post(self.url_avis, {"note": 5, "commentaire": "Super"})
        self.assertEqual(reponse.status_code, 302)
        self.assertFalse(AvisEvenement.objects.exists())
        self.assertIn("présence a été validée", " ".join(messages_de(reponse)))

    def test_ca1_liste_attente_refusee(self):
        with self.assertRaises(avis_service.AvisImpossible):
            avis_service.enregistrer_avis(self.evt.pk, self.attente, 4)
        self.assertFalse(AvisEvenement.objects.exists())

    def test_participant_present_voit_le_formulaire(self):
        self.client.force_login(self.u1)
        reponse = self.client.get(self.url_detail)
        self.assertContains(reponse, "Votre avis")
        self.assertContains(reponse, self.url_avis)
        self.assertContains(reponse, 'name="note"', count=5)

    # ---------------- CA2 : avant la fin ----------------
    def test_ca2_avis_impossible_avant_la_fin(self):
        maintenant = timezone.now()
        en_cours = evenement_dates(maintenant - timedelta(hours=1), maintenant + timedelta(hours=1), titre="En cours")
        Participation.objects.create(evenement=en_cours, utilisateur=self.u1, statut=S.CONFIRMEE, present=True)
        self.client.force_login(self.u1)
        reponse = self.client.post(reverse("evenements:avis_enregistrer", args=[en_cours.pk]), {"note": 4})
        self.assertEqual(reponse.status_code, 302)
        self.assertFalse(AvisEvenement.objects.exists())
        self.assertIn("après la fin", " ".join(messages_de(reponse)))
        # Le bloc d'avis n'est pas affiché tant que l'événement n'est pas terminé
        self.assertNotContains(self.client.get(reverse("evenements:detail", args=[en_cours.pk])), 'id="avis"')

    def test_ca2_sans_date_de_fin_la_date_de_debut_sert_de_fin(self):
        sans_fin = evenement_dates(timezone.now() - timedelta(hours=2), None, titre="Sans fin")
        Participation.objects.create(evenement=sans_fin, utilisateur=self.u1, statut=S.CONFIRMEE, present=True)
        avis, cree = avis_service.enregistrer_avis(sans_fin.pk, self.u1, 3)
        self.assertTrue(cree)
        self.assertEqual(avis.note, 3)

    # ---------------- CA3 : un seul avis ----------------
    def test_ca3_deuxieme_avis_met_a_jour_le_premier(self):
        self.client.force_login(self.u1)
        self.client.post(self.url_avis, {"note": 2, "commentaire": "Moyen"})
        reponse = self.client.post(self.url_avis, {"note": 5, "commentaire": "Finalement excellent"})
        self.assertEqual(AvisEvenement.objects.count(), 1)
        avis = AvisEvenement.objects.get()
        self.assertEqual((avis.note, avis.commentaire), (5, "Finalement excellent"))
        self.assertIn("Votre avis a été modifié.", messages_de(reponse))

    def test_ca3_contrainte_un_avis_par_participation(self):
        AvisEvenement.objects.create(participation=self.p1, note=4)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AvisEvenement.objects.create(participation=self.p1, note=2)

    # ---------------- CA4 : verrouillage après 7 jours ----------------
    def _avis_ancien(self, jours):
        avis = AvisEvenement.objects.create(participation=self.p1, note=3, commentaire="Ancien")
        AvisEvenement.objects.filter(pk=avis.pk).update(created_at=timezone.now() - timedelta(days=jours))
        return AvisEvenement.objects.get(pk=avis.pk)

    def test_ca4_modification_refusee_apres_7_jours(self):
        self._avis_ancien(8)
        self.client.force_login(self.u1)
        reponse = self.client.post(self.url_avis, {"note": 5})
        self.assertEqual(AvisEvenement.objects.get().note, 3)
        self.assertIn("7 jours", " ".join(messages_de(reponse)))

    def test_ca4_suppression_refusee_apres_7_jours(self):
        self._avis_ancien(8)
        self.client.force_login(self.u1)
        self.client.post(self.url_suppr)
        self.assertTrue(AvisEvenement.objects.exists())

    def test_ca4_avis_verrouille_affiche_sans_formulaire(self):
        self._avis_ancien(8)
        self.client.force_login(self.u1)
        reponse = self.client.get(self.url_detail)
        self.assertContains(reponse, "Votre avis")
        self.assertNotContains(reponse, self.url_avis)
        self.assertNotContains(reponse, self.url_suppr)

    def test_modification_et_suppression_possibles_pendant_7_jours(self):
        avis = self._avis_ancien(6)
        self.assertTrue(avis.modifiable)
        self.client.force_login(self.u1)
        reponse = self.client.get(self.url_detail)
        self.assertContains(reponse, "Modifiable jusqu")
        self.assertContains(reponse, self.url_suppr)
        self.client.post(self.url_avis, {"note": 4})
        self.assertEqual(AvisEvenement.objects.get().note, 4)
        reponse = self.client.post(self.url_suppr)
        self.assertFalse(AvisEvenement.objects.exists())
        self.assertIn("Votre avis a été supprimé.", messages_de(reponse))

    # ---------------- CA5 : invitation unique ----------------
    def _midi_aujourdhui(self):
        """Aujourd'hui 12:00 ; les participants de self.evt sont considérés déjà invités."""
        Participation.objects.filter(evenement=self.evt).update(invitation_avis_envoyee=True)
        jour = timezone.localdate()
        return timezone.make_aware(datetime.combine(jour, time(12, 0)))

    def test_ca5_invitation_envoyee_une_seule_fois(self):
        midi = self._midi_aujourdhui()
        hier = evenement_dates(midi - timedelta(hours=20), midi - timedelta(hours=17), titre="Hier")
        Participation.objects.create(evenement=hier, utilisateur=self.u1, statut=S.CONFIRMEE, present=True)
        Participation.objects.create(evenement=hier, utilisateur=self.absent, statut=S.CONFIRMEE, present=False)
        self.assertEqual(avis_service.envoyer_invitations_avis(midi), 1)
        self.assertEqual(avis_service.envoyer_invitations_avis(midi), 0)
        notifs = Notification.objects.filter(type=Notification.Type.AVIS_DEMANDE, evenement=hier)
        self.assertEqual(notifs.count(), 1)
        self.assertEqual(notifs.get().destinataire, self.u1)
        self.assertTrue(Participation.objects.get(evenement=hier, utilisateur=self.u1).invitation_avis_envoyee)

    def test_ca5_commande_envoyer_rappels_lancee_deux_fois(self):
        maintenant = timezone.now()
        evt = evenement_dates(maintenant - timedelta(days=2, hours=2), maintenant - timedelta(days=2), titre="Avant-hier")
        Participation.objects.create(evenement=evt, utilisateur=self.u2, statut=S.CONFIRMEE, present=True)
        sortie = StringIO()
        call_command("envoyer_rappels", stdout=sortie)
        call_command("envoyer_rappels", stdout=sortie)
        self.assertEqual(
            Notification.objects.filter(type=Notification.Type.AVIS_DEMANDE, destinataire=self.u2, evenement=evt).count(), 1
        )
        self.assertIn("invitations à donner un avis", sortie.getvalue())

    def test_invitation_pas_le_jour_meme(self):
        midi = self._midi_aujourdhui()
        matin = evenement_dates(midi - timedelta(hours=4), midi - timedelta(hours=2), titre="Ce matin")
        Participation.objects.create(evenement=matin, utilisateur=self.u1, statut=S.CONFIRMEE, present=True)
        self.assertEqual(avis_service.envoyer_invitations_avis(midi), 0)
        # Le lendemain, elle part
        self.assertEqual(avis_service.envoyer_invitations_avis(midi + timedelta(days=1)), 1)

    def test_invitation_ni_annule_ni_deja_note(self):
        midi = timezone.make_aware(datetime.combine(timezone.localdate(), time(12, 0)))
        annule = evenement_dates(midi - timedelta(days=2), midi - timedelta(days=2) + timedelta(hours=2),
                                 statut=Evenement.Statut.ANNULE, titre="Annulé")
        Participation.objects.create(evenement=annule, utilisateur=self.u1, statut=S.CONFIRMEE, present=True)
        AvisEvenement.objects.create(participation=self.p1, note=5)   # u1 a déjà noté self.evt
        envoyees = avis_service.envoyer_invitations_avis(midi)
        destinataires = set(
            Notification.objects.filter(type=Notification.Type.AVIS_DEMANDE).values_list("destinataire__email", flat=True)
        )
        self.assertNotIn("u1@dochub.tn", destinataires)
        self.assertEqual(envoyees, 2)  # u2 et u3 (présents sur self.evt, sans avis)

    def test_invitation_ouvre_le_bloc_avis(self):
        notif = Notification.objects.create(
            destinataire=self.u1, evenement=self.evt, type=Notification.Type.AVIS_DEMANDE,
            titre="Donnez votre avis", message="…",
        )
        self.client.force_login(self.u1)
        reponse = self.client.post(reverse("evenements:notification_ouvrir", args=[notif.pk]))
        self.assertRedirects(reponse, self.url_detail + "#avis", fetch_redirect_response=False)

    # ---------------- CA6 : moyenne ----------------
    def test_ca6_moyenne_5_4_4(self):
        for p, note in ((self.p1, 5), (self.p2, 4), (self.p3, 4)):
            AvisEvenement.objects.create(participation=p, note=note)
        stats = avis_service.statistiques(self.evt)
        self.assertEqual(stats["moyenne"], Decimal("4.3"))
        self.assertEqual(stats["nb"], 3)
        self.assertEqual([r["nb"] for r in stats["repartition"]], [1, 2, 0, 0, 0])
        self.client.force_login(self.absent)
        reponse = self.client.get(self.url_detail)
        self.assertContains(reponse, "4,3 / 5")
        self.assertContains(reponse, "3 avis")

    def test_arrondi_a_une_decimale(self):
        u4 = utilisateur_avis("u4@dochub.tn", "Hamza", "Mansouri")
        p4 = Participation.objects.create(evenement=self.evt, utilisateur=u4, statut=S.CONFIRMEE, present=True)
        for p, note in ((self.p1, 5), (self.p2, 5), (self.p3, 4), (p4, 3)):   # 4,25 -> 4,3
            AvisEvenement.objects.create(participation=p, note=note)
        self.assertEqual(avis_service.statistiques(self.evt)["moyenne"], Decimal("4.3"))

    def test_pas_de_moyenne_sans_avis(self):
        stats = avis_service.statistiques(self.evt)
        self.assertIsNone(stats["moyenne"])
        self.assertEqual(stats["nb"], 0)
        self.client.force_login(self.u1)
        self.assertContains(self.client.get(self.url_detail), "Aucun avis pour le moment.")

    def test_avec_notes_correspond_aux_proprietes(self):
        for p, note in ((self.p1, 5), (self.p2, 4), (self.p3, 4)):
            AvisEvenement.objects.create(participation=p, note=note)
        annote = avec_notes(Evenement.objects.filter(pk=self.evt.pk)).get()
        self.assertEqual(annote.avis_nb, 3)
        self.assertEqual(annote.note_moyenne, Decimal("4.3"))
        self.assertEqual(Evenement.objects.get(pk=self.evt.pk).note_moyenne, Decimal("4.3"))

    def test_liste_des_avis_prenom_et_initiale(self):
        AvisEvenement.objects.create(participation=self.p1, note=5, commentaire="Très clair et concret.")
        self.client.force_login(self.u2)
        reponse = self.client.get(self.url_detail)
        self.assertContains(reponse, "Yasmine G.")
        self.assertContains(reponse, "Très clair et concret.")
        self.assertNotContains(reponse, "Gharbi")

    # ---------------- CA7 : administrateur et brouillon ----------------
    def test_ca7_administrateur_ne_peut_pas_donner_d_avis(self):
        self.client.force_login(self.admin)
        reponse = self.client.post(self.url_avis, {"note": 5})
        self.assertFalse(AvisEvenement.objects.exists())
        self.assertIn("administrateur", " ".join(messages_de(reponse)))
        detail = self.client.get(self.url_detail)
        self.assertContains(detail, "Avis des participants")
        self.assertNotContains(detail, "Votre avis")

    def test_ca7_utilisateur_ne_voit_jamais_les_avis_d_un_brouillon(self):
        brouillon = evenement_dates(timezone.now() - timedelta(days=2), timezone.now() - timedelta(days=1),
                                    statut=Evenement.Statut.BROUILLON, titre="Brouillon")
        self.client.force_login(self.u1)
        self.assertEqual(self.client.get(reverse("evenements:detail", args=[brouillon.pk])).status_code, 404)
        reponse = self.client.post(reverse("evenements:avis_enregistrer", args=[brouillon.pk]), {"note": 4})
        self.assertEqual(reponse.status_code, 404)
        self.assertFalse(avis_service.contexte_fiche(brouillon, self.u1)["visible"])

    def test_evenement_annule_refuse_et_bloc_masque(self):
        self.evt.statut = Evenement.Statut.ANNULE
        self.evt.save(update_fields=["statut"])
        with self.assertRaises(avis_service.AvisImpossible):
            avis_service.enregistrer_avis(self.evt.pk, self.u1, 5)
        self.client.force_login(self.u1)
        self.assertNotContains(self.client.get(self.url_detail), 'id="avis"')

    # ---------------- Validation de la saisie ----------------
    def test_note_obligatoire_et_comprise_entre_1_et_5(self):
        self.client.force_login(self.u1)
        for donnees in ({}, {"note": 0}, {"note": 6}, {"note": "abc"}):
            reponse = self.client.post(self.url_avis, donnees)
            self.assertIn("Choisissez une note de 1 à 5 étoiles.", messages_de(reponse))
        self.assertFalse(AvisEvenement.objects.exists())

    def test_commentaire_limite_a_1000_caracteres(self):
        self.client.force_login(self.u1)
        self.client.post(self.url_avis, {"note": 4, "commentaire": "x" * 1001})
        self.assertFalse(AvisEvenement.objects.exists())
        self.client.post(self.url_avis, {"note": 4, "commentaire": "x" * 1000})
        self.assertEqual(len(AvisEvenement.objects.get().commentaire), 1000)

    def test_actions_en_post_uniquement(self):
        self.client.force_login(self.u1)
        self.assertEqual(self.client.get(self.url_avis).status_code, 405)
        self.assertEqual(self.client.get(self.url_suppr).status_code, 405)

    def test_non_connecte_redirige_vers_la_connexion(self):
        reponse = self.client.post(self.url_avis, {"note": 5})
        self.assertEqual(reponse.status_code, 302)
        self.assertFalse(AvisEvenement.objects.exists())

    # ---------------- Écrans ----------------
    def test_mes_inscriptions_badges_donner_avis_puis_note(self):
        self.client.force_login(self.u1)
        url = reverse("evenements:mes_inscriptions")
        self.assertContains(self.client.get(url), "Donner mon avis")
        AvisEvenement.objects.create(participation=self.p1, note=4)
        reponse = self.client.get(url)
        self.assertContains(reponse, "★ 4/5")
        self.assertNotContains(reponse, "Donner mon avis")

    def test_mes_inscriptions_absent_sans_badge(self):
        self.client.force_login(self.absent)
        self.assertNotContains(self.client.get(reverse("evenements:mes_inscriptions")), "Donner mon avis")

    def test_gestion_affiche_la_note_moyenne(self):
        for p, note in ((self.p1, 5), (self.p2, 4), (self.p3, 4)):
            AvisEvenement.objects.create(participation=p, note=note)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("evenements:gestion")), "★ 4,3 · 3 avis")

    def test_participants_indicateur_et_colonne_avis(self):
        AvisEvenement.objects.create(participation=self.p1, note=5)
        AvisEvenement.objects.create(participation=self.p2, note=4)
        self.client.force_login(self.admin)
        reponse = self.client.get(reverse("evenements:participants", args=[self.evt.pk]))
        self.assertContains(reponse, "Note moyenne")
        self.assertContains(reponse, "4,5 / 5")
        self.assertContains(reponse, "<th>Avis</th>", html=False)
        self.assertContains(reponse, "★★★★★")

    def test_filtres_d_affichage(self):
        self.assertEqual(note_fr(Decimal("4.3")), "4,3")
        self.assertEqual(note_fr(None), "")
        self.assertEqual(etoiles(Decimal("4.3")), "★★★★☆")
        self.assertEqual(etoiles(4.5), "★★★★★")
        self.assertEqual(etoiles(None), "☆☆☆☆☆")


class ListeAttenteComplementTests(TestCase):
    """EV-07 — compléments (position « 3e sur 5 », compte à rebours) et critères du document d'idées."""

    def setUp(self):
        self.utilisateurs = [utilisateur_avis(f"p{i}@dochub.tn", f"P{i}", f"N{i}") for i in range(6)]
        self.evt = evenement_dates(timezone.now() + timedelta(days=5), timezone.now() + timedelta(days=5, hours=2),
                                   capacite=2, titre="Atelier complet")

    def _remplir(self):
        """2 inscrits confirmés, puis 4 personnes en liste d'attente (ordre d'arrivée)."""
        return [inscriptions.inscrire(self.evt.pk, u) for u in self.utilisateurs]

    def test_position_avec_le_total(self):
        participations = self._remplir()
        troisieme = Participation.objects.get(pk=participations[4].pk)
        self.assertEqual((troisieme.position_attente, troisieme.total_attente), (3, 4))
        self.client.force_login(self.utilisateurs[4])
        self.assertContains(self.client.get(reverse("evenements:detail", args=[self.evt.pk])), "3e sur 4")

    def test_total_attente_vide_hors_liste(self):
        participations = self._remplir()
        self.assertIsNone(Participation.objects.get(pk=participations[0].pk).total_attente)

    def test_compte_a_rebours_de_la_place_proposee(self):
        self._remplir()
        inscriptions.desinscrire(self.evt.pk, self.utilisateurs[0])
        proposee = Participation.objects.get(evenement=self.evt, utilisateur=self.utilisateurs[2])
        self.assertEqual(proposee.statut, S.PROPOSEE)
        self.client.force_login(self.utilisateurs[2])
        reponse = self.client.get(reverse("evenements:detail", args=[self.evt.pk]))
        self.assertContains(reponse, "data-echeance=")
        self.assertContains(reponse, "ev-compte-rebours")
        self.assertRegex(jusqua(proposee.expiration_proposition), r"^2[34] h \d\d min$")

    def test_compte_a_rebours_passe(self):
        self.assertEqual(jusqua(timezone.now() - timedelta(minutes=1)), "")
        self.assertEqual(jusqua(timezone.now() + timedelta(minutes=30, seconds=5)), "30 min")
        self.assertEqual(jusqua(None), "")

    def test_capacite_jamais_depassee(self):
        self._remplir()
        inscriptions.desinscrire(self.evt.pk, self.utilisateurs[0])
        inscriptions.desinscrire(self.evt.pk, self.utilisateurs[1])
        occupees = self.evt.participations.filter(statut__in=[S.CONFIRMEE, S.PROPOSEE]).count()
        self.assertLessEqual(occupees, self.evt.capacite)
        self.assertEqual(self.evt.participations.filter(statut=S.CONFIRMEE).count(), 0)
        self.assertEqual(self.evt.participations.filter(statut=S.PROPOSEE).count(), 2)

    def test_promotion_dans_l_ordre_d_arrivee(self):
        self._remplir()
        inscriptions.desinscrire(self.evt.pk, self.utilisateurs[0])
        promue = Participation.objects.get(evenement=self.evt, statut=S.PROPOSEE)
        self.assertEqual(promue.utilisateur, self.utilisateurs[2])   # 1re arrivée dans la file
        # Expiration : la place passe à la suivante (3e arrivée)
        inscriptions.expirer_propositions(timezone.now() + timedelta(hours=25))
        self.assertEqual(
            Participation.objects.get(evenement=self.evt, statut=S.PROPOSEE).utilisateur, self.utilisateurs[3]
        )