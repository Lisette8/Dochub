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
            (f"DocHub — {titre}", f"Bonjour {u.first_name},\n\n{corps}\n\nL'équipe DocHub", None, [u.email])
            for u in utilisateurs if u.email
        ]
        if mails:
            send_mass_mail(mails, fail_silently=True)
    return len(utilisateurs)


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


def export_xlsx(evenement, participations, attente=()):
    """Classeur Excel mis en forme : en-tête de l'événement, tableau des participants
    (filtres, volet figé, colonnes ajustées) et, si besoin, onglet « Liste d'attente »."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    indigo, indigo_clair, gris = "4F46E5", "EEF0FF", "6B7280"
    fin = Side(style="thin", color="E5E7EB")
    bordure = Border(left=fin, right=fin, top=fin, bottom=fin)

    def feuille_tableau(ws, titre, sous_titre, entetes, lignes, largeurs, colonne_statut=None):
        nb_col = len(entetes)
        derniere = get_column_letter(nb_col)
        ws.sheet_view.showGridLines = False

        ws.merge_cells(f"A1:{derniere}1")
        ws["A1"] = titre
        ws["A1"].font = Font(bold=True, size=15, color="FFFFFF")
        ws["A1"].fill = PatternFill("solid", fgColor=indigo)
        ws["A1"].alignment = Alignment(vertical="center", indent=1)
        ws.row_dimensions[1].height = 30

        for i, texte in enumerate(sous_titre, start=2):
            ws.merge_cells(f"A{i}:{derniere}{i}")
            ws[f"A{i}"] = texte
            ws[f"A{i}"].font = Font(size=10, color=gris)
            ws[f"A{i}"].alignment = Alignment(indent=1)

        ligne_entete = len(sous_titre) + 3
        for col, texte in enumerate(entetes, start=1):
            cellule = ws.cell(row=ligne_entete, column=col, value=texte)
            cellule.font = Font(bold=True, color="FFFFFF")
            cellule.fill = PatternFill("solid", fgColor="1E2A4A")
            cellule.alignment = Alignment(vertical="center", horizontal="center" if col == 1 else "left")
            cellule.border = bordure
        ws.row_dimensions[ligne_entete].height = 22

        for r, ligne in enumerate(lignes, start=ligne_entete + 1):
            for col, valeur in enumerate(ligne, start=1):
                cellule = ws.cell(row=r, column=col, value=valeur)
                cellule.border = bordure
                cellule.alignment = Alignment(vertical="center", horizontal="center" if col == 1 else "left")
                if (r - ligne_entete) % 2 == 0:
                    cellule.fill = PatternFill("solid", fgColor="F7F8FA")
                if hasattr(valeur, "year"):
                    cellule.number_format = "DD/MM/YYYY HH:MM"
            if colonne_statut:
                cellule = ws.cell(row=r, column=colonne_statut)
                vert = cellule.value in ("Présent", "Place proposée")
                cellule.font = Font(bold=True, color="15803D" if vert else gris)
            ws.row_dimensions[r].height = 18

        if not lignes:
            ws.cell(row=ligne_entete + 1, column=2, value="Aucune personne").font = Font(italic=True, color=gris)
        else:
            ws.auto_filter.ref = f"A{ligne_entete}:{derniere}{ligne_entete + len(lignes)}"
        ws.freeze_panes = f"A{ligne_entete + 1}"
        for col, largeur in enumerate(largeurs, start=1):
            ws.column_dimensions[get_column_letter(col)].width = largeur
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.print_title_rows = f"{ligne_entete}:{ligne_entete}"

    classeur = Workbook()
    ws = classeur.active
    ws.title = "Participants"
    capacite = "illimitée" if evenement.capacite is None else f"{evenement.capacite} places"
    participations = list(participations)
    infos = [
        f"{evenement.categorie_libelle} · {evenement.get_mode_display()} · {evenement.lieu}",
        f"Date : {_date(evenement.date_evenement)}  ·  Horaire : {_horaire(evenement)}  ·  Capacité : {capacite}",
        f"Inscrits : {len(participations)}  ·  Présents : {sum(1 for p in participations if p.present)}"
        f"  ·  Exporté le {timezone.localtime():%d/%m/%Y à %H:%M}",
    ]
    lignes = [
        [i, p.utilisateur.last_name, p.utilisateur.first_name, p.utilisateur.email,
         _local(p.date_inscription).replace(tzinfo=None), "Présent" if p.present else "Non pointé"]
        for i, p in enumerate(participations, start=1)
    ]
    feuille_tableau(ws, evenement.titre, infos, ENTETES_EXPORT, lignes, [7, 22, 20, 34, 18, 14], colonne_statut=6)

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
            ["Ordre d'arrivée : la personne n°1 reçoit la prochaine place libérée (24 h pour confirmer)."],
            ["Ordre", "Nom", "Prénom", "E-mail", "Arrivée", "État", "À confirmer avant"],
            lignes2, [8, 22, 20, 34, 18, 16, 20], colonne_statut=6,
        )

    tampon = io.BytesIO()
    classeur.save(tampon)
    return tampon.getvalue()


# --- PDF ---------------------------------------------------------------
COULEURS_CATEGORIES = {
    "ATELIER": "#4F46E5", "CONFERENCE": "#0369A1", "FORMATION": "#15803D", "REUNION": "#475569",
    "HACKATHON": "#C2410C", "SOCIAL": "#BE185D", "AUTRE": "#7E22CE",
}


def export_pdf(evenement, participations, attente=()):
    """Feuille d'émargement PDF (ReportLab) : bandeau, fiche de l'événement,
    indicateurs, tableau des participants avec signature, liste d'attente,
    pagination « Page x / y »."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import (
        KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
    )

    INDIGO = colors.HexColor("#4F46E5")
    NUIT = colors.HexColor("#1E2A4A")
    GRIS = colors.HexColor("#6B7280")
    TRAIT = colors.HexColor("#E5E7EB")
    FOND = colors.HexColor("#F7F8FA")
    VERT = colors.HexColor("#15803D")
    ORANGE = colors.HexColor("#B45309")
    ACCENT = colors.HexColor(COULEURS_CATEGORIES.get(evenement.categorie, "#4F46E5"))
    LARGEUR, HAUTEUR = A4
    MARGE = 16 * mm
    UTILE = LARGEUR - 2 * MARGE

    participations = list(participations)
    attente = list(attente)
    nb_presents = sum(1 for p in participations if p.present)
    genere_le = timezone.localtime().strftime("%d/%m/%Y à %H:%M")

    def style(nom, **kw):
        base = dict(fontName="Helvetica", fontSize=9, leading=12, textColor=NUIT)
        base.update(kw)
        return ParagraphStyle(nom, **base)

    st_sur_titre = style("sur", fontName="Helvetica-Bold", fontSize=8.5, textColor=ACCENT, leading=11)
    st_titre = style("titre", fontName="Helvetica-Bold", fontSize=20, leading=24)
    st_label = style("label", fontName="Helvetica-Bold", fontSize=7, textColor=GRIS, leading=9)
    st_valeur = style("valeur", fontName="Helvetica-Bold", fontSize=9.5, leading=12)
    st_kpi = style("kpi", fontName="Helvetica-Bold", fontSize=19, leading=22, alignment=TA_CENTER)
    st_kpi_label = style("kpil", fontSize=7.5, textColor=GRIS, leading=9, alignment=TA_CENTER)
    st_section = style("section", fontName="Helvetica-Bold", fontSize=11.5, leading=14)
    st_cell = style("cell", fontSize=8.5, leading=10.5)
    st_cell_b = style("cellb", fontName="Helvetica-Bold", fontSize=8.8, leading=11)
    st_cell_mail = style("mail", fontSize=7.5, leading=9.5, textColor=GRIS)
    st_entete = style("entete", fontName="Helvetica-Bold", fontSize=7.8, textColor=colors.white, leading=10)
    st_note = style("note", fontSize=7.5, textColor=GRIS, leading=10)
    st_droite = style("droite", fontSize=8.5, leading=10.5, alignment=TA_RIGHT)

    # ---------- Bandeau et pied de page (sur chaque page) ----------
    class CanvasNumerote(rl_canvas.Canvas):
        """Mémorise les pages pour écrire « Page x / y » une fois le total connu."""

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

        def _decor(self, total):
            # Bandeau supérieur
            self.setFillColor(NUIT)
            self.rect(0, HAUTEUR - 18 * mm, LARGEUR, 18 * mm, stroke=0, fill=1)
            self.setFillColor(ACCENT)
            self.rect(0, HAUTEUR - 19.2 * mm, LARGEUR, 1.2 * mm, stroke=0, fill=1)
            self.setFillColor(colors.white)
            self.setFont("Helvetica-Bold", 15)
            self.drawString(MARGE, HAUTEUR - 11.5 * mm, "DocHub")
            self.setFont("Helvetica", 8.5)
            self.setFillColor(colors.HexColor("#C7D2FE"))
            decalage = self.stringWidth("DocHub", "Helvetica-Bold", 15) + 8
            self.drawString(MARGE + decalage, HAUTEUR - 11.5 * mm, "|   Module Événements")
            self.setFont("Helvetica-Bold", 9)
            self.setFillColor(colors.white)
            self.drawRightString(LARGEUR - MARGE, HAUTEUR - 11.5 * mm, "FEUILLE D'ÉMARGEMENT")
            # Pied de page
            self.setStrokeColor(TRAIT)
            self.setLineWidth(0.6)
            self.line(MARGE, 13 * mm, LARGEUR - MARGE, 13 * mm)
            self.setFont("Helvetica", 7.5)
            self.setFillColor(GRIS)
            titre = evenement.titre if len(evenement.titre) <= 70 else evenement.titre[:67] + "..."
            self.drawString(MARGE, 8.5 * mm, f"{titre}  ·  généré le {genere_le}")
            self.drawRightString(LARGEUR - MARGE, 8.5 * mm, f"Page {self._pageNumber} / {total}")

    histoire = []

    # ---------- En-tête de l'événement ----------
    sur_titre = f"{evenement.categorie_libelle.upper()}  ·  {evenement.get_mode_display().upper()}  ·  {evenement.etat.upper()}"
    histoire += [
        Paragraph(escape(sur_titre), st_sur_titre),
        Spacer(1, 2 * mm),
        Paragraph(escape(evenement.titre), st_titre),
        Spacer(1, 5 * mm),
    ]

    # ---------- Fiche : 3 colonnes x 2 lignes ----------
    date_txt = (timezone.localtime(evenement.date_evenement).strftime("%d/%m/%Y")
                if evenement.date_evenement else "À définir")
    capacite = "Illimitée" if evenement.capacite is None else f"{evenement.capacite} places"
    organisateur = "—"
    if evenement.cree_par_id:
        organisateur = evenement.cree_par.get_full_name() or evenement.cree_par.email
    infos = [
        ("DATE", date_txt), ("HORAIRE", _horaire(evenement)), ("LIEU", evenement.lieu or "—"),
        ("MODE", evenement.get_mode_display()), ("CAPACITÉ", capacite), ("ORGANISÉ PAR", organisateur),
    ]
    cellules = [[Paragraph(label, st_label), Spacer(1, 1.2 * mm), Paragraph(escape(str(valeur)), st_valeur)]
                for label, valeur in infos]
    fiche = Table([cellules[0:3], cellules[3:6]], colWidths=[UTILE / 3] * 3)
    fiche.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), FOND),
        ("LINEABOVE", (0, 1), (-1, 1), 0.6, TRAIT),
        ("LINEAFTER", (0, 0), (1, -1), 0.6, TRAIT),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("ROUNDEDCORNERS", [6, 6, 6, 6]),
    ]))
    histoire += [fiche, Spacer(1, 4 * mm)]

    # Programme hybride : un mode par jour
    if evenement.programme_hybride:
        jours = evenement.programme_hybride
        entete = [Paragraph("PROGRAMME", st_label)]
        valeurs = []
        for j in jours:
            couleur = "#15803D" if j["mode"] == "PRESENTIEL" else "#0369A1"
            valeurs.append(Paragraph(
                f'<b>{j["date"].strftime("%d/%m")}</b><br/><font color="{couleur}">{j["libelle"]}</font>',
                style("jour", fontSize=7.5, leading=9.5, alignment=TA_CENTER),
            ))
        par_ligne = 8
        lignes_prog = [valeurs[i:i + par_ligne] for i in range(0, len(valeurs), par_ligne)]
        lignes_prog = [l + [""] * (par_ligne - len(l)) for l in lignes_prog]
        prog = Table([[entete[0]] + [""] * (par_ligne - 1)] + lignes_prog,
                     colWidths=[UTILE / par_ligne] * par_ligne)
        prog.setStyle(TableStyle([
            ("SPAN", (0, 0), (-1, 0)),
            ("BOX", (0, 0), (-1, -1), 0.6, TRAIT),
            ("INNERGRID", (0, 1), (-1, -1), 0.4, TRAIT),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("ROUNDEDCORNERS", [6, 6, 6, 6]),
        ]))
        histoire += [prog, Spacer(1, 4 * mm)]

    # ---------- Indicateurs ----------
    remplissage = "—" if evenement.capacite is None else (
        f"{min(round(len(participations) * 100 / evenement.capacite), 100)} %" if evenement.capacite else "100 %"
    )
    kpis = [
        (str(len(participations)), "INSCRITS CONFIRMÉS", INDIGO),
        (str(nb_presents), "PRÉSENTS", VERT),
        (remplissage, "REMPLISSAGE", NUIT),
        (str(len(attente)), "EN LISTE D'ATTENTE", ORANGE),
    ]
    tuiles = [[Paragraph(f'<font color="{c.hexval().replace("0x", "#")}">{v}</font>', st_kpi),
               Spacer(1, 1 * mm), Paragraph(l, st_kpi_label)] for v, l, c in kpis]
    largeur_tuile = (UTILE - 3 * 4 * mm) / 4
    ligne_kpi = Table([[tuiles[0], "", tuiles[1], "", tuiles[2], "", tuiles[3]]],
                      colWidths=[largeur_tuile, 4 * mm] * 3 + [largeur_tuile])
    style_kpi = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                 ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]
    for col in (0, 2, 4, 6):
        style_kpi += [("BOX", (col, 0), (col, 0), 0.8, TRAIT), ("BACKGROUND", (col, 0), (col, 0), colors.white)]
    ligne_kpi.setStyle(TableStyle(style_kpi))
    histoire += [ligne_kpi, Spacer(1, 7 * mm)]

    # ---------- Tableau des participants ----------
    def titre_section(texte, couleur):
        t = Table([[Paragraph(texte, st_section)]], colWidths=[UTILE])
        t.setStyle(TableStyle([
            ("LINEBEFORE", (0, 0), (0, 0), 3, couleur),
            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        return t

    histoire.append(titre_section(f"Participants confirmés ({len(participations)})", INDIGO))
    histoire.append(Spacer(1, 3 * mm))

    colonnes = [10 * mm, 66 * mm, 30 * mm, 24 * mm, UTILE - 130 * mm]
    donnees = [[Paragraph(t, st_entete) for t in ("N°", "PARTICIPANT", "INSCRIT LE", "PRÉSENCE", "SIGNATURE")]]
    for i, p in enumerate(participations, start=1):
        u = p.utilisateur
        nom = escape(f"{u.last_name.upper()} {u.first_name}".strip() or u.email)
        presence = ('<font color="#15803D"><b>Présent</b></font>' if p.present
                    else '<font color="#9CA3AF">Non pointé</font>')
        donnees.append([
            Paragraph(str(i), style("n", fontSize=8.5, alignment=TA_CENTER, textColor=GRIS)),
            [Paragraph(nom, st_cell_b), Paragraph(escape(u.email), st_cell_mail)],
            Paragraph(_local(p.date_inscription).strftime("%d/%m/%Y<br/>%H:%M"), st_cell),
            Paragraph(presence, st_cell),
            "",
        ])
    if not participations:
        donnees.append(["", Paragraph("<i>Aucun participant confirmé.</i>", st_cell), "", "", ""])

    tableau = Table(donnees, colWidths=colonnes, repeatRows=1)
    style_tableau = [
        ("BACKGROUND", (0, 0), (-1, 0), NUIT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, 0), 6), ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
        ("TOPPADDING", (0, 1), (-1, -1), 7), ("BOTTOMPADDING", (0, 1), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 1), (-1, -1), 0.5, TRAIT),
        ("ROUNDEDCORNERS", [5, 5, 0, 0]),
    ]
    for r in range(1, len(donnees)):
        if r % 2 == 0:
            style_tableau.append(("BACKGROUND", (0, r), (-1, r), FOND))
        # Ligne de signature en pointillés dans la dernière colonne
        style_tableau.append(("LINEBELOW", (4, r), (4, r), 0.6, colors.HexColor("#C7CBD3"), 0, (1, 2)))
    tableau.setStyle(TableStyle(style_tableau))
    histoire.append(tableau)

    # ---------- Liste d'attente ----------
    if attente:
        histoire.append(Spacer(1, 8 * mm))
        lignes_attente = [[Paragraph(t, st_entete) for t in ("ORDRE", "PERSONNE", "ARRIVÉE", "ÉTAT")]]
        for i, p in enumerate(attente, start=1):
            u = p.utilisateur
            if p.statut == Participation.Statut.PROPOSEE:
                etat = (f'<font color="#15803D"><b>Place proposée</b></font><br/>'
                        f'<font color="#6B7280">à confirmer avant le {_date(p.expiration_proposition)}</font>')
            else:
                etat = '<font color="#B45309"><b>En attente</b></font>'
            lignes_attente.append([
                Paragraph(f"<b>{i}</b>", style("o", fontSize=9, alignment=TA_CENTER)),
                [Paragraph(escape(f"{u.last_name.upper()} {u.first_name}".strip() or u.email), st_cell_b),
                 Paragraph(escape(u.email), st_cell_mail)],
                Paragraph(_local(p.date_inscription).strftime("%d/%m/%Y %H:%M"), st_cell),
                Paragraph(etat, st_cell),
            ])
        t_attente = Table(lignes_attente, colWidths=[16 * mm, 72 * mm, 32 * mm, UTILE - 120 * mm], repeatRows=1)
        st_att = [
            ("BACKGROUND", (0, 0), (-1, 0), ORANGE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, TRAIT),
            ("ROUNDEDCORNERS", [5, 5, 0, 0]),
        ]
        for r in range(2, len(lignes_attente), 2):
            st_att.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#FFFBEB")))
        t_attente.setStyle(TableStyle(st_att))
        histoire.append(KeepTogether([
            titre_section(f"Liste d'attente ({len(attente)})", ORANGE),
            Spacer(1, 1.5 * mm),
            Paragraph("Ordre d'arrivée : la personne n°1 reçoit la prochaine place libérée "
                      "et dispose de 24 h pour la confirmer.", st_note),
            Spacer(1, 2.5 * mm),
            t_attente,
        ]))

    histoire += [
        Spacer(1, 8 * mm),
        Paragraph(f"Document généré automatiquement par DocHub le {genere_le}. "
                  "Seules les inscriptions confirmées figurent dans la liste d'émargement.", st_note),
    ]

    tampon = io.BytesIO()
    doc = SimpleDocTemplate(
        tampon, pagesize=A4, leftMargin=MARGE, rightMargin=MARGE,
        topMargin=27 * mm, bottomMargin=19 * mm,
        title=f"Participants - {evenement.titre}", author="DocHub", subject="Feuille d'émargement",
    )
    doc.build(histoire, canvasmaker=CanvasNumerote)
    return tampon.getvalue()