from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("DocumentApp", "0002_documentversion"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="resume",
            field=models.TextField(
                blank=True, default="", verbose_name="Résumé généré par IA"
            ),
        ),
    ]
