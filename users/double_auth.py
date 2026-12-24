"""Double authentification (2FA) par application : Google Authenticator, Microsoft Authenticator...

Fonctionnement (norme TOTP) :
- à l'activation, DocHub tire une clé secrète au hasard et l'affiche sous forme de QR code ;
- l'application du téléphone en déduit un code à 6 chiffres qui change toutes les 30 secondes ;
- à la connexion, ce code est demandé en plus du mot de passe.

Règles de sécurité :
- un code est accepté avec TOTP_FENETRE pas de 30 s d'écart (horloge du téléphone un peu décalée) ;
- un même code ne sert qu'une fois (on retient le dernier pas de temps utilisé) ;
- les codes de secours (téléphone perdu) sont tirés au hasard, seule leur empreinte (hash) est
  enregistrée, et chacun ne fonctionne qu'une seule fois.
"""
import secrets

import pyotp
import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone
from django.utils.safestring import mark_safe

from .models import CodeSecours

TOTP_CHIFFRES = 6           # longueur du code de l'application (norme, toutes les applications l'utilisent)
CODE_SECOURS_OCTETS = 5     # 5 octets = 10 caractères hexadécimaux, affichés « abcde-12345 »
CODE_SECOURS_MAX = CODE_SECOURS_OCTETS * 2 + 1


def nouveau_secret():
    return pyotp.random_base32()


def lien_application(user, secret):
    """Lien « otpauth:// » lu par l'application (contenu du QR code)."""
    return pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=settings.TOTP_EMETTEUR)


def qr_code_svg(texte):
    """QR code en SVG (texte), à insérer directement dans la page : pas besoin de Pillow."""
    image = qrcode.make(texte, image_factory=qrcode.image.svg.SvgPathImage)
    return mark_safe(image.to_string(encoding="unicode"))  # SVG produit par qrcode, pas par l'utilisateur


def pas_du_code(secret, code, dernier_pas=None):
    """Pas de temps du code s'il est bon (et pas déjà utilisé), sinon None."""
    totp = pyotp.TOTP(secret)
    maintenant = totp.timecode(timezone.now())
    for pas in range(maintenant - settings.TOTP_FENETRE, maintenant + settings.TOTP_FENETRE + 1):
        if (dernier_pas is None or pas > dernier_pas) and secrets.compare_digest(totp.generate_otp(pas), code):
            return pas
    return None


def _normaliser_secours(code):
    return code.replace("-", "").replace(" ", "").lower()


def nouveaux_codes_secours(user):
    """Remplace les codes de secours du compte. Renvoie les codes en clair (à afficher une seule fois)."""
    codes = [secrets.token_hex(CODE_SECOURS_OCTETS) for _ in range(settings.TOTP_CODES_SECOURS)]
    with transaction.atomic():
        user.codes_secours.all().delete()
        CodeSecours.objects.bulk_create([CodeSecours(user=user, code_hash=make_password(c)) for c in codes])
    moitie = CODE_SECOURS_OCTETS
    return [f"{c[:moitie]}-{c[moitie:]}" for c in codes]


def verifier_code(user, code):
    """Code de l'application ou code de secours. Renvoie True s'il est bon (et le « consomme »)."""
    code = (code or "").strip()
    if code.isdigit() and len(code) == TOTP_CHIFFRES:
        pas = pas_du_code(user.totp_secret, code, user.totp_dernier_pas)
        if pas is None:
            return False
        user.totp_dernier_pas = pas
        user.save(update_fields=["totp_dernier_pas"])
        return True
    code = _normaliser_secours(code)
    for secours in user.codes_secours.filter(utilise=False):
        if check_password(code, secours.code_hash):
            secours.utilise = True
            secours.save(update_fields=["utilise"])
            return True
    return False


def activer(user, secret, pas):
    """Active la 2FA avec la clé confirmée par le premier code. Renvoie les codes de secours en clair."""
    with transaction.atomic():
        user.totp_secret, user.totp_actif, user.totp_dernier_pas = secret, True, pas
        user.save(update_fields=["totp_secret", "totp_actif", "totp_dernier_pas"])
        return nouveaux_codes_secours(user)


def desactiver(user):
    with transaction.atomic():
        user.totp_secret, user.totp_actif, user.totp_dernier_pas = "", False, None
        user.save(update_fields=["totp_secret", "totp_actif", "totp_dernier_pas"])
        user.codes_secours.all().delete()
