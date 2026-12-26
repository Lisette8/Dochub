from django.db.models import Q

from evenements.models import Evenement, Participation


def evenements_revisables(utilisateur):
    if not getattr(utilisateur, "is_admin", False):
        return Evenement.objects.none()
    ids = Evenement.objects.filter(Q(cree_par=utilisateur) | Q(co_organisateurs=utilisateur)).values("pk")
    return Evenement.objects.filter(pk__in=ids)


def peut_revoir(utilisateur, evenement):
    if not getattr(utilisateur, "is_admin", False):
        return False
    return evenement.cree_par_id == utilisateur.pk or evenement.co_organisateurs.filter(pk=utilisateur.pk).exists()


def peut_evaluer(utilisateur, participation):
    evenement = participation.evenement
    return (
        getattr(utilisateur, "is_admin", False)
        and evenement.cree_par_id == utilisateur.pk
        and evenement.est_termine
        and participation.statut == Participation.Statut.CONFIRMEE
        and participation.present
    )
