from .models import Notification


def notifications(request):
    utilisateur = getattr(request, "user", None)
    if utilisateur is None or not utilisateur.is_authenticated:
        return {}
    qs = Notification.objects.filter(utilisateur=utilisateur)
    return {
        "notifications_recentes": list(qs[:20]),
        "notifications_total": qs.count(),
        "notifications_non_lues": qs.filter(lue=False).count(),
    }
