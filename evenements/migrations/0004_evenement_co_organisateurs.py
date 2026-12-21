from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("evenements", "0003_evenement_plateforme_visio"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="evenement",
            name="co_organisateurs",
            field=models.ManyToManyField(
                blank=True,
                limit_choices_to={"role": "ADMIN"},
                related_name="evenements_coorganises",
                to=settings.AUTH_USER_MODEL,
                verbose_name="co-organisateurs",
            ),
        ),
        migrations.AlterField(
            model_name="notification",
            name="type",
            field=models.CharField(
                choices=[
                    ("INSCRIPTION", "Inscription confirmée"),
                    ("DESINSCRIPTION", "Inscription annulée"),
                    ("RAPPEL_J1", "Rappel (veille)"),
                    ("RAPPEL_H2", "Rappel (2 heures avant)"),
                    ("MODIFICATION", "Événement modifié"),
                    ("ANNULATION", "Événement annulé"),
                    ("RETABLISSEMENT", "Événement rétabli"),
                    ("SUPPRESSION", "Événement supprimé"),
                    ("LISTE_ATTENTE", "Liste d'attente"),
                    ("PLACE_PROPOSEE", "Place disponible"),
                    ("PLACE_EXPIREE", "Proposition expirée"),
                    ("AVIS_DEMANDE", "Donnez votre avis"),
                    ("COLLABORATION", "Co-organisation"),
                ],
                max_length=20,
                verbose_name="type",
            ),
        ),
    ]
