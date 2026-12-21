import re

from django import forms
from django.conf import settings
from django.utils import timezone

from .models import FicheProfil
from .referentiel import COMPETENCES_PERSONNELLES, COMPETENCES_TECHNIQUES, DOMAINES, TYPES_EXPERIENCE

ELEMENT_MAX = 60
TELEPHONE = re.compile(r"^\+?[0-9 ().-]{6,30}$")

SIGNATURES_CV = [
    ("pdf", lambda d: d.startswith(b"%PDF-")),
    ("jpg", lambda d: d.startswith(b"\xff\xd8\xff")),
    ("png", lambda d: d.startswith(b"\x89PNG\r\n\x1a\n")),
]


class ListeField(forms.CharField):
    widget = forms.Textarea

    def __init__(self, *args, max_elements=30, suggestions=None, **kwargs):
        kwargs.setdefault("required", False)
        super().__init__(*args, **kwargs)
        self.max_elements = max_elements
        self.widget.attrs.update({"rows": 3, "data-tags": "1"})
        if suggestions:
            self.widget.attrs["data-suggestions"] = "|".join(suggestions)

    def prepare_value(self, value):
        if isinstance(value, (list, tuple)):
            return "\n".join(str(v) for v in value)
        return value

    def to_python(self, value):
        if isinstance(value, (list, tuple)):
            value = "\n".join(str(v) for v in value)
        texte = super().to_python(value) or ""
        elements, vus = [], set()
        for brut in re.split(r"[\n;,]+", texte):
            element = re.sub(r"\s+", " ", brut).strip(" •·*-–\t")
            if element and element.lower() not in vus:
                vus.add(element.lower())
                elements.append(element)
        return elements

    def validate(self, value):
        if self.required and not value:
            raise forms.ValidationError(self.error_messages["required"], code="required")
        if len(value) > self.max_elements:
            raise forms.ValidationError(f"{self.max_elements} éléments maximum.")
        trop_longs = [v for v in value if len(v) > ELEMENT_MAX]
        if trop_longs:
            raise forms.ValidationError(f"« {trop_longs[0][:30]}… » dépasse {ELEMENT_MAX} caractères.")


class FicheForm(forms.ModelForm):
    domaines_secondaires = ListeField(label="Domaines secondaires", max_elements=8, suggestions=list(DOMAINES))
    competences_techniques = ListeField(label="Compétences techniques", max_elements=40, suggestions=COMPETENCES_TECHNIQUES)
    competences_personnelles = ListeField(label="Compétences personnelles", max_elements=20,
                                          suggestions=COMPETENCES_PERSONNELLES)
    centres_interet = ListeField(label="Centres d'intérêt", max_elements=20)
    apprentissages = ListeField(label="Domaines d'apprentissage souhaités", max_elements=15, suggestions=list(DOMAINES))

    class Meta:
        model = FicheProfil
        fields = [
            "titre", "telephone", "ville", "resume", "domaine_principal", "domaines_secondaires",
            "competences_techniques", "competences_personnelles", "centres_interet", "apprentissages", "objectifs",
        ]
        widgets = {
            "titre": forms.TextInput(attrs={"placeholder": "Étudiant en génie logiciel"}),
            "telephone": forms.TextInput(attrs={"placeholder": "+216 20 000 000", "autocomplete": "tel"}),
            "ville": forms.TextInput(attrs={"placeholder": "Tunis", "autocomplete": "address-level2"}),
            "resume": forms.Textarea(attrs={"rows": 4, "maxlength": 1200}),
            "domaine_principal": forms.TextInput(attrs={"list": "profil-domaines", "autocomplete": "off"}),
            "objectifs": forms.Textarea(attrs={"rows": 4, "maxlength": 1200}),
        }

    def clean_telephone(self):
        telephone = self.cleaned_data["telephone"].strip()
        if telephone and not TELEPHONE.match(telephone):
            raise forms.ValidationError("Numéro de téléphone invalide.")
        return telephone

    def clean_resume(self):
        return self._texte_limite("resume")

    def clean_objectifs(self):
        return self._texte_limite("objectifs")

    def _texte_limite(self, nom):
        texte = self.cleaned_data[nom].strip()
        if len(texte) > 1200:
            raise forms.ValidationError("1200 caractères maximum.")
        return texte


def champ_annee(label):
    annee_max = timezone.localdate().year + 10
    return forms.IntegerField(
        label=label, required=False, min_value=1950, max_value=annee_max,
        error_messages={"min_value": "Année invalide.", "max_value": "Année invalide.", "invalid": "Année invalide."},
        widget=forms.NumberInput(attrs={"placeholder": "AAAA", "inputmode": "numeric"}),
    )


class PeriodeMixin:
    def clean(self):
        donnees = super().clean()
        debut, fin = donnees.get("annee_debut"), donnees.get("annee_fin")
        if donnees.get("en_cours"):
            donnees["annee_fin"] = None
        elif debut and fin and fin < debut:
            self.add_error("annee_fin", "L'année de fin précède l'année de début.")
        for nom, valeur in list(donnees.items()):
            if isinstance(valeur, str):
                donnees[nom] = valeur.strip()
        return donnees


class FormationForm(PeriodeMixin, forms.Form):
    diplome = forms.CharField(label="Diplôme ou formation", max_length=150,
                              error_messages={"required": "Indiquez le diplôme ou la formation."})
    etablissement = forms.CharField(label="Établissement", max_length=150, required=False)
    domaine = forms.CharField(label="Spécialité", max_length=120, required=False)
    annee_debut = champ_annee("Début")
    annee_fin = champ_annee("Fin")
    en_cours = forms.BooleanField(label="En cours", required=False)
    description = forms.CharField(label="Description", max_length=600, required=False,
                                  widget=forms.Textarea(attrs={"rows": 2}))


class ExperienceForm(PeriodeMixin, forms.Form):
    poste = forms.CharField(label="Poste", max_length=150, error_messages={"required": "Indiquez le poste."})
    organisation = forms.CharField(label="Organisation", max_length=150, required=False)
    type_contrat = forms.ChoiceField(label="Type", choices=TYPES_EXPERIENCE, initial="STAGE")
    annee_debut = champ_annee("Début")
    annee_fin = champ_annee("Fin")
    en_cours = forms.BooleanField(label="En cours", required=False)
    description = forms.CharField(label="Missions", max_length=800, required=False,
                                  widget=forms.Textarea(attrs={"rows": 2}))


class ProjetForm(forms.Form):
    titre = forms.CharField(label="Projet", max_length=150, error_messages={"required": "Indiquez le nom du projet."})
    annee = champ_annee("Année")
    lien = forms.URLField(label="Lien", required=False, max_length=300,
                          error_messages={"invalid": "Adresse web invalide."},
                          widget=forms.URLInput(attrs={"placeholder": "https://"}))
    technologies = ListeField(label="Technologies", max_elements=15, suggestions=COMPETENCES_TECHNIQUES)
    description = forms.CharField(label="Description", max_length=800, required=False,
                                  widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        donnees = super().clean()
        for nom in ("titre", "description"):
            if isinstance(donnees.get(nom), str):
                donnees[nom] = donnees[nom].strip()
        return donnees


FormationFormSet = forms.formset_factory(FormationForm, extra=0, can_delete=True, max_num=15, validate_max=True)
ExperienceFormSet = forms.formset_factory(ExperienceForm, extra=0, can_delete=True, max_num=20, validate_max=True)
ProjetFormSet = forms.formset_factory(ProjetForm, extra=0, can_delete=True, max_num=20, validate_max=True)


def lignes(formset):
    resultat = []
    for form in formset.forms:
        donnees = getattr(form, "cleaned_data", None)
        if not donnees or donnees.get("DELETE"):
            continue
        resultat.append({cle: valeur for cle, valeur in donnees.items() if cle != "DELETE"})
    return resultat


class ImportCvForm(forms.Form):
    fichier = forms.FileField(
        label="CV", error_messages={"required": "Choisissez un fichier.", "empty": "Le fichier est vide."},
        widget=forms.FileInput(attrs={"accept": "application/pdf,image/jpeg,image/png"}),
    )

    def clean_fichier(self):
        fichier = self.cleaned_data["fichier"]
        taille_max = settings.PROFIL_CV_TAILLE_MAX_MO
        if fichier.size > taille_max * 1024 * 1024:
            raise forms.ValidationError(f"Le fichier dépasse {taille_max} Mo.")
        debut = fichier.read(16)
        fichier.seek(0)
        format_ = next((ext for ext, correspond in SIGNATURES_CV if correspond(debut)), None)
        if format_ is None:
            raise forms.ValidationError("Format non accepté : PDF, JPG, JPEG ou PNG.")
        fichier.format_cv = format_
        return fichier
