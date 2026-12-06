"""Celery worker entry point."""
from functools import lru_cache

from celery import Celery
from celery.signals import worker_process_init
from sqlalchemy.exc import OperationalError

from docops.config import Settings
from docops.database import database
from docops.jobs import process

celery = Celery("ledgerlens_docops", broker=Settings.from_env().broker_url)
celery.conf.update(task_ignore_result=True, task_acks_late=True, worker_prefetch_multiplier=1,
                   task_reject_on_worker_lost=True, broker_connection_retry_on_startup=True,
                   task_soft_time_limit=760, task_time_limit=820,
                   broker_transport_options={"visibility_timeout":1020})


@lru_cache(maxsize=1)
def worker_database():
    return database(Settings.from_env().db_url)


@worker_process_init.connect
def clear_engine(**kwargs):
    worker_database.cache_clear()


@celery.task(name="docops.process", autoretry_for=(OperationalError,), retry_backoff=True, retry_kwargs={"max_retries":4})
def process_document(doc_id):
    settings = Settings.from_env()
    _, sessions = worker_database()
    return process(sessions, settings, doc_id)
