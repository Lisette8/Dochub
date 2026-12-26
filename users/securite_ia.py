"""Analyse avancée de sécurité, détection d'anomalies, Copilote Audit et score utilisateur."""
import json
import logging
import re
import urllib.error
import urllib.request
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Max
from django.utils import timezone

from .models import JournalSecurite

logger = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_DELAI = 12
SEUIL_BRUTEFORCE_DEFAUT = 5


def _appel_groq(messages, *, json_mode=False, temperature=0.2):
    """Appelle l'API Groq si GROQ_API_KEY est configurée, sinon lève ValueError."""
    api_key = getattr(settings, "GROQ_API_KEY", "")
    if not api_key:
        raise ValueError("GROQ_API_KEY absente")
    corps = {
        "model": getattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b"),
        "messages": messages,
        "temperature": temperature,
    }
    if json_mode:
        corps["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(
        GROQ_URL,
        data=json.dumps(corps).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "DocHub-Security/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=GROQ_DELAI) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


# ---------- 1. Détection brute-force & alertes ----------

def detecter_alertes_bruteforce(*, heures=24, seuil=SEUIL_BRUTEFORCE_DEFAUT):
    """Repère les comptes ou adresses IP ayant dépassé `seuil` échecs sur les dernières `heures`."""
    depuis = timezone.now() - timedelta(hours=heures)
    base = JournalSecurite.objects.filter(
        action=JournalSecurite.Action.CONNEXION_ECHOUEE,
        cree_le__gte=depuis,
    )
    alertes = []
    par_email = (
        base.exclude(email_cible="")
        .values("email_cible")
        .annotate(total=Count("id"), dernier=Max("cree_le"))
        .filter(total__gte=seuil)
        .order_by("-total")
    )
    for row in par_email:
        alertes.append({
            "type": "compte",
            "cible": row["email_cible"],
            "occurrences": row["total"],
            "dernier": row["dernier"],
        })
    par_ip = (
        base.exclude(adresse_ip__isnull=True)
        .values("adresse_ip")
        .annotate(total=Count("id"), dernier=Max("cree_le"))
        .filter(total__gte=seuil)
        .order_by("-total")
    )
    for row in par_ip:
        alertes.append({
            "type": "ip",
            "cible": row["adresse_ip"],
            "occurrences": row["total"],
            "dernier": row["dernier"],
        })
    return alertes


# ---------- 2. Détection d'anomalies & Analyste IA ----------

def detecter_anomalies(entrees, alertes=None):
    """Repère les comportements inhabituels dans une liste d'entrées du journal."""
    anomalies = []
    if alertes:
        for a in alertes:
            kind = "Compte ciblé" if a["type"] == "compte" else "IP suspecte"
            anomalies.append(f"{kind} ({a['cible']}) : {a['occurrences']} échecs de connexion sur 24h.")

    heures_nocturnes = [
        e for e in entrees
        if 0 <= timezone.localtime(e.cree_le).hour < 6
    ]
    if heures_nocturnes:
        anomalies.append(f"{len(heures_nocturnes)} événement(s) enregistré(s) entre 00h et 06h.")

    desactivations_2fa = [
        e for e in entrees
        if e.action == JournalSecurite.Action.DOUBLE_AUTH_DESACTIVEE
    ]
    if desactivations_2fa:
        anomalies.append(f"{len(desactivations_2fa)} désactivation(s) de double authentification détectée(s).")

    return anomalies


def analyser_securite_ia(entrees, alertes):
    """Génère un briefing de sécurité en français via Groq (ou repli analytique local)."""
    comptes_actions = Counter(e.action_label for e in entrees)
    anomalies = detecter_anomalies(entrees, alertes)
    resume_local = _briefing_local(len(entrees), comptes_actions, anomalies)

    if not getattr(settings, "GROQ_API_KEY", ""):
        return {"texte": resume_local, "anomalies": anomalies, "source": "local"}

    donnees = {
        "total_evenements": len(entrees),
        "repartition": dict(comptes_actions.most_common(10)),
        "alertes_bruteforce": [
            {"type": a["type"], "cible": a["cible"], "occurrences": a["occurrences"]}
            for a in alertes[:10]
        ],
        "anomalies": anomalies,
    }
    try:
        reponse = _appel_groq([
            {
                "role": "system",
                "content": (
                    "Tu es un analyste cybersécurité pour la plateforme DocHub. "
                    "Rédige un bref bilan en français (120 mots max) à partir des statistiques d'audit fournies, "
                    "puis donne 2 à 3 recommandations concrètes pour l'administrateur."
                ),
            },
            {"role": "user", "content": json.dumps(donnees, ensure_ascii=False)},
        ])
        return {"texte": reponse, "anomalies": anomalies, "source": "groq"}
    except (ValueError, urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
        logger.warning("Analyse IA indisponible, repli local : %s", exc)
        return {"texte": resume_local, "anomalies": anomalies, "source": "local"}


def _briefing_local(total, comptes_actions, anomalies):
    if total == 0:
        return "Aucun événement de sécurité sur les critères sélectionnés."
    top = ", ".join(f"{label} ({n})" for label, n in comptes_actions.most_common(3))
    etat = "Des signaux d'attention ont été relevés." if anomalies else "Aucune anomalie critique détectée."
    return f"Analyse de {total} événement(s) : {top}. {etat}"


# ---------- 3. Copilote Audit (langage naturel -> filtres) ----------

_MOTS_CLES_ACTIONS = [
    (JournalSecurite.Action.CONNEXION_ECHOUEE, ("echec", "échec", "echoue", "échoué", "rate", "raté", "brute", "refuse", "refusé")),
    (JournalSecurite.Action.CONNEXION_REUSSIE, ("connexion reussie", "connexions reussies", "connecte", "connecté")),
    (JournalSecurite.Action.MOT_DE_PASSE_MODIFIE, ("mot de passe", "mdp", "password", "reinitialis")),
    (JournalSecurite.Action.EMAIL_MODIFIE, ("email", "e-mail", "mail", "adresse")),
    (JournalSecurite.Action.DOUBLE_AUTH_DESACTIVEE, ("desactive", "désactiv", "2fa desactive", "perdu")),
    (JournalSecurite.Action.DOUBLE_AUTH_ACTIVEE, ("2fa", "totp", "double auth")),
    (JournalSecurite.Action.SESSIONS_DECONNECTEES, ("session", "appareil", "appareils")),
    (JournalSecurite.Action.ACTION_ADMIN, ("admin", "bloque", "bloqué", "suspend", "promu", "supprim", "cree", "créé")),
]

_STOPWORDS = {
    "qui", "quoi", "quel", "quels", "quelle", "quelles", "les", "des", "une", "sur", "pour",
    "avec", "dans", "cette", "ce", "ces", "aujourd", "hui", "hier", "semaine", "mois",
    "tous", "toutes", "montre", "affiche", "voir", "depuis", "dernier", "derniere", "derniers",
    "de", "du", "la", "le", "et", "ou", "a", "en",
}


def interpreter_requete_audit(question):
    """Traduit une question en français en filtres du journal (Groq ou parseur local)."""
    texte = (question or "").strip()
    if not texte:
        return {"action": "", "date_debut": "", "date_fin": "", "q": "", "explication": ""}

    if getattr(settings, "GROQ_API_KEY", ""):
        try:
            aujourd_hui = timezone.localdate().isoformat()
            valeurs_actions = ", ".join(JournalSecurite.Action.values)
            reponse = _appel_groq([
                {
                    "role": "system",
                    "content": (
                        f"Nous sommes le {aujourd_hui}. Convertis la question d'audit en JSON avec les clés : "
                        f"action (une valeur parmi [{valeurs_actions}] ou \"\"), "
                        "date_debut (YYYY-MM-DD ou \"\"), date_fin (YYYY-MM-DD ou \"\"), "
                        "q (mot-clé email/nom restant ou \"\"), explication (courte phrase en français)."
                    ),
                },
                {"role": "user", "content": texte},
            ], json_mode=True)
            parsed = json.loads(reponse)
            action = parsed.get("action", "")
            if action not in JournalSecurite.Action.values:
                action = ""
            return {
                "action": action,
                "date_debut": parsed.get("date_debut", "") or "",
                "date_fin": parsed.get("date_fin", "") or "",
                "q": parsed.get("q", "") or "",
                "explication": parsed.get("explication", "") or "Filtres générés par le Copilote IA.",
            }
        except (ValueError, urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
            logger.warning("Copilote IA indisponible, repli local : %s", exc)

    return _parser_local_audit(texte)


def _parser_local_audit(texte):
    lower = texte.lower()
    action = ""
    for code, mots in _MOTS_CLES_ACTIONS:
        if any(m in lower for m in mots):
            action = code
            break

    aujourd_hui = timezone.localdate()
    date_debut = ""
    date_fin = ""
    if "aujourd" in lower:
        date_debut = aujourd_hui.isoformat()
        date_fin = aujourd_hui.isoformat()
    elif "hier" in lower:
        hier = (aujourd_hui - timedelta(days=1)).isoformat()
        date_debut = hier
        date_fin = hier
    elif "semaine" in lower:
        date_debut = (aujourd_hui - timedelta(days=7)).isoformat()
        date_fin = aujourd_hui.isoformat()
    elif "mois" in lower:
        date_debut = (aujourd_hui - timedelta(days=30)).isoformat()
        date_fin = aujourd_hui.isoformat()

    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", texte)
    q = emails[0] if emails else ""
    if not q and not action and not date_debut:
        mots_utiles = [m for m in re.findall(r"[A-Za-zÀ-ÿ0-9@._-]+", lower) if m not in _STOPWORDS and len(m) > 2]
        q = " ".join(mots_utiles[:3])

    parties = []
    if action:
        parties.append(f"action « {JournalSecurite.Action(action).label} »")
    if date_debut:
        parties.append(f"période du {date_debut} au {date_fin}")
    if q:
        parties.append(f"recherche « {q} »")
    explication = "Filtres appliqués : " + ", ".join(parties) if parties else "Aucun filtre spécifique détecté."
    return {
        "action": action,
        "date_debut": date_debut,
        "date_fin": date_fin,
        "q": q,
        "explication": explication,
    }


# ---------- 4. Score de santé sécurité utilisateur ----------

def score_securite_utilisateur(user):
    """Calcule un score de sécurité (0–100 %) et des conseils pour l'utilisateur."""
    score = 0
    conseils = []

    if user.totp_actif:
        score += 40
        codes_restants = user.codes_secours.filter(utilise=False).count()
        if codes_restants > 0:
            score += 20
        else:
            conseils.append("Régénérez vos codes de secours en cas de perte du téléphone (+20 pts).")
    else:
        conseils.append("Activez la double authentification pour protéger votre compte (+40 pts).")

    depuis_7j = timezone.now() - timedelta(days=7)
    echecs_recents = JournalSecurite.objects.filter(
        action=JournalSecurite.Action.CONNEXION_ECHOUEE,
        utilisateur=user,
        cree_le__gte=depuis_7j,
    ).count()
    if echecs_recents == 0:
        score += 25
    else:
        conseils.append(
            f"{echecs_recents} tentative(s) de connexion échouée(s) sur votre compte ces 7 derniers jours : "
            "vérifiez votre mot de passe."
        )

    if user.photo and user.first_name and user.last_name:
        score += 15
    else:
        conseils.append("Complétez votre profil avec une photo pour faciliter l'identification (+15 pts).")

    if score >= 80:
        niveau, label = "ok", "Élevé"
    elif score >= 50:
        niveau, label = "warn", "Moyen"
    else:
        niveau, label = "danger", "À renforcer"

    return {
        "score": score,
        "niveau": niveau,
        "label": label,
        "echecs_recents": echecs_recents,
        "conseils": conseils,
    }
