from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("actualites", "0003_actualiteembedding"),
    ]

    operations = [
        migrations.AddField(
            model_name="actualite",
            name="mots_cles",
            field=models.CharField(
                blank=True,
                help_text="Séparés par des virgules.",
                max_length=200,
                verbose_name="Mots-clés",
            ),
        ),
    ]