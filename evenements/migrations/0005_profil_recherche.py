from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("evenements", "0004_evenement_co_organisateurs"),
    ]

    operations = [
        migrations.AddField(
            model_name="evenement",
            name="competences_visees",
            field=models.CharField(
                blank=True, max_length=500, verbose_name="compétences recherchées"
            ),
        ),
        migrations.AddField(
            model_name="evenement",
            name="domaine",
            field=models.CharField(blank=True, max_length=120, verbose_name="domaine"),
        ),
        migrations.AddField(
            model_name="evenement",
            name="niveau_requis",
            field=models.CharField(
                blank=True,
                choices=[
                    ("TOUS", "Tous niveaux"),
                    ("DEBUTANT", "Débutant"),
                    ("INTERMEDIAIRE", "Intermédiaire"),
                    ("AVANCE", "Avancé"),
                ],
                max_length=15,
                verbose_name="niveau requis",
            ),
        ),
        migrations.AddField(
            model_name="evenement",
            name="objectifs",
            field=models.TextField(blank=True, verbose_name="objectifs"),
        ),
        migrations.AddField(
            model_name="evenement",
            name="prerequis",
            field=models.TextField(blank=True, verbose_name="prérequis"),
        ),
        migrations.AddField(
            model_name="evenement",
            name="public_cible",
            field=models.CharField(
                blank=True, max_length=255, verbose_name="public cible"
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
                    ("PRECISIONS", "Précisions demandées"),
                ],
                max_length=20,
                verbose_name="type",
            ),
        ),
    ]
