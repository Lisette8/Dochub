import re
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Count, FloatField, IntegerField, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from . import visio


def arrondir_note(valeur):
    """EV-11 : note moyenne arrondie à 1 décimale (4,333… -> 4,3 ; 4,25 -> 4,3), ou None."""
    if valeur is None:
        return None
    return Decimal(str(valeur)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def cle_lieu(lieu):
    from .recherche import sans_accents

    return " ".join(re.findall(r"\w+", sans_accents(lieu)))


class Evenement(models.Model):
    """
    Événement géré par un administrateur (US-12),
    consulté par les utilisateurs (US-13) qui peuvent s'y inscrire (US-28).

    EV-01 — cycle de vie :
      - statut ENREGISTRÉ en base : Brouillon / Publié / Annulé (choix de l'administrateur) ;
      - états CALCULÉS (jamais stockés) : À venir, En cours, Terminé, Complet.
      Un brouillon n'est visible que par les administrateurs.

    Brouillon : seul le titre est obligatoire.
    Publié : tous les champs sont obligatoires (voir erreurs_publication()).

    Catégorie « Autre » : la catégorie réelle est saisie dans `categorie_autre`.
    Mode « Hybride » : `planning_hybride` indique, pour chaque jour de l'événement,
    s'il se déroule en présentiel OU en ligne (jamais les deux le même jour), ex. :
        {"2026-12-05": "PRESENTIEL", "2026-12-06": "EN_LIGNE"}
    """

    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        PUBLIE = "PUBLIE", "Publié"
        ANNULE = "ANNULE", "Annulé"

    class Categorie(models.TextChoices):
        ATELIER = "ATELIER", "Atelier"
        CONFERENCE = "CONFERENCE", "Conférence"
        FORMATION = "FORMATION", "Formation"
        REUNION = "REUNION", "Réunion"
        HACKATHON = "HACKATHON", "Hackathon"
        SOCIAL = "SOCIAL", "Social / détente"
        AUTRE = "AUTRE", "Autre"

    class PlateformeVisio(models.TextChoices):
        GOOGLE_MEET = visio.GOOGLE_MEET, "Google Meet"
        TEAMS = visio.TEAMS, "Microsoft Teams"
        ZOOM = visio.ZOOM, "Zoom"
        AUTRE = visio.AUTRE, "Autre lien"

    class Mode(models.TextChoices):
        PRESENTIEL = "PRESENTIEL", "Présentiel"
        EN_LIGNE = "EN_LIGNE", "En ligne"
        HYBRIDE = "HYBRIDE", "Hybride"

    class Niveau(models.TextChoices):
        TOUS = "TOUS", "Tous niveaux"
        DEBUTANT = "DEBUTANT", "Débutant"
        INTERMEDIAIRE = "INTERMEDIAIRE", "Intermédiaire"
        AVANCE = "AVANCE", "Avancé"

    # Mode d'une journée d'un événement hybride : présentiel OU en ligne
    MODES_JOUR = {
        "PRESENTIEL": "Présentiel",
        "EN_LIGNE": "En ligne",
    }
    MAX_JOURS_HYBRIDE = 31
    DUREE_PAR_DEFAUT = timedelta(hours=2)

    titre = models.CharField("titre", max_length=200)
    description = models.TextField("description", blank=True)
    domaine = models.CharField("domaine", max_length=120, blank=True)
    objectifs = models.TextField("objectifs", blank=True)
    competences_visees = models.CharField("compétences recherchées", max_length=500, blank=True)
    niveau_requis = models.CharField("niveau requis", max_length=15, choices=Niveau.choices, blank=True)
    public_cible = models.CharField("public cible", max_length=255, blank=True)
    prerequis = models.TextField("prérequis", blank=True)
    categorie = models.CharField(
        "catégorie", max_length=20, choices=Categorie.choices, default=Categorie.AUTRE
    )
    categorie_autre = models.CharField(
        "précision de la catégorie",
        max_length=100,
        blank=True,
        help_text="Obligatoire pour publier quand la catégorie est « Autre » (ex. : Portes ouvertes).",
    )
    # Facultative pour un brouillon, obligatoire pour publier
    date_evenement = models.DateTimeField("date de l'événement", null=True, blank=True)
    date_fin = models.DateTimeField(
        "heure de fin",
        null=True,
        blank=True,
        help_text="Facultatif. Doit être postérieure à la date de début.",
    )
    mode = models.CharField(
        "mode", max_length=12, choices=Mode.choices, default=Mode.PRESENTIEL
    )
    lieu = models.CharField("lieu", max_length=255, blank=True)
    latitude = models.DecimalField("latitude", max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField("longitude", max_digits=9, decimal_places=6, null=True, blank=True)
    lien_visio = models.URLField(
        "lien de visioconférence",
        max_length=500,
        blank=True,
        help_text="Obligatoire pour un événement en ligne ou hybride (Teams, Meet, Zoom…).",
    )
    plateforme_visio = models.CharField(
        "plateforme de visioconférence",
        max_length=12,
        choices=PlateformeVisio.choices,
        blank=True,
        default="",
    )
    planning_hybride = models.JSONField(
        "programme hybride",
        default=dict,
        blank=True,
        help_text="Mode de chaque jour d'un événement hybride : PRESENTIEL ou EN_LIGNE.",
    )
    image_couverture = models.ImageField(
        "image de couverture", upload_to="evenements/couvertures/%Y/%m/", blank=True,
    )
    capacite = models.PositiveIntegerField(
        "capacité",
        null=True,
        blank=True,
        help_text="Nombre de places disponibles. Laissez vide pour un accès illimité.",
    )

    statut = models.CharField(
        "statut", max_length=10, choices=Statut.choices, default=Statut.PUBLIE
    )
    motif_annulation = models.CharField("motif d'annulation", max_length=255, blank=True)
    date_annulation = models.DateTimeField("annulé le", null=True, blank=True)

    # Administrateur qui a créé l'événement (association "Gérer" du diagramme)
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="evenements_crees",
        verbose_name="créé par",
    )
    co_organisateurs = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="evenements_coorganises",
        verbose_name="co-organisateurs",
        limit_choices_to={"role": "ADMIN"},
    )

    created_at = models.DateTimeField("créé le", auto_now_add=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)

    class Meta:
        verbose_name = "événement"
        verbose_name_plural = "événements"
        ordering = ["date_evenement"]

    def __str__(self):
        if not self.date_evenement:
            return f"{self.titre} (date à définir)"
        return f"{self.titre} ({timezone.localtime(self.date_evenement):%d/%m/%Y %H:%M})"

    # ------------------------------------------------------------------
    # Statut de publication (EV-01)
    # ------------------------------------------------------------------
    @property
    def est_brouillon(self):
        return self.statut == self.Statut.BROUILLON

    @property
    def est_publie(self):
        return self.statut == self.Statut.PUBLIE

    @property
    def est_annule(self):
        return self.statut == self.Statut.ANNULE

    # ------------------------------------------------------------------
    # Statut dans le temps
    # ------------------------------------------------------------------
    @property
    def est_a_venir(self):
        """True si l'événement n'a pas encore commencé (un brouillon sans date est « à venir »)."""
        if self.date_evenement is None:
            return True
        return self.date_evenement >= timezone.now()

    @property
    def est_en_cours(self):
        """True si l'événement a commencé et que son heure de fin n'est pas passée."""
        if not (self.date_evenement and self.date_fin):
            return False
        return self.date_evenement < timezone.now() <= self.date_fin

    @property
    def etat(self):
        """Libellé affiché : Brouillon, Annulé, À venir, En cours ou Terminé."""
        if self.est_brouillon:
            return "Brouillon"
        if self.est_annule:
            return "Annulé"
        if self.est_a_venir:
            return "À venir"
        if self.est_en_cours:
            return "En cours"
        return "Terminé"

    @property
    def etat_css(self):
        """Classe CSS du badge correspondant à `etat`."""
        return {
            "Brouillon": "brouillon",
            "Annulé": "annule",
            "À venir": "avenir",
            "En cours": "encours",
        }.get(self.etat, "passe")

    @property
    def fin_effective(self):
        """EV-11 : fin de l'événement (date_fin, ou date de début s'il n'y a pas de fin)."""
        return self.date_fin or self.date_evenement

    @property
    def est_termine(self):
        """EV-11 : True quand la fin de l'événement est passée (les avis sont alors possibles)."""
        fin = self.fin_effective
        return fin is not None and fin < timezone.now()

    # ------------------------------------------------------------------
    # Avis (EV-11) — note moyenne et nombre d'avis
    # Les listes ajoutent ces valeurs avec avec_notes() (une seule requête).
    # ------------------------------------------------------------------
    def _avis_agregats(self):
        if "avis_moyenne" in self.__dict__ and "avis_nb" in self.__dict__:
            return self.__dict__["avis_moyenne"], self.__dict__["avis_nb"]
        if self.pk is None:
            return None, 0
        # aggregate() sans values() : aucun GROUP BY (compatible Oracle)
        resultat = AvisEvenement.objects.filter(participation__evenement_id=self.pk).aggregate(
            moyenne=Avg("note"), nb=Count("pk")
        )
        self.__dict__["avis_moyenne"] = resultat["moyenne"]
        self.__dict__["avis_nb"] = resultat["nb"]
        return resultat["moyenne"], resultat["nb"]

    @property
    def nb_avis(self):
        return self._avis_agregats()[1] or 0

    @property
    def note_moyenne(self):
        """Note moyenne arrondie à 1 décimale (Decimal), ou None s'il n'y a aucun avis."""
        moyenne, nb = self._avis_agregats()
        return arrondir_note(moyenne) if nb else None

    @property
    def organisateurs(self):
        equipe = [self.cree_par] if self.cree_par_id else []
        if self.pk:
            equipe += [u for u in self.co_organisateurs.all() if u.pk != self.cree_par_id]
        return equipe

    @property
    def est_en_ligne(self):
        return self.mode in (self.Mode.EN_LIGNE, self.Mode.HYBRIDE)

    @property
    def a_du_presentiel(self):
        return self.mode in (self.Mode.PRESENTIEL, self.Mode.HYBRIDE)

    @property
    def categorie_libelle(self):
        """Catégorie affichée : la précision saisie pour « Autre », sinon le libellé."""
        if self.categorie == self.Categorie.AUTRE and (self.categorie_autre or "").strip():
            return self.categorie_autre.strip()
        return self.get_categorie_display()

    # ------------------------------------------------------------------
    # Programme hybride
    # ------------------------------------------------------------------
    def jours_evenement(self):
        """Jours (dates locales, heure de Tunis) couverts par l'événement, du début à la fin."""
        if not self.date_evenement:
            return []
        debut = timezone.localtime(self.date_evenement).date()
        fin = timezone.localtime(self.date_fin).date() if self.date_fin else debut
        if fin < debut:
            return [debut]
        nb = (fin - debut).days + 1
        if nb > self.MAX_JOURS_HYBRIDE:
            nb = self.MAX_JOURS_HYBRIDE + 1   # assez pour signaler l'erreur, sans boucle géante
        return [debut + timedelta(days=i) for i in range(nb)]

    @property
    def programme_hybride(self):
        """Liste triée [{date, mode, libelle}] du programme hybride, pour l'affichage."""
        if self.mode != self.Mode.HYBRIDE or not isinstance(self.planning_hybride, dict):
            return []
        programme = []
        for cle in sorted(self.planning_hybride):
            try:
                jour = date.fromisoformat(cle)
            except (TypeError, ValueError):
                continue
            mode = self.planning_hybride[cle]
            if mode not in self.MODES_JOUR:
                continue   # ancienne valeur qui n'existe plus : ignorée
            programme.append({"date": jour, "mode": mode, "libelle": self.MODES_JOUR[mode]})
        return programme

    def occupations(self):
        if not self.date_evenement or not self.a_du_presentiel or not cle_lieu(self.lieu):
            return []
        debut = self.date_evenement
        fin = self.date_fin or debut + self.DUREE_PAR_DEFAUT
        presentiels = {j["date"] for j in self.programme_hybride if j["mode"] == "PRESENTIEL"}
        if self.mode != self.Mode.HYBRIDE or not presentiels:
            return [(debut, fin)]
        periodes = []
        for jour in sorted(presentiels):
            minuit = timezone.make_aware(datetime.combine(jour, time.min))
            lendemain = timezone.make_aware(datetime.combine(jour + timedelta(days=1), time.min))
            if max(debut, minuit) < min(fin, lendemain):
                periodes.append((max(debut, minuit), min(fin, lendemain)))
        return periodes

    def conflit_de_lieu(self):
        miennes = self.occupations()
        if not miennes:
            return None
        debut, fin = miennes[0][0], miennes[-1][1]
        lieu = cle_lieu(self.lieu)
        voisins = (
            Evenement.objects.filter(statut=self.Statut.PUBLIE, date_evenement__lt=fin)
            .exclude(mode=self.Mode.EN_LIGNE).exclude(pk=self.pk)
            .filter(models.Q(date_fin__gt=debut)
                    | models.Q(date_fin__isnull=True, date_evenement__gt=debut - self.DUREE_PAR_DEFAUT))
            .order_by("date_evenement", "pk")
        )
        for voisin in voisins:
            if cle_lieu(voisin.lieu) == lieu and any(
                d1 < f2 and d2 < f1 for d1, f1 in miennes for d2, f2 in voisin.occupations()
            ):
                return voisin
        return None

    def erreur_conflit_de_lieu(self):
        voisin = self.conflit_de_lieu()
        if voisin is None:
            return ""
        debut = timezone.localtime(voisin.date_evenement)
        fin = timezone.localtime(voisin.date_fin or voisin.date_evenement + self.DUREE_PAR_DEFAUT)
        if fin.date() == debut.date():
            horaire = f"le {debut:%d/%m/%Y} de {debut:%H:%M} à {fin:%H:%M}"
        else:
            horaire = f"du {debut:%d/%m/%Y %H:%M} au {fin:%d/%m/%Y %H:%M}"
        return f"« {self.lieu} » est déjà occupé par « {voisin.titre} » {horaire}."

    def _reservation_modifiee(self):
        if self._state.adding:
            return True
        champs = ("statut", "mode", "lieu", "date_evenement", "date_fin", "planning_hybride")
        ancien = Evenement.objects.filter(pk=self.pk).only(*champs).first()
        return ancien is None or any(getattr(ancien, c) != getattr(self, c) for c in champs)

    def _nettoyer_planning(self):
        """Garde seulement les jours de l'événement et des valeurs connues."""
        if self.mode != self.Mode.HYBRIDE:
            self.planning_hybride = {}
            return
        planning = self.planning_hybride if isinstance(self.planning_hybride, dict) else {}
        jours = {j.isoformat() for j in self.jours_evenement()}
        self.planning_hybride = {
            cle: valeur for cle, valeur in planning.items()
            if cle in jours and valeur in self.MODES_JOUR
        }

    # ------------------------------------------------------------------
    # Participants (classe d'association Participation) — EV-02 / EV-07
    #
    # - inscrits (CONFIRMEE)          : /nombreParticipants du diagramme ;
    # - places proposées (PROPOSEE)   : réservées 24 h à une personne de la liste d'attente ;
    # - liste d'attente (LISTE_ATTENTE);
    # - places occupées = inscrits + places proposées (sert au contrôle de la capacité).
    # Les vues ajoutent ces compteurs avec avec_nb_inscrits() (une seule requête).
    # ------------------------------------------------------------------
    def _compteur(self, nom, statut):
        if nom in self.__dict__:
            return self.__dict__[nom]
        if self.pk is None:
            return 0
        return self.participations.filter(statut=statut).count()

    @property
    def nombre_participants(self):
        """/nombreParticipants du diagramme : inscriptions confirmées."""
        return self._compteur("nb_inscrits", Participation.Statut.CONFIRMEE)

    @property
    def nombre_proposees(self):
        """Places proposées à la liste d'attente, en attente de confirmation."""
        return self._compteur("nb_proposees", Participation.Statut.PROPOSEE)

    @property
    def nombre_en_attente(self):
        """Personnes dans la liste d'attente."""
        return self._compteur("nb_attente", Participation.Statut.LISTE_ATTENTE)

    @property
    def places_occupees(self):
        return self.nombre_participants + self.nombre_proposees

    @property
    def places_restantes(self):
        """Nombre de places libres, ou None si les places sont illimitées."""
        if self.capacite is None:
            return None
        return max(self.capacite - self.places_occupees, 0)

    @property
    def est_complet(self):
        """Plus aucune place libre (les places proposées comptent comme prises)."""
        return self.capacite is not None and self.places_occupees >= self.capacite

    @property
    def taux_remplissage(self):
        """Pourcentage de places confirmées (0 à 100), ou None si illimité."""
        if self.capacite is None:
            return None
        if self.capacite == 0:
            return 100
        return min(round(self.nombre_participants * 100 / self.capacite), 100)

    @property
    def presque_complet(self):
        """Au moins 90 % des places prises, sans être complet."""
        taux = self.taux_remplissage
        return taux is not None and taux >= 90 and not self.est_complet

    @property
    def inscription_ouverte(self):
        """Inscription directe possible : publié, pas encore commencé et pas complet."""
        return self.est_publie and self.est_a_venir and not self.est_complet

    @property
    def liste_attente_ouverte(self):
        """Complet mais encore à venir et publié : on peut rejoindre la liste d'attente."""
        return self.est_publie and self.est_a_venir and self.est_complet

    # ------------------------------------------------------------------
    # Validations
    # ------------------------------------------------------------------
    CHAMPS_PUBLICATION = {
        "titre": "Titre",
        "categorie_autre": "Précision de la catégorie",
        "description": "Description",
        "date_evenement": "Date de début",
        "date_fin": "Date de fin",
        "lieu": "Lieu",
        "lien_visio": "Lien de visioconférence",
        "planning_hybride": "Programme hybride (mode de chaque jour)",
    }

    def erreurs_publication(self):
        """Champs obligatoires pour PUBLIER (un brouillon n'exige que le titre).

        Renvoie un dictionnaire {champ: message}, vide si l'événement est complet.
        """
        erreurs = {}
        if not (self.titre or "").strip():
            erreurs["titre"] = "Le titre est obligatoire pour publier."
        if self.categorie == self.Categorie.AUTRE and not (self.categorie_autre or "").strip():
            erreurs["categorie_autre"] = "Précisez la catégorie (obligatoire quand vous choisissez « Autre »)."
        if not (self.description or "").strip():
            erreurs["description"] = "La description est obligatoire pour publier."
        if not self.date_evenement:
            erreurs["date_evenement"] = "La date de début est obligatoire pour publier."
        if not self.date_fin:
            erreurs["date_fin"] = "La date de fin est obligatoire pour publier."
        if self.a_du_presentiel and not (self.lieu or "").strip():
            erreurs["lieu"] = "Le lieu est obligatoire pour un événement en présentiel ou hybride."
        if self.est_en_ligne and not (self.lien_visio or "").strip():
            erreurs["lien_visio"] = "Le lien de connexion est obligatoire pour un événement en ligne ou hybride."

        if self.mode == self.Mode.HYBRIDE and self.date_evenement and "date_fin" not in erreurs:
            jours = [j.isoformat() for j in self.jours_evenement()]
            planning = self.planning_hybride if isinstance(self.planning_hybride, dict) else {}
            manquants = [j for j in jours if j not in planning]
            valeurs = [planning[j] for j in jours if j in planning]
            if len(jours) < 2:
                erreurs["mode"] = (
                    "Un événement sur une seule journée ne peut pas être hybride : "
                    "choisissez Présentiel ou En ligne."
                )
            elif manquants:
                erreurs["planning_hybride"] = "Choisissez le mode de chaque jour de l'événement hybride."
            elif "PRESENTIEL" not in valeurs or "EN_LIGNE" not in valeurs:
                erreurs["planning_hybride"] = (
                    "Un événement hybride doit avoir au moins un jour en présentiel "
                    "et au moins un jour en ligne."
                )
        return erreurs

    def champs_manquants_publication(self):
        """Libellés des champs à compléter avant de publier (pour les messages)."""
        return [self.CHAMPS_PUBLICATION.get(c, c) for c in self.erreurs_publication()]

    def clean(self):
        """
        Validations métier, appelées automatiquement par les formulaires
        (dont ceux de l'admin Django) avant l'enregistrement.
        """
        super().clean()
        erreurs = {}

        # Valeurs nettoyées
        self.titre = (self.titre or "").strip()
        self.lieu = (self.lieu or "").strip()
        self.lien_visio = (self.lien_visio or "").strip()
        self.plateforme_visio = (self.plateforme_visio or "").strip()
        self.categorie_autre = (self.categorie_autre or "").strip()
        if self.categorie != self.Categorie.AUTRE:
            self.categorie_autre = ""
        if self.mode == self.Mode.EN_LIGNE:
            # Pas de lieu physique : "En ligne" par défaut
            self.lieu = self.lieu or "En ligne"
        if self.mode == self.Mode.PRESENTIEL:
            self.lien_visio = ""
            self.plateforme_visio = ""
        if self.lien_visio and not self.plateforme_visio:
            self.plateforme_visio = visio.detecter_plateforme(self.lien_visio)
        self._nettoyer_planning()

        if self.lien_visio and not visio.lien_correspond(self.plateforme_visio, self.lien_visio):
            erreurs["lien_visio"] = (
                f"Ce lien n'est pas un lien {visio.nom_plateforme(self.plateforme_visio)}."
            )

        # Toujours obligatoire, même pour un brouillon : le titre
        if not self.titre:
            erreurs["titre"] = "Le titre est obligatoire (même pour un brouillon)."
        elif len(self.titre) < 3:
            erreurs["titre"] = "Le titre doit contenir au moins 3 caractères."

        # Date : à la création, un événement ne peut pas être dans le passé.
        # (À la modification on l'autorise, pour pouvoir corriger un événement déjà passé.)
        if self.date_evenement and self._state.adding and self.date_evenement < timezone.now():
            erreurs["date_evenement"] = "La date de l'événement ne peut pas être dans le passé."

        # Heure de fin : après le début, et pas sans date de début
        if self.date_fin and not self.date_evenement:
            erreurs["date_evenement"] = "Indiquez la date de début avant la date de fin."
        elif self.date_fin and self.date_evenement and self.date_fin <= self.date_evenement:
            erreurs["date_fin"] = "L'heure de fin doit être postérieure à la date de début."

        # Hybride = au moins 2 jours : un événement sur une seule journée a un seul mode
        if (self.mode == self.Mode.HYBRIDE and "date_fin" not in erreurs
                and self.date_evenement and self.date_fin and len(self.jours_evenement()) < 2):
            erreurs["mode"] = (
                "Un événement sur une seule journée ne peut pas être hybride : "
                "choisissez Présentiel ou En ligne."
            )

        # Durée maximale d'un événement hybride (un mode par jour)
        if (self.mode == self.Mode.HYBRIDE and "date_fin" not in erreurs
                and len(self.jours_evenement()) > self.MAX_JOURS_HYBRIDE):
            erreurs["date_fin"] = (
                f"Un événement hybride ne peut pas dépasser {self.MAX_JOURS_HYBRIDE} jours."
            )

        if self.pk:
            actives = self.participations.exclude(statut=Participation.Statut.ANNULEE)
            occupees = actives.filter(
                statut__in=[Participation.Statut.CONFIRMEE, Participation.Statut.PROPOSEE]
            ).count()
            # Capacité : on ne peut pas la descendre sous le nombre de places occupées
            if self.capacite is not None and self.capacite < occupees:
                erreurs["capacite"] = (
                    "La capacité ne peut pas être inférieure au nombre de places déjà prises "
                    f"({occupees}, inscrits et places proposées)."
                )
            # Un événement qui a des inscrits ne peut plus redevenir un brouillon
            if self.statut == self.Statut.BROUILLON and actives.exists():
                erreurs[NON_FIELD_ERRORS] = (
                    "Cet événement a des inscrits : il ne peut pas repasser en brouillon "
                    "(annulez-le si nécessaire)."
                )

        # Publié : tous les champs sont obligatoires
        if self.statut == self.Statut.PUBLIE:
            for champ, message in self.erreurs_publication().items():
                erreurs.setdefault(champ, message)
            if not {"lieu", "date_evenement", "date_fin", "mode"} & erreurs.keys() and self._reservation_modifiee():
                conflit = self.erreur_conflit_de_lieu()
                if conflit:
                    erreurs["lieu"] = conflit

        if erreurs:
            raise ValidationError(erreurs)


class Participation(models.Model):
    """
    Classe d'association entre un utilisateur et un événement (US-28, EV-07).
    Un utilisateur n'a qu'une seule ligne par événement (contrainte d'unicité) :
    elle est réutilisée s'il se réinscrit après une annulation.

    Machine à états (EV-07) :
        CONFIRMEE      : place obtenue ;
        LISTE_ATTENTE  : événement complet, en file d'attente (ordre d'arrivée) ;
        PROPOSEE       : une place s'est libérée, à confirmer avant `expiration_proposition` ;
        ANNULEE        : désinscription, refus ou proposition expirée (historique).
    """

    class Statut(models.TextChoices):
        CONFIRMEE = "CONFIRMEE", "Confirmée"
        LISTE_ATTENTE = "LISTE_ATTENTE", "Liste d'attente"
        PROPOSEE = "PROPOSEE", "Place proposée"
        ANNULEE = "ANNULEE", "Annulée"

    evenement = models.ForeignKey(
        Evenement,
        on_delete=models.CASCADE,
        related_name="participations",
        verbose_name="événement",
    )
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="participations",
        verbose_name="utilisateur",
    )
    statut = models.CharField(
        "statut", max_length=15, choices=Statut.choices, default=Statut.CONFIRMEE
    )
    # Date d'arrivée : sert aussi à l'ordre de la liste d'attente
    date_inscription = models.DateTimeField("date d'inscription", auto_now_add=True)
    expiration_proposition = models.DateTimeField(
        "proposition valable jusqu'au", null=True, blank=True
    )
    present = models.BooleanField("présent", default=False)

    # EV-04 : rappels déjà envoyés (évite les doublons ; remis à zéro si la date change)
    rappel_j1_envoye = models.BooleanField("rappel J-1 envoyé", default=False)
    rappel_h2_envoye = models.BooleanField("rappel H-2 envoyé", default=False)
    # EV-11 : invitation « Donnez votre avis » déjà envoyée (une seule fois)
    invitation_avis_envoyee = models.BooleanField("invitation à donner un avis envoyée", default=False)

    class Meta:
        verbose_name = "participation"
        verbose_name_plural = "participations"
        ordering = ["date_inscription", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["evenement", "utilisateur"],
                name="unique_participation",
            )
        ]
        indexes = [models.Index(fields=["evenement", "statut"], name="ev_part_evt_statut_idx")]

    def __str__(self):
        return f"{self.utilisateur} → {self.evenement.titre} ({self.get_statut_display()})"

    @property
    def est_confirmee(self):
        return self.statut == self.Statut.CONFIRMEE

    @property
    def est_en_attente(self):
        return self.statut == self.Statut.LISTE_ATTENTE

    @property
    def est_proposee(self):
        return self.statut == self.Statut.PROPOSEE

    @property
    def position_attente(self):
        """Position dans la liste d'attente (1 = la prochaine personne servie), sinon None."""
        if not self.est_en_attente:
            return None
        avant = Participation.objects.filter(
            evenement_id=self.evenement_id, statut=self.Statut.LISTE_ATTENTE,
        ).filter(
            models.Q(date_inscription__lt=self.date_inscription)
            | models.Q(date_inscription=self.date_inscription, pk__lt=self.pk)
        ).count()
        return avant + 1

    @property
    def total_attente(self):
        """EV-07 : nombre total de personnes dans la liste d'attente de l'événement
        (sert à afficher « 3e sur 5 »), sinon None."""
        if not self.est_en_attente:
            return None
        return Participation.objects.filter(
            evenement_id=self.evenement_id, statut=self.Statut.LISTE_ATTENTE,
        ).count()

    @property
    def avis_existant(self):
        """EV-11 : l'avis donné pour cette participation, ou None."""
        try:
            return self.avis
        except AvisEvenement.DoesNotExist:
            return None

    @property
    def peut_donner_avis(self):
        """EV-11 : participation confirmée, présence validée, événement publié et terminé."""
        evenement = self.evenement
        return (
            self.statut == self.Statut.CONFIRMEE and self.present
            and evenement.est_publie and evenement.est_termine
        )

    def clean(self):
        """Règles vérifiées aussi quand l'admin ajoute un participant à la main."""
        super().clean()
        if not self.evenement_id:
            return
        # L'administrateur organise les événements : il ne s'y inscrit pas.
        if self._state.adding and self.utilisateur_id and getattr(self.utilisateur, "is_admin", False):
            raise ValidationError(
                {"utilisateur": "Un administrateur organise les événements et ne peut pas s'y inscrire."}
            )
        if self.statut not in (self.Statut.CONFIRMEE, self.Statut.PROPOSEE):
            return
        evenement = self.evenement
        if self._state.adding and not evenement.est_publie:
            raise ValidationError(
                {"evenement": "Impossible de s'inscrire à un événement non publié ou annulé."}
            )
        if self._state.adding and not evenement.est_a_venir:
            raise ValidationError(
                {"evenement": "Impossible de s'inscrire à un événement qui a déjà commencé."}
            )
        if evenement.capacite is not None:
            occupees = evenement.participations.filter(
                statut__in=[self.Statut.CONFIRMEE, self.Statut.PROPOSEE]
            ).exclude(pk=self.pk).count()
            if occupees >= evenement.capacite:
                raise ValidationError(
                    {"statut": "Cet événement est complet : mettez la personne en liste d'attente."}
                )


class Notification(models.Model):
    """EV-04 — notification in-app (cloche) envoyée à un utilisateur.

    Elle est aussi envoyée par e-mail. Le lien vers l'événement est conservé
    même si l'événement est supprimé (evenement passe à NULL).
    """

    class Type(models.TextChoices):
        INSCRIPTION = "INSCRIPTION", "Inscription confirmée"
        DESINSCRIPTION = "DESINSCRIPTION", "Inscription annulée"
        RAPPEL_J1 = "RAPPEL_J1", "Rappel (veille)"
        RAPPEL_H2 = "RAPPEL_H2", "Rappel (2 heures avant)"
        MODIFICATION = "MODIFICATION", "Événement modifié"
        ANNULATION = "ANNULATION", "Événement annulé"
        RETABLISSEMENT = "RETABLISSEMENT", "Événement rétabli"
        SUPPRESSION = "SUPPRESSION", "Événement supprimé"
        LISTE_ATTENTE = "LISTE_ATTENTE", "Liste d'attente"
        PLACE_PROPOSEE = "PLACE_PROPOSEE", "Place disponible"
        PLACE_EXPIREE = "PLACE_EXPIREE", "Proposition expirée"
        AVIS_DEMANDE = "AVIS_DEMANDE", "Donnez votre avis"
        COLLABORATION = "COLLABORATION", "Co-organisation"
        PRECISIONS = "PRECISIONS", "Précisions demandées"

    destinataire = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications_evenements",
        verbose_name="destinataire",
    )
    evenement = models.ForeignKey(
        Evenement,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notifications",
        verbose_name="événement",
    )
    type = models.CharField("type", max_length=20, choices=Type.choices)
    titre = models.CharField("titre", max_length=255)
    message = models.TextField("message")
    lue = models.BooleanField("lue", default=False)
    created_at = models.DateTimeField("envoyée le", auto_now_add=True)

    class Meta:
        verbose_name = "notification"
        verbose_name_plural = "notifications"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["destinataire", "lue"], name="ev_notif_dest_lue_idx")]

    def __str__(self):
        return f"{self.get_type_display()} → {self.destinataire}"


class AvisEvenement(models.Model):
    """EV-11 — avis (note de 1 à 5 et commentaire) d'un participant présent
    sur un événement terminé.

    - un seul avis par participation (OneToOne) ;
    - modifiable et supprimable par son auteur pendant 7 jours après sa création ;
    - `sentiment` est réservé à l'analyse de sentiment (IA-06, sprint suivant).
    """

    NOTE_MIN = 1
    NOTE_MAX = 5
    LONGUEUR_COMMENTAIRE = 1000
    DUREE_MODIFICATION = timedelta(days=7)

    participation = models.OneToOneField(
        Participation,
        on_delete=models.CASCADE,
        related_name="avis",
        verbose_name="participation",
    )
    note = models.PositiveSmallIntegerField(
        "note",
        validators=[MinValueValidator(NOTE_MIN), MaxValueValidator(NOTE_MAX)],
    )
    commentaire = models.TextField("commentaire", blank=True)
    # IA-06 : POSITIF / NEUTRE / NEGATIF, rempli par l'analyse de sentiment (vide pour l'instant)
    sentiment = models.CharField("sentiment", max_length=10, blank=True)
    created_at = models.DateTimeField("donné le", auto_now_add=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)

    class Meta:
        verbose_name = "avis"
        verbose_name_plural = "avis"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(note__gte=1) & models.Q(note__lte=5),
                name="ev_avis_note_1_5",
            )
        ]

    def __str__(self):
        return f"{self.note}/5 — {self.participation}"

    @property
    def modifiable_jusqua(self):
        """Date limite de modification / suppression (création + 7 jours)."""
        if not self.created_at:
            return None
        return self.created_at + self.DUREE_MODIFICATION

    def est_modifiable(self, maintenant=None):
        limite = self.modifiable_jusqua
        return limite is None or (maintenant or timezone.now()) < limite

    @property
    def modifiable(self):
        """Utilisable dans les templates : {% if avis.modifiable %}."""
        return self.est_modifiable()

    @property
    def auteur_affiche(self):
        """Prénom + initiale du nom (« Yasmine G. »), jamais l'e-mail complet."""
        u = self.participation.utilisateur
        prenom = (u.first_name or "").strip()
        nom = (u.last_name or "").strip()
        if prenom and nom:
            return f"{prenom} {nom[0].upper()}."
        if prenom or nom:
            return prenom or nom
        return "Participant"


def avec_notes(queryset):
    """EV-11 : ajoute à chaque événement `avis_moyenne` et `avis_nb` en une seule requête.

    Sous-requêtes regroupées sur l'id de l'événement uniquement (pas de GROUP BY
    sur le texte du commentaire ni sur la description : compatible Oracle).
    """
    base = (
        AvisEvenement.objects.filter(participation__evenement=OuterRef("pk"))
        .order_by()
        .values("participation__evenement")
    )
    moyenne = base.annotate(m=Avg("note")).values("m")
    nombre = base.annotate(n=Count("pk")).values("n")
    return queryset.annotate(
        avis_moyenne=Subquery(moyenne, output_field=FloatField()),
        avis_nb=Coalesce(Subquery(nombre, output_field=IntegerField()), Value(0)),
    )


def avec_nb_inscrits(queryset):
    """Ajoute à chaque événement ses compteurs en une seule requête SQL :
    `nb_inscrits` (confirmés), `nb_proposees` (places proposées) et `nb_attente`.

    On utilise des sous-requêtes plutôt que annotate(Count("participations")) :
    avec Count, Django fait un GROUP BY sur toutes les colonnes de l'événement,
    y compris `description` (type NCLOB sous Oracle), ce qu'Oracle refuse
    (erreur ORA-22848). Chaque sous-requête ne regroupe que sur l'id de l'événement.
    """
    def compte(statut):
        sous_requete = (
            Participation.objects.filter(evenement=OuterRef("pk"), statut=statut)
            .order_by()
            .values("evenement")
            .annotate(total=Count("pk"))
            .values("total")
        )
        return Coalesce(Subquery(sous_requete, output_field=IntegerField()), Value(0))

    return queryset.annotate(
        nb_inscrits=compte(Participation.Statut.CONFIRMEE),
        nb_proposees=compte(Participation.Statut.PROPOSEE),
        nb_attente=compte(Participation.Statut.LISTE_ATTENTE),
    )


class EvenementEmbedding(models.Model):
    evenement = models.OneToOneField(
        Evenement, on_delete=models.CASCADE, related_name="embedding", verbose_name="événement"
    )
    vecteur = models.BinaryField("vecteur")
    modele = models.CharField("modèle", max_length=200)
    empreinte = models.CharField("empreinte", max_length=64)
    maj_le = models.DateTimeField("mis à jour le", auto_now=True)

    class Meta:
        verbose_name = "embedding d'événement"
        verbose_name_plural = "embeddings d'événements"

    def __str__(self):
        return f"{self.evenement_id} · {self.modele}"


class Favori(models.Model):
    evenement = models.ForeignKey(
        Evenement, on_delete=models.CASCADE, related_name="favoris", verbose_name="événement"
    )
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="evenements_favoris",
        verbose_name="utilisateur",
    )
    created_at = models.DateTimeField("ajouté le", default=timezone.now)

    class Meta:
        verbose_name = "favori"
        verbose_name_plural = "favoris"
        ordering = ["-created_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["utilisateur", "evenement"], name="unique_favori_evenement")]

    def __str__(self):
        return f"{self.utilisateur_id} · {self.evenement_id}"


class Consultation(models.Model):
    evenement = models.ForeignKey(
        Evenement, on_delete=models.CASCADE, related_name="consultations", verbose_name="événement"
    )
    utilisateur = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="evenements_consultes",
        verbose_name="utilisateur",
    )
    nombre = models.PositiveIntegerField("nombre de consultations", default=1)
    derniere_le = models.DateTimeField("dernière consultation", default=timezone.now)

    class Meta:
        verbose_name = "consultation"
        verbose_name_plural = "consultations"
        ordering = ["-derniere_le", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["utilisateur", "evenement"], name="unique_consultation_evt")
        ]

    def __str__(self):
        return f"{self.utilisateur_id} · {self.evenement_id}"
