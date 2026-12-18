import django.db.models.deletion
import profils.models
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="FicheProfil",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "titre",
                    models.CharField(
                        blank=True, max_length=150, verbose_name="titre professionnel"
                    ),
                ),
                (
                    "telephone",
                    models.CharField(
                        blank=True, max_length=30, verbose_name="téléphone"
                    ),
                ),
                (
                    "ville",
                    models.CharField(blank=True, max_length=100, verbose_name="ville"),
                ),
                ("resume", models.TextField(blank=True, verbose_name="à propos")),
                (
                    "domaine_principal",
                    models.CharField(
                        blank=True, max_length=120, verbose_name="domaine principal"
                    ),
                ),
                (
                    "domaines_secondaires",
                    models.JSONField(
                        blank=True, default=list, verbose_name="domaines secondaires"
                    ),
                ),
                (
                    "formations",
                    models.JSONField(
                        blank=True, default=list, verbose_name="parcours académique"
                    ),
                ),
                (
                    "experiences",
                    models.JSONField(
                        blank=True,
                        default=list,
                        verbose_name="expériences professionnelles",
                    ),
                ),
                (
                    "projets",
                    models.JSONField(blank=True, default=list, verbose_name="projets"),
                ),
                (
                    "competences_techniques",
                    models.JSONField(
                        blank=True, default=list, verbose_name="compétences techniques"
                    ),
                ),
                (
                    "competences_personnelles",
                    models.JSONField(
                        blank=True,
                        default=list,
                        verbose_name="compétences personnelles",
                    ),
                ),
                (
                    "centres_interet",
                    models.JSONField(
                        blank=True, default=list, verbose_name="centres d'intérêt"
                    ),
                ),
                (
                    "apprentissages",
                    models.JSONField(
                        blank=True,
                        default=list,
                        verbose_name="domaines d'apprentissage souhaités",
                    ),
                ),
                (
                    "objectifs",
                    models.TextField(
                        blank=True, verbose_name="objectifs professionnels"
                    ),
                ),
                (
                    "cv_fichier",
                    models.FileField(
                        blank=True,
                        upload_to=profils.models.chemin_cv,
                        verbose_name="CV importé",
                    ),
                ),
                (
                    "cv_nom_original",
                    models.CharField(
                        blank=True,
                        max_length=255,
                        verbose_name="nom du fichier importé",
                    ),
                ),
                (
                    "cv_importe_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="importé le"
                    ),
                ),
                (
                    "cv_methode",
                    models.CharField(
                        blank=True, max_length=20, verbose_name="méthode d'extraction"
                    ),
                ),
                (
                    "cv_texte",
                    models.TextField(blank=True, verbose_name="texte extrait du CV"),
                ),
                (
                    "cree_le",
                    models.DateTimeField(auto_now_add=True, verbose_name="créée le"),
                ),
                (
                    "modifie_le",
                    models.DateTimeField(auto_now=True, verbose_name="modifiée le"),
                ),
                (
                    "utilisateur",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="fiche_profil",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="utilisateur",
                    ),
                ),
            ],
            options={
                "verbose_name": "fiche profil",
                "verbose_name_plural": "fiches profil",
            },
        ),
    ]
