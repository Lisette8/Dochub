import os
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models, transaction
from django.utils import timezone


def document_upload_to(instance, filename):
    return f"documents/{filename}"


class Document(models.Model):
    class TypeDocument(models.TextChoices):
        PDF = "PDF", "PDF"
        MARKDOWN = "MD", "Markdown"
        TEXTE = "TXT", "Texte (.txt)"
        AUTRE = "AUTRE", "Autre"

    class Thematique(models.TextChoices):
        TECHNIQUE = "TECHNIQUE", "Technique"
        ADMINISTRATIF = "ADMINISTRATIF", "Administratif"
        RH = "RH", "Ressources Humaines"
        FORMATION = "FORMATION", "Formation & Guides"
        JURIDIQUE = "JURIDIQUE", "Juridique"
        AUTRE = "AUTRE", "Autre"

    idDocument = models.BigAutoField(primary_key=True)
    titreDocument = models.CharField(
        max_length=200,
        verbose_name="Titre du document",
    )
    descDocument = models.TextField(
        blank=True,
        max_length=1000,
        verbose_name="Description",
    )
    type_document = models.CharField(
        max_length=10,
        choices=TypeDocument.choices,
        default=TypeDocument.PDF,
        verbose_name="Type de document",
    )
    thematique = models.CharField(
        max_length=30,
        choices=Thematique.choices,
        default=Thematique.TECHNIQUE,
        verbose_name="Thématique",
    )
    fichier = models.FileField(
        upload_to=document_upload_to,
        blank=True,
        null=True,
        validators=[FileExtensionValidator(allowed_extensions=["pdf", "md", "markdown", "txt"])],
        verbose_name="Fichier",
    )
    taille_fichier = models.PositiveIntegerField(
        default=0,
        verbose_name="Taille en octets",
    )
    resume = models.TextField(
        blank=True,
        default="",
        verbose_name="Résumé généré par IA",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documents_deposes",
        verbose_name="Déposé par",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Créé le")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Modifié le")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Document"
        verbose_name_plural = "Documents"

    def __str__(self):
        return self.titreDocument

    @property
    def titre(self):
        return self.titreDocument

    @titre.setter
    def titre(self, val):
        self.titreDocument = val

    @property
    def description(self):
        return self.descDocument

    @description.setter
    def description(self, val):
        self.descDocument = val

    @property
    def nom_fichier(self):
        try:
            f = getattr(self, "fichier", None)
            if f and f.name:
                return os.path.basename(f.name)
        except Exception:
            pass
        return ""

    @property
    def extension(self):
        try:
            f = getattr(self, "fichier", None)
            if f and f.name:
                _, ext = os.path.splitext(f.name)
                return ext.lstrip(".").upper()
        except Exception:
            pass
        try:
            return self.type_document
        except Exception:
            return "DOC"

    @property
    def taille_lisible(self):
        try:
            t = getattr(self, "taille_fichier", 0)
        except Exception:
            t = 0
        if not t:
            try:
                f = getattr(self, "fichier", None)
                if f and f.name:
                    t = f.size
            except Exception:
                t = 0
        if not t:
            return "—"
        if t < 1024:
            return f"{t} o"
        elif t < 1024 * 1024:
            return f"{t / 1024:.1f} Ko"
        else:
            return f"{t / (1024 * 1024):.1f} Mo"

    def save(self, *args, **kwargs):
        # Auto-détection du type de document TOUJOURS depuis l'extension
        try:
            if self.fichier and self.fichier.name:
                _, ext = os.path.splitext(self.fichier.name.lower())
                ext_map = {
                    ".pdf": self.TypeDocument.PDF,
                    ".md": self.TypeDocument.MARKDOWN,
                    ".markdown": self.TypeDocument.MARKDOWN,
                    ".txt": self.TypeDocument.TEXTE,
                }
                if ext in ext_map:
                    self.type_document = ext_map[ext]
        except Exception:
            pass

        # Calculer la taille du fichier
        try:
            if self.fichier:
                self.taille_fichier = self.fichier.size
        except Exception:
            pass

        # US-24 : si le fichier est remplacé, l'ancien reste dans l'historique.
        ancien = Document.objects.filter(pk=self.pk).first() if self.pk else None
        champs = kwargs.get("update_fields")
        if ancien is not None and ancien.fichier.name != self.fichier.name:
            # US-39 : l'ancien résumé ne décrit plus le fichier.
            self.resume = ""
            if champs is not None and "fichier" in champs:
                champs = kwargs["update_fields"] = {*champs, "resume"}
        with transaction.atomic():
            super().save(*args, **kwargs)
            if ancien is not None and (champs is None or "fichier" in champs):
                self._historiser_remplacement(ancien)

    # Utilisateur qui remplace le fichier, renseigné par les vues avant save()
    remplace_par = None

    def _historiser_remplacement(self, ancien):
        """Ajoute le nouveau fichier à l'historique, après l'original si besoin."""
        if not ancien.fichier or ancien.fichier.name == self.fichier.name:
            return
        derniere = self.versions.first()
        if derniere is None:
            derniere = self.versions.create(
                numero=1,
                fichier=ancien.fichier.name,
                taille_fichier=ancien.taille_fichier,
                auteur=ancien.auteur,
                created_at=ancien.created_at,
            )
        if self.fichier:
            self.versions.create(
                numero=derniere.numero + 1,
                fichier=self.fichier.name,
                taille_fichier=self.taille_fichier,
                auteur=self.remplace_par,
            )


class DocumentVersion(models.Model):
    """Fichier d'un document à un moment donné ; créé au premier remplacement."""

    document = models.ForeignKey(
        Document,
        on_delete=models.CASCADE,
        related_name="versions",
        verbose_name="Document",
    )
    numero = models.PositiveIntegerField(verbose_name="Numéro de version")
    fichier = models.FileField(upload_to=document_upload_to, verbose_name="Fichier")
    taille_fichier = models.PositiveIntegerField(
        default=0,
        verbose_name="Taille en octets",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Déposée par",
    )
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Déposée le")

    class Meta:
        ordering = ["-numero"]
        verbose_name = "Version de document"
        verbose_name_plural = "Versions de documents"
        constraints = [
            models.UniqueConstraint(
                fields=["document", "numero"], name="document_version_unique"
            )
        ]

    def __str__(self):
        return f"{self.document} (version {self.numero})"

    @property
    def nom_fichier(self):
        return os.path.basename(self.fichier.name)
