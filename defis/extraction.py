import io
import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from urllib.parse import quote, urlsplit

from bs4 import BeautifulSoup
from lxml import etree

from profils.extraction import ExtractionErreur, _ocr

from . import web

PAGES_MAX = 300
PAGES_OCR_MAX = 20
CARACTERES_MAX = 400_000
LONGUEUR_PASSAGE = 900
TEXTE_PAGE_MIN = 25
TEXTE_SITE_MIN = 300
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


class Illisible(Exception):
    pass


class Resultat:
    def __init__(self, extraits, message="", partiel=False, titre=""):
        self.extraits = extraits
        self.message = message
        self.partiel = partiel
        self.titre = titre


def nettoyer(texte):
    texte = "".join(c for c in (texte or "") if c in "\n\t" or ord(c) >= 32)
    texte = re.sub(r"[ \t\xa0]+", " ", texte.replace("\r\n", "\n").replace("\r", "\n"))
    texte = re.sub(r"(\w)-\n(\w)", r"\1\2", texte)
    return re.sub(r"\n\s*\n+", "\n\n", texte).strip()


def _couper(texte):
    if len(texte) <= LONGUEUR_PASSAGE:
        return [texte]
    morceaux, courant = [], ""
    for phrase in re.split(r"(?<=[.!?;:])\s+|\n+", texte):
        while len(phrase) > LONGUEUR_PASSAGE:
            coupe = phrase.rfind(" ", 0, LONGUEUR_PASSAGE)
            coupe = coupe if coupe > 0 else LONGUEUR_PASSAGE
            if courant:
                morceaux.append(courant)
                courant = ""
            morceaux.append(phrase[:coupe].strip())
            phrase = phrase[coupe:].strip()
        if courant and len(courant) + len(phrase) + 1 > LONGUEUR_PASSAGE:
            morceaux.append(courant)
            courant = phrase
        else:
            courant = f"{courant} {phrase}".strip()
    if courant:
        morceaux.append(courant)
    return morceaux


def passages(sections):
    resultat, total = [], 0
    for repere, texte in sections:
        texte = nettoyer(texte)
        if len(re.sub(r"\W", "", texte)) < 3:
            continue
        for morceau in _couper(texte):
            if total + len(morceau) > CARACTERES_MAX:
                return resultat, True
            total += len(morceau)
            resultat.append((repere[:120], morceau))
    return resultat, False


def _xml(contenu):
    return etree.fromstring(contenu, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False))


ACCENTS = {"´": "\u0301", "`": "\u0300", "ˆ": "\u0302", "¨": "\u0308", "˜": "\u0303", "¸": "\u0327"}


def _recomposer(trouve):
    lettre = "i" if trouve[2] == "ı" else trouve[2]
    compose = unicodedata.normalize("NFC", lettre + ACCENTS[trouve[1]])
    return compose if len(compose) == 1 else trouve[0]


def reparer_accents(textes):
    decomposes = any(re.search(r"[´ˆ¸][A-Za-zı]", t) for t in textes)
    textes = [re.sub("[ﬀ-ﬆ]", lambda m: unicodedata.normalize("NFKC", m[0]), t) for t in textes]
    return [re.sub(r"([´`ˆ¨˜¸])([A-Za-zı])", _recomposer, t) for t in textes] if decomposes else textes


def _pdf(contenu):
    from pypdf import PdfReader

    try:
        lecteur = PdfReader(io.BytesIO(contenu))
        if lecteur.is_encrypted and not lecteur.decrypt(""):
            raise Illisible("Ce PDF est protégé par un mot de passe.")
        total = len(lecteur.pages)
        textes = []
        for page in lecteur.pages[:PAGES_MAX]:
            try:
                textes.append(page.extract_text() or "")
            except Exception:
                textes.append("")
    except Illisible:
        raise
    except Exception as exc:
        raise Illisible("Ce PDF est illisible ou endommagé.") from exc
    vides = [i for i, t in enumerate(textes) if len(re.sub(r"\s", "", t)) < TEXTE_PAGE_MIN]
    lues, erreur = _ocr_pages(contenu, vides[:PAGES_OCR_MAX])
    for index, texte in lues.items():
        if len(texte) > len(textes[index]):
            textes[index] = texte
    textes = reparer_accents(textes)
    remarques = []
    non_lues = len(vides) - len(lues)
    if non_lues:
        remarques.append(f"{non_lues} page{'s' if non_lues > 1 else ''} sans texte non lue{'s' if non_lues > 1 else ''}"
                         + (f" ({erreur})" if erreur else ""))
    if total > PAGES_MAX:
        remarques.append(f"seules les {PAGES_MAX} premières pages ont été lues")
    return [(f"Page {i + 1}", t) for i, t in enumerate(textes)], remarques


def _ocr_pages(contenu, indices):
    if not indices:
        return {}, ""
    lues = {}
    try:
        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(contenu)
    except Exception:
        return {}, "lecture d'image indisponible"
    try:
        for index in indices:
            lues[index] = _ocr(document[index].render(scale=2.5).to_pil())
    except ExtractionErreur:
        return lues, "lecture d'image indisponible"
    except Exception:
        return lues, "lecture d'image interrompue"
    finally:
        document.close()
    return lues, ""


def _docx(contenu):
    try:
        with zipfile.ZipFile(io.BytesIO(contenu)) as archive:
            racine = _xml(archive.read("word/document.xml"))
    except Exception as exc:
        raise Illisible("Ce document Word est illisible ou endommagé.") from exc
    corps = racine.find(f"{W}body")
    sections, titre, lignes, numero = [], "", [], 1
    for bloc in corps if corps is not None else []:
        if bloc.tag == f"{W}tbl":
            for rangee in bloc.iter(f"{W}tr"):
                cellules = ["".join(t.text or "" for t in c.iter(f"{W}t")) for c in rangee.iter(f"{W}tc")]
                lignes.append(" | ".join(c for c in cellules if c.strip()))
            continue
        texte = "".join(
            (n.text or "") if n.tag == f"{W}t" else "\n" if n.tag == f"{W}br" else " " if n.tag == f"{W}tab" else ""
            for n in bloc.iter()
        ).strip()
        if not texte:
            continue
        style = bloc.find(f"{W}pPr/{W}pStyle")
        nom = (style.get(f"{W}val") or "").lower() if style is not None else ""
        if nom.startswith(("heading", "titre", "title")):
            sections.append((titre or f"Section {numero}", "\n".join(lignes)))
            titre, lignes, numero = texte[:100], [texte], numero + 1
        else:
            lignes.append(texte)
    sections.append((titre or f"Section {numero}", "\n".join(lignes)))
    return sections, []


def _pptx(contenu):
    try:
        with zipfile.ZipFile(io.BytesIO(contenu)) as archive:
            noms = set(archive.namelist())
            presentation = _xml(archive.read("ppt/presentation.xml"))
            liens = {
                r.get("Id"): r.get("Target") for r in _xml(archive.read("ppt/_rels/presentation.xml.rels"))
            }
            ordre = [liens.get(s.get(f"{R}id"), "") for s in presentation.iter(f"{P}sldId")]
            sections = []
            for numero, cible in enumerate(ordre, start=1):
                chemin = cible.lstrip("/") if cible.startswith("/") else f"ppt/{cible}"
                if chemin not in noms:
                    continue
                lignes = _paragraphes(archive.read(chemin))
                relations = chemin.replace("slides/", "slides/_rels/") + ".rels"
                if relations in noms:
                    for r in _xml(archive.read(relations)):
                        if (r.get("Type") or "").endswith("/notesSlide"):
                            notes = "ppt/" + (r.get("Target") or "").replace("../", "")
                            if notes in noms:
                                lignes += _paragraphes(archive.read(notes))
                sections.append((f"Diapositive {numero}", "\n".join(lignes)))
    except Exception as exc:
        raise Illisible("Cette présentation est illisible ou endommagée.") from exc
    return sections, []


def _paragraphes(contenu):
    lignes = []
    for paragraphe in _xml(contenu).iter(f"{A}p"):
        texte = "".join(t.text or "" for t in paragraphe.iter(f"{A}t")).strip()
        if texte and not texte.isdigit():
            lignes.append(texte)
    return lignes


def _ancien_office(contenu, extension):
    outil = {"doc": "catdoc", "ppt": "catppt"}[extension]
    nouveau = {"doc": "DOCX", "ppt": "PPTX"}[extension]
    if shutil.which(outil) is None:
        raise Illisible(f"Le format .{extension} n'est pas lisible sur ce serveur : enregistrez le fichier en {nouveau} ou en PDF.")
    with tempfile.NamedTemporaryFile(suffix=f".{extension}") as fichier:
        fichier.write(contenu)
        fichier.flush()
        try:
            sortie = subprocess.run(
                [outil, "-d", "utf-8", fichier.name], capture_output=True, timeout=60, check=True,
            ).stdout.decode("utf-8", "replace")
        except (subprocess.SubprocessError, OSError) as exc:
            raise Illisible(f"Lecture impossible : enregistrez le fichier en {nouveau} ou en PDF.") from exc
    if extension == "ppt":
        return [(f"Diapositive {i}", t) for i, t in enumerate(sortie.split("\f"), start=1)], []
    return [("Document", sortie)], []


def decoder(contenu):
    for encodage in ("utf-8-sig", "utf-16" if contenu[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252"):
        try:
            return contenu.decode(encodage)
        except UnicodeDecodeError:
            continue
    return contenu.decode("latin-1")


def _texte(contenu):
    lignes = decoder(contenu).splitlines()
    return [
        (f"Lignes {i + 1} à {min(i + 40, len(lignes))}", "\n".join(lignes[i:i + 40])) for i in range(0, len(lignes), 40)
    ], []


def lire_document(contenu, extension):
    if extension in ("doc", "ppt"):
        sections, remarques = _ancien_office(contenu, extension)
    else:
        sections, remarques = {"pdf": _pdf, "docx": _docx, "pptx": _pptx, "txt": _texte}[extension](contenu)
    extraits, tronque = passages(sections)
    if tronque:
        remarques.append("le document est trop long, seul le début a été gardé")
    if not extraits:
        raise Illisible("Aucun texte lisible dans ce document." + (f" {remarques[0].capitalize()}." if remarques else ""))
    message = "; ".join(remarques)
    return Resultat(extraits, message[:1].upper() + message[1:] + "." if message else "", bool(remarques))


def _meta(soupe, *noms):
    for nom in noms:
        balise = soupe.find("meta", attrs={"property": nom}) or soupe.find("meta", attrs={"name": nom})
        if balise and (balise.get("content") or "").strip():
            return nettoyer(balise["content"])
    return ""


def _sections_html(soupe):
    for balise in soupe(["script", "style", "noscript", "template", "nav", "footer", "aside", "form", "svg", "button"]):
        balise.decompose()
    racine = soupe.find("article") or soupe.find("main") or soupe.body or soupe
    sections, repere, lignes = [], "Page web", []
    for bloc in racine.find_all(["h1", "h2", "h3", "p", "li", "pre", "td", "blockquote", "dd", "dt"]):
        if bloc.find_parent(["p", "li", "pre", "td", "blockquote", "dd"]):
            continue
        texte = nettoyer(bloc.get_text(" "))
        if not texte:
            continue
        if bloc.name in ("h1", "h2", "h3"):
            sections.append((repere, "\n".join(lignes)))
            repere, lignes = texte[:100], [texte]
        else:
            lignes.append(texte)
    sections.append((repere, "\n".join(lignes)))
    if sum(len(t) for _, t in sections) < TEXTE_SITE_MIN:
        sections = [("Page web", racine.get_text("\n"))]
    return sections


def _oembed(service, url):
    page = web.telecharger(f"{service}{quote(url, safe='')}", robots=False)
    try:
        donnees = json.loads(page["contenu"])
        return donnees if isinstance(donnees, dict) else {}
    except ValueError:
        return {}


SERVICES_VIDEO = {
    "youtube.com": "https://www.youtube.com/oembed?format=json&url=",
    "youtu.be": "https://www.youtube.com/oembed?format=json&url=",
    "vimeo.com": "https://vimeo.com/api/oembed.json?url=",
}


def _hote(url):
    return (urlsplit(url).hostname or "").removeprefix("www.").removeprefix("m.").lower()


def _domaine(url, *domaines):
    hote = _hote(url)
    return any(hote == d or hote.endswith("." + d) for d in domaines)


def type_du_lien(url):
    chemin = urlsplit(url).path.lower()
    if _domaine(url, "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "loom.com"):
        return "VIDEO"
    if _domaine(url, "canva.com", "prezi.com", "slideshare.net", "genially.com", "pitch.com", "slides.com") or (
        _domaine(url, "docs.google.com") and chemin.startswith("/presentation")
    ):
        return "PRESENTATION"
    if _domaine(url, "github.com", "gitlab.com", "bitbucket.org", "play.google.com", "apps.apple.com", "apps.microsoft.com"):
        return "APPLICATION"
    if _hote(url).startswith(("docs.", "doc.", "developer.", "wiki.")) or _domaine(url, "readthedocs.io") or re.search(
        r"/(docs?|documentation|manual|reference|wiki)(/|$)", chemin
    ):
        return "DOCUMENTATION"
    if chemin.endswith(".pdf"):
        return "DOCUMENT"
    return "SITE"


def _video(url):
    service = next((s for d, s in SERVICES_VIDEO.items() if _domaine(url, d)), None)
    if service is None:
        return _page(url, video=True)
    donnees = _oembed(service, url)
    titre = nettoyer(str(donnees.get("title") or ""))
    if not titre:
        raise web.AccesRefuse("Vidéo privée ou introuvable.")
    lignes = [titre]
    if donnees.get("author_name"):
        lignes.append(f"Chaîne : {donnees['author_name']}")
    if donnees.get("description"):
        lignes.append(str(donnees["description"]))
    extraits, _ = passages([("Titre et description de la vidéo", "\n".join(lignes))])
    return Resultat(extraits, "Vidéo non analysée : seuls son titre et sa description ont été lus. Ajoutez une transcription.",
                    True, titre)


def _page(url, video=False):
    page = web.telecharger(url)
    if page["type"] == "application/pdf":
        return lire_document(page["contenu"], "pdf")
    if page["type"] in ("text/plain", "text/markdown", "application/json"):
        return lire_document(page["contenu"], "txt")
    entete = re.search(r"charset=[\"']?([\w-]+)", page["entete"], re.I)
    try:
        soupe = BeautifulSoup(page["contenu"], "html.parser", from_encoding=entete.group(1) if entete else None)
    except LookupError:
        soupe = BeautifulSoup(page["contenu"], "html.parser")
    titre = _meta(soupe, "og:title", "twitter:title") or nettoyer(soupe.title.get_text() if soupe.title else "")
    description = _meta(soupe, "og:description", "description", "twitter:description")
    presentation = type_du_lien(url) == "PRESENTATION"
    if soupe.find("input", attrs={"type": "password"}) and not description:
        raise web.AccesRefuse("Cette page demande une connexion.")
    sections = [] if video else _sections_html(soupe)
    longueur = sum(len(nettoyer(t)) for _, t in sections)
    if video or longueur < TEXTE_SITE_MIN:
        extraits, _ = passages([("Titre et description de la page", "\n".join(filter(None, [titre, description])))]
                               + (sections if longueur else []))
        if not extraits:
            raise web.AccesRefuse(
                "Contenu de la présentation inaccessible : téléversez un export PDF ou PPTX." if presentation
                else "Aucun texte lisible sur cette page."
            )
        if video:
            message = "Vidéo non analysée : seuls son titre et sa description ont été lus. Ajoutez une transcription."
        elif presentation:
            message = "Contenu de la présentation inaccessible : seuls son titre et sa description ont été lus. Téléversez un export PDF ou PPTX."
        else:
            message = "Très peu de texte lisible sur cette page."
        return Resultat(extraits, message, True, titre)
    extraits, tronque = passages(sections)
    return Resultat(extraits, "La page est trop longue, seul le début a été gardé." if tronque else "", tronque, titre)


def lire_lien(url, type_ressource):
    return _video(url) if "VIDEO" in (type_ressource, type_du_lien(url)) else _page(url)
