from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("evenements", "0002_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="evenement",
            name="plateforme_visio",
            field=models.CharField(
                blank=True,
                choices=[
                    ("GOOGLE_MEET", "Google Meet"),
                    ("TEAMS", "Microsoft Teams"),
                    ("ZOOM", "Zoom"),
                    ("AUTRE", "Autre lien"),
                ],
                default="",
                max_length=12,
                verbose_name="plateforme de visioconférence",
            ),
        ),
    ]
