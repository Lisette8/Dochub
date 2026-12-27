import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("actualites", "0002_actualite_documents"),
    ]

    operations = [
        migrations.CreateModel(
            name="ActualiteEmbedding",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("vecteur", models.BinaryField()),
                ("modele", models.CharField(max_length=120)),
                ("empreinte", models.CharField(max_length=64)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "actualite",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="embedding",
                        to="actualites.actualite",
                    ),
                ),
            ],
        ),
    ]