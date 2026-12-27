import hashlib
import statistics
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import AlerteTechnique, TentativeInscription

G = AlerteTechnique.Gravite
A = TentativeInscription.Action

REGLES_DEFAUT = {
    "rafale": {"fenetre": 60, "seuil": 5, "gravite": G.MOYENNE},
    "volume": {"fenetre": 600, "seuil": 20, "gravite": G.MOYENNE},
    "echecs": {"fenetre": 300, "seuil": 5, "gravite": G.FAIBLE},
    "cadence": {"min_tentatives": 6, "intervalle_max": 10, "variation_max": 0.15, "gravite": G.ELEVEE},
    "bascule": {"fenetre": 600, "seuil": 4, "gravite": G.FAIBLE},
    "evenement": {"fenetre": 60, "seuil": 30, "variation_max": 0.25, "gravite": G.ELEVEE},
}

LIBELLES = {
    "rafale": "Tentatives répétées sur un même événement",
    "volume": "Nombreuses demandes en peu de temps",
    "echecs": "Série d'échecs inhabituelle",
    "cadence": "Rythme de soumission extrêmement régulier",
    "bascule": "Inscriptions et désinscriptions en boucle",
    "evenement": "Afflux automatisé sur l'événement",
}

POIDS_GRAVITE = {G.FAIBLE: 0.35, G.MOYENNE: 0.6, G.ELEVEE: 0.9}
FENETRE_RISQUE = timedelta(days=30)


def regles():
    configuration = {cle: dict(valeur) for cle, valeur in REGLES_DEFAUT.items()}
    for cle, valeur in getattr(settings, "DETECTEUR_REGLES", {}).items():
        configuration.setdefault(cle, {}).update(valeur)
    return configuration


def libelle_regle(code):
    return LIBELLES.get(code, code)


def empreinte(valeur):
    if not valeur:
        return ""
    return hashlib.sha256(f"{settings.SECRET_KEY}|{valeur}".encode()).hexdigest()[:32]


def adresse_ip(request):
    if getattr(settings, "DETECTEUR_PROXY_DE_CONFIANCE", False):
        transmise = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if transmise:
            return transmise.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


def _confiance(nombre, seuil):
    return round(min(0.95, 0.55 + 0.4 * (1 - seuil / max(nombre, seuil))), 2)


def _variation(dates):
    intervalles = [(b - a).total_seconds() for a, b in zip(dates, dates[1:])]
    if len(intervalles) < 2:
        return None, None
    moyenne = statistics.mean(intervalles)
    if moyenne <= 0:
        return 0.0, 0.0
    return statistics.pstdev(intervalles) / moyenne, moyenne


def _contexte_reseau(empreinte_reseau, depuis):
    if not empreinte_reseau:
        return 0
    return (TentativeInscription.objects.filter(empreinte_reseau=empreinte_reseau, cree_le__gte=depuis)
            .values("utilisateur").distinct().count())


def _signaler(evenement_id, utilisateur_id, regle, gravite, nombre, seuil, debut, fin, details):
    fenetre_fusion = fin - timedelta(minutes=30)
    existante = (AlerteTechnique.objects.filter(
        evenement_id=evenement_id, utilisateur_id=utilisateur_id, regle=regle,
        statut=AlerteTechnique.Statut.OUVERTE, periode_fin__gte=fenetre_fusion,
    ).order_by("-periode_fin").first())
    confiance = _confiance(nombre, seuil)
    if existante:
        existante.nb_tentatives = max(existante.nb_tentatives, nombre)
        existante.periode_debut = min(existante.periode_debut, debut)
        existante.periode_fin = max(existante.periode_fin, fin)
        existante.confiance = max(existante.confiance, confiance)
        existante.details = details
        existante.save(update_fields=["nb_tentatives", "periode_debut", "periode_fin", "confiance", "details", "maj_le"])
        return existante, False
    alerte = AlerteTechnique.objects.create(
        evenement_id=evenement_id, utilisateur_id=utilisateur_id, regle=regle, gravite=gravite,
        confiance=confiance, nb_tentatives=nombre, periode_debut=debut, periode_fin=fin, details=details,
    )
    return alerte, True


def evaluer(tentative):
    configuration = regles()
    maintenant = tentative.cree_le or timezone.now()
    utilisateur_id, evenement_id = tentative.utilisateur_id, tentative.evenement_id
    nouvelles = []

    def depuis(secondes):
        return maintenant - timedelta(seconds=secondes)

    def ajouter(regle, nombre, seuil, liste, details, cible_utilisateur=utilisateur_id):
        dates = [t.cree_le for t in liste]
        alerte, creee = _signaler(
            evenement_id, cible_utilisateur, regle, configuration[regle]["gravite"], nombre, seuil,
            min(dates), max(dates), details,
        )
        if creee:
            nouvelles.append(alerte)

    reseau = _contexte_reseau(tentative.empreinte_reseau, depuis(3600))
    contexte = {"comptes_meme_reseau": reseau}

    r = configuration["rafale"]
    liste = list(TentativeInscription.objects.filter(
        utilisateur_id=utilisateur_id, evenement_id=evenement_id, cree_le__gte=depuis(r["fenetre"]), cree_le__lte=maintenant,
    ).order_by("cree_le"))
    if len(liste) >= r["seuil"]:
        ajouter("rafale", len(liste), r["seuil"], liste, {
            **contexte, "fenetre_secondes": r["fenetre"], "seuil": r["seuil"],
            "actions": sorted({t.get_action_display() for t in liste}),
        })

    r = configuration["volume"]
    liste_volume = list(TentativeInscription.objects.filter(
        utilisateur_id=utilisateur_id, cree_le__gte=depuis(r["fenetre"]), cree_le__lte=maintenant,
    ).order_by("cree_le"))
    if len(liste_volume) >= r["seuil"]:
        ajouter("volume", len(liste_volume), r["seuil"], liste_volume, {
            **contexte, "fenetre_secondes": r["fenetre"], "seuil": r["seuil"],
            "evenements_distincts": len({t.evenement_id for t in liste_volume}),
        })

    r = configuration["echecs"]
    echecs = [t for t in TentativeInscription.objects.filter(
        utilisateur_id=utilisateur_id, succes=False, cree_le__gte=depuis(r["fenetre"]), cree_le__lte=maintenant,
    ).order_by("cree_le")]
    if len(echecs) >= r["seuil"]:
        motifs = sorted({t.motif_echec for t in echecs if t.motif_echec})
        ajouter("echecs", len(echecs), r["seuil"], echecs, {
            **contexte, "fenetre_secondes": r["fenetre"], "seuil": r["seuil"], "motifs": motifs[:5],
        })

    r = configuration["cadence"]
    recentes = list(TentativeInscription.objects.filter(
        utilisateur_id=utilisateur_id, cree_le__lte=maintenant, cree_le__gte=depuis(r["intervalle_max"] * r["min_tentatives"] * 3),
    ).order_by("-cree_le")[: r["min_tentatives"]])
    if len(recentes) >= r["min_tentatives"]:
        recentes.reverse()
        variation, moyenne = _variation([t.cree_le for t in recentes])
        if variation is not None and moyenne <= r["intervalle_max"] and variation <= r["variation_max"]:
            ajouter("cadence", len(recentes), r["min_tentatives"], recentes, {
                **contexte, "intervalle_moyen_secondes": round(moyenne, 2),
                "variation": round(variation, 3), "variation_max": r["variation_max"],
            })

    r = configuration["bascule"]
    sequence = list(TentativeInscription.objects.filter(
        utilisateur_id=utilisateur_id, evenement_id=evenement_id, succes=True,
        action__in=[A.INSCRIPTION, A.DESINSCRIPTION], cree_le__gte=depuis(r["fenetre"]), cree_le__lte=maintenant,
    ).order_by("cree_le"))
    alternances = sum(1 for a, b in zip(sequence, sequence[1:]) if a.action != b.action)
    if alternances >= r["seuil"]:
        ajouter("bascule", alternances, r["seuil"], sequence, {
            **contexte, "fenetre_secondes": r["fenetre"], "seuil": r["seuil"], "alternances": alternances,
        })

    r = configuration["evenement"]
    flux = list(TentativeInscription.objects.filter(
        evenement_id=evenement_id, cree_le__gte=depuis(r["fenetre"]), cree_le__lte=maintenant,
    ).order_by("cree_le"))
    if len(flux) >= r["seuil"]:
        variation, moyenne = _variation([t.cree_le for t in flux])
        if variation is not None and variation <= r["variation_max"]:
            comptes = sorted({t.utilisateur_id for t in flux})
            ajouter("evenement", len(flux), r["seuil"], flux, {
                "fenetre_secondes": r["fenetre"], "seuil": r["seuil"], "comptes": comptes[:200],
                "nb_comptes": len(comptes), "intervalle_moyen_secondes": round(moyenne, 3),
                "variation": round(variation, 3),
            }, cible_utilisateur=None)
    return nouvelles


def alertes_utilisateur(utilisateur_id, evenement_id=None):
    depuis = timezone.now() - FENETRE_RISQUE
    qs = AlerteTechnique.objects.filter(periode_fin__gte=depuis).exclude(statut=AlerteTechnique.Statut.CLASSEE)
    personnelles = list(qs.filter(utilisateur_id=utilisateur_id))
    collectives = []
    if evenement_id:
        for alerte in qs.filter(evenement_id=evenement_id, utilisateur__isnull=True):
            if utilisateur_id in alerte.details.get("comptes", []):
                collectives.append(alerte)
    return personnelles + collectives


def analyser(utilisateur_id, evenement_id=None):
    alertes = alertes_utilisateur(utilisateur_id, evenement_id)
    total = TentativeInscription.objects.filter(
        utilisateur_id=utilisateur_id, cree_le__gte=timezone.now() - FENETRE_RISQUE,
    ).count()
    reseau = 0
    derniere = TentativeInscription.objects.filter(utilisateur_id=utilisateur_id).order_by("-cree_le").first()
    if derniere:
        reseau = _contexte_reseau(derniere.empreinte_reseau, timezone.now() - timedelta(days=1))
    facteurs = []
    for alerte in alertes:
        facteurs.append({
            "regle": alerte.regle, "libelle": libelle_regle(alerte.regle), "gravite": alerte.get_gravite_display(),
            "tentatives": alerte.nb_tentatives, "confiance": alerte.confiance, "alerte_id": alerte.pk,
            "statut": alerte.get_statut_display(),
        })
    if alertes:
        score = max(POIDS_GRAVITE.get(a.gravite, 0.5) * a.confiance for a in alertes)
        etat = "ELEVE" if any(a.gravite == G.ELEVEE for a in alertes) else "INHABITUEL"
        explication = (
            "Des comportements techniques inhabituels ont été observés lors des inscriptions. "
            "Ils doivent être examinés par un administrateur et ne déclenchent aucun blocage."
        )
    else:
        score = 0.05 if total else 0.0
        etat = "FAIBLE"
        explication = "Aucune répétition anormale ni rythme automatisé détecté sur les 30 derniers jours."
    contexte = []
    if reseau > 1:
        contexte.append(
            f"Réseau partagé par {reseau} comptes sur 24 h : information de contexte, jamais retenue seule comme indice"
        )
    return {
        "etat": etat,
        "score": round(score, 3),
        "explication": explication,
        "facteurs": facteurs,
        "tentatives_30_jours": total,
        "contexte": contexte,
        "confiance": round(max((a.confiance for a in alertes), default=0.8 if total else 0.5), 2),
    }
