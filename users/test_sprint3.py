"""Tests du Sprint 3 : US-42 (journal de sécurité) et US-23 (matrice des permissions)."""
from datetime import timedelta

import pyotp
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from statistiques.models import Activite

from . import double_auth
from .models import JournalSecurite
from .testing import NEW_PASSWORD, PASSWORD, make_email, make_name, make_user

User = get_user_model()

LOGIN = reverse("users:login")
PARAMETRES = reverse("users:parametres")
SECURITY_LOG = reverse("users:security_log")


class JournalSecuriteTests(TestCase):
    def setUp(self):
        self.admin = make_user(email=make_email("admin"), role=User.Role.ADMIN)
        self.user = make_user(email=make_email("user"), role=User.Role.UTILISATEUR)

    def test_acces_reserve_administrateur(self):
        self.assertRedirects(self.client.get(SECURITY_LOG), f"{LOGIN}?next={SECURITY_LOG}")
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(SECURITY_LOG).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(SECURITY_LOG).status_code, 200)

    def test_echec_connexion_journalise_sans_mot_de_passe(self):
        mauvais_mdp = PASSWORD + "-faux"
        self.client.post(LOGIN, {"username": self.user.email, "password": mauvais_mdp})
        entree = JournalSecurite.objects.filter(action=JournalSecurite.Action.CONNEXION_ECHOUEE).first()
        self.assertIsNotNone(entree)
        self.assertEqual(entree.utilisateur, self.user)
        self.assertEqual(entree.email_cible, self.user.email)
        self.assertNotIn(mauvais_mdp, entree.details)
        self.assertNotIn(mauvais_mdp, entree.email_cible)

    def test_connexion_reussie_reutilise_statistiques_sans_doublon(self):
        self.client.post(LOGIN, {"username": self.user.email, "password": PASSWORD})
        self.assertEqual(Activite.objects.filter(type=Activite.Type.CONNEXION, utilisateur=self.user).count(), 1)
        self.assertEqual(
            JournalSecurite.objects.filter(action=JournalSecurite.Action.CONNEXION_REUSSIE).count(),
            0,
        )
        self.client.force_login(self.admin)
        reponse = self.client.get(SECURITY_LOG, {"action": JournalSecurite.Action.CONNEXION_REUSSIE})
        self.assertContains(reponse, self.user.email)

    def test_changements_sensibles_utilisateur_journalises(self):
        self.client.force_login(self.user)

        # Changement d'e-mail
        nouvel_email = make_email("nouveau")
        self.client.post(PARAMETRES, {"section": "email", "email": nouvel_email, "mot_de_passe": PASSWORD})
        self.assertTrue(
            JournalSecurite.objects.filter(action=JournalSecurite.Action.EMAIL_MODIFIE, utilisateur=self.user).exists()
        )

        # Changement de mot de passe
        self.client.post(PARAMETRES, {
            "section": "mot_de_passe",
            "old_password": PASSWORD,
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        })
        mdp_log = JournalSecurite.objects.filter(
            action=JournalSecurite.Action.MOT_DE_PASSE_MODIFIE, utilisateur=self.user
        ).first()
        self.assertIsNotNone(mdp_log)
        self.assertNotIn(NEW_PASSWORD, mdp_log.details)
        self.assertNotIn(PASSWORD, mdp_log.details)

        # Activation puis désactivation 2FA
        secret = double_auth.nouveau_secret()
        self.client.post(PARAMETRES, {"section": "double_auth_demarrer"})
        session = self.client.session
        session["double_auth_secret"] = secret
        session.save()
        code = pyotp.TOTP(secret).now()
        self.client.post(PARAMETRES, {"section": "double_auth_activer", "code": code})
        act_log = JournalSecurite.objects.filter(
            action=JournalSecurite.Action.DOUBLE_AUTH_ACTIVEE, utilisateur=self.user
        ).first()
        self.assertIsNotNone(act_log)
        self.assertNotIn(secret, act_log.details)

        self.user.refresh_from_db()
        code2 = pyotp.TOTP(secret).now()
        if code2 == code:
            code2 = pyotp.TOTP(secret).at(timezone.now() + timedelta(seconds=30))
        self.client.post(PARAMETRES, {"section": "double_auth_desactiver", "code": code2, "mot_de_passe": NEW_PASSWORD})
        self.assertTrue(
            JournalSecurite.objects.filter(
                action=JournalSecurite.Action.DOUBLE_AUTH_DESACTIVEE, utilisateur=self.user
            ).exists()
        )
        self.assertGreaterEqual(len(mail.outbox), 1)

    def test_actions_admin_journalisees_et_filtres(self):
        self.client.force_login(self.admin)

        # Création d'un compte par l'admin
        cible_email = make_email("cible")
        self.client.post(reverse("users:user_create"), {
            "first_name": make_name(),
            "last_name": make_name(),
            "email": cible_email,
            "role": User.Role.UTILISATEUR,
            "statut": User.Statut.OUVERT,
        })
        cible = User.objects.get(email=cible_email)
        self.assertTrue(
            JournalSecurite.objects.filter(
                action=JournalSecurite.Action.ACTION_ADMIN, utilisateur=cible, auteur=self.admin
            ).exists()
        )

        # Action groupée : bloquer
        self.client.post(reverse("users:user_list"), {"action": "bloquer", "comptes": [cible.pk]})
        self.assertTrue(
            JournalSecurite.objects.filter(
                action=JournalSecurite.Action.ACTION_ADMIN, utilisateur=cible, details__icontains="Bloquer"
            ).exists()
        )

        # Filtres par compte, action et période
        aujourd_hui = timezone.localdate().isoformat()
        resp = self.client.get(SECURITY_LOG, {
            "utilisateur": cible.pk,
            "action": JournalSecurite.Action.ACTION_ADMIN,
            "date_debut": aujourd_hui,
            "date_fin": aujourd_hui,
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, cible_email)

        demain = (timezone.localdate() + timedelta(days=1)).isoformat()
        resp_vide = self.client.get(SECURITY_LOG, {"date_debut": demain})
        self.assertContains(resp_vide, "Aucun événement enregistré")

    def test_export_csv_et_protection_formules(self):
        JournalSecurite.objects.create(
            action=JournalSecurite.Action.CONNEXION_ECHOUEE,
            utilisateur=self.user,
            email_cible=self.user.email,
            details="=SUM(A1:A2)",
        )
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("users:security_log_export")).status_code, 403)

        self.client.force_login(self.admin)
        resp = self.client.get(reverse("users:security_log_export"), {"action": JournalSecurite.Action.CONNEXION_ECHOUEE})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp["Content-Type"])
        contenu = resp.content.decode("utf-8-sig")
        self.assertIn(self.user.email, contenu)
        self.assertIn("'=SUM(A1:A2)", contenu)

    def test_alerte_bruteforce_et_analyste_ia(self):
        for _ in range(5):
            JournalSecurite.objects.create(
                action=JournalSecurite.Action.CONNEXION_ECHOUEE,
                utilisateur=self.user,
                email_cible=self.user.email,
                adresse_ip="192.0.2.10",
            )
        self.client.force_login(self.admin)
        resp = self.client.get(SECURITY_LOG, {"analyser": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Alerte brute-force")
        self.assertContains(resp, "Analyste Sécurité IA")
        self.assertContains(resp, "192.0.2.10")

    def test_copilote_audit_langage_naturel(self):
        JournalSecurite.objects.create(
            action=JournalSecurite.Action.CONNEXION_ECHOUEE,
            utilisateur=self.user,
            email_cible=self.user.email,
        )
        self.client.force_login(self.admin)
        resp = self.client.get(SECURITY_LOG, {"copilot_q": "échecs de connexion aujourd'hui"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Filtres appliqués")
        self.assertContains(resp, self.user.email)

    def test_score_securite_et_deconnexion_autres_sessions(self):
        from django.test import Client

        autre_client = Client()
        autre_client.force_login(self.user)
        autre_session_key = autre_client.session.session_key

        tiers_client = Client()
        tiers_client.force_login(self.admin)
        tiers_session_key = tiers_client.session.session_key

        self.client.force_login(self.user)
        resp_param = self.client.get(PARAMETRES)
        self.assertEqual(resp_param.status_code, 200)
        self.assertContains(resp_param, "Santé sécurité du compte")
        self.assertContains(resp_param, "Appareils connectés")

        resp_deco = self.client.post(reverse("users:deconnecter_sessions"), follow=True)
        self.assertEqual(resp_deco.status_code, 200)
        self.assertTrue(
            JournalSecurite.objects.filter(
                action=JournalSecurite.Action.SESSIONS_DECONNECTEES, utilisateur=self.user
            ).exists()
        )
        from django.contrib.sessions.models import Session
        self.assertFalse(Session.objects.filter(session_key=autre_session_key).exists())
        self.assertTrue(Session.objects.filter(session_key=tiers_session_key).exists())


class PermissionsCrossModuleTests(TestCase):
    """US-23 : vérifie que les routes d'administration des modules appliquent la matrice des droits."""

    ADMIN_URLS = [
        reverse("users:security_log"),
        reverse("evenements:gestion"),
        reverse("actualites:gestion_liste"),
        reverse("DocumentApp:gestion"),
        reverse("statistiques:compteurs"),
    ]

    def setUp(self):
        self.user = make_user(email=make_email("std"), role=User.Role.UTILISATEUR)
        self.admin = make_user(email=make_email("adm"), role=User.Role.ADMIN)

    def test_anonyme_redirige_vers_connexion(self):
        for url in self.ADMIN_URLS:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 302)
                self.assertIn(LOGIN, resp["Location"])

    def test_utilisateur_standard_refuse_sur_routes_admin(self):
        self.client.force_login(self.user)
        for url in self.ADMIN_URLS:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertIn(resp.status_code, (302, 403))
                if resp.status_code == 302:
                    self.assertNotEqual(resp["Location"], url)

    def test_administrateur_autorise_sur_routes_admin(self):
        self.client.force_login(self.admin)
        for url in self.ADMIN_URLS:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
