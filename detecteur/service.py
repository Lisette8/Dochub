import logging
import threading

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import connection, transaction
from django.utils import timezone

from evenements import inscriptions
from evenements import services as services_evenements
from evenements.models import Evenement, Notification, Participation

from . import coherence, historique, technique
from .models import AnalyseInscription, JournalAudit, TentativeInscription

logger = logging.getLogger(__name__)

S = Participation.Statut
ACTIVES = [S.CONFIRMEE, S.LISTE_ATTENTE, S.PROPOSEE]
C = AnalyseInscription.Clarification
T = AnalyseInscription.Traitement


def tracer(acteur, action, resume, evenement=None, participation=None, motif=""):
    try:
        JournalAudit.objects.create(
            acteur=acteur if getattr(acteur, "is_authenticated", False) else None,
            action=action, resume=resume[:255], motif=(motif or "")[:500],
            evenement=evenement, participation=participation,
        )
    except Exception:
        logger.exception("Journal d'audit indisponible.")


def fiche_de(utilisateur):
    try:
        return utilisateur.fiche_profil
    except ObjectDoesNotExist:
        return None


def _appliquer_historique(analyse, utilisateur, evenement_id):
    resultat = historique.analyser(utilisateur, exclure_evenement_id=evenement_id)
    analyse.historique = resultat["etat"]
    analyse.historique_details = resultat


def _appliquer_risque(analyse, utilisateur_id, evenement_id):
    resultat = technique.analyser(utilisateur_id, evenement_id)
    analyse.risque = resultat["etat"]
    analyse.risque_score = resultat["score"]
    analyse.risque_details = resultat


def calculer(analyse, charger=True):
    participation = analyse.participation
    evenement, utilisateur = participation.evenement, participation.utilisateur
    try:
        resultat = coherence.analyser(fiche_de(utilisateur), evenement, analyse.reponse, charger=charger)
        _appliquer_historique(analyse, utilisateur, evenement.pk)
        _appliquer_risque(analyse, utilisateur.pk, evenement.pk)
    except Exception:
        logger.exception("Analyse de l'inscription %s impossible.", participation.pk)
        analyse.statut = AnalyseInscription.Statut.ERREUR
        analyse.save()
        return analyse
    analyse.coherence = resultat["etat"]
    analyse.coherence_score = resultat["score"]
    analyse.coherence_confiance = resultat["confiance"]
    analyse.coherence_details = resultat
    analyse.mode = resultat["mode"]
    if resultat["question"] and analyse.clarification == C.AUCUNE:
        analyse.clarification = C.PROPOSEE
        analyse.question = resultat["question"]
    elif not resultat["question"] and analyse.clarification == C.PROPOSEE:
        analyse.clarification = C.AUCUNE
        analyse.question = ""
    analyse.statut = AnalyseInscription.Statut.TERMINEE
    analyse.analyse_le = timezone.now()
    analyse.save()
    return analyse


def _calculer_en_fond(analyse_id):
    try:
        analyse = AnalyseInscription.objects.select_related(
            "participation__evenement", "participation__utilisateur",
        ).get(pk=analyse_id)
        calculer(analyse, charger=True)
    except Exception:
        logger.exception("Analyse en arrière-plan impossible (%s).", analyse_id)
    finally:
        connection.close()


def planifier(analyse):
    if analyse.mode == "semantique" or not getattr(settings, "DETECTEUR_ASYNCHRONE", True):
        return
    from evenements import semantique

    if not semantique.actif():
        return
    transaction.on_commit(
        lambda: threading.Thread(target=_calculer_en_fond, args=(analyse.pk,), daemon=True).start()
    )


def preparer(participation):
    analyse, creee = AnalyseInscription.objects.select_related(
        "participation__evenement", "participation__utilisateur",
    ).get_or_create(participation=participation)
    if not creee and analyse.traitement in (T.REFUSEE, T.ACCEPTEE, T.EN_ATTENTE):
        analyse.traitement = T.A_TRAITER
        analyse.motif_decision = ""
        analyse.decide_par = None
        analyse.decide_le = None
    analyse.participation = participation
    calculer(analyse, charger=False)
    planifier(analyse)
    return analyse


def apres_inscription(participation):
    try:
        analyse = preparer(participation)
        tracer(None, JournalAudit.Action.ANALYSE, "Analyse préparée à l'inscription",
               evenement=participation.evenement, participation=participation)
        return analyse
    except Exception:
        logger.exception("Préparation de l'analyse impossible pour la participation %s.", participation.pk)
        return None


def obtenir(participation, recalculer=False):
    analyse = AnalyseInscription.objects.filter(participation=participation).first()
    if analyse is None:
        analyse = AnalyseInscription(participation=participation)
        recalculer = True
    analyse.participation = participation
    fiche = fiche_de(participation.utilisateur)
    perimee = (
        analyse.statut != AnalyseInscription.Statut.TERMINEE
        or analyse.analyse_le is None
        or (fiche is not None and fiche.modifie_le and fiche.modifie_le > analyse.analyse_le)
        or participation.evenement.updated_at > analyse.analyse_le
        or analyse.mode != "semantique"
    )
    if recalculer or perimee:
        calculer(analyse, charger=True)
    return analyse


def actualiser(utilisateur_ids):
    analyses = AnalyseInscription.objects.filter(
        participation__utilisateur_id__in=list(utilisateur_ids), participation__statut__in=ACTIVES,
    ).select_related("participation__evenement", "participation__utilisateur")
    for analyse in analyses:
        try:
            p = analyse.participation
            _appliquer_historique(analyse, p.utilisateur, p.evenement_id)
            _appliquer_risque(analyse, p.utilisateur_id, p.evenement_id)
            analyse.save(update_fields=[
                "historique", "historique_details", "risque", "risque_score", "risque_details", "maj_le",
            ])
        except Exception:
            logger.exception("Mise à jour des indicateurs impossible (%s).", analyse.pk)


def enregistrer_tentative(request, evenement_id, action, succes=True, motif=""):
    try:
        utilisateur = request.user
        if not utilisateur.is_authenticated or utilisateur.is_admin:
            return None
        if not Evenement.objects.filter(pk=evenement_id).exists():
            return None
        tentative = TentativeInscription.objects.create(
            utilisateur=utilisateur, evenement_id=evenement_id, action=action, succes=succes,
            motif_echec=(motif or "")[:120],
            empreinte_reseau=technique.empreinte(technique.adresse_ip(request)),
            empreinte_navigateur=technique.empreinte(request.META.get("HTTP_USER_AGENT", "")[:300]),
        )
        nouvelles = technique.evaluer(tentative)
        concernes = {utilisateur.pk}
        for alerte in nouvelles:
            concernes.update(alerte.details.get("comptes", []))
            tracer(None, JournalAudit.Action.ALERTE,
                   f"{alerte.libelle} · {alerte.nb_tentatives} tentatives", evenement=alerte.evenement)
        actualiser(concernes)
        return tentative
    except Exception:
        logger.exception("Tentative d'inscription non enregistrée.")
        return None


def repondre(analyse, reponse, utilisateur):
    analyse.reponse = reponse.strip()[:2000]
    analyse.reponse_le = timezone.now()
    analyse.clarification = C.REPONDUE
    if analyse.traitement == T.PRECISIONS:
        analyse.traitement = T.A_TRAITER
    calculer(analyse, charger=False)
    planifier(analyse)
    tracer(utilisateur, JournalAudit.Action.REPONSE, "Réponse à la question de clarification",
           evenement=analyse.participation.evenement, participation=analyse.participation)
    return analyse


def ignorer(analyse):
    analyse.clarification = C.IGNOREE
    analyse.save(update_fields=["clarification", "maj_le"])
    return analyse


def demander_precisions(analyse, administrateur, question):
    participation = analyse.participation
    evenement = participation.evenement
    analyse.question = question.strip() or coherence._question(fiche_de(participation.utilisateur), evenement)
    analyse.clarification = C.DEMANDEE
    analyse.traitement = T.PRECISIONS
    analyse.save(update_fields=["question", "clarification", "traitement", "maj_le"])
    services_evenements.notifier(
        [participation.utilisateur], evenement, Notification.Type.PRECISIONS,
        f"Précisions demandées : {evenement.titre}",
        f"L'organisateur de « {evenement.titre} » vous pose une question au sujet de votre inscription. "
        "Vous pouvez y répondre depuis la page de l'événement.",
    )
    tracer(administrateur, JournalAudit.Action.PRECISIONS, "Précisions demandées au participant",
           evenement=evenement, participation=participation)
    return analyse


def decider(analyse, administrateur, decision, motif=""):
    participation = analyse.participation
    evenement = participation.evenement
    if decision == T.REFUSEE and participation.statut in ACTIVES:
        inscriptions.desinscrire(evenement.pk, participation.utilisateur, par_admin=True)
        participation.refresh_from_db()
    analyse.traitement = decision
    analyse.motif_decision = (motif or "").strip()[:500]
    analyse.decide_par = administrateur
    analyse.decide_le = timezone.now()
    analyse.save(update_fields=["traitement", "motif_decision", "decide_par", "decide_le", "maj_le"])
    tracer(administrateur, JournalAudit.Action.DECISION, f"Décision : {analyse.get_traitement_display()}",
           evenement=evenement, participation=participation, motif=analyse.motif_decision)
    return analyse
