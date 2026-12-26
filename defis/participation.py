from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from evenements.models import Evenement, Participation

from . import correction
from .models import DELAI_BLOCAGE, ConfigurationDefis, Defi, Difficulte, Moment, ProfilDefis, Reponse, Tentative
from .permissions import participe, peut_gerer

ST = Tentative.Statut
TOLERANCE = timedelta(seconds=20)
REUSSITE = 75
DIFFICULTE = 50


class ActionImpossible(Exception):
    pass


def periode(evenement, moment):
    debut = evenement.date_evenement
    if debut is None:
        return None, None
    fin = evenement.date_fin or debut + Evenement.DUREE_PAR_DEFAUT
    if moment == Moment.PENDANT:
        return debut, fin
    return (fin, None) if moment == Moment.APRES else (debut, None)


def disponibilite(defi, maintenant=None):
    maintenant = maintenant or timezone.now()
    debut, fin = periode(defi.evenement, defi.moment)
    if debut is None:
        return "attente", None, None
    if maintenant < debut:
        return "attente", debut, fin
    if fin is not None and maintenant >= fin:
        return "ferme", debut, fin
    return "ouvert", debut, fin


def defis_actifs(evenement):
    return (
        evenement.est_publie
        and ConfigurationDefis.objects.filter(evenement=evenement, active=True).exists()
    )


def evenements_accessibles(utilisateur):
    ids = Participation.objects.filter(
        utilisateur=utilisateur, statut=Participation.Statut.CONFIRMEE,
        evenement__statut=Evenement.Statut.PUBLIE, evenement__configuration_defis__active=True,
    ).values("evenement_id")
    publies = Defi.objects.filter(statut=Defi.Statut.PUBLIE).values("evenement_id")
    return Evenement.objects.filter(pk__in=ids).filter(pk__in=publies).order_by("-date_evenement")


def defi_accessible(utilisateur, pk):
    defi = Defi.objects.select_related("evenement").filter(pk=pk, statut=Defi.Statut.PUBLIE).first()
    if defi is None or not defis_actifs(defi.evenement) or not participe(utilisateur, defi.evenement):
        return None
    return defi


def _etat(defi, tentatives):
    derniere = tentatives[0] if tentatives else None
    if derniere is None:
        return "nouveau", "Non commencé"
    if derniere.statut == ST.EN_COURS:
        return "en-cours", "En cours"
    if derniere.statut == ST.SOUMISE:
        return "soumis", "Soumis"
    if derniere.statut == ST.A_VERIFIER:
        return "verifier", "À vérifier"
    if len(tentatives) >= defi.tentatives_max:
        return "termine", "Terminé"
    return "corrige", "Corrigé"


def cloturer_expirees(**filtres):
    expirees = Tentative.objects.filter(
        statut=ST.EN_COURS, limite_le__lte=timezone.now() - TOLERANCE, **filtres,
    )
    for pk in list(expirees.values_list("pk", flat=True)[:200]):
        _soumettre(pk)


def liste(evenement, utilisateur):
    cloturer_expirees(utilisateur=utilisateur, defi__evenement=evenement)
    defis = list(evenement.defis.filter(statut=Defi.Statut.PUBLIE).prefetch_related("questions"))
    par_defi = {}
    for tentative in Tentative.objects.filter(utilisateur=utilisateur, defi__in=[d.pk for d in defis]).order_by("-numero"):
        par_defi.setdefault(tentative.defi_id, []).append(tentative)
    lignes = []
    for defi in defis:
        defi.evenement = evenement
        tentatives = par_defi.get(defi.pk, [])
        acces, debut, fin = disponibilite(defi)
        code, libelle = _etat(defi, tentatives)
        derniere = tentatives[0] if tentatives else None
        en_cours = derniere is not None and derniere.est_en_cours
        lignes.append({
            "defi": defi, "tentative": derniere, "code": code, "libelle": libelle, "acces": acces, "debut": debut, "fin": fin,
            "restantes": max(0, defi.tentatives_max - len(tentatives)),
            "peut_commencer": acces == "ouvert" and not en_cours and len(tentatives) < defi.tentatives_max,
            "en_cours": en_cours, "conseil": "",
        })
    rang = {d: i for i, d in enumerate(Difficulte.values)}
    config = ConfigurationDefis.objects.filter(evenement=evenement).first()
    if config is not None and config.adaptation:
        _adapter(evenement, utilisateur, lignes, rang)
    return lignes


def _adapter(evenement, utilisateur, lignes, rang):
    ouvertes = [l for l in lignes if l["code"] == "nouveau" and l["peut_commencer"]]
    if not ouvertes:
        return
    corrigees = list(
        Tentative.objects.filter(utilisateur=utilisateur, defi__evenement=evenement, statut=ST.CORRIGEE)
        .select_related("defi").order_by("-corrigee_le", "-pk")[:2]
    )
    if not corrigees:
        cible = min(rang[l["defi"].difficulte] for l in ouvertes)
        raison = "Conseillé pour commencer"
    else:
        niveau, taux = rang[corrigees[0].defi.difficulte], [t.taux for t in corrigees]
        if len(taux) == 2 and min(taux) >= REUSSITE:
            cible, raison = niveau + 1, f"Conseillé : vos deux derniers résultats sont de {taux[1]} % et {taux[0]} %"
        elif taux[0] < DIFFICULTE:
            notions = set(
                Reponse.objects.filter(tentative=corrigees[0], statut=Reponse.Statut.CORRIGEE)
                .exclude(question__notion="").order_by("points").values_list("question__notion", flat=True)[:3]
            )
            communs = [l for l in ouvertes if notions & {q.notion for q in l["defi"].questions.all()} and rang[l["defi"].difficulte] <= niveau]
            if communs:
                notion = sorted(notions & {q.notion for q in communs[0]["defi"].questions.all()})[0]
                communs[0]["conseil"] = f"Conseillé pour revoir : {notion}"
                _en_tete(lignes, communs[0])
                return
            cible, raison = niveau - 1, f"Conseillé pour consolider : votre dernier résultat est de {taux[0]} %"
        else:
            cible, raison = niveau, "Conseillé : même niveau que votre dernier défi"
    choisi = min(ouvertes, key=lambda l: abs(rang[l["defi"].difficulte] - cible))
    choisi["conseil"] = raison
    _en_tete(lignes, choisi)


def _en_tete(lignes, ligne):
    lignes.remove(ligne)
    lignes.insert(0, ligne)


def commencer(defi, utilisateur):
    if disponibilite(defi)[0] != "ouvert":
        raise ActionImpossible("Ce défi n'est pas disponible en ce moment.")
    cloturer_expirees(utilisateur=utilisateur, defi=defi)
    try:
        with transaction.atomic():
            tentatives = list(Tentative.objects.filter(defi=defi, utilisateur=utilisateur).order_by("-numero"))
            if tentatives and tentatives[0].est_en_cours:
                return tentatives[0]
            if len(tentatives) >= defi.tentatives_max:
                raise ActionImpossible("Vous avez utilisé toutes vos tentatives.")
            maintenant = timezone.now()
            limites = [disponibilite(defi, maintenant)[2]]
            if defi.duree_limitee:
                limites.append(maintenant + timedelta(minutes=defi.duree))
            limites = [l for l in limites if l is not None]
            tentative = Tentative.objects.create(
                defi=defi, utilisateur=utilisateur, numero=len(tentatives) + 1, commencee_le=maintenant,
                limite_le=min(limites) if limites else None, points_max=defi.bareme,
            )
            Reponse.objects.bulk_create([Reponse(tentative=tentative, question=q) for q in defi.questions.all()])
            return tentative
    except IntegrityError:
        existante = Tentative.objects.filter(defi=defi, utilisateur=utilisateur, statut=ST.EN_COURS).first()
        if existante is None:
            raise ActionImpossible("Ce défi est déjà commencé.")
        return existante


def lire_formulaire(question, donnees):
    prefixe = f"q{question.pk}"
    if question.type == question.Type.QCM:
        return {"choix": donnees.getlist(prefixe)}
    if question.type == question.Type.VRAI_FAUX:
        return {"vrai": {"vrai": True, "faux": False}.get(donnees.get(prefixe))}
    if question.type == question.Type.ASSOCIATION:
        return {"paires": {e["id"]: donnees.get(f"{prefixe}-{e['id']}", "") for e in question.options["gauche"]}}
    if question.type == question.Type.CLASSEMENT:
        rangs = []
        for element in question.options["elements"]:
            valeur = donnees.get(f"{prefixe}-{element['id']}", "")
            if valeur.isdigit():
                rangs.append((int(valeur), element["id"]))
        attendus = list(range(1, len(question.options["elements"]) + 1))
        return {"ordre": [i for _, i in sorted(rangs)] if sorted(r for r, _ in rangs) == attendus else []}
    return {"texte": donnees.get(prefixe, "")}


def _verrouiller(pk):
    return Tentative.objects.select_for_update().get(pk=pk)


def sauvegarder(tentative, donnees):
    with transaction.atomic():
        verrou = _verrouiller(tentative.pk)
        if not verrou.est_en_cours:
            raise ActionImpossible("Ce défi est déjà soumis.")
        if verrou.limite_le and verrou.limite_le + TOLERANCE <= timezone.now():
            raise ActionImpossible("Le temps est écoulé.")
        for reponse in verrou.reponses.select_related("question"):
            reponse.contenu = correction.nettoyer(reponse.question, lire_formulaire(reponse.question, donnees))
            reponse.save(update_fields=["contenu"])


def _soumettre(pk):
    with transaction.atomic():
        tentative = _verrouiller(pk)
        if not tentative.est_en_cours:
            return False
        maintenant = timezone.now()
        tentative.soumise_le = min(maintenant, tentative.limite_le) if tentative.limite_le else maintenant
        tentative.statut = ST.SOUMISE
        tentative.save(update_fields=["soumise_le", "statut"])
        correction.corriger(tentative)
    return True


def soumettre(tentative, donnees):
    try:
        sauvegarder(tentative, donnees)
    except ActionImpossible:
        if not Tentative.objects.filter(pk=tentative.pk, statut=ST.EN_COURS).exists():
            raise
        _soumettre(tentative.pk)
        raise ActionImpossible("Le temps est écoulé : vos dernières réponses enregistrées ont été soumises.")
    if not _soumettre(tentative.pk):
        raise ActionImpossible("Ce défi est déjà soumis.")


def profil(evenement, utilisateur):
    existant = ProfilDefis.objects.filter(evenement=evenement, utilisateur=utilisateur).first()
    numero = ProfilDefis.objects.filter(evenement=evenement).count() + 1
    while existant is None:
        try:
            with transaction.atomic():
                existant = ProfilDefis.objects.create(
                    evenement=evenement, utilisateur=utilisateur, pseudonyme=f"Participant {numero}",
                )
        except IntegrityError:
            existant = ProfilDefis.objects.filter(evenement=evenement, utilisateur=utilisateur).first()
            numero += 1
    return existant


def peut_voir_classement(utilisateur, evenement, config):
    if peut_gerer(utilisateur, evenement):
        return config is not None and config.classement
    if config is None or not (config.classement and config.active and evenement.est_publie):
        return False
    if config.classement_visibilite == ConfigurationDefis.Visibilite.PUBLIC:
        return True
    return config.classement_visibilite == ConfigurationDefis.Visibilite.PARTICIPANTS and participe(utilisateur, evenement)


def debloquer(evenement):
    limite = timezone.now() - DELAI_BLOCAGE
    bloquees = Tentative.objects.filter(defi__evenement=evenement, statut=ST.SOUMISE, soumise_le__lt=limite)
    for pk in list(bloquees.values_list("pk", flat=True)[:50]):
        with transaction.atomic():
            tentative = _verrouiller(pk)
            tentative.reponses.filter(statut=Reponse.Statut.A_CORRIGER).update(statut=Reponse.Statut.A_VERIFIER)
            correction.actualiser(tentative)
        if tentative.statut == ST.A_VERIFIER:
            correction.prevenir_organisateurs(tentative)
