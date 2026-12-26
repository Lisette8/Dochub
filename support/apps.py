import os
import sys
import threading

from django.apps import AppConfig


class SupportConfig(AppConfig):
    name = 'support'

    def ready(self):
        # US64 : charge (et au besoin télécharge) le modèle d'embeddings dès le démarrage du serveur,
        # pour que la première recherche de tickets similaires ne soit pas bloquée.
        # shortcut: RUN_MAIN n'existe qu'avec le rechargement automatique de runserver ; en production (gunicorn), à adapter.
        if sys.argv[1:2] == ["runserver"] and os.environ.get("RUN_MAIN") == "true":
            from evenements import semantique
            threading.Thread(target=semantique.encoder, args=(["échauffement"],), daemon=True).start()
