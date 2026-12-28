from datetime import date, datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinLengthValidator
from django.db import models
from django.utils import timezone

DATE_MIN = date(2000, 1, 1)


class Rapport(models.Model):
    class Format(models.TextChoices):
        PDF = "PDF", "PDF"
        HTML = "HTML", "HTML"
        TXT = "TXT", "TXT"

    class Statut(models.TextChoices):
        NOUVEAU = "NOUVEAU", "Nouveau"
        EN_COURS = "EN_COURS", "En cours de traitement"
        TRAITE = "TRAITE", "Traité"

    titre = models.CharField(
        max_length=200,
    )
    description = models.TextField(
        blank=True,
        validators=[MaxLengthValidator(1000, "La description ne doit pas dépasser 1000 caractères.")],
    )
    contenu = models.TextField(blank=True)  # texte des rapports créés avant le sprint 3, conservé tel quel
    format = models.CharField(max_length=4, choices=Format.choices, default=Format.PDF)
    date_debut = models.DateField()
    date_fin = models.DateField()
    statut = models.CharField(max_length=10, choices=Statut.choices, default=Statut.NOUVEAU)
    note = models.TextField(
        blank=True,
        null=True,  # Oracle traite "" comme NULL — null=True évite les bugs silencieux
        validators=[MaxLengthValidator(500, "La note ne doit pas dépasser 500 caractères.")],
    )
    archive = models.BooleanField(default=False)
    donnees = models.JSONField(null=True, blank=True)  # instantané des chiffres et des actions (US-15, US-50)
    resume_ia = models.TextField(blank=True, default="")  # proposition de l'IA, non validée (US-98)
    resume = models.TextField(blank=True, default="")  # résumé validé par un administrateur (US-98)
    resume_valide_le = models.DateTimeField(null=True, blank=True)
    priorites = models.JSONField(null=True, blank=True)  # ordre et priorités suggérés par l'IA (US-99)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Rapport"
        verbose_name_plural = "Rapports"

    def __str__(self):
        return self.titre

    def clean(self):
        erreurs = {}
        aujourd_hui = timezone.localdate()

        # Titre : vide, que des espaces, ou trop court
        if self.titre is not None:
            titre_clean = self.titre.strip()
            if not titre_clean:
                erreurs["titre"] = "Le titre ne peut pas être vide ou contenir seulement des espaces."
            elif len(titre_clean) < 3:
                erreurs["titre"] = "Le titre doit contenir au moins 3 caractères."

        # Dates
        if self.date_debut:
            if self.date_debut < DATE_MIN:
                erreurs["date_debut"] = "La date de début ne peut pas être avant 2000."
            elif self.date_debut > aujourd_hui:
                erreurs["date_debut"] = "La date de début ne peut pas être dans le futur."

        if self.date_fin:
            if self.date_fin > aujourd_hui:
                erreurs["date_fin"] = "La date de fin ne peut pas être dans le futur."
            elif self.date_debut and self.date_fin < self.date_debut:
                erreurs["date_fin"] = "La date de fin doit être postérieure ou égale à la date de début."

        if erreurs:
            raise ValidationError(erreurs)

    def figer(self):
        """US-15 / US-50 : calcule et fige les chiffres de la période. Les suggestions de l'IA portaient sur les
        anciens chiffres : elles sont retirées. Le résumé validé, lui, n'est jamais effacé (voir resume_a_revoir)."""
        from .services import instantane

        self.donnees = instantane(self.date_debut, self.date_fin)
        self.resume_ia = ""
        self.priorites = None

    @property
    def calcule_le(self):
        return timezone.localtime(datetime.fromisoformat(self.donnees["calcule_le"])) if self.donnees else None

    @property
    def resume_a_revoir(self):
        """Vrai si les chiffres ont été recalculés après la validation du résumé."""
        return bool(self.resume and self.donnees and self.resume_valide_le and self.resume_valide_le < self.calcule_le)

    @property
    def actions(self):
        """Actions du rapport avec leurs textes, dans l'ordre et les priorités suggérés par l'IA s'ils existent (US-99)."""
        from .services import fiche_action

        fiches = [fiche_action(a, self.donnees) for a in (self.donnees or {}).get("actions", [])]
        if not self.priorites:
            return fiches
        par_cle = {f["cle"]: f for f in fiches}
        return [{**par_cle[p["cle"]], "priorite": p["priorite"]} for p in self.priorites if p["cle"] in par_cle]


class Activite(models.Model):
    """US-14 : journal des activités qui alimente les graphiques (US-30)."""

    class Type(models.TextChoices):
        CONNEXION = "CONNEXION", "Connexion"
        CONSULTATION_DOCUMENT = "CONSULT_DOC", "Consultation d'un document"
        TELECHARGEMENT = "TELECHARGE", "Téléchargement d'un document"
        CONSULTATION_ACTUALITE = "CONSULT_ACT", "Consultation d'une actualité"

    type = models.CharField(max_length=12, choices=Type.choices)
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activites",
    )
    objet_id = models.PositiveIntegerField(null=True, blank=True)  # pk du document ou de l'actualité
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Activité"
        verbose_name_plural = "Activités"

    def __str__(self):
        return f"{self.get_type_display()} — {self.created_at:%d/%m/%Y %H:%M}"
