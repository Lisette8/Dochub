from django.core.management.base import BaseCommand

from DocumentApp.rag_search import search_passages


class Command(BaseCommand):
    help = "Affiche les passages Qdrant pour calibrer le seuil RAG."

    def add_arguments(self, parser):
        parser.add_argument("question", help="Question à rechercher dans les documents.")

    def handle(self, *args, **options):
        passages = search_passages(options["question"], ignore_threshold=True)
        if not passages:
            self.stdout.write("Aucun passage retourné par la recherche.")
            return

        for passage in passages:
            beginning = " ".join(passage["text"].split())[:200]
            self.stdout.write(
                "Score cosinus: {score:.4f} | Score de classement: {ranking:.4f} "
                "| Titre: {title} | Page: {page} | Début: {beginning}".format(
                    score=passage["score"],
                    ranking=passage["ranking_score"],
                    title=passage["title"],
                    page=passage["page"] if passage["page"] is not None else "non précisée",
                    beginning=beginning,
                )
            )
