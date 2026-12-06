"""Double authentification (QR code + application) : activation, connexion, API JWT, admin, désactivation."""
from datetime import timedelta

import pyotp
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import SESSION_KEY
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from . import double_auth
from .compte_views import SESSION_SECRET_2FA
from .models import CodeSecours, User
from .testing import PASSWORD, make_email, make_password, make_user
from .views import SESSION_ATTENTE_2FA

PAS = pyotp.TOTP(pyotp.random_base32()).interval  # durée d'un code (30 s)


def code_pour(secret, decalage=0):
    """Code de l'application, `decalage` pas de temps avant (-) ou après (+) maintenant."""
    return pyotp.TOTP(secret).at(timezone.now() + timedelta(seconds=decalage * PAS))


def code_faux(secret):
    """Code à 6 chiffres qui n'est valable à aucun pas de temps accepté."""
    valables = {code_pour(secret, d) for d in range(-settings.TOTP_FENETRE, settings.TOTP_FENETRE + 1)}
    nombre = int(code_pour(secret))
    while f"{nombre:06d}" in valables:
        nombre = (nombre + 1) % 10 ** double_auth.TOTP_CHIFFRES
    return f"{nombre:06d}"


def avec_2fa(user):
    """Active la double authentification sans passer par la page. Renvoie les codes de secours."""
    return double_auth.activer(user, double_auth.nouveau_secret(), None)


class ActivationTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)
        self.url = reverse("users:parametres")

    def demarrer(self):
        self.client.post(self.url, {"section": "double_auth_demarrer"})
        return self.client.session[SESSION_SECRET_2FA]

    def test_page_shows_qr_code_and_secret(self):
        secret = self.demarrer()
        r = self.client.get(self.url)
        self.assertContains(r, "<svg")
        self.assertContains(r, secret)
        self.assertIn("otpauth://totp/", double_auth.lien_application(self.user, secret))
        self.assertIn(settings.TOTP_EMETTEUR, double_auth.lien_application(self.user, secret))

    def test_wrong_code_is_refused(self):
        secret = self.demarrer()
        r = self.client.post(self.url, {"section": "double_auth_activer", "code": code_faux(secret)})
        self.assertContains(r, "Code incorrect")
        self.user.refresh_from_db()
        self.assertFalse(self.user.totp_actif)

    def test_right_code_enables_and_shows_backup_codes_once(self):
        secret = self.demarrer()
        r = self.client.post(self.url, {"section": "double_auth_activer", "code": code_pour(secret)}, follow=True)
        self.user.refresh_from_db()
        self.assertTrue(self.user.totp_actif)
        self.assertEqual(self.user.totp_secret, secret)
        codes = r.context["codes_secours"]
        self.assertEqual(len(codes), settings.TOTP_CODES_SECOURS)
        # Seules les empreintes sont enregistrées
        hashes = list(CodeSecours.objects.filter(user=self.user).values_list("code_hash", flat=True))
        self.assertEqual(len(hashes), settings.TOTP_CODES_SECOURS)
        self.assertFalse(set(codes) & set(hashes))
        self.assertNotContains(self.client.get(self.url), codes[0])  # plus affichés ensuite
        self.assertIn("double authentification", mail.outbox[-1].body)

    def test_cancel_forgets_the_secret(self):
        self.demarrer()
        self.client.post(self.url, {"section": "double_auth_annuler"})
        self.assertNotIn(SESSION_SECRET_2FA, self.client.session)


class LoginTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.codes = avec_2fa(self.user)
        self.secret = self.user.totp_secret

    def login(self, **extra):
        return self.client.post(reverse("users:login"), {"username": make_email(), "password": PASSWORD, **extra})

    def verifier(self, code):
        return self.client.post(reverse("users:verification_2fa"), {"code": code})

    def test_password_alone_does_not_log_in(self):
        r = self.login()
        self.assertRedirects(r, reverse("users:verification_2fa"))
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get(reverse("users:dashboard")).status_code, 302)

    def test_right_code_logs_in(self):
        self.login()
        r = self.verifier(code_pour(self.secret))
        self.assertRedirects(r, reverse("users:dashboard"))
        self.assertEqual(int(self.client.session[SESSION_KEY]), self.user.pk)
        self.assertNotIn(SESSION_ATTENTE_2FA, self.client.session)

    def test_previous_time_step_is_accepted(self):
        self.login()
        self.verifier(code_pour(self.secret, -settings.TOTP_FENETRE))
        self.assertIn(SESSION_KEY, self.client.session)

    def test_next_url_is_kept(self):
        suite = reverse("users:parametres")
        self.client.post(reverse("users:login") + f"?next={suite}",
                         {"username": make_email(), "password": PASSWORD, "next": suite})
        self.assertRedirects(self.verifier(code_pour(self.secret)), suite)

    def test_user_without_2fa_logs_in_directly(self):
        autre = make_user()
        r = self.client.post(reverse("users:login"), {"username": autre.email, "password": PASSWORD})
        self.assertRedirects(r, reverse("users:dashboard"))

    def test_wrong_code_then_attempt_limit(self):
        self.login()
        faux = code_faux(self.secret)
        for _ in range(settings.TOTP_TENTATIVES - 1):
            self.assertContains(self.verifier(faux), "Code incorrect")
        r = self.verifier(faux)
        self.assertRedirects(r, reverse("users:login"))
        self.assertNotIn(SESSION_KEY, self.client.session)
        # Le bon code ne sert plus : il faut redonner le mot de passe
        self.assertRedirects(self.verifier(code_pour(self.secret)), reverse("users:login"))

    def test_same_code_cannot_be_used_twice(self):
        code = code_pour(self.secret)
        self.login()
        self.verifier(code)
        self.client.post(reverse("users:logout"))
        self.login()
        self.assertContains(self.verifier(code), "Code incorrect")

    def test_backup_code_works_only_once(self):
        self.login()
        self.verifier(self.codes[0])
        self.assertIn(SESSION_KEY, self.client.session)
        self.client.post(reverse("users:logout"))
        self.login()
        self.assertContains(self.verifier(self.codes[0]), "Code incorrect")
        self.assertEqual(self.user.codes_secours.filter(utilise=False).count(), settings.TOTP_CODES_SECOURS - 1)

    def test_expired_wait_sends_back_to_login(self):
        self.login()
        session = self.client.session
        session[SESSION_ATTENTE_2FA]["expire"] = 0
        session.save()
        self.assertRedirects(self.verifier(code_pour(self.secret)), reverse("users:login"))
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_verification_page_without_password_step(self):
        self.assertRedirects(self.client.get(reverse("users:verification_2fa")), reverse("users:login"))

    def test_without_remember_me_session_ends_with_browser(self):
        self.login()
        self.verifier(code_pour(self.secret))
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_with_remember_me_session_is_kept(self):
        self.login(remember_me="on")
        self.verifier(code_pour(self.secret))
        self.assertIn(SESSION_KEY, self.client.session)
        self.assertFalse(self.client.session.get_expire_at_browser_close())


class JWTTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.user = make_user()
        self.codes = avec_2fa(self.user)
        self.url = reverse("users:token_obtain")

    def token(self, **extra):
        return self.api.post(self.url, {"email": make_email(), "password": PASSWORD, **extra}, format="json")

    def test_password_alone_gives_no_token(self):
        r = self.token()
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.data["detail"].code, "code_2fa_requis")
        self.assertNotIn("access", r.data)

    def test_wrong_code_gives_no_token(self):
        r = self.token(code=code_faux(self.user.totp_secret))
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.data["detail"].code, "code_2fa_invalide")

    def test_right_code_or_backup_code_gives_token(self):
        self.assertIn("access", self.token(code=code_pour(self.user.totp_secret)).data)
        self.assertIn("access", self.token(code=self.codes[0]).data)

    def test_wrong_password_with_right_code_gives_no_token(self):
        r = self.api.post(self.url, {"email": make_email(), "password": make_password(),
                                     "code": code_pour(self.user.totp_secret)}, format="json")
        self.assertEqual(r.status_code, 401)


class AdminResetTests(TestCase):
    def setUp(self):
        self.admin = make_user(email=make_email("admin"), role=User.Role.ADMIN)
        self.user = make_user()
        avec_2fa(self.user)
        self.client.force_login(self.admin)

    def assert_reset(self):
        self.user.refresh_from_db()
        self.assertFalse(self.user.totp_actif)
        self.assertEqual(self.user.totp_secret, "")
        self.assertFalse(self.user.codes_secours.exists())
        log = LogEntry.objects.get(object_id=str(self.user.pk))
        self.assertIn("double authentification", log.get_change_message())
        self.assertEqual(mail.outbox[-1].to, [self.user.email])

    def test_button_on_dochub_account_page(self):
        url = reverse("users:user_update", args=[self.user.pk])
        bouton = 'value="reinitialiser_2fa"'
        self.assertContains(self.client.get(url), bouton)
        self.client.post(url, {"action": "reinitialiser_2fa"})
        self.assert_reset()
        self.assertNotContains(self.client.get(url), bouton)  # plus rien à réinitialiser

    def test_bulk_action_on_dochub_list(self):
        self.client.post(reverse("users:user_list"), {"action": "reinitialiser_2fa", "comptes": [self.user.pk]})
        self.assert_reset()

    def test_django_admin_action(self):
        self.client.post(reverse("admin:users_user_changelist"),
                         {"action": "reinitialiser_2fa", "_selected_action": [self.user.pk]})
        self.assert_reset()

    def test_user_can_log_in_with_password_after_reset(self):
        self.client.post(reverse("users:user_update", args=[self.user.pk]), {"action": "reinitialiser_2fa"})
        self.client.post(reverse("users:logout"))
        r = self.client.post(reverse("users:login"), {"username": self.user.email, "password": PASSWORD})
        self.assertRedirects(r, reverse("users:dashboard"))


class DisableAndRegenerateTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.codes = avec_2fa(self.user)
        self.client.force_login(self.user)
        self.url = reverse("users:parametres")

    def desactiver(self, mot_de_passe, code):
        return self.client.post(self.url, {"section": "double_auth_desactiver",
                                           "mot_de_passe": mot_de_passe, "code": code})

    def test_wrong_password_is_refused(self):
        r = self.desactiver(make_password(), code_pour(self.user.totp_secret))
        self.assertContains(r, "Mot de passe incorrect")
        self.user.refresh_from_db()
        self.assertTrue(self.user.totp_actif)

    def test_wrong_code_is_refused(self):
        r = self.desactiver(PASSWORD, code_faux(self.user.totp_secret))
        self.assertContains(r, "Code incorrect")
        self.user.refresh_from_db()
        self.assertTrue(self.user.totp_actif)

    def test_password_and_code_disable(self):
        self.desactiver(PASSWORD, code_pour(self.user.totp_secret))
        self.user.refresh_from_db()
        self.assertFalse(self.user.totp_actif)
        self.assertFalse(self.user.codes_secours.exists())
        self.assertIn("double authentification", mail.outbox[-1].body)

    def test_regenerate_replaces_backup_codes(self):
        r = self.client.post(self.url, {"section": "double_auth_regenerer"}, follow=True)
        nouveaux = r.context["codes_secours"]
        self.assertEqual(len(nouveaux), settings.TOTP_CODES_SECOURS)
        self.assertFalse(double_auth.verifier_code(self.user, self.codes[0]))
        self.assertTrue(double_auth.verifier_code(self.user, nouveaux[0]))
