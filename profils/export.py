import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Frame, FrameBreak, Image, KeepTogether, NextPageTemplate, PageTemplate, Paragraph,
    Spacer,
)

from .referentiel import TYPES_EXPERIENCE

NUIT = colors.HexColor("#121735")
NUIT_2 = colors.HexColor("#1B2150")
VELIN = colors.HexColor("#FBF8F1")
PAPIER = colors.HexColor("#F3EEE3")
ENCRE = colors.HexColor("#1E1B16")
MUET = colors.HexColor("#6E6559")
CACHET = colors.HexColor("#A3302A")
BLEU = colors.HexColor("#2338A8")
LAVANDE = colors.HexColor("#B9C3FF")
LIGNE = colors.HexColor("#E2D8C6")

LARGEUR, HAUTEUR = A4
BANDE = 64 * mm
MARGE = 12 * mm
TYPES = dict(TYPES_EXPERIENCE)


def _style(nom, **kw):
    base = dict(fontName="Helvetica", fontSize=9, leading=12.5, textColor=ENCRE)
    base.update(kw)
    return ParagraphStyle(nom, **base)


ST_NOM = _style("nom", fontName="Times-Bold", fontSize=21, leading=24, textColor=VELIN)
ST_TITRE = _style("titre", fontSize=9.5, leading=12.5, textColor=LAVANDE)
ST_CONTACT = _style("contact", fontName="Courier", fontSize=7.4, leading=10.5, textColor=VELIN)
ST_COTE_TITRE = _style("cote_titre", fontName="Courier-Bold", fontSize=7, leading=9, textColor=LAVANDE,
                       spaceBefore=11, spaceAfter=4)
ST_COTE = _style("cote", fontSize=8.4, leading=11.5, textColor=VELIN)
ST_SECTION = _style("section", fontName="Times-Bold", fontSize=13.5, leading=16, textColor=ENCRE, spaceBefore=10,
                    spaceAfter=5)
ST_TEXTE = _style("texte", fontSize=9, leading=13, textColor=ENCRE)
ST_ITEM = _style("item", fontName="Helvetica-Bold", fontSize=9.6, leading=12.5, textColor=ENCRE)
ST_SOUS = _style("sous", fontSize=8.6, leading=11.5, textColor=BLEU)
ST_DATE = _style("date", fontName="Courier", fontSize=7.4, leading=10, textColor=MUET)
ST_DESC = _style("desc", fontSize=8.6, leading=12, textColor=colors.HexColor("#3A342B"))


def _e(texte):
    return escape(str(texte or ""))


def periode(element):
    debut = element.get("annee_debut") or element.get("annee")
    fin = element.get("annee_fin")
    if element.get("en_cours"):
        return f"{debut} — aujourd'hui" if debut else "En cours"
    if debut and fin and fin != debut:
        return f"{debut} — {fin}"
    return str(debut or fin or "")


def chronologique(elements):
    def cle(element):
        debut = element.get("annee_debut") or element.get("annee") or 0
        return (bool(element.get("en_cours")), element.get("annee_fin") or debut, debut)

    return sorted(elements, key=cle, reverse=True)


def _photo(user):
    if not user.photo:
        return None
    try:
        from PIL import Image as PilImage, ImageDraw

        with user.photo.open("rb") as fichier:
            image = PilImage.open(fichier)
            image.load()
        image = image.convert("RGB")
        cote = min(image.size)
        gauche, haut = (image.width - cote) // 2, (image.height - cote) // 2
        image = image.crop((gauche, haut, gauche + cote, haut + cote)).resize((400, 400))
        masque = PilImage.new("L", (400, 400), 0)
        ImageDraw.Draw(masque).ellipse((0, 0, 399, 399), fill=255)
        image.putalpha(masque)
        tampon = io.BytesIO()
        image.save(tampon, format="PNG")
        tampon.seek(0)
        return Image(tampon, width=30 * mm, height=30 * mm, mask="auto")
    except Exception:
        return None


def _decor(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(VELIN)
    canvas.rect(0, 0, LARGEUR, HAUTEUR, stroke=0, fill=1)
    canvas.setFillColor(NUIT)
    canvas.rect(0, 0, BANDE, HAUTEUR, stroke=0, fill=1)
    canvas.setFillColor(CACHET)
    canvas.rect(BANDE, HAUTEUR - 2.2 * mm, LARGEUR - BANDE, 2.2 * mm, stroke=0, fill=1)
    canvas.setFillColor(MUET)
    canvas.setFont("Courier", 6.5)
    canvas.drawRightString(LARGEUR - MARGE, 8 * mm, f"Insight Hub · Fiche profil · {doc.page}")
    canvas.restoreState()


def _liste_cote(titre, valeurs):
    if not valeurs:
        return []
    return [Paragraph(_e(titre).upper(), ST_COTE_TITRE), Paragraph(" · ".join(_e(v) for v in valeurs), ST_COTE)]


def _bloc(titre, sous, date, description):
    elements = [Paragraph(_e(titre), ST_ITEM)]
    if sous:
        elements.append(Paragraph(_e(sous), ST_SOUS))
    if date:
        elements.append(Paragraph(_e(date), ST_DATE))
    if description:
        elements.append(Spacer(1, 1.5))
        elements.append(Paragraph(_e(description), ST_DESC))
    elements.append(Spacer(1, 7))
    return KeepTogether(elements)


def _section(titre):
    return [CondPageBreak(30 * mm), Paragraph(_e(titre), ST_SECTION)]


def fiche_pdf(fiche):
    user = fiche.utilisateur
    tampon = io.BytesIO()
    cadre_cote = Frame(8 * mm, 14 * mm, BANDE - 16 * mm, HAUTEUR - 28 * mm, id="cote", showBoundary=0,
                       leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    cadre_principal = Frame(BANDE + MARGE, 14 * mm, LARGEUR - BANDE - 2 * MARGE, HAUTEUR - 30 * mm, id="principal",
                            leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    cadre_suite = Frame(BANDE + MARGE, 14 * mm, LARGEUR - BANDE - 2 * MARGE, HAUTEUR - 30 * mm, id="suite",
                        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc = BaseDocTemplate(
        tampon, pagesize=A4, title=f"Fiche profil — {user.get_full_name()}", author=user.get_full_name(),
        creator="Insight Hub",
    )
    doc.addPageTemplates([
        PageTemplate(id="premiere", frames=[cadre_cote, cadre_principal], onPage=_decor),
        PageTemplate(id="suite", frames=[cadre_suite], onPage=_decor),
    ])

    cote = [NextPageTemplate("suite")]
    photo = _photo(user)
    if photo:
        photo.hAlign = "LEFT"
        cote += [photo, Spacer(1, 8)]
    cote.append(Paragraph(_e(user.get_full_name()), ST_NOM))
    if fiche.titre:
        cote += [Spacer(1, 3), Paragraph(_e(fiche.titre), ST_TITRE)]
    contacts = [user.email, fiche.telephone, fiche.ville]
    cote += [Spacer(1, 8), Paragraph("<br/>".join(_e(c) for c in contacts if c), ST_CONTACT)]
    domaines = [d for d in [fiche.domaine_principal, *fiche.domaines_secondaires] if d]
    cote += _liste_cote("Domaines", domaines)
    cote += _liste_cote("Compétences techniques", fiche.competences_techniques)
    cote += _liste_cote("Compétences personnelles", fiche.competences_personnelles)
    cote += _liste_cote("Centres d'intérêt", fiche.centres_interet)
    cote += _liste_cote("Souhaite apprendre", fiche.apprentissages)
    cote.append(FrameBreak())

    principal = []
    if fiche.resume:
        principal += _section("À propos") + [Paragraph(_e(fiche.resume), ST_TEXTE)]
    if fiche.experiences:
        principal += _section("Expériences")
        for e in chronologique(fiche.experiences):
            sous = " · ".join(x for x in [e.get("organisation"), TYPES.get(e.get("type_contrat"), "")] if x)
            principal.append(_bloc(e.get("poste"), sous, periode(e), e.get("description")))
    if fiche.formations:
        principal += _section("Parcours académique")
        for f in chronologique(fiche.formations):
            sous = " · ".join(x for x in [f.get("etablissement"), f.get("domaine")] if x)
            principal.append(_bloc(f.get("diplome"), sous, periode(f), f.get("description")))
    if fiche.projets:
        principal += _section("Projets")
        for p in chronologique(fiche.projets):
            sous = " · ".join(p.get("technologies") or [])
            description = " ".join(x for x in [p.get("description"), p.get("lien")] if x)
            principal.append(_bloc(p.get("titre"), sous, periode(p), description))
    if fiche.objectifs:
        principal += _section("Objectifs professionnels") + [Paragraph(_e(fiche.objectifs), ST_TEXTE)]
    if not principal:
        principal.append(Paragraph("Fiche à compléter.", ST_TEXTE))

    doc.build(cote + principal)
    return tampon.getvalue()


def fiche_png(fiche, pages_max=3, echelle=2):
    import pypdfium2 as pdfium
    from PIL import Image as PilImage

    document = pdfium.PdfDocument(fiche_pdf(fiche))
    try:
        images = [document[i].render(scale=echelle).to_pil().convert("RGB")
                  for i in range(min(len(document), pages_max))]
    finally:
        document.close()
    largeur = max(i.width for i in images)
    resultat = PilImage.new("RGB", (largeur, sum(i.height for i in images)), (251, 248, 241))
    y = 0
    for image in images:
        resultat.paste(image, (0, y))
        y += image.height
    tampon = io.BytesIO()
    resultat.save(tampon, format="PNG", optimize=True)
    return tampon.getvalue()
