from django.apps import AppConfig


class EvenementsConfig(AppConfig):
    name = 'evenements'

    def ready(self):
        from . import signaux
