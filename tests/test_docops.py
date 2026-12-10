from datetime import datetime, timezone
import csv
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from kombu.exceptions import OperationalError
from sqlalchemy import event
from PIL import Image
import pymupdf

from docops.api import create_app
from docops.config import Settings
from docops.database import Document
from docops.domain import normalize_field, validate_fields
from docops.extract import extract
from docops.jobs import process

INVOICE = """Supplier: Northstar Components
Invoice number: INV-101
Purchase order: PO-100
Invoice total: INR 15000.00
Invoice date: 2026-04-01"""
CONTRACT = """Contract title: Managed IT Services
Agreement number: AG-310
Counterparty: Crimson Lake Services
Effective date: 2026-01-01
Expiry date: 2026-12-31
Governing law: India
Contract value: INR 275000.00"""
ORDERS = b"po_number,vendor,currency,total\nPO-100,Northstar Components,INR,15000.00\n"
OP = {"Authorization":"Bearer operator"}
REV = {"Authorization":"Bearer reviewer"}


def pdf(text, extra=""):
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((40,50),text)
        if extra:
            page.insert_text((40,500),extra)
        return document.tobytes()


def image():
    output = BytesIO()
    Image.new("RGB",(300,200),"white").save(output,format="PNG")
    return output.getvalue()


class ExtractTests(unittest.TestCase):
    def test_invoice_native_and_page_evidence(self):
        d = extract("invoice", pdf(INVOICE), "application/pdf", False, Settings())
        self.assertEqual(d.fields["total"],"15000.00")
        self.assertEqual(d.fields["currency"],"INR")
        self.assertEqual(d.confidence,.94)
        self.assertIn(("total",1,"Invoice total: INR 15000.00"),
                      [(e.field,e.page,e.quote) for e in d.evidence])

    def test_conflicting_and_missing_scored_lower(self):
        d = extract("invoice", pdf(INVOICE+"\nInvoice total: INR 25000"),"application/pdf",False,Settings())
        self.assertIn("total",d.missing)
        self.assertFalse("total" in d.fields)
        self.assertLess(d.confidence,.8)

    def test_contract_and_dates(self):
        d = extract("contract",pdf(CONTRACT),"application/pdf",False,Settings())
        self.assertEqual(d.fields["contract_number"],"AG-310")
        self.assertEqual(validate_fields("contract",d.fields)["expiry_date"],"2026-12-31")
        with self.assertRaises(ValueError):
            validate_fields("contract",{**d.fields,"expiry_date":"2025-12-31"})
        with self.assertRaises(ValueError):
            normalize_field("total","10,000.00")

    def test_ocr_scores_and_opt_in(self):
        used = []
        def ocr(data):
            used.append(len(data))
            return INVOICE,(.8,)*5
        def forbidden(*args):
            self.fail("External AI was called without opt-in")
        d = extract("invoice",image(),"image/png",False,Settings(ocr="paddle",ai_key="mock"),ocr,forbidden)
        self.assertTrue(used)
        self.assertEqual(d.fields["invoice_number"],"INV-101")
        self.assertAlmostEqual(d.confidence,.704)
        self.assertTrue(all(e.method=="paddleocr" for e in d.evidence))

    def test_split_ocr_line_uses_weaker_score_and_retains_source(self):
        def ocr(_):
            return "Invoice number:\nINV-101",(.9,.6)
        d = extract("invoice",image(),"image/png",False,Settings(ocr="paddle"),ocr)
        self.assertEqual(d.fields["invoice_number"],"INV-101")
        self.assertAlmostEqual(d.evidence[0].score,.528)
        self.assertEqual(d.evidence[0].quote,"Invoice number:\nINV-101")

    def test_visual_only_llm_never_proposed(self):
        def ai(kind, pages, settings):
            self.assertTrue(pages[0].image.startswith(b"\x89PNG"))
            return [{"field":"invoice_number","value":"A-100","page":1,"quote":"Invoice number: A-100"},
                    {"field":"total","value":"500.00","page":99,"quote":"Total: 500.00"}]
        d = extract("invoice",image(),"image/png",True,Settings(ai_key="mock"),ai_adapter=ai)
        self.assertEqual(d.fields,{})
        self.assertEqual(d.confidence,0)
        self.assertEqual([e.method for e in d.evidence],["multimodal_visual_only"])

    def test_text_grounding_drops_ungrounded_suggestions(self):
        def ai(kind,pages,settings):
            return [{"field":"vendor","value":"Northstar Components","page":1,"quote":"Supplier: Northstar Components"},
                    {"field":"vendor","value":"Hallucinated Ltd","page":1,"quote":"Supplier: Hallucinated Ltd"}]
        d = extract("invoice",pdf(INVOICE),"application/pdf",True,Settings(ai_key="mock"),ai_adapter=ai)
        self.assertEqual([e.value for e in d.evidence if e.method=="multimodal_grounded"],["Northstar Components"])


class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg=Settings(db_url="sqlite:///"+str(Path(self.tmp.name)/"test.sqlite"),
                          operator_token="operator",reviewers={"Priya QA":"reviewer"})
        self.queued=[]
        self.app=create_app(self.cfg, self.queued.append)
        self.client=TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)

    def ingest(self,text=INVOICE,kind="invoice",extra="",name="test.pdf"):
        return self.client.post("/v1/documents",data={"kind":kind},files={"file":(name,pdf(text,extra),"application/pdf")},headers=OP)

    def detail(self,key):
        return self.client.get("/v1/documents/"+key,headers=REV).json()

    def run_worker(self,key):
        return process(self.app.state.sessions,self.cfg,key)

    def verify(self,key,fields=None,headers=REV,checked=True):
        d=self.detail(key)
        return self.client.post(f"/v1/documents/{key}/review",headers=headers,json={
          "version":d["version"],"decision":"verify","checked_source":checked,
          "fields":fields if fields is not None else d["extraction"]["fields"],
        })

    def compare(self,key):
        return self.client.post("/v1/reconcile",headers=REV,data={"document_ids":json.dumps([key])},
                                files={"file":("po.csv",ORDERS,"text/csv")})

    def test_authenticated_end_to_end(self):
        self.assertEqual(self.client.get("/v1/documents").status_code,401)
        self.assertEqual(self.client.get("/").status_code,200)
        r=self.ingest()
        self.assertEqual(r.status_code,202,r.text)
        key=r.json()["id"]
        self.assertEqual(self.queued,[key])
        self.assertEqual(self.run_worker(key),"needs_review")
        self.assertEqual(self.run_worker(key),"ignored")
        self.assertEqual(self.client.get(f"/v1/documents/{key}/pages/1",headers=REV).headers["content-type"],"image/png")
        self.assertEqual(self.client.get(f"/v1/documents/{key}/pages/2",headers=REV).status_code,404)
        self.assertEqual(self.compare(key).status_code,409)
        self.assertEqual(self.client.get("/v1/exports",headers=REV).json()["items"],[])
        self.assertEqual(self.verify(key,headers=OP).status_code,403)
        self.assertEqual(self.verify(key,checked=False).status_code,422)
        self.assertEqual(self.verify(key,fields={"total":"1"}).status_code,422)
        done=self.verify(key)
        self.assertEqual(done.status_code,200,done.text)
        self.assertEqual(self.detail(key)["reviewer"],"Priya QA")
        self.assertEqual([x["event"] for x in self.detail(key)["events"]],
                         ["uploaded","processing","needs_review","verified"])
        self.assertEqual(self.verify(key).status_code,409)
        compare=self.compare(key)
        self.assertEqual(compare.status_code,200,compare.text)
        self.assertTrue(compare.json()["items"][0]["matched"])
        self.assertIn("p.1 Invoice total",compare.json()["csv"])
        result=self.client.get("/v1/exports?format=csv",headers=OP)
        self.assertEqual(list(csv.DictReader(StringIO(result.text)))[0]["invoice_number"],"INV-101")

    def test_exact_duplicate_idempotency_and_similar_reference(self):
        binary=pdf(INVOICE)
        def push(data):
            return self.client.post("/v1/documents",data={"kind":"invoice"},
                files={"file":("invoice.pdf",data,"application/pdf")},headers=OP)
        first=push(binary)
        dup=push(binary)
        self.assertEqual(dup.status_code,200)
        self.assertEqual(dup.json()["id"],first.json()["id"])
        self.assertTrue(dup.json()["duplicate"])
        self.assertEqual(len(self.queued),1)
        second=push(pdf(INVOICE,"A separately scanned copy"))
        a,b=first.json()["id"],second.json()["id"]
        for key in (a,b):
            self.assertEqual(self.run_worker(key),"needs_review")
            self.assertEqual(self.verify(key).status_code,200)
        self.assertEqual(self.detail(a)["duplicate_candidates"],[b])
        self.assertFalse(self.compare(a).json()["items"][0]["matched"])

    def seed_batch(self, count):
        # Equal timestamps exercise the established ID tie-breaker.
        def make(i, *, kind="invoice", status="verified", ref_key="invoice-group"):
            return Document(
                id=f"00000000-0000-0000-0000-{i:012d}", sha256=f"{i:064x}",
                filename=f"sample-{i}.pdf", mime="application/pdf", kind=kind,
                status=status, payload=b"synthetic fixture", reference_key=ref_key,
                created_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
                verified_fields={"invoice_number":"INV-101","po_number":"PO-100",
                                 "vendor":"Northstar Components","currency":"INR","total":"15000.00"},
            )
        docs = [make(i, ref_key="invoice-group" if i < 25 else f"unique-{i}") for i in range(1,count+1)]
        with self.app.state.sessions.begin() as db:
            db.add_all([*docs, make(0, status="needs_review"), make(count+1, kind="contract"),
                        make(count+2, ref_key=None)])
        return [obj.id for obj in docs]

    def count_document_reads(self):
        stmts = []
        engine = self.app.state.sessions.kw["bind"]
        def observe(_conn, _cursor, statement, _params, _context, _many):
            normalized = statement.lstrip().lower()
            if normalized.startswith("select") and "docops_document" in normalized:
                stmts.append(statement)
        event.listen(engine, "before_cursor_execute", observe)
        self.addCleanup(event.remove, engine, "before_cursor_execute", observe)
        return stmts

    def test_export_batches_duplicate_queries_and_preserves_pagination(self):
        ids = self.seed_batch(202)
        reads = self.count_document_reads()
        response = self.client.get("/v1/exports?kind=invoice", headers=REV)
        self.assertEqual(response.status_code, 200, response.text)
        first = response.json()
        self.assertEqual(len(reads),2)
        self.assertEqual([row["id"] for row in first["items"]],ids[:200])
        self.assertEqual(first["items"][0]["duplicate_candidates"],ids[1:21])
        self.assertEqual(first["items"][23]["duplicate_candidates"],ids[:20])
        self.assertEqual(first["items"][24]["duplicate_candidates"],[])
        self.assertEqual(first["next_offset"],200)
        self.assertEqual(response.headers["X-Next-Offset"],"200")
        second = self.client.get("/v1/exports?kind=invoice&offset=200", headers=REV).json()
        self.assertEqual([row["id"] for row in second["items"][:2]],ids[200:])
        self.assertEqual(second["items"][-1]["duplicate_candidates"],[])
        self.assertIsNone(second["next_offset"])

    def test_reconcile_loads_batch_in_two_queries_and_preserves_input_order(self):
        ids = self.seed_batch(24)
        reads = self.count_document_reads()
        input_ids = list(reversed(ids))
        response = self.client.post("/v1/reconcile", headers=REV,
                                    data={"document_ids":json.dumps(input_ids)},
                                    files={"file":("po.csv",ORDERS,"text/csv")})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(len(reads),2)
        rows = response.json()["items"]
        self.assertEqual([row["id"] for row in rows],input_ids)
        self.assertEqual(rows[0]["duplicate_candidates"],ids[:20])
        self.assertNotIn(rows[-1]["id"],rows[-1]["duplicate_candidates"])
        self.assertTrue(all(not row["matched"] for row in rows))
        self.assertEqual(self.compare("00000000-0000-0000-0000-999999999999").status_code,404)

    def test_contract_verified_and_not_reconcilable(self):
        key=self.ingest(CONTRACT,kind="contract").json()["id"]
        self.assertEqual(self.run_worker(key),"needs_review")
        self.assertEqual(self.verify(key).status_code,200)
        self.assertEqual(self.compare(key).status_code,409)
        self.assertEqual(self.client.get("/v1/exports?kind=contract",headers=REV).json()["items"][0]["fields"]["counterparty"],
                         "Crimson Lake Services")

    def test_reject_requires_note_and_never_exports(self):
        key=self.ingest().json()["id"]
        self.run_worker(key)
        route=f"/v1/documents/{key}/review"
        body={"version":self.detail(key)["version"],"decision":"reject"}
        self.assertEqual(self.client.post(route,headers=REV,json=body).status_code,422)
        body["note"]="Source not a payable invoice."
        self.assertEqual(self.client.post(route,headers=REV,json=body).json()["status"],"rejected")
        self.assertEqual(self.client.get("/v1/exports",headers=REV).json()["items"],[])

    def test_worker_failure_can_be_requeued(self):
        key=self.ingest().json()["id"]
        def exc(*args):
            raise ValueError("never expose private data")
        self.assertEqual(process(self.app.state.sessions,self.cfg,key,exc),"failed")
        self.assertNotIn("private",self.detail(key)["error"])
        self.assertEqual(self.client.post(f"/v1/documents/{key}/retry",headers=OP).status_code,202)
        self.assertEqual(self.run_worker(key),"needs_review")

    def test_queue_outage_respects_persisted_draft(self):
        def fail(_):
            raise OperationalError("Offline")
        cfg=Settings(db_url="sqlite:///"+str(Path(self.tmp.name)/"outage.sqlite"),operator_token="operator")
        with TestClient(create_app(cfg,fail)) as client:
            r=client.post("/v1/documents",data={"kind":"invoice"},files={"file":("invoice.pdf",pdf(INVOICE))},headers=OP)
            self.assertEqual(r.status_code,202)
            self.assertFalse(r.json()["enqueued"])
            data=client.get("/v1/documents/"+r.json()["id"],headers=OP).json()
            self.assertEqual(data["status"],"queued")
            self.assertEqual(data["events"][-1]["event"],"dispatch_unavailable")
