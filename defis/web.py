import http.client
import ipaddress
import socket
import ssl
import time
import zlib
from urllib.parse import quote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

AGENT = "InsightHubBot/1.0"
DELAI = 10
DELAI_TOTAL = 25
REDIRECTIONS_MAX = 4
TAILLE_MAX = 3 * 1024 * 1024
TAILLE_MAX_PDF = 15 * 1024 * 1024
TYPES_TEXTE = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown", "application/json")
PORTS = {"http": 80, "https": 443}


class AccesRefuse(Exception):
    pass


class AdresseInterdite(AccesRefuse):
    pass


def verifier_url(url):
    try:
        morceaux = urlsplit((url or "").strip())
        port = morceaux.port
    except ValueError as exc:
        raise AdresseInterdite("Lien invalide.") from exc
    if morceaux.scheme not in PORTS:
        raise AdresseInterdite("Seuls les liens http et https sont acceptés.")
    if not morceaux.hostname or morceaux.username or morceaux.password:
        raise AdresseInterdite("Lien invalide.")
    if port not in (None, PORTS[morceaux.scheme]):
        raise AdresseInterdite("Ce port n'est pas autorisé.")
    hote = morceaux.hostname.rstrip(".").lower()
    if hote == "localhost" or hote.endswith((".localhost", ".local", ".internal", ".lan")) or (
        "." not in hote and ":" not in hote
    ):
        raise AdresseInterdite("Les adresses internes ne sont pas autorisées.")
    try:
        adresse = ipaddress.ip_address(hote)
    except ValueError:
        return morceaux
    if not _publique(adresse):
        raise AdresseInterdite("Les adresses internes ne sont pas autorisées.")
    return morceaux


def _publique(adresse):
    if adresse.version == 6:
        for integree in (adresse.ipv4_mapped, adresse.sixtofour):
            if integree is not None:
                return _publique(integree)
        if adresse.teredo is not None or adresse in ipaddress.ip_network("64:ff9b::/96"):
            return False
    return adresse.is_global and not adresse.is_multicast and not adresse.is_reserved


def resoudre(hote, port):
    try:
        infos = socket.getaddrinfo(hote, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise AccesRefuse("Site introuvable.") from exc
    adresses = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if not adresses or not all(_publique(a) for a in adresses):
        raise AdresseInterdite("Les adresses internes ne sont pas autorisées.")
    return str(adresses[0])


def _connexion(morceaux, adresse):
    port = PORTS[morceaux.scheme]
    prise = socket.create_connection((adresse, port), timeout=DELAI)
    if morceaux.scheme == "https":
        prise = ssl.create_default_context().wrap_socket(prise, server_hostname=morceaux.hostname)
    connexion = http.client.HTTPConnection(morceaux.hostname, port, timeout=DELAI)
    connexion.sock = prise
    return connexion


def _lire(reponse, limite, fin):
    morceaux, taille = [], 0
    while True:
        if time.monotonic() > fin:
            raise AccesRefuse("Le site met trop de temps à répondre.")
        bloc = reponse.read1(65536)
        if not bloc:
            break
        taille += len(bloc)
        if taille > limite:
            raise AccesRefuse("La page est trop volumineuse.")
        morceaux.append(bloc)
    corps = b"".join(morceaux)
    if (reponse.getheader("Content-Encoding") or "").lower() == "gzip":
        lecteur = zlib.decompressobj(31)
        corps = lecteur.decompress(corps, limite)
        if lecteur.unconsumed_tail:
            raise AccesRefuse("La page est trop volumineuse.")
    return corps


def _requete(url, fin):
    morceaux = verifier_url(url)
    adresse = resoudre(morceaux.hostname, PORTS[morceaux.scheme])
    chemin = quote((morceaux.path or "/") + (f"?{morceaux.query}" if morceaux.query else ""), safe="%/:=&?~+!$,;'@()*[]")
    connexion = _connexion(morceaux, adresse)
    try:
        connexion.request("GET", chemin, headers={
            "Host": morceaux.hostname.encode("idna").decode("ascii"), "User-Agent": AGENT, "Accept": "text/html,text/plain,application/pdf;q=0.8",
            "Accept-Encoding": "gzip", "Accept-Language": "fr,en;q=0.8", "Connection": "close",
        })
        reponse = connexion.getresponse()
        type_mime = (reponse.getheader("Content-Type") or "").split(";")[0].strip().lower()
        lisible = type_mime in TYPES_TEXTE or type_mime == "application/pdf"
        corps = b""
        if reponse.status == 200 and lisible:
            corps = _lire(reponse, TAILLE_MAX_PDF if type_mime == "application/pdf" else TAILLE_MAX, fin)
        return reponse.status, reponse.getheader("Location"), reponse.getheader("Content-Type") or "", type_mime, corps
    finally:
        connexion.close()


def _suivre(url, fin):
    for _ in range(REDIRECTIONS_MAX + 1):
        try:
            statut, suite, entete, type_mime, corps = _requete(url, fin)
        except AccesRefuse:
            raise
        except (OSError, http.client.HTTPException, ValueError, zlib.error) as exc:
            raise AccesRefuse("Le site ne répond pas.") from exc
        if statut in (301, 302, 303, 307, 308) and suite:
            url = urljoin(url, suite)
            continue
        return url, statut, entete, type_mime, corps
    raise AccesRefuse("Trop de redirections.")


def _autorise_robots(url, fin):
    morceaux = urlsplit(url)
    try:
        _, statut, _, _, corps = _suivre(f"{morceaux.scheme}://{morceaux.netloc}/robots.txt", fin)
    except AdresseInterdite:
        raise
    except AccesRefuse:
        return True
    if statut != 200:
        return True
    robots = RobotFileParser()
    robots.parse(corps.decode("utf-8", "replace").splitlines())
    return robots.can_fetch(AGENT, url)


def telecharger(url, robots=True):
    fin = time.monotonic() + DELAI_TOTAL
    verifier_url(url)
    if robots and not _autorise_robots(url, fin):
        raise AccesRefuse("Ce site n'autorise pas la lecture automatique.")
    adresse, statut, entete, type_mime, corps = _suivre(url, fin)
    if statut in (401, 402, 403, 407, 451):
        raise AccesRefuse("Page privée ou accès refusé.")
    if statut in (404, 410):
        raise AccesRefuse("Page introuvable.")
    if statut != 200:
        raise AccesRefuse(f"Le site a répondu avec l'erreur {statut}.")
    if type_mime not in TYPES_TEXTE and type_mime != "application/pdf":
        raise AccesRefuse("Ce lien mène à un fichier non lisible : il n'a pas été téléchargé.")
    return {"url": adresse, "type": type_mime, "entete": entete, "contenu": corps}
