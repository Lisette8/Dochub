from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from profils.models import FicheProfil

from . import recommandation
from .models import Consultation, Evenement, Favori, Participation


@receiver([post_save, post_delete], sender=Evenement, dispatch_uid="reco_evenement")
def evenement_modifie(sender, **kwargs):
    recommandation.invalider()


@receiver([post_save, post_delete], sender=Participation, dispatch_uid="reco_participation")
@receiver([post_save, post_delete], sender=Favori, dispatch_uid="reco_favori")
@receiver([post_save, post_delete], sender=Consultation, dispatch_uid="reco_consultation")
@receiver([post_save, post_delete], sender=FicheProfil, dispatch_uid="reco_fiche")
def activite_modifiee(sender, instance, **kwargs):
    recommandation.invalider(instance.utilisateur_id)
