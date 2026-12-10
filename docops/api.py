"""Authenticated upload, verification, reconciliation and exports."""
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
import csv
import hashlib
import json
import secrets
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from kombu.exceptions import OperationalError as BrokerError
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError

from docops.config import Settings
from docops.database import Audit, Base, Document, database, record, utcnow
from docops.domain import Kind, Review, Status, identity, validate_fields
from docops.extract import MAX_FILE, InvalidDocument, png, sniff
from docops.jobs import ATTEMPT_LIMIT
from reconciliation import Evidence, Invoice, export_queue, parse_po_csv, reconcile, ref

STATIC = Path(__file__).parent / "static"


def normalized_time(value):
    if not value:
        return None
    return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).isoformat()


def safe_filename(name):
    return "".join(c for c in (name or "document").replace("\\","/").split("/")[-1] if c.isprintable())[:200] or "document"


def safe_csv(value):
    text = "" if value is None else str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text


def download(content, mime, filename):
    return Response(content, media_type=mime, headers={"Content-Disposition":f'attachment; filename="{filename}"'})


def create_app(settings=None, dispatch=None):
    settings = settings or Settings.from_env()
    if dispatch is None:
        from docops.celery_app import process_document
        dispatch = lambda key: process_document.apply_async(args=[key], retry=False)

    engine, sessions = database(settings.db_url)

    @asynccontextmanager
    async def lifespan(_):
        Base.metadata.create_all(engine)
        yield
        engine.dispose()

    app = FastAPI(title="LedgerLens DocOps", version="1.0.0", lifespan=lifespan)
    app.state.sessions = sessions
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def protect(request, call_next):
        try:
            length = int(request.headers.get("content-length", 0))
        except ValueError:
            return JSONResponse({"detail":"Invalid content length."}, status_code=400)
        if length > MAX_FILE + 512_000:
            return JSONResponse({"detail":"Request exceeds the upload limit."}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    def principal(authorization: str | None = Header(default=None)):
        typ, sep, token = (authorization or "").partition(" ")
        if typ.lower() != "bearer" or not sep or not 1 <= len(token) <= 512:
            raise HTTPException(401, "Bearer token required.", headers={"WWW-Authenticate":"Bearer"})
        if settings.operator_token and secrets.compare_digest(token.encode(), settings.operator_token.encode()):
            return "operator", "operator"
        for who, key in settings.reviewers.items():
            if secrets.compare_digest(token.encode(), key.encode()):
                return "reviewer", who
        raise HTTPException(401, "Invalid credentials.", headers={"WWW-Authenticate":"Bearer"})

    def operator(user=Depends(principal)):
        if user[0] != "operator":
            raise HTTPException(403, "Operator access required.")
        return user[1]

    def reviewer(user=Depends(principal)):
        if user[0] != "reviewer":
            raise HTTPException(403, "Reviewer access required.")
        return user[1]

    def existing(db, key):
        obj = db.get(Document, key)
        if not obj:
            raise HTTPException(404, "Document not found.")
        return obj

    def duplicates(db, obj):
        if not obj.reference_key:
            return []
        sql = select(Document.id).where(Document.id != obj.id, Document.kind == obj.kind,
            Document.reference_key == obj.reference_key, Document.status.in_(["needs_review","verified"]))
        return list(db.scalars(sql.order_by(Document.created_at,Document.id).limit(20)))

    def verified_duplicate_batch(db, docs):
        keys = {(obj.kind, obj.reference_key) for obj in docs if obj.reference_key}
        if not keys:
            return {}
        by_key = defaultdict(list)
        # Keep one extra candidate so excluding the current document still
        # leaves the first 20 matches, even if that document is in the list.
        rank = func.row_number().over(
            partition_by=(Document.kind, Document.reference_key),
            order_by=(Document.created_at, Document.id),
        ).label("rank")
        ranked = select(Document.kind, Document.reference_key, Document.id, rank).where(
            Document.status == "verified",
            tuple_(Document.kind, Document.reference_key).in_(sorted(keys)),
        ).subquery()
        for kind, ref_key, key in db.execute(
            select(ranked.c.kind, ranked.c.reference_key, ranked.c.id)
            .where(ranked.c.rank <= 21).order_by(ranked.c.rank)
        ):
            by_key[kind, ref_key].append(key)
        return {obj.id: [key for key in by_key[obj.kind, obj.reference_key] if key != obj.id][:20]
                for obj in docs}

    def item(obj):
        return {"id":obj.id, "name":obj.filename, "kind":obj.kind, "status":obj.status, "version":obj.version,
                "created_at":normalized_time(obj.created_at), "updated_at":normalized_time(obj.updated_at)}

    def enqueue(key):
        try:
            dispatch(key)
            return True
        except (BrokerError, OSError):
            with sessions.begin() as db:
                record(db, key, "dispatch_unavailable", "system")
            return False

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/health")
    def health():
        return {"status":"ok"}

    @app.get("/v1/me")
    def me(user=Depends(principal)):
        return {"role":user[0],"actor":user[1]}

    @app.post("/v1/documents", status_code=202)
    def upload(file: UploadFile = File(...), kind: Kind = Form(...), allow_external_ai: bool = Form(False),
               actor=Depends(operator)):
        payload = file.file.read(MAX_FILE + 1)
        try:
            mime = sniff(payload, settings.page_limit)
        except InvalidDocument as e:
            raise HTTPException(422, str(e)) from e
        fingerprint = hashlib.sha256(payload).hexdigest()
        key = str(uuid4())
        try:
            with sessions.begin() as db:
                old = db.scalar(select(Document).where(Document.sha256 == fingerprint))
                if old:
                    return JSONResponse({**item(old), "duplicate":True, "enqueued":False}, status_code=200)
                obj = Document(id=key, kind=kind, filename=safe_filename(file.filename), mime=mime,
                               payload=payload, sha256=fingerprint, allow_ai=allow_external_ai, status="queued")
                db.add(obj)
                db.flush()
                record(db, key, "uploaded", actor, allow_external_ai=allow_external_ai)
                output = item(obj)
        except IntegrityError:
            with sessions() as db:
                old = db.scalar(select(Document).where(Document.sha256 == fingerprint))
                if not old:
                    raise
                return JSONResponse({**item(old), "duplicate":True, "enqueued":False}, status_code=200)
        return {**output, "duplicate":False, "enqueued":enqueue(key)}

    @app.get("/v1/documents")
    def listing(status: Status | None = None, kind: Kind | None = None, limit: int = Query(40, ge=1, le=100),
                offset: int = Query(0, ge=0, le=1000000), user=Depends(principal)):
        with sessions() as db:
            sql = select(Document)
            if status:
                sql = sql.where(Document.status == status)
            if kind:
                sql = sql.where(Document.kind == kind)
            rows = list(db.scalars(sql.order_by(Document.created_at.desc(),Document.id.desc()).offset(offset).limit(limit+1)))
            return {"items":[item(obj) for obj in rows[:limit]],"next_offset":offset+limit if len(rows)>limit else None}

    @app.get("/v1/documents/{key}")
    def inspect(key: str, user=Depends(principal)):
        with sessions() as db:
            obj = existing(db, key)
            events = db.scalars(select(Audit).where(Audit.document_id==key).order_by(Audit.id)).all()
            return {**item(obj),"extraction":obj.extraction,"verified_fields":obj.verified_fields,
                    "reviewer":obj.reviewer,"error":obj.error,"attempts":obj.attempts,
                    "allow_external_ai":obj.allow_ai,"duplicate_candidates":duplicates(db,obj),
                    "events":[{"event":a.event,"actor":a.actor,"data":a.data,"at":normalized_time(a.created_at)} for a in events]}

    @app.get("/v1/documents/{key}/pages/{page}")
    def page_view(key: str, page: int, user=Depends(principal)):
        with sessions() as db:
            obj = existing(db,key)
            try:
                return Response(png(obj.payload,obj.mime,page), media_type="image/png")
            except InvalidDocument as e:
                raise HTTPException(404, "Page not found.") from e
            except (RuntimeError, OSError) as e:
                raise HTTPException(422, "Page could not be rendered.") from e

    @app.post("/v1/documents/{key}/retry",status_code=202)
    def retry(key: str, actor=Depends(operator)):
        with sessions.begin() as db:
            existing(db,key)
            now = utcnow()
            changed = db.execute(update(Document).where(
                Document.id == key, Document.attempts < ATTEMPT_LIMIT,
                or_(Document.status.in_(["failed","queued"]),
                    and_(Document.status=="processing",Document.lease_until<=now)),
            ).values(status="queued", lease_key=None, lease_until=None, error=None, updated_at=now,
                     version=Document.version+1))
            if changed.rowcount != 1:
                raise HTTPException(409,"Not eligible for retry or the retry limit was reached.")
            record(db,key,"requeued",actor)
        return {"id":key,"enqueued":enqueue(key)}

    @app.post("/v1/documents/{key}/review")
    def verify(key: str, review: Review, actor=Depends(reviewer)):
        with sessions.begin() as db:
            obj = existing(db,key)
            if obj.status != "needs_review" or obj.version != review.version:
                raise HTTPException(409,"Document changed or is not ready for review. Reload it.")
            fields = None
            if review.decision == "verify":
                try:
                    # Require the reviewer-supplied final fields rather than silently
                    # promoting any extraction suggestions.
                    fields = validate_fields(obj.kind,review.fields)
                except (ValidationError, ValueError) as e:
                    if isinstance(e,ValidationError):
                        raise HTTPException(422,[{"field":".".join(map(str,x["loc"])),"message":x["msg"]}
                                                   for x in e.errors(include_input=False)]) from e
                    raise HTTPException(422,str(e)) from e
            outcome = "verified" if fields is not None else "rejected"
            changed = db.execute(update(Document).where(Document.id==key,Document.version==review.version,
                Document.status=="needs_review").values(status=outcome,version=Document.version+1,reviewer=actor,
                updated_at=utcnow(),verified_fields=fields,reference_key=identity(obj.kind,fields or {})))
            if changed.rowcount != 1:
                raise HTTPException(409,"Another reviewer changed this document. Reload it.")
            record(db,key,outcome,actor,note=review.note,checked_source=review.checked_source)
        return {"id":key,"status":outcome,"version":review.version+1}

    @app.get("/v1/exports")
    def exports(format: str = Query("json",pattern="^(json|csv)$"), kind: Kind | None = None,
                offset: int = Query(0,ge=0,le=1000000), user=Depends(principal)):
        with sessions() as db:
            sql = select(Document).where(Document.status=="verified")
            if kind:
                sql = sql.where(Document.kind==kind)
            docs = list(db.scalars(sql.order_by(Document.created_at,Document.id).offset(offset).limit(201)))
            next_offset = offset+200 if len(docs)>200 else None
            docs = docs[:200]
            linked = verified_duplicate_batch(db,docs)
            rows = [{**item(d),"fields":d.verified_fields,"reviewer":d.reviewer,
                     "duplicate_candidates":linked.get(d.id,[])} for d in docs]
        headers = {"X-Next-Offset":str(next_offset)} if next_offset is not None else {}
        if format == "json":
            return JSONResponse({"items":rows,"next_offset":next_offset},headers=headers)
        fields = ("id","name","kind","reviewer","updated_at","invoice_number","po_number","vendor","currency","total",
                  "invoice_date","due_date","title","contract_number","counterparty","effective_date","expiry_date",
                  "contract_value","governing_law","duplicate_candidates")
        buf = StringIO(newline="")
        w = csv.writer(buf)
        w.writerow(fields)
        for row in rows:
            table = {**row,**row["fields"],"duplicate_candidates":"; ".join(row["duplicate_candidates"])}
            w.writerow(safe_csv(table.get(key)) for key in fields)
        return Response(buf.getvalue(),media_type="text/csv",headers={**headers,
                        "Content-Disposition":'attachment; filename="verified-documents.csv"'})

    @app.post("/v1/reconcile")
    def reconcile_orders(file: UploadFile = File(...), document_ids: str = Form(...), user=Depends(principal)):
        try:
            order_map = parse_po_csv(file.file.read(512001))
            keys = json.loads(document_ids)
            if not isinstance(keys,list) or not 1<=len(keys)<=100 or any(type(k) is not str or len(k)!=36 for k in keys):
                raise ValueError("Provide 1–100 invoice IDs as a JSON array.")
            if len(set(keys)) != len(keys):
                raise ValueError("Invoice IDs must be unique.")
        except ValueError as e:
            raise HTTPException(422,str(e)) from e
        invoice_list, duplicates_by_index = [], []
        with sessions() as db:
            by_id = {obj.id: obj for obj in db.scalars(select(Document).where(Document.id.in_(keys)))}
            docs = []
            for key in keys:
                obj = by_id.get(key)
                if obj is None:
                    raise HTTPException(404,"Document not found.")
                if obj.kind!="invoice" or obj.status!="verified":
                    raise HTTPException(409,"Only verified invoices can be reconciled.")
                docs.append(obj)
            duplicates_by_id = verified_duplicate_batch(db,docs)
            for obj in docs:
                f = obj.verified_fields
                proofs = tuple(Evidence(x["field"],x["page"],x["quote"]) for x in (obj.extraction or {}).get("evidence",[])
                               if x["method"] != "multimodal_visual_only")
                linked = duplicates_by_id.get(obj.id,[])
                duplicates_by_index.append(linked)
                hints = []
                if not f.get("po_number"):
                    hints.append("No verified PO number.")
                if linked:
                    hints.append("Another verified invoice has the same vendor/reference.")
                invoice_list.append(Invoice(obj.filename,f["invoice_number"],ref(f["po_number"]) if f.get("po_number") else None,
                                 f["vendor"],f["currency"],Decimal(f["total"]),proofs,tuple(hints)))
        rows = reconcile(invoice_list,order_map)
        return {"items":[{"id":key,"invoice_number":r.invoice.number,"po_number":r.invoice.po_number,"matched":r.matched,
                          "invoice_total":str(r.invoice.amount),"currency":r.invoice.currency,
                          "po_total":str(r.po.amount) if r.po else None,"issues":r.issues,
                          "duplicate_candidates":dups,"evidence_pages":sorted({e.page for e in r.invoice.evidence})}
                          for key,r,dups in zip(keys,rows,duplicates_by_index)],"csv":export_queue(rows,set())}

    return app


app = create_app()
