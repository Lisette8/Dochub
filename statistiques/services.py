"""Calculs du tableau de bord statistique (US-30, US-53) — lecture seule sur les autres apps.

Tout est calculé à partir de la base : aucune valeur affichée n'est codée en dur ni estimée.

Règles métier (reprises dans les définitions du rapport PDF) :
- Utilisateur actif : compte ayant au moins une connexion, une lecture d'actualité ou un téléchargement de
  document sur la période (administrateurs compris, leur nombre est précisé).
- Les fiches « document » sont des pages d'administration : les anciennes lignes CONSULT_DOC restent en base
  mais ne comptent dans aucun indicateur d'usage.
- Ticket traité : ticket créé sur la période dont le statut actuel est Résolu ou Fermé.
- Ticket à traiter : statut actuel Ouvert, En cours ou En attente.
"""
import logging
from collections import Counter
from datetime import date, timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import Count, Min, Q
from django.utils import timezone

from .models import Activite

logger = logging.getLogger(__name__)

PERIODES = {"7": "7 jours", "30": "30 jours", "90": "90 jours", "365": "12 mois"}
PERIODE_DEFAUT = "30"
DUREE_MAX = 366  # jours

JOUR, SEMAINE, MOIS = "jour", "semaine", "mois"
GRANULARITES = {JOUR: "Jour", SEMAINE: "Semaine", MOIS: "Mois"}
# Granularité par défaut de chaque période prédéfinie (lisibilité : ~4 à 13 points)
GRANULARITE_PERIODE = {"7": JOUR, "30": SEMAINE, "90": SEMAINE, "365": MOIS}
JOUR_MAX = 31          # au-delà, une courbe quotidienne devient illisible
SEMAINE_MIN = 14       # au moins 2 semaines
MOIS_COMPLETS_MIN = 3  # en dessous, 1 ou 2 barres mensuelles ne montrent pas d'évolution
MOIS_FR = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
MOIS_LONG = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
             "novembre", "décembre"]

STATUTS_TRAITES = ["RESOLU", "FERME"]
STATUTS_A_TRAITER = ["OUVERT", "EN_COURS", "EN_ATTENTE"]
# Actions des utilisateurs prises en compte (les fiches document sont réservées aux admins)
TYPES_USAGE = [Activite.Type.CONNEXION, Activite.Type.CONSULTATION_ACTUALITE, Activite.Type.TELECHARGEMENT]
CLES_ACTIVITE = ("actifs", "connexions", "lectures", "telechargements")


# ---------------------------------------------------------------- période et granularité

def _modele(*candidats):
    """Charge un modèle d'une autre app sans planter si elle n'existe pas."""
    for app_label, nom in candidats:
        try:
            return apps.get_model(app_label, nom)
        except LookupError:
            continue
    return None


def _lire_date(valeur):
    try:
        return date.fromisoformat(valeur)
    except (TypeError, ValueError):
        return None


def periode_depuis_requete(get):
    """Retourne (debut, fin, cle) à partir de ?periode=30 ou ?du=AAAA-MM-JJ&au=AAAA-MM-JJ."""
    aujourd_hui = timezone.localdate()
    du, au = _lire_date(get.get("du")), _lire_date(get.get("au"))
    if du and au:
        if du > au:
            du, au = au, du
        au = min(au, aujourd_hui)
        du = max(min(du, au), au - timedelta(days=DUREE_MAX - 1))
        return du, au, "perso"
    cle = get.get("periode") if get.get("periode") in PERIODES else PERIODE_DEFAUT
    return aujourd_hui - timedelta(days=int(cle) - 1), aujourd_hui, cle


def granularites_possibles(debut, fin):
    """{cle: bool} : granularités lisibles pour cette durée (les autres sont grisées dans l'interface)."""
    duree = (fin - debut).days + 1
    mois_complets = sum(1 for s in _seaux(debut, fin, MOIS) if s >= debut and _suivant(s, MOIS) - timedelta(days=1) <= fin)
    return {JOUR: duree <= JOUR_MAX, SEMAINE: duree >= SEMAINE_MIN, MOIS: mois_complets >= MOIS_COMPLETS_MIN}


def granularite_depuis_requete(get, debut, fin, cle):
    """?g=jour|semaine|mois si demandé et lisible, sinon la granularité adaptée à la période."""
    possibles = granularites_possibles(debut, fin)
    if possibles.get(get.get("g")):
        return get.get("g")
    duree = (fin - debut).days + 1
    defaut = GRANULARITE_PERIODE.get(cle) or (JOUR if duree <= SEMAINE_MIN else SEMAINE if duree <= 186 else MOIS)
    for g in (defaut, SEMAINE, JOUR, MOIS):
        if possibles[g]:
            return g
    return JOUR


def _seau(jour, granularite):
    """Premier jour du seau qui contient `jour` (lundi pour une semaine, 1er pour un mois)."""
    if granularite == SEMAINE:
        return jour - timedelta(days=jour.weekday())
    if granularite == MOIS:
        return jour.replace(day=1)
    return jour


def _suivant(debut_seau, granularite):
    if granularite == SEMAINE:
        return debut_seau + timedelta(days=7)
    if granularite == MOIS:
        return (debut_seau + timedelta(days=32)).replace(day=1)
    return debut_seau + timedelta(days=1)


def _seaux(debut, fin, granularite):
    seaux, s = [], _seau(debut, granularite)
    while s <= fin:
        seaux.append(s)
        s = _suivant(s, granularite)
    return seaux


def _label(s, granularite, debut, fin):
    """Libellé court de l'axe, limité à la plage choisie : « 23/11 » (jour), « 05/11–08/11 » (semaine),
    « nov. 2026 » ou « 5–30 nov. 2026 » (mois incomplet). Le 1er et le dernier jour de la plage restent visibles."""
    a, b = max(s, debut), min(_suivant(s, granularite) - timedelta(days=1), fin)
    if granularite == MOIS:
        mois = f"{MOIS_FR[s.month - 1]} {s.year}"
        return mois if (a, b) == (s, _suivant(s, granularite) - timedelta(days=1)) else f"{a.day}–{b.day} {mois}"
    if granularite == SEMAINE:
        return f"{a:%d/%m}" if a == b else f"{a:%d/%m}–{b:%d/%m}"
    return f"{s:%d/%m}"


def _titre(s, granularite):
    """Titre complet de l'infobulle : « Semaine du 23/11 au 29/11 », « Novembre 2026 », « 23/11/2026 »."""
    if granularite == MOIS:
        return f"{MOIS_LONG[s.month - 1].capitalize()} {s.year}"
    if granularite == SEMAINE:
        return f"Semaine du {s:%d/%m} au {s + timedelta(days=6):%d/%m}"
    return f"{s:%d/%m/%Y}"


def _couverture(s, granularite, debut, fin, aujourd_hui):
    """None si le seau est complet, sinon la phrase qui dit quels jours il couvre réellement."""
    fin_seau = _suivant(s, granularite) - timedelta(days=1)
    a, b = max(s, debut), min(fin_seau, fin)
    en_cours = b >= aujourd_hui
    if a == s and b == fin_seau and not en_cours:
        return None
    if granularite == JOUR:
        return "Journée en cours" if en_cours else None
    texte = f"seulement le {a:%d/%m}" if a == b else f"du {a:%d/%m} au {b:%d/%m} seulement"
    return f"Période incomplète : {texte}" + (" (aujourd'hui en cours)" if en_cours else "")


# ---------------------------------------------------------------- séries

def _jour_local(dt):
    return timezone.localtime(dt).date() if timezone.is_aware(dt) else dt.date()


def _dates(qs, champ, debut, fin):
    """Dates locales des lignes de qs dont `champ` tombe dans [debut, fin]."""
    if qs is None:
        return []
    # shortcut: regroupement fait en Python (simple et portable sur Oracle), à passer en Trunc* si > 100k lignes/période
    try:
        return [_jour_local(dt) for dt in qs.filter(**{f"{champ}__date__range": (debut, fin)}).values_list(champ, flat=True)]
    except Exception:
        logger.exception("Statistiques : lecture impossible de %s", qs.model.__name__)
        return []


def _compter(jours, seaux, granularite):
    compte = Counter(_seau(j, granularite) for j in jours)
    return [compte.get(s, 0) for s in seaux]


def moyenne_mobile(valeurs, fenetre=7):
    """Moyenne glissante sur `fenetre` valeurs ; les (fenetre - 1) premières servent d'historique.
    Un point sans mesure (None : avant le début du journal) donne None."""
    resultat = []
    for i in range(fenetre - 1, len(valeurs)):
        tranche = valeurs[i - fenetre + 1:i + 1]
        resultat.append(None if None in tranche else round(sum(tranche) / fenetre, 1))
    return resultat


def variation(actuel, precedent):
    """Évolution en % : 0 si les deux valent 0 (stable), None si rien à comparer (précédent nul)."""
    if not precedent:
        return 0 if not actuel else None
    return round((actuel - precedent) * 100 / precedent)


def debut_journal():
    """Date du premier enregistrement du journal d'activité (None si le journal est vide)."""
    premier = Activite.objects.aggregate(d=Min("created_at"))["d"]
    return _jour_local(premier) if premier else None


# ---------------------------------------------------------------- répartitions et classements

def _repartition(modele, champ, choix, **filtres):
    """[(valeur, libellé, nombre)] pour un champ à choix, dans l'ordre des choix."""
    if modele is None:
        return []
    try:
        # order_by() vide : sinon l'ordre par défaut du modèle s'ajoute au GROUP BY
        qs = modele.objects.filter(**filtres).values(champ).annotate(n=Count("pk")).order_by()
        brut = {r[champ]: r["n"] for r in qs}
    except Exception:
        logger.exception("Statistiques : répartition impossible de %s", modele.__name__)
        return []
    return [(valeur, libelle, brut.get(valeur, 0)) for valeur, libelle in choix]


def _top(type_, modele, champ_titre, debut, fin, limite=5):
    """Top des objets pour une action (US-53) : [{pk, titre, n, pct}] ; pct = barre comparée au premier."""
    lignes = (
        Activite.objects.filter(type=type_, objet_id__isnull=False, created_at__date__range=(debut, fin))
        .values("objet_id").annotate(n=Count("id")).order_by("-n", "objet_id")
    )
    classement = [(ligne["objet_id"], ligne["n"]) for ligne in lignes[: limite * 3]]
    objets = modele.objects.in_bulk([pk for pk, _ in classement]) if modele else {}
    resultat = [{"pk": pk, "titre": getattr(objets[pk], champ_titre, str(objets[pk])), "n": n}
                for pk, n in classement if pk in objets][:limite]  # ignore les objets supprimés depuis
    maximum = resultat[0]["n"] if resultat else 1
    for o in resultat:
        o["pct"] = round(o["n"] * 100 / maximum)
    return resultat


def _participations(Evenement, debut, fin):
    """Événements publiés dont la date tombe dans la période, avec leurs places confirmées (modèle Participation)."""
    vide = {"lignes": [], "nb": 0, "confirmees": 0, "nb_limites": 0, "confirmees_limites": 0, "capacite": 0,
            "nb_illimites": 0, "confirmees_illimites": 0, "taux": None}
    if Evenement is None:
        return vide
    try:
        evenements = list(
            Evenement.objects.filter(statut="PUBLIE", date_evenement__date__range=(debut, fin))
            .only("pk", "titre", "date_evenement", "capacite").order_by("-date_evenement")
        )
        # Comptage groupé sur l'id seul : sous Oracle, un annotate() sur Evenement mettrait
        # sa description (NCLOB) dans le GROUP BY -> ORA-22848.
        Participation = Evenement._meta.get_field("participations").related_model
        comptes = {
            c["evenement_id"]: c for c in Participation.objects.filter(evenement_id__in=[e.pk for e in evenements])
            .values("evenement_id").order_by()
            .annotate(confirmees=Count("pk", filter=Q(statut="CONFIRMEE")),
                      attente=Count("pk", filter=Q(statut="LISTE_ATTENTE")))
        }
    except Exception:
        logger.exception("Statistiques : lecture des participations impossible")
        return vide
    aujourd_hui = timezone.localdate()
    lignes = []
    for e in evenements:
        jour = _jour_local(e.date_evenement)
        c = comptes.get(e.pk, {})
        e.nb_confirmees, e.nb_liste_attente = c.get("confirmees", 0), c.get("attente", 0)
        # même règle que Evenement.taux_remplissage : None si illimité, 100 % si capacité 0
        taux = None if e.capacite is None else (min(round(e.nb_confirmees * 100 / e.capacite), 100) if e.capacite else 100)
        lignes.append({"pk": e.pk, "titre": e.titre, "date": jour, "a_venir": jour > aujourd_hui,
                       "confirmees": e.nb_confirmees, "attente": e.nb_liste_attente,
                       "capacite": e.capacite, "taux": taux})
    limitees = [ligne for ligne in lignes if ligne["capacite"] is not None]
    illimitees = [ligne for ligne in lignes if ligne["capacite"] is None]
    places = sum(ligne["capacite"] for ligne in limitees)
    prises = sum(min(ligne["confirmees"], ligne["capacite"]) for ligne in limitees)
    return {
        "lignes": lignes[:8],
        "nb": len(lignes),
        "confirmees": sum(ligne["confirmees"] for ligne in lignes),
        "nb_limites": len(limitees),
        "confirmees_limites": prises,
        "capacite": places,
        "nb_illimites": len(illimitees),
        "confirmees_illimites": sum(ligne["confirmees"] for ligne in illimitees),
        # taux de remplissage = places confirmées / places offertes, événements à capacité limitée seulement
        "taux": round(prises * 100 / places) if places else None,
    }


# ---------------------------------------------------------------- indicateurs d'une période

def _indicateurs(debut, fin, Ticket):
    """Valeurs brutes d'une période : utilisées pour la période choisie et la période précédente."""
    usage = Activite.objects.filter(created_at__date__range=(debut, fin), type__in=TYPES_USAGE)
    # Le module support ne date pas la résolution : on compte, parmi les tickets créés sur la période,
    # ceux qui sont aujourd'hui Résolus ou Fermés (donnée exacte, aucune estimation).
    crees = Ticket.objects.filter(created_at__date__range=(debut, fin)) if Ticket else None
    return {
        "actifs": usage.filter(utilisateur__isnull=False).values("utilisateur").distinct().count(),
        "connexions": usage.filter(type=Activite.Type.CONNEXION).count(),
        "lectures": usage.filter(type=Activite.Type.CONSULTATION_ACTUALITE).count(),
        "telechargements": usage.filter(type=Activite.Type.TELECHARGEMENT).count(),
        "tickets_crees": crees.count() if crees is not None else 0,
        "tickets_traites": crees.filter(statut__in=STATUTS_TRAITES).count() if crees is not None else 0,
    }


def _comptes(debut, fin):
    """Part des comptes actifs : numérateur et dénominateur sur la même population
    (comptes ouverts aujourd'hui et créés au plus tard à la fin de la période)."""
    User = get_user_model()
    comptes = User.objects.filter(date_joined__date__lte=fin)
    if hasattr(User, "statut"):
        comptes = comptes.filter(statut="OUVERT")
    actifs = (Activite.objects.filter(created_at__date__range=(debut, fin), type__in=TYPES_USAGE,
                                      utilisateur__in=comptes)
              .values("utilisateur").distinct())
    total, n = comptes.count(), actifs.count()
    admins = actifs.filter(utilisateur__role="ADMIN").count() if hasattr(User, "role") else 0
    return {"comptes": total, "actifs": n, "admins": admins, "pct": round(n * 100 / total) if total else None}


def tableau_de_bord(debut, fin, granularite=None):
    """Toutes les données du tableau de bord pour la période [debut, fin]."""
    granularite = granularite or granularite_depuis_requete({}, debut, fin, "perso")
    User = get_user_model()
    Document = _modele(("DocumentApp", "Document"), ("documents", "Document"))
    Actualite = _modele(("actualites", "Actualite"))
    Evenement = _modele(("evenements", "Evenement"))
    Ticket = _modele(("support", "Ticket"), ("tickets", "Ticket"))

    aujourd_hui = timezone.localdate()
    journal = debut_journal()
    seaux = _seaux(debut, fin, granularite)
    notes = [_couverture(s, granularite, debut, fin, aujourd_hui) for s in seaux]
    # Activité : rien n'était mesuré avant le premier enregistrement du journal
    debut_mesure = max(debut, journal) if journal else None
    mesure = [debut_mesure is not None and _suivant(s, granularite) > debut_mesure for s in seaux]
    notes_activite = [_couverture(s, granularite, debut_mesure, fin, aujourd_hui) if m else None
                      for s, m in zip(seaux, mesure)]

    def serie(qs, champ="created_at"):
        return _compter(_dates(qs, champ, debut, fin), seaux, granularite)

    def serie_activite(type_):
        return [v if m else None for v, m in zip(serie(Activite.objects.filter(type=type_)), mesure)]

    series = {
        "activite": [
            ("Connexions", serie_activite(Activite.Type.CONNEXION)),
            ("Lectures d'actualités", serie_activite(Activite.Type.CONSULTATION_ACTUALITE)),
            ("Téléchargements", serie_activite(Activite.Type.TELECHARGEMENT)),
        ],
        "tickets": [
            ("Tickets créés", serie(Ticket.objects.all() if Ticket else None)),
            ("Dont traités à ce jour", serie(Ticket.objects.filter(statut__in=STATUTS_TRAITES) if Ticket else None)),
        ],
        "publications": [
            ("Nouveaux comptes", serie(User.objects.all(), "date_joined")),
            ("Documents ajoutés", serie(Document.objects.all() if Document else None)),
            # pas de date de publication en base : date de création, pour les contenus publiés aujourd'hui
            ("Actualités créées", serie(Actualite.objects.filter(statut="PUBLIE") if Actualite else None)),
            ("Événements créés", serie(Evenement.objects.filter(statut="PUBLIE") if Evenement else None)),
        ],
    }
    totaux = {nom: sum(v or 0 for v in valeurs) for groupe in series.values() for nom, valeurs in groupe}
    # Couleurs des modules, comme leurs icônes dans la maquette (p. 4)
    # mêmes couleurs que les KPI et l'activité : comptes = Indigo, documents = sarcelle, actualités = ambre
    couleurs_modules = ["#4F46E5", "#0D9488", "#D97706", "#9333EA"]
    unites = [("compte", "comptes"), ("document", "documents"), ("actualité", "actualités"), ("événement", "événements")]
    publications = [{"nom": nom, "total": sum(v), "max": max(v, default=0), "couleur": c, "unite": u}
                    for (nom, v), c, u in zip(series["publications"], couleurs_modules, unites)]

    moyenne = None
    if granularite == JOUR:  # tendance lissée, calculée à part : les données réelles restent affichées telles quelles
        historique = [debut - timedelta(days=i) for i in range(6, 0, -1)] + seaux
        jours = _dates(Activite.objects.filter(type=Activite.Type.CONNEXION), "created_at", historique[0], fin)
        valeurs = [v if journal and h >= journal else None
                   for h, v in zip(historique, _compter(jours, historique, JOUR))]
        moyenne = moyenne_mobile(valeurs)

    # KPI : période choisie vs période précédente de même durée
    duree = (fin - debut).days + 1
    debut_prec, fin_prec = debut - timedelta(days=duree), debut - timedelta(days=1)
    actuel = _indicateurs(debut, fin, Ticket)
    precedent = _indicateurs(debut_prec, fin_prec, Ticket)
    # L'activité n'est comparable que si le journal couvrait toute la période précédente
    activite_comparable = journal is not None and journal <= debut_prec
    kpis = {}
    for cle, v in actuel.items():
        comparable = activite_comparable or cle not in CLES_ACTIVITE
        kpis[cle] = {"valeur": v, "precedent": precedent[cle] if comparable else None,
                     "variation": variation(v, precedent[cle]) if comparable else None,
                     "comparable": comparable}
    kpis["taux_traitement"] = {
        "valeur": round(actuel["tickets_traites"] * 100 / actuel["tickets_crees"]) if actuel["tickets_crees"] else None}

    tickets_statut = (_repartition(Ticket, "statut", Ticket.Statut.choices, created_at__date__range=(debut, fin))
                      if Ticket else [])
    total_tickets = sum(n for _, _, n in tickets_statut)
    documents_theme = sorted(_repartition(Document, "thematique", Document.Thematique.choices) if Document else [],
                             key=lambda r: -r[2])
    max_theme = documents_theme[0][2] if documents_theme and documents_theme[0][2] else 1

    return {
        "debut": debut,
        "fin": fin,
        "debut_precedent": debut_prec,
        "fin_precedent": fin_prec,
        "granularite": granularite,
        "mensuel": granularite == MOIS,
        "labels": [_label(s, granularite, debut, fin) for s in seaux],
        "titres": [_titre(s, granularite) for s in seaux],
        "notes": notes,
        "notes_activite": notes_activite,
        "partiels": [n is not None for n in notes],
        "partiels_activite": [n is not None for n in notes_activite],
        "complets_activite": [m and n is None for m, n in zip(mesure, notes_activite)],
        "debut_journal": journal,
        "mesure_partielle": journal is not None and journal > debut,
        "comparable_le": journal + timedelta(days=duree) if journal and not activite_comparable else None,
        "series": series,
        "totaux": totaux,
        "publications": publications,
        "duree": duree,
        "moyenne_mobile": moyenne,
        "kpis": kpis,
        "comptes": _comptes(debut, fin),
        "repartitions": {
            "tickets": [{"valeur": v, "libelle": l, "n": n, "pct": round(n * 100 / total_tickets) if total_tickets else 0}
                        for v, l, n in tickets_statut],
            "tickets_total": total_tickets,
            "documents": [{"libelle": l, "n": n, "pct": round(n * 100 / max_theme)} for _, l, n in documents_theme],
        },
        "participations": _participations(Evenement, debut, fin),
        "top_documents": _top(Activite.Type.TELECHARGEMENT, Document, "titreDocument", debut, fin),
        "top_actualites": _top(Activite.Type.CONSULTATION_ACTUALITE, Actualite, "titre", debut, fin),
    }


def _nombre(x):
    """12.0 -> « 12 », 12.36 -> « 12,4 »."""
    return str(round(x)) if abs(x - round(x)) < 0.05 else f"{x:.1f}".replace(".", ",")


def _pluriel(n, singulier, pluriel):
    return f"{n} {singulier if n <= 1 else pluriel}"


def constats(d):
    """Phrases d'explication courtes, calculées à partir des données (affichées sous les graphiques)."""
    k = d["kpis"]
    phrases = {}
    g = d["granularite"]
    unite = {JOUR: "jour complet", SEMAINE: "semaine complète", MOIS: "mois complet"}[g]

    connexions = d["series"]["activite"][0][1]
    complets = [(t, v) for t, v, c in zip(d["titres"], connexions, d["complets_activite"]) if c]
    if not any(connexions):
        phrases["activite"] = "Aucune activité enregistrée sur cette période."
    else:
        actifs = f"{_pluriel(k['actifs']['valeur'], 'utilisateur distinct a', 'utilisateurs distincts ont')} été actif{'s' if k['actifs']['valeur'] > 1 else ''}."
        if complets:
            titre, pic = max(complets, key=lambda tv: tv[1])
            moyenne = sum(v for _, v in complets) / len(complets)
            parmi = {JOUR: "les jours complets", SEMAINE: "les semaines complètes", MOIS: "les mois complets"}[g]
            phrases["activite"] = (f"{actifs} Pic de connexions parmi {parmi} : {titre[0].lower() + titre[1:]} "
                                   f"({_pluriel(pic, 'connexion', 'connexions')}). "
                                   f"En moyenne {_nombre(moyenne)} connexions par {unite}.")
        else:
            aucun = "aucune" if g == SEMAINE else "aucun"
            phrases["activite"] = f"{actifs} La période ne contient {aucun} {unite} : pas de moyenne ni de pic calculés."

    crees, traites = k["tickets_crees"]["valeur"], k["tickets_traites"]["valeur"]
    if crees:
        reste = crees - traites
        phrases["tickets"] = (f"Sur {_pluriel(crees, 'ticket créé', 'tickets créés')}, {traites} "
                              f"{'est' if traites <= 1 else 'sont'} aujourd'hui traité{'s' if traites > 1 else ''} "
                              f"(résolu{'s' if traites > 1 else ''} ou fermé{'s' if traites > 1 else ''}), "
                              f"soit {k['taux_traitement']['valeur']} %. "
                              + (f"{reste} {'reste' if reste == 1 else 'restent'} à traiter." if reste else "Tous ont été traités."))
    else:
        phrases["tickets"] = "Aucun ticket créé sur cette période."

    pub = d["totaux"]
    contenus = pub["Documents ajoutés"] + pub["Actualités créées"] + pub["Événements créés"]
    comptes = pub["Nouveaux comptes"]
    if contenus or comptes:
        phrases["publications"] = (f"{_pluriel(contenus, 'nouveau contenu', 'nouveaux contenus')} et "
                                   f"{_pluriel(comptes, 'nouveau compte', 'nouveaux comptes')} sur la période.")
    else:
        phrases["publications"] = "Aucun nouveau contenu ni compte sur la période."

    docs = [r for r in d["repartitions"]["documents"] if r["n"]]
    if docs:
        phrases["documents"] = (f"Thématique la plus fournie : {docs[0]['libelle']} ({docs[0]['n']}). "
                                f"La moins fournie : {docs[-1]['libelle']} ({docs[-1]['n']}).")
    else:
        phrases["documents"] = "Aucun document dans la base."

    p = d["participations"]
    if p["nb"]:
        morceaux = []
        if p["nb_limites"]:
            morceaux.append(f"{_pluriel(p['nb_limites'], 'événement à places limitées', 'événements à places limitées')} : "
                            f"{p['confirmees_limites']} places confirmées sur {p['capacite']}"
                            + (f", soit un taux de remplissage de {p['taux']} %" if p["taux"] is not None else ""))
        if p["nb_illimites"]:
            morceaux.append(f"{_pluriel(p['nb_illimites'], 'événement sans limite de places', 'événements sans limite de places')} : "
                            f"{_pluriel(p['confirmees_illimites'], 'inscription confirmée', 'inscriptions confirmées')}, "
                            "hors taux de remplissage")
        phrases["participations"] = ". ".join(morceaux) + "."
    else:
        phrases["participations"] = "Aucun événement publié dont la date tombe dans cette période."
    return phrases
