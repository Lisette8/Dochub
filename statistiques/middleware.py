import logging
from datetime import timedelta

from django.utils import timezone

from .models import Activite

logger = logging.getLogger(__name__)

# Nom de route Django -> type d'activité enregistré.
# Les fiches « document » (DocumentApp:detail / gestion_detail) sont réservées aux administrateurs :
# ce sont des pages de gestion, pas un usage de la plateforme. Elles ne sont plus journalisées.
ROUTES_SUIVIES = {
    "DocumentApp:telecharger": Activite.Type.TELECHARGEMENT,
    "actualites:detail": Activite.Type.CONSULTATION_ACTUALITE,
}

# Règle de dédoublonnage : une lecture d'actualité n'est comptée qu'une fois par utilisateur
# et par actualité sur 30 minutes (rechargement, retour arrière). Chaque téléchargement réussi
# est toujours compté : c'est un fichier réellement envoyé. L'historique existant n'est pas modifié.
TYPES_DEDOUBLONNES = {Activite.Type.CONSULTATION_ACTUALITE}
FENETRE_DEDOUBLONNAGE = timedelta(minutes=30)


class ActiviteMiddleware:
    """US-14 : journalise les lectures d'actualités et les téléchargements réussis.

    À placer dans settings.MIDDLEWARE après AuthenticationMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        match = getattr(request, "resolver_match", None)
        if (
            match is not None
            and request.method == "GET"
            and response.status_code == 200
            and match.view_name in ROUTES_SUIVIES
        ):
            user = getattr(request, "user", None)
            utilisateur = user if user is not None and user.is_authenticated else None
            type_ = ROUTES_SUIVIES[match.view_name]
            objet_id = match.kwargs.get("pk")
            try:
                if type_ in TYPES_DEDOUBLONNES and utilisateur is not None and Activite.objects.filter(
                    type=type_, utilisateur=utilisateur, objet_id=objet_id,
                    created_at__gte=timezone.now() - FENETRE_DEDOUBLONNAGE,
                ).exists():
                    return response
                Activite.objects.create(type=type_, utilisateur=utilisateur, objet_id=objet_id)
            except Exception:  # ne jamais casser la page pour une statistique
                logger.exception("Impossible d'enregistrer l'activité")
        return response
