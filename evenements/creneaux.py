from collections import defaultdict, namedtuple
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db.models import Count, Q
from django.db.models.functions import ExtractHour, ExtractWeekDay
from django.utils import timezone

from . import semantique
from .models import Evenement, Participation, cle_lieu
from .recherche import cle_libelle, sans_accents

Tranche = namedtuple("Tranche", "code libelle debut fin centre")
TRANCHES = [
    Tranche("MATIN", "matin", 0, 12, 10),
    Tranche("MIDI", "midi", 12, 14, 12),
    Tranche("APRES_MIDI", "après-midi", 14, 17, 14),
    Tranche("FIN_JOURNEE", "en fin d'après-midi", 17, 19, 17),
    Tranche("SOIREE", "soir", 19, 24, 19),
]
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
NB_CRENEAUX = 3
PRESENCE_NEUTRE = 0.5
SEUIL_PUBLIC = 0.3
SIMILARITE_CATEGORIE = 0.5
MEME_JOUR = 0.25


def reglage(nom):
    return settings.EVENEMENTS_CRENEAUX[nom]


def tranche_de(heure):
    return next(t for t in TRANCHES if t.debut <= heure < t.fin)


def cle_categorie(categorie, precision):
    if categorie == Evenement.Categorie.AUTRE and cle_libelle(precision):
        return f"{categorie}:{cle_libelle(precision)}"
    return categorie


class Mesure:
    def __init__(self):
        self.presents = self.inscrits = self.evenements = 0

    def ajouter(self, presents, inscrits):
        self.presents += presents
        self.inscrits += inscrits
        self.evenements += 1

    def lisser(self, reference):
        poids = reglage("lissage")
        return (self.presents + poids * reference) / (self.inscrits + poids) if self.inscrits + poids else reference


class Historique:
    def __init__(self):
        self.tout = Mesure()
        self.categories = defaultdict(Mesure)
        self.moments = defaultdict(Mesure)
        self.cellules = defaultdict(Mesure)
        self.heures = defaultdict(int)
        self.ignores = 0

    def ajouter(self, categorie, jour, heure, presents, inscrits):
        if not presents:
            self.ignores += 1
            return
        code = tranche_de(heure).code
        for mesure in (self.tout, self.categories[categorie], self.moments[jour, code],
                       self.cellules[categorie, jour, code]):
            mesure.ajouter(presents, inscrits)
        self.heures[jour, heure] += presents

    def estimer(self, categorie, jour, code):
        if not self.tout.inscrits:
            return None, "aucun", 0
        minimum = reglage("evenements_min")
        general = self.tout.presents / self.tout.inscrits
        mesure_categorie = self.categories.get(categorie, Mesure())
        moment = self.moments.get((jour, code), Mesure())
        cellule = self.cellules.get((categorie, jour, code), Mesure())
        taux_categorie, taux_moment = mesure_categorie.lisser(general), moment.lisser(general)
        reference = min(max(taux_categorie + taux_moment - general, 0.0), 1.0)
        taux = cellule.lisser(reference)
        if cellule.evenements >= minimum:
            return taux, "categorie", cellule.evenements
        if moment.evenements >= minimum:
            return taux, "moment", moment.evenements
        if mesure_categorie.evenements >= minimum:
            return taux, "categorie_seule", mesure_categorie.evenements
        return taux, "general", self.tout.evenements


def lire_historique(maintenant=None):
    maintenant = maintenant or timezone.now()
    lignes = (
        Participation.objects.filter(statut=Participation.Statut.CONFIRMEE, evenement__statut=Evenement.Statut.PUBLIE)
        .filter(Q(evenement__date_fin__lt=maintenant)
                | Q(evenement__date_fin__isnull=True, evenement__date_evenement__lt=maintenant))
        .annotate(jour=ExtractWeekDay("evenement__date_evenement"), heure=ExtractHour("evenement__date_evenement"))
        .order_by()
        .values("evenement_id", "evenement__categorie", "evenement__categorie_autre", "jour", "heure")
        .annotate(inscrits=Count("pk"), presents=Count("pk", filter=Q(present=True)))
    )
    historique = Historique()
    for l in lignes:
        historique.ajouter(
            cle_categorie(l["evenement__categorie"], l["evenement__categorie_autre"]),
            (l["jour"] + 5) % 7, l["heure"], l["presents"], l["inscrits"],
        )
    return historique


def _mots(texte):
    return {sans_accents(m)[:6] for m in semantique.termes_requete(texte)}


def _similarites(projet, evenements):
    if not evenements:
        return {}
    texte = " · ".join(m for m in (semantique.texte_evenement(projet), projet.public_cible) if m)
    espace = semantique.espace(evenements, [texte])
    public = _mots(projet.public_cible)
    categorie = cle_categorie(projet.categorie, projet.categorie_autre)
    resultat = {}
    for e in evenements:
        similarite = float(espace.vecteurs[e.pk] @ espace.textes[0])
        autre = _mots(e.public_cible)
        if public and autre:
            similarite = max(similarite, len(public & autre) / len(public | autre))
        if cle_categorie(e.categorie, e.categorie_autre) == categorie:
            similarite = max(similarite, SIMILARITE_CATEGORIE)
        if similarite >= SEUIL_PUBLIC:
            resultat[e.pk] = min(similarite, 1.0)
    return resultat


def _fin(evenement):
    return evenement.date_fin or evenement.date_evenement + Evenement.DUREE_PAR_DEFAUT


def _conflits(debut, fin, evenements, similarites):
    trouves = []
    for e in evenements:
        if e.pk not in similarites:
            continue
        commun = (min(fin, _fin(e)) - max(debut, e.date_evenement)).total_seconds()
        if commun > 0:
            part = min(commun / min((fin - debut).total_seconds(), (_fin(e) - e.date_evenement).total_seconds()), 1.0)
            part = max(part, MEME_JOUR)
        elif timezone.localtime(e.date_evenement).date() == timezone.localtime(debut).date():
            part = MEME_JOUR
        else:
            continue
        trouves.append((similarites[e.pk] * part, commun > 0, e))
    return sorted(trouves, key=lambda c: (-c[0], c[2].pk))


def debuts_possibles(du, au, duree, maintenant):
    ouverture, fermeture = reglage("heure_ouverture"), reglage("heure_fermeture")
    jour = du
    while jour <= au:
        if jour.weekday() in reglage("jours"):
            for heure in range(ouverture, min(fermeture, 24)):
                debut = timezone.make_aware(datetime.combine(jour, time(heure)))
                fin = debut + duree
                limite = timezone.make_aware(datetime.combine(fin.date(), time.min)) + timedelta(hours=fermeture)
                if (debut > maintenant and fin <= limite and fin.hour >= min(ouverture, heure)
                        and (duree >= timedelta(days=1) or fin.date() == debut.date())):
                    yield debut, fin
        jour += timedelta(days=1)


def _moment(jour, tranche):
    return f"{JOURS[jour]} {tranche.libelle}"


def _raisons(projet, creneau, historique, publics_proches):
    jour, tranche, nombre = creneau["jour"], creneau["tranche"], creneau["nb_evenements"]
    moment, categorie = _moment(jour, tranche), projet.categorie_libelle
    raisons = []
    if creneau["presence"] is None:
        raisons.append("Aucun historique de présence exploitable : classement selon les disponibilités et la concurrence.")
    elif creneau["base"] == "categorie":
        taux, moyenne = creneau["presence"], historique.categories[creneau["categorie"]].lisser(
            historique.tout.presents / historique.tout.inscrits)
        if taux > moyenne + 0.02:
            raisons.append(f"Catégorie « {categorie} » : meilleure présence que d'habitude le {moment} ({nombre} événements passés).")
        else:
            raisons.append(f"Catégorie « {categorie} » : présence observée le {moment} sur {nombre} événements passés.")
    elif creneau["base"] == "moment":
        raisons.append(f"Historique limité pour « {categorie} » : estimation d'après {nombre} événements d'autres catégories le {moment}.")
    elif creneau["base"] == "categorie_seule":
        raisons.append(f"Historique limité le {moment} : estimation d'après {nombre} événements « {categorie} » à d'autres moments.")
    else:
        raisons.append(f"Historique limité : estimation d'après la présence générale ({nombre} événement{'s' if nombre > 1 else ''}).")
    if creneau["conflits"]:
        _, simultane, evenement = creneau["conflits"][0]
        debut = timezone.localtime(evenement.date_evenement)
        quand = "En même temps que" if simultane else "Le même jour que"
        raisons.append(f"{quand} « {evenement.titre} » ({debut:%H:%M}), destiné à un public proche.")
    elif publics_proches:
        raisons.append("Évite la concurrence avec les autres événements destinés à un public similaire.")
    else:
        raisons.append("Aucun événement destiné à un public similaire sur la période.")
    return raisons


def _choisir(candidats):
    choisis = []
    for strict in (True, False):
        for c in candidats:
            if len(choisis) == NB_CRENEAUX:
                return choisis
            if any(c["debut"].date() == x["debut"].date() for x in choisis):
                continue
            if strict and any((c["jour"], c["tranche"]) == (x["jour"], x["tranche"]) for x in choisis):
                continue
            choisis.append(c)
    return choisis


def libelle_duree(duree):
    minutes = int(duree.total_seconds() // 60)
    if minutes >= 1440:
        return f"{minutes // 1440 + 1} jours"
    heures, reste = divmod(minutes, 60)
    return f"{heures} h {reste:02d}" if reste else f"{heures} h"


def suggerer(projet, duree, du, au, maintenant=None):
    maintenant = maintenant or timezone.now()
    fuseau = timezone.get_current_timezone()
    debut_periode = datetime.combine(du, time.min, tzinfo=fuseau)
    fin_periode = datetime.combine(au + timedelta(days=1), time.min, tzinfo=fuseau) + duree
    voisins = list(
        Evenement.objects.exclude(statut=Evenement.Statut.ANNULE).exclude(pk=projet.pk)
        .filter(date_evenement__lt=fin_periode)
        .filter(Q(date_fin__gt=debut_periode)
                | Q(date_fin__isnull=True, date_evenement__gt=debut_periode - Evenement.DUREE_PAR_DEFAUT))
        .order_by("date_evenement", "pk")
    )
    lieu = cle_lieu(projet.lieu) if projet.a_du_presentiel else ""
    occupations = [p for e in voisins if lieu and cle_lieu(e.lieu) == lieu for p in e.occupations()]
    publies = [e for e in voisins if e.est_publie]
    similarites = _similarites(projet, publies)
    historique = lire_historique(maintenant)
    categorie = cle_categorie(projet.categorie, projet.categorie_autre)

    candidats, occupes = [], 0
    for debut, fin in debuts_possibles(du, au, duree, maintenant):
        if any(debut < f and d < fin for d, f in occupations):
            occupes += 1
            continue
        jour, tranche = debut.weekday(), tranche_de(debut.hour)
        presence, base, nombre = historique.estimer(categorie, jour, tranche.code)
        conflits = _conflits(debut, fin, publies, similarites)
        penalite = min(sum(c[0] for c in conflits), 1.0)
        score = (reglage("poids_presence") * (PRESENCE_NEUTRE if presence is None else presence)
                 + reglage("poids_conflit") * (1 - penalite))
        candidats.append({
            "debut": debut, "fin": fin, "jour": jour, "tranche": tranche, "categorie": categorie,
            "presence": presence, "base": base, "nb_evenements": nombre,
            "conflits": conflits, "penalite": penalite, "score": score,
        })
    candidats.sort(key=lambda c: (
        -round(c["score"], 6), -historique.heures.get((c["jour"], c["debut"].hour), 0),
        abs(c["debut"].hour - c["tranche"].centre), c["debut"],
    ))
    choisis = sorted(_choisir(candidats), key=lambda c: -round(c["score"], 6))
    for c in choisis:
        c["raisons"] = _raisons(projet, c, historique, bool(similarites))
    return {"creneaux": choisis, "historique": historique, "occupes": occupes}
