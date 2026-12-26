from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from evenements.models import Evenement, Notification as NotificationEvenement
from users.models import User

from .models import Notification
from .service import CONSERVATION, noter

MDP = "Ancien-Mot-2026!"


class NotificationsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.jamie = User.objects.create_user(email="jamie@ih.test", password=MDP, first_name="Jamie", last_name="Durand")
        cls.admin = User.objects.create_user(email="admin@ih.test", password=MDP, first_name="Amal", last_name="Amal",
                                             role=User.Role.ADMIN)

    def test_changement_de_mot_de_passe_visible_apres_reconnexion(self):
        self.client.force_login(self.jamie)
        reponse = self.client.post(reverse("users:parametres"), {
            "section": "mot_de_passe", "old_password": MDP,
            "new_password1": "Nouveau-Secret-2027!", "new_password2": "Nouveau-Secret-2027!",
        })
        self.assertEqual(reponse.status_code, 302)
        self.client.logout()
        self.assertTrue(self.client.login(email="jamie@ih.test", password="Nouveau-Secret-2027!"))
        page = self.client.get(reverse("users:parametres"))
        self.assertContains(page, "Votre mot de passe a été modifié.")
        self.assertContains(page, "notif-badge")
        self.assertEqual(Notification.objects.filter(utilisateur=self.jamie).count(), 1)

    def test_formulaire_refuse_sans_notification(self):
        self.client.force_login(self.jamie)
        self.client.post(reverse("users:parametres"), {
            "section": "mot_de_passe", "old_password": "faux",
            "new_password1": "Nouveau-Secret-2027!", "new_password2": "Nouveau-Secret-2027!",
        })
        self.assertFalse(Notification.objects.exists())

    def test_action_admin_enregistree(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("users:parametres"), {"section": "profil", "first_name": "Amal", "last_name": "Hlaili"})
        notification = Notification.objects.get(utilisateur=self.admin)
        self.assertEqual(notification.titre, "Votre profil a été mis à jour.")
        self.assertEqual(notification.lien, reverse("users:parametres"))

    def test_suppression_reservee_au_proprietaire(self):
        a_moi = noter(self.jamie, "Action de Jamie")
        a_autrui = noter(self.admin, "Action de l'admin")
        self.client.force_login(self.jamie)
        self.assertEqual(self.client.post(reverse("notifications:supprimer", args=[a_autrui.pk])).status_code, 404)
        reponse = self.client.post(reverse("notifications:supprimer", args=[a_moi.pk]), HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(reponse.json()["total"], 0)
        self.assertFalse(Notification.objects.filter(pk=a_moi.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=a_autrui.pk).exists())

    def test_suppression_exige_post(self):
        notification = noter(self.jamie, "Action")
        self.client.force_login(self.jamie)
        self.assertEqual(self.client.get(reverse("notifications:supprimer", args=[notification.pk])).status_code, 405)

    def test_marquer_comme_lues(self):
        noter(self.jamie, "Une")
        noter(self.jamie, "Deux")
        noter(self.admin, "Autre")
        self.client.force_login(self.jamie)
        reponse = self.client.post(reverse("notifications:marquer_lues"), HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(reponse.json()["non_lues"], 0)
        self.assertTrue(Notification.objects.filter(utilisateur=self.admin, lue=False).exists())

    def test_conservation_limitee(self):
        for i in range(CONSERVATION + 5):
            noter(self.jamie, f"Action {i}")
        self.assertEqual(Notification.objects.filter(utilisateur=self.jamie).count(), CONSERVATION)

    def test_notification_evenement_recue(self):
        evenement = Evenement.objects.create(
            titre="Hackathon", description="Défis", date_evenement=timezone.now() + timedelta(days=3),
            date_fin=timezone.now() + timedelta(days=3, hours=4), lieu="Salle B12", capacite=10,
            statut=Evenement.Statut.PUBLIE, cree_par=self.admin,
        )
        NotificationEvenement.objects.create(destinataire=self.jamie, evenement=evenement,
                                             type=NotificationEvenement.Type.PRECISIONS,
                                             titre="Précisions demandées : Hackathon", message="Répondez.")
        NotificationEvenement.objects.create(destinataire=self.jamie, evenement=evenement,
                                             type=NotificationEvenement.Type.INSCRIPTION,
                                             titre="Inscription confirmée", message="OK")
        notifications = Notification.objects.filter(utilisateur=self.jamie)
        self.assertEqual(notifications.count(), 1)
        self.assertEqual(notifications.get().lien, reverse("evenements:detail", args=[evenement.pk]))

    def test_cloche_vide_et_anonyme(self):
        self.client.force_login(self.jamie)
        self.assertContains(self.client.get(reverse("users:parametres")), "Aucune notification.")
        self.client.logout()
        self.assertEqual(self.client.post(reverse("notifications:marquer_lues")).status_code, 302)
