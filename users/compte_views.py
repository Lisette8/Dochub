"""Sprint 2 : paramètres du compte (tous les utilisateurs) et « Mot de passe oublié »."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from notifications.service import noter

from . import double_auth
from .compte_forms import (
    CODE_LONGUEUR, ActivationDoubleAuthForm, DemandeCodeForm, DesactivationDoubleAuthForm, EmailForm, MotDePasseForm,
    NouveauMotDePasseForm, ProfilForm,
)
from .journal import enregistrer_evenement
from .models import JournalSecurite
from .reinitialisation import compte_pour, envoyer_code, prevenir_changement, verifier_code
from .securite_ia import score_securite_utilisateur

SESSION_EMAIL = "reinit_email"  # adresse saisie à l'étape 1, reprise à l'étape 2
SESSION_SECRET_2FA = "double_auth_secret"  # clé affichée en QR code, en attente du premier code
SESSION_CODES_2FA = "double_auth_codes"    # codes de secours à afficher une seule fois
REGLAGE_2FA = "réglage de double authentification"  # pour l'e-mail de sécurité


# ---------------------------------------------------------------- Paramètres du compte

@sensitive_post_parameters()
@login_required
def parametres(request):
    """Une page, plusieurs formulaires : profil (nom + photo), adresse e-mail, mot de passe,
    double authentification. Le champ caché « section » indique lequel a été envoyé."""
    user = request.user
    section = request.POST.get("section") if request.method == "POST" else None
    if section and section.startswith("double_auth"):
        reponse = _double_auth(request, section)
        if reponse:
            return reponse
    profil = ProfilForm(request.POST if section == "profil" else None,
                        request.FILES if section == "profil" else None, instance=user)
    email = EmailForm(user, request.POST if section == "email" else None)
    mot_de_passe = MotDePasseForm(user, request.POST if section == "mot_de_passe" else None)

    if section == "profil" and profil.is_valid():
        profil.save()
        messages.success(request, "Votre profil a été mis à jour.")
        return redirect("users:parametres")
    if section == "email" and email.is_valid():
        ancienne = user.email
        user.email = email.cleaned_data["email"]
        user.save(update_fields=["email"])
        prevenir_changement(user, "adresse e-mail", adresse=ancienne)  # l'ancienne adresse est prévenue
        enregistrer_evenement(
            JournalSecurite.Action.EMAIL_MODIFIE,
            request=request,
            utilisateur=user,
            auteur=user,
            details=f"Ancienne adresse : {ancienne}",
        )
        messages.success(request, f"Votre adresse e-mail est maintenant {user.email}.")
        return redirect("users:parametres")
    if section == "mot_de_passe" and mot_de_passe.is_valid():
        mot_de_passe.save()
        update_session_auth_hash(request, user)  # l'utilisateur reste connecté
        prevenir_changement(user, "mot de passe")
        enregistrer_evenement(
            JournalSecurite.Action.MOT_DE_PASSE_MODIFIE,
            request=request,
            utilisateur=user,
            auteur=user,
            details="Via paramètres du compte",
        )
        messages.success(request, "Votre mot de passe a été modifié.")
        return redirect("users:parametres")
    if section:
        user.refresh_from_db()  # un formulaire refusé ne doit pas changer ce qui est affiché

    return render(request, "users/parametres.html", {
        "profil": profil, "email_form": email, "mot_de_passe": mot_de_passe, "section": section,
        "score_securite": score_securite_utilisateur(user),
        "autres_sessions": _autres_sessions_user(request, user, count_only=True),
        **_contexte_double_auth(request, section),
    })


def _autres_sessions_user(request, user, *, count_only=False):
    """Retourne les sessions actives de `user` autres que la session courante (ou leur nombre)."""
    actuelle = request.session.session_key
    actives = Session.objects.filter(expire_date__gt=timezone.now())
    autres = []
    for session in actives:
        if actuelle and session.session_key == actuelle:
            continue
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id")) == str(user.pk):
            autres.append(session)
    return len(autres) if count_only else autres


@require_POST
@login_required
def deconnecter_autres_sessions(request):
    """Déconnecte tous les autres appareils/navigateurs de l'utilisateur connecté."""
    autres = _autres_sessions_user(request, request.user)
    pks = [s.pk for s in autres]
    if pks:
        Session.objects.filter(pk__in=pks).delete()
        enregistrer_evenement(
            JournalSecurite.Action.SESSIONS_DECONNECTEES,
            request=request,
            utilisateur=request.user,
            auteur=request.user,
            details=f"{len(pks)} autre(s) session(s) fermée(s)",
        )
        messages.success(request, f"{len(pks)} autre(s) session(s) déconnectée(s).")
    else:
        messages.info(request, "Aucune autre session active détectée.")
    return redirect("users:parametres")


def _retour_double_auth():
    return redirect(reverse("users:parametres") + "#double-auth")


def _double_auth(request, section):
    """Boutons de la carte « Double authentification ». Renvoie une redirection,
    ou None pour réafficher la page avec les erreurs du formulaire."""
    user, session = request.user, request.session
    if section == "double_auth_demarrer" and not user.totp_actif:
        session[SESSION_SECRET_2FA] = double_auth.nouveau_secret()
    elif section == "double_auth_annuler":
        session.pop(SESSION_SECRET_2FA, None)
    elif section == "double_auth_activer" and not user.totp_actif:
        secret = session.get(SESSION_SECRET_2FA)
        form = ActivationDoubleAuthForm(request.POST)
        if not secret:
            messages.warning(request, "Cliquez d'abord sur « Activer » pour obtenir un QR code.")
        elif form.is_valid():
            pas = double_auth.pas_du_code(secret, form.cleaned_data["code"])
            if pas is None:
                return None  # l'erreur est ajoutée par _contexte_double_auth
            session[SESSION_CODES_2FA] = double_auth.activer(user, secret, pas)
            del session[SESSION_SECRET_2FA]
            prevenir_changement(user, REGLAGE_2FA)
            enregistrer_evenement(
                JournalSecurite.Action.DOUBLE_AUTH_ACTIVEE,
                request=request,
                utilisateur=user,
                auteur=user,
            )
            messages.success(request, "La double authentification est activée.")
        else:
            return None
    elif section == "double_auth_desactiver" and user.totp_actif:
        form = DesactivationDoubleAuthForm(user, request.POST)
        if not form.is_valid() or not double_auth.verifier_code(user, form.cleaned_data["code"]):
            return None
        double_auth.desactiver(user)
        prevenir_changement(user, REGLAGE_2FA)
        enregistrer_evenement(
            JournalSecurite.Action.DOUBLE_AUTH_DESACTIVEE,
            request=request,
            utilisateur=user,
            auteur=user,
            details="Désactivée par l'utilisateur",
        )
        messages.success(request, "La double authentification est désactivée.")
    elif section == "double_auth_regenerer" and user.totp_actif:
        session[SESSION_CODES_2FA] = double_auth.nouveaux_codes_secours(user)
        messages.success(request, "Nouveaux codes de secours créés : les anciens ne fonctionnent plus.")
    return _retour_double_auth()


def _contexte_double_auth(request, section):
    """Ce qu'affiche la carte « Double authentification »."""
    user, session = request.user, request.session
    post = request.POST if request.method == "POST" else None
    activation = ActivationDoubleAuthForm(post if section == "double_auth_activer" else None)
    desactivation = DesactivationDoubleAuthForm(user, post if section == "double_auth_desactiver" else None)
    # Formulaire valide mais code refusé (vérifié dans _double_auth)
    if activation.is_bound and activation.is_valid():
        activation.add_error("code", "Code incorrect. Vérifiez l'heure du téléphone et réessayez.")
    if desactivation.is_bound and desactivation.is_valid():
        desactivation.add_error("code", "Code incorrect.")
    contexte = {
        "activation_2fa": activation, "desactivation_2fa": desactivation,
        "codes_secours": session.pop(SESSION_CODES_2FA, None),  # affichés une seule fois
        "codes_secours_restants": user.codes_secours.filter(utilise=False).count() if user.totp_actif else 0,
    }
    secret = session.get(SESSION_SECRET_2FA)
    if secret and not user.totp_actif:
        contexte["secret_2fa"] = secret
        contexte["qr_2fa"] = double_auth.qr_code_svg(double_auth.lien_application(user, secret))
    return contexte


@require_POST
@login_required
def supprimer_photo(request):
    request.user.supprimer_photo()
    messages.success(request, "Votre photo de profil a été retirée.")
    return redirect("users:parametres")


# ---------------------------------------------------------------- Mot de passe oublié

def mot_de_passe_oublie(request):
    """Étape 1 : l'utilisateur donne son adresse, on envoie un code (si un compte actif existe)."""
    if request.user.is_authenticated:
        return redirect("users:parametres")
    form = DemandeCodeForm(request.POST or None, initial={"email": request.session.get(SESSION_EMAIL, "")})
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        envoyer_code(email)
        request.session[SESSION_EMAIL] = email
        # Même message que le compte existe ou non.
        messages.info(request, f"Si un compte actif utilise {email}, un code à {CODE_LONGUEUR} chiffres "
                               f"vient d'y être envoyé. Il est valable {settings.CODE_REINIT_MINUTES} minutes.")
        return redirect("users:code_reinitialisation")
    return render(request, "users/mot_de_passe_oublie.html", {"form": form})


@sensitive_post_parameters()
def code_reinitialisation(request):
    """Étape 2 : code reçu + nouveau mot de passe."""
    if request.user.is_authenticated:
        return redirect("users:parametres")
    email = request.session.get(SESSION_EMAIL)
    if not email:
        return redirect("users:mot_de_passe_oublie")
    form = NouveauMotDePasseForm(compte_pour(email), request.POST or None)
    if request.method == "POST" and form.is_valid():
        user, erreur = verifier_code(email, form.cleaned_data["code"])
        if erreur:
            form.add_error("code", erreur)
        else:
            user.set_password(form.cleaned_data["new_password1"])
            user.save()
            del request.session[SESSION_EMAIL]
            prevenir_changement(user, "mot de passe")

            noter(user, "Votre mot de passe a été réinitialisé avec le code reçu par e-mail.", reverse("users:parametres"))

            enregistrer_evenement(
                JournalSecurite.Action.MOT_DE_PASSE_MODIFIE,
                request=request,
                utilisateur=user,
                auteur=user,
                details="Via réinitialisation par code",
            )
            messages.success(request, "Mot de passe modifié. Vous pouvez maintenant vous connecter.")
            return redirect("users:login")
    return render(request, "users/code_reinitialisation.html", {
        "form": form, "email": email, "minutes": settings.CODE_REINIT_MINUTES, "longueur": CODE_LONGUEUR,
    })
