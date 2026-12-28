"""US-54 : export d'un rapport en CSV et en PDF, uniquement à partir des chiffres enregistrés dans le rapport."""
import csv
from datetime import date
from io import BytesIO
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone

from .services import comparaison, tickets_a_traiter


def vide(valeur):
    """None -> cellule vide (pas « None » dans Excel)."""
    return "" if valeur is None else valeur


def cellule(valeur):
    """Neutralise les formules dans un CSV ouvert avec Excel (injection CSV)."""
    if isinstance(valeur, str) and valeur[:1] in ("=", "+", "-", "@"):
        return "'" + valeur
    return valeur


def _reponse(rapport, type_, extension):
    response = HttpResponse(content_type=type_)
    nom = f"rapport_{rapport.pk}_{rapport.date_debut:%Y-%m-%d}_{rapport.date_fin:%Y-%m-%d}.{extension}"
    response["Content-Disposition"] = f'attachment; filename="{nom}"'
    return response


def exporter_csv(rapport):
    """Une ligne par chiffre et des colonnes fixes : utilisable directement dans un tableau croisé."""
    d = rapport.donnees
    response = _reponse(rapport, "text/csv; charset=utf-8", "csv")
    response.write("\ufeff")  # BOM : accents corrects dans Excel
    w = csv.writer(response, delimiter=";")
    w.writerow(["Rubrique", "Libellé", "Valeur", "Période précédente", "Évolution (%)"])
    for libelle, valeur in (("Titre", cellule(rapport.titre)), ("Début de période", f"{rapport.date_debut:%d/%m/%Y}"),
                            ("Fin de période", f"{rapport.date_fin:%d/%m/%Y}"),
                            ("Chiffres calculés le", f"{rapport.calcule_le:%d/%m/%Y %H:%M}")):
        w.writerow(["Rapport", libelle, valeur, "", ""])
    if d["debut_journal"]:
        w.writerow(["Rapport", "Activité mesurée depuis le", f"{date.fromisoformat(d['debut_journal']):%d/%m/%Y}", "", ""])
    if comparaison(d)["incomplete"]:
        w.writerow(["Rapport", "Dernière journée", comparaison(d)["incomplete"], "", ""])
    for c in d["compteurs"]:
        w.writerow(["Chiffres clés de la plateforme", c["libelle"], c["valeur"], "", ""])
    for i in d["indicateurs"]:
        w.writerow(["Indicateurs de la période", i["libelle"], i["valeur"], vide(i["precedent"]), vide(i["variation"])])
    w.writerow(["Indicateurs de la période", "Taux de traitement des tickets (%)", vide(d["taux_traitement"]), "", ""])
    for a in rapport.actions:
        w.writerow(["Actions recommandées", a["titre"], a["nombre"], "", ""])
    return response


COULEURS = {"utilisateurs": "#2338A8", "documents": "#1F7A78", "actualites": "#B9781A", "evenements": "#5B3B8C",
            "tickets_a_traiter": "#A3302A", "connexions": "#2338A8", "telechargements": "#1F7A78", "lectures": "#B9781A"}
COULEURS_PRIORITE = {"Élevée": "#A3302A", "Moyenne": "#8A5A12", "Faible": "#453D33"}


AIDE = [
    ("Chiffres clés", "totaux de toute la plateforme au moment du calcul, et non sur la seule période du rapport."),
    ("Utilisateurs actifs", "comptes différents avec au moins une connexion, un téléchargement ou une lecture d'actualité pendant la période."),
    ("Tickets traités", "tickets créés pendant la période et déjà résolus ou fermés au moment du calcul."),
    ("Évolution", "écart avec la période précédente, de même durée. Une hausse n'est pas forcément bonne, ni une baisse mauvaise."),
]


def _texte(valeur):
    # shortcut: polices PDF standard, donc alphabet latin seulement ; intégrer une police TTF si des titres sont en arabe
    return escape(str(valeur).encode("cp1252", "replace").decode("cp1252")).replace("\n", "<br/>").replace(" %", "\u00a0%")


def _evolution(i):
    if i["variation"] is None:
        return "partait de 0" if i["precedent"] == 0 else "non comparé"
    return f"+{i['variation']} %" if i["variation"] > 0 else f"{i['variation']} %"


def _barres(indicateurs, largeur):
    """Barres de la période et de la période précédente, sur la même échelle."""
    from reportlab.graphics.shapes import Drawing, Rect, String
    from reportlab.lib.colors import HexColor

    gauche, pas = 150, 30
    echelle = (largeur - gauche - 40) / max([1] + [v for i in indicateurs for v in (i["valeur"], i["precedent"])])
    dessin = Drawing(largeur, pas * len(indicateurs))
    for n, i in enumerate(indicateurs):
        y = pas * (len(indicateurs) - n - 1)
        dessin.add(String(0, y + 11, i["libelle"], fontName="Helvetica", fontSize=9, fillColor=HexColor("#1E1B16")))
        for dy, valeur, couleur in ((14, i["valeur"], COULEURS[i["cle"]]), (3, i["precedent"], "#D3C7B2")):
            dessin.add(Rect(gauche, y + dy, valeur * echelle, 8, fillColor=HexColor(couleur), strokeColor=None))
            dessin.add(String(gauche + valeur * echelle + 5, y + dy + 1, str(valeur), fontName="Helvetica", fontSize=8,
                              fillColor=HexColor("#3A342B")))
    return dessin


def _pastille(n):
    """Rang dans un cercle, comme sur la fiche : « 2. 2 événements » se lisait mal."""
    from reportlab.graphics.shapes import Circle, Drawing, String
    from reportlab.lib.colors import HexColor

    encre = HexColor("#1E1B16")
    dessin = Drawing(18, 18)
    dessin.add(Circle(9, 9, 8, fillColor=None, strokeColor=encre, strokeWidth=0.9))
    dessin.add(String(9, 6, str(n), fontName="Helvetica-Bold", fontSize=8.5, fillColor=encre, textAnchor="middle"))
    return dessin


def exporter_pdf(rapport):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    d = rapport.donnees
    marge = 17 * mm
    utile = A4[0] - 2 * marge - 12  # marge intérieure du cadre reportlab
    encre, muet, ligne, bleu = (colors.HexColor(c) for c in ("#1E1B16", "#453D33", "#D3C7B2", "#2338A8"))

    def style(nom, **options):
        return ParagraphStyle(nom, **{"fontName": "Helvetica", "fontSize": 9.5, "leading": 13, "textColor": encre, **options})

    normal, discret = style("normal"), style("discret", fontSize=9, leading=12, textColor=muet)
    section = style("section", fontName="Times-Bold", fontSize=14, leading=17, spaceBefore=13, spaceAfter=6)
    droite, gras_droite = style("droite", alignment=TA_RIGHT), style("gd", alignment=TA_RIGHT, fontName="Helvetica-Bold")
    entete, entete_droite = style("entete", fontSize=8.5, leading=11, textColor=muet), style("ed", fontSize=8.5, leading=11, textColor=muet, alignment=TA_RIGHT)

    contenu = [
        Paragraph("Insight Hub · Rapport statistique", discret),
        Paragraph(_texte(rapport.titre), style("titre", fontName="Times-Bold", fontSize=22, leading=27)),
        Paragraph(f"Du {rapport.date_debut:%d/%m/%Y} au {rapport.date_fin:%d/%m/%Y} · chiffres calculés le "
                  f"{rapport.calcule_le:%d/%m/%Y à %H:%M}", normal),
    ]
    if rapport.description:
        contenu += [Spacer(1, 4), Paragraph(_texte(rapport.description), discret)]

    if rapport.resume:
        mention = f"Rédigé avec l'aide de l'IA, validé par un administrateur le {timezone.localtime(rapport.resume_valide_le):%d/%m/%Y}"
        if rapport.resume_a_revoir:
            mention += ". Les chiffres ont été recalculés depuis : résumé à revoir"
        contenu += [Paragraph("Résumé", section), Paragraph(_texte(rapport.resume), normal), Spacer(1, 3),
                    Paragraph(mention + ".", discret)]

    cartes = Table([[[Paragraph(str(c["valeur"]), style("v", fontName="Times-Bold", fontSize=19, leading=23)),
                      Paragraph(c["libelle"], discret)] for c in d["compteurs"]]], colWidths=[utile / 5] * 5)
    cartes.setStyle(TableStyle(
        [("BOX", (0, 0), (-1, -1), 0.6, ligne), ("INNERGRID", (0, 0), (-1, -1), 0.6, ligne), ("VALIGN", (0, 0), (-1, -1), "TOP")]
        + [("LINEABOVE", (n, 0), (n, 0), 2.5, colors.HexColor(COULEURS[c["cle"]])) for n, c in enumerate(d["compteurs"])]))
    contenu.append(KeepTogether([Paragraph("Chiffres clés de la plateforme", section), cartes, Spacer(1, 3),
                                 Paragraph(f"Totaux au {rapport.calcule_le:%d/%m/%Y à %H:%M}, toutes périodes confondues.", discret)]))

    c = comparaison(d)
    lignes = [[Paragraph("<b>Indicateur</b>", entete)] + [Paragraph(t, entete_droite) for t in (
        f"<b>Période actuelle</b><br/>{c['periode']}", f"<b>Période précédente</b><br/>{c['avant']}", "<b>Évolution</b>")]]
    for i in d["indicateurs"]:
        valeur = str(i["valeur"])
        if i["cle"] == "tickets_traites" and d["taux_traitement"] is not None:
            valeur += f" ({d['taux_traitement']} %)"
        lignes.append([Paragraph(i["libelle"], normal), Paragraph(valeur, gras_droite),
                       Paragraph(str(vide(i["precedent"])), droite), Paragraph(_evolution(i), droite)])
    tableau = Table(lignes, colWidths=[utile * 0.42, utile * 0.2, utile * 0.22, utile * 0.16])
    tableau.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.5, ligne), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    t = tickets_a_traiter(d)
    notes = f"Tickets à traiter : {t['periode']} créé{'s' if t['periode'] > 1 else ''} sur la période, {t['total']} au total."
    if not d["debut_journal"]:
        notes += " Aucune activité n'a encore été enregistrée."
    elif d["debut_journal"] > d["debut"]:
        notes += f" L'activité n'est mesurée que depuis le {date.fromisoformat(d['debut_journal']):%d/%m/%Y}."
    contenu.append(KeepTogether([Paragraph("Évolution sur la période", section), Paragraph(c["phrase"] + (f" <b>{c['incomplete']}</b>" if c["incomplete"] else ""), discret),
                                 Spacer(1, 3), tableau,
                                 Spacer(1, 3), Paragraph(notes, discret)]))

    comparables = [i for i in d["indicateurs"] if i["cle"] in ("connexions", "telechargements", "lectures") and i["precedent"] is not None]
    if any(i["valeur"] or i["precedent"] for i in comparables):
        contenu.append(KeepTogether([Paragraph("Comparaison en graphique", section), _barres(comparables, utile),
                                     Paragraph(f"En couleur : période actuelle ({c['periode']}). En beige : période précédente ({c['avant']}).", discret)]))

    bloc_actions = [Paragraph("Actions recommandées", section)]
    if rapport.priorites and rapport.actions:
        bloc_actions += [Paragraph("Ordre et priorités suggérés par l'IA. Les actions et leurs nombres viennent du calcul.", discret), Spacer(1, 4)]
    elif rapport.actions:
        bloc_actions += [Paragraph("Détectées par le calcul. Priorité élevée si un utilisateur attend, moyenne si une date approche, faible sinon.",
                                   discret), Spacer(1, 4)]
    lignes = []
    for n, a in enumerate(rapport.actions, 1):
        titre = (f"<b>{_texte(a['titre'])}</b> <font size='9.5' color='{COULEURS_PRIORITE[a['priorite']]}'>"
                 f"· priorité {a['priorite'].lower()}</font>")
        details = [("Constat", a["constat"]), ("Action", a["action"]), ("Objectif", a["objectif"])]
        if a["elements"]:
            reste = a["nombre"] - len(a["elements"])
            details.append(("Concernés", ", ".join(e["titre"] for e in a["elements"])
                            + (f" et {reste} autre{'s' if reste > 1 else ''}" if reste else "")))
        fiche = Table([[Paragraph(f"<b>{nom}</b>", normal), Paragraph(_texte(texte), normal)] for nom, texte in details],
                      colWidths=[62, utile - 28 - 12 - 62])
        fiche.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]))
        lignes.append([_pastille(n), [Paragraph(titre, style("ta", fontSize=11.5, leading=15)), Spacer(1, 4), fiche]])
    if lignes:
        tableau = Table(lignes, colWidths=[28, utile - 28])
        tableau.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (0, -1), 0),
                                     ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
                                     ("LINEBELOW", (0, 0), (-1, -2), 0.5, ligne)]))
        bloc_actions.append(tableau)
    else:
        bloc_actions.append(Paragraph("Aucune action nécessaire : rien à signaler sur cette période.", normal))
    contenu.append(KeepTogether(bloc_actions))  # jamais coupées entre deux pages
    contenu.append(KeepTogether([Paragraph("Comment lire ce rapport", section)] + [Paragraph(f"<b>{nom}</b> : {texte}", style("aide", spaceAfter=4))
                                                                                  for nom, texte in AIDE]))

    def pied(canvas, doc):
        canvas.setStrokeColor(bleu)
        canvas.setLineWidth(2)
        canvas.line(marge, A4[1] - 11 * mm, A4[0] - marge, A4[1] - 11 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(muet)
        canvas.drawString(marge, 10 * mm, "Insight Hub · Module Statistiques")
        canvas.drawRightString(A4[0] - marge, 10 * mm, f"Page {doc.page}")

    tampon = BytesIO()
    SimpleDocTemplate(tampon, pagesize=A4, leftMargin=marge, rightMargin=marge, topMargin=16 * mm, bottomMargin=18 * mm,
                      title=rapport.titre, author="Insight Hub").build(contenu, onFirstPage=pied, onLaterPages=pied)
    response = _reponse(rapport, "application/pdf", "pdf")
    response.write(tampon.getvalue())
    return response
