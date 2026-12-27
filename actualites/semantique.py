import hashlib
import logging
import re
import threading
import time
import unicodedata

from django.conf import settings

from .models import Actualite, ActualiteEmbedding

logger = logging.getLogger(__name__)

POIDS_SEMANTIQUE = 0.7
POIDS_MOTS = 0.3
DELAI_NOUVEL_ESSAI = 300
MOTS_VIDES = frozenset(
    "les des une pour par avec sans sur sous dans entre vers chez aux que qui quoi dont "
    "est sont etre avoir fait faire comment quel quelle cette ces cet".split()
)

_verrou = threading.Lock()
_modele = None
_echec_le = None


def _normaliser(texte):
    decompose = unicodedata.normalize("NFKD", texte or "")
    return "".join(c for c in decompose if not unicodedata.combining(c)).casefold()


def nom_modele():
    return settings.EVENEMENTS_IA_MODELE


def actif():
    if not getattr(settings, "EVENEMENTS_IA_ACTIVE", False):
        return False
    return _echec_le is None or time.monotonic() - _echec_le > DELAI_NOUVEL_ESSAI


def _charger():
    global _modele, _echec_le
    if _modele is not None:
        return _modele
    with _verrou:
        if _modele is None and actif():
            try:
                from fastembed import TextEmbedding

                _modele = TextEmbedding(model_name=nom_modele(), cache_dir=settings.EVENEMENTS_IA_CACHE)
                _echec_le = None
            except Exception:
                logger.exception("Recherche par le sens indisponible : modele non charge.")
                _echec_le = time.monotonic()
    return _modele


def encoder(textes):
    import numpy as np

    modele = _charger()
    if modele is None:
        return None
    vecteurs = np.asarray(list(modele.embed(list(textes))), dtype=np.float32)
    normes = np.linalg.norm(vecteurs, axis=1, keepdims=True)
    normes[normes == 0] = 1
    return vecteurs / normes


def texte_actualite(actualite):
    morceaux = [actualite.titre, actualite.get_categorie_display(), actualite.mots_cles, actualite.description]
    return " . ".join(m.strip() for m in morceaux if m and m.strip())


def empreinte(actualite):
    return hashlib.sha256(f"{nom_modele()}\n{texte_actualite(actualite)}".encode()).hexdigest()


def retirer(actualite_id):
    ActualiteEmbedding.objects.filter(actualite_id=actualite_id).delete()


def indexer_une(actualite):
    """Indexe une actualité publiée ; retire le vecteur d'un brouillon. True si elle est indexée."""
    if actualite.statut != Actualite.Statut.PUBLIE:
        retirer(actualite.pk)
        return False
    if not actif():
        return False
    cle = empreinte(actualite)
    stocke = ActualiteEmbedding.objects.filter(actualite=actualite).first()
    if stocke and stocke.empreinte == cle and stocke.modele == nom_modele():
        return True
    vecteurs = encoder([texte_actualite(actualite)])
    if vecteurs is None:
        return False
    ActualiteEmbedding.objects.update_or_create(
        actualite=actualite,
        defaults={"vecteur": vecteurs[0].tobytes(), "modele": nom_modele(), "empreinte": cle},
    )
    return True


def _mots(texte):
    return re.findall(r"\w+", _normaliser(texte))


def termes_requete(requete):
    return [t for t in _mots(requete) if len(t) > 2 and t not in MOTS_VIDES]


def score_mots(requete, actualite):
    termes = termes_requete(requete)
    if not termes:
        return 0.0
    mots = _mots(texte_actualite(actualite))
    return sum(any(m.startswith(t) for m in mots) for t in termes) / len(termes)


def scores(requete, actualites):
    """Dictionnaire {id: score} des actualités pertinentes, ou None si la recherche par le sens est indisponible."""
    import numpy as np

    if not actif() or not requete:
        return None
    try:
        actualites = list(actualites)
        stockes = {
            e.actualite_id: e
            for e in ActualiteEmbedding.objects.filter(actualite_id__in=[a.pk for a in actualites])
        }
        for a in actualites:
            st = stockes.get(a.pk)
            if not st or st.empreinte != empreinte(a) or st.modele != nom_modele():
                if not indexer_une(a):
                    return None
                stockes[a.pk] = ActualiteEmbedding.objects.get(actualite=a)
        vecteur_requete = encoder([requete])
        if vecteur_requete is None:
            return None
        vecteur_requete = vecteur_requete[0]
    except Exception:
        logger.exception("Recherche par le sens indisponible : retour a la recherche par mot-cle.")
        return None
    seuil = getattr(settings, "ACTUALITES_IA_SEUIL", settings.EVENEMENTS_IA_SEUIL)
    resultat = {}
    for a in actualites:
        vecteur = np.frombuffer(bytes(stockes[a.pk].vecteur), dtype=np.float32)
        mots = score_mots(requete, a)
        score = POIDS_SEMANTIQUE * float(vecteur @ vecteur_requete) + POIDS_MOTS * mots
        if score >= seuil or mots == 1:
            resultat[a.pk] = score
    return resultat