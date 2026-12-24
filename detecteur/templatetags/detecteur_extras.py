from django import template

register = template.Library()

TONS = {
    "ELEVEE": "ok", "PERTINENTE": "info", "A_CLARIFIER": "attention", "INSUFFISANTE": "neutre",
    "AUCUN": "neutre", "FAVORABLE": "ok", "NEUTRE": "neutre", "ISOLE": "attention", "A_EXAMINER": "alerte",
    "FAIBLE": "ok", "INHABITUEL": "attention", "ELEVE": "alerte",
    "A_TRAITER": "neutre", "PRECISIONS": "info", "ACCEPTEE": "ok", "EN_ATTENTE": "attention", "REFUSEE": "alerte",
    "CONFIRMEE": "ok", "LISTE_ATTENTE": "info", "PROPOSEE": "info", "ANNULEE": "neutre",
}
TONS_GRAVITE = {"FAIBLE": "info", "MOYENNE": "attention", "ELEVEE": "alerte"}
TAMPONS = {"ok": "v", "info": "b", "attention": "k", "alerte": "r", "neutre": "m"}


@register.filter
def ton(code):
    return TONS.get(code or "", "neutre")


@register.filter
def ton_gravite(code):
    return TONS_GRAVITE.get(code or "", "neutre")


@register.filter
def tampon(code):
    return TAMPONS[TONS.get(code or "", "neutre")]


@register.filter
def pct(valeur):
    if valeur is None or valeur == "":
        return None
    return round(float(valeur) * 100)

