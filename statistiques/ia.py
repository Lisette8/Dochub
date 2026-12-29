"""IA du module Statistiques (US-98, US-99) : elle commente et classe, elle ne calcule rien.

Même service et même clé (GROQ_API_KEY) que le module Support, avec une réflexion courte. Seuls des nombres agrégés
sont envoyés : ni nom, ni e-mail, ni titre de document, d'actualité, d'événement ou de ticket.
"""
import json
import logging
import re
import urllib.error
import urllib.request
from datetime import date

from django.conf import settings

from support.ia import URL, IAIndisponible, active

from .services import MOIS_LONG, SEUIL_REMPLISSAGE, fiche_action, tickets_a_traiter

__all__ = ["IAIndisponible", "active", "MOTS_MAX", "nombre_de_mots", "nombres_inconnus", "prioriser", "rediger_resume"]

PRIORITES = {"ELEVEE": "Élevée", "MOYENNE": "Moyenne", "FAIBLE": "Faible"}
LONGUEUR_MAX = 1500  # la liste des actions s'ajoute ensuite ; le champ accepte 2000 caractères
DELAI = 30  # secondes

logger = logging.getLogger(__name__)

MOTS_MAX = 80  # résumé complet, liste des actions comprise

CONSIGNE_RESUME = """Tu rédiges le résumé d'un rapport pour le client d'une plateforme documentaire, qui n'est pas technicien.
Écris deux vraies phrases courtes, chacune sur sa ligne, en 45 mots au maximum :
1. L'activité de la période : sa tendance, puis les évolutions fournies, dans le même ordre.
2. Les tickets créés, leur évolution, et combien restent à traiter.
Exemples de style, avec d'autres chiffres à ne jamais reprendre :
"Du 3 au 9 mars 2025, l'activité est en hausse par rapport à la période précédente : connexions (+64 %), téléchargements de documents (+27 %) et utilisateurs actifs (+15 %).
Point de vigilance : 17 tickets ont été créés (+21 %) et 12 restent à traiter."
"Du 3 au 9 mars 2025, l'activité est contrastée : les connexions augmentent de 64 %, mais les lectures d'actualités baissent de 18 %.
17 tickets ont été créés (-21 %) et tous ont été traités."
Règles :
- Utilise uniquement les chiffres fournis, recopiés exactement. Ne fais aucun calcul.
- Si une évolution n'est pas fournie, donne la valeur sans parler de comparaison.
- N'invente jamais de cause ni de conséquence. Reste neutre : une hausse n'est pas forcément bonne, ni une baisse mauvaise.
- N'écris ni titre, ni liste, ni conseil : les actions prioritaires sont ajoutées après ton texte."""

CONSIGNE_PRIORITES = """Tu suggères un ordre de priorité pour les actions recommandées d'un rapport statistique.
Tu reçois des actions déjà détectées, avec leur constat et leur objectif. Règles :
- Reprends chaque action une seule fois, avec sa clé exacte, de la plus à la moins prioritaire.
- "priorite" vaut ELEVEE, MOYENNE ou FAIBLE.
- Un utilisateur qui attend une réponse passe avant un contenu peu consulté.
Réponds uniquement par un objet JSON : {"actions": [{"cle": "...", "priorite": "..."}]}"""


def demander(messages, *, json_mode=False):
    """Envoie la conversation à Groq. En cas d'échec, l'exception porte une phrase à montrer à l'administrateur."""
    if not active():
        raise IAIndisponible("L'IA n'est pas configurée.")
    corps = {"model": settings.GROQ_MODEL, "messages": messages, "temperature": 0.2}
    if settings.GROQ_MODEL.startswith("openai/gpt-oss"):
        # sans cela, le modèle peut réfléchir jusqu'à dépasser le délai ou rendre un texte vide
        corps |= {"reasoning_effort": "low", "include_reasoning": False}
    if json_mode:
        corps["response_format"] = {"type": "json_object"}
    requete = urllib.request.Request(URL, data=json.dumps(corps).encode(), headers={
        "Authorization": f"Bearer {settings.GROQ_API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "DocHub-Statistiques/1.0",  # sans User-Agent, Groq peut répondre 403
    })
    try:
        with urllib.request.urlopen(requete, timeout=DELAI) as reponse:
            choix = json.load(reponse)["choices"][0]
        if not choix["message"]["content"]:
            logger.warning("IA statistiques : texte vide, finish_reason=%s", choix.get("finish_reason"))
        return choix["message"]["content"]
    except urllib.error.HTTPError as exc:
        logger.warning("IA statistiques : erreur HTTP %s : %s", exc.code, exc.read(500).decode(errors="replace"))
        if exc.code == 429:
            raise IAIndisponible("La limite d'utilisation de l'IA est atteinte.") from exc
        raise IAIndisponible(f"Le service d'IA a refusé la demande (erreur {exc.code}).") from exc
    except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("IA statistiques : %s : %s", type(exc).__name__, exc)
        raise IAIndisponible("L'IA n'a pas répondu à temps ou la connexion a échoué.") from exc


def _jour(iso):
    jour = date.fromisoformat(iso)
    return f"{'1er' if jour.day == 1 else jour.day} {MOIS_LONG[jour.month - 1]} {jour.year}"


def _periode(donnees):
    """« du 22 au 28 décembre 2026 » : le mois et l'année ne sont pas répétés."""
    debut, fin = _jour(donnees["debut"]).split(), _jour(donnees["fin"]).split()
    if debut == fin:
        return "le " + " ".join(fin)
    if debut[2] == fin[2]:
        debut = debut[:1] if debut[1] == fin[1] else debut[:2]
    return f"du {' '.join(debut)} au {' '.join(fin)}"


def _faits(donnees):
    """Tout ce que l'IA reçoit : des libellés fixes du code et des nombres. Une valeur absente n'est pas envoyée."""
    indicateurs = {i["cle"]: i for i in donnees["indicateurs"]}
    crees, traites = indicateurs.pop("tickets_crees"), indicateurs.pop("tickets_traites")
    hausses, baisses = ([i for i in indicateurs.values() if (i["variation"] or 0) * sens > 0] for sens in (1, -1))
    sans = [i for i in indicateurs.values() if i["variation"] is None]
    if hausses or baisses:
        activite = {"tendance": "contrastée" if hausses and baisses else "en hausse" if hausses else "en baisse"}
        # les trois plus fortes ; un sens représenté par un seul indicateur est toujours cité
        fortes = sorted(hausses + baisses, key=lambda i: (len(hausses if i["variation"] > 0 else baisses) > 1, -abs(i["variation"])))[:3]
        activite["evolutions"] = [f"{_libelle(i)} ({i['variation']:+} %)" for i in sorted(fortes, key=lambda i: -i["variation"])]
    elif not any(i["valeur"] for i in indicateurs.values()):
        activite, sans = {"tendance": "aucune activité enregistrée"}, []
    else:
        activite = {} if len(sans) == len(indicateurs) else {"tendance": "stable"}
    if sans:
        activite["valeurs_sans_comparaison"] = [f"{_libelle(i)} : {i['valeur']}" for i in sans]
    faits = {"periode": _periode(donnees), "activite": activite,
             "tickets": {"crees": crees["valeur"], "restent_a_traiter": crees["valeur"] - traites["valeur"]}}
    if crees["valeur"] and crees["variation"] is not None:
        faits["tickets"]["evolution_du_nombre_de_tickets_crees"] = f"{crees['variation']:+} %" if crees["variation"] else "stable"
    if donnees["debut_journal"] and donnees["debut_journal"] > donnees["debut"]:
        faits["activite_mesuree_seulement_depuis_le"] = _jour(donnees["debut_journal"])
    return faits


def _libelle(i):
    return i["libelle"][0].lower() + i["libelle"][1:]


def _actions(donnees):
    lignes = [f"• {fiche_action(a, donnees)['resume']}" for a in donnees["actions"]]
    return "\n\nActions prioritaires :\n" + "\n".join(lignes) if lignes else ""


def nombre_de_mots(texte):
    return sum(any(c.isalnum() for c in mot) for mot in texte.split())


def _nettoyer(texte):
    """Espaces et tirets spéciaux des modèles -> caractères simples, lisibles aussi dans le PDF ; dates en français."""
    texte = re.sub(r"[\u2000-\u200a\u202f]", "\u00a0", texte or "").translate(
        {0x2010: "-", 0x2011: "-", 0x2212: "-", 0x200B: None, ord("*"): None}).strip()
    # « diminue de -33 % » -> « diminue de 33 % » : le verbe porte déjà le sens
    texte = re.sub(r"\b((?:diminu|baiss|recul|chut|augment|progress|hauss)\w*\s+de\s+)[+-]\s*(?=\d)", r"\1", texte, flags=re.I)
    return re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", r"\3/\2/\1", texte)


def _nombres(texte):
    trouves = re.findall(r"\d{1,3}(?:[ \u00a0]\d{3})+(?!\d)|\d+(?:[.,]\d+)?", _nettoyer(texte))
    return {n: float(re.sub(r"[ \u00a0]", "", n).replace(",", ".")) for n in trouves}


def nombres_inconnus(texte, donnees):
    """Nombres écrits dans le texte qui n'existent pas dans les chiffres du rapport."""
    connus = set(_nombres(json.dumps([
        _faits(donnees), donnees["taux_traitement"], donnees["compteurs"], donnees["indicateurs"], [a["nombre"] for a in donnees["actions"]],
        SEUIL_REMPLISSAGE, tickets_a_traiter(donnees)], ensure_ascii=False)).values())
    # shortcut: contrôle les nombres en chiffres, pas ceux en lettres ni le sens de la phrase ; la relecture reste nécessaire
    for cle in ("debut", "fin", "debut_precedent", "fin_precedent"):
        jour = date.fromisoformat(donnees[cle])
        connus |= {jour.day, jour.month, jour.year}
    return [n for n, valeur in _nombres(texte).items() if valeur not in connus]


def _enumere(texte):
    """Vrai si l'IA a recopié le tableau (« Connexions 122 (+34 %) ») au lieu d'écrire des phrases."""
    return not texte[0].isupper() or bool(re.search(r"[^\W\d]\s*:?\s*\d+\s*\([+-]", texte))


def rediger_resume(donnees):
    messages = [
        {"role": "system", "content": CONSIGNE_RESUME},
        {"role": "user", "content": json.dumps(_faits(donnees), ensure_ascii=False)},
    ]
    retenu, actions = "", _actions(donnees)
    for _ in range(2):  # un texte inutilisable, mal rédigé ou trop long est redemandé une fois ; une panne, non
        texte = _nettoyer(demander(messages))
        if texte and len(texte) <= LONGUEUR_MAX:
            retenu = texte
            if not _enumere(texte) and nombre_de_mots(texte + actions) <= MOTS_MAX:
                break
        logger.warning("IA statistiques : résumé à refaire (%s caractères)", len(texte))
    if not retenu:
        raise IAIndisponible("L'IA a renvoyé un texte vide ou trop long.")
    # imparfait deux fois : proposé quand même, l'administrateur le corrige avant de valider
    return retenu[0].upper() + retenu[1:] + actions


def _lire_priorites(reponse, donnees):
    try:
        lignes = [{"cle": a["cle"], "priorite": PRIORITES[a["priorite"]]} for a in json.loads(reponse)["actions"]]
        complet = sorted(l["cle"] for l in lignes) == sorted(a["cle"] for a in donnees["actions"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise IAIndisponible("L'IA n'a pas donné de priorités utilisables.") from exc
    if not complet:
        raise IAIndisponible("L'IA n'a pas donné de priorités utilisables.")
    niveaux = list(PRIORITES.values())
    return sorted(lignes, key=lambda l: niveaux.index(l["priorite"]))  # une priorité faible ne passe jamais devant une élevée


def prioriser(donnees):
    """[{cle, priorite}] dans l'ordre suggéré. Une réponse incomplète ou inventée est refusée en bloc, après un second essai."""
    fiches = [fiche_action(a, donnees) for a in donnees["actions"]]
    messages = [
        {"role": "system", "content": CONSIGNE_PRIORITES},
        {"role": "user", "content": json.dumps(
            [{"cle": f["cle"], "action": f["titre"], "constat": f["constat"], "objectif": f["objectif"]} for f in fiches],
            ensure_ascii=False)},
    ]
    reponse = demander(messages, json_mode=True)  # hors du try : une panne du service n'est pas réessayée
    try:
        return _lire_priorites(reponse, donnees)
    except IAIndisponible:
        logger.warning("IA statistiques : priorités inutilisables, second essai")
        return _lire_priorites(demander(messages, json_mode=True), donnees)
