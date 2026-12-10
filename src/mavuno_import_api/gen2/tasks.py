"""Celery tasks. Redis only says which row to look at; the row says what to do.

A task carries an id and nothing else, and the worker reads the row's state
before acting, so a stale backlog cannot run a row that has since failed. The
periodic dispatch re-sends what is due, so a lost message only delays a row.
"""
import logging
from functools import lru_cache

from ..celery_app import celery_app
from .approver import AweClient, run_reviews
from .config import get_settings
from .db import _session_maker, session_scope
from .queue.jobs import due
from .states import RUNNABLE_STATES
from .worker import Context, build_context, process, sweep_waiting

_logger = logging.getLogger("mavuno_import_api.gen2.tasks")


@lru_cache
def context() -> Context:
    from .setup import ensure_ready
    # httpx logs every URL, and a signed file link is a credential.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ensure_ready()
    return build_context(get_settings())


@celery_app.task(name="mavuno_import_api.gen2.process_submission", acks_late=True, ignore_result=True)
def process_submission(submission_id: int) -> None:
    for released in process(submission_id, context()):
        process_submission.delay(released)


@celery_app.task(name="mavuno_import_api.gen2.dispatch_due", ignore_result=True)
def dispatch_due() -> None:
    settings = get_settings()
    with session_scope() as session:
        sweep_waiting(session, context())
        ids = due(session, RUNNABLE_STATES, settings.dispatch_batch_size)
    for submission_id in ids:
        process_submission.delay(submission_id)


@lru_cache
def awe_client() -> AweClient:
    return AweClient(get_settings(), context().http)


@celery_app.task(name="mavuno_import_api.gen2.review_approvals", ignore_result=True)
def review_approvals() -> None:
    with _session_maker()() as session:
        run_reviews(session, awe_client(), context().register.engine)


def enqueue(submission_ids: list[int]) -> None:
    """Called after commit. If Redis is down the rows wait for the next dispatch."""
    try:
        for submission_id in submission_ids:
            process_submission.delay(submission_id)
    except Exception as error:
        _logger.warning("not queued now, the next dispatch sends them: %s", type(error).__name__)
