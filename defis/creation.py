import logging

from django.contrib import messages

from . import ressources
from .forms import ConfigurationInitialeForm

logger = logging.getLogger(__name__)


class CreationDefis:
    def __init__(self, request):
        self.request = request
        self.form = ConfigurationInitialeForm(request.POST if request.method == "POST" else None)
        self.demandes, self.erreurs, self.attente = [], [], []
        if request.method == "POST":
            self.demandes, self.erreurs = ressources.lire_requete(request)
            self.attente = ressources.en_attente(request.user, request.POST.getlist("ressource_attente"))

    def est_valide(self):
        return self.form.is_valid() and not self.erreurs

    def conserver(self):
        ressources.purger_attente()
        self.attente += ressources.ajouter(self.demandes, self.request.user)
        self.demandes = []

    def appliquer(self, evenement):
        try:
            self.form.enregistrer(evenement)
            ressources.rattacher(evenement, self.attente)
            ressources.ajouter(self.demandes, self.request.user, evenement)
        except Exception:
            logger.exception("Ressources non enregistrées (événement %s).", evenement.pk)
            messages.warning(self.request, "L'événement est enregistré, mais ses ressources n'ont pas pu être ajoutées.")

    def contexte(self):
        return {
            "defis_form": self.form, "erreurs_ressources": self.erreurs, "ressources_attente": self.attente,
            **ressources.contexte(),
        }
