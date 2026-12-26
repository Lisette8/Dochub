
import defis.models
import django.db.models.deletion
import django.utils.timezone
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("evenements", "0006_favoris_consultations"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ConfigurationDefis",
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
                    "active",
                    models.BooleanField(default=False, verbose_name="défis activés"),
                ),
                (
                    "nombre",
                    models.PositiveSmallIntegerField(
                        default=5, verbose_name="nombre de défis"
                    ),
                ),
                ("types", models.JSONField(default=list, verbose_name="types")),
                (
                    "difficulte",
                    models.CharField(
                        choices=[
                            ("FACILE", "Facile"),
                            ("INTERMEDIAIRE", "Intermédiaire"),
                            ("DIFFICILE", "Difficile"),
                            ("PROGRESSIF", "Progressif"),
                        ],
                        default="PROGRESSIF",
                        max_length=15,
                        verbose_name="difficulté",
                    ),
                ),
                (
                    "langue",
                    models.CharField(
                        choices=[
                            ("fr", "Français"),
                            ("en", "Anglais"),
                            ("ar", "Arabe"),
                        ],
                        default="fr",
                        max_length=2,
                        verbose_name="langue",
                    ),
                ),
                (
                    "duree",
                    models.PositiveSmallIntegerField(
                        default=10, verbose_name="durée par défi"
                    ),
                ),
                (
                    "duree_limitee",
                    models.BooleanField(default=False, verbose_name="durée limitée"),
                ),
                (
                    "public_cible",
                    models.CharField(
                        blank=True, max_length=255, verbose_name="public cible"
                    ),
                ),
                (
                    "objectifs",
                    models.TextField(blank=True, verbose_name="objectifs pédagogiques"),
                ),
                (
                    "moment",
                    models.CharField(
                        choices=[
                            ("PENDANT", "Pendant l'événement"),
                            ("APRES", "Après l'événement"),
                            ("TOUJOURS", "Pendant et après"),
                        ],
                        default="APRES",
                        max_length=10,
                        verbose_name="moment",
                    ),
                ),
                (
                    "tentatives_max",
                    models.PositiveSmallIntegerField(
                        default=1, verbose_name="tentatives autorisées"
                    ),
                ),
                (
                    "adaptation",
                    models.BooleanField(
                        default=False, verbose_name="difficulté adaptative"
                    ),
                ),
                (
                    "classement",
                    models.BooleanField(default=False, verbose_name="classement"),
                ),
                (
                    "classement_visibilite",
                    models.CharField(
                        choices=[
                            ("PUBLIC", "Tous les utilisateurs"),
                            ("PARTICIPANTS", "Participants de l'événement"),
                            ("GESTION", "Organisateurs seulement"),
                        ],
                        default="PARTICIPANTS",
                        max_length=15,
                        verbose_name="visibilité du classement",
                    ),
                ),
                (
                    "classement_temps",
                    models.BooleanField(
                        default=False, verbose_name="temps pris en compte"
                    ),
                ),
                (
                    "generation",
                    models.CharField(
                        choices=[
                            ("INACTIVE", "Aucune génération"),
                            ("EN_COURS", "Génération en cours"),
                            ("TERMINEE", "Génération terminée"),
                            ("NON_ADAPTE", "Défis non recommandés"),
                            ("ECHEC", "Échec de la génération"),
                        ],
                        default="INACTIVE",
                        max_length=12,
                        verbose_name="génération",
                    ),
                ),
                (
                    "generation_message",
                    models.CharField(
                        blank=True, max_length=600, verbose_name="message de génération"
                    ),
                ),
                (
                    "generation_debut",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="génération lancée le"
                    ),
                ),
                (
                    "generation_jeton",
                    models.CharField(
                        blank=True, max_length=32, verbose_name="jeton de génération"
                    ),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="modifiée le"),
                ),
                (
                    "evenement",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="configuration_defis",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
            ],
            options={
                "verbose_name": "configuration des défis",
                "verbose_name_plural": "configurations des défis",
            },
        ),
        migrations.CreateModel(
            name="Defi",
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
                    "famille",
                    models.UUIDField(
                        db_index=True,
                        default=uuid.uuid4,
                        editable=False,
                        verbose_name="famille",
                    ),
                ),
                (
                    "version",
                    models.PositiveIntegerField(default=1, verbose_name="version"),
                ),
                (
                    "statut",
                    models.CharField(
                        choices=[
                            ("BROUILLON", "Brouillon"),
                            ("PUBLIE", "Publié"),
                            ("DESACTIVE", "Désactivé"),
                            ("ARCHIVE", "Archivé"),
                            ("REFUSE", "Refusé"),
                        ],
                        default="BROUILLON",
                        max_length=10,
                        verbose_name="statut",
                    ),
                ),
                (
                    "type",
                    models.CharField(
                        choices=[
                            ("QCM", "QCM"),
                            ("VRAI_FAUX", "Vrai ou faux"),
                            ("COURTE", "Réponse courte"),
                            ("SCENARIO", "Scénario interactif"),
                            ("ETAPES", "Défi par étapes"),
                            ("ASSOCIATION", "Association ou classement"),
                            ("REFLEXION", "Réflexion"),
                        ],
                        max_length=12,
                        verbose_name="type",
                    ),
                ),
                ("titre", models.CharField(max_length=200, verbose_name="titre")),
                ("consigne", models.TextField(verbose_name="consigne")),
                ("contexte", models.TextField(blank=True, verbose_name="contexte")),
                (
                    "difficulte",
                    models.CharField(
                        choices=[
                            ("FACILE", "Facile"),
                            ("INTERMEDIAIRE", "Intermédiaire"),
                            ("DIFFICILE", "Difficile"),
                        ],
                        default="FACILE",
                        max_length=15,
                        verbose_name="difficulté",
                    ),
                ),
                (
                    "langue",
                    models.CharField(
                        choices=[
                            ("fr", "Français"),
                            ("en", "Anglais"),
                            ("ar", "Arabe"),
                        ],
                        default="fr",
                        max_length=2,
                        verbose_name="langue",
                    ),
                ),
                (
                    "explication",
                    models.TextField(blank=True, verbose_name="explication"),
                ),
                (
                    "duree",
                    models.PositiveSmallIntegerField(default=10, verbose_name="durée"),
                ),
                (
                    "duree_limitee",
                    models.BooleanField(default=False, verbose_name="durée limitée"),
                ),
                (
                    "tentatives_max",
                    models.PositiveSmallIntegerField(
                        default=1, verbose_name="tentatives autorisées"
                    ),
                ),
                (
                    "moment",
                    models.CharField(
                        choices=[
                            ("PENDANT", "Pendant l'événement"),
                            ("APRES", "Après l'événement"),
                            ("TOUJOURS", "Pendant et après"),
                        ],
                        default="APRES",
                        max_length=10,
                        verbose_name="moment",
                    ),
                ),
                (
                    "description_seule",
                    models.BooleanField(
                        default=False, verbose_name="fondé sur la description seule"
                    ),
                ),
                (
                    "confiance",
                    models.PositiveSmallIntegerField(
                        default=0, verbose_name="confiance"
                    ),
                ),
                (
                    "publie_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="publié le"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="créé le"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="modifié le"),
                ),
                (
                    "cree_par",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="defis_crees",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="créé par",
                    ),
                ),
                (
                    "evenement",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="defis",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
            ],
            options={
                "verbose_name": "défi",
                "verbose_name_plural": "défis",
                "ordering": ["created_at", "pk"],
            },
        ),
        migrations.CreateModel(
            name="JournalDefi",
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
                ("action", models.CharField(max_length=60, verbose_name="action")),
                (
                    "detail",
                    models.CharField(blank=True, max_length=500, verbose_name="détail"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="le"),
                ),
                (
                    "auteur",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="auteur",
                    ),
                ),
                (
                    "defi",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="journal",
                        to="defis.defi",
                        verbose_name="défi",
                    ),
                ),
            ],
            options={
                "verbose_name": "historique de défi",
                "verbose_name_plural": "historique des défis",
                "ordering": ["-created_at", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="ProfilDefis",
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
                    "pseudonyme",
                    models.CharField(max_length=40, verbose_name="pseudonyme"),
                ),
                (
                    "evenement",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="profils_defis",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
                (
                    "utilisateur",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="profils_defis",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="utilisateur",
                    ),
                ),
            ],
            options={
                "verbose_name": "pseudonyme",
                "verbose_name_plural": "pseudonymes",
            },
        ),
        migrations.CreateModel(
            name="Question",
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
                ("ordre", models.PositiveSmallIntegerField(verbose_name="ordre")),
                (
                    "type",
                    models.CharField(
                        choices=[
                            ("QCM", "Choix"),
                            ("VRAI_FAUX", "Vrai ou faux"),
                            ("COURTE", "Réponse courte"),
                            ("OUVERTE", "Réponse développée"),
                            ("ASSOCIATION", "Association"),
                            ("CLASSEMENT", "Mise en ordre"),
                        ],
                        max_length=12,
                        verbose_name="type",
                    ),
                ),
                ("enonce", models.TextField(verbose_name="énoncé")),
                (
                    "options",
                    models.JSONField(
                        blank=True, default=dict, verbose_name="propositions"
                    ),
                ),
                (
                    "solution",
                    models.JSONField(blank=True, default=dict, verbose_name="solution"),
                ),
                (
                    "criteres",
                    models.JSONField(blank=True, default=list, verbose_name="critères"),
                ),
                (
                    "explication",
                    models.TextField(blank=True, verbose_name="explication"),
                ),
                (
                    "notion",
                    models.CharField(blank=True, max_length=120, verbose_name="notion"),
                ),
                (
                    "points",
                    models.PositiveSmallIntegerField(default=1, verbose_name="points"),
                ),
                (
                    "defi",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="questions",
                        to="defis.defi",
                        verbose_name="défi",
                    ),
                ),
            ],
            options={
                "verbose_name": "question",
                "verbose_name_plural": "questions",
                "ordering": ["defi", "ordre"],
            },
        ),
        migrations.CreateModel(
            name="Ressource",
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
                    "type",
                    models.CharField(
                        choices=[
                            ("DOCUMENT", "Document"),
                            ("VIDEO", "Vidéo"),
                            ("SITE", "Site web"),
                            ("PRESENTATION", "Présentation"),
                            ("APPLICATION", "Application"),
                            ("DOCUMENTATION", "Documentation"),
                        ],
                        default="DOCUMENT",
                        max_length=15,
                        verbose_name="type",
                    ),
                ),
                ("titre", models.CharField(max_length=200, verbose_name="titre")),
                (
                    "description",
                    models.TextField(blank=True, verbose_name="description"),
                ),
                (
                    "url",
                    models.URLField(blank=True, max_length=1000, verbose_name="lien"),
                ),
                (
                    "fichier",
                    models.FileField(
                        blank=True,
                        max_length=255,
                        storage=defis.models.stockage_prive,
                        upload_to=defis.models.chemin_ressource,
                        verbose_name="fichier",
                    ),
                ),
                (
                    "nom_original",
                    models.CharField(
                        blank=True, max_length=255, verbose_name="nom du fichier"
                    ),
                ),
                (
                    "type_mime",
                    models.CharField(
                        blank=True, max_length=120, verbose_name="type MIME"
                    ),
                ),
                (
                    "taille",
                    models.PositiveIntegerField(default=0, verbose_name="taille"),
                ),
                (
                    "texte_fourni",
                    models.TextField(blank=True, verbose_name="transcription"),
                ),
                ("active", models.BooleanField(default=True, verbose_name="active")),
                (
                    "analyse",
                    models.CharField(
                        choices=[
                            ("ATTENTE", "En attente d'analyse"),
                            ("EN_COURS", "Analyse en cours"),
                            ("TERMINEE", "Analyse terminée"),
                            ("INACCESSIBLE", "Accès impossible"),
                            ("PARTIELLE", "Extraction partielle"),
                            ("ECHEC", "Échec de l'analyse"),
                        ],
                        default="ATTENTE",
                        max_length=15,
                        verbose_name="analyse",
                    ),
                ),
                (
                    "message_analyse",
                    models.CharField(
                        blank=True, max_length=500, verbose_name="message d'analyse"
                    ),
                ),
                (
                    "empreinte",
                    models.CharField(
                        blank=True, max_length=64, verbose_name="empreinte"
                    ),
                ),
                (
                    "empreinte_analysee",
                    models.CharField(
                        blank=True, max_length=64, verbose_name="empreinte analysée"
                    ),
                ),
                (
                    "essais",
                    models.PositiveIntegerField(
                        default=0, verbose_name="analyses lancées"
                    ),
                ),
                (
                    "analyse_debut",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="analyse lancée le"
                    ),
                ),
                (
                    "analysee_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="analysée le"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="ajoutée le"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="modifiée le"),
                ),
                (
                    "ajoutee_par",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="ressources_ajoutees",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="ajoutée par",
                    ),
                ),
                (
                    "evenement",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="ressources",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
            ],
            options={
                "verbose_name": "ressource",
                "verbose_name_plural": "ressources",
                "ordering": ["created_at", "pk"],
            },
        ),
        migrations.CreateModel(
            name="ReferenceDefi",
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
                ("source", models.CharField(max_length=200, verbose_name="source")),
                (
                    "repere",
                    models.CharField(blank=True, max_length=120, verbose_name="repère"),
                ),
                ("citation", models.TextField(verbose_name="citation")),
                (
                    "defi",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="references",
                        to="defis.defi",
                        verbose_name="défi",
                    ),
                ),
                (
                    "ressource",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="references",
                        to="defis.ressource",
                        verbose_name="ressource",
                    ),
                ),
            ],
            options={
                "verbose_name": "référence",
                "verbose_name_plural": "références",
                "ordering": ["defi", "pk"],
            },
        ),
        migrations.CreateModel(
            name="ExtraitRessource",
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
                ("ordre", models.PositiveIntegerField(verbose_name="ordre")),
                (
                    "repere",
                    models.CharField(blank=True, max_length=120, verbose_name="repère"),
                ),
                ("texte", models.TextField(verbose_name="texte")),
                (
                    "ressource",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="extraits",
                        to="defis.ressource",
                        verbose_name="ressource",
                    ),
                ),
            ],
            options={
                "verbose_name": "extrait",
                "verbose_name_plural": "extraits",
                "ordering": ["ressource", "ordre"],
            },
        ),
        migrations.CreateModel(
            name="Tentative",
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
                    "numero",
                    models.PositiveSmallIntegerField(default=1, verbose_name="numéro"),
                ),
                (
                    "statut",
                    models.CharField(
                        choices=[
                            ("EN_COURS", "En cours"),
                            ("SOUMISE", "Soumis"),
                            ("A_VERIFIER", "À vérifier"),
                            ("CORRIGEE", "Corrigé"),
                        ],
                        default="EN_COURS",
                        max_length=12,
                        verbose_name="statut",
                    ),
                ),
                (
                    "commencee_le",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="commencée le"
                    ),
                ),
                (
                    "limite_le",
                    models.DateTimeField(blank=True, null=True, verbose_name="limite"),
                ),
                (
                    "soumise_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="soumise le"
                    ),
                ),
                (
                    "corrigee_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="corrigée le"
                    ),
                ),
                (
                    "points",
                    models.DecimalField(
                        decimal_places=2, default=0, max_digits=6, verbose_name="points"
                    ),
                ),
                (
                    "points_max",
                    models.PositiveIntegerField(default=0, verbose_name="barème"),
                ),
                (
                    "defi",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="tentatives",
                        to="defis.defi",
                        verbose_name="défi",
                    ),
                ),
                (
                    "utilisateur",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="tentatives_defis",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="participant",
                    ),
                ),
            ],
            options={
                "verbose_name": "tentative",
                "verbose_name_plural": "tentatives",
                "ordering": ["-commencee_le", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="Reponse",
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
                    "contenu",
                    models.JSONField(blank=True, default=dict, verbose_name="contenu"),
                ),
                (
                    "statut",
                    models.CharField(
                        choices=[
                            ("SAISIE", "Saisie"),
                            ("A_CORRIGER", "À corriger"),
                            ("A_VERIFIER", "À vérifier"),
                            ("CORRIGEE", "Corrigée"),
                        ],
                        default="SAISIE",
                        max_length=12,
                        verbose_name="statut",
                    ),
                ),
                (
                    "origine",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("AUTOMATIQUE", "Correction automatique"),
                            ("IA", "Proposition de l'IA"),
                            ("HUMAINE", "Organisateur"),
                        ],
                        max_length=12,
                        verbose_name="origine",
                    ),
                ),
                (
                    "points",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        max_digits=5,
                        null=True,
                        verbose_name="points",
                    ),
                ),
                (
                    "retour",
                    models.TextField(blank=True, verbose_name="retour pédagogique"),
                ),
                (
                    "justification",
                    models.TextField(blank=True, verbose_name="justification"),
                ),
                (
                    "confiance",
                    models.PositiveSmallIntegerField(
                        blank=True, null=True, verbose_name="confiance"
                    ),
                ),
                (
                    "corrigee_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="corrigée le"
                    ),
                ),
                (
                    "corrigee_par",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="corrigée par",
                    ),
                ),
                (
                    "question",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reponses",
                        to="defis.question",
                        verbose_name="question",
                    ),
                ),
                (
                    "tentative",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reponses",
                        to="defis.tentative",
                        verbose_name="tentative",
                    ),
                ),
            ],
            options={
                "verbose_name": "réponse",
                "verbose_name_plural": "réponses",
                "ordering": ["tentative", "question__ordre"],
            },
        ),
        migrations.AddIndex(
            model_name="defi",
            index=models.Index(
                fields=["evenement", "statut"], name="defi_evt_statut_idx"
            ),
        ),
        migrations.AddConstraint(
            model_name="defi",
            constraint=models.UniqueConstraint(
                fields=("famille", "version"), name="unique_defi_version"
            ),
        ),
        migrations.AddConstraint(
            model_name="profildefis",
            constraint=models.UniqueConstraint(
                fields=("evenement", "utilisateur"), name="unique_profil_defis"
            ),
        ),
        migrations.AddConstraint(
            model_name="profildefis",
            constraint=models.UniqueConstraint(
                fields=("evenement", "pseudonyme"), name="unique_pseudo_defis"
            ),
        ),
        migrations.AddConstraint(
            model_name="question",
            constraint=models.UniqueConstraint(
                fields=("defi", "ordre"), name="unique_question_ordre"
            ),
        ),
        migrations.AddConstraint(
            model_name="extraitressource",
            constraint=models.UniqueConstraint(
                fields=("ressource", "ordre"), name="unique_extrait_ordre"
            ),
        ),
        migrations.AddConstraint(
            model_name="tentative",
            constraint=models.UniqueConstraint(
                fields=("defi", "utilisateur", "numero"), name="unique_tentative_numero"
            ),
        ),
        migrations.AddConstraint(
            model_name="reponse",
            constraint=models.UniqueConstraint(
                fields=("tentative", "question"), name="unique_reponse_question"
            ),
        ),
    ]
