from django.conf import settings
from django.db import models
from django.utils import timezone


class Notification(models.Model):
    class Niveau(models.TextChoices):
        SUCCES = "SUCCES", "Action réalisée"
        INFO = "INFO", "Information"
        EVENEMENT = "EVENEMENT", "Événement"

    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications_compte",
        verbose_name="utilisateur",
    )
    niveau = models.CharField("niveau", max_length=10, choices=Niveau.choices, default=Niveau.SUCCES)
    titre = models.CharField("titre", max_length=255)
    lien = models.CharField("lien", max_length=500, blank=True)
    lue = models.BooleanField("lue", default=False)
    cree_le = models.DateTimeField("le", default=timezone.now)

    class Meta:
        verbose_name = "notification"
        verbose_name_plural = "notifications"
        ordering = ["-cree_le", "-pk"]
        indexes = [models.Index(fields=["utilisateur", "-cree_le"], name="notif_user_date_idx")]

    def __str__(self):
        return f"{self.titre} → {self.utilisateur}"
