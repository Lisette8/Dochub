from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("DocumentApp", "0002_initial"),
        ("actualites", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="actualite",
            name="documents",
            field=models.ManyToManyField(
                blank=True,
                related_name="actualites",
                to="DocumentApp.document",
                verbose_name="Documents associés",
            ),
        ),
    ]