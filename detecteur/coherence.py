from . import texte
from .clarification import analyser_reponse

SEUIL_ELEVE = 0.6
SEUIL_PERTINENT = 0.35
SEUIL_FACTEUR = 0.35

ELEVEE, PERTINENTE, A_CLARIFIER, INSUFFISANTE = "ELEVEE", "PERTINENTE", "A_CLARIFIER", "INSUFFISANTE"


def texte_evenement(evenement):
    morceaux = [
        evenement.titre, evenement.categorie_libelle, evenement.domaine, evenement.competences_visees,
        evenement.objectifs, evenement.prerequis, evenement.description,
    ]
    return " · ".join(m.strip() for m in morceaux if m and m.strip())


def texte_cle_evenement(evenement):
    morceaux = [evenement.titre, evenement.domaine, evenement.competences_visees, evenement.objectifs]
    return " ".join(m for m in morceaux if m)


def sujet_evenement(evenement):
    if evenement.domaine:
        return evenement.domaine.strip()
    domaines = sorted(texte.domaines_cites(texte_cle_evenement(evenement)))
    if domaines:
        return domaines[0].lower()
    return f"« {evenement.titre} »"


def _joindre(valeurs):
    return ", ".join(str(v).strip() for v in valeurs if str(v).strip())


def segments_fiche(fiche):
    if fiche is None:
        return []
    segments = [
        ("domaines", "Domaines", "acquis", _joindre([fiche.domaine_principal, *fiche.domaines_secondaires])),
        ("presentation", "Présentation", "acquis", _joindre([fiche.titre, fiche.resume])),
        ("competences", "Compétences techniques", "acquis", _joindre(fiche.competences_techniques)),
        ("formations", "Parcours académique", "acquis", " ; ".join(
            _joindre([f.get("diplome", ""), f.get("domaine", "")]) for f in fiche.formations
        )),
        ("experiences", "Expériences", "acquis", " ; ".join(
            _joindre([e.get("poste", ""), e.get("description", "")]) for e in fiche.experiences
        )),
    ]
    for projet in fiche.projets:
        segments.append((
            "projet", f"Projet « {projet.get('titre', '').strip() or 'sans titre'} »", "acquis",
            _joindre([projet.get("titre", ""), projet.get("description", ""), *projet.get("technologies", [])]),
        ))
    segments += [
        ("apprentissages", "Domaines d'apprentissage souhaités", "aspiration", _joindre(fiche.apprentissages)),
        ("objectifs", "Objectifs professionnels", "aspiration", fiche.objectifs or ""),
        ("interets", "Centres d'intérêt", "aspiration", _joindre(fiche.centres_interet)),
    ]
    return [s for s in segments if s[3].strip()]


def _manquants(fiche):
    if fiche is None:
        return ["Aucune fiche profil"]
    manquants = []
    if not fiche.domaine_principal.strip():
        manquants.append("Domaine principal non renseigné")
    if len(fiche.competences_techniques) == 0:
        manquants.append("Aucune compétence technique")
    if not fiche.apprentissages and not fiche.objectifs.strip():
        manquants.append("Aucun objectif d'apprentissage ni objectif professionnel")
    if not fiche.experiences and not fiche.projets:
        manquants.append("Aucune expérience ni projet")
    if not fiche.formations:
        manquants.append("Parcours académique non renseigné")
    return manquants


def _question(fiche, evenement):
    sujet = sujet_evenement(evenement)
    if fiche is not None and fiche.domaine_principal.strip():
        return (
            f"Votre profil indique principalement le domaine « {fiche.domaine_principal.strip()} », tandis que "
            f"cet événement porte sur {sujet}. Pourriez-vous nous expliquer votre objectif en participant à "
            f"« {evenement.titre} » ?"
        )
    return f"Pourriez-vous nous expliquer votre objectif en participant à « {evenement.titre} » ?"


def _detail_facteur(trouves, communs, score_sem):
    elements = []
    if communs:
        elements.append("domaine commun : " + ", ".join(communs))
    if trouves:
        elements.append("termes communs : " + ", ".join(trouves))
    if score_sem > 0:
        elements.append(f"proximité de sens {round(score_sem * 100)} %")
    return " · ".join(elements)


def analyser(fiche, evenement, reponse="", charger=True):
    reference = texte_evenement(evenement)
    cible_termes = texte.termes(reference)
    cible_domaines = texte.domaines_cites(f"{reference} {evenement.domaine}")
    segments = segments_fiche(fiche)
    manquants = _manquants(fiche)

    cle = texte_cle_evenement(evenement)
    sims = texte.similarites([s[3] for s in segments], reference, cle, charger=charger) if segments else None
    mode = "semantique" if sims is not None else "lexical"

    evalues = []
    for index, (cle, libelle, groupe, contenu) in enumerate(segments):
        score_lex, trouves, communs = texte.score_lexical(contenu, cible_termes, cible_domaines)
        similarite = sims[index] if sims is not None else None
        score_sem = texte.normaliser_similarite(similarite, contenu) if similarite is not None else 0.0
        evalues.append({
            "cle": cle, "libelle": libelle, "groupe": groupe,
            "score": round(max(score_lex, score_sem), 3),
            "detail": _detail_facteur(trouves, communs, score_sem),
        })

    analyse_reponse = None
    if reponse.strip():
        analyse_reponse = analyser_reponse(reponse, reference, cible_termes, cible_domaines, charger=charger, cle=cle)
        details = []
        if analyse_reponse["intentions"]:
            details.append("objectif : " + ", ".join(analyse_reponse["intentions"]).lower())
        if analyse_reponse["liens"] or analyse_reponse["domaines"]:
            details.append("lien avec le sujet : " + ", ".join(analyse_reponse["domaines"] + analyse_reponse["liens"]))
        evalues.append({
            "cle": "reponse", "libelle": "Réponse de clarification", "groupe": "aspiration",
            "score": analyse_reponse["score"], "detail": " · ".join(details),
        })

    tries = sorted((e["score"] for e in evalues), reverse=True)
    score = tries[0] + 0.15 * tries[1] if len(tries) > 1 else (tries[0] if tries else 0.0)
    score = round(min(0.95, score), 3)

    facteurs = sorted((e for e in evalues if e["score"] >= SEUIL_FACTEUR), key=lambda e: e["score"], reverse=True)
    meilleur_acquis = max((e["score"] for e in evalues if e["groupe"] == "acquis"), default=0.0)
    meilleure_aspiration = max((e["score"] for e in evalues if e["groupe"] == "aspiration"), default=0.0)

    fiche_vide = fiche is None or fiche.est_vide
    peu_informative = len(segments) < 2
    reponse_utile = bool(analyse_reponse and analyse_reponse["pertinente"])

    if score >= SEUIL_ELEVE:
        etat = ELEVEE
    elif score >= SEUIL_PERTINENT:
        etat = PERTINENTE
    elif (fiche_vide or peu_informative) and not reponse_utile:
        etat = INSUFFISANTE
    else:
        etat = A_CLARIFIER

    points = []
    if evenement.niveau_requis == "AVANCE" and meilleur_acquis < SEUIL_FACTEUR:
        points.append("Niveau avancé demandé : aucun acquis directement lié dans la fiche")
    if analyse_reponse and not analyse_reponse["pertinente"]:
        points.append("La réponse reçue ne précise pas d'objectif lié à l'événement")

    if etat == INSUFFISANTE:
        explication = (
            "La fiche profil ne contient pas assez d'éléments pour estimer la correspondance. "
            "Cette absence d'information n'est pas un indice de fraude."
        )
    elif etat == A_CLARIFIER:
        explication = (
            "Les éléments de la fiche ne permettent pas de relier clairement le parcours du participant au sujet "
            "de l'événement. Une différence de domaine n'est pas un motif de refus."
        )
    elif meilleure_aspiration > meilleur_acquis:
        explication = (
            "La correspondance repose sur les objectifs et les intérêts déclarés du participant, "
            "indépendamment de son domaine initial."
        )
    else:
        explication = "Le parcours et les compétences du participant recoupent le contenu de l'événement."

    if not (evenement.domaine or evenement.competences_visees or evenement.objectifs):
        manquants.append("Profil recherché de l'événement non renseigné")

    completude = 0 if fiche is None else fiche.pourcentage
    confiance = 0.6 * completude / 100 + (0.25 if mode == "semantique" else 0.12)
    if evenement.domaine or evenement.competences_visees or evenement.objectifs:
        confiance += 0.1
    if reponse_utile:
        confiance += 0.1
    confiance = round(max(0.05, min(0.95, confiance)), 2)

    return {
        "etat": etat,
        "score": score,
        "confiance": confiance,
        "mode": mode,
        "explication": explication,
        "facteurs": facteurs,
        "segments": evalues,
        "manquants": manquants,
        "points": points,
        "completude": completude,
        "question": _question(fiche, evenement) if etat in (A_CLARIFIER, INSUFFISANTE) else "",
        "reponse": analyse_reponse,
    }
