import logging
import threading

from django.conf import settings
from django.db import connection, transaction

logger = logging.getLogger(__name__)
_places = threading.BoundedSemaphore(2)


def _executer(fonction, args):
    with _places:
        try:
            fonction(*args)
        except Exception:
            logger.exception("Tâche %s impossible.", fonction.__name__)
        finally:
            connection.close()


def lancer(fonction, *args):
    if settings.DEFIS_ASYNCHRONE:
        transaction.on_commit(
            lambda: threading.Thread(target=_executer, args=(fonction, args), daemon=True).start()
        )
    else:
        transaction.on_commit(lambda: fonction(*args))
