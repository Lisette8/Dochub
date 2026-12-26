import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)
ESSAIS = 3
ATTENTE_MAX = 90
TAILLE_REPONSE_MAX = 4 * 1024 * 1024


class IAIndisponible(Exception):
    pass


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def configuree():
    return bool(settings.DEFIS_IA_ACTIVE and settings.DEFIS_IA_URL and settings.DEFIS_IA_MODELE and (
        settings.DEFIS_IA_CLE or "googleapis.com" not in settings.DEFIS_IA_URL
    ))


def _envoyer(corps):
    entetes = {"Content-Type": "application/json", "User-Agent": "InsightHub/1.0"}
    if settings.DEFIS_IA_CLE:
        entetes["Authorization"] = f"Bearer {settings.DEFIS_IA_CLE}"
    requete = urllib.request.Request(
        settings.DEFIS_IA_URL.rstrip("/") + "/chat/completions", data=json.dumps(corps).encode(), headers=entetes,
    )
    with urllib.request.build_opener(_SansRedirection).open(requete, timeout=settings.DEFIS_IA_DELAI) as reponse:
        return json.loads(reponse.read(TAILLE_REPONSE_MAX))


def _delai_demande(erreur):
    try:
        return max(0, float(erreur.headers.get("Retry-After") or 0))
    except ValueError:
        return 0


def lire_json(texte):
    texte = re.sub(r"<think>.*?</think>", "", texte or "", flags=re.S)
    debut = texte.find("{")
    if debut < 0:
        raise ValueError("réponse sans JSON")
    donnees, _ = json.JSONDecoder(strict=False).raw_decode(texte[debut:])
    if not isinstance(donnees, dict):
        raise ValueError("réponse inattendue")
    return donnees


def demander(systeme, message, schema, nom):
    if not configuree():
        raise IAIndisponible("Le service d'IA n'est pas configuré.")
    corps = {
        "model": settings.DEFIS_IA_MODELE,
        "messages": [{"role": "system", "content": systeme}, {"role": "user", "content": message}],
        "response_format": {"type": "json_schema", "json_schema": {"name": nom, "strict": True, "schema": schema}},
    }
    if settings.DEFIS_IA_JETONS:
        corps["max_completion_tokens"] = settings.DEFIS_IA_JETONS
    if settings.DEFIS_IA_REFLEXION:
        corps["reasoning_effort"] = settings.DEFIS_IA_REFLEXION
    raison = "Le service d'IA ne répond pas."
    for essai in range(ESSAIS):
        attente = 2 ** (essai + 1)
        try:
            choix = _envoyer(corps)["choices"][0]
            if choix.get("finish_reason") == "length":
                raise ValueError("réponse coupée")
            return lire_json(choix["message"]["content"])
        except urllib.error.HTTPError as exc:
            detail = exc.read(500).decode("utf-8", "replace")
            logger.warning("Service d'IA : erreur %s. %s", exc.code, detail)
            if exc.code == 400 and "response_format" in corps:
                corps.pop("response_format")
                attente = 0
                raison = "Le service d'IA a refusé la demande."
            elif exc.code in (400, 422):
                raise IAIndisponible("Le service d'IA a refusé la demande.") from exc
            elif exc.code in (401, 403):
                raise IAIndisponible("La clé du service d'IA est refusée.") from exc
            elif exc.code == 404:
                raise IAIndisponible("Le modèle d'IA configuré est introuvable.") from exc
            elif exc.code == 429:
                raison = "Le quota du service d'IA est atteint. Réessayez plus tard."
                attente = max(8 * (essai + 1), _delai_demande(exc) + 1)
                if attente > ATTENTE_MAX:
                    raise IAIndisponible(raison) from exc
            elif exc.code == 413:
                raise IAIndisponible("La demande dépasse la limite du service d'IA. Réduisez DEFIS_IA_CARACTERES.") from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning("Service d'IA : réponse illisible (%s).", exc)
            raison = "La réponse du service d'IA est illisible."
            attente = 0
        except (OSError, http.client.HTTPException) as exc:
            logger.warning("Service d'IA injoignable : %s", exc)
            raison = "Le service d'IA ne répond pas."
        if essai < ESSAIS - 1 and attente and settings.DEFIS_ASYNCHRONE:
            time.sleep(attente)
    raise IAIndisponible(raison)
