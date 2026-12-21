import hashlib
import json
import logging
import urllib.parse
import urllib.request
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache

from .models import Evenement

logger = logging.getLogger(__name__)

URL_NOMINATIM = "https://nominatim.openstreetmap.org/search"
AGENT = "DocHub-Evenements/1.0"
DUREE_CACHE = 60 * 60 * 24 * 30
DELAI = 5


def _cle_cache(adresse):
    texte = f"{settings.EVENEMENTS_GEOCODAGE_PAYS}|{' '.join(adresse.casefold().split())}"
    return "evenements:geocodage:" + hashlib.sha256(texte.encode()).hexdigest()


def _interroger(adresse):
    parametres = {"q": adresse, "format": "jsonv2", "limit": 1, "accept-language": "fr"}
    if settings.EVENEMENTS_GEOCODAGE_PAYS:
        parametres["countrycodes"] = settings.EVENEMENTS_GEOCODAGE_PAYS
    requete = urllib.request.Request(
        f"{URL_NOMINATIM}?{urllib.parse.urlencode(parametres)}", headers={"User-Agent": AGENT}
    )
    with urllib.request.urlopen(requete, timeout=DELAI) as reponse:
        return json.load(reponse)


def geocoder(adresse):
    adresse = (adresse or "").strip()
    if not settings.EVENEMENTS_GEOCODAGE_ACTIF or not adresse:
        return None
    cle = _cle_cache(adresse)
    en_cache = cache.get(cle)
    if en_cache is not None:
        return tuple(en_cache) or None
    try:
        resultats = _interroger(adresse)
    except Exception:
        logger.warning("Géocodage impossible pour « %s ».", adresse, exc_info=True)
        return None
    position = []
    if resultats:
        position = [round(float(resultats[0]["lat"]), 6), round(float(resultats[0]["lon"]), 6)]
    cache.set(cle, position, DUREE_CACHE)
    return tuple(position) or None


def completer_position(evenement):
    if not evenement.a_du_presentiel or not evenement.lieu or evenement.latitude is not None:
        return False
    position = geocoder(evenement.lieu)
    if not position:
        return False
    evenement.latitude, evenement.longitude = (Decimal(str(v)) for v in position)
    Evenement.objects.filter(pk=evenement.pk).update(latitude=evenement.latitude, longitude=evenement.longitude)
    return True
