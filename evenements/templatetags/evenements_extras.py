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
    if timezone.is_aware(valeur):
        valeur = timezone.localtime(valeur)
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
    }.get(notification.type, "bell")


@register.filter
def cle(dictionnaire, valeur):
    """{{ mes_participations|cle:evt.pk }} : lecture d'un dictionnaire dans un template."""
    if not dictionnaire:
        return None
    return dictionnaire.get(valeur)


@register.filter
def ordinal(n):
    """1 -> 1re, 2 -> 2e (position dans la liste d'attente)."""
    if not n:
        return ""
    return "1re" if n == 1 else f"{n}e"
