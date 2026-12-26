import hashlib

from .models import Question

Q = Question.Type


def _melanger(elements, graine):
    return sorted(elements, key=lambda e: hashlib.sha256(f"{graine}|{e['id']}".encode()).hexdigest())


def _ordonner(elements, ordre):
    rangs = {identifiant: i for i, identifiant in enumerate(ordre)}
    return sorted(elements, key=lambda e: rangs.get(e["id"], len(rangs)))


def question(q, contenu, graine):
    vue = {"question_pk": q.pk, "ordre": q.ordre, "type": q.type, "enonce": q.enonce, "points": q.points, "nom": f"q{q.pk}"}
    if q.type == Q.QCM:
        choisis = contenu.get("choix") or []
        vue["multiple"] = q.options.get("multiple")
        vue["choix"] = [{**c, "choisi": c["id"] in choisis} for c in _melanger(q.options["choix"], graine)]
    elif q.type == Q.VRAI_FAUX:
        vue["vrai"] = contenu.get("vrai")
    elif q.type == Q.ASSOCIATION:
        saisies = contenu.get("paires") or {}
        droite = _melanger(q.options["droite"], graine)
        vue["lignes"] = [
            {**g, "choix": [{**d, "choisi": saisies.get(g["id"]) == d["id"]} for d in droite]} for g in q.options["gauche"]
        ]
    elif q.type == Q.CLASSEMENT:
        elements = _melanger(q.options["elements"], graine)
        vue["elements"] = _ordonner(elements, contenu["ordre"]) if contenu.get("ordre") else elements
    else:
        vue["texte"] = contenu.get("texte", "")
    return vue


def reponse(q, contenu):
    if q.type == Q.QCM:
        return [c["texte"] for c in q.options["choix"] if c["id"] in (contenu.get("choix") or [])]
    if q.type == Q.VRAI_FAUX:
        return [{True: "Vrai", False: "Faux"}[contenu["vrai"]]] if contenu.get("vrai") is not None else []
    if q.type == Q.ASSOCIATION:
        droite = {d["id"]: d["texte"] for d in q.options["droite"]}
        paires = contenu.get("paires") or {}
        return [f"{g['texte']} → {droite[paires[g['id']]]}" for g in q.options["gauche"] if paires.get(g["id"]) in droite]
    if q.type == Q.CLASSEMENT:
        textes = {e["id"]: e["texte"] for e in q.options["elements"]}
        ordre = [textes[e] for e in contenu.get("ordre") or []]
        return [" → ".join(ordre)] if ordre else []
    texte = (contenu.get("texte") or "").strip()
    return [texte] if texte else []


def solution(q):
    if q.type == Q.QCM:
        return reponse(q, {"choix": q.solution["bonnes"]})
    if q.type in (Q.VRAI_FAUX, Q.ASSOCIATION, Q.CLASSEMENT):
        return reponse(q, q.solution)
    return q.solution.get("acceptees") or [c["libelle"] for c in q.criteres]
