"""US64 : tickets de l'utilisateur et documents proches d'une demande, avant son envoi."""
from django.conf import settings
from django.urls import reverse

from DocumentApp import rag_search
from evenements import semantique

from .models import Ticket

MAX = 3  # résultats affichés par catégorie


def tickets_proches(utilisateur, texte):
    """Ses propres tickets les plus proches (jamais ceux des autres : leur contenu est privé)."""
    tickets = list(Ticket.objects.filter(auteur=utilisateur).order_by("-created_at")[:50])
    if not tickets:
        return []
    vecteurs = semantique.encoder([texte] + [f"{t.titre}. {t.description}" for t in tickets])
    if vecteurs is None:  # modèle d'embeddings indisponible
        return []
    scores = vecteurs[1:] @ vecteurs[0]
    trouves = sorted(
        ((float(s), t) for s, t in zip(scores, tickets) if s >= settings.SUPPORT_SIMILARITE_SEUIL),
        key=lambda x: -x[0],
    )[:MAX]
    return [
        {
            "titre": t.titre,
            "statut": t.get_statut_display(),
            "url": reverse("support:detail", args=[t.pk]),
            "score": round(s * 100),
        }
        for s, t in trouves
    ]


def documents_proches(texte):
    """Documents de la base documentaire (recherche vectorielle Qdrant du module Documents)."""
    resultat = rag_search.search_documents(texte)
    return [
        {"titre": d["title"], "url": d["url"], "score": round(d["best_score"] * 100)}
        for d in resultat["documents"]
        if d["relevance"] != "low"
    ][:MAX]
