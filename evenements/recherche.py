"""Recherche et filtres de la page Événements (calendrier et liste).

Paramètres d'URL (tous facultatifs, combinables) :
    q         recherche plein texte (plusieurs mots : chacun doit être trouvé)
              dans le titre, la description, le lieu, la catégorie et l'organisateur ;
    categorie catégories par défaut, plusieurs valeurs possibles (?categorie=ATELIER&categorie=FORMATION) ;
    perso     catégories personnalisées saisies avec « Autre » (?perso=Portes ouvertes),
              « * » = « Autre » sans précision ;
    periode   aujourdhui | semaine | a_venir | passes ;
    mode      PRESENTIEL | EN_LIGNE | HYBRIDE ;
    places    dispo | presque | complet ;
    mes       1 = seulement mes événements (inscrit, liste d'attente, place proposée) ;
    favoris   1 = seulement mes favoris ;
    statut    PUBLIE | BROUILLON | ANNULE (administrateur uniquement) ;
    tri       date | recent | populaire | places (vue Liste).
"""

import unicodedata
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from . import semantique
from .models import Evenement, Favori, Participation

NB_TEINTES_PERSO = 6       # couleurs disponibles pour les catégories personnalisées
AUCUNE_PRECISION = "*"     # ?perso=* : catégorie « Autre » sans précision
LONGUEUR_MAX = 100

PERIODES = [
    ("", "Toutes"),
    ("aujourdhui", "Aujourd'hui"),
    ("semaine", "Cette semaine"),
    ("a_venir", "À venir"),
    ("passes", "Passés"),
]
PLACES = [
    ("", "Toutes"),
    ("dispo", "Disponibles"),
    ("presque", "Presque complet"),
    ("complet", "Complet"),
]
STATUTS = [
    ("", "Tous"),
    ("PUBLIE", "Publiés"),
    ("BROUILLON", "Brouillons"),
    ("ANNULE", "Annulés"),
]
TRIS = [
    ("pertinence", "Pertinence"),
    ("date", "Date la plus proche"),
    ("recent", "Date la plus récente"),
    ("populaire", "Les plus populaires"),
    ("places", "Le plus de places libres"),
]
ICONES_MODE = {"PRESENTIEL": "building", "EN_LIGNE": "monitor", "HYBRIDE": "shuffle"}

# Paramètres qui composent la recherche (gardés quand on change de mois ou de vue)
PARAMETRES = ("q", "categorie", "perso", "periode", "mode", "places", "mes", "favoris", "statut", "tri")

S = Participation.Statut


# ----------------------------------------------------------------------
# Libellés des catégories personnalisées
# ----------------------------------------------------------------------
def sans_accents(texte):
    """« Conférence » -> « conference » (comparaisons sans accents ni majuscules)."""
    decompose = unicodedata.normalize("NFKD", texte or "")
    return "".join(c for c in decompose if not unicodedata.combining(c)).casefold()


def normaliser_libelle(libelle):
    """Supprime les espaces en trop : « Portes   ouvertes » -> « Portes ouvertes »."""
    return " ".join((libelle or "").split())[:LONGUEUR_MAX]


def cle_libelle(libelle):
    """Clé de regroupement : « Portes Ouvertes » et « portes ouvertes » sont la même catégorie."""
    return sans_accents(normaliser_libelle(libelle))


def teinte_perso(libelle):
    """Couleur (0 à 5) d'une catégorie personnalisée, toujours la même pour un libellé donné."""
    return sum(ord(c) for c in cle_libelle(libelle)) % NB_TEINTES_PERSO


# ----------------------------------------------------------------------
# Lecture et application des filtres
# ----------------------------------------------------------------------
def _choix(valeur, choix):
    return valeur if valeur in {code for code, _ in choix} else ""


class Recherche:
    """Filtres demandés dans l'URL, validés (une valeur inconnue est ignorée)."""

    def __init__(self, request):
        g = request.GET
        self.est_admin = bool(getattr(request.user, "is_admin", False))
        self.q = normaliser_libelle(g.get("q", ""))
        self.categories = list(dict.fromkeys(
            c for c in g.getlist("categorie") if c in Evenement.Categorie.values
        ))
        self.perso = list(dict.fromkeys(
            normaliser_libelle(p) for p in g.getlist("perso") if normaliser_libelle(p)
        ))
        periode = g.get("periode", "")
        if not periode:   # anciens liens de la vue Liste : ?filtre=a_venir / passes
            periode = {"a_venir": "a_venir", "passes": "passes"}.get(g.get("filtre", ""), "")
        self.periode = _choix(periode, PERIODES)
        self.mode = g.get("mode", "") if g.get("mode", "") in Evenement.Mode.values else ""
        self.places = _choix(g.get("places", ""), PLACES)
        self.mes = not self.est_admin and g.get("mes") == "1"
        self.favoris = not self.est_admin and g.get("favoris") == "1"
        self.statut = _choix(g.get("statut", ""), STATUTS) if self.est_admin else ""
        self.tri = _choix(g.get("tri", ""), TRIS) or ("pertinence" if self.q else "date")
        self.scores = {}
        self.semantique = None
        self._scores_calcules = set()

    # ---------- Résumé ----------
    @property
    def filtres_avances(self):
        """Nombre de filtres actifs dans le panneau « Filtres »."""
        return sum(bool(x) for x in (self.periode, self.mode, self.places, self.statut))

    @property
    def nb_actifs(self):
        return (bool(self.q) + len(self.categories) + len(self.perso)
                + self.filtres_avances + bool(self.mes) + bool(self.favoris))

    # ---------- Base de données ----------
    def filtrer(self, qs, user, avec_categories=True, avec_periode=True):
        """Applique les filtres au queryset (sauf « places », calculé ensuite en Python)."""
        scores = self.scores_semantiques(qs) if self.q else None
        if scores is not None:
            qs = qs.filter(pk__in=list(scores))
        for terme in ([] if scores is not None else self.q.split()):
            condition = (
                Q(titre__icontains=terme) | Q(description__icontains=terme)
                | Q(lieu__icontains=terme) | Q(categorie_autre__icontains=terme)
                | Q(cree_par__first_name__icontains=terme) | Q(cree_par__last_name__icontains=terme)
            )
            # « atelier », « conference », « reunion »… trouvent aussi la catégorie
            codes = [code for code, libelle in Evenement.Categorie.choices
                     if code != Evenement.Categorie.AUTRE and sans_accents(terme) in sans_accents(libelle)]
            if codes:
                condition |= Q(categorie__in=codes)
            qs = qs.filter(condition)

        if self.mode:
            qs = qs.filter(mode=self.mode)
        if self.statut:
            qs = qs.filter(statut=self.statut)
        if self.mes:
            ids = (Participation.objects.filter(utilisateur=user)
                   .exclude(statut=S.ANNULEE).values("evenement_id"))
            qs = qs.filter(pk__in=ids)
        if self.favoris:
            qs = qs.filter(pk__in=Favori.objects.filter(utilisateur=user).values("evenement_id"))
        if avec_periode and self.periode:
            qs = self._filtrer_periode(qs)
        if avec_categories and (self.categories or self.perso):
            qs = qs.filter(self.condition_categories())
        return qs

    def scores_semantiques(self, qs):
        if self.semantique is False:
            return None
        if self.semantique is None and not semantique.actif():
            self.semantique = False
            return None
        nouveaux = [e for e in qs if e.pk not in self._scores_calcules]
        if nouveaux or self.semantique is None:
            resultat = semantique.scores(self.q, nouveaux)
            if resultat is None:
                self.semantique = False
                return None
            self.semantique = True
            self._scores_calcules.update(e.pk for e in nouveaux)
            self.scores.update(resultat)
        return self.scores

    def condition_categories(self):
        """Catégories cochées : un événement doit appartenir à l'UNE d'elles."""
        condition = Q(pk__in=[])
        if self.categories:
            condition |= Q(categorie__in=self.categories)
        for libelle in self.perso:
            if libelle == AUCUNE_PRECISION:
                condition |= Q(categorie=Evenement.Categorie.AUTRE, categorie_autre="")
            else:
                condition |= Q(categorie=Evenement.Categorie.AUTRE, categorie_autre__iexact=libelle)
        return condition

    def _filtrer_periode(self, qs):
        maintenant = timezone.now()
        if self.periode == "a_venir":
            return qs.filter(date_evenement__gte=maintenant)
        if self.periode == "passes":
            return qs.filter(date_evenement__lt=maintenant)

        aujourd_hui = timezone.localdate()
        if self.periode == "aujourdhui":
            debut_jour, nb_jours = aujourd_hui, 1
        else:   # semaine : du lundi au dimanche
            debut_jour, nb_jours = aujourd_hui - timedelta(days=aujourd_hui.weekday()), 7
        debut = timezone.make_aware(datetime.combine(debut_jour, time.min))
        fin = debut + timedelta(days=nb_jours)
        # Événements qui touchent la période (y compris ceux qui ont commencé avant)
        return qs.filter(date_evenement__lt=fin).filter(
            Q(date_fin__gte=debut) | Q(date_fin__isnull=True, date_evenement__gte=debut)
        )

    # ---------- Python (compteurs annotés) ----------
    def filtrer_places(self, evenements):
        if self.places == "dispo":
            return [e for e in evenements if not e.est_annule and not e.est_complet]
        if self.places == "presque":
            return [e for e in evenements if e.presque_complet]
        if self.places == "complet":
            return [e for e in evenements if e.est_complet]
        return list(evenements)

    def trier(self, evenements):
        """Tri de la vue Liste (les événements sans date restent à la fin)."""
        loin = timezone.make_aware(datetime(9999, 1, 1))
        if self.tri == "pertinence" and self.scores:
            return sorted(evenements, key=lambda e: (-self.scores.get(e.pk, 0), e.date_evenement or loin))
        if self.tri == "recent":
            return sorted(evenements, key=lambda e: e.date_evenement or loin.replace(year=1), reverse=True)
        if self.tri == "populaire":
            return sorted(evenements, key=lambda e: (-e.nombre_participants, e.date_evenement or loin))
        if self.tri == "places":
            def libres(e):
                restantes = e.places_restantes
                return float("inf") if restantes is None else restantes
            return sorted(evenements, key=lambda e: (-libres(e), e.date_evenement or loin))
        maintenant = timezone.now()

        def proche(e):
            if e.date_evenement is None:
                return (2, 0)
            if e.date_evenement >= maintenant or (e.date_fin and e.date_fin >= maintenant):
                return (0, e.date_evenement.timestamp())
            return (1, -e.date_evenement.timestamp())

        return sorted(evenements, key=proche)


# ----------------------------------------------------------------------
# Liens des filtres (chaque puce est un lien : aucune dépendance au JavaScript)
# ----------------------------------------------------------------------
def query(params, retirer=(), **changements):
    """Copie de request.GET modifiée, encodée pour une URL.

    - retirer : clés supprimées ;
    - changements : cle=valeur (remplace) ; valeur None ou "" = supprime la clé ;
      cle=("ajouter", v) / ("enlever", v) pour les paramètres à valeurs multiples.
    """
    copie = params.copy()
    copie.pop("participants", None)
    copie.pop("filtre", None)
    copie.pop("page", None)
    for cle in retirer:
        copie.pop(cle, None)
    for cle, valeur in changements.items():
        if isinstance(valeur, tuple):
            action, v = valeur
            valeurs = [x for x in copie.getlist(cle) if x != v]
            if action == "ajouter":
                valeurs.append(v)
            copie.setlist(cle, valeurs)
        elif valeur in (None, ""):
            copie.pop(cle, None)
        else:
            copie[cle] = valeur
    return copie.urlencode()


def parametres_recherche(params):
    """Uniquement les paramètres de recherche (pour les liens Mois / Liste / mois suivant…)."""
    copie = params.copy()
    for cle in list(copie.keys()):
        if cle not in PARAMETRES:
            copie.pop(cle)
    return copie.urlencode()


def facettes_categories(recherche, params, evenements_portee, tous_visibles):
    """Puces de catégories avec leur nombre d'événements.

    - evenements_portee : événements affichés si on ignorait le filtre de catégorie
      (sert aux compteurs) ;
    - tous_visibles : tous les événements visibles (sert à lister les catégories
      personnalisées existantes, même si leur compteur est à 0 avec les filtres actuels).
    """
    compte_code, compte_perso = {}, {}
    for e in evenements_portee:
        if e.categorie == Evenement.Categorie.AUTRE:
            cle = cle_libelle(e.categorie_autre) or AUCUNE_PRECISION
            compte_perso[cle] = compte_perso.get(cle, 0) + 1
        else:
            compte_code[e.categorie] = compte_code.get(e.categorie, 0) + 1

    par_defaut = []
    for code, libelle in Evenement.Categorie.choices:
        if code == Evenement.Categorie.AUTRE:
            continue
        active = code in recherche.categories
        par_defaut.append({
            "code": code, "libelle": libelle, "css": f"cat-{code.lower()}", "active": active,
            "nombre": compte_code.get(code, 0),
            "url": query(params, categorie=("enlever" if active else "ajouter", code)),
        })

    # Catégories personnalisées existantes (libellé le plus utilisé pour chaque clé)
    libelles = {}
    for libelle in tous_visibles:
        libelle = normaliser_libelle(libelle)
        cle = cle_libelle(libelle) or AUCUNE_PRECISION
        libelles.setdefault(cle, {}).setdefault(libelle, 0)
        libelles[cle][libelle] += 1
    actives = {cle_libelle(p) if p != AUCUNE_PRECISION else AUCUNE_PRECISION: p for p in recherche.perso}
    for cle in actives:   # catégorie demandée dans l'URL mais absente de la base : on l'affiche quand même
        if cle not in libelles:
            libelles[cle] = {actives[cle]: 1}

    personnalisees = []
    for cle, variantes in libelles.items():
        libelle = max(variantes, key=lambda v: (variantes[v], v))
        valeur = AUCUNE_PRECISION if cle == AUCUNE_PRECISION else libelle
        active = cle in actives
        personnalisees.append({
            "valeur": valeur,
            "libelle": "Autre (non précisée)" if cle == AUCUNE_PRECISION else libelle,
            "css": "cat-autre" if cle == AUCUNE_PRECISION else f"cat-autre perso-{teinte_perso(libelle)}",
            "active": active,
            "nombre": compte_perso.get(cle, 0),
            "url": query(params, perso=("enlever" if active else "ajouter", actives.get(cle, valeur))),
        })
    personnalisees.sort(key=lambda c: (c["valeur"] == AUCUNE_PRECISION, sans_accents(c["libelle"])))
    return par_defaut, personnalisees


def facette(params, cle, choix, valeur_active, icones=None):
    """Puces d'un filtre à choix unique (période, mode, places, statut)."""
    return [{
        "code": code,
        "libelle": libelle,
        "icone": (icones or {}).get(code, ""),
        "active": code == valeur_active,
        "url": query(params, **{cle: code}),
    } for code, libelle in choix]


def filtres_actifs(recherche, params):
    """Résumé des filtres actifs, chacun avec le lien pour le retirer."""
    actifs = []
    if recherche.q:
        actifs.append({"libelle": f"« {recherche.q} »", "url": query(params, q=None)})
    for code in recherche.categories:
        actifs.append({"libelle": Evenement.Categorie(code).label,
                       "url": query(params, categorie=("enlever", code))})
    for libelle in recherche.perso:
        actifs.append({"libelle": "Autre (non précisée)" if libelle == AUCUNE_PRECISION else libelle,
                       "url": query(params, perso=("enlever", libelle))})
    for cle, choix in (("periode", PERIODES), ("mode", Evenement.Mode.choices),
                       ("places", PLACES), ("statut", STATUTS)):
        valeur = getattr(recherche, cle)
        if valeur:
            actifs.append({"libelle": dict(choix)[valeur], "url": query(params, **{cle: None})})
    if recherche.mes:
        actifs.append({"libelle": "Mes événements", "url": query(params, mes=None)})
    if recherche.favoris:
        actifs.append({"libelle": "Mes favoris", "url": query(params, favoris=None)})
    return actifs
