from . import texte

INTENTIONS = {
    "apprentissage": (
        "Apprendre ou se former",
        ["apprendre", "apprentissage", "former", "formation", "initier", "initiation", "comprendre", "maitriser",
         "ameliorer", "progresser", "monter", "decouvrir", "debuter", "debutant", "learn", "learning", "etudier"],
        "Je souhaite apprendre et me former sur ce sujet.",
    ),
    "reconversion": (
        "Reconversion professionnelle",
        ["reconversion", "reconvertir", "changer", "carriere", "metier", "orienter", "orientation", "transition"],
        "Je prépare une reconversion professionnelle vers ce domaine.",
    ),
    "curiosite": (
        "Curiosité professionnelle",
        ["curieux", "curieuse", "curiosite", "interesse", "interessee", "interet", "passion", "passionne", "explorer"],
        "Ce sujet m'intéresse et je veux le découvrir par curiosité.",
    ),
    "interdisciplinaire": (
        "Projet interdisciplinaire",
        ["projet", "appliquer", "application", "relier", "lier", "combiner", "domaine", "secteur", "utiliser",
         "proteger", "securiser", "ameliorer", "patients", "clients", "entreprise", "travail"],
        "Je veux appliquer ce sujet à mon propre domaine ou à un projet.",
    ),
    "collaboration": (
        "Collaboration et réseau",
        ["equipe", "collaborer", "collaboration", "rencontrer", "rencontre", "reseau", "networking", "partager",
         "echanger", "ensemble"],
        "Je souhaite collaborer et rencontrer d'autres participants.",
    ),
    "competences": (
        "Acquérir des compétences",
        ["competence", "competences", "savoir", "pratique", "pratiquer", "experience", "outil", "outils",
         "technique", "techniques", "skills"],
        "Je veux acquérir des compétences pratiques.",
    ),
}


def _intentions_lexicales(mots):
    trouvees = []
    for code, (libelle, cles, _) in INTENTIONS.items():
        if any(texte.proches(m, c) for m in mots for c in cles if len(c) >= 4 or m == c):
            trouvees.append(code)
    return trouvees


def analyser_reponse(reponse, evenement_texte, cible_termes, cible_domaines, charger=True, cle=""):
    reponse = (reponse or "").strip()
    if not reponse:
        return {"pertinente": False, "score": 0.0, "intentions": [], "liens": [], "domaines": [], "mode": "aucun"}
    mots = texte.mots(reponse)
    intentions = _intentions_lexicales(mots)
    score_sujet, liens, domaines = texte.score_lexical(reponse, cible_termes, cible_domaines)
    mode = "lexical"
    prototypes = [INTENTIONS[c][2] for c in INTENTIONS]
    sims = texte.similarites([reponse], evenement_texte, cle, charger=charger)
    if sims is not None:
        mode = "semantique"
        score_sujet = max(score_sujet, texte.normaliser_similarite(sims[0], reponse))
        sims_intentions = texte.similarites(prototypes, reponse, charger=charger) or []
        for code, valeur in zip(INTENTIONS, sims_intentions):
            if valeur >= 0.55 and code not in intentions:
                intentions.append(code)
    lien_sujet = score_sujet >= 0.35 or bool(domaines)
    if lien_sujet and intentions:
        score = max(0.7, score_sujet)
    elif lien_sujet:
        score = max(0.5, score_sujet)
    elif intentions:
        score = 0.5
    else:
        score = score_sujet
    return {
        "pertinente": score >= 0.5,
        "score": round(min(1.0, score), 3),
        "intentions": [INTENTIONS[c][0] for c in intentions],
        "liens": liens,
        "domaines": domaines,
        "mode": mode,
    }
