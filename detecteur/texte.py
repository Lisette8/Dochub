import difflib
import logging
import re
import unicodedata

from evenements import semantique
from profils.referentiel import DOMAINES

logger = logging.getLogger(__name__)

MOTS_VIDES = semantique.MOTS_VIDES | frozenset(
    "the and for with you your are this that from les des une avec pour dans sur par aux qui que quoi mais donc car "
    "nous vous ils elles elle lui leur votre notre tres plus moins bien aussi tout tous toute toutes fait faire "
    "etre avoir suis veux veut voudrais souhaite souhaiterais aimerais pourrais peux peut vais jai ete "
    "evenement evenements session journee projet projets equipe travail niveau objectif objectifs annee annees "
    "participer participation inscription nouvelle nouveau nouveaux nouvelles autre autres cette celui celle "
    "atelier conference formation hackathon reunion ligne commande base bases".split()
)

AMBIGUS = frozenset({"securite", "design", "audit", "web", "mobile", "cloud", "soc", "ui", "ux", "ia", "rh",
                     "tableau", "banque", "innovation", "pitch", "reseaux", "statistiques", "planification"})

SEMANTIQUE_BAS = 0.28
SEMANTIQUE_HAUT = 0.55
MOTS_MIN_SEMANTIQUE = 3
AMORTI_COURT = 0.6


def normaliser(texte):
    decompose = unicodedata.normalize("NFKD", str(texte or ""))
    return "".join(c for c in decompose if not unicodedata.combining(c)).casefold()


def mots(texte):
    return [m for m in re.findall(r"[a-z0-9+#]+", normaliser(texte)) if len(m) > 2 and m not in MOTS_VIDES]


def termes(texte):
    resultat = set()
    for morceau in re.split(r"[·,;:.!?()\[\]{}|/\n«»\"]+", texte or ""):
        liste = mots(morceau)
        resultat.update(liste)
        resultat.update(a + b for a, b in zip(liste, liste[1:]) if len(a) + len(b) >= 8)
    return resultat


def proches(a, b):
    if a == b:
        return True
    if min(len(a), len(b)) < 5:
        return False
    if a.startswith(b) or b.startswith(a):
        return True
    if abs(len(a) - len(b)) > 3:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.82


def correspondances(source, cible):
    trouves = set()
    for terme in source:
        trouves.update(autre for autre in cible if proches(terme, autre))
    return sorted(trouves)


def domaines_cites(texte):
    normalise = " " + " ".join(re.findall(r"[a-z0-9+#./]+", normaliser(texte))) + " "
    resultat = set()
    for domaine, mots_cles in DOMAINES.items():
        cles = [normaliser(domaine)] + mots_cles
        if any(f" {cle} " in normalise for cle in cles if len(cle) > 2 and cle not in AMBIGUS):
            resultat.add(domaine)
    return resultat


def score_lexical(segment, cible_termes, cible_domaines):
    source = termes(segment)
    if not source:
        return 0.0, [], []
    trouves = []
    for terme in sorted((t for t in correspondances(source, cible_termes) if len(t) >= 4), key=len):
        if not any(terme.startswith(retenu) for retenu in trouves):
            trouves.append(terme)
    communs = sorted(domaines_cites(segment) & cible_domaines)
    score = min(1.0, len(trouves) / 2)
    if communs:
        score = max(score, 0.7)
    return score, trouves[:6], communs


def modele_charge():
    return semantique._modele is not None


def similarites(segments, *references, charger=True):
    references = [r for r in references if r and r.strip()]
    if not segments or not references or not semantique.actif():
        return None
    if not charger and not modele_charge():
        return None
    try:
        vecteurs = semantique.encoder([*references, *segments])
    except Exception:
        logger.exception("Similarité sémantique indisponible : analyse lexicale utilisée.")
        return None
    if vecteurs is None:
        return None
    n = len(references)
    return [max(float(v @ vecteurs[i]) for i in range(n)) for v in vecteurs[n:]]


def normaliser_similarite(valeur, segment=None):
    score = max(0.0, min(1.0, (valeur - SEMANTIQUE_BAS) / (SEMANTIQUE_HAUT - SEMANTIQUE_BAS)))
    if segment is not None and len(mots(segment)) < MOTS_MIN_SEMANTIQUE:
        score *= AMORTI_COURT
    return score
