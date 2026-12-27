import hashlib
import io
import logging
import re
import shutil
import subprocess
import zipfile
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from . import extraction, taches, web
from .models import ExtraitRessource, Ressource

logger = logging.getLogger(__name__)
A = Ressource.Analyse

MIMES = {
    "pdf": "application/pdf",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "txt": "text/plain",
}
ACCEPT = ",".join(f".{e}" for e in MIMES)
PIECES = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml"}
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
TAILLE_DECOMPRESSEE_MAX = 300 * 1024 * 1024
RESSOURCES_MAX = 40
AJOUTS_MAX = 10
DUREE_ATTENTE = timedelta(hours=24)


class RessourceInvalide(Exception):
    pass


def _nom_propre(nom):
    nom = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]+", "", re.split(r"[\\/]", nom or "")[-1]).strip(" .")
    return nom[-200:] or "document"


def _contenu_reel(contenu, extension):
    if extension == "pdf":
        return b"%PDF-" in contenu[:1024]
    if extension in ("doc", "ppt"):
        return contenu.startswith(OLE)
    if extension == "txt":
        if b"\x00" in contenu[:8192] and contenu[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            return False
        return not contenu.startswith((b"%PDF-", b"PK\x03\x04", b"MZ", b"\x7fELF", OLE))
    try:
        with zipfile.ZipFile(io.BytesIO(contenu)) as archive:
            infos = archive.infolist()
            if sum(i.file_size for i in infos) > TAILLE_DECOMPRESSEE_MAX or len(infos) > 10000:
                raise RessourceInvalide("Ce fichier contient trop de données compressées.")
            noms = {i.filename for i in infos}
            return "[Content_Types].xml" in noms and PIECES[extension] in noms and not any(
                n.lower().endswith("vbaproject.bin") for n in noms
            )
    except zipfile.BadZipFile:
        return False


def _antivirus(contenu):
    if not settings.DEFIS_ANTIVIRUS or shutil.which(settings.DEFIS_ANTIVIRUS) is None:
        return
    try:
        code = subprocess.run(
            [settings.DEFIS_ANTIVIRUS, "--no-summary", "-"], input=contenu, capture_output=True, timeout=120,
        ).returncode
    except (subprocess.SubprocessError, OSError) as exc:
        raise RessourceInvalide("La vérification antivirus a échoué.") from exc
    if code == 1:
        raise RessourceInvalide("Ce fichier a été refusé par l'antivirus.")
    if code != 0:
        raise RessourceInvalide("La vérification antivirus a échoué.")


def valider_fichier(fichier):
    nom = _nom_propre(fichier.name)
    extension = Path(nom).suffix.lower().lstrip(".")
    if extension not in MIMES:
        raise RessourceInvalide(f"« {nom} » : format refusé. Formats acceptés : PDF, DOC, DOCX, PPT, PPTX, TXT.")
    if fichier.size > settings.DEFIS_TAILLE_MAX_MO * 1024 * 1024:
        raise RessourceInvalide(f"« {nom} » dépasse {settings.DEFIS_TAILLE_MAX_MO} Mo.")
    fichier.seek(0)
    contenu = fichier.read()
    if not contenu:
        raise RessourceInvalide(f"« {nom} » est vide.")
    try:
        if not _contenu_reel(contenu, extension):
            raise RessourceInvalide(f"le contenu ne correspond pas au format {extension.upper()}.")
        _antivirus(contenu)
    except RessourceInvalide as exc:
        raise RessourceInvalide(f"« {nom} » : {str(exc)[0].lower()}{str(exc)[1:]}") from exc
    return {"nom": nom, "extension": extension, "contenu": contenu, "empreinte": hashlib.sha256(contenu).hexdigest()}


def valider_lien(url):
    url = (url or "").strip()
    if "://" not in url and re.match(r"^[\w.-]+\.\w{2,}(/|$)", url):
        url = "https://" + url
    if len(url) > 1000:
        raise RessourceInvalide("Ce lien est trop long.")
    try:
        web.verifier_url(url)
    except web.AccesRefuse as exc:
        raise RessourceInvalide(f"« {url[:80]} » : {str(exc)[0].lower()}{str(exc)[1:]}") from exc
    return url


def _au(liste, index):
    return liste[index].strip() if index < len(liste) else ""


def lire_requete(request):
    demandes, erreurs = [], []
    fichiers = request.FILES.getlist("ressource_fichier")
    titres = request.POST.getlist("ressource_fichier_titre")
    descriptions = request.POST.getlist("ressource_fichier_description")
    for index, fichier in enumerate(fichiers):
        try:
            document = valider_fichier(fichier)
        except RessourceInvalide as exc:
            erreurs.append(str(exc))
            continue
        demandes.append({
            "type": Ressource.Type.PRESENTATION if document["extension"] in ("ppt", "pptx") else Ressource.Type.DOCUMENT,
            "titre": (_au(titres, index) or Path(document["nom"]).stem)[:200],
            "description": _au(descriptions, index)[:2000], "document": document,
        })
    titres = request.POST.getlist("ressource_lien_titre")
    descriptions = request.POST.getlist("ressource_lien_description")
    types = request.POST.getlist("ressource_lien_type")
    for index, url in enumerate(request.POST.getlist("ressource_lien")):
        if not url.strip():
            continue
        try:
            url = valider_lien(url)
        except RessourceInvalide as exc:
            erreurs.append(str(exc))
            continue
        choix = _au(types, index)
        demandes.append({
            "type": choix if choix in Ressource.Type.values else extraction.type_du_lien(url),
            "titre": _au(titres, index)[:200], "description": _au(descriptions, index)[:2000], "url": url,
        })
    if len(demandes) > AJOUTS_MAX:
        return [], [f"Ajoutez {AJOUTS_MAX} ressources au maximum à la fois."]
    return demandes, erreurs


def _remplir(ressource, demande):
    if "document" in demande:
        document = demande["document"]
        ressource.nom_original = document["nom"]
        ressource.type_mime = MIMES[document["extension"]]
        ressource.taille = len(document["contenu"])
        ressource.fichier.save(document["nom"], ContentFile(document["contenu"]), save=False)
        ressource.empreinte = document["empreinte"]


def _empreinte(ressource):
    base = ressource.empreinte if ressource.fichier else f"{ressource.type}|{ressource.url}"
    return hashlib.sha256(f"{base}|{ressource.texte_fourni}".encode()).hexdigest()


def ajouter(demandes, utilisateur, evenement=None):
    creees = []
    if evenement is not None and evenement.ressources.count() + len(demandes) > RESSOURCES_MAX:
        raise RessourceInvalide(f"Un événement peut avoir {RESSOURCES_MAX} ressources au maximum.")
    for demande in demandes:
        ressource = Ressource(
            evenement=evenement, type=demande["type"], titre=demande["titre"] or demande.get("url", "")[:200],
            description=demande["description"], url=demande.get("url", ""), ajoutee_par=utilisateur,
        )
        _remplir(ressource, demande)
        ressource.save()
        creees.append(ressource)
        if evenement is not None:
            planifier(ressource)
    return creees


def en_attente(utilisateur, ids):
    ids = [int(i) for i in ids if str(i).isdigit()][:AJOUTS_MAX * 2]
    return list(Ressource.objects.filter(pk__in=ids, evenement__isnull=True, ajoutee_par=utilisateur))


def rattacher(evenement, ressources):
    for ressource in ressources:
        ressource.evenement = evenement
        ressource.save(update_fields=["evenement", "updated_at"])
        planifier(ressource)


def purger_attente():
    limite = timezone.now() - DUREE_ATTENTE
    for ressource in Ressource.objects.filter(evenement__isnull=True, created_at__lt=limite)[:50]:
        ressource.delete()


def modifier(ressource, titre, description, type_ressource, url="", texte_fourni="", fichier=None):
    ancien = None
    if fichier is not None:
        demande = {"document": valider_fichier(fichier)}
        ancien = ressource.fichier.name
        _remplir(ressource, demande)
    if ressource.url:
        ressource.url = valider_lien(url)
        ressource.texte_fourni = extraction.nettoyer(texte_fourni)[:extraction.CARACTERES_MAX]
    ressource.titre = titre
    ressource.description = description
    ressource.type = type_ressource
    ressource.save()
    if ancien:
        stockage = ressource.fichier.storage
        transaction.on_commit(lambda: stockage.delete(ancien))
    if _empreinte(ressource) != ressource.empreinte_analysee:
        planifier(ressource)
    return ressource


def planifier(ressource):
    ressource.analyse = A.ATTENTE
    ressource.message_analyse = ""
    ressource.analyse_debut = timezone.now()
    ressource.save(update_fields=["analyse", "message_analyse", "analyse_debut", "updated_at"])
    taches.lancer(analyser, ressource.pk)


def _enregistrer(pk, attendue, etat, message, extraits=None, titre=""):
    with transaction.atomic():
        ressource = next(iter(Ressource.objects.select_for_update().filter(pk=pk)), None)
        if ressource is None or _empreinte(ressource) != attendue:
            return
        ressource.extraits.all().delete()
        ExtraitRessource.objects.bulk_create([
            ExtraitRessource(ressource=ressource, ordre=i, repere=repere, texte=texte)
            for i, (repere, texte) in enumerate(extraits or [], start=1)
        ], batch_size=100)
        ressource.analyse = etat
        ressource.message_analyse = message[:500]
        ressource.empreinte_analysee = attendue if extraits else ""
        ressource.analysee_le = timezone.now()
        if titre and ressource.titre == ressource.url[:200]:
            ressource.titre = titre[:200]
        ressource.save()


def analyser(pk):
    ressource = Ressource.objects.filter(pk=pk).first()
    if ressource is None:
        return
    attendue = _empreinte(ressource)
    Ressource.objects.filter(pk=pk).update(
        analyse=A.EN_COURS, analyse_debut=timezone.now(), essais=ressource.essais + 1,
    )
    try:
        if ressource.fichier:
            with ressource.fichier.open("rb") as flux:
                resultat = extraction.lire_document(flux.read(), Path(ressource.fichier.name).suffix.lstrip("."))
        elif ressource.texte_fourni:
            extraits, tronque = extraction.passages(extraction._texte(ressource.texte_fourni.encode())[0])
            if not extraits:
                raise extraction.Illisible("La transcription ne contient pas de texte.")
            resultat = extraction.Resultat(extraits, "La transcription est trop longue." if tronque else "", tronque)
        else:
            resultat = extraction.lire_lien(ressource.url, ressource.type)
        etat = A.PARTIELLE if resultat.partiel else A.TERMINEE
        _enregistrer(pk, attendue, etat, resultat.message, resultat.extraits, resultat.titre)
    except web.AccesRefuse as exc:
        message = str(exc)
        if ressource.type == Ressource.Type.PRESENTATION and "export" not in message:
            message += " Téléversez un export PDF ou PPTX."
        _enregistrer(pk, attendue, A.INACCESSIBLE, message)
    except extraction.Illisible as exc:
        _enregistrer(pk, attendue, A.ECHEC, str(exc))
    except Exception:
        logger.exception("Analyse impossible (ressource %s).", pk)
        _enregistrer(pk, attendue, A.ECHEC, "L'analyse a échoué.")


def contexte():
    return {"types_ressource": Ressource.Type.choices, "accept_ressource": ACCEPT, "taille_max_ressource": settings.DEFIS_TAILLE_MAX_MO}
