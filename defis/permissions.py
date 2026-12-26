from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from detecteur.permissions import peut_revoir
from evenements.models import Evenement, Participation


def peut_gerer(utilisateur, evenement):
    return peut_revoir(utilisateur, evenement)


def evenement_gere(utilisateur, pk):
    evenement = get_object_or_404(Evenement, pk=pk)
    if not peut_gerer(utilisateur, evenement):
        raise PermissionDenied("Événement que vous n'organisez pas.")
    return evenement


def participe(utilisateur, evenement):
    if getattr(utilisateur, "is_admin", False):
        return False
    return Participation.objects.filter(
        evenement=evenement, utilisateur=utilisateur, statut=Participation.Statut.CONFIRMEE,
    ).exists()
