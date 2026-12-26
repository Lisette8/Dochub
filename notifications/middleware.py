from django.contrib import messages

from .models import Notification
from .service import noter

NIVEAUX = {messages.SUCCESS: Notification.Niveau.SUCCES, messages.INFO: Notification.Niveau.INFO}


class NotificationsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.method != "POST" or response.status_code >= 400:
            return response
        utilisateur = getattr(request, "user", None)
        if utilisateur is None or not utilisateur.is_authenticated:
            return response
        stockage = getattr(request, "_messages", None)
        for message in getattr(stockage, "_queued_messages", []):
            niveau = NIVEAUX.get(message.level)
            if niveau is None:
                continue
            lien = response.get("Location", "") if response.status_code in (301, 302, 303) else ""
            noter(utilisateur, message.message, lien if lien.startswith("/") else "", niveau)
        return response
