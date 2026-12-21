from datetime import timedelta, timezone as dt_timezone
from urllib.parse import urlencode

from django.utils import timezone
from django.utils.text import slugify
from icalendar import Calendar, Event

DUREE_PAR_DEFAUT = timedelta(hours=1)
FORMAT_GOOGLE = "%Y%m%dT%H%M%SZ"
LONGUEUR_MAX_GOOGLE = 1500


def _bornes(evenement):
    debut = evenement.date_evenement
    fin = evenement.date_fin if evenement.date_fin and evenement.date_fin > debut else debut + DUREE_PAR_DEFAUT
    return debut.astimezone(dt_timezone.utc), fin.astimezone(dt_timezone.utc)


def _lieu(evenement):
    if evenement.lieu and evenement.mode != evenement.Mode.EN_LIGNE:
        return evenement.lieu
    return "En ligne"


def _description(evenement, url_fiche, limite=None):
    texte = (evenement.description or "").strip()
    if limite and len(texte) > limite:
        texte = texte[:limite].rstrip() + "…"
    return f"{texte}\n\n{url_fiche}" if texte else url_fiche


def nom_fichier(evenement):
    return f"{slugify(evenement.titre)[:60] or 'evenement'}-{evenement.pk}.ics"


def fichier_ics(evenement, url_fiche, domaine="dochub"):
    debut, fin = _bornes(evenement)
    calendrier = Calendar()
    calendrier.add("prodid", "-//DocHub//Evenements//FR")
    calendrier.add("version", "2.0")
    calendrier.add("calscale", "GREGORIAN")
    calendrier.add("method", "PUBLISH")

    vevent = Event()
    vevent.add("uid", f"evenement-{evenement.pk}@{domaine}")
    vevent.add("dtstamp", timezone.now().astimezone(dt_timezone.utc))
    vevent.add("dtstart", debut)
    vevent.add("dtend", fin)
    vevent.add("summary", evenement.titre)
    vevent.add("description", _description(evenement, url_fiche))
    vevent.add("location", _lieu(evenement))
    vevent.add("url", url_fiche)
    vevent.add("status", "CANCELLED" if evenement.est_annule else "CONFIRMED")
    if evenement.updated_at:
        vevent.add("last-modified", evenement.updated_at.astimezone(dt_timezone.utc))
    calendrier.add_component(vevent)
    return calendrier.to_ical()


def lien_google(evenement, url_fiche):
    debut, fin = _bornes(evenement)
    parametres = {
        "action": "TEMPLATE",
        "text": evenement.titre,
        "dates": f"{debut.strftime(FORMAT_GOOGLE)}/{fin.strftime(FORMAT_GOOGLE)}",
        "details": _description(evenement, url_fiche, LONGUEUR_MAX_GOOGLE),
        "location": _lieu(evenement),
    }
    return "https://calendar.google.com/calendar/render?" + urlencode(parametres, safe="/")
