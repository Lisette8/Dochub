from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .models import Notification


def _reponse(request, **donnees):
    if request.headers.get("x-requested-with") == "fetch":
        qs = Notification.objects.filter(utilisateur=request.user)
        return JsonResponse({"ok": True, "total": qs.count(), "non_lues": qs.filter(lue=False).count(), **donnees})
    suivant = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/"
    if not url_has_allowed_host_and_scheme(suivant, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        suivant = "/"
    return redirect(suivant)


@login_required
@require_POST
def supprimer(request, pk):
    get_object_or_404(Notification, pk=pk, utilisateur=request.user).delete()
    return _reponse(request)


@login_required
@require_POST
def marquer_lues(request):
    Notification.objects.filter(utilisateur=request.user, lue=False).update(lue=True)
    return _reponse(request)
