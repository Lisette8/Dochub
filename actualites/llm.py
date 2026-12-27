import logging
import os

import httpx

logger = logging.getLogger(__name__)

URL_PAR_DEFAUT = "https://api.groq.com/openai/v1"
MODELE_PAR_DEFAUT = "qwen/qwen3.8-27b"


class LLMIndisponible(Exception):
    """Clé absente, réseau coupé, quota dépassé ou réponse inexploitable."""


def configure():
    return bool(os.getenv("LLM_API_KEY", "").strip())


def _options(modele, base_url):
    options = {}
    m = modele.casefold()
    if "groq.com" in base_url.casefold() and m.startswith("qwen/"):
        options["reasoning_effort"] = "none"
    if m.startswith("openai/gpt-oss"):
        options["reasoning_effort"] = "low"
        options["include_reasoning"] = False
    return options


def demander(systeme, utilisateur, max_tokens=300):
    cle = os.getenv("LLM_API_KEY", "").strip()
    if not cle:
        raise LLMIndisponible("cle absente")
    base_url = os.getenv("LLM_BASE_URL", URL_PAR_DEFAUT).strip().rstrip("/")
    modele = os.getenv("LLM_MODEL", MODELE_PAR_DEFAUT).strip()
    try:
        delai = float(os.getenv("LLM_TIMEOUT", "30"))
    except ValueError:
        delai = 30.0
    corps = {
        "model": modele,
        "messages": [
            {"role": "system", "content": systeme},
            {"role": "user", "content": utilisateur},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens,
        **_options(modele, base_url),
    }
    try:
        reponse = httpx.post(
            f"{base_url}/chat/completions",
            json=corps,
            headers={"Authorization": f"Bearer {cle}", "User-Agent": "InsightHub"},
            timeout=delai,
        )
        if reponse.status_code >= 400:
            logger.warning("LLM actualites : http %s", reponse.status_code)
            raise LLMIndisponible(f"http {reponse.status_code}")
        contenu = reponse.json()["choices"][0]["message"]["content"]
    except LLMIndisponible:
        raise
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("LLM actualites : %s", type(exc).__name__)
        raise LLMIndisponible(type(exc).__name__) from None
    if not isinstance(contenu, str) or not contenu.strip():
        raise LLMIndisponible("reponse vide")
    return contenu.strip()