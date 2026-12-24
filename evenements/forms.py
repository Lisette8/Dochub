from datetime import timedelta
from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.utils import timezone

from users.models import User

from .models import AvisEvenement, Evenement

# Format des champs <input type="datetime-local"> du navigateur
FORMAT_DATETIME_LOCAL = "%Y-%m-%dT%H:%M"
PREFIXE_JOUR = "jour_"   # champs radio du programme hybride : jour_2026-12-05 = EN_LIGNE
FORMATS_COUVERTURE = {"JPEG", "PNG", "WEBP"}
TAILLE_MAX_COUVERTURE = 5 * 1024 * 1024


class EvenementForm(forms.ModelForm):
    """Formulaire de création / modification d'un événement (interface DocHub, réservé à l'admin).

    - Brouillon : seul le titre est obligatoire.
    - Publication : tous les champs sont obligatoires (règles dans
      Evenement.erreurs_publication(), appelées par Evenement.clean()),
      et la capacité doit être renseignée OU « Capacité illimitée » cochée.

    Le statut n'est pas un champ du formulaire : la vue le fixe selon le bouton
    cliqué (« Enregistrer en brouillon » / « Créer et publier ») avant la validation.

    Programme hybride : le JavaScript du template crée un groupe de boutons radio
    par jour de l'événement (jour_AAAA-MM-JJ). Ils sont lus dans clean().
    """

    capacite_illimitee = forms.BooleanField(
        label="Capacité illimitée", required=False,
    )
    # Champ caché : sert uniquement à afficher les erreurs du programme hybride
    planning_hybride = forms.CharField(required=False, widget=forms.HiddenInput)
    latitude = forms.FloatField(required=False, min_value=-90, max_value=90, widget=forms.HiddenInput)
    longitude = forms.FloatField(required=False, min_value=-180, max_value=180, widget=forms.HiddenInput)

    class Meta:
        model = Evenement
        fields = [
            "titre", "categorie", "categorie_autre", "description", "date_evenement", "date_fin",
            "mode", "lieu", "latitude", "longitude", "plateforme_visio", "lien_visio", "capacite", "image_couverture",
            "co_organisateurs", "domaine", "competences_visees", "niveau_requis", "public_cible",
            "objectifs", "prerequis",
        ]
        labels = {
            "titre": "Titre",
            "categorie": "Catégorie",
            "categorie_autre": "Précisez la catégorie",
            "description": "Description",
            "date_evenement": "Date et heure de début",
            "date_fin": "Date et heure de fin",
            "mode": "Mode",
            "lieu": "Lieu",
            "plateforme_visio": "Plateforme",
            "lien_visio": "Lien de visioconférence",
            "capacite": "Capacité (places)",
            "image_couverture": "Image de couverture",
            "co_organisateurs": "Co-organisateurs",
            "domaine": "Domaine",
            "competences_visees": "Compétences recherchées",
            "niveau_requis": "Niveau requis",
            "public_cible": "Public cible",
            "objectifs": "Objectifs",
            "prerequis": "Prérequis",
        }
        widgets = {
            "titre": forms.TextInput(attrs={
                "placeholder": "Ex. : Atelier Git & Scrum", "maxlength": 200, "autocomplete": "off",
            }),
            "categorie_autre": forms.TextInput(attrs={
                "placeholder": "Ex. : Portes ouvertes, Cérémonie, Compétition sportive…",
                "maxlength": 100, "autocomplete": "off",
            }),
            "description": forms.Textarea(attrs={
                "rows": 4, "placeholder": "Objectif, programme, public concerné, matériel à apporter…",
            }),
            "date_evenement": forms.DateTimeInput(
                format=FORMAT_DATETIME_LOCAL, attrs={"type": "datetime-local"},
            ),
            "date_fin": forms.DateTimeInput(
                format=FORMAT_DATETIME_LOCAL, attrs={"type": "datetime-local"},
            ),
            "mode": forms.RadioSelect,
            "lieu": forms.TextInput(attrs={
                "placeholder": "Ex. : Salle B12, Amphi A…",
                "maxlength": 255, "autocomplete": "off",
            }),
            "plateforme_visio": forms.Select(attrs={"class": "ev-visio-plateforme", "aria-label": "Plateforme"}),
            "lien_visio": forms.URLInput(attrs={
                "placeholder": "https://…", "autocomplete": "off",
            }),
            "capacite": forms.NumberInput(attrs={"min": 1, "placeholder": "Places", "inputmode": "numeric"}),
            "co_organisateurs": forms.CheckboxSelectMultiple,
            "image_couverture": forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
            "domaine": forms.TextInput(attrs={"placeholder": "Ex. : Cybersécurité", "maxlength": 120, "autocomplete": "off"}),
            "competences_visees": forms.TextInput(attrs={
                "placeholder": "Ex. : réseaux, Linux, analyse de vulnérabilités", "maxlength": 500, "autocomplete": "off",
            }),
            "niveau_requis": forms.Select,
            "public_cible": forms.TextInput(attrs={"placeholder": "Ex. : étudiants, développeurs, curieux", "maxlength": 255}),
            "objectifs": forms.Textarea(attrs={"rows": 3, "placeholder": "Ex. : sécuriser une application web en équipe"}),
            "prerequis": forms.Textarea(attrs={"rows": 2, "placeholder": "Ex. : un ordinateur portable"}),
        }

    def __init__(self, *args, utilisateur=None, **kwargs):
        super().__init__(*args, **kwargs)
        createur = self.instance.cree_par if self.instance.pk else utilisateur
        admins = User.objects.filter(role=User.Role.ADMIN, is_active=True)
        if createur is not None:
            admins = admins.exclude(pk=createur.pk)
        self.fields["co_organisateurs"].queryset = admins.order_by("first_name", "last_name", "email")
        self.fields["co_organisateurs"].required = False
        # Statut au moment de l'ouverture du formulaire (avant que la vue ne le change)
        self.statut_initial = self.instance.statut if self.instance.pk else None

        # Accepte le format envoyé par <input type="datetime-local">
        for nom in ("date_evenement", "date_fin"):
            self.fields[nom].input_formats = [FORMAT_DATETIME_LOCAL, "%Y-%m-%dT%H:%M:%S"]

        # Rien n'est obligatoire au niveau du formulaire, sauf le titre et les choix :
        # les champs obligatoires pour PUBLIER sont vérifiés par le modèle.
        for nom in ("categorie_autre", "description", "date_evenement", "date_fin",
                    "lieu", "plateforme_visio", "lien_visio", "capacite", "domaine", "competences_visees",
                    "niveau_requis", "public_cible", "objectifs", "prerequis"):
            self.fields[nom].required = False
        self.fields["niveau_requis"].choices = [("", "Non précisé")] + list(Evenement.Niveau.choices)
        self.fields["plateforme_visio"].choices = [("", "Plateforme")] + list(Evenement.PlateformeVisio.choices)

        # Événement existant publié / annulé sans capacité = capacité illimitée
        if (self.instance.pk and self.instance.capacite is None
                and self.instance.statut != Evenement.Statut.BROUILLON):
            self.initial.setdefault("capacite_illimitee", True)

    # ------------------------------------------------------------------
    # Programme hybride
    # ------------------------------------------------------------------
    def _planning_soumis(self):
        """Lit les boutons radio jour_AAAA-MM-JJ envoyés par le navigateur."""
        return {
            cle[len(PREFIXE_JOUR):]: valeur
            for cle, valeur in self.data.items()
            if cle.startswith(PREFIXE_JOUR)
        }

    @property
    def planning_courant(self):
        """Programme à afficher dans le formulaire (saisie en cours, sinon valeur enregistrée)."""
        if self.is_bound:
            return self._planning_soumis()
        planning = self.instance.planning_hybride
        return planning if isinstance(planning, dict) else {}

    @property
    def va_publier(self):
        return self.instance.statut == Evenement.Statut.PUBLIE

    # ------------------------------------------------------------------
    # Validations du formulaire
    # ------------------------------------------------------------------
    def clean_date_fin(self):
        """La date de fin ne peut pas être dans le passé (ex. : la date d'hier).

        La règle ne s'applique que si le champ est rempli ou modifié : on peut
        toujours corriger la description d'un événement déjà terminé sans
        toucher à sa date de fin.
        """
        date_fin = self.cleaned_data.get("date_fin")
        if not date_fin:
            return date_fin

        # Valeur déjà enregistrée (modification). Le navigateur envoie l'heure à la
        # minute près : on compare donc à la minute près.
        ancienne = self.instance.date_fin if self.instance.pk else None
        inchangee = ancienne is not None and (
            date_fin.replace(second=0, microsecond=0) == ancienne.replace(second=0, microsecond=0)
        )
        if not inchangee and date_fin < timezone.now():
            raise forms.ValidationError("La date de fin ne peut pas être dans le passé.")
        return date_fin

    def clean_image_couverture(self):
        image = self.cleaned_data.get("image_couverture")
        if not isinstance(image, UploadedFile):
            return image
        if image.size > TAILLE_MAX_COUVERTURE:
            raise forms.ValidationError("L'image ne doit pas dépasser 5 Mo.")
        format_image = getattr(getattr(image, "image", None), "format", None)
        if format_image not in FORMATS_COUVERTURE:
            raise forms.ValidationError("Formats acceptés : JPG, PNG ou WebP.")
        return image

    def clean_capacite(self):
        capacite = self.cleaned_data.get("capacite")
        if capacite is not None and capacite < 1:
            raise forms.ValidationError("La capacité doit être d'au moins 1 place.")
        return capacite

    @staticmethod
    def _position_modifiee(ancienne, nouvelle):
        if ancienne is None or nouvelle is None:
            return (ancienne is None) != (nouvelle is None)
        return abs(float(ancienne) - nouvelle) > 1e-6

    def clean(self):
        cleaned = super().clean()

        # Capacité : un nombre de places, ou « illimitée » (les deux s'excluent)
        if cleaned.get("capacite_illimitee"):
            cleaned["capacite"] = None
            self.errors.pop("capacite", None)
        elif self.va_publier and cleaned.get("capacite") is None and "capacite" not in self.errors:
            self.add_error(
                "capacite",
                "La capacité est obligatoire pour publier : indiquez un nombre de places "
                "ou cochez « Capacité illimitée ».",
            )

        # Publication d'un nouvel événement ou d'un brouillon : la date doit être à venir
        debut = cleaned.get("date_evenement")
        devient_publie = self.va_publier and self.statut_initial in (None, Evenement.Statut.BROUILLON)
        if devient_publie and debut and debut < timezone.now() and "date_evenement" not in self.errors:
            self.add_error("date_evenement", "Impossible de publier un événement dont la date est passée.")

        # Programme hybride : contrôlé et nettoyé ensuite par Evenement.clean()
        self.instance.planning_hybride = self._planning_soumis()

        latitude, longitude = cleaned.get("latitude"), cleaned.get("longitude")
        sans_lieu = not cleaned.get("lieu") or cleaned.get("mode") == Evenement.Mode.EN_LIGNE
        ancien = self.instance if self.instance.pk else None
        position_perimee = (
            ancien is not None and cleaned.get("lieu") != ancien.lieu
            and not self._position_modifiee(ancien.latitude, latitude)
            and not self._position_modifiee(ancien.longitude, longitude)
        )
        if sans_lieu or position_perimee or latitude is None or longitude is None:
            cleaned["latitude"] = cleaned["longitude"] = None
        else:
            cleaned["latitude"] = Decimal(str(round(latitude, 6)))
            cleaned["longitude"] = Decimal(str(round(longitude, 6)))
        return cleaned


DUREES_CRENEAU = [
    (60, "1 h"), (90, "1 h 30"), (120, "2 h"), (180, "3 h"), (240, "4 h"), (480, "8 h"),
    (1920, "2 jours"), (3360, "3 jours"),
]
PERIODE_MAX_CRENEAU = 90


class CreneauForm(forms.ModelForm):
    duree = forms.TypedChoiceField(label="Durée", choices=DUREES_CRENEAU, coerce=int)
    du = forms.DateField(label="À partir du", input_formats=["%Y-%m-%d"])
    au = forms.DateField(label="Jusqu'au", input_formats=["%Y-%m-%d"])

    class Meta:
        model = Evenement
        fields = [
            "titre", "description", "categorie", "categorie_autre", "mode", "lieu",
            "domaine", "competences_visees", "objectifs", "public_cible",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["description"].required = True
        for champ in self.fields.values():
            champ.error_messages["required"] = "À compléter."

    @staticmethod
    def periode_initiale():
        debut = timezone.localdate() + timedelta(days=settings.EVENEMENTS_CRENEAUX["delai_jours"])
        return debut, debut + timedelta(days=settings.EVENEMENTS_CRENEAUX["periode_jours"])

    def clean_du(self):
        return max(self.cleaned_data["du"], timezone.localdate())

    def clean(self):
        donnees = super().clean()
        mode = donnees.get("mode")
        if donnees.get("categorie") == Evenement.Categorie.AUTRE and not donnees.get("categorie_autre"):
            self.add_error("categorie_autre", "À compléter.")
        if mode and mode != Evenement.Mode.EN_LIGNE and not donnees.get("lieu"):
            self.add_error("lieu", "À compléter.")
        if mode == Evenement.Mode.HYBRIDE and donnees.get("duree") and donnees["duree"] < 1440:
            self.add_error("duree", "Un événement hybride dure au moins 2 jours.")
        du, au = donnees.get("du"), donnees.get("au")
        if du and au:
            if au < du:
                self.add_error("au", "La fin de la période doit suivre le début.")
            elif (au - du).days > PERIODE_MAX_CRENEAU:
                self.add_error("au", f"La période ne peut pas dépasser {PERIODE_MAX_CRENEAU} jours.")
        return donnees

    def _post_clean(self):
        for champ in self.Meta.fields:
            if champ in self.cleaned_data:
                setattr(self.instance, champ, self.cleaned_data[champ])


class AnnulationForm(forms.Form):
    """Motif (facultatif) communiqué aux inscrits lors de l'annulation d'un événement."""

    motif = forms.CharField(
        label="Motif de l'annulation",
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={
            "placeholder": "Ex. : intervenant indisponible, salle fermée…", "autocomplete": "off",
        }),
    )


class AvisForm(forms.Form):
    """EV-11 — note de 1 à 5 étoiles (obligatoire) et commentaire facultatif (1000 caractères)."""

    note = forms.TypedChoiceField(
        label="Note",
        choices=[(n, f"{n} étoile{'s' if n > 1 else ''}")
                 for n in range(AvisEvenement.NOTE_MIN, AvisEvenement.NOTE_MAX + 1)],
        coerce=int,
        widget=forms.RadioSelect,
        error_messages={
            "required": "Choisissez une note de 1 à 5 étoiles.",
            "invalid_choice": "Choisissez une note de 1 à 5 étoiles.",
        },
    )
    commentaire = forms.CharField(
        label="Commentaire",
        required=False,
        max_length=AvisEvenement.LONGUEUR_COMMENTAIRE,
        widget=forms.Textarea(attrs={
            "rows": 4, "maxlength": AvisEvenement.LONGUEUR_COMMENTAIRE,
            "placeholder": "Ce que vous avez apprécié, ce qui pourrait être amélioré…",
        }),
        error_messages={
            "max_length": f"Le commentaire ne doit pas dépasser {AvisEvenement.LONGUEUR_COMMENTAIRE} caractères.",
        },
    )

    def premiere_erreur(self):
        """Premier message d'erreur (affiché dans le bandeau de messages)."""
        for erreurs in self.errors.values():
            if erreurs:
                return erreurs[0]
        return "Avis invalide."
