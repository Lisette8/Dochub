import base64
import json
import time
import uuid
from datetime import timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from urllib import error, parse, request

import jwt
from django.conf import settings
from django.utils import timezone

GOOGLE_MEET = "GOOGLE_MEET"
TEAMS = "TEAMS"
ZOOM = "ZOOM"
AUTRE = "AUTRE"

PLATEFORMES = {
    GOOGLE_MEET: {"nom": "Google Meet", "domaines": ("meet.google.com",)},
    TEAMS: {"nom": "Microsoft Teams", "domaines": ("teams.microsoft.com", "teams.live.com")},
    ZOOM: {"nom": "Zoom", "domaines": ("zoom.us", "zoom.com")},
}

DUREE_PAR_DEFAUT = timedelta(hours=1)
DELAI_RESEAU = 15


class ErreurVisio(Exception):
    pass


def nom_plateforme(code):
    return PLATEFORMES.get(code, {}).get("nom", "")


def _hote(url):
    try:
        return (parse.urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def detecter_plateforme(url):
    hote = _hote(url)
    if not hote:
        return ""
    for code, infos in PLATEFORMES.items():
        for domaine in infos["domaines"]:
            if hote == domaine or hote.endswith("." + domaine):
                return code
    return ""


def lien_correspond(code, url):
    if code not in PLATEFORMES:
        return True
    return detecter_plateforme(url) == code


def _reglage(nom):
    return (getattr(settings, nom, "") or "").strip()


def est_configuree(code):
    if code == ZOOM:
        return all(_reglage(n) for n in ("ZOOM_ACCOUNT_ID", "ZOOM_CLIENT_ID", "ZOOM_CLIENT_SECRET"))
    if code == TEAMS:
        return all(_reglage(n) for n in (
            "TEAMS_TENANT_ID", "TEAMS_CLIENT_ID", "TEAMS_CLIENT_SECRET", "TEAMS_ORGANISATEUR"))
    if code == GOOGLE_MEET:
        return bool(_reglage("GOOGLE_MEET_COMPTE_SERVICE") and _reglage("GOOGLE_MEET_ORGANISATEUR"))
    return False


def plateformes_configurees():
    return [code for code in PLATEFORMES if est_configuree(code)]


def _bornes(debut, fin):
    debut = debut or (timezone.now() + timedelta(hours=1)).replace(second=0, microsecond=0)
    if fin is None or fin <= debut:
        fin = debut + DUREE_PAR_DEFAUT
    return debut, fin


def _utc(valeur):
    return valeur.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def lien_creation_manuelle(code, titre="", debut=None, fin=None):
    if code == GOOGLE_MEET:
        return "https://meet.google.com/new"
    if code == ZOOM:
        return "https://zoom.us/meeting/schedule"
    if code == TEAMS:
        params = {}
        if titre:
            params["subject"] = titre
        if debut:
            debut, fin = _bornes(debut, fin)
            params["startTime"] = _utc(debut)
            params["endTime"] = _utc(fin)
        requete = parse.urlencode(params, quote_via=parse.quote)
        return "https://teams.microsoft.com/l/meeting/new" + (f"?{requete}" if requete else "")
    return ""


def _appel(url, donnees=None, json_corps=None, entetes=None, methode="POST"):
    corps = None
    entetes = dict(entetes or {})
    if json_corps is not None:
        corps = json.dumps(json_corps).encode("utf-8")
        entetes["Content-Type"] = "application/json"
    elif donnees is not None:
        corps = parse.urlencode(donnees).encode("utf-8")
        entetes["Content-Type"] = "application/x-www-form-urlencoded"
    req = request.Request(url, data=corps, headers=entetes, method=methode)
    try:
        with request.urlopen(req, timeout=DELAI_RESEAU) as reponse:
            contenu = reponse.read().decode("utf-8") or "{}"
    except error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8")[:300]
        except Exception:
            pass
        raise ErreurVisio(f"Le service a refusé la demande (HTTP {exc.code}). {detail}".strip()) from exc
    except (error.URLError, TimeoutError, OSError) as exc:
        raise ErreurVisio("Le service de visioconférence est injoignable.") from exc
    try:
        return json.loads(contenu)
    except ValueError as exc:
        raise ErreurVisio("Réponse illisible du service de visioconférence.") from exc


def _creer_zoom(titre, debut, fin):
    identifiants = f"{_reglage('ZOOM_CLIENT_ID')}:{_reglage('ZOOM_CLIENT_SECRET')}"
    jeton = _appel(
        "https://zoom.us/oauth/token?" + parse.urlencode({
            "grant_type": "account_credentials", "account_id": _reglage("ZOOM_ACCOUNT_ID"),
        }),
        donnees={},
        entetes={"Authorization": "Basic " + base64.b64encode(identifiants.encode()).decode()},
    ).get("access_token")
    if not jeton:
        raise ErreurVisio("Zoom n'a pas renvoyé de jeton d'accès.")
    hote = parse.quote(_reglage("ZOOM_UTILISATEUR") or "me", safe="@.")
    duree = max(1, int((fin - debut).total_seconds() // 60))
    reunion = _appel(
        f"https://api.zoom.us/v2/users/{hote}/meetings",
        json_corps={
            "topic": titre[:200], "type": 2, "start_time": _utc(debut), "duration": duree,
            "timezone": settings.TIME_ZONE, "settings": {"join_before_host": True, "waiting_room": False},
        },
        entetes={"Authorization": f"Bearer {jeton}"},
    )
    lien = reunion.get("join_url")
    if not lien:
        raise ErreurVisio("Zoom n'a pas renvoyé de lien de réunion.")
    return lien


def _creer_teams(titre, debut, fin):
    jeton = _appel(
        f"https://login.microsoftonline.com/{parse.quote(_reglage('TEAMS_TENANT_ID'))}/oauth2/v2.0/token",
        donnees={
            "client_id": _reglage("TEAMS_CLIENT_ID"), "client_secret": _reglage("TEAMS_CLIENT_SECRET"),
            "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials",
        },
    ).get("access_token")
    if not jeton:
        raise ErreurVisio("Microsoft n'a pas renvoyé de jeton d'accès.")
    organisateur = parse.quote(_reglage("TEAMS_ORGANISATEUR"), safe="@.")
    reunion = _appel(
        f"https://graph.microsoft.com/v1.0/users/{organisateur}/onlineMeetings",
        json_corps={"subject": titre[:250], "startDateTime": _utc(debut), "endDateTime": _utc(fin)},
        entetes={"Authorization": f"Bearer {jeton}"},
    )
    lien = reunion.get("joinWebUrl") or reunion.get("joinUrl")
    if not lien:
        raise ErreurVisio("Teams n'a pas renvoyé de lien de réunion.")
    return lien


def _compte_service_google():
    chemin = Path(_reglage("GOOGLE_MEET_COMPTE_SERVICE"))
    if not chemin.is_absolute():
        chemin = Path(settings.BASE_DIR) / chemin
    try:
        infos = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ErreurVisio("Le fichier du compte de service Google est introuvable ou illisible.") from exc
    if not infos.get("client_email") or not infos.get("private_key"):
        raise ErreurVisio("Le fichier du compte de service Google est incomplet.")
    return infos


def _creer_google_meet(titre, debut, fin):
    infos = _compte_service_google()
    maintenant = int(time.time())
    assertion = jwt.encode(
        {
            "iss": infos["client_email"], "sub": _reglage("GOOGLE_MEET_ORGANISATEUR"),
            "scope": "https://www.googleapis.com/auth/calendar.events",
            "aud": infos.get("token_uri") or "https://oauth2.googleapis.com/token",
            "iat": maintenant, "exp": maintenant + 3600,
        },
        infos["private_key"], algorithm="RS256",
    )
    jeton = _appel(
        infos.get("token_uri") or "https://oauth2.googleapis.com/token",
        donnees={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
    ).get("access_token")
    if not jeton:
        raise ErreurVisio("Google n'a pas renvoyé de jeton d'accès.")
    agenda = parse.quote(_reglage("GOOGLE_MEET_AGENDA") or "primary", safe="@.")
    evenement = _appel(
        f"https://www.googleapis.com/calendar/v3/calendars/{agenda}/events?conferenceDataVersion=1",
        json_corps={
            "summary": titre[:250],
            "start": {"dateTime": _utc(debut), "timeZone": "UTC"},
            "end": {"dateTime": _utc(fin), "timeZone": "UTC"},
            "conferenceData": {"createRequest": {
                "requestId": uuid.uuid4().hex, "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }},
        },
        entetes={"Authorization": f"Bearer {jeton}"},
    )
    lien = evenement.get("hangoutLink")
    if not lien:
        for acces in (evenement.get("conferenceData") or {}).get("entryPoints") or []:
            if acces.get("entryPointType") == "video" and acces.get("uri"):
                lien = acces["uri"]
                break
    if not lien:
        raise ErreurVisio("Google n'a pas renvoyé de lien Meet.")
    return lien


CREATEURS = {ZOOM: _creer_zoom, TEAMS: _creer_teams, GOOGLE_MEET: _creer_google_meet}


def creer_reunion(code, titre, debut=None, fin=None):
    if code not in PLATEFORMES:
        raise ErreurVisio("Plateforme de visioconférence inconnue.")
    if not est_configuree(code):
        raise ErreurVisio(f"{nom_plateforme(code)} n'est pas configuré sur ce serveur.")
    debut, fin = _bornes(debut, fin)
    titre = (titre or "").strip() or "Événement Insight Hub"
    lien = CREATEURS[code](titre, debut, fin)
    if not lien_correspond(code, lien):
        raise ErreurVisio(f"Le lien renvoyé ne correspond pas à {nom_plateforme(code)}.")
    return lien
