"""Durable DB claims; Redis/Celery messages carry an ID, never document bytes."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import undefer

from docops.database import Document, record, utcnow
from docops.domain import identity
from docops.extract import extract

LEASE_MINUTES = 15
ATTEMPT_LIMIT = 4


def process(sessions, settings, doc_id, extractor=extract):
    now = utcnow()
    claim = str(uuid4())
    with sessions.begin() as db:
        changed = db.execute(update(Document).where(
            Document.id == doc_id, Document.attempts < ATTEMPT_LIMIT,
            or_(Document.status == "queued", and_(Document.status == "processing", Document.lease_until <= now)),
        ).values(status="processing", lease_until=now+timedelta(minutes=LEASE_MINUTES), lease_key=claim,
                 updated_at=now, version=Document.version+1, attempts=Document.attempts+1, error=None))
        if changed.rowcount != 1:
            return "ignored"
        record(db, doc_id, "processing", "worker")
        doc = db.scalar(select(Document).where(Document.id == doc_id).options(undefer(Document.payload)))
        data = (doc.kind, doc.payload, doc.mime, doc.allow_ai)
    try:
        result = extractor(*data, settings)
        outcome = {
            "status":"needs_review", "extraction":result.model_dump(mode="json"),
            "reference_key":identity(data[0], result.fields),
        }
    except Exception:
        outcome = {"status":"failed", "error":"Processing could not finish. Check the input and worker configuration."}
    with sessions.begin() as db:
        change = db.execute(update(Document).where(Document.id == doc_id, Document.lease_key == claim).values(
            **outcome, lease_key=None, lease_until=None, updated_at=utcnow(), version=Document.version+1))
        if change.rowcount != 1:
            return "expired"
        record(db, doc_id, outcome["status"], "worker")
    return outcome["status"]
