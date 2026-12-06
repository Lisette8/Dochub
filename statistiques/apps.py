from django.apps import AppConfig


class StatistiquesConfig(AppConfig):
    name = 'statistiques'

    def ready(self):
        from . import signals  # noqa: F401  (branche le signal de connexion)
