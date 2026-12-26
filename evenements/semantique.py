import hashlib
import re
import logging
import threading
import time
import unicodedata
from collections import Counter, namedtuple
from functools import lru_cache

from django.conf import settings
from django.db import connection, transaction

from .models import Evenement, EvenementEmbedding

logger = logging.getLogger(__name__)

POIDS_SEMANTIQUE = 0.7
POIDS_MOTS = 0.3
DELAI_NOUVEL_ESSAI = 300
TAILLE_LOT = 32
MOTS_VIDES = frozenset(
    "les des une pour par avec sans sur sous dans entre vers chez aux que qui quoi dont mon ton son mes tes ses nos vos leur leurs "
    "est sont etre avoir fait faire comment quel quelle quels quelles cette ces cet".split()
)

Espace = namedtuple("Espace", "vecteurs textes semantique")

_verrou = threading.Lock()
_preparation = threading.Lock()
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


def pret():
    return _modele is not None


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
                logger.exception("Recherche sémantique indisponible : modèle d'embeddings non chargé.")
                _echec_le = time.monotonic()
    return _modele


def encoder(textes):
    import numpy as np

    modele = _charger()
    if modele is None:
        return None
    vecteurs = np.asarray(list(modele.embed(list(textes), batch_size=TAILLE_LOT)), dtype=np.float32)
    normes = np.linalg.norm(vecteurs, axis=1, keepdims=True)
    normes[normes == 0] = 1
    return vecteurs / normes


def texte_evenement(evenement):
    morceaux = [
        evenement.titre, evenement.categorie_libelle, evenement.domaine, evenement.competences_visees,
        evenement.description, evenement.objectifs, evenement.lieu,
    ]
    return " · ".join(m.strip() for m in morceaux if m and m.strip())


def empreinte(evenement):
    return hashlib.sha256(f"{nom_modele()}\n{texte_evenement(evenement)}".encode()).hexdigest()


def vecteurs_stockes(evenements):
    import numpy as np

    existants = {
        e.evenement_id: e
        for e in EvenementEmbedding.objects.filter(evenement_id__in=[ev.pk for ev in evenements])
    }
    resultat, a_calculer = {}, []
    for evenement in evenements:
        stocke = existants.get(evenement.pk)
        cle = empreinte(evenement)
        if stocke and stocke.empreinte == cle and stocke.modele == nom_modele():
            resultat[evenement.pk] = np.frombuffer(bytes(stocke.vecteur), dtype=np.float32)
        else:
            a_calculer.append((evenement, cle))
    return resultat, a_calculer


def vecteurs_evenements(evenements):
    resultat, a_calculer = vecteurs_stockes(list(evenements))
    if a_calculer:
        calcules = encoder(texte_evenement(e) for e, _ in a_calculer)
        if calcules is None:
            return None
        for (evenement, cle), vecteur in zip(a_calculer, calcules):
            EvenementEmbedding.objects.update_or_create(
                evenement=evenement,
                defaults={"vecteur": vecteur.tobytes(), "modele": nom_modele(), "empreinte": cle},
            )
            resultat[evenement.pk] = vecteur
    return resultat


def _racines(texte):
    return [m[:6] for m in _mots(texte) if len(m) > 2 and m not in MOTS_VIDES]


def _espace_lexical(evenements, textes):
    import numpy as np

    sacs = [Counter(_racines(texte_evenement(e))) for e in evenements] + [Counter(_racines(t)) for t in textes]
    frequences = Counter(mot for sac in sacs for mot in sac)
    positions = {mot: i for i, mot in enumerate(frequences)}
    matrice = np.zeros((len(sacs), max(len(positions), 1)), dtype=np.float32)
    for ligne, sac in enumerate(sacs):
        for mot, nombre in sac.items():
            matrice[ligne, positions[mot]] = (1 + np.log(nombre)) * np.log(1 + len(sacs) / frequences[mot])
    normes = np.linalg.norm(matrice, axis=1, keepdims=True)
    normes[normes == 0] = 1
    matrice /= normes
    return Espace({e.pk: matrice[i] for i, e in enumerate(evenements)}, list(matrice[len(evenements):]), False)


def espace(evenements, textes=()):
    evenements, textes = list(evenements), list(textes)
    try:
        vecteurs, manquants = vecteurs_stockes(evenements)
        if pret() and actif():
            if manquants:
                vecteurs = vecteurs_evenements(evenements)
            encodes = [_vecteur_requete(nom_modele(), t) for t in textes]
            if vecteurs is not None:
                return Espace(vecteurs, encodes, True)
        elif not manquants and not textes:
            return Espace(vecteurs, [], True)
        else:
            preparer_en_arriere_plan([e.pk for e, _ in manquants])
    except Exception:
        logger.exception("Embeddings indisponibles : comparaison par mots.")
    return _espace_lexical(evenements, textes)


def _preparer(ids):
    try:
        if _charger() is not None and ids:
            indexer(Evenement.objects.filter(pk__in=ids))
    except Exception:
        logger.exception("Préparation des embeddings impossible.")
    finally:
        _preparation.release()
        connection.close()


def preparer_en_arriere_plan(ids):
    if actif() and _preparation.acquire(blocking=False):
        threading.Thread(target=_preparer, args=(ids,), daemon=True).start()


@lru_cache(maxsize=256)
def _vecteur_requete(modele, requete):
    vecteurs = encoder([requete])
    if vecteurs is None:
        raise RuntimeError("modèle indisponible")
    return vecteurs[0]


def _mots(texte):
    return re.findall(r"\w+", _normaliser(texte))


def termes_requete(requete):
    return [t for t in _mots(requete) if len(t) > 2 and t not in MOTS_VIDES]


def score_mots(requete, evenement):
    termes = termes_requete(requete)
    if not termes:
        return 0.0
    mots = _mots(texte_evenement(evenement))
    return sum(any(m.startswith(t) for m in mots) for t in termes) / len(termes)


def scores(requete, evenements):
    if not actif() or not requete:
        return None
    try:
        evenements = list(evenements)
        vecteurs = vecteurs_evenements(evenements)
        if vecteurs is None:
            return None
        vecteur_requete = _vecteur_requete(nom_modele(), requete)
    except Exception:
        logger.exception("Recherche sémantique indisponible : retour à la recherche classique.")
        return None
    seuil = settings.EVENEMENTS_IA_SEUIL
    resultat = {}
    for evenement in evenements:
        similarite = float(vecteurs[evenement.pk] @ vecteur_requete)
        mots = score_mots(requete, evenement)
        score = POIDS_SEMANTIQUE * similarite + POIDS_MOTS * mots
        if score >= seuil or mots == 1:
            resultat[evenement.pk] = score
    return resultat


def indexer(evenements):
    if not actif():
        return None
    vecteurs = vecteurs_evenements(evenements)
    return None if vecteurs is None else len(vecteurs)


def _indexer_un(evenement_id):
    try:
        indexer(Evenement.objects.filter(pk=evenement_id))
    except Exception:
        logger.exception("Indexation sémantique impossible pour l'événement %s.", evenement_id)
    finally:
        connection.close()


def indexer_en_arriere_plan(evenement_id):
    if not actif():
        return
    transaction.on_commit(lambda: threading.Thread(target=_indexer_un, args=(evenement_id,), daemon=True).start())
