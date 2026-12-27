from django.db import migrations, models


def marquer_existantes(apps, schema_editor):
    Actualite = apps.get_model("actualites", "Actualite")
    Actualite.objects.filter(statut="PUBLIE").update(notifiee=True)


class Migration(migrations.Migration):

    dependencies = [
        ("actualites", "0004_actualite_mots_cles"),
    ]

    operations = [
        migrations.AddField(
            model_name="actualite",
            name="notifiee",
            field=models.BooleanField(default=False, editable=False),
        ),
        migrations.RunPython(marquer_existantes, migrations.RunPython.noop),
    ]