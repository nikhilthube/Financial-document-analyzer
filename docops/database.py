"""Database schema, immutable audit events, and shared session construction."""
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, LargeBinary, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "docops_document"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    filename: Mapped[str] = mapped_column(String(200))
    mime: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(20), index=True)
    payload: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    allow_ai: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    extraction: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    verified_fields: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reference_key: Mapped[str | None] = mapped_column(String(380), nullable=True)
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_key: Mapped[str | None] = mapped_column(String(36), nullable=True)
    __table_args__ = (Index("ix_docops_semantic", "kind", "reference_key"),)


class Audit(Base):
    __tablename__ = "docops_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey(Document.id), index=True)
    event: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(80))
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def record(db, doc_id, event, actor, **data):
    db.add(Audit(document_id=doc_id, event=event, actor=actor, data=data))


def database(url):
    options = {"connect_args":{"check_same_thread":False}} if url.startswith("sqlite:") else {"pool_pre_ping":True}
    engine = create_engine(url, **options)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)
