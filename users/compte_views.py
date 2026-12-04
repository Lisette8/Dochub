"""Sprint 2 : paramètres du compte (tous les utilisateurs) et « Mot de passe oublié »."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from .compte_forms import CODE_LONGUEUR, DemandeCodeForm, EmailForm, MotDePasseForm, NouveauMotDePasseForm, ProfilForm
from .reinitialisation import compte_pour, envoyer_code, prevenir_changement, verifier_code

SESSION_EMAIL = "reinit_email"  # adresse saisie à l'étape 1, reprise à l'étape 2


# ---------------------------------------------------------------- Paramètres du compte

@sensitive_post_parameters()
@login_required
def parametres(request):
    """Une page, trois formulaires : profil (nom + photo), adresse e-mail, mot de passe.
    Le champ caché « section » indique lequel a été envoyé."""
    user = request.user
    section = request.POST.get("section") if request.method == "POST" else None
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
        messages.success(request, f"Votre adresse e-mail est maintenant {user.email}.")
        return redirect("users:parametres")
    if section == "mot_de_passe" and mot_de_passe.is_valid():
        mot_de_passe.save()
        update_session_auth_hash(request, user)  # l'utilisateur reste connecté
        prevenir_changement(user, "mot de passe")
        messages.success(request, "Votre mot de passe a été modifié.")
        return redirect("users:parametres")
    if section:
        user.refresh_from_db()  # un formulaire refusé ne doit pas changer ce qui est affiché

    return render(request, "users/parametres.html", {
        "profil": profil, "email_form": email, "mot_de_passe": mot_de_passe, "section": section,
    })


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
            messages.success(request, "Mot de passe modifié. Vous pouvez maintenant vous connecter.")
            return redirect("users:login")
    return render(request, "users/code_reinitialisation.html", {
        "form": form, "email": email, "minutes": settings.CODE_REINIT_MINUTES, "longueur": CODE_LONGUEUR,
    })
