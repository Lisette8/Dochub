import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.decorators.debug import sensitive_post_parameters
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView

from . import double_auth
from .compte_forms import VerificationDoubleAuthForm
from .forms import ActivationForm, LoginForm, RegisterForm
from .journal import enregistrer_evenement
from .models import JournalSecurite, User
from .permissions import IsAdmin
from .serializers import AdminCreateUserSerializer, TokenAvecCodeSerializer, UserSerializer

# Connexion en deux étapes : compte dont le mot de passe est bon, en attente du code de l'application
SESSION_ATTENTE_2FA = "double_auth_attente"
from .services import create_account_by_admin


# ---------- Pages ----------

class LoginView(auth_views.LoginView):
    template_name = "users/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        user = form.get_user()
        if user.totp_actif:
            # Mot de passe correct, mais pas encore connecté : le code de l'application est demandé.
            self.request.session[SESSION_ATTENTE_2FA] = {
                "user": user.pk, "backend": user.backend, "souvenir": bool(form.cleaned_data.get("remember_me")),
                "suite": self.get_success_url(), "essais": 0,
                "expire": time.time() + settings.TOTP_DELAI_MINUTES * 60,
            }
            return redirect("users:verification_2fa")
        response = super().form_valid(form)
        appliquer_souvenir(self.request, form.cleaned_data.get("remember_me"))
        return response


def appliquer_souvenir(request, souvenir):
    if not souvenir:
        # Sans « Se souvenir de moi », la session expire à la fermeture du navigateur.
        request.session.set_expiry(0)


@sensitive_post_parameters()
def verification_2fa(request):
    """Connexion, 2e étape : code de l'application (ou code de secours)."""
    attente = request.session.get(SESSION_ATTENTE_2FA)
    if request.user.is_authenticated or not attente:
        return redirect("users:dashboard" if request.user.is_authenticated else "users:login")
    user = User.objects.filter(pk=attente["user"], is_active=True, totp_actif=True).first()
    if user is None or time.time() > attente["expire"]:
        del request.session[SESSION_ATTENTE_2FA]
        messages.warning(request, "Le délai pour saisir le code est dépassé. Reconnectez-vous.")
        return redirect("users:login")
    form = VerificationDoubleAuthForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if double_auth.verifier_code(user, form.cleaned_data["code"]):
            del request.session[SESSION_ATTENTE_2FA]
            login(request, user, backend=attente["backend"])
            appliquer_souvenir(request, attente["souvenir"])
            return redirect(attente["suite"])
        attente["essais"] += 1
        enregistrer_evenement(
            JournalSecurite.Action.CONNEXION_ECHOUEE,
            request=request,
            utilisateur=user,
            details="Code de double authentification incorrect",
        )
        restants = settings.TOTP_TENTATIVES - attente["essais"]
        if restants <= 0:
            del request.session[SESSION_ATTENTE_2FA]
            messages.error(request, "Trop de codes incorrects. Reconnectez-vous.")
            return redirect("users:login")
        request.session[SESSION_ATTENTE_2FA] = attente
        form.add_error("code", f"Code incorrect. Il vous reste {restants} essai{'s' if restants > 1 else ''}.")
    return render(request, "users/verification_2fa.html", {"form": form})


class LogoutView(auth_views.LogoutView):
    pass


def register(request):
    """Inscription : un visiteur crée son propre compte (rôle Utilisateur uniquement)."""
    if request.user.is_authenticated:
        return redirect("users:dashboard")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user, backend="users.backends.StatutBackend")
        request.session.set_expiry(0)
        messages.success(request, "Bienvenue sur Insight Hub, votre compte a été créé.")
        return redirect("users:dashboard")
    return render(request, "users/register.html", {"form": form})


class ActivateView(auth_views.PasswordResetConfirmView):
    """Lien reçu par e-mail après la création du compte par l'admin (US-05) :
    l'utilisateur choisit son mot de passe. Le lien n'est valable qu'une fois."""

    template_name = "users/activate.html"
    form_class = ActivationForm
    success_url = reverse_lazy("users:login")
    reset_url_token = "definir-mot-de-passe"

    def form_valid(self, form):
        response = super().form_valid(form)
        enregistrer_evenement(
            JournalSecurite.Action.MOT_DE_PASSE_MODIFIE,
            request=self.request,
            utilisateur=form.user,
            auteur=form.user,
            details="Activation du compte",
        )
        messages.success(self.request, "Mot de passe enregistré. Vous pouvez maintenant vous connecter.")
        return response


@login_required
def dashboard(request):
    context = {}
    if request.user.is_admin:
        users = User.objects.all()
        context["stats"] = {
            "users": users.count(),
            "admins": users.filter(role=User.Role.ADMIN).count(),
            "active": users.filter(is_active=True).count(),
            "inactive": users.filter(is_active=False).count(),
        }
    return render(request, "users/dashboard.html", context)


# ---------- API ----------

class TokenAvecCodeView(TokenObtainPairView):
    """POST /api/auth/token/ : email + mot de passe, et « code » si la double authentification est activée."""

    serializer_class = TokenAvecCodeSerializer


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def me(request):
    """GET /api/auth/me/ : infos de l'utilisateur authentifié (JWT requis)."""
    return Response(UserSerializer(request.user).data)


class UserListCreateAPI(generics.ListCreateAPIView):
    """GET /api/users/ : liste des comptes ; POST : US-05 création d'un compte avec rôle.
    Réservé à l'administrateur (JWT requis)."""

    permission_classes = [IsAdmin]
    queryset = User.objects.order_by("-date_joined")

    def get_serializer_class(self):
        return AdminCreateUserSerializer if self.request.method == "POST" else UserSerializer

    def create(self, request, *args, **kwargs):
        serializer = AdminCreateUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = create_account_by_admin(request, **serializer.validated_data)
        enregistrer_evenement(
            JournalSecurite.Action.ACTION_ADMIN,
            request=request,
            utilisateur=user,
            details=f"Création du compte via API ({user.get_role_display()})",
        )
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)
