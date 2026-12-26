from datetime import datetime, timedelta

from django import template
from django.utils import timezone

register = template.Library()

MOIS_COURTS = [
    "JANV", "FÉVR", "MARS", "AVR", "MAI", "JUIN",
    "JUIL", "AOÛT", "SEPT", "OCT", "NOV", "DÉC",
]


@register.filter(expects_localtime=True)
def mois_court(valeur):
    """Mois abrégé en majuscules pour les pastilles de date : 18 / NOV."""
    if not valeur:
        return ""
    valeur = _local(valeur)
    return MOIS_COURTS[valeur.month - 1]


@register.filter
def couleur(evenement):
    """EV-03 : couleur de l'étiquette selon la catégorie de l'événement.

    Une catégorie personnalisée (« Autre » + précision) reçoit en plus une teinte
    propre (perso-0 à perso-5), toujours la même pour un même libellé.
    """
    from evenements.recherche import teinte_perso

    categorie = getattr(evenement, "categorie", "") or "AUTRE"
    precision = (getattr(evenement, "categorie_autre", "") or "").strip()
    if categorie == "AUTRE" and precision:
        return f"cat-autre perso-{teinte_perso(precision)}"
    return f"cat-{categorie.lower()}"


@register.filter
def horaire(evenement):
    """Horaire affiché : "14:00 – 16:00", "14:00 – 12/12 10:00" (sur 2 jours) ou "14:00"."""
    if not evenement.date_evenement:
        return "Horaire à définir"
    debut = timezone.localtime(evenement.date_evenement)
    texte = debut.strftime("%H:%M")
    if evenement.date_fin:
        fin = timezone.localtime(evenement.date_fin)
        if fin.date() == debut.date():
            texte += " – " + fin.strftime("%H:%M")
        else:
            texte += " – " + fin.strftime("%d/%m %H:%M")
    return texte


@register.simple_tag
def nb_notifications_non_lues(user):
    """EV-04 : nombre de notifications non lues (pastille sur l'onglet Notifications)."""
    if not getattr(user, "is_authenticated", False):
        return 0
    from evenements.models import Notification

    return Notification.objects.filter(destinataire=user, lue=False).count()


@register.simple_tag
def nb_inscriptions_a_venir(user):
    if not getattr(user, "is_authenticated", False):
        return 0
    from evenements.models import Evenement, Participation

    return (Participation.objects.filter(utilisateur=user, evenement__date_evenement__gte=timezone.now())
            .exclude(statut=Participation.Statut.ANNULEE)
            .exclude(evenement__statut=Evenement.Statut.ANNULE).count())


@register.filter
def pourcentage(valeur):
    try:
        return max(0, min(100, int(round(float(valeur) * 100))))
    except (TypeError, ValueError):
        return 0


@register.filter
def apercu_agenda(evenement):
    if not getattr(evenement, "date_evenement", None):
        return None
    debut = timezone.localtime(evenement.date_evenement)
    fin = timezone.localtime(evenement.date_fin) if evenement.date_fin else debut + timedelta(hours=1)
    if fin.date() != debut.date() or fin <= debut:
        fin = debut + timedelta(hours=1)
    duree = max(1, min(6, -(-int((fin - debut).total_seconds()) // 3600)))
    premiere = max(0, debut.hour - 1)
    nb = min(24 - premiere, duree + 2)
    return {
        "heures": [f"{h:02d}:00" for h in range(premiere, premiere + nb)],
        "ligne": debut.hour - premiere + 1,
        "lignes": duree,
    }


@register.filter
def mois_seul(titre):
    return (titre or "").rsplit(" ", 1)[0]


@register.filter
def annee_seule(titre):
    morceaux = (titre or "").rsplit(" ", 1)
    return morceaux[1] if len(morceaux) == 2 else ""


@register.filter
def split_mots(texte):
    return (texte or "").split()


JOURS_LONGS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
MOIS_LONGS = ["janvier", "février", "mars", "avril", "mai", "juin",
              "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


@register.filter(expects_localtime=True)
def jour_relatif(valeur):
    if not valeur:
        return ""
    d = timezone.localtime(valeur).date() if timezone.is_aware(valeur) else valeur.date()
    ecart = (timezone.localdate() - d).days
    if ecart == 0:
        return "Aujourd'hui"
    if ecart == 1:
        return "Hier"
    if 1 < ecart < 7:
        return "Cette semaine"
    return f"{JOURS_LONGS[d.weekday()]} {d.day} {MOIS_LONGS[d.month - 1]} {d.year}"


@register.filter(expects_localtime=True)
def heure_ou_jour(valeur):
    if not valeur:
        return ""
    v = timezone.localtime(valeur) if timezone.is_aware(valeur) else valeur
    if (timezone.localdate() - v.date()).days <= 1:
        return v.strftime("%H:%M")
    return f"{JOURS_COURTS[v.weekday()].upper()} {v.day}"


@register.filter
def icone_notification(notification):
    """Icône (partials/icon.html) selon le type de notification."""
    return {
        "INSCRIPTION": "check",
        "DESINSCRIPTION": "x",
        "RAPPEL_J1": "clock",
        "RAPPEL_H2": "bell",
        "MODIFICATION": "edit",
        "ANNULATION": "x",
        "RETABLISSEMENT": "check",
        "SUPPRESSION": "trash",
        "LISTE_ATTENTE": "clock",
        "PLACE_PROPOSEE": "check",
        "PLACE_EXPIREE": "x",
        "AVIS_DEMANDE": "sparkle",
        "COLLABORATION": "users",
    }.get(notification.type, "bell")


@register.filter
def cle(dictionnaire, valeur):
    """{{ mes_participations|cle:evt.pk }} : lecture d'un dictionnaire dans un template."""
    if not dictionnaire:
        return None
    return dictionnaire.get(valeur)


@register.filter
def est_dans(ensemble, valeur):
    return bool(ensemble) and valeur in ensemble


@register.filter
def ordinal(n):
    """1 -> 1re, 2 -> 2e (position dans la liste d'attente)."""
    if not n:
        return ""
    return "1re" if n == 1 else f"{n}e"


@register.filter
def note_fr(valeur):
    """EV-11 : 4.3 -> "4,3" (virgule décimale française)."""
    if valeur is None or valeur == "":
        return ""
    return f"{float(valeur):.1f}".replace(".", ",")


@register.filter
def etoiles(valeur):
    """EV-11 : note -> 5 étoiles pleines / vides, arrondie à l'étoile la plus proche."""
    try:
        pleines = int(float(valeur) + 0.5)
    except (TypeError, ValueError):
        pleines = 0
    pleines = max(0, min(pleines, 5))
    return "★" * pleines + "☆" * (5 - pleines)


@register.filter
def jusqua(valeur):
    """EV-07 : temps restant avant une date (« 5 h 12 min », « 45 min »), ou "" si passée."""
    if not valeur:
        return ""
    secondes = int((valeur - timezone.now()).total_seconds())
    if secondes <= 0:
        return ""
    heures, reste = divmod(secondes, 3600)
    minutes = reste // 60
    if heures:
        return f"{heures} h {minutes:02d} min"
    return f"{max(minutes, 1)} min"

JOURS_COURTS = ["Lun.", "Mar.", "Mer.", "Jeu.", "Ven.", "Sam.", "Dim."]
MOIS_ABREGES = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
                "juil.", "août", "sept.", "oct.", "nov.", "déc."]
ICONES_MODE = {"PRESENTIEL": "building", "EN_LIGNE": "monitor", "HYBRIDE": "shuffle"}

CYCLE = {
    "brouillon": "Brouillon",
    "annule": "Annulé",
    "complet": "Complet",
    "publie": "Publié",
    "encours": "En cours",
    "termine": "Terminé",
}


def _local(valeur):
    if isinstance(valeur, datetime) and timezone.is_aware(valeur):
        return timezone.localtime(valeur)
    return valeur


@register.filter(expects_localtime=True)
def jour_court(valeur):
    if not valeur:
        return ""
    return JOURS_COURTS[_local(valeur).weekday()].upper()


@register.filter(expects_localtime=True)
def date_courte(valeur):
    if not valeur:
        return "Date à définir"
    d = _local(valeur)
    return f"{JOURS_COURTS[d.weekday()]} {d.day} {MOIS_ABREGES[d.month - 1]}"


@register.filter(expects_localtime=True)
def date_relative(valeur):
    if not valeur:
        return ""
    ecart = (_local(valeur).date() - timezone.localdate()).days
    if ecart == 0:
        return "Aujourd'hui"
    if ecart == 1:
        return "Demain"
    if ecart == -1:
        return "Hier"
    if ecart > 1:
        return f"Dans {ecart} jours"
    return f"Il y a {-ecart} jours"


@register.filter
def icone_mode(mode):
    return ICONES_MODE.get(mode, "pin")


@register.filter
def cycle(evenement):
    if evenement.est_brouillon:
        return "brouillon"
    if evenement.est_annule:
        return "annule"
    if evenement.est_a_venir:
        return "complet" if evenement.est_complet else "publie"
    if evenement.est_en_cours:
        return "encours"
    return "termine"


@register.filter
def cycle_libelle(evenement):
    return CYCLE[cycle(evenement)]


@register.filter
def rappel_j1(evenement):
    if not evenement.date_evenement:
        return None
    return evenement.date_evenement - timedelta(hours=24)


@register.filter
def rappel_h2(evenement):
    if not evenement.date_evenement:
        return None
    return evenement.date_evenement - timedelta(hours=2)


@register.filter
def ton_notification(notification):
    return {
        "INSCRIPTION": "succes",
        "RETABLISSEMENT": "succes",
        "PLACE_PROPOSEE": "succes",
        "DESINSCRIPTION": "danger",
        "ANNULATION": "danger",
        "SUPPRESSION": "danger",
        "PLACE_EXPIREE": "danger",
        "MODIFICATION": "warn",
        "RAPPEL_J1": "indigo",
        "RAPPEL_H2": "indigo",
        "LISTE_ATTENTE": "lavande",
        "AVIS_DEMANDE": "bleu",
        "COLLABORATION": "bleu",
    }.get(notification.type, "indigo")


@register.filter
def initiales(utilisateur):
    if not utilisateur:
        return "?"
    texte = ((utilisateur.first_name or "")[:1] + (utilisateur.last_name or "")[:1]).upper()
    return texte or (utilisateur.email or "?")[:1].upper()


@register.filter
def remplissage(evenement):
    taux = evenement.taux_remplissage
    if taux is None:
        return ""
    if taux >= 100 or evenement.est_complet:
        return "plein"
    return "presque" if taux >= 90 else ""


@register.filter
def position_carte(evenement):
    if evenement.latitude is not None and evenement.longitude is not None:
        return f"{evenement.latitude:f},{evenement.longitude:f}"
    return evenement.lieu


@register.simple_tag(takes_context=True)
def lien_google_agenda(context, evenement):
    from django.urls import reverse

    from evenements.agenda import lien_google

    if not getattr(evenement, "date_evenement", None):
        return ""
    url_fiche = reverse("evenements:detail", args=[evenement.pk])
    requete = context.get("request")
    if requete is not None:
        url_fiche = requete.build_absolute_uri(url_fiche)
    return lien_google(evenement, url_fiche)
