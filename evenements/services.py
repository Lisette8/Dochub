"""Logique métier du module Événements, partagée par les vues, l'admin Django
et la commande `envoyer_rappels`.

- EV-01 : transitions de statut (publier, annuler, rétablir) ;
- EV-04 : notifications in-app + e-mail, rappels J-1 / H-2 ;
  (les invitations « Donnez votre avis » d'EV-11 sont dans avis.py) ;
- EV-05 : exports CSV, Excel et PDF de la liste des participants.

La liste d'attente (EV-07) est dans inscriptions.py.
"""

import csv
import io
from datetime import timedelta
from xml.sax.saxutils import escape

from django.core.cache import cache
from django.core.mail import send_mass_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import Evenement, Notification, Participation

# Champs dont la modification doit être signalée aux inscrits
CHAMPS_SUIVIS = {
    "titre": "Titre",
    "date_evenement": "Début",
    "date_fin": "Fin",
    "lieu": "Lieu",
    "mode": "Mode",
    "lien_visio": "Lien de connexion",
    "planning_hybride": "Programme hybride",
}

FENETRE_J1 = timedelta(hours=24)
FENETRE_H2 = timedelta(hours=2)
CLE_CACHE_RAPPELS = "evenements:derniers_rappels"
INTERVALLE_RAPPELS_AUTO = 300  # secondes

STATUTS_ACTIFS = [
    Participation.Statut.CONFIRMEE,
    Participation.Statut.PROPOSEE,
    Participation.Statut.LISTE_ATTENTE,
]


# ----------------------------------------------------------------------
# Outils d'affichage
# ----------------------------------------------------------------------
def _date(valeur):
    if not valeur:
        return "non précisée"
    return timezone.localtime(valeur).strftime("%d/%m/%Y à %H:%M")


def _programme_lisible(planning):
    """{"2026-12-05": "EN_LIGNE"} -> "05/12 en ligne, …"."""
    if not isinstance(planning, dict) or not planning:
        return "—"
    morceaux = []
    for cle in sorted(planning):
        jour = f"{cle[8:10]}/{cle[5:7]}" if len(cle) == 10 else cle
        morceaux.append(f"{jour} {Evenement.MODES_JOUR.get(planning[cle], planning[cle]).lower()}")
    return ", ".join(morceaux)


def _valeur_lisible(evenement, champ, valeur):
    if champ in ("date_evenement", "date_fin"):
        return _date(valeur)
    if champ == "mode":
        return Evenement.Mode(valeur).label if valeur else "—"
    if champ == "planning_hybride":
        return _programme_lisible(valeur)
    return valeur or "—"


def _horaire(evenement):
    """« 09:00 – 12:00 » ou « 09:00 – 12/12 17:00 » (sur plusieurs jours)."""
    if not evenement.date_evenement:
        return "À définir"
    debut = timezone.localtime(evenement.date_evenement)
    texte = debut.strftime("%H:%M")
    if evenement.date_fin:
        fin = timezone.localtime(evenement.date_fin)
        texte += " – " + (fin.strftime("%H:%M") if fin.date() == debut.date() else fin.strftime("%d/%m %H:%M"))
    return texte


def resume_evenement(evenement):
    """Bloc texte décrivant l'événement (utilisé dans les e-mails)."""
    lignes = [
        f"Événement : {evenement.titre}",
        f"Date : {_date(evenement.date_evenement)}",
        f"Lieu : {evenement.lieu}",
    ]
    if evenement.programme_hybride:
        lignes.append("Programme : " + _programme_lisible(evenement.planning_hybride))
    if evenement.est_en_ligne and evenement.lien_visio:
        lignes.append(f"Lien de connexion : {evenement.lien_visio}")
    lignes.append(f"Détail : {reverse('evenements:detail', args=[evenement.pk])}")
    return "\n".join(lignes)


# ----------------------------------------------------------------------
# Notifications (EV-04)
# ----------------------------------------------------------------------
def notifier(utilisateurs, evenement, type_notif, titre, message, email=True):
    """Crée une notification in-app pour chaque utilisateur et l'envoie par e-mail.

    Les e-mails partent en `fail_silently` : une panne du serveur mail ne bloque
    jamais une action de l'utilisateur (la notification in-app reste créée).
    """
    utilisateurs = [u for u in utilisateurs if u is not None]
    if not utilisateurs:
        return 0
    Notification.objects.bulk_create([
        Notification(
            destinataire=u, evenement=evenement, type=type_notif,
            titre=titre[:255], message=message,
        )
        for u in utilisateurs
    ])
    if email:
        corps = message
        if evenement is not None and evenement.pk:
            corps = f"{message}\n\n{resume_evenement(evenement)}"
        mails = [
            (f"Insight Hub — {titre}", f"Bonjour {u.first_name},\n\n{corps}\n\nL'équipe Insight Hub", None, [u.email])
            for u in utilisateurs if u.email
        ]
        if mails:
            send_mass_mail(mails, fail_silently=True)
    return len(utilisateurs)


def notifier_collaboration(evenement, admins, auteur):
    admins = [a for a in admins if a.pk != getattr(auteur, "pk", None)]
    if not admins:
        return 0
    nom = auteur.get_full_name() or auteur.email
    return notifier(
        admins, evenement, Notification.Type.COLLABORATION,
        f"Co-organisation : {evenement.titre}",
        f"{nom} vous a ajouté comme co-organisateur de l'événement « {evenement.titre} ».",
    )


def inscrits(evenement):
    """Personnes concernées par l'événement : inscrits, places proposées et liste d'attente."""
    return [
        p.utilisateur
        for p in evenement.participations.filter(statut__in=STATUTS_ACTIFS).select_related("utilisateur")
    ]


def notifier_inscription(participation):
    evenement = participation.evenement
    notifier(
        [participation.utilisateur], evenement, Notification.Type.INSCRIPTION,
        f"Inscription confirmée : {evenement.titre}",
        f"Votre inscription à « {evenement.titre} » du {_date(evenement.date_evenement)} est confirmée. "
        "Vous recevrez un rappel la veille et 2 heures avant le début.",
    )


def notifier_desinscription(utilisateur, evenement, par_admin=False, statut=None):
    """Prévient la personne que sa participation (ou sa place en attente) est annulée."""
    if par_admin:
        message = (f"Un administrateur a retiré votre participation à « {evenement.titre} » "
                   f"du {_date(evenement.date_evenement)}.")
    elif statut == Participation.Statut.LISTE_ATTENTE:
        message = f"Vous avez quitté la liste d'attente de « {evenement.titre} »."
    elif statut == Participation.Statut.PROPOSEE:
        message = (f"Vous avez refusé la place proposée pour « {evenement.titre} » : "
                   "elle a été proposée à la personne suivante.")
    else:
        message = f"Votre inscription à « {evenement.titre} » a bien été annulée."
    notifier([utilisateur], evenement, Notification.Type.DESINSCRIPTION,
             f"Participation annulée : {evenement.titre}", message, email=par_admin)


# ----------------------------------------------------------------------
# Modifications et changements de statut (EV-01 + EV-04)
# ----------------------------------------------------------------------
def capturer(evenement):
    """Photo des champs suivis AVANT modification (lue en base, pas dans le formulaire)."""
    if not evenement.pk:
        return None
    return Evenement.objects.filter(pk=evenement.pk).values(*CHAMPS_SUIVIS, "statut", "capacite").first()


def changements(avant, evenement):
    """Liste lisible des champs importants qui ont changé."""
    if not avant:
        return []
    lignes = []
    for champ, libelle in CHAMPS_SUIVIS.items():
        ancien, nouveau = avant.get(champ), getattr(evenement, champ)
        if champ == "planning_hybride":
            ancien, nouveau = ancien or {}, nouveau or {}
        if ancien != nouveau:
            lignes.append(
                f"- {libelle} : {_valeur_lisible(evenement, champ, ancien)} "
                f"=> {_valeur_lisible(evenement, champ, nouveau)}"
            )
    return lignes


def apres_enregistrement(avant, evenement):
    """À appeler après chaque enregistrement d'un événement existant.

    - date de début modifiée : les rappels seront renvoyés pour la nouvelle date ;
    - Publié -> Annulé : les personnes concernées sont prévenues (avec le motif) ;
    - Annulé -> Publié : elles sont prévenues que l'événement est rétabli ;
    - Publié et champ important modifié (date, lieu…) : elles sont prévenues.
    Renvoie le nombre de personnes notifiées.
    """
    if not avant:
        return 0

    if avant["date_evenement"] != evenement.date_evenement:
        evenement.participations.update(rappel_j1_envoye=False, rappel_h2_envoye=False)

    ancien_statut, nouveau_statut = avant["statut"], evenement.statut
    destinataires = inscrits(evenement)
    if not destinataires:
        return 0

    if ancien_statut != Evenement.Statut.ANNULE and nouveau_statut == Evenement.Statut.ANNULE:
        motif = f"\nMotif : {evenement.motif_annulation}" if evenement.motif_annulation else ""
        return notifier(
            destinataires, evenement, Notification.Type.ANNULATION,
            f"Événement annulé : {evenement.titre}",
            f"L'événement « {evenement.titre} » prévu le {_date(evenement.date_evenement)} "
            f"est annulé.{motif}",
        )

    if ancien_statut == Evenement.Statut.ANNULE and nouveau_statut == Evenement.Statut.PUBLIE:
        return notifier(
            destinataires, evenement, Notification.Type.RETABLISSEMENT,
            f"Événement rétabli : {evenement.titre}",
            f"Bonne nouvelle : l'événement « {evenement.titre} » est finalement maintenu. "
            "Votre inscription (ou votre place en liste d'attente) est toujours valable.",
        )

    lignes = changements(avant, evenement)
    if nouveau_statut == Evenement.Statut.PUBLIE and lignes and evenement.est_a_venir:
        return notifier(
            destinataires, evenement, Notification.Type.MODIFICATION,
            f"Événement modifié : {evenement.titre}",
            "Les informations d'un événement qui vous concerne ont changé :\n" + "\n".join(lignes),
        )
    return 0


def publier(evenement):
    avant = capturer(evenement)
    evenement.statut = Evenement.Statut.PUBLIE
    evenement.motif_annulation = ""
    evenement.date_annulation = None
    evenement.save(update_fields=["statut", "motif_annulation", "date_annulation", "updated_at"])
    return apres_enregistrement(avant, evenement)


def annuler(evenement, motif=""):
    """Annule l'événement (les inscriptions sont gardées pour l'historique) et prévient les inscrits."""
    avant = capturer(evenement)
    evenement.statut = Evenement.Statut.ANNULE
    evenement.motif_annulation = (motif or "").strip()[:255]
    evenement.date_annulation = timezone.now()
    evenement.save(update_fields=["statut", "motif_annulation", "date_annulation", "updated_at"])
    return apres_enregistrement(avant, evenement)


def notifier_suppression(evenement):
    """À appeler AVANT de supprimer un événement à venir : prévient les personnes concernées."""
    if not evenement.est_a_venir or evenement.est_annule:
        return 0
    return notifier(
        inscrits(evenement), None, Notification.Type.SUPPRESSION,
        f"Événement supprimé : {evenement.titre}",
        f"L'événement « {evenement.titre} » prévu le {_date(evenement.date_evenement)} "
        f"au lieu « {evenement.lieu} » a été supprimé par l'organisateur.",
    )


# ----------------------------------------------------------------------
# Rappels automatiques J-1 / H-2 (EV-04)
# ----------------------------------------------------------------------
def envoyer_rappels(maintenant=None):
    """Envoie les rappels dus aux inscrits CONFIRMÉS et renvoie {"j1": n, "h2": n}.

    - J-1 : début dans plus de 2 h et au plus 24 h ;
    - H-2 : début dans au plus 2 h (marque aussi J-1 comme envoyé).
    Chaque rappel n'est envoyé qu'une fois par inscrit (drapeaux sur Participation).
    """
    maintenant = maintenant or timezone.now()
    base = Participation.objects.select_related("evenement", "utilisateur").filter(
        statut=Participation.Statut.CONFIRMEE,
        evenement__statut=Evenement.Statut.PUBLIE,
        evenement__date_evenement__gt=maintenant,
    )
    resultat = {"j1": 0, "h2": 0}

    with transaction.atomic():
        # Rappels H-2
        dues_h2 = list(base.filter(
            evenement__date_evenement__lte=maintenant + FENETRE_H2, rappel_h2_envoye=False,
        ))
        for p in dues_h2:
            evt = p.evenement
            notifier(
                [p.utilisateur], evt, Notification.Type.RAPPEL_H2,
                f"Ça commence bientôt : {evt.titre}",
                f"« {evt.titre} » commence à {timezone.localtime(evt.date_evenement):%H:%M} "
                f"({evt.lieu}). À tout à l'heure !",
            )
        if dues_h2:
            Participation.objects.filter(pk__in=[p.pk for p in dues_h2]).update(
                rappel_h2_envoye=True, rappel_j1_envoye=True
            )
        resultat["h2"] = len(dues_h2)

        # Rappels J-1
        dues_j1 = list(base.filter(
            evenement__date_evenement__gt=maintenant + FENETRE_H2,
            evenement__date_evenement__lte=maintenant + FENETRE_J1,
            rappel_j1_envoye=False,
        ))
        for p in dues_j1:
            evt = p.evenement
            notifier(
                [p.utilisateur], evt, Notification.Type.RAPPEL_J1,
                f"Rappel : {evt.titre} demain",
                f"Petit rappel : vous êtes inscrit à « {evt.titre} » le {_date(evt.date_evenement)} "
                f"({evt.lieu}). Si vous ne pouvez pas venir, pensez à vous désinscrire pour libérer la place.",
            )
        if dues_j1:
            Participation.objects.filter(pk__in=[p.pk for p in dues_j1]).update(rappel_j1_envoye=True)
        resultat["j1"] = len(dues_j1)

    return resultat


def declencher_rappels_si_necessaire():
    """Filet de sécurité sans planificateur : lance les rappels, l'expiration des places
    proposées et les invitations à donner un avis (EV-11) au plus toutes les 5 minutes
    lors de la navigation. En production, préférez la commande `envoyer_rappels --boucle`."""
    if cache.add(CLE_CACHE_RAPPELS, True, INTERVALLE_RAPPELS_AUTO):
        try:
            from .avis import envoyer_invitations_avis
            from .inscriptions import expirer_propositions

            expirer_propositions()
            envoyer_rappels()
            envoyer_invitations_avis()
        except Exception:  # un rappel raté ne doit jamais casser une page
            cache.delete(CLE_CACHE_RAPPELS)


# ----------------------------------------------------------------------
# Exports de la liste des participants (EV-05)
# ----------------------------------------------------------------------
ENTETES_EXPORT = ["N°", "Nom", "Prénom", "E-mail", "Inscrit le", "Présence"]


def _local(valeur):
    return timezone.localtime(valeur) if valeur else None


def lignes_participants(participations):
    for i, p in enumerate(participations, start=1):
        u = p.utilisateur
        yield [
            i, u.last_name, u.first_name, u.email,
            _local(p.date_inscription).strftime("%d/%m/%Y %H:%M"),
            "Présent" if p.present else "Non pointé",
        ]


def export_csv(evenement, participations):
    """CSV « pur » : une ligne d'en-têtes puis une ligne par participant confirmé.

    - séparateur virgule (norme CSV, reconnu par Excel, WPS, LibreOffice, Google Sheets) ;
    - UTF-8 avec BOM (accents corrects dans Excel) ;
    - fins de ligne Windows (CRLF).
    Pour un fichier mis en forme, utilisez l'export Excel.
    """
    tampon = io.StringIO()
    tampon.write("﻿")
    ecrivain = csv.writer(tampon, delimiter=",", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    ecrivain.writerow(ENTETES_EXPORT)
    for ligne in lignes_participants(participations):
        ecrivain.writerow(ligne)
    return tampon.getvalue().encode("utf-8")


ENCRE_HEX, PAPIER_HEX, VELIN_HEX, KRAFT_HEX = "1E1B16", "F3EEE3", "FBF8F1", "EAE3D4"
CACHET_HEX, VERT_HEX, BLEU_HEX, MUET_HEX, LIGNE_HEX = "A3302A", "2F6B3A", "2338A8", "6E6559", "E2D8C6"


def _reference(evenement):
    annee = timezone.localtime(evenement.created_at).year if evenement.created_at else timezone.localtime().year
    return f"EVT-{annee}-{evenement.pk:03d}"


def _ligne_resume(evenement):
    morceaux = [evenement.categorie_libelle, evenement.get_mode_display()]
    if evenement.lieu:
        morceaux.append(evenement.lieu)
    if evenement.date_evenement:
        morceaux.append(timezone.localtime(evenement.date_evenement).strftime("%d/%m/%Y"))
        morceaux.append(_horaire(evenement))
    return "  ·  ".join(morceaux)


def _remplissage(evenement, nb):
    if evenement.capacite is None:
        return "—"
    if not evenement.capacite:
        return "100 %"
    return f"{min(round(nb * 100 / evenement.capacite), 100)} %"


def export_xlsx(evenement, participations, attente=()):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    fin = Side(style="thin", color=LIGNE_HEX)
    fort = Side(style="medium", color=ENCRE_HEX)
    police_titre = "Georgia"

    def remplir(couleur):
        return PatternFill("solid", fgColor=couleur)

    def feuille_tableau(ws, titre, infos, entetes, lignes, largeurs, colonne_statut=None):
        nb_col = len(entetes)
        derniere = get_column_letter(nb_col)
        ws.sheet_view.showGridLines = False
        ws.sheet_properties.tabColor = ENCRE_HEX

        ws.merge_cells(f"A1:{derniere}1")
        ws["A1"] = titre
        ws["A1"].font = Font(name=police_titre, bold=True, size=16, color=VELIN_HEX)
        ws["A1"].alignment = Alignment(vertical="center", indent=1)
        ws.row_dimensions[1].height = 34
        ws.merge_cells(f"A2:{derniere}2")
        ws["A2"] = "   ·   ".join(infos[:1]).upper()
        ws["A2"].font = Font(name="Consolas", size=9, color="BDB3A2")
        ws["A2"].alignment = Alignment(vertical="center", indent=1)
        ws.row_dimensions[2].height = 20
        for col in range(1, nb_col + 1):
            ws.cell(row=1, column=col).fill = remplir(ENCRE_HEX)
            ws.cell(row=2, column=col).fill = remplir(ENCRE_HEX)
            ws.cell(row=2, column=col).border = Border(bottom=Side(style="thick", color=CACHET_HEX))

        for i, texte in enumerate(infos[1:], start=3):
            ws.merge_cells(f"A{i}:{derniere}{i}")
            ws[f"A{i}"] = texte
            ws[f"A{i}"].font = Font(size=10, color=MUET_HEX)
            ws[f"A{i}"].alignment = Alignment(vertical="center", indent=1)
            ws.row_dimensions[i].height = 18

        ligne_entete = len(infos) + 3
        for col, texte in enumerate(entetes, start=1):
            cellule = ws.cell(row=ligne_entete, column=col, value=texte)
            cellule.font = Font(bold=True, size=10, color=ENCRE_HEX)
            cellule.fill = remplir(KRAFT_HEX)
            cellule.alignment = Alignment(vertical="center", horizontal="center" if col == 1 else "left", indent=0 if col == 1 else 1)
            cellule.border = Border(top=fin, bottom=fort, left=fin, right=fin)
        ws.row_dimensions[ligne_entete].height = 24

        for r, ligne in enumerate(lignes, start=ligne_entete + 1):
            for col, valeur in enumerate(ligne, start=1):
                cellule = ws.cell(row=r, column=col, value=valeur)
                cellule.border = Border(bottom=fin, left=fin, right=fin)
                cellule.fill = remplir("FFFFFF" if (r - ligne_entete) % 2 else VELIN_HEX)
                cellule.font = Font(size=10, color=ENCRE_HEX)
                cellule.alignment = Alignment(vertical="center", horizontal="center" if col == 1 else "left", indent=0 if col == 1 else 1)
                if hasattr(valeur, "year"):
                    cellule.number_format = "DD/MM/YYYY HH:MM"
            if colonne_statut:
                cellule = ws.cell(row=r, column=colonne_statut)
                if cellule.value in ("Présent", "Place proposée"):
                    cellule.font = Font(bold=True, size=10, color=VERT_HEX)
                    cellule.fill = remplir("E4EEE4")
                elif cellule.value == "Non pointé":
                    cellule.font = Font(bold=True, size=10, color=CACHET_HEX)
                    cellule.fill = remplir("F5E3DF")
                else:
                    cellule.font = Font(bold=True, size=10, color=BLEU_HEX)
                    cellule.fill = remplir("E6E9F7")
            ws.row_dimensions[r].height = 20

        if not lignes:
            ws.cell(row=ligne_entete + 1, column=2, value="Aucune personne").font = Font(italic=True, color=MUET_HEX)
        else:
            ws.auto_filter.ref = f"A{ligne_entete}:{derniere}{ligne_entete + len(lignes)}"
        ws.freeze_panes = f"A{ligne_entete + 1}"
        for col, largeur in enumerate(largeurs, start=1):
            ws.column_dimensions[get_column_letter(col)].width = largeur
        ws.page_setup.orientation = "landscape"
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_title_rows = f"{ligne_entete}:{ligne_entete}"
        ws.oddFooter.left.text = f"Insight Hub · {_reference(evenement)}"
        ws.oddFooter.right.text = "Page &P / &N"

    classeur = Workbook()
    ws = classeur.active
    ws.title = "Participants"
    capacite = "illimitée" if evenement.capacite is None else f"{evenement.capacite} places"
    participations = list(participations)
    nb_presents = sum(1 for p in participations if p.present)
    infos = [
        f"{_reference(evenement)} · {evenement.categorie_libelle} · {evenement.get_mode_display()}",
        f"Lieu : {evenement.lieu or '—'}",
        f"Date : {_date(evenement.date_evenement)}  ·  Horaire : {_horaire(evenement)}  ·  Capacité : {capacite}",
        f"Inscrits : {len(participations)}  ·  Présents : {nb_presents}  ·  Remplissage : {_remplissage(evenement, len(participations))}"
        f"  ·  Exporté le {timezone.localtime():%d/%m/%Y à %H:%M}",
    ]
    lignes = [
        [i, p.utilisateur.last_name, p.utilisateur.first_name, p.utilisateur.email,
         _local(p.date_inscription).replace(tzinfo=None), "Présent" if p.present else "Non pointé"]
        for i, p in enumerate(participations, start=1)
    ]
    feuille_tableau(ws, evenement.titre, infos, ENTETES_EXPORT, lignes, [7, 22, 20, 36, 19, 15], colonne_statut=6)

    attente = list(attente)
    if attente:
        ws2 = classeur.create_sheet("Liste d'attente")
        lignes2 = []
        for i, p in enumerate(attente, start=1):
            if p.statut == Participation.Statut.PROPOSEE:
                etat = "Place proposée"
                echeance = _local(p.expiration_proposition).replace(tzinfo=None) if p.expiration_proposition else None
            else:
                etat, echeance = "En attente", None
            lignes2.append([i, p.utilisateur.last_name, p.utilisateur.first_name, p.utilisateur.email,
                            _local(p.date_inscription).replace(tzinfo=None), etat, echeance])
        feuille_tableau(
            ws2, f"Liste d'attente — {evenement.titre}",
            [infos[0], infos[1], infos[2], f"En attente : {len(attente)}  ·  Exporté le {timezone.localtime():%d/%m/%Y à %H:%M}"],
            ["Ordre", "Nom", "Prénom", "E-mail", "Arrivée", "État", "À confirmer avant"],
            lignes2, [8, 22, 20, 36, 19, 17, 20], colonne_statut=6,
        )

    tampon = io.BytesIO()
    classeur.save(tampon)
    return tampon.getvalue()


LAMELLES_LOGO = (
    (125, 100, 125.2, 136), (112.5, 121.7, 81.4, 139.9), (87.5, 121.7, 56.2, 103.8),
    (75, 100, 74.8, 64), (87.5, 78.3, 118.6, 60.1), (112.5, 78.3, 143.8, 96.2),
)


def _police_marque():
    from django.conf import settings
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    nom = "InsightHubMarque"
    if nom in pdfmetrics.getRegisteredFontNames():
        return nom
    chemin = settings.BASE_DIR / "static" / "fonts" / "CormorantGaramond-Bold.ttf"
    try:
        pdfmetrics.registerFont(TTFont(nom, str(chemin)))
    except Exception:
        return "Times-Bold"
    return nom


def export_pdf(evenement, participations, attente=()):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ENCRE = colors.HexColor("#" + ENCRE_HEX)
    CACHET = colors.HexColor("#" + CACHET_HEX)
    VERT = colors.HexColor("#" + VERT_HEX)
    BLEU = colors.HexColor("#" + BLEU_HEX)
    MUET = colors.HexColor("#" + MUET_HEX)
    MUET2 = colors.HexColor("#9A9081")
    LIGNE = colors.HexColor("#" + LIGNE_HEX)
    LIGNE2 = colors.HexColor("#D3C7B2")
    VELIN = colors.HexColor("#" + VELIN_HEX)
    OCRE = colors.HexColor("#B9781A")
    LARGEUR, HAUTEUR = A4
    MARGE = 16 * mm
    UTILE = LARGEUR - 2 * MARGE

    police_marque = _police_marque()
    participations = list(participations)
    attente = list(attente)
    nb_presents = sum(1 for p in participations if p.present)
    maintenant = timezone.localtime()
    reference = _reference(evenement)

    def style(nom, **kw):
        base = dict(fontName="Helvetica", fontSize=9, leading=12, textColor=ENCRE)
        base.update(kw)
        return ParagraphStyle(nom, **base)

    st_titre = style("titre", fontName="Times-Bold", fontSize=21, leading=25)
    st_sous = style("sous", fontSize=8.5, leading=11, textColor=MUET)
    st_label = style("label", fontName="Courier", fontSize=6.5, leading=8, textColor=MUET)
    st_valeur = style("valeur", fontName="Helvetica-Bold", fontSize=9, leading=11.5)
    st_kpi = style("kpi", fontName="Times-Bold", fontSize=18, leading=21)
    st_section = style("section", fontName="Times-Bold", fontSize=12.5, leading=15)
    st_cell = style("cell", fontSize=8.5, leading=10.5)
    st_cell_b = style("cellb", fontName="Helvetica-Bold", fontSize=8.8, leading=11)
    st_cell_mail = style("mail", fontName="Courier", fontSize=7, leading=9, textColor=MUET)
    st_mono = style("mono", fontName="Courier", fontSize=7.5, leading=10, textColor=MUET)
    st_mono_droite = style("monod", fontName="Courier", fontSize=7.5, leading=10, textColor=MUET, alignment=TA_RIGHT)
    st_entete = style("entete", fontName="Courier-Bold", fontSize=6.8, textColor=VELIN, leading=9)
    st_num = style("num", fontName="Courier", fontSize=8, alignment=TA_CENTER, textColor=MUET)

    class CanvasNumerote(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for page in self._pages:
                self.__dict__.update(page)
                self._decor(total)
                super().showPage()
            super().save()

        def _logo(self, x, y, largeur=12 * mm):
            k = largeur / 200.0

            def pt(px, py):
                return x + px * k, y + (100 - py) * k

            self.saveState()
            self.setLineJoin(1)
            self.setLineCap(1)
            self.setStrokeColor(ENCRE)
            self.setLineWidth(9 * k)
            oeil = self.beginPath()
            oeil.moveTo(*pt(4, 100))
            oeil.curveTo(*pt(68, 30.667), *pt(132, 30.667), *pt(196, 100))
            oeil.curveTo(*pt(132, 169.333), *pt(68, 169.333), *pt(4, 100))
            oeil.close()
            self.drawPath(oeil, stroke=1, fill=0)
            self.setFillColor(VELIN)
            cx, cy = pt(100, 100)
            self.circle(cx, cy, 52 * k, stroke=1, fill=1)
            self.setStrokeColor(colors.HexColor("#8C8983"))
            self.setLineWidth(2.5 * k)
            self.circle(cx, cy, 43 * k, stroke=1, fill=0)
            self.setStrokeColor(colors.HexColor("#817E78"))
            self.setLineWidth(4 * k)
            for x1, y1, x2, y2 in LAMELLES_LOGO:
                self.line(*pt(x1, y1), *pt(x2, y2))
            self.setFillColor(BLEU)
            self.circle(cx, cy, 24 * k, stroke=0, fill=1)
            self.setFillColor(VELIN)
            eclat = self.beginPath()
            eclat.moveTo(*pt(100, 87.5))
            eclat.curveTo(*pt(101.65, 96.975), *pt(103.025, 98.35), *pt(112.5, 100))
            eclat.curveTo(*pt(103.025, 101.65), *pt(101.65, 103.025), *pt(100, 112.5))
            eclat.curveTo(*pt(98.35, 103.025), *pt(96.975, 101.65), *pt(87.5, 100))
            eclat.curveTo(*pt(96.975, 98.35), *pt(98.35, 96.975), *pt(100, 87.5))
            eclat.close()
            self.drawPath(eclat, stroke=0, fill=1)
            self.setStrokeColor(VELIN)
            self.setLineWidth(5 * k)
            self.arc(cx - 36 * k, cy - 36 * k, cx + 36 * k, cy + 36 * k, startAng=99.7, extent=46.6)
            self.setFillColor(CACHET)
            self.circle(*pt(137, 137), 10 * k, stroke=0, fill=1)
            self.restoreState()

        def _decor(self, total):
            haut = HAUTEUR - 13 * mm
            self._logo(MARGE, haut)
            self.setFillColor(ENCRE)
            self.setFont(police_marque, 17)
            self.drawString(MARGE + 14.5 * mm, haut + 0.2 * mm, "Insight Hub")
            self.setFont("Courier", 6)
            self.setFillColor(MUET)
            self.drawString(MARGE + 14.5 * mm, haut - 3.8 * mm, "F E U I L L E   D ' É M A R G E M E N T")
            self.saveState()
            largeur_cote = self.stringWidth(reference, "Courier-Bold", 7.5) + 5 * mm
            self.translate(LARGEUR - MARGE - largeur_cote / 2, haut)
            self.rotate(3)
            self.setStrokeColor(CACHET)
            self.setLineWidth(1.1)
            self.rect(-largeur_cote / 2, -2.6 * mm, largeur_cote, 5.6 * mm, stroke=1, fill=0)
            self.setFillColor(CACHET)
            self.setFont("Courier-Bold", 7.5)
            self.drawCentredString(0, -0.9 * mm, reference)
            self.restoreState()
            self.setStrokeColor(ENCRE)
            self.setLineWidth(1.8)
            self.line(MARGE, HAUTEUR - 20 * mm, LARGEUR - MARGE, HAUTEUR - 20 * mm)
            self.setStrokeColor(LIGNE2)
            self.setLineWidth(0.6)
            self.line(MARGE, 13 * mm, LARGEUR - MARGE, 13 * mm)
            self.setFont("Courier", 6.8)
            self.setFillColor(MUET)
            self.drawString(MARGE, 8.5 * mm, f"EXPORTÉ LE {maintenant:%d.%m.%Y}  ·  {maintenant:%H:%M}")
            self.drawRightString(LARGEUR - MARGE, 8.5 * mm, f"PAGE {self._pageNumber} / {total}")

    histoire = [
        Paragraph(escape(evenement.titre), st_titre),
        Spacer(1, 1.5 * mm),
        Paragraph(escape(_ligne_resume(evenement)), st_sous),
        Spacer(1, 5 * mm),
    ]

    capacite = "Illimitée" if evenement.capacite is None else f"{evenement.capacite} places"
    organisateur = ", ".join(u.get_full_name() or u.email for u in evenement.organisateurs) or "—"
    infos = [
        ("DATE", timezone.localtime(evenement.date_evenement).strftime("%d/%m/%Y") if evenement.date_evenement else "À définir"),
        ("HORAIRE", _horaire(evenement)), ("LIEU", evenement.lieu or "—"),
        ("MODE", evenement.get_mode_display()), ("CAPACITÉ", capacite), ("ORGANISÉ PAR", organisateur),
    ]
    cellules = [[Paragraph(label, st_label), Spacer(1, 1 * mm), Paragraph(escape(str(valeur)), st_valeur)]
                for label, valeur in infos]
    fiche = Table([cellules[0:3], cellules[3:6]], colWidths=[UTILE / 3] * 3)
    fiche.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, LIGNE2),
        ("LINEABOVE", (0, 1), (-1, 1), 0.5, LIGNE),
        ("LINEAFTER", (0, 0), (1, -1), 0.5, LIGNE),
        ("BACKGROUND", (0, 0), (-1, -1), VELIN),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    histoire += [fiche, Spacer(1, 4 * mm)]

    if evenement.programme_hybride:
        valeurs = []
        for j in evenement.programme_hybride:
            couleur = VERT_HEX if j["mode"] == "PRESENTIEL" else BLEU_HEX
            valeurs.append(Paragraph(
                f'<font name="Times-Bold" size="11">{j["date"].strftime("%d/%m")}</font><br/>'
                f'<font color="#{couleur}">{escape(j["libelle"])}</font>',
                style("jour", fontSize=7.5, leading=11, alignment=TA_CENTER),
            ))
        par_ligne = 8
        lignes_prog = [valeurs[i:i + par_ligne] for i in range(0, len(valeurs), par_ligne)]
        lignes_prog = [l + [""] * (par_ligne - len(l)) for l in lignes_prog]
        prog = Table([[Paragraph("PROGRAMME JOUR PAR JOUR", st_label)] + [""] * (par_ligne - 1)] + lignes_prog,
                     colWidths=[UTILE / par_ligne] * par_ligne)
        prog.setStyle(TableStyle([
            ("SPAN", (0, 0), (-1, 0)),
            ("BOX", (0, 0), (-1, -1), 0.6, LIGNE2),
            ("INNERGRID", (0, 1), (-1, -1), 0.4, LIGNE),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        histoire += [prog, Spacer(1, 4 * mm)]

    kpis = [
        (str(len(participations)), "INSCRITS", CACHET),
        (str(nb_presents), "PRÉSENTS", VERT),
        (_remplissage(evenement, len(participations)), "REMPLISSAGE", BLEU),
        (str(len(attente)), "EN ATTENTE", OCRE),
    ]
    ecart = 4 * mm
    largeur_tuile = (UTILE - 3 * ecart) / 4
    ligne = []
    for i, (valeur, libelle, couleur) in enumerate(kpis):
        ligne.append([Paragraph(libelle, st_label), Spacer(1, 1.5 * mm), Paragraph(valeur, st_kpi)])
        if i < 3:
            ligne.append("")
    bloc_kpi = Table([ligne], colWidths=[largeur_tuile, ecart] * 3 + [largeur_tuile])
    style_kpi = [("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 6),
                 ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]
    for i, (_, _, couleur) in enumerate(kpis):
        col = i * 2
        style_kpi += [
            ("BOX", (col, 0), (col, 0), 0.6, LIGNE2),
            ("LINEABOVE", (col, 0), (col, 0), 2.2, couleur),
            ("BACKGROUND", (col, 0), (col, 0), colors.white),
        ]
    bloc_kpi.setStyle(TableStyle(style_kpi))
    histoire += [bloc_kpi, Spacer(1, 7 * mm)]

    def titre_section(texte, nombre):
        t = Table([[Paragraph(escape(texte), st_section), Paragraph(f"{nombre} LIGNE{'S' if nombre > 1 else ''}", st_mono_droite)]],
                  colWidths=[UTILE * 0.7, UTILE * 0.3])
        t.setStyle(TableStyle([
            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return t

    def style_registre(nb_lignes, couleur_entete):
        regles = [
            ("BACKGROUND", (0, 0), (-1, 0), couleur_entete),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, 0), 6), ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
            ("TOPPADDING", (0, 1), (-1, -1), 6), ("BOTTOMPADDING", (0, 1), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, LIGNE),
        ]
        for r in range(2, nb_lignes, 2):
            regles.append(("BACKGROUND", (0, r), (-1, r), VELIN))
        return regles

    histoire += [titre_section("Participants confirmés", len(participations)), Spacer(1, 1.5 * mm)]
    colonnes = [10 * mm, 70 * mm, 28 * mm, 24 * mm, UTILE - 132 * mm]
    donnees = [[Paragraph(t, st_entete) for t in ("N°", "PARTICIPANT", "INSCRIT LE", "PRÉSENCE", "SIGNATURE")]]
    for i, p in enumerate(participations, start=1):
        u = p.utilisateur
        nom = escape(f"{u.last_name.upper()} {u.first_name}".strip() or u.email)
        presence = (f'<font color="#{VERT_HEX}"><b>Présent</b></font>' if p.present
                    else '<font color="#9A9081">—</font>')
        donnees.append([
            Paragraph(str(i), st_num),
            [Paragraph(nom, st_cell_b), Paragraph(escape(u.email), st_cell_mail)],
            Paragraph(_local(p.date_inscription).strftime("%d.%m.%Y"), st_mono),
            Paragraph(presence, st_cell),
            "",
        ])
    if not participations:
        donnees.append(["", Paragraph("<i>Aucun participant confirmé.</i>", st_cell), "", "", ""])
    tableau = Table(donnees, colWidths=colonnes, repeatRows=1)
    regles = style_registre(len(donnees), ENCRE)
    for r in range(1, len(donnees)):
        regles.append(("LINEBELOW", (4, r), (4, r), 0.6, MUET2, 0, (1, 2)))
    tableau.setStyle(TableStyle(regles))
    histoire.append(tableau)

    if attente:
        lignes_attente = [[Paragraph(t, st_entete) for t in ("ORDRE", "PERSONNE", "ARRIVÉE", "ÉTAT")]]
        for i, p in enumerate(attente, start=1):
            u = p.utilisateur
            if p.statut == Participation.Statut.PROPOSEE:
                etat = (f'<font color="#{BLEU_HEX}"><b>Place proposée</b></font><br/>'
                        f'<font color="#{MUET_HEX}" size="7">à confirmer avant le {_date(p.expiration_proposition)}</font>')
            else:
                etat = '<font color="#B9781A"><b>En attente</b></font>'
            lignes_attente.append([
                Paragraph(f"<b>{i}</b>", style("o", fontName="Times-Bold", fontSize=11, alignment=TA_CENTER)),
                [Paragraph(escape(f"{u.last_name.upper()} {u.first_name}".strip() or u.email), st_cell_b),
                 Paragraph(escape(u.email), st_cell_mail)],
                Paragraph(_local(p.date_inscription).strftime("%d.%m.%Y %H:%M"), st_mono),
                Paragraph(etat, st_cell),
            ])
        t_attente = Table(lignes_attente, colWidths=[16 * mm, 72 * mm, 34 * mm, UTILE - 122 * mm], repeatRows=1)
        t_attente.setStyle(TableStyle(style_registre(len(lignes_attente), CACHET)))
        histoire += [
            Spacer(1, 8 * mm),
            KeepTogether([
                titre_section("Liste d'attente", len(attente)),
                Spacer(1, 1.5 * mm),
                t_attente,
            ]),
        ]

    tampon = io.BytesIO()
    doc = SimpleDocTemplate(
        tampon, pagesize=A4, leftMargin=MARGE - 6, rightMargin=MARGE - 6,
        topMargin=27 * mm, bottomMargin=19 * mm,
        title=f"Feuille d'émargement - {evenement.titre}", author="Insight Hub", subject="Feuille d'émargement",
    )
    doc.build(histoire, canvasmaker=CanvasNumerote)
    return tampon.getvalue()
