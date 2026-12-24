from django import forms

from .models import AlerteTechnique, AnalyseInscription, CRITERES_EVALUATION, EvaluationParticipant

T = AnalyseInscription.Traitement

DECISIONS = [
    (T.ACCEPTEE, "Accepter l'inscription"),
    (T.EN_ATTENTE, "Mettre en attente"),
    (T.REFUSEE, "Refuser l'inscription"),
]


class DecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=DECISIONS, widget=forms.RadioSelect)
    motif = forms.CharField(
        required=False, max_length=500,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Motif de la décision"}),
    )

    def clean(self):
        donnees = super().clean()
        if donnees.get("decision") in (T.REFUSEE, T.EN_ATTENTE) and not donnees.get("motif", "").strip():
            self.add_error("motif", "Indiquez le motif de cette décision.")
        return donnees


class PrecisionsForm(forms.Form):
    question = forms.CharField(
        max_length=1000, required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class ReponseForm(forms.Form):
    reponse = forms.CharField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Votre objectif en quelques mots"}),
    )

    def clean_reponse(self):
        valeur = self.cleaned_data["reponse"].strip()
        if not valeur:
            raise forms.ValidationError("Écrivez votre réponse.")
        return valeur


class ExamenAlerteForm(forms.Form):
    statut = forms.ChoiceField(choices=[
        (AlerteTechnique.Statut.EXAMINEE, "Examinée"),
        (AlerteTechnique.Statut.CLASSEE, "Classer sans suite"),
    ])
    note = forms.CharField(max_length=255, required=False)


class EvaluationForm(forms.ModelForm):
    motif_rectification = forms.CharField(
        label="Motif de la rectification", max_length=500, required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta:
        model = EvaluationParticipant
        fields = [nom for nom, _ in CRITERES_EVALUATION] + ["incident_documente", "incident_description", "commentaire"]
        widgets = {
            **{nom: forms.RadioSelect for nom, _ in CRITERES_EVALUATION},
            "incident_description": forms.Textarea(attrs={"rows": 3, "placeholder": "Date, faits observés, mesures prises"}),
            "commentaire": forms.Textarea(attrs={"rows": 3, "placeholder": "Contexte factuel"}),
        }

    def clean(self):
        donnees = super().clean()
        if donnees.get("incident_documente") and not donnees.get("incident_description", "").strip():
            self.add_error("incident_description", "Décrivez les faits de l'incident.")
        if self.instance.pk and not donnees.get("motif_rectification", "").strip():
            self.add_error("motif_rectification", "Indiquez le motif de la rectification.")
        return donnees
