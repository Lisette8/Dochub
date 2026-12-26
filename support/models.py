from django.conf import settings
from django.db import models

import uuid

from django.core.validators import FileExtensionValidator


def capture_upload_to(instance, filename):
    # Nom aléatoire : l'adresse de l'image ne se devine pas
    return f"tickets/{uuid.uuid4().hex}.{filename.rsplit('.', 1)[-1].lower()}"


# Create your models here.
class Ticket(models.Model):

    class Categorie(models.TextChoices):
        TECHNIQUE = "TECHNIQUE", "Problème technique"
        DOCUMENT = "DOCUMENT", "Question sur un document"
        ACCES = "ACCES", "Demande d'accès"
        SUGGESTION = "SUGGESTION", "Suggestion"
        AUTRE = "AUTRE", "Autre"

    class Priorite(models.TextChoices):
        BASSE = "BASSE", "Basse"
        NORMALE = "NORMALE", "Normale"
        HAUTE = "HAUTE", "Haute"
        URGENTE = "URGENTE", "Urgente"

    class Statut(models.TextChoices):
        OUVERT = "OUVERT", "Ouvert"
        EN_COURS = "EN_COURS", "En cours"
        EN_ATTENTE = "EN_ATTENTE", "En attente de l'utilisateur"
        RESOLU = "RESOLU", "Résolu"
        FERME = "FERME", "Fermé"

    TRANSITIONS = {
        Statut.OUVERT: [Statut.EN_COURS, Statut.EN_ATTENTE, Statut.RESOLU, Statut.FERME],
        Statut.EN_COURS: [Statut.EN_ATTENTE, Statut.RESOLU, Statut.FERME],
        Statut.EN_ATTENTE: [Statut.EN_COURS, Statut.RESOLU, Statut.FERME],
        Statut.RESOLU: [Statut.EN_COURS, Statut.FERME],
        Statut.FERME: [Statut.EN_COURS],
    }
    ACTIONS = {
        Statut.EN_COURS: "Mettre en cours",
        Statut.EN_ATTENTE: "Attendre l'utilisateur",
        Statut.RESOLU: "Marquer résolu",
        Statut.FERME: "Fermer",
    }

    titre = models.CharField("titre", max_length=200)
    description = models.TextField("description")
    categorie = models.CharField(
        "catégorie", max_length=20,
        choices=Categorie.choices, default=Categorie.AUTRE,
    )
    priorite = models.CharField(
        "priorité", max_length=20,
        choices=Priorite.choices, default=Priorite.NORMALE,
    )
    statut = models.CharField(
        "statut", max_length=20,
        choices=Statut.choices, default=Statut.OUVERT,
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tickets",
        verbose_name="auteur",
    )
    assigne_a = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="tickets_assignes",
        verbose_name="assigné à",
    )

    archive = models.BooleanField("archivé", default=False)
    capture = models.FileField(
        "capture d'écran", upload_to=capture_upload_to, blank=True,
        validators=[FileExtensionValidator(["png", "jpg", "jpeg", "gif", "webp"])],
    )

    document = models.ForeignKey(
        "DocumentApp.Document",
        verbose_name="document concerné",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tickets",
    )
    created_at = models.DateTimeField("créé le", auto_now_add=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "ticket"
        verbose_name_plural = "tickets"

    def __str__(self):
        return f"#{self.pk} - {self.titre}"

    def maj_statut_apres_reponse(self, par_admin):
            """Applique la règle de changement de statut après une réponse.
            Renvoie True si le statut a changé."""
            ancien = self.statut
            if par_admin:
                if self.statut in (self.Statut.OUVERT, self.Statut.EN_COURS):
                    self.statut = self.Statut.EN_ATTENTE
            else:
                if self.statut in (self.Statut.EN_ATTENTE, self.Statut.RESOLU):
                    self.statut = self.Statut.EN_COURS
            if self.statut != ancien:
                self.save(update_fields=["statut", "updated_at"])
                return True
            return False

    @property
    def actions(self):
            """Boutons de changement de statut : liste de (valeur, libellé)."""
            if self.archive:
                return []
            rouvre = self.statut in (self.Statut.RESOLU, self.Statut.FERME)
            return [
                (s, "Rouvrir" if rouvre and s == self.Statut.EN_COURS else self.ACTIONS[s])
                for s in self.TRANSITIONS[self.statut]
            ]

    def changer_statut(self, nouveau):
        """Applique une transition autorisée. Renvoie False si elle est interdite."""
        if self.archive or nouveau not in self.TRANSITIONS[self.statut]:
            return False
        self.statut = nouveau
        self.save(update_fields=["statut", "updated_at"])
        return True

    def assigner(self, admin):
        """Assigne le ticket (None = désassigner). Un ticket « Ouvert » passe « En cours »."""
        self.assigne_a = admin
        if admin and self.statut == self.Statut.OUVERT:
            self.statut = self.Statut.EN_COURS
        self.save(update_fields=["assigne_a", "statut", "updated_at"])

    def archiver(self, valeur=True):
            """Archive (ou désarchive) un ticket. Seul un ticket Résolu ou Fermé peut être archivé."""
            if valeur and self.statut not in (self.Statut.RESOLU, self.Statut.FERME):
                return False
            self.archive = valeur
            self.save(update_fields=["archive", "updated_at"])
            return True



class Commentaire(models.Model):
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="commentaires",
        verbose_name="ticket",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="commentaires_support",
        verbose_name="auteur",
    )
    contenu = models.TextField("message")
    interne = models.BooleanField("note interne", default=False)
    created_at = models.DateTimeField("envoyé le", auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "commentaire"
        verbose_name_plural = "commentaires"

    def __str__(self):
        return f"Commentaire #{self.pk} sur le ticket #{self.ticket_id}"


class ParametresSupport(models.Model):
    """Réglages du module, modifiables par les admins (une seule ligne)."""

    suggestion_ia = models.BooleanField("suggestion IA de la catégorie et de la priorité", default=True)

    class Meta:
        verbose_name = "paramètres du support"
        verbose_name_plural = "paramètres du support"

    @classmethod
    def charger(cls):
        return cls.objects.get_or_create(pk=1)[0]
