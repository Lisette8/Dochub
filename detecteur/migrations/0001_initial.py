import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("evenements", "0005_profil_recherche"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="EvaluationParticipant",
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
                    "respect_reglement",
                    models.CharField(
                        choices=[
                            ("OUI", "Oui"),
                            ("PARTIEL", "Partiellement"),
                            ("NON", "Non"),
                            ("NA", "Non applicable"),
                        ],
                        default="OUI",
                        max_length=8,
                        verbose_name="respect du règlement",
                    ),
                ),
                (
                    "respect_consignes",
                    models.CharField(
                        choices=[
                            ("OUI", "Oui"),
                            ("PARTIEL", "Partiellement"),
                            ("NON", "Non"),
                            ("NA", "Non applicable"),
                        ],
                        default="OUI",
                        max_length=8,
                        verbose_name="respect des consignes",
                    ),
                ),
                (
                    "participation_activites",
                    models.CharField(
                        choices=[
                            ("OUI", "Oui"),
                            ("PARTIEL", "Partiellement"),
                            ("NON", "Non"),
                            ("NA", "Non applicable"),
                        ],
                        default="OUI",
                        max_length=8,
                        verbose_name="participation aux activités",
                    ),
                ),
                (
                    "contribution_collective",
                    models.CharField(
                        choices=[
                            ("OUI", "Oui"),
                            ("PARTIEL", "Partiellement"),
                            ("NON", "Non"),
                            ("NA", "Non applicable"),
                        ],
                        default="NA",
                        max_length=8,
                        verbose_name="contribution au travail collectif",
                    ),
                ),
                (
                    "incident_documente",
                    models.BooleanField(
                        default=False, verbose_name="incident documenté"
                    ),
                ),
                (
                    "incident_description",
                    models.TextField(
                        blank=True, verbose_name="description de l'incident"
                    ),
                ),
                (
                    "commentaire",
                    models.TextField(blank=True, verbose_name="commentaire"),
                ),
                (
                    "version",
                    models.PositiveIntegerField(default=1, verbose_name="version"),
                ),
                (
                    "cree_le",
                    models.DateTimeField(auto_now_add=True, verbose_name="créée le"),
                ),
                (
                    "modifie_le",
                    models.DateTimeField(auto_now=True, verbose_name="modifiée le"),
                ),
                (
                    "auteur",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="evaluations_redigees",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="auteur",
                    ),
                ),
                (
                    "participation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="evaluation_admin",
                        to="evenements.participation",
                        verbose_name="participation",
                    ),
                ),
            ],
            options={
                "verbose_name": "évaluation d'un participant",
                "verbose_name_plural": "évaluations des participants",
                "ordering": ["-cree_le", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="JournalAudit",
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
                    "action",
                    models.CharField(
                        choices=[
                            ("ANALYSE", "Analyse calculée"),
                            ("CONSULTATION", "Analyse consultée"),
                            ("DECISION", "Décision"),
                            ("PRECISIONS", "Précisions demandées"),
                            ("REPONSE", "Réponse du participant"),
                            ("ALERTE", "Alerte technique"),
                            ("ALERTE_EXAMEN", "Alerte examinée"),
                            ("EVALUATION", "Évaluation enregistrée"),
                            ("RECTIFICATION", "Évaluation rectifiée"),
                        ],
                        max_length=15,
                        verbose_name="action",
                    ),
                ),
                ("resume", models.CharField(max_length=255, verbose_name="résumé")),
                (
                    "motif",
                    models.CharField(blank=True, max_length=500, verbose_name="motif"),
                ),
                (
                    "cree_le",
                    models.DateTimeField(
                        auto_now_add=True, db_index=True, verbose_name="le"
                    ),
                ),
                (
                    "acteur",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="actions_detecteur",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="acteur",
                    ),
                ),
                (
                    "evenement",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="journal_detecteur",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
                (
                    "participation",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="journal_detecteur",
                        to="evenements.participation",
                        verbose_name="participation",
                    ),
                ),
            ],
            options={
                "verbose_name": "entrée du journal d'audit",
                "verbose_name_plural": "journal d'audit",
                "ordering": ["-cree_le", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="RectificationEvaluation",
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
                ("avant", models.JSONField(default=dict, verbose_name="avant")),
                ("apres", models.JSONField(default=dict, verbose_name="après")),
                ("motif", models.CharField(max_length=500, verbose_name="motif")),
                ("cree_le", models.DateTimeField(auto_now_add=True, verbose_name="le")),
                (
                    "auteur",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="rectifications_evaluation",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="auteur",
                    ),
                ),
                (
                    "evaluation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="rectifications",
                        to="detecteur.evaluationparticipant",
                        verbose_name="évaluation",
                    ),
                ),
            ],
            options={
                "verbose_name": "rectification d'évaluation",
                "verbose_name_plural": "rectifications d'évaluation",
                "ordering": ["-cree_le", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="AlerteTechnique",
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
                ("regle", models.CharField(max_length=30, verbose_name="règle")),
                (
                    "gravite",
                    models.CharField(
                        choices=[
                            ("FAIBLE", "Faible"),
                            ("MOYENNE", "Moyenne"),
                            ("ELEVEE", "Élevée"),
                        ],
                        max_length=10,
                        verbose_name="gravité",
                    ),
                ),
                ("confiance", models.FloatField(verbose_name="confiance")),
                (
                    "nb_tentatives",
                    models.PositiveIntegerField(verbose_name="tentatives"),
                ),
                (
                    "periode_debut",
                    models.DateTimeField(verbose_name="début de la période"),
                ),
                ("periode_fin", models.DateTimeField(verbose_name="fin de la période")),
                (
                    "details",
                    models.JSONField(
                        blank=True, default=dict, verbose_name="éléments observés"
                    ),
                ),
                (
                    "statut",
                    models.CharField(
                        choices=[
                            ("OUVERTE", "À examiner"),
                            ("EXAMINEE", "Examinée"),
                            ("CLASSEE", "Classée sans suite"),
                        ],
                        default="OUVERTE",
                        max_length=10,
                        verbose_name="statut",
                    ),
                ),
                (
                    "examinee_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="examinée le"
                    ),
                ),
                (
                    "note_examen",
                    models.CharField(
                        blank=True, max_length=255, verbose_name="note d'examen"
                    ),
                ),
                (
                    "cree_le",
                    models.DateTimeField(auto_now_add=True, verbose_name="créée le"),
                ),
                (
                    "maj_le",
                    models.DateTimeField(auto_now=True, verbose_name="mise à jour le"),
                ),
                (
                    "evenement",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="alertes_techniques",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
                (
                    "examinee_par",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="alertes_examinees",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="examinée par",
                    ),
                ),
                (
                    "utilisateur",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="alertes_techniques",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="utilisateur",
                    ),
                ),
            ],
            options={
                "verbose_name": "alerte technique",
                "verbose_name_plural": "alertes techniques",
                "ordering": ["-periode_fin", "-pk"],
                "indexes": [
                    models.Index(
                        fields=["evenement", "statut"], name="det_alerte_evt_statut_idx"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="AnalyseInscription",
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
                    "statut",
                    models.CharField(
                        choices=[
                            ("EN_ATTENTE", "Analyse en attente"),
                            ("TERMINEE", "Analyse terminée"),
                            ("ERREUR", "Analyse indisponible"),
                        ],
                        default="EN_ATTENTE",
                        max_length=12,
                        verbose_name="statut",
                    ),
                ),
                (
                    "mode",
                    models.CharField(blank=True, max_length=12, verbose_name="méthode"),
                ),
                (
                    "coherence",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("ELEVEE", "Cohérence élevée"),
                            ("PERTINENTE", "Cohérence pertinente"),
                            ("A_CLARIFIER", "Cohérence à clarifier"),
                            ("INSUFFISANTE", "Informations insuffisantes"),
                        ],
                        max_length=12,
                        verbose_name="cohérence",
                    ),
                ),
                (
                    "coherence_score",
                    models.FloatField(
                        blank=True,
                        null=True,
                        verbose_name="estimation de correspondance",
                    ),
                ),
                (
                    "coherence_confiance",
                    models.FloatField(
                        blank=True, null=True, verbose_name="confiance de la cohérence"
                    ),
                ),
                (
                    "coherence_details",
                    models.JSONField(
                        blank=True, default=dict, verbose_name="détails de la cohérence"
                    ),
                ),
                (
                    "historique",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("AUCUN", "Aucun historique"),
                            ("FAVORABLE", "Historique favorable"),
                            ("NEUTRE", "Historique neutre"),
                            ("ISOLE", "Point d'attention isolé"),
                            ("A_EXAMINER", "Historique à examiner"),
                        ],
                        max_length=12,
                        verbose_name="historique",
                    ),
                ),
                (
                    "historique_details",
                    models.JSONField(
                        blank=True, default=dict, verbose_name="détails de l'historique"
                    ),
                ),
                (
                    "risque",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("FAIBLE", "Risque technique faible"),
                            ("INHABITUEL", "Activité inhabituelle détectée"),
                            ("ELEVE", "Activité automatisée probable"),
                        ],
                        max_length=12,
                        verbose_name="risque technique",
                    ),
                ),
                (
                    "risque_score",
                    models.FloatField(
                        blank=True, null=True, verbose_name="niveau de risque technique"
                    ),
                ),
                (
                    "risque_details",
                    models.JSONField(
                        blank=True, default=dict, verbose_name="détails du risque"
                    ),
                ),
                (
                    "clarification",
                    models.CharField(
                        choices=[
                            ("AUCUNE", "Aucune"),
                            ("PROPOSEE", "Proposée"),
                            ("DEMANDEE", "Demandée par l'organisateur"),
                            ("REPONDUE", "Répondue"),
                            ("IGNOREE", "Ignorée"),
                        ],
                        default="AUCUNE",
                        max_length=10,
                        verbose_name="clarification",
                    ),
                ),
                (
                    "question",
                    models.TextField(
                        blank=True, verbose_name="question de clarification"
                    ),
                ),
                (
                    "reponse",
                    models.TextField(blank=True, verbose_name="réponse du participant"),
                ),
                (
                    "reponse_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="répondu le"
                    ),
                ),
                (
                    "traitement",
                    models.CharField(
                        choices=[
                            ("A_TRAITER", "À traiter"),
                            ("PRECISIONS", "Précisions demandées"),
                            ("ACCEPTEE", "Acceptée"),
                            ("EN_ATTENTE", "Mise en attente"),
                            ("REFUSEE", "Refusée"),
                        ],
                        default="A_TRAITER",
                        max_length=12,
                        verbose_name="traitement",
                    ),
                ),
                (
                    "motif_decision",
                    models.CharField(
                        blank=True, max_length=500, verbose_name="motif de la décision"
                    ),
                ),
                (
                    "decide_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="décidé le"
                    ),
                ),
                (
                    "analyse_le",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="analysé le"
                    ),
                ),
                (
                    "cree_le",
                    models.DateTimeField(auto_now_add=True, verbose_name="créée le"),
                ),
                (
                    "maj_le",
                    models.DateTimeField(auto_now=True, verbose_name="mise à jour le"),
                ),
                (
                    "decide_par",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="decisions_inscription",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="décidé par",
                    ),
                ),
                (
                    "participation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="analyse_ia",
                        to="evenements.participation",
                        verbose_name="participation",
                    ),
                ),
            ],
            options={
                "verbose_name": "analyse d'inscription",
                "verbose_name_plural": "analyses d'inscription",
                "ordering": ["-cree_le", "-pk"],
                "indexes": [
                    models.Index(fields=["traitement"], name="det_analyse_trait_idx"),
                    models.Index(fields=["coherence"], name="det_analyse_coh_idx"),
                    models.Index(fields=["risque"], name="det_analyse_risque_idx"),
                ],
            },
        ),
        migrations.CreateModel(
            name="TentativeInscription",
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
                    "action",
                    models.CharField(
                        choices=[
                            ("INSCRIPTION", "Inscription"),
                            ("DESINSCRIPTION", "Désinscription"),
                            ("CONFIRMATION", "Confirmation de place"),
                        ],
                        max_length=15,
                        verbose_name="action",
                    ),
                ),
                ("succes", models.BooleanField(default=True, verbose_name="réussie")),
                (
                    "motif_echec",
                    models.CharField(
                        blank=True, max_length=120, verbose_name="motif de l'échec"
                    ),
                ),
                (
                    "empreinte_reseau",
                    models.CharField(
                        blank=True, max_length=32, verbose_name="empreinte réseau"
                    ),
                ),
                (
                    "empreinte_navigateur",
                    models.CharField(
                        blank=True, max_length=32, verbose_name="empreinte navigateur"
                    ),
                ),
                (
                    "cree_le",
                    models.DateTimeField(
                        auto_now_add=True, db_index=True, verbose_name="le"
                    ),
                ),
                (
                    "evenement",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="tentatives_inscription",
                        to="evenements.evenement",
                        verbose_name="événement",
                    ),
                ),
                (
                    "utilisateur",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="tentatives_inscription",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="utilisateur",
                    ),
                ),
            ],
            options={
                "verbose_name": "tentative d'inscription",
                "verbose_name_plural": "tentatives d'inscription",
                "ordering": ["-cree_le", "-pk"],
                "indexes": [
                    models.Index(
                        fields=["utilisateur", "cree_le"], name="det_tent_user_date_idx"
                    ),
                    models.Index(
                        fields=["evenement", "cree_le"], name="det_tent_evt_date_idx"
                    ),
                ],
            },
        ),
    ]
