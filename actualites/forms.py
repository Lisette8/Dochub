from django import forms

from DocumentApp.models import Document

from .models import Actualite


class ActualiteForm(forms.ModelForm):
    class Meta:
        model = Actualite
        fields = ["titre", "description", "categorie", "statut", "epinglee", "mots_cles", "documents"]
        labels = {"epinglee": "Épingler sur la page d'accueil"}
        widgets = {
            "description": forms.Textarea(attrs={"rows": 8}),
            "documents": forms.CheckboxSelectMultiple,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["documents"].queryset = Document.objects.order_by("titreDocument")
        self.fields["documents"].required = False