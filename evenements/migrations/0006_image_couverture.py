from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("evenements", "0005_ia01_carte_embeddings"),
    ]

    operations = [
        migrations.AddField(
            model_name="evenement",
            name="image_couverture",
            field=models.ImageField(
                blank=True,
                upload_to="evenements/couvertures/%Y/%m/",
                verbose_name="image de couverture",
            ),
        ),
    ]
