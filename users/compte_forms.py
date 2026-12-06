"""Formulaires du Sprint 2 : paramètres du compte et « Mot de passe oublié »."""
from django import forms
from django.conf import settings
from django.contrib.auth import password_validation
from django.contrib.auth.forms import PasswordChangeForm

from .double_auth import CODE_SECOURS_MAX, TOTP_CHIFFRES
from .forms import EMAIL_ERRORS, EMAIL_MAX, EMAIL_PLACEHOLDER, NAME_ERRORS, clean_person_name
from .models import User, nom_fichier_photo

# Signatures des formats acceptés (les premiers octets du fichier, pas son extension :
# un fichier renommé en .png ne passe pas).
SIGNATURES = [
    ("jpg", lambda d: d.startswith(b"\xff\xd8\xff")),
    ("png", lambda d: d.startswith(b"\x89PNG\r\n\x1a\n")),
    ("webp", lambda d: d[:4] == b"RIFF" and d[8:12] == b"WEBP"),
]
FORMATS_PHOTO = "JPEG, PNG ou WebP"
CODE_LONGUEUR = 6


def format_image(fichier):
    """Renvoie l'extension correspondant au contenu du fichier, ou None si ce n'est pas une image acceptée."""
    debut = fichier.read(16)
    fichier.seek(0)
    return next((ext for ext, correspond in SIGNATURES if correspond(debut)), None)


# ---------------------------------------------------------------- Paramètres du compte

class ProfilForm(forms.ModelForm):
    """Prénom, nom et photo de profil."""

    photo = forms.FileField(
        label="Nouvelle photo", required=False,
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
    )

    class Meta:
        model = User
        fields = ["first_name", "last_name", "photo"]
        error_messages = {"first_name": NAME_ERRORS, "last_name": NAME_ERRORS}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ancienne_photo = self.instance.photo.name if self.instance.photo else ""
        self.fields["photo"].help_text = f"{FORMATS_PHOTO}, {settings.PHOTO_TAILLE_MAX_KO // 1024} Mo maximum."

    def clean_first_name(self):
        return clean_person_name(self.cleaned_data["first_name"])

    def clean_last_name(self):
        return clean_person_name(self.cleaned_data["last_name"])

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if not photo or photo.name == self.ancienne_photo:  # pas de nouveau fichier envoyé
            return photo
        if photo.size > settings.PHOTO_TAILLE_MAX_KO * 1024:
            raise forms.ValidationError(f"La photo dépasse {settings.PHOTO_TAILLE_MAX_KO // 1024} Mo.")
        extension = format_image(photo)
        if extension is None:
            raise forms.ValidationError(f"Format non accepté : choisissez une image {FORMATS_PHOTO}.")
        photo.name = nom_fichier_photo(extension)
        return photo

    def save(self, commit=True):
        user = super().save(commit)
        if commit and self.ancienne_photo and self.ancienne_photo != (user.photo.name or ""):
            user.photo.storage.delete(self.ancienne_photo)  # l'ancienne photo est effacée du disque
        return user


class EmailForm(forms.Form):
    """Changer d'adresse e-mail : le mot de passe actuel est demandé."""

    email = forms.EmailField(label="Nouvelle adresse e-mail", max_length=EMAIL_MAX, error_messages=EMAIL_ERRORS,
                             widget=forms.EmailInput(attrs={"placeholder": EMAIL_PLACEHOLDER,
                                                            "autocomplete": "email"}))
    mot_de_passe = forms.CharField(label="Mot de passe actuel", strip=False,
                                   error_messages={"required": "Le mot de passe est obligatoire."},
                                   widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if email == self.user.email:
            raise forms.ValidationError("C'est déjà votre adresse e-mail.")
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("Un compte existe déjà avec cette adresse email.")
        return email

    def clean_mot_de_passe(self):
        mot_de_passe = self.cleaned_data["mot_de_passe"]
        if not self.user.check_password(mot_de_passe):
            raise forms.ValidationError("Mot de passe incorrect.")
        return mot_de_passe


class MotDePasseForm(PasswordChangeForm):
    """Changer de mot de passe : ancien mot de passe + nouveau (deux fois)."""

    error_messages = {
        "password_incorrect": "Le mot de passe actuel est incorrect.",
        "password_mismatch": "Les deux mots de passe ne correspondent pas.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, label, required in [("old_password", "Mot de passe actuel", "Le mot de passe actuel est obligatoire."),
                                      ("new_password1", "Nouveau mot de passe", "Le nouveau mot de passe est obligatoire."),
                                      ("new_password2", "Confirmer le nouveau mot de passe", "Confirmez le mot de passe.")]:
            field = self.fields[name]
            field.label, field.help_text = label, ""
            field.error_messages["required"] = required
            field.widget.attrs.pop("autofocus", None)


# ---------------------------------------------------------------- Double authentification

def champ_code(label, secours=False, autofocus=False):
    """Champ du code de l'application (6 chiffres), ou d'un code de secours si `secours`."""
    attrs = {"autocomplete": "one-time-code", "class": "code-input", "autofocus": autofocus}
    if secours:
        return forms.CharField(label=label, max_length=CODE_SECOURS_MAX, strip=True,
                               error_messages={"required": "Le code est obligatoire.",
                                               "max_length": "Ce code est trop long."},
                               widget=forms.TextInput(attrs={**attrs, "maxlength": CODE_SECOURS_MAX}))
    return forms.RegexField(
        label=label, regex=rf"^\d{{{TOTP_CHIFFRES}}}$", strip=True,
        error_messages={"required": "Le code est obligatoire.",
                        "invalid": f"Le code contient {TOTP_CHIFFRES} chiffres."},
        widget=forms.TextInput(attrs={**attrs, "inputmode": "numeric", "maxlength": TOTP_CHIFFRES,
                                      "pattern": rf"\d{{{TOTP_CHIFFRES}}}"}),
    )


class ActivationDoubleAuthForm(forms.Form):
    """Premier code affiché par l'application : prouve que le QR code a bien été scanné."""

    code = champ_code("Code affiché par l'application")


class DesactivationDoubleAuthForm(forms.Form):
    """Désactiver la double authentification : mot de passe actuel + un code (application ou secours)."""

    mot_de_passe = forms.CharField(label="Mot de passe actuel", strip=False,
                                   error_messages={"required": "Le mot de passe est obligatoire."},
                                   widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    code = champ_code("Code de l'application ou code de secours", secours=True)

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_mot_de_passe(self):
        mot_de_passe = self.cleaned_data["mot_de_passe"]
        if not self.user.check_password(mot_de_passe):
            raise forms.ValidationError("Mot de passe incorrect.")
        return mot_de_passe


class VerificationDoubleAuthForm(forms.Form):
    """Connexion, 2e étape : code de l'application ou code de secours."""

    code = champ_code("Code de vérification", secours=True, autofocus=True)


# ---------------------------------------------------------------- Mot de passe oublié

class DemandeCodeForm(forms.Form):
    email = forms.EmailField(label="Adresse e-mail", max_length=EMAIL_MAX, error_messages=EMAIL_ERRORS,
                             widget=forms.EmailInput(attrs={"placeholder": EMAIL_PLACEHOLDER, "autofocus": True,
                                                            "autocomplete": "email"}))

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class NouveauMotDePasseForm(forms.Form):
    """Code reçu par e-mail + nouveau mot de passe. Le code lui-même est vérifié par la vue."""

    code = forms.RegexField(
        label="Code reçu par e-mail", regex=rf"^\d{{{CODE_LONGUEUR}}}$", strip=True,
        error_messages={"required": "Le code est obligatoire.",
                        "invalid": f"Le code contient {CODE_LONGUEUR} chiffres."},
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "autofocus": True,
                                      "maxlength": CODE_LONGUEUR, "pattern": rf"\d{{{CODE_LONGUEUR}}}",
                                      "class": "code-input"}),
    )
    new_password1 = forms.CharField(label="Nouveau mot de passe", strip=False,
                                    error_messages={"required": "Le mot de passe est obligatoire."},
                                    widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    new_password2 = forms.CharField(label="Confirmer le mot de passe", strip=False,
                                    error_messages={"required": "Confirmez le mot de passe."},
                                    widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def __init__(self, user, *args, **kwargs):
        self.user = user  # None si l'adresse ne correspond à aucun compte (on ne le dit pas)
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("new_password1"), cleaned.get("new_password2")
        if p1 and p2:
            if p1 != p2:
                self.add_error("new_password2", "Les deux mots de passe ne correspondent pas.")
            else:
                try:
                    password_validation.validate_password(p1, self.user)
                except forms.ValidationError as e:
                    self.add_error("new_password1", e)
        return cleaned
