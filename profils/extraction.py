import io
import re

from django.conf import settings

from .referentiel import COMPETENCES_PERSONNELLES, COMPETENCES_TECHNIQUES, contient, domaines_detectes, normaliser

PAGES_MAX = 4
TEXTE_MIN = 120


class ExtractionErreur(Exception):
    pass


def _ocr(image):
    try:
        import pytesseract
    except ImportError as exc:
        raise ExtractionErreur("La reconnaissance de texte (OCR) n'est pas installée sur le serveur.") from exc
    if settings.PROFIL_TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = settings.PROFIL_TESSERACT_CMD
    image = image.convert("L")
    if image.width < 1600:
        facteur = 1600 / image.width
        image = image.resize((1600, int(image.height * facteur)))
    try:
        return pytesseract.image_to_string(image, lang=settings.PROFIL_OCR_LANGUES)
    except pytesseract.TesseractNotFoundError as exc:
        raise ExtractionErreur("La reconnaissance de texte (OCR) n'est pas installée sur le serveur.") from exc
    except pytesseract.TesseractError as exc:
        raise ExtractionErreur("La reconnaissance de texte (OCR) a échoué sur ce document.") from exc


def _texte_pdf(contenu):
    from pypdf import PdfReader

    try:
        lecteur = PdfReader(io.BytesIO(contenu))
        if lecteur.is_encrypted:
            raise ExtractionErreur("Ce PDF est protégé par un mot de passe.")
        return "\n".join((page.extract_text() or "") for page in lecteur.pages[:PAGES_MAX])
    except ExtractionErreur:
        raise
    except Exception as exc:
        raise ExtractionErreur("Ce PDF est illisible ou endommagé.") from exc


def _ocr_pdf(contenu):
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ExtractionErreur("La lecture des PDF scannés n'est pas installée sur le serveur.") from exc
    try:
        document = pdfium.PdfDocument(contenu)
    except Exception as exc:
        raise ExtractionErreur("Ce PDF est illisible ou endommagé.") from exc
    try:
        textes = []
        for index in range(min(len(document), PAGES_MAX)):
            page = document[index]
            textes.append(_ocr(page.render(scale=2.5).to_pil()))
        return "\n".join(textes)
    finally:
        document.close()


def extraire_texte(contenu, format_):
    if format_ == "pdf":
        texte = _texte_pdf(contenu)
        if len(re.sub(r"\s+", "", texte)) >= TEXTE_MIN:
            return texte, "PDF"
        return _ocr_pdf(contenu), "OCR"
    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(io.BytesIO(contenu))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ExtractionErreur("Cette image est illisible ou endommagée.") from exc
    return _ocr(image), "OCR"


SECTIONS = {
    "formations": ["formation", "formations", "education", "parcours academique", "cursus", "diplomes", "etudes",
                   "formation academique", "parcours scolaire", "certifications", "certificats"],
    "experiences": ["experience", "experiences", "experience professionnelle", "experiences professionnelles",
                    "stages", "stage", "parcours professionnel", "work experience", "emplois", "professional experience"],
    "projets": ["projets", "projet", "projects", "realisations", "projets academiques", "projets personnels"],
    "competences_techniques": ["competences", "competences techniques", "skills", "technical skills", "outils",
                               "technologies", "langages", "competences informatiques", "hard skills", "logiciels"],
    "competences_personnelles": ["qualites", "soft skills", "competences personnelles", "savoir etre",
                                 "aptitudes", "atouts", "competences transversales"],
    "centres_interet": ["centres d interet", "centre d interet", "loisirs", "interets", "hobbies", "activites",
                        "vie associative", "activites extra professionnelles", "interests"],
    "objectifs": ["objectif", "objectifs", "objectif professionnel", "objectifs professionnels", "career objective"],
    "resume": ["profil", "a propos", "resume", "summary", "about", "about me", "presentation", "a propos de moi"],
    "langues": ["langues", "languages", "langue"],
}

MOTS_DIPLOME = ["licence", "master", "mastere", "ingenieur", "ingenieurie", "baccalaureat", "bac", "doctorat", "bts",
                "dut", "cycle", "prepa", "preparatoire", "certificat", "certification", "diplome", "bachelor", "mba",
                "phd", "license"]
MOTS_ETABLISSEMENT = ["universite", "university", "ecole", "school", "institut", "institute", "faculte", "iset",
                      "esprit", "ensi", "insat", "enit", "isi", "lycee", "college", "academie", "academy", "isg",
                      "ihec", "supcom", "polytech", "sesame", "tek-up"]
MOTS_TITRE = ["etudiant", "etudiante", "ingenieur", "developpeur", "developpeuse", "developer", "engineer",
              "designer", "analyste", "data", "stagiaire", "technicien", "technicienne", "consultant", "chef de projet",
              "administrateur", "architecte", "responsable", "graphiste", "full stack", "fullstack", "devops"]

ANNEE = re.compile(r"(?<!\d)(19[5-9]\d|20[0-4]\d)(?!\d)")
EN_COURS = re.compile(r"\b(aujourd'?hui|present|en cours|actuel|now|current)\b")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
TELEPHONE = re.compile(r"(\+?\d[\d .()-]{7,}\d)")
PLAGE_ANNEES = re.compile(r"^\s*(19|20)\d\d\s*[-–/ ]+\s*(19|20)\d\d\s*$")
TITRE_PROJET = re.compile(r"^[^:]{2,60}\s?:\s")
PUCE = re.compile(r"^\s*[•·▪●◦\-–*>«»+©■□➢➤✓✔]+\s*")


def _titre_section(ligne):
    propre = normaliser(ligne)
    propre = re.sub(r"[^a-z ]", " ", propre)
    propre = re.sub(r"\s+", " ", propre).strip()
    if not propre or len(propre) > 45:
        return None
    for section, titres in SECTIONS.items():
        if propre in titres:
            return section
    for section, titres in SECTIONS.items():
        for titre in titres:
            if len(titre) > 5 and propre.startswith(titre) and len(propre) <= len(titre) + 12:
                return section
    return None


def _decouper(texte):
    sections = {"entete": []}
    courante = "entete"
    for ligne in texte.splitlines():
        ligne = ligne.strip()
        if not ligne:
            continue
        section = _titre_section(ligne)
        if section:
            courante = section
            sections.setdefault(courante, [])
            continue
        sections.setdefault(courante, []).append(ligne)
    return sections


def _elements(lignes, longueur_max=50):
    resultat, vus = [], set()
    for ligne in lignes:
        ligne = PUCE.sub("", ligne)
        if ":" in ligne and len(ligne.split(":", 1)[0]) <= 30:
            ligne = ligne.split(":", 1)[1]
        for brut in re.split(r"[,;|•·/]+|\s{2,}", ligne):
            element = brut.strip(" .-–*\t")
            if 1 < len(element) <= longueur_max and element.lower() not in vus:
                vus.add(element.lower())
                resultat.append(element)
    return resultat


def _blocs(lignes, debut_bloc=None):
    blocs, courant = [], []
    for ligne in lignes:
        if courant and debut_bloc and debut_bloc(ligne):
            blocs.append(courant)
            courant = [ligne]
            continue
        nouvelle = bool(ANNEE.search(ligne)) or bool(PUCE.match(ligne) and not courant)
        if courant and ANNEE.search(ligne) and any(ANNEE.search(l) for l in courant):
            blocs.append(courant)
            courant = []
        elif courant and nouvelle and len(courant) >= 3:
            blocs.append(courant)
            courant = []
        courant.append(ligne)
    if courant:
        blocs.append(courant)
    return blocs


def _periode(bloc):
    texte = " ".join(bloc)
    annees = [int(a) for a in ANNEE.findall(texte)]
    en_cours = bool(EN_COURS.search(normaliser(texte)))
    debut = min(annees) if annees else None
    fin = None if en_cours else (max(annees) if len(annees) > 1 else None)
    return debut, fin, en_cours


def _sans_dates(ligne):
    if not ANNEE.search(ligne) and not EN_COURS.search(normaliser(ligne)):
        return re.sub(r"\s+", " ", ligne).strip()
    ligne = ANNEE.sub("", ligne)
    ligne = re.sub(r"(?i)\b(aujourd'?hui|présent|present|en cours|actuel|now|current|depuis|de|à|a|to|from)\b", " ", ligne)
    ligne = re.sub(r"(?i)\b(janv|févr|fevr|mars|avr|mai|juin|juil|août|aout|sept|oct|nov|déc|dec|jan|feb|mar|apr|"
                   r"may|jun|jul|aug|sep)[a-zéû]*\.?", " ", ligne)
    ligne = re.sub(r"[()\[\]|]", " ", ligne)
    ligne = re.sub(r"^\W+|\W+$", "", re.sub(r"\s+", " ", ligne))
    return ligne.strip()


def _formations(lignes):
    resultat = []
    for bloc in _blocs(lignes):
        debut, fin, en_cours = _periode(bloc)
        propres = [p for p in (_sans_dates(PUCE.sub("", l)) for l in bloc) if len(p) > 2]
        if not propres:
            continue
        ligne_diplome = next((p for p in propres if any(contient(normaliser(p), m) for m in MOTS_DIPLOME)), propres[0])
        diplome = ligne_diplome
        etablissement = next((p for p in propres if p != diplome
                              and any(contient(normaliser(p), m) for m in MOTS_ETABLISSEMENT)), "")
        if not etablissement:
            for separateur in (" - ", " — ", " – ", ", "):
                if separateur in diplome:
                    gauche, droite = diplome.split(separateur, 1)
                    if any(contient(normaliser(droite), m) for m in MOTS_ETABLISSEMENT):
                        diplome, etablissement = gauche.strip(), droite.strip()
                        break
        reste = [p for p in propres if p not in (ligne_diplome, diplome, etablissement)]
        resultat.append({
            "diplome": diplome[:150], "etablissement": etablissement[:150], "domaine": "",
            "annee_debut": debut, "annee_fin": fin, "en_cours": en_cours,
            "description": " ".join(reste)[:600],
        })
    return resultat[:15]


def _type_contrat(texte):
    texte = normaliser(texte)
    for mot, type_ in (("stage", "STAGE"), ("stagiaire", "STAGE"), ("intern", "STAGE"), ("alternan", "ALTERNANCE"),
                       ("freelance", "FREELANCE"), ("benevol", "BENEVOLAT"), ("volontaire", "BENEVOLAT"),
                       ("cdi", "EMPLOI"), ("cdd", "EMPLOI")):
        if mot in texte:
            return type_
    return "STAGE"


def _experiences(lignes):
    resultat = []
    for bloc in _blocs(lignes):
        debut, fin, en_cours = _periode(bloc)
        propres = [p for p in (_sans_dates(l) for l in bloc if not PUCE.match(l)) if len(p) > 2]
        puces = [x for x in (PUCE.sub("", l).strip() for l in bloc if PUCE.match(l)) if x]
        if not propres and not puces:
            continue
        entete = propres[0] if propres else puces.pop(0)
        poste, organisation = entete, ""
        for separateur in (" chez ", " at ", " @ ", " - ", " — ", " – ", " | ", ", "):
            if separateur in entete:
                poste, organisation = (x.strip() for x in entete.split(separateur, 1))
                break
        if not organisation and len(propres) > 1:
            organisation = propres[1]
            propres = propres[2:]
        else:
            propres = propres[1:]
        resultat.append({
            "poste": poste[:150], "organisation": organisation[:150], "type_contrat": _type_contrat(" ".join(bloc)),
            "annee_debut": debut, "annee_fin": fin, "en_cours": en_cours,
            "description": re.sub(r"\s+", " ", " ".join(propres + puces)).strip()[:800],
        })
    return resultat[:20]


def _technologies(texte):
    texte = normaliser(texte)
    return [c for c in COMPETENCES_TECHNIQUES if contient(texte, c)]


def _projets(lignes):
    resultat = []
    for bloc in _blocs(lignes, lambda l: bool(PUCE.match(l) or TITRE_PROJET.match(l))):
        debut, _, _ = _periode(bloc)
        propres = [_sans_dates(PUCE.sub("", l)) for l in bloc]
        propres = [p for p in propres if len(p) > 2]
        if not propres:
            continue
        titre = propres[0]
        if ":" in titre and len(titre.split(":", 1)[0]) <= 80:
            titre, suite = (x.strip() for x in titre.split(":", 1))
            propres = [titre, suite] + propres[1:]
        lien = next((m.group(0) for l in bloc for m in [re.search(r"https?://\S+", l)] if m), "")
        resultat.append({
            "titre": titre[:150], "annee": debut, "lien": lien[:300],
            "technologies": _technologies(" ".join(bloc))[:15],
            "description": " ".join(p for p in propres[1:] if p != lien)[:800],
        })
    return resultat[:20]


def analyser(texte):
    texte = texte.replace("\r", "")
    sections = _decouper(texte)
    normalise = normaliser(texte)
    entete = sections.get("entete", [])

    titre = ""
    for ligne in entete[:8]:
        n = normaliser(ligne)
        if EMAIL.search(ligne) or len(ligne) > 90:
            continue
        if any(contient(n, m) for m in MOTS_TITRE):
            titre = PUCE.sub("", ligne).strip()[:150]
            break

    telephone = ""
    for ligne in entete + sum(sections.values(), [])[:40]:
        for candidat in TELEPHONE.findall(ligne):
            chiffres = re.sub(r"\D", "", candidat)
            if 8 <= len(chiffres) <= 15 and not PLAGE_ANNEES.match(candidat):
                telephone = re.sub(r"\s+", " ", candidat).strip()[:30]
                break
        if telephone:
            break

    techniques = _elements(sections.get("competences_techniques", []), 40)
    connues = _technologies(texte)
    techniques_finales, vus = [], set()
    for element in techniques + connues:
        cle = normaliser(element)
        if cle in vus or cle in {normaliser(c) for c in COMPETENCES_PERSONNELLES}:
            continue
        vus.add(cle)
        techniques_finales.append(element)

    personnelles = _elements(sections.get("competences_personnelles", []), 40)
    personnelles += [c for c in COMPETENCES_PERSONNELLES if contient(normalise, c)
                     and normaliser(c) not in {normaliser(p) for p in personnelles}]

    domaines = domaines_detectes(texte, titre=titre)
    resume = " ".join(sections.get("resume", []))[:1200]
    objectifs = " ".join(sections.get("objectifs", []))[:1200]

    return {
        "titre": titre,
        "telephone": telephone,
        "resume": resume,
        "domaine_principal": domaines[0] if domaines else "",
        "domaines_secondaires": domaines[1:],
        "formations": _formations(sections.get("formations", [])),
        "experiences": _experiences(sections.get("experiences", [])),
        "projets": _projets(sections.get("projets", [])),
        "competences_techniques": techniques_finales[:40],
        "competences_personnelles": personnelles[:20],
        "centres_interet": _elements(sections.get("centres_interet", []), 50)[:20],
        "objectifs": objectifs,
    }


def _cle(element):
    return normaliser(" ".join(str(element.get(k) or "") for k in ("diplome", "poste", "titre")))


def fusionner(fiche, extrait):
    valeurs = {}
    for nom in ("titre", "telephone", "resume", "domaine_principal", "objectifs"):
        actuel = getattr(fiche, nom)
        valeurs[nom] = actuel if actuel.strip() else extrait.get(nom, "")
    for nom in ("domaines_secondaires", "competences_techniques", "competences_personnelles", "centres_interet"):
        actuel = list(getattr(fiche, nom))
        cles = {normaliser(v) for v in actuel}
        for valeur in extrait.get(nom, []):
            if normaliser(valeur) not in cles and normaliser(valeur) != normaliser(valeurs["domaine_principal"]):
                cles.add(normaliser(valeur))
                actuel.append(valeur)
        valeurs[nom] = actuel
    for nom in ("formations", "experiences", "projets"):
        actuel = list(getattr(fiche, nom))
        cles = {_cle(e) for e in actuel}
        for element in extrait.get(nom, []):
            if _cle(element) not in cles:
                cles.add(_cle(element))
                actuel.append(element)
        valeurs[nom] = actuel
    return valeurs
