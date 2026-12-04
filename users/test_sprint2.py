"""Tests du Sprint 2 : paramètres du compte, photo de profil, « Mot de passe oublié » (code à 6 chiffres)."""
import re
import secrets
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import CodeReinitialisation
from .testing import NEW_PASSWORD, PASSWORD, make_email, make_name, make_password, make_short_password, make_user

User = get_user_model()

PARAMETRES = reverse("users:parametres")
OUBLIE = reverse("users:mot_de_passe_oublie")
CODE = reverse("users:code_reinitialisation")
MEDIA = tempfile.mkdtemp()  # les photos des tests ne vont pas dans le vrai dossier media/


def image(signature, taille=512, extension="png"):
    """Fichier dont le début correspond au format voulu, suivi d'octets aléatoires."""
    return SimpleUploadedFile(f"{make_name()}.{extension}", signature + secrets.token_bytes(taille),
                              content_type="application/octet-stream")


PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff\xe0"
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "


def code_envoye():
    return re.search(r"Votre code : (\d{6})", mail.outbox[-1].body).group(1)


@override_settings(MEDIA_ROOT=MEDIA)
class ParametresTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)

    def post(self, section, follow=False, **data):
        return self.client.post(PARAMETRES, {"section": section, **data}, follow=follow)

    def test_login_required(self):
        self.client.logout()
        self.assertRedirects(self.client.get(PARAMETRES), f"{reverse('users:login')}?next={PARAMETRES}")

    def test_menu_top_right_links_to_settings(self):
        r = self.client.get(reverse("users:dashboard"))
        self.assertContains(r, 'class="user-menu"')
        self.assertContains(r, f'href="{PARAMETRES}"')
        self.assertContains(self.client.get(PARAMETRES), "Paramètres du compte")

    # ---- Profil

    def test_update_name(self):
        prenom, nom = make_name(), make_name()
        r = self.post("profil", first_name=f"  {prenom} ", last_name=nom)
        self.assertRedirects(r, PARAMETRES)
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.last_name), (prenom, nom))

    def test_name_validation(self):
        r = self.post("profil", first_name=make_name() + "1", last_name="")
        self.assertContains(r, "Lettres, espaces, apostrophes et tirets uniquement.")
        self.assertContains(r, "Ce champ est obligatoire.")

    def test_upload_photo_shown_top_right(self):
        for signature, ext in [(PNG, "png"), (JPEG, "jpg"), (WEBP, "webp")]:
            with self.subTest(ext=ext):
                r = self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name,
                              photo=image(signature, extension="bin"))
                self.assertRedirects(r, PARAMETRES)
                self.user.refresh_from_db()
                self.assertTrue(self.user.photo.name.startswith("photos/"))
                self.assertTrue(self.user.photo.name.endswith("." + ext))  # extension selon le contenu
                self.assertNotIn(self.user.first_name.lower(), self.user.photo.name.lower())
                page = self.client.get(reverse("users:dashboard"))
                self.assertContains(page, f'src="{self.user.photo.url}"')

    def test_replacing_photo_deletes_old_file(self):
        self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name, photo=image(PNG))
        self.user.refresh_from_db()
        ancien = Path(self.user.photo.path)
        self.assertTrue(ancien.exists())
        self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name, photo=image(JPEG))
        self.assertFalse(ancien.exists())

    def test_photo_validation(self):
        cases = [
            (SimpleUploadedFile("photo.png", secrets.token_bytes(64)), "Format non accepté"),  # pas une image
            (SimpleUploadedFile("photo.svg", b"<svg onload='x'></svg>"), "Format non accepté"),
            (image(PNG, taille=settings.PHOTO_TAILLE_MAX_KO * 1024 + 1), "dépasse"),
        ]
        for fichier, message in cases:
            with self.subTest(message=message):
                r = self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name,
                              photo=fichier)
                self.assertContains(r, message)
        self.user.refresh_from_db()
        self.assertFalse(self.user.photo)

    def test_remove_photo(self):
        self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name, photo=image(PNG))
        self.user.refresh_from_db()
        fichier = Path(self.user.photo.path)
        r = self.client.post(reverse("users:supprimer_photo"), follow=True)
        self.assertContains(r, "Votre photo de profil a été retirée.")
        self.user.refresh_from_db()
        self.assertFalse(self.user.photo)
        self.assertFalse(fichier.exists())
        self.assertEqual(self.client.get(reverse("users:supprimer_photo")).status_code, 405)

    def test_deleting_account_deletes_photo(self):
        self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name, photo=image(PNG))
        self.user.refresh_from_db()
        fichier = Path(self.user.photo.path)
        self.user.delete()
        self.assertFalse(fichier.exists())

    # ---- Adresse e-mail

    def test_change_email_notifies_old_address(self):
        ancienne, nouvelle = self.user.email, make_email("nouvelle")
        r = self.post("email", email=nouvelle.upper(), mot_de_passe=PASSWORD)
        self.assertRedirects(r, PARAMETRES)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, nouvelle)
        self.assertEqual(mail.outbox[-1].to, [ancienne])
        self.client.logout()
        self.assertTrue(self.client.login(email=nouvelle, password=PASSWORD))

    def test_email_validation(self):
        autre = make_user(email=make_email("autre"))
        cases = [
            ({"email": autre.email, "mot_de_passe": PASSWORD}, "Un compte existe déjà avec cette adresse email."),
            ({"email": self.user.email, "mot_de_passe": PASSWORD}, "C&#x27;est déjà votre adresse e-mail."),
            ({"email": "pas-un-email", "mot_de_passe": PASSWORD}, "Saisissez une adresse"),
            ({"email": make_email("x"), "mot_de_passe": make_password()}, "Mot de passe incorrect."),
            ({"email": make_email("x"), "mot_de_passe": ""}, "Le mot de passe est obligatoire."),
        ]
        for data, message in cases:
            with self.subTest(message=message):
                self.assertContains(self.post("email", **data), message)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, make_email())

    # ---- Mot de passe

    def test_change_password_keeps_session(self):
        r = self.post("mot_de_passe", old_password=PASSWORD, new_password1=NEW_PASSWORD, new_password2=NEW_PASSWORD)
        self.assertRedirects(r, PARAMETRES)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertEqual(self.client.get(PARAMETRES).status_code, 200)  # toujours connecté
        self.assertIn("mot de passe", mail.outbox[-1].subject)

    def test_password_validation(self):
        short = make_short_password()
        cases = [
            ({"old_password": make_password(), "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
             "Le mot de passe actuel est incorrect."),
            ({"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": make_password()},
             "Les deux mots de passe ne correspondent pas."),
            ({"old_password": PASSWORD, "new_password1": short, "new_password2": short},
             "Ce mot de passe est trop court"),
            ({"old_password": "", "new_password1": "", "new_password2": ""}, "Le mot de passe actuel est obligatoire."),
        ]
        for data, message in cases:
            with self.subTest(message=message):
                self.assertContains(self.post("mot_de_passe", **data), message)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_cannot_change_role_or_status(self):
        self.post("profil", first_name=self.user.first_name, last_name=self.user.last_name,
                  role="ADMIN", statut="FERME", is_superuser="on")
        self.user.refresh_from_db()
        self.assertEqual((self.user.role, self.user.statut, self.user.is_superuser), ("UTILISATEUR", "OUVERT", False))


class MotDePasseOublieTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def demander(self, email=None):
        return self.client.post(OUBLIE, {"email": email or self.user.email})

    def changer(self, code, password=NEW_PASSWORD, follow=False):
        return self.client.post(CODE, {"code": code, "new_password1": password, "new_password2": password},
                                follow=follow)

    def test_login_page_has_forgot_link(self):
        self.assertContains(self.client.get(reverse("users:login")), f'href="{OUBLIE}"')

    def test_full_flow(self):
        r = self.demander(self.user.email.upper())
        self.assertRedirects(r, CODE)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        code = code_envoye()
        stocke = CodeReinitialisation.objects.get()
        self.assertNotEqual(stocke.code_hash, code)  # jamais en clair
        r = self.changer(code, follow=True)
        self.assertRedirects(r, reverse("users:login"))
        self.assertContains(r, "Mot de passe modifié.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertTrue(self.client.login(email=self.user.email, password=NEW_PASSWORD))
        self.assertIn("mot de passe", mail.outbox[-1].subject)

    def test_code_works_only_once(self):
        self.demander()
        code = code_envoye()
        self.changer(code)
        self.demander()  # nouvelle session de réinitialisation, mais l'ancien code ne doit plus marcher
        r = self.changer(code)
        self.assertEqual(r.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

    def test_unknown_email_same_answer_and_no_mail(self):
        r = self.client.post(OUBLIE, {"email": make_email("inconnu")}, follow=True)
        self.assertContains(r, "Si un compte actif utilise")
        self.assertEqual(mail.outbox, [])
        self.assertContains(self.changer("123456"), "Code invalide ou expiré.")

    def test_blocked_or_closed_account_gets_no_code(self):
        for statut in [User.Statut.BLOQUE, User.Statut.FERME]:
            with self.subTest(statut=statut):
                self.user.statut = statut
                self.user.save()
                self.demander()
                self.assertEqual(mail.outbox, [])

    def test_wrong_code_counts_attempts_then_cancels(self):
        self.demander()
        bon = code_envoye()
        faux = f"{(int(bon) + 1) % 1000000:06d}"
        for restants in range(settings.CODE_REINIT_TENTATIVES - 1, 0, -1):
            self.assertContains(self.changer(faux), f"Il vous reste {restants} essai")
        self.assertContains(self.changer(faux), "Trop d&#x27;essais")
        self.assertContains(self.changer(bon), "Code invalide ou expiré.")  # même le bon code ne marche plus
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_expired_code(self):
        self.demander()
        CodeReinitialisation.objects.update(expire_le=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.changer(code_envoye()), "Code invalide ou expiré.")

    def test_resend_waits_then_replaces_old_code(self):
        self.demander()
        self.demander()
        self.assertEqual(len(mail.outbox), 1)  # pas de second e-mail tout de suite
        premier = code_envoye()
        CodeReinitialisation.objects.update(cree_le=timezone.now() - timedelta(seconds=settings.CODE_REINIT_DELAI_RENVOI + 1))
        self.demander()
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(CodeReinitialisation.objects.count(), 1)
        if code_envoye() != premier:
            self.assertContains(self.changer(premier), "Code incorrect.")

    def test_form_validation(self):
        self.demander()
        short = make_short_password()
        cases = [
            ({"code": "12ab56"}, "Le code contient 6 chiffres."),
            ({"code": ""}, "Le code est obligatoire."),
            ({"new_password1": short, "new_password2": short}, "Ce mot de passe est trop court"),
            ({"new_password2": make_password()}, "Les deux mots de passe ne correspondent pas."),
        ]
        for override, message in cases:
            with self.subTest(message=message):
                data = {"code": code_envoye(), "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD, **override}
                self.assertContains(self.client.post(CODE, data), message)
        self.assertEqual(CodeReinitialisation.objects.get().tentatives, 0)  # erreurs de saisie : pas un essai
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_code_page_needs_step_one(self):
        self.assertRedirects(self.client.get(CODE), OUBLIE)

    def test_pending_activation_account_can_use_it(self):
        pending = User.objects.create_user(email=make_email("pending"), password=None,
                                           first_name=make_name(), last_name=make_name())
        self.demander(pending.email)
        self.changer(code_envoye())
        pending.refresh_from_db()
        self.assertTrue(pending.check_password(NEW_PASSWORD))

    def test_logged_in_user_is_sent_to_settings(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(OUBLIE), PARAMETRES)


class EnvoiEmailEnPanneTests(TestCase):
    """Serveur d'envoi en panne : les pages ne plantent pas et le disent quand il le faut."""

    def setUp(self):
        from smtplib import SMTPException
        from unittest import mock
        self.panne = mock.patch("users.emails.send_mail", side_effect=SMTPException("panne"))
        self.panne.start()
        self.addCleanup(self.panne.stop)

    def test_forgot_password_still_answers_the_same(self):
        user = make_user()
        with self.assertLogs("users.emails", level="ERROR"):
            r = self.client.post(OUBLIE, {"email": user.email}, follow=True)
        self.assertContains(r, "Si un compte actif utilise")

    def test_admin_is_told_activation_email_failed(self):
        self.client.force_login(make_user(email=make_email("admin"), role=User.Role.ADMIN))
        with self.assertLogs("users.emails", level="ERROR"):
            r = self.client.post(reverse("users:user_create"), {
                "first_name": make_name(), "last_name": make_name(), "email": make_email("nouveau"),
                "role": "UTILISATEUR", "statut": "OUVERT", "password1": "", "password2": ""}, follow=True)
        self.assertContains(r, "L&#x27;e-mail n&#x27;a pas pu être envoyé.")
        self.assertTrue(User.objects.filter(email=make_email("nouveau")).exists())  # le compte est quand même créé
