from django import template

from defis import participation
from defis.models import Defi, Reponse, Ressource
from defis.permissions import participe, peut_gerer

register = template.Library()


@register.filter
def gerable(evenement, utilisateur):
    return peut_gerer(utilisateur, evenement)


@register.inclusion_tag("defis/_fiche.html")
def defis_fiche(evenement, utilisateur):
    if peut_gerer(utilisateur, evenement):
        return {
            "gestion": True, "evenement": evenement, "ressources": evenement.ressources.count(),
            "publies": evenement.defis.filter(statut=Defi.Statut.PUBLIE).count(),
            "brouillons": evenement.defis.filter(statut=Defi.Statut.BROUILLON).count(),
            "verifications": Reponse.objects.filter(
                tentative__defi__evenement=evenement, statut=Reponse.Statut.A_VERIFIER,
            ).count(),
        }
    if not participation.defis_actifs(evenement):
        return {}
    lignes = participation.liste(evenement, utilisateur) if participe(utilisateur, evenement) else []
    return {
        "evenement": evenement, "lignes": lignes[:4], "total": len(lignes),
        "classement": participation.peut_voir_classement(utilisateur, evenement, evenement.configuration_defis),
    }


@register.filter
def ton_analyse(ressource):
    A = Ressource.Analyse
    if ressource.est_bloquee or ressource.analyse in (A.ECHEC, A.INACCESSIBLE):
        return "alerte"
    return {A.TERMINEE: "ok", A.PARTIELLE: "attention"}.get(ressource.analyse, "info")


@register.filter
def ton_etat(code):
    return {"corrige": "ok", "termine": "ok", "verifier": "attention", "en-cours": "info", "soumis": "info"}.get(code, "neutre")


@register.filter
def nombre(valeur):
    return f"{valeur:f}".rstrip("0").rstrip(".").replace(".", ",") if valeur is not None else "–"
