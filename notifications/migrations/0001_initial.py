import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Notification",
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
                    "niveau",
                    models.CharField(
                        choices=[
                            ("SUCCES", "Action réalisée"),
                            ("INFO", "Information"),
                            ("EVENEMENT", "Événement"),
                        ],
                        default="SUCCES",
                        max_length=10,
                        verbose_name="niveau",
                    ),
                ),
                ("titre", models.CharField(max_length=255, verbose_name="titre")),
                (
                    "lien",
                    models.CharField(blank=True, max_length=500, verbose_name="lien"),
                ),
                ("lue", models.BooleanField(default=False, verbose_name="lue")),
                (
                    "cree_le",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="le"
                    ),
                ),
                (
                    "utilisateur",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notifications_compte",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="utilisateur",
                    ),
                ),
            ],
            options={
                "verbose_name": "notification",
                "verbose_name_plural": "notifications",
                "ordering": ["-cree_le", "-pk"],
                "indexes": [
                    models.Index(
                        fields=["utilisateur", "-cree_le"], name="notif_user_date_idx"
                    )
                ],
            },
        ),
    ]
