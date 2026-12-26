from .models import Defi, ProfilDefis, Question, Reponse, Tentative
from . import participation

ST = Tentative.Statut


def classement(evenement, avec_temps=False):
    meilleures = {}
    tentatives = Tentative.objects.filter(defi__evenement=evenement, statut=ST.CORRIGEE).select_related("defi", "utilisateur")
    for t in tentatives:
        cle = (t.utilisateur_id, t.defi.famille)
        actuelle = meilleures.get(cle)
        if actuelle is None or (t.points, -(t.secondes or 0)) > (actuelle.points, -(actuelle.secondes or 0)):
            meilleures[cle] = t
    lignes = {}
    for (utilisateur_id, _), t in meilleures.items():
        ligne = lignes.setdefault(utilisateur_id, {"utilisateur_id": utilisateur_id, "points": 0, "termines": 0, "secondes": 0})
        ligne["points"] += t.points
        ligne["termines"] += 1
        ligne["secondes"] += t.secondes or 0
    pseudos = dict(ProfilDefis.objects.filter(evenement=evenement).values_list("utilisateur_id", "pseudonyme"))
    for t in meilleures.values():
        if t.utilisateur_id not in pseudos:
            pseudos[t.utilisateur_id] = participation.profil(evenement, t.utilisateur).pseudonyme

    def cle(ligne):
        return (-ligne["points"], -ligne["termines"], ligne["secondes"] if avec_temps else 0)

    resultat = sorted(lignes.values(), key=lambda l: (*cle(l), pseudos[l["utilisateur_id"]].casefold()))
    precedente, rang = None, 0
    for position, ligne in enumerate(resultat, start=1):
        if cle(ligne) != precedente:
            precedente, rang = cle(ligne), position
        ligne["rang"] = rang
        ligne["pseudonyme"] = pseudos[ligne["utilisateur_id"]]
        ligne["minutes"], ligne["reste"] = divmod(ligne["secondes"], 60)
    return resultat


TRANCHES = [(0, 20), (20, 40), (40, 60), (60, 80), (80, 101)]


def statistiques(evenement):
    participation.cloturer_expirees(defi__evenement=evenement)
    tentatives = list(Tentative.objects.filter(defi__evenement=evenement).select_related("defi"))
    soumises = [t for t in tentatives if not t.est_en_cours]
    corrigees = [t for t in tentatives if t.statut == ST.CORRIGEE]
    taux = [t.taux for t in corrigees]
    distribution = [
        {"libelle": f"{bas} – {min(haut, 100)} %", "nombre": sum(bas <= x < haut for x in taux)} for bas, haut in TRANCHES
    ]
    maximum = max((d["nombre"] for d in distribution), default=0)
    for d in distribution:
        d["part"] = round(d["nombre"] * 100 / maximum) if maximum else 0
    questions = {}
    for question_id, points in Reponse.objects.filter(
        tentative__defi__evenement=evenement, tentative__statut=ST.CORRIGEE,
    ).values_list("question_id", "points"):
        questions.setdefault(question_id, []).append(float(points or 0))
    details = []
    for question in Question.objects.filter(pk__in=list(questions)).select_related("defi"):
        notes = questions[question.pk]
        details.append({
            "question": question, "reponses": len(notes),
            "reussite": round(sum(notes) * 100 / (len(notes) * question.points)),
        })
    details.sort(key=lambda d: (d["reussite"], -d["reponses"]))
    return {
        "publies": evenement.defis.filter(statut=Defi.Statut.PUBLIE).count(),
        "commences": len({t.utilisateur_id for t in tentatives}),
        "inscrits": evenement.nombre_participants,
        "soumissions": len(soumises),
        "completion": round(len(soumises) * 100 / len(tentatives)) if tentatives else None,
        "score_moyen": round(sum(taux) / len(taux)) if taux else None,
        "a_verifier": sum(t.statut == ST.A_VERIFIER for t in tentatives),
        "distribution": distribution,
        "difficiles": [d for d in details if d["reussite"] < 100][:5],
    }
