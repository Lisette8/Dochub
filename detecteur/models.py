from django.conf import settings
from django.db import models

from evenements.models import Evenement, Participation


class TentativeInscription(models.Model):
    class Action(models.TextChoices):
        INSCRIPTION = "INSCRIPTION", "Inscription"
        DESINSCRIPTION = "DESINSCRIPTION", "Désinscription"
        CONFIRMATION = "CONFIRMATION", "Confirmation de place"

    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tentatives_inscription",
        verbose_name="utilisateur",
    )
    evenement = models.ForeignKey(
        Evenement, on_delete=models.CASCADE, related_name="tentatives_inscription", verbose_name="événement",
    )
    action = models.CharField("action", max_length=15, choices=Action.choices)
    succes = models.BooleanField("réussie", default=True)
    motif_echec = models.CharField("motif de l'échec", max_length=120, blank=True)
    empreinte_reseau = models.CharField("empreinte réseau", max_length=32, blank=True)
    empreinte_navigateur = models.CharField("empreinte navigateur", max_length=32, blank=True)
    cree_le = models.DateTimeField("le", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "tentative d'inscription"
        verbose_name_plural = "tentatives d'inscription"
        ordering = ["-cree_le", "-pk"]
        indexes = [
            models.Index(fields=["utilisateur", "cree_le"], name="det_tent_user_date_idx"),
            models.Index(fields=["evenement", "cree_le"], name="det_tent_evt_date_idx"),
        ]

    def __str__(self):
        return f"{self.get_action_display()} · {self.utilisateur_id} · {self.evenement_id}"


class AlerteTechnique(models.Model):
    class Gravite(models.TextChoices):
        FAIBLE = "FAIBLE", "Faible"
        MOYENNE = "MOYENNE", "Moyenne"
        ELEVEE = "ELEVEE", "Élevée"

    class Statut(models.TextChoices):
        OUVERTE = "OUVERTE", "À examiner"
        EXAMINEE = "EXAMINEE", "Examinée"
        CLASSEE = "CLASSEE", "Classée sans suite"

    evenement = models.ForeignKey(
        Evenement, on_delete=models.CASCADE, related_name="alertes_techniques", verbose_name="événement",
    )
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
        related_name="alertes_techniques", verbose_name="utilisateur",
    )
    regle = models.CharField("règle", max_length=30)
    gravite = models.CharField("gravité", max_length=10, choices=Gravite.choices)
    confiance = models.FloatField("confiance")
    nb_tentatives = models.PositiveIntegerField("tentatives")
    periode_debut = models.DateTimeField("début de la période")
    periode_fin = models.DateTimeField("fin de la période")
    details = models.JSONField("éléments observés", default=dict, blank=True)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices, default=Statut.OUVERTE)
    examinee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="alertes_examinees", verbose_name="examinée par",
    )
    examinee_le = models.DateTimeField("examinée le", null=True, blank=True)
    note_examen = models.CharField("note d'examen", max_length=255, blank=True)
    cree_le = models.DateTimeField("créée le", auto_now_add=True)
    maj_le = models.DateTimeField("mise à jour le", auto_now=True)

    class Meta:
        verbose_name = "alerte technique"
        verbose_name_plural = "alertes techniques"
        ordering = ["-periode_fin", "-pk"]
        indexes = [models.Index(fields=["evenement", "statut"], name="det_alerte_evt_statut_idx")]

    def __str__(self):
        return f"{self.regle} · {self.evenement_id} · {self.get_gravite_display()}"

    @property
    def libelle(self):
        from .technique import libelle_regle

        return libelle_regle(self.regle)

    @property
    def confiance_pct(self):
        return round(self.confiance * 100)


class AnalyseInscription(models.Model):
    class Statut(models.TextChoices):
        EN_ATTENTE = "EN_ATTENTE", "Analyse en attente"
        TERMINEE = "TERMINEE", "Analyse terminée"
        ERREUR = "ERREUR", "Analyse indisponible"

    class Coherence(models.TextChoices):
        ELEVEE = "ELEVEE", "Cohérence élevée"
        PERTINENTE = "PERTINENTE", "Cohérence pertinente"
        A_CLARIFIER = "A_CLARIFIER", "Cohérence à clarifier"
        INSUFFISANTE = "INSUFFISANTE", "Informations insuffisantes"

    class Historique(models.TextChoices):
        AUCUN = "AUCUN", "Aucun historique"
        FAVORABLE = "FAVORABLE", "Historique favorable"
        NEUTRE = "NEUTRE", "Historique neutre"
        ISOLE = "ISOLE", "Point d'attention isolé"
        A_EXAMINER = "A_EXAMINER", "Historique à examiner"

    class Risque(models.TextChoices):
        FAIBLE = "FAIBLE", "Risque technique faible"
        INHABITUEL = "INHABITUEL", "Activité inhabituelle détectée"
        ELEVE = "ELEVE", "Activité automatisée probable"

    class Traitement(models.TextChoices):
        A_TRAITER = "A_TRAITER", "À traiter"
        PRECISIONS = "PRECISIONS", "Précisions demandées"
        ACCEPTEE = "ACCEPTEE", "Acceptée"
        EN_ATTENTE = "EN_ATTENTE", "Mise en attente"
        REFUSEE = "REFUSEE", "Refusée"

    class Clarification(models.TextChoices):
        AUCUNE = "AUCUNE", "Aucune"
        PROPOSEE = "PROPOSEE", "Proposée"
        DEMANDEE = "DEMANDEE", "Demandée par l'organisateur"
        REPONDUE = "REPONDUE", "Répondue"
        IGNOREE = "IGNOREE", "Ignorée"

    participation = models.OneToOneField(
        Participation, on_delete=models.CASCADE, related_name="analyse_ia", verbose_name="participation",
    )
    statut = models.CharField("statut", max_length=12, choices=Statut.choices, default=Statut.EN_ATTENTE)
    mode = models.CharField("méthode", max_length=12, blank=True)
    coherence = models.CharField("cohérence", max_length=12, choices=Coherence.choices, blank=True)
    coherence_score = models.FloatField("estimation de correspondance", null=True, blank=True)
    coherence_confiance = models.FloatField("confiance de la cohérence", null=True, blank=True)
    coherence_details = models.JSONField("détails de la cohérence", default=dict, blank=True)
    historique = models.CharField("historique", max_length=12, choices=Historique.choices, blank=True)
    historique_details = models.JSONField("détails de l'historique", default=dict, blank=True)
    risque = models.CharField("risque technique", max_length=12, choices=Risque.choices, blank=True)
    risque_score = models.FloatField("niveau de risque technique", null=True, blank=True)
    risque_details = models.JSONField("détails du risque", default=dict, blank=True)
    clarification = models.CharField(
        "clarification", max_length=10, choices=Clarification.choices, default=Clarification.AUCUNE,
    )
    question = models.TextField("question de clarification", blank=True)
    reponse = models.TextField("réponse du participant", blank=True)
    reponse_le = models.DateTimeField("répondu le", null=True, blank=True)
    traitement = models.CharField("traitement", max_length=12, choices=Traitement.choices, default=Traitement.A_TRAITER)
    motif_decision = models.CharField("motif de la décision", max_length=500, blank=True)
    decide_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="decisions_inscription", verbose_name="décidé par",
    )
    decide_le = models.DateTimeField("décidé le", null=True, blank=True)
    analyse_le = models.DateTimeField("analysé le", null=True, blank=True)
    cree_le = models.DateTimeField("créée le", auto_now_add=True)
    maj_le = models.DateTimeField("mise à jour le", auto_now=True)

    class Meta:
        verbose_name = "analyse d'inscription"
        verbose_name_plural = "analyses d'inscription"
        ordering = ["-cree_le", "-pk"]
        indexes = [
            models.Index(fields=["traitement"], name="det_analyse_trait_idx"),
            models.Index(fields=["coherence"], name="det_analyse_coh_idx"),
            models.Index(fields=["risque"], name="det_analyse_risque_idx"),
        ]

    def __str__(self):
        return f"Analyse · participation {self.participation_id}"

    @property
    def coherence_pct(self):
        return None if self.coherence_score is None else round(self.coherence_score * 100)

    @property
    def risque_pct(self):
        return None if self.risque_score is None else round(self.risque_score * 100)

    @property
    def confiance_libelle(self):
        valeur = self.coherence_confiance
        if valeur is None:
            return "—"
        return "Élevée" if valeur >= 0.7 else "Moyenne" if valeur >= 0.4 else "Faible"

    @property
    def question_visible(self):
        return self.clarification in (self.Clarification.PROPOSEE, self.Clarification.DEMANDEE) and bool(self.question)


class Critere(models.TextChoices):
    OUI = "OUI", "Oui"
    PARTIEL = "PARTIEL", "Partiellement"
    NON = "NON", "Non"
    NA = "NA", "Non applicable"


CRITERES_EVALUATION = [
    ("respect_reglement", "Respect du règlement"),
    ("respect_consignes", "Respect des consignes"),
    ("participation_activites", "Participation aux activités"),
    ("contribution_collective", "Contribution au travail collectif"),
]


class EvaluationParticipant(models.Model):
    participation = models.OneToOneField(
        Participation, on_delete=models.CASCADE, related_name="evaluation_admin", verbose_name="participation",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="evaluations_redigees",
        verbose_name="auteur",
    )
    respect_reglement = models.CharField("respect du règlement", max_length=8, choices=Critere.choices, default=Critere.OUI)
    respect_consignes = models.CharField("respect des consignes", max_length=8, choices=Critere.choices, default=Critere.OUI)
    participation_activites = models.CharField(
        "participation aux activités", max_length=8, choices=Critere.choices, default=Critere.OUI,
    )
    contribution_collective = models.CharField(
        "contribution au travail collectif", max_length=8, choices=Critere.choices, default=Critere.NA,
    )
    incident_documente = models.BooleanField("incident documenté", default=False)
    incident_description = models.TextField("description de l'incident", blank=True)
    commentaire = models.TextField("commentaire", blank=True)
    version = models.PositiveIntegerField("version", default=1)
    cree_le = models.DateTimeField("créée le", auto_now_add=True)
    modifie_le = models.DateTimeField("modifiée le", auto_now=True)

    class Meta:
        verbose_name = "évaluation d'un participant"
        verbose_name_plural = "évaluations des participants"
        ordering = ["-cree_le", "-pk"]

    def __str__(self):
        return f"Évaluation · participation {self.participation_id}"

    def valeurs(self):
        return {
            **{nom: getattr(self, nom) for nom, _ in CRITERES_EVALUATION},
            "incident_documente": self.incident_documente,
            "incident_description": self.incident_description,
            "commentaire": self.commentaire,
        }

    @property
    def criteres_affiches(self):
        return [(libelle, getattr(self, nom), getattr(self, f"get_{nom}_display")()) for nom, libelle in CRITERES_EVALUATION]

    @property
    def points_negatifs(self):
        return sum(1 for nom, _ in CRITERES_EVALUATION if getattr(self, nom) == Critere.NON) + int(self.incident_documente)


class RectificationEvaluation(models.Model):
    evaluation = models.ForeignKey(
        EvaluationParticipant, on_delete=models.CASCADE, related_name="rectifications", verbose_name="évaluation",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="rectifications_evaluation",
        verbose_name="auteur",
    )
    avant = models.JSONField("avant", default=dict)
    apres = models.JSONField("après", default=dict)
    motif = models.CharField("motif", max_length=500)
    cree_le = models.DateTimeField("le", auto_now_add=True)

    class Meta:
        verbose_name = "rectification d'évaluation"
        verbose_name_plural = "rectifications d'évaluation"
        ordering = ["-cree_le", "-pk"]

    @property
    def champs_modifies(self):
        libelles = dict(CRITERES_EVALUATION)
        libelles.update({
            "incident_documente": "Incident documenté",
            "incident_description": "Description de l'incident",
            "commentaire": "Commentaire",
        })
        return [libelles.get(c, c) for c in self.apres if self.avant.get(c) != self.apres.get(c)]


class JournalAudit(models.Model):
    class Action(models.TextChoices):
        ANALYSE = "ANALYSE", "Analyse calculée"
        CONSULTATION = "CONSULTATION", "Analyse consultée"
        DECISION = "DECISION", "Décision"
        PRECISIONS = "PRECISIONS", "Précisions demandées"
        REPONSE = "REPONSE", "Réponse du participant"
        ALERTE = "ALERTE", "Alerte technique"
        ALERTE_EXAMEN = "ALERTE_EXAMEN", "Alerte examinée"
        EVALUATION = "EVALUATION", "Évaluation enregistrée"
        RECTIFICATION = "RECTIFICATION", "Évaluation rectifiée"

    acteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="actions_detecteur", verbose_name="acteur",
    )
    action = models.CharField("action", max_length=15, choices=Action.choices)
    evenement = models.ForeignKey(
        Evenement, on_delete=models.SET_NULL, null=True, blank=True, related_name="journal_detecteur",
        verbose_name="événement",
    )
    participation = models.ForeignKey(
        Participation, on_delete=models.SET_NULL, null=True, blank=True, related_name="journal_detecteur",
        verbose_name="participation",
    )
    resume = models.CharField("résumé", max_length=255)
    motif = models.CharField("motif", max_length=500, blank=True)
    cree_le = models.DateTimeField("le", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "entrée du journal d'audit"
        verbose_name_plural = "journal d'audit"
        ordering = ["-cree_le", "-pk"]

    def __str__(self):
        return f"{self.get_action_display()} · {self.resume}"
