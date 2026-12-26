from django import forms

from . import generation
from .models import ConfigurationDefis, Defi, Question, Ressource, TypeDefi

Q = Question.Type


class RessourceForm(forms.ModelForm):
    fichier = forms.FileField(label="Remplacer le fichier", required=False)

    class Meta:
        model = Ressource
        fields = ["titre", "type", "url", "description", "texte_fourni"]
        labels = {"titre": "Titre", "type": "Type", "url": "Lien", "description": "Description", "texte_fourni": "Transcription"}
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3, "maxlength": 2000}),
            "texte_fourni": forms.Textarea(attrs={"rows": 8}),
            "url": forms.URLInput(attrs={"autocomplete": "off"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .ressources import ACCEPT

        self.fields["fichier"].widget.attrs["accept"] = ACCEPT
        if self.instance.fichier:
            del self.fields["url"], self.fields["texte_fourni"]
        else:
            del self.fields["fichier"]
            self.fields["url"].required = True

    def _post_clean(self):
        pass


class ConfigurationForm(forms.ModelForm):
    types = forms.MultipleChoiceField(
        label="Types de défis", choices=TypeDefi.choices, widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Choisissez au moins un type de défi."},
    )
    nombre = forms.IntegerField(label="Nombre de défis", min_value=1, max_value=generation.NOMBRE_MAX)
    duree = forms.IntegerField(label="Durée par défi (min)", min_value=1, max_value=240)
    tentatives_max = forms.IntegerField(label="Tentatives autorisées", min_value=1, max_value=10)

    class Meta:
        model = ConfigurationDefis
        fields = [
            "active", "nombre", "types", "difficulte", "langue", "duree", "duree_limitee", "public_cible", "objectifs",
            "moment", "tentatives_max", "adaptation", "classement", "classement_visibilite", "classement_temps",
        ]
        labels = {
            "active": "Activer les défis", "difficulte": "Difficulté", "langue": "Langue", "duree_limitee": "Appliquer la durée comme limite",
            "public_cible": "Public cible", "objectifs": "Objectifs pédagogiques", "moment": "Moment",
            "adaptation": "Difficulté adaptative", "classement": "Activer le classement",
            "classement_visibilite": "Classement visible par", "classement_temps": "Départager par le temps",
        }
        widgets = {"objectifs": forms.Textarea(attrs={"rows": 3}), "moment": forms.RadioSelect}


class ConfigurationInitialeForm(forms.Form):
    defis_active = forms.BooleanField(label="Activer les défis", required=False)
    defis_nombre = forms.IntegerField(label="Nombre", required=False, min_value=1, max_value=generation.NOMBRE_MAX, initial=5)
    defis_difficulte = forms.ChoiceField(
        label="Difficulté", required=False, choices=[("", "Automatique"), *ConfigurationDefis.Niveau.choices],
    )
    defis_moment = forms.ChoiceField(
        label="Moment", required=False, choices=[("", "Automatique"), *generation.Moment.choices],
    )

    def enregistrer(self, evenement):
        donnees = self.cleaned_data
        if not donnees.get("defis_active"):
            return None
        valeurs = generation.configuration_initiale(evenement)
        valeurs["nombre"] = donnees.get("defis_nombre") or valeurs["nombre"]
        valeurs["difficulte"] = donnees.get("defis_difficulte") or valeurs["difficulte"]
        valeurs["moment"] = donnees.get("defis_moment") or valeurs["moment"]
        config, _ = ConfigurationDefis.objects.update_or_create(evenement=evenement, defaults={"active": True, **valeurs})
        return config


class DefiForm(forms.ModelForm):
    duree = forms.IntegerField(label="Durée (min)", min_value=1, max_value=240)
    tentatives_max = forms.IntegerField(label="Tentatives", min_value=1, max_value=10)

    class Meta:
        model = Defi
        fields = [
            "titre", "consigne", "contexte", "difficulte", "langue", "duree", "duree_limitee", "tentatives_max", "moment", "explication",
        ]
        labels = {
            "titre": "Titre", "consigne": "Consigne", "contexte": "Contexte", "difficulte": "Difficulté", "langue": "Langue",
            "duree_limitee": "Limite de temps", "moment": "Moment", "explication": "Explication pédagogique",
        }
        widgets = {
            "consigne": forms.Textarea(attrs={"rows": 3}), "contexte": forms.Textarea(attrs={"rows": 4}),
            "explication": forms.Textarea(attrs={"rows": 3}),
        }


def lignes_question(question):
    solution = question.solution
    if question.type == Q.QCM:
        lignes = [{"texte": c["texte"], "correct": c["id"] in solution["bonnes"]} for c in question.options["choix"]]
        return lignes + [{"texte": "", "correct": False}] * max(0, min(2, 8 - len(lignes)))
    if question.type == Q.ASSOCIATION:
        droite = {e["id"]: e["texte"] for e in question.options["droite"]}
        lignes = [{"gauche": e["texte"], "droite": droite[solution["paires"][e["id"]]]} for e in question.options["gauche"]]
        return lignes + [{"gauche": "", "droite": ""}] * max(0, min(1, 8 - len(lignes)))
    if question.type == Q.CLASSEMENT:
        textes = {e["id"]: e["texte"] for e in question.options["elements"]}
        lignes = [{"texte": textes[i]} for i in solution["ordre"]]
        return lignes + [{"texte": ""}] * max(0, min(1, 8 - len(lignes)))
    if question.est_redigee:
        return list(question.criteres) + [{"libelle": "", "points": ""}] * max(0, min(1, 5 - len(question.criteres)))
    return []


def lire_question(question, donnees):
    p = f"q{question.pk}"
    erreurs = []
    question.enonce = donnees.get(f"{p}-enonce", "").strip()[:2000]
    question.explication = donnees.get(f"{p}-explication", "").strip()[:2000]
    question.notion = donnees.get(f"{p}-notion", "").strip()[:120]
    if len(question.enonce) < 5:
        erreurs.append("l'énoncé est trop court")
    points = donnees.get(f"{p}-points", "")
    question.points = int(points) if points.isdigit() else question.points
    if question.type == Q.QCM:
        textes = [t.strip()[:300] for t in donnees.getlist(f"{p}-choix")]
        bons = set(donnees.getlist(f"{p}-correct"))
        choix = [(t, str(i) in bons) for i, t in enumerate(textes) if t][:8]
        corrects = sum(c for _, c in choix)
        if len(choix) < 2 or len({t.casefold() for t, _ in choix}) != len(choix):
            erreurs.append("il faut au moins deux propositions différentes")
        elif not corrects or corrects == len(choix):
            erreurs.append("il faut au moins une bonne et une mauvaise réponse")
        else:
            question.options, question.solution = generation.contenu_qcm(choix)
    elif question.type == Q.VRAI_FAUX:
        question.solution = {"vrai": donnees.get(f"{p}-vrai") == "vrai"}
    elif question.type == Q.ASSOCIATION:
        paires = [
            (g.strip()[:300], d.strip()[:300])
            for g, d in zip(donnees.getlist(f"{p}-gauche"), donnees.getlist(f"{p}-droite")) if g.strip() or d.strip()
        ][:8]
        if len(paires) < 2 or any(not g or not d for g, d in paires):
            erreurs.append("il faut au moins deux paires complètes")
        elif len({d.casefold() for _, d in paires}) != len(paires) or len({g.casefold() for g, _ in paires}) != len(paires):
            erreurs.append("les éléments doivent être différents")
        else:
            question.options, question.solution = generation.contenu_association(paires)
    elif question.type == Q.CLASSEMENT:
        elements = [t.strip()[:300] for t in donnees.getlist(f"{p}-element") if t.strip()][:8]
        if len(elements) < 2 or len({e.casefold() for e in elements}) != len(elements):
            erreurs.append("il faut au moins deux éléments différents")
        else:
            question.options, question.solution = generation.contenu_classement(elements)
    else:
        criteres = []
        for libelle, valeur in zip(donnees.getlist(f"{p}-critere"), donnees.getlist(f"{p}-critere-points")):
            if libelle.strip():
                criteres.append({"libelle": libelle.strip()[:300], "points": min(max(int(valeur) if valeur.isdigit() else 1, 1), 10)})
        if not criteres:
            erreurs.append("il faut au moins un critère de correction")
        else:
            question.criteres = criteres[:5]
            question.points = sum(c["points"] for c in question.criteres)
        question.solution = {**question.solution, "acceptees": [
            t.strip()[:300] for t in donnees.get(f"{p}-acceptees", "").splitlines() if t.strip()
        ][:10]}
    if not 1 <= question.points <= 50:
        erreurs.append("le barème doit être compris entre 1 et 50 points")
    return [f"Question {question.ordre} : {e}." for e in erreurs]


class PseudonymeForm(forms.Form):
    pseudonyme = forms.CharField(label="Pseudonyme", min_length=3, max_length=40, strip=True)


class CorrectionForm(forms.Form):
    points = forms.DecimalField(label="Points", min_value=0, max_digits=5, decimal_places=2)
    retour = forms.CharField(label="Retour au participant", required=False, max_length=3000)

    def __init__(self, *args, maximum, **kwargs):
        super().__init__(*args, **kwargs)
        self.maximum = maximum

    def clean_points(self):
        points = self.cleaned_data["points"]
        if points > self.maximum:
            raise forms.ValidationError("Note trop élevée.")
        return points
