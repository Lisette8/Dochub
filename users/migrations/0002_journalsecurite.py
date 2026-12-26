from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="JournalSecurite",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("CONNEXION_REUSSIE", "Connexion réussie"),
                            ("CONNEXION_ECHOUEE", "Connexion échouée"),
                            ("EMAIL_MODIFIE", "Adresse e-mail modifiée"),
                            ("MOT_DE_PASSE_MODIFIE", "Mot de passe modifié"),
                            ("DOUBLE_AUTH_ACTIVEE", "Double authentification activée"),
                            ("DOUBLE_AUTH_DESACTIVEE", "Double authentification désactivée"),
                            ("SESSIONS_DECONNECTEES", "Déconnexion des autres appareils"),
                            ("ACTION_ADMIN", "Action administrateur sur un compte"),
                        ],
                        db_index=True,
                        max_length=30,
                        verbose_name="action",
                    ),
                ),
                ("email_cible", models.CharField(blank=True, max_length=254, verbose_name="adresse e-mail")),
                ("adresse_ip", models.GenericIPAddressField(blank=True, null=True, verbose_name="adresse IP")),
                ("details", models.CharField(blank=True, max_length=255, verbose_name="détails")),
                ("cree_le", models.DateTimeField(db_index=True, default=django.utils.timezone.now, verbose_name="date")),
                (
                    "auteur",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="actions_securite_effectuees",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="effectué par",
                    ),
                ),
                (
                    "utilisateur",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="journal_securite",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="compte concerné",
                    ),
                ),
            ],
            options={
                "verbose_name": "entrée du journal de sécurité",
                "verbose_name_plural": "journal de sécurité",
                "ordering": ["-cree_le"],
            },
        ),
    ]
