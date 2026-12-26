import os
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.db.models import Max
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from evenements.models import Evenement

DELAI_BLOCAGE = timedelta(minutes=15)


class StockagePrive(FileSystemStorage):
    @property
    def base_location(self):
        return settings.DEFIS_STOCKAGE

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise ValueError("Fichier privé.")


def stockage_prive():
    return StockagePrive()


def chemin_ressource(instance, nom):
    return f"ressources/{uuid.uuid4().hex}{Path(nom).suffix.lower()}"


class Moment(models.TextChoices):
    PENDANT = "PENDANT", "Pendant l'événement"
    APRES = "APRES", "Après l'événement"
    TOUJOURS = "TOUJOURS", "Pendant et après"


class Difficulte(models.TextChoices):
    FACILE = "FACILE", "Facile"
    INTERMEDIAIRE = "INTERMEDIAIRE", "Intermédiaire"
    DIFFICILE = "DIFFICILE", "Difficile"


class Langue(models.TextChoices):
    FR = "fr", "Français"
    EN = "en", "Anglais"
    AR = "ar", "Arabe"


class TypeDefi(models.TextChoices):
    QCM = "QCM", "QCM"
    VRAI_FAUX = "VRAI_FAUX", "Vrai ou faux"
    COURTE = "COURTE", "Réponse courte"
    SCENARIO = "SCENARIO", "Scénario interactif"
    ETAPES = "ETAPES", "Défi par étapes"
    ASSOCIATION = "ASSOCIATION", "Association ou classement"
    REFLEXION = "REFLEXION", "Réflexion"


class Ressource(models.Model):
    class Type(models.TextChoices):
        DOCUMENT = "DOCUMENT", "Document"
        VIDEO = "VIDEO", "Vidéo"
        SITE = "SITE", "Site web"
        PRESENTATION = "PRESENTATION", "Présentation"
        APPLICATION = "APPLICATION", "Application"
        DOCUMENTATION = "DOCUMENTATION", "Documentation"

    class Analyse(models.TextChoices):
        ATTENTE = "ATTENTE", "En attente d'analyse"
        EN_COURS = "EN_COURS", "Analyse en cours"
        TERMINEE = "TERMINEE", "Analyse terminée"
        INACCESSIBLE = "INACCESSIBLE", "Accès impossible"
        PARTIELLE = "PARTIELLE", "Extraction partielle"
        ECHEC = "ECHEC", "Échec de l'analyse"

    evenement = models.ForeignKey(
        Evenement, on_delete=models.CASCADE, null=True, blank=True, related_name="ressources", verbose_name="événement",
    )
    type = models.CharField("type", max_length=15, choices=Type.choices, default=Type.DOCUMENT)
    titre = models.CharField("titre", max_length=200)
    description = models.TextField("description", blank=True)
    url = models.URLField("lien", max_length=1000, blank=True)
    fichier = models.FileField("fichier", storage=stockage_prive, upload_to=chemin_ressource, blank=True, max_length=255)
    nom_original = models.CharField("nom du fichier", max_length=255, blank=True)
    type_mime = models.CharField("type MIME", max_length=120, blank=True)
    taille = models.PositiveIntegerField("taille", default=0)
    texte_fourni = models.TextField("transcription", blank=True)
    active = models.BooleanField("active", default=True)
    analyse = models.CharField("analyse", max_length=15, choices=Analyse.choices, default=Analyse.ATTENTE)
    message_analyse = models.CharField("message d'analyse", max_length=500, blank=True)
    empreinte = models.CharField("empreinte", max_length=64, blank=True)
    empreinte_analysee = models.CharField("empreinte analysée", max_length=64, blank=True)
    essais = models.PositiveIntegerField("analyses lancées", default=0)
    analyse_debut = models.DateTimeField("analyse lancée le", null=True, blank=True)
    analysee_le = models.DateTimeField("analysée le", null=True, blank=True)
    ajoutee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="ressources_ajoutees",
        verbose_name="ajoutée par",
    )
    created_at = models.DateTimeField("ajoutée le", auto_now_add=True)
    updated_at = models.DateTimeField("modifiée le", auto_now=True)

    class Meta:
        verbose_name = "ressource"
        verbose_name_plural = "ressources"
        ordering = ["created_at", "pk"]

    def __str__(self):
        return self.titre

    @property
    def en_analyse(self):
        return self.analyse in (self.Analyse.ATTENTE, self.Analyse.EN_COURS) and not self.est_bloquee

    @property
    def est_bloquee(self):
        if self.analyse not in (self.Analyse.ATTENTE, self.Analyse.EN_COURS):
            return False
        return (self.analyse_debut or self.updated_at) < timezone.now() - DELAI_BLOCAGE

    @property
    def est_exploitable(self):
        return self.active and self.analyse in (self.Analyse.TERMINEE, self.Analyse.PARTIELLE)


@receiver(post_delete, sender=Ressource, dispatch_uid="defis_fichier_ressource")
def supprimer_fichier(sender, instance, **kwargs):
    if instance.fichier:
        instance.fichier.delete(save=False)


class ExtraitRessource(models.Model):
    ressource = models.ForeignKey(Ressource, on_delete=models.CASCADE, related_name="extraits", verbose_name="ressource")
    ordre = models.PositiveIntegerField("ordre")
    repere = models.CharField("repère", max_length=120, blank=True)
    texte = models.TextField("texte")

    class Meta:
        verbose_name = "extrait"
        verbose_name_plural = "extraits"
        ordering = ["ressource", "ordre"]
        constraints = [models.UniqueConstraint(fields=["ressource", "ordre"], name="unique_extrait_ordre")]

    def __str__(self):
        return f"{self.ressource_id} · {self.repere}"


class ConfigurationDefis(models.Model):
    class Niveau(models.TextChoices):
        FACILE = "FACILE", "Facile"
        INTERMEDIAIRE = "INTERMEDIAIRE", "Intermédiaire"
        DIFFICILE = "DIFFICILE", "Difficile"
        PROGRESSIF = "PROGRESSIF", "Progressif"

    class Visibilite(models.TextChoices):
        PUBLIC = "PUBLIC", "Tous les utilisateurs"
        PARTICIPANTS = "PARTICIPANTS", "Participants de l'événement"
        GESTION = "GESTION", "Organisateurs seulement"

    class Generation(models.TextChoices):
        INACTIVE = "INACTIVE", "Aucune génération"
        EN_COURS = "EN_COURS", "Génération en cours"
        TERMINEE = "TERMINEE", "Génération terminée"
        NON_ADAPTE = "NON_ADAPTE", "Défis non recommandés"
        ECHEC = "ECHEC", "Échec de la génération"

    evenement = models.OneToOneField(
        Evenement, on_delete=models.CASCADE, related_name="configuration_defis", verbose_name="événement",
    )
    active = models.BooleanField("défis activés", default=False)
    nombre = models.PositiveSmallIntegerField("nombre de défis", default=5)
    types = models.JSONField("types", default=list)
    difficulte = models.CharField("difficulté", max_length=15, choices=Niveau.choices, default=Niveau.PROGRESSIF)
    langue = models.CharField("langue", max_length=2, choices=Langue.choices, default=Langue.FR)
    duree = models.PositiveSmallIntegerField("durée par défi", default=10)
    duree_limitee = models.BooleanField("durée limitée", default=False)
    public_cible = models.CharField("public cible", max_length=255, blank=True)
    objectifs = models.TextField("objectifs pédagogiques", blank=True)
    moment = models.CharField("moment", max_length=10, choices=Moment.choices, default=Moment.APRES)
    tentatives_max = models.PositiveSmallIntegerField("tentatives autorisées", default=1)
    adaptation = models.BooleanField("difficulté adaptative", default=False)
    classement = models.BooleanField("classement", default=False)
    classement_visibilite = models.CharField(
        "visibilité du classement", max_length=15, choices=Visibilite.choices, default=Visibilite.PARTICIPANTS,
    )
    classement_temps = models.BooleanField("temps pris en compte", default=False)
    generation = models.CharField("génération", max_length=12, choices=Generation.choices, default=Generation.INACTIVE)
    generation_message = models.CharField("message de génération", max_length=600, blank=True)
    generation_debut = models.DateTimeField("génération lancée le", null=True, blank=True)
    generation_jeton = models.CharField("jeton de génération", max_length=32, blank=True)
    updated_at = models.DateTimeField("modifiée le", auto_now=True)

    class Meta:
        verbose_name = "configuration des défis"
        verbose_name_plural = "configurations des défis"

    def __str__(self):
        return f"Défis · {self.evenement_id}"

    @property
    def en_generation(self):
        return (
            self.generation == self.Generation.EN_COURS and self.generation_debut is not None
            and self.generation_debut >= timezone.now() - DELAI_BLOCAGE
        )

    @property
    def generation_interrompue(self):
        return self.generation == self.Generation.EN_COURS and not self.en_generation


class Defi(models.Model):
    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        PUBLIE = "PUBLIE", "Publié"
        DESACTIVE = "DESACTIVE", "Désactivé"
        ARCHIVE = "ARCHIVE", "Archivé"
        REFUSE = "REFUSE", "Refusé"

    evenement = models.ForeignKey(Evenement, on_delete=models.CASCADE, related_name="defis", verbose_name="événement")
    famille = models.UUIDField("famille", default=uuid.uuid4, editable=False, db_index=True)
    version = models.PositiveIntegerField("version", default=1)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices, default=Statut.BROUILLON)
    type = models.CharField("type", max_length=12, choices=TypeDefi.choices)
    titre = models.CharField("titre", max_length=200)
    consigne = models.TextField("consigne")
    contexte = models.TextField("contexte", blank=True)
    difficulte = models.CharField("difficulté", max_length=15, choices=Difficulte.choices, default=Difficulte.FACILE)
    langue = models.CharField("langue", max_length=2, choices=Langue.choices, default=Langue.FR)
    explication = models.TextField("explication", blank=True)
    duree = models.PositiveSmallIntegerField("durée", default=10)
    duree_limitee = models.BooleanField("durée limitée", default=False)
    tentatives_max = models.PositiveSmallIntegerField("tentatives autorisées", default=1)
    moment = models.CharField("moment", max_length=10, choices=Moment.choices, default=Moment.APRES)
    description_seule = models.BooleanField("fondé sur la description seule", default=False)
    confiance = models.PositiveSmallIntegerField("confiance", default=0)
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="defis_crees",
        verbose_name="créé par",
    )
    publie_le = models.DateTimeField("publié le", null=True, blank=True)
    created_at = models.DateTimeField("créé le", auto_now_add=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)

    class Meta:
        verbose_name = "défi"
        verbose_name_plural = "défis"
        ordering = ["created_at", "pk"]
        constraints = [models.UniqueConstraint(fields=["famille", "version"], name="unique_defi_version")]
        indexes = [models.Index(fields=["evenement", "statut"], name="defi_evt_statut_idx")]

    def __str__(self):
        return f"{self.titre} (v{self.version})"

    @property
    def est_brouillon(self):
        return self.statut == self.Statut.BROUILLON

    @property
    def est_publie(self):
        return self.statut == self.Statut.PUBLIE

    @property
    def niveau_confiance(self):
        if self.confiance >= 75:
            return "élevée"
        return "moyenne" if self.confiance >= 45 else "faible"

    @property
    def bareme(self):
        return sum(q.points for q in self.questions.all())

    def prochaine_version(self):
        return (Defi.objects.filter(famille=self.famille).aggregate(m=Max("version"))["m"] or 0) + 1


class Question(models.Model):
    class Type(models.TextChoices):
        QCM = "QCM", "Choix"
        VRAI_FAUX = "VRAI_FAUX", "Vrai ou faux"
        COURTE = "COURTE", "Réponse courte"
        OUVERTE = "OUVERTE", "Réponse développée"
        ASSOCIATION = "ASSOCIATION", "Association"
        CLASSEMENT = "CLASSEMENT", "Mise en ordre"

    defi = models.ForeignKey(Defi, on_delete=models.CASCADE, related_name="questions", verbose_name="défi")
    ordre = models.PositiveSmallIntegerField("ordre")
    type = models.CharField("type", max_length=12, choices=Type.choices)
    enonce = models.TextField("énoncé")
    options = models.JSONField("propositions", default=dict, blank=True)
    solution = models.JSONField("solution", default=dict, blank=True)
    criteres = models.JSONField("critères", default=list, blank=True)
    explication = models.TextField("explication", blank=True)
    notion = models.CharField("notion", max_length=120, blank=True)
    points = models.PositiveSmallIntegerField("points", default=1)

    class Meta:
        verbose_name = "question"
        verbose_name_plural = "questions"
        ordering = ["defi", "ordre"]
        constraints = [models.UniqueConstraint(fields=["defi", "ordre"], name="unique_question_ordre")]

    def __str__(self):
        return f"{self.defi_id} · {self.ordre}"

    @property
    def est_redigee(self):
        return self.type in (self.Type.COURTE, self.Type.OUVERTE)


class ReferenceDefi(models.Model):
    defi = models.ForeignKey(Defi, on_delete=models.CASCADE, related_name="references", verbose_name="défi")
    ressource = models.ForeignKey(
        Ressource, on_delete=models.SET_NULL, null=True, blank=True, related_name="references", verbose_name="ressource",
    )
    source = models.CharField("source", max_length=200)
    repere = models.CharField("repère", max_length=120, blank=True)
    citation = models.TextField("citation")

    class Meta:
        verbose_name = "référence"
        verbose_name_plural = "références"
        ordering = ["defi", "pk"]

    def __str__(self):
        return f"{self.source} · {self.repere}"


class JournalDefi(models.Model):
    defi = models.ForeignKey(Defi, on_delete=models.CASCADE, related_name="journal", verbose_name="défi")
    action = models.CharField("action", max_length=60)
    detail = models.CharField("détail", max_length=500, blank=True)
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="auteur",
    )
    created_at = models.DateTimeField("le", auto_now_add=True)

    class Meta:
        verbose_name = "historique de défi"
        verbose_name_plural = "historique des défis"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.defi_id} · {self.action}"


class ProfilDefis(models.Model):
    evenement = models.ForeignKey(Evenement, on_delete=models.CASCADE, related_name="profils_defis", verbose_name="événement")
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profils_defis", verbose_name="utilisateur",
    )
    pseudonyme = models.CharField("pseudonyme", max_length=40)

    class Meta:
        verbose_name = "pseudonyme"
        verbose_name_plural = "pseudonymes"
        constraints = [
            models.UniqueConstraint(fields=["evenement", "utilisateur"], name="unique_profil_defis"),
            models.UniqueConstraint(fields=["evenement", "pseudonyme"], name="unique_pseudo_defis"),
        ]

    def __str__(self):
        return self.pseudonyme


class Tentative(models.Model):
    class Statut(models.TextChoices):
        EN_COURS = "EN_COURS", "En cours"
        SOUMISE = "SOUMISE", "Soumis"
        A_VERIFIER = "A_VERIFIER", "À vérifier"
        CORRIGEE = "CORRIGEE", "Corrigé"

    defi = models.ForeignKey(Defi, on_delete=models.CASCADE, related_name="tentatives", verbose_name="défi")
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tentatives_defis", verbose_name="participant",
    )
    numero = models.PositiveSmallIntegerField("numéro", default=1)
    statut = models.CharField("statut", max_length=12, choices=Statut.choices, default=Statut.EN_COURS)
    commencee_le = models.DateTimeField("commencée le", default=timezone.now)
    limite_le = models.DateTimeField("limite", null=True, blank=True)
    soumise_le = models.DateTimeField("soumise le", null=True, blank=True)
    corrigee_le = models.DateTimeField("corrigée le", null=True, blank=True)
    points = models.DecimalField("points", max_digits=6, decimal_places=2, default=0)
    points_max = models.PositiveIntegerField("barème", default=0)

    class Meta:
        verbose_name = "tentative"
        verbose_name_plural = "tentatives"
        ordering = ["-commencee_le", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["defi", "utilisateur", "numero"], name="unique_tentative_numero"),
        ]

    def __str__(self):
        return f"{self.utilisateur_id} · {self.defi_id} · {self.numero}"

    @property
    def est_en_cours(self):
        return self.statut == self.Statut.EN_COURS

    @property
    def est_expiree(self):
        return self.est_en_cours and self.limite_le is not None and self.limite_le <= timezone.now()

    @property
    def taux(self):
        return round(float(self.points) * 100 / self.points_max) if self.points_max else 0

    @property
    def secondes(self):
        return max(0, round((self.soumise_le - self.commencee_le).total_seconds())) if self.soumise_le else None


class Reponse(models.Model):
    class Statut(models.TextChoices):
        SAISIE = "SAISIE", "Saisie"
        A_CORRIGER = "A_CORRIGER", "À corriger"
        A_VERIFIER = "A_VERIFIER", "À vérifier"
        CORRIGEE = "CORRIGEE", "Corrigée"

    class Origine(models.TextChoices):
        AUTOMATIQUE = "AUTOMATIQUE", "Correction automatique"
        IA = "IA", "Proposition de l'IA"
        HUMAINE = "HUMAINE", "Organisateur"

    tentative = models.ForeignKey(Tentative, on_delete=models.CASCADE, related_name="reponses", verbose_name="tentative")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="reponses", verbose_name="question")
    contenu = models.JSONField("contenu", default=dict, blank=True)
    statut = models.CharField("statut", max_length=12, choices=Statut.choices, default=Statut.SAISIE)
    origine = models.CharField("origine", max_length=12, choices=Origine.choices, blank=True)
    points = models.DecimalField("points", max_digits=5, decimal_places=2, null=True, blank=True)
    retour = models.TextField("retour pédagogique", blank=True)
    justification = models.TextField("justification", blank=True)
    confiance = models.PositiveSmallIntegerField("confiance", null=True, blank=True)
    corrigee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name="corrigée par",
    )
    corrigee_le = models.DateTimeField("corrigée le", null=True, blank=True)

    class Meta:
        verbose_name = "réponse"
        verbose_name_plural = "réponses"
        ordering = ["tentative", "question__ordre"]
        constraints = [models.UniqueConstraint(fields=["tentative", "question"], name="unique_reponse_question")]

    def __str__(self):
        return f"{self.tentative_id} · {self.question_id}"
