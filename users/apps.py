from django.apps import AppConfig


class UsersConfig(AppConfig):
    name = 'users'
    verbose_name = "Comptes"

    def ready(self):
        from . import journal  # noqa: F401
