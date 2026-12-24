import logging
import math
import time
from collections import defaultdict, namedtuple
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.text import Truncator

from . import semantique
from .models import Consultation, Evenement, Favori, Participation, avec_nb_inscrits

logger = logging.getLogger(__name__)

PARTICIPATION, FAVORI, CONSULTATION = "participation", "favori", "consultation"
MAX_INTERACTIONS = 100
MAX_CLASSES = 12
MIN_AFFICHES = 3
NB_SIMILAIRES = 3
MAX_INTERETS = 8
CACHE_DEGRADE = 60
FENETRE_CONSULTATION = timedelta(minutes=30)
S = Participation.Statut

Interaction = namedtuple("Interaction", "evenement type poids")


def reglage(nom):
    return settings.EVENEMENTS_RECOMMANDATION[nom]


def _version(nom):
    return cache.get_or_set(f"evreco:v:{nom}", time.time_ns, None)


def invalider(nom="tous"):
    transaction.on_commit(lambda: cache.set(f"evreco:v:{nom}", time.time_ns(), None))


def enregistrer_consultation(utilisateur, evenement):
    if utilisateur.is_admin or evenement.est_brouillon:
        return
    maintenant = timezone.now()
    try:
        with transaction.atomic():
            ligne, cree = Consultation.objects.get_or_create(utilisateur=utilisateur, evenement=evenement)
            if not cree and maintenant - ligne.derniere_le >= FENETRE_CONSULTATION:
                ligne.nombre += 1
                ligne.derniere_le = maintenant
                ligne.save(update_fields=["nombre", "derniere_le"])
    except DatabaseError:
        logger.exception("Consultation de l'événement %s non enregistrée.", evenement.pk)


def basculer_favori(utilisateur, evenement):
    favori, cree = Favori.objects.get_or_create(utilisateur=utilisateur, evenement=evenement)
    if not cree:
        favori.delete()
    return cree


def ids_favoris(utilisateur):
    return set(Favori.objects.filter(utilisateur=utilisateur).values_list("evenement_id", flat=True))


def decroissance(date, maintenant):
    jours = max((maintenant - date).total_seconds() / 86400, 0)
    return 0.5 ** (jours / reglage("demi_vie_jours"))


def interactions(utilisateur, maintenant=None):
    maintenant = maintenant or timezone.now()
    participations = Participation.objects.filter(
        utilisateur=utilisateur, statut=S.CONFIRMEE, present=True,
        evenement__statut=Evenement.Statut.PUBLIE, evenement__date_evenement__lte=maintenant,
    ).select_related("evenement").order_by()
    favoris = (Favori.objects.filter(utilisateur=utilisateur)
               .exclude(evenement__statut=Evenement.Statut.BROUILLON).select_related("evenement"))
    consultations = (Consultation.objects.filter(utilisateur=utilisateur)
                     .exclude(evenement__statut=Evenement.Statut.BROUILLON).select_related("evenement"))
    lignes = [(p.evenement, PARTICIPATION, p.evenement.date_evenement) for p in participations]
    lignes += [(f.evenement, FAVORI, f.created_at) for f in favoris]
    lignes += [(c.evenement, CONSULTATION, c.derniere_le) for c in consultations[:MAX_INTERACTIONS]]
    meilleures = {}
    for evenement, type_, date in lignes:
        poids = reglage(f"poids_{type_}") * decroissance(date, maintenant)
        actuelle = meilleures.get(evenement.pk)
        if actuelle is None or poids > actuelle.poids:
            meilleures[evenement.pk] = Interaction(evenement, type_, poids)
    return sorted(meilleures.values(), key=lambda i: (-i.poids, i.evenement.pk))[:MAX_INTERACTIONS]


def evenements_eligibles(utilisateur, ids=None, maintenant=None):
    qs = Evenement.objects.filter(
        statut=Evenement.Statut.PUBLIE, date_evenement__gt=maintenant or timezone.now(),
    )
    if ids is not None:
        qs = qs.filter(pk__in=ids)
    if utilisateur is not None and not utilisateur.is_admin:
        qs = qs.exclude(pk__in=Participation.objects.filter(utilisateur=utilisateur).order_by().values("evenement_id"))
    return [e for e in avec_nb_inscrits(qs) if not e.est_complet and not e.nombre_en_attente]


def interets_declares(utilisateur):
    fiche = getattr(utilisateur, "fiche_profil", None)
    if fiche is None:
        return []
    valeurs = [fiche.domaine_principal, *fiche.domaines_secondaires, *fiche.centres_interet, *fiche.apprentissages]
    if not any(valeurs) and fiche.objectifs.strip():
        valeurs = [Truncator(fiche.objectifs).chars(200)]
    return list(dict.fromkeys(str(v).strip() for v in valeurs if v and str(v).strip()))[:MAX_INTERETS]


def scores_collaboratifs(utilisateur, historique, candidats):
    vecus = {i.evenement.pk: i for i in historique if i.type == PARTICIPATION}
    if not vecus or not candidats:
        return {}
    voisins = Participation.objects.filter(
        evenement__in=list(vecus), statut=S.CONFIRMEE, present=True,
    ).exclude(utilisateur=utilisateur).order_by()
    presents = defaultdict(set)
    for evenement_id, utilisateur_id in voisins.values_list("evenement_id", "utilisateur_id"):
        presents[evenement_id].add(utilisateur_id)
    inscrits = defaultdict(set)
    inscriptions = Participation.objects.filter(
        evenement__in=[e.pk for e in candidats], statut=S.CONFIRMEE, utilisateur__in=voisins.values("utilisateur_id"),
    ).order_by()
    for evenement_id, utilisateur_id in inscriptions.values_list("evenement_id", "utilisateur_id"):
        inscrits[evenement_id].add(utilisateur_id)
    support = reglage("support_min")
    resultat = {}
    for candidat in candidats:
        meilleur = (0.0, None)
        for pk, personnes in presents.items():
            communs = len(personnes & inscrits[candidat.pk])
            if communs < support:
                continue
            cosinus = communs / math.sqrt(len(personnes) * candidat.nombre_participants)
            score = vecus[pk].poids * cosinus * communs / (communs + support)
            if score > meilleur[0]:
                meilleur = (min(score, 1.0), vecus[pk].evenement)
        if meilleur[1] is not None:
            resultat[candidat.pk] = meilleur
    return resultat


def scores_popularite(candidats):
    maximum = max((e.nombre_participants for e in candidats), default=0)
    if not maximum:
        return {e.pk: 0.0 for e in candidats}
    return {e.pk: math.log1p(e.nombre_participants) / math.log1p(maximum) for e in candidats}


def _cosinus(a, b):
    return max(0.0, min(1.0, float(a @ b)))


def _titre(evenement):
    return f"« {Truncator(evenement.titre).chars(60)} »"


def _score_contenu(candidat, vecteur, historique, vecteurs, interets, vecteurs_interets):
    import numpy as np

    sources = [(i.poids, vecteurs[i.evenement.pk], i) for i in historique if i.evenement.pk != candidat.pk]
    if vecteurs_interets:
        poids = reglage("poids_consultation") / len(vecteurs_interets)
        sources += [(poids, v, texte) for v, texte in zip(vecteurs_interets, interets)]
    if not sources:
        return 0.0, None, 0.0
    profil = sum(poids * v for poids, v, _ in sources) / sum(poids for poids, _, _ in sources)
    norme = float(np.linalg.norm(profil))
    score = _cosinus(profil / norme, vecteur) if norme else 0.0
    poids, v, source = max(sources, key=lambda s: s[0] * _cosinus(s[1], vecteur))
    return score, source, _cosinus(v, vecteur)


def _raison_contenu(source, vecteur, historique, vecteurs, seuil):
    if isinstance(source, str):
        return f"Proche de « {Truncator(source).chars(60)} », indiqué dans votre fiche profil", "id-card"
    titre = _titre(source.evenement)
    if source.type == PARTICIPATION:
        return f"Recommandé car vous avez participé à {titre}", "check"
    if source.type == FAVORI:
        return f"Recommandé car {titre} est dans vos favoris", "bookmark"
    proches = sum(
        i.type == CONSULTATION and _cosinus(vecteurs[i.evenement.pk], vecteur) >= seuil for i in historique
    )
    if proches > 1:
        return f"Suggéré car vous avez consulté plusieurs événements proches, dont {titre}", "eye"
    return f"Suggéré car vous avez consulté {titre}", "eye"


def _raison_generale(evenement, maintenant):
    inscrits = evenement.nombre_participants
    if inscrits >= 3:
        return f"Populaire : {inscrits} inscrits", "users"
    jours = (timezone.localtime(evenement.date_evenement).date() - timezone.localtime(maintenant).date()).days
    if jours <= 14:
        quand = "aujourd'hui" if jours == 0 else "demain" if jours == 1 else f"dans {jours} jours"
        return f"Bientôt : {quand}", "clock"
    return "Places disponibles", "ticket"


def diversifier(lignes, vecteurs, categories, nombre):
    if not lignes:
        return []
    poids = reglage("mmr_lambda")
    reste = sorted(lignes, key=lambda l: (-l["score"], l["id"]))[:max(nombre * 4, 30)]
    maximum = reste[0]["score"] or 1.0
    choisis = []

    def proximite(a, b):
        meme_categorie = categories[a["id"]] == categories[b["id"]]
        return 0.5 * _cosinus(vecteurs[a["id"]], vecteurs[b["id"]]) + 0.5 * meme_categorie

    while reste and len(choisis) < nombre:
        suivant = max(reste, key=lambda l: (
            poids * l["score"] / maximum
            - (1 - poids) * max((proximite(l, c) for c in choisis), default=0.0),
            -l["id"],
        ))
        choisis.append(suivant)
        reste.remove(suivant)
    return choisis


def calculer(utilisateur, nombre=MAX_CLASSES, maintenant=None, avec_mmr=True, parmi=None):
    maintenant = maintenant or timezone.now()
    candidats = evenements_eligibles(utilisateur, parmi, maintenant)
    historique = interactions(utilisateur, maintenant)
    if not candidats:
        return {"lignes": [], "semantique": True}
    interets = interets_declares(utilisateur)
    if historique and not semantique.pret():
        interets = []
    tous = {e.pk: e for e in [*candidats, *(i.evenement for i in historique)]}
    espace = semantique.espace(tous.values(), interets)
    seuil = reglage("seuil_semantique" if espace.semantique else "seuil_lexical")
    collaboratifs = scores_collaboratifs(utilisateur, historique, candidats)
    popularites = scores_popularite(candidats)

    lignes = []
    for e in candidats:
        vecteur = espace.vecteurs[e.pk]
        contenu, source, lien = _score_contenu(e, vecteur, historique, espace.vecteurs, interets, espace.textes)
        collaboratif, origine = collaboratifs.get(e.pk, (0.0, None))
        popularite = popularites[e.pk]
        part_contenu = reglage("contenu") * contenu
        part_collaborative = reglage("collaboratif") * collaboratif
        proche = lien >= seuil
        if historique:
            score = part_contenu + part_collaborative + reglage("popularite") * popularite
        else:
            jours = (e.date_evenement - maintenant).total_seconds() / 86400
            disponibilite = 1.0 if e.capacite is None else e.places_restantes / e.capacite
            general = 0.4 * popularite + 0.3 * math.exp(-jours / 30) + 0.3 * disponibilite
            score = 0.5 * contenu + 0.5 * general if interets else general
        if origine is not None and (part_collaborative >= part_contenu or not proche):
            raison = f"Les participants de {_titre(origine)} se sont aussi inscrits à cet événement", "users"
        elif proche:
            raison = _raison_contenu(source, vecteur, historique, espace.vecteurs, seuil)
        else:
            raison = _raison_generale(e, maintenant)
        lignes.append({
            "id": e.pk, "score": round(score, 6), "contenu": round(contenu, 6),
            "collaboratif": round(collaboratif, 6), "popularite": round(popularite, 6),
            "personnelle": proche or origine is not None, "raison": raison[0], "icone": raison[1],
        })

    categories = {e.pk: e.categorie_libelle for e in candidats}

    def classer(selection, nb):
        if avec_mmr:
            return diversifier(selection, espace.vecteurs, categories, nb)
        return sorted(selection, key=lambda l: (-l["score"], l["id"]))[:nb]

    personnelles = classer([l for l in lignes if l["personnelle"]], nombre)
    generales = classer([l for l in lignes if not l["personnelle"]], nombre)
    source = "activite" if historique else "fiche"
    for ligne in personnelles + generales:
        ligne["source"] = source if ligne["personnelle"] else "general"
    return {"lignes": (personnelles + generales)[:nombre], "semantique": espace.semantique}


def _duree_cache(est_semantique):
    return reglage("cache_secondes") if est_semantique else min(CACHE_DEGRADE, reglage("cache_secondes"))


def pour_vous(utilisateur):
    cle = f"evreco:u:{utilisateur.pk}:{_version('tous')}:{_version(utilisateur.pk)}"
    resultat = cache.get(cle)
    if resultat is None:
        resultat = calculer(utilisateur)
        cache.set(cle, resultat, _duree_cache(resultat["semantique"]))
    lignes = resultat["lignes"]
    disponibles = {e.pk: e for e in evenements_eligibles(utilisateur, [l["id"] for l in lignes])}
    lignes = [l for l in lignes if l["id"] in disponibles]
    personnelles = [l for l in lignes if l["personnelle"]][:reglage("nombre")]
    generales = [l for l in lignes if not l["personnelle"]]
    affichees = personnelles + generales[:max(MIN_AFFICHES - len(personnelles), 0)]
    return [{"evenement": disponibles[l["id"]], **l} for l in affichees]


def similaires(evenement, utilisateur, nombre=NB_SIMILAIRES):
    cle = f"evreco:s:{evenement.pk}:{_version('tous')}"
    scores = cache.get(cle)
    if scores is None:
        candidats = [e for e in evenements_eligibles(None) if e.pk != evenement.pk]
        espace = semantique.espace([evenement, *candidats])
        seuil = reglage("seuil_semantique" if espace.semantique else "seuil_lexical")
        reference = espace.vecteurs[evenement.pk]
        scores = [(e.pk, _cosinus(reference, espace.vecteurs[e.pk])) for e in candidats]
        scores = sorted((s for s in scores if s[1] >= seuil), key=lambda s: (-s[1], s[0]))
        cache.set(cle, scores, _duree_cache(espace.semantique))
    disponibles = {e.pk: e for e in evenements_eligibles(utilisateur, [pk for pk, _ in scores])}
    resultat = []
    for pk, _ in scores:
        autre = disponibles.get(pk)
        if autre is None:
            continue
        if evenement.domaine and autre.domaine.strip().casefold() == evenement.domaine.strip().casefold():
            raison = f"Même domaine : {autre.domaine}"
        elif autre.categorie_libelle == evenement.categorie_libelle:
            raison = f"Thème proche · {autre.categorie_libelle}"
        else:
            raison = "Thème proche"
        resultat.append({"evenement": autre, "raison": raison, "icone": "link"})
        if len(resultat) == nombre:
            break
    return resultat
