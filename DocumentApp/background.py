"""Process documents after the response, one at a time and in order."""

import logging
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from django.db import connection


logger = logging.getLogger(__name__)
# One worker keeps the order: a deletion must not overtake an indexing.
# shortcut: tasks live in this process, move to Celery (US-20) with several servers
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="documents")
_lock = threading.Lock()
_pending = Counter()


def submit(task):
    """Run a task in the background; its errors only reach the logs."""

    def run():
        try:
            task()
        except Exception:
            logger.exception("Background document task failed")
        finally:
            connection.close()

    _executor.submit(run)


def mark_pending(document_id):
    with _lock:
        _pending[document_id] += 1


def mark_done(document_id):
    with _lock:
        _pending[document_id] -= 1
        if _pending[document_id] <= 0:
            del _pending[document_id]


def pending_ids():
    """Return the documents still being indexed or summarized."""
    with _lock:
        return sorted(_pending)
