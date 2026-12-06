import csv
from dataclasses import replace
from decimal import Decimal
from io import StringIO
import unittest

import pymupdf

from analysis_core import Document, Page, load_document
from reconciliation import (DEMO_CSV, demo_invoices, export_queue, extract_invoice, parse_po_csv, reconcile)
from reconciliation_ui import prepare_documents


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.orders = parse_po_csv(DEMO_CSV)
        self.docs = demo_invoices()
        self.inv = [extract_invoice(d) for d in self.docs]

    def test_demo_flags_exactly_one_match(self):
        rows = reconcile(self.inv, self.orders)
        self.assertEqual([r.matched for r in rows], [True, False, False, False, False])
        self.assertIn("Invoice total differs", rows[1].issues[0])
        self.assertIn("PO not found", rows[2].issues[0])
        self.assertTrue(any("Duplicate invoice" in flag for flag in rows[4].issues))
        self.assertTrue(any("Multiple invoices" in flag for flag in rows[3].issues))

    def test_duplicate_scope_is_normalized_vendor_and_invoice(self):
        other = replace(self.inv[0], vendor=" northstar  COMPONENTS ", po_number="PO-XYZ")
        rows = reconcile([self.inv[0], other], self.orders)
        self.assertTrue(all(any("Duplicate" in i for i in r.issues) for r in rows))
        other = replace(other, vendor="A different company")
        self.assertTrue(reconcile([self.inv[0], other], self.orders)[0].matched)

    def test_different_currency_and_vendor_flagged_without_currency_conversion(self):
        inv = replace(self.inv[0], currency="USD", vendor="Wrong company")
        flags = reconcile([inv], self.orders)[0].issues
        self.assertEqual(len(flags), 2)
        self.assertFalse(any("total differs" in f for f in flags))

    def test_one_paise_difference_not_rounded_away(self):
        inv = replace(self.inv[0], amount=Decimal("15000.01"))
        self.assertIn("Invoice total differs", reconcile([inv], self.orders)[0].issues[0])

    def test_ambiguous_extraction_is_not_guessed(self):
        doc = Document("conflict", self.docs[0].pages + (Page(3, "Invoice total: INR 400"),))
        invoice = extract_invoice(doc)
        self.assertIsNone(invoice.amount)
        self.assertIn("Conflicting invoice total values.", invoice.problems)
        self.assertEqual([e.page for e in invoice.evidence if e.field == "Invoice total"], [2, 3])

    def test_dollar_symbol_needs_explicit_currency(self):
        inv = extract_invoice(Document("unknown", (Page(1, "Invoice total: $100.00"),)))
        self.assertIsNone(inv.currency)
        self.assertTrue(any("Dollar symbol" in f for f in inv.problems))
        inv = extract_invoice(Document("usd", (Page(1, "Currency: USD\nInvoice total: $100.00"),)))
        self.assertEqual((inv.currency, inv.amount), ("USD", Decimal("100.00")))

    def test_pdf_upload_attach_accurate_pages_and_quotes(self):
        with pymupdf.open() as pdf:
            for source in self.docs[0].pages:
                page = pdf.new_page()
                page.insert_text((30, 40), source.text)
            raw = pdf.tobytes()
        docs, failures = prepare_documents([("invoice.pdf", raw), ("bad.pdf", b"not a PDF")])
        self.assertEqual(list(failures), [1])
        invoice = extract_invoice(load_document("invoice.pdf", raw))
        self.assertEqual(invoice, extract_invoice(docs[0]))
        self.assertTrue(reconcile([invoice], self.orders)[0].matched)
        self.assertIn((2, "Invoice total: INR 15,000.00"), [(e.page, e.quote) for e in invoice.evidence])

    def test_csv_validation_rejects_invalid_records(self):
        header = b"po_number,vendor,currency,total\n"
        for data in [b"P1,X,USD,1\np1,Y,USD,2", b"P1,X,USD,1.001", b"P1,X,USD,1,extra", b"P1,X,USD,0",
                     b'P1,"Unclosed,USD,1', b"P1,X,ZZZ,1", b"P1,X,USD"]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_po_csv(header + data)
        self.assertEqual(parse_po_csv(b"\xef\xbb\xbf" + header + b'P1,"X, Inc.",USD,1.00')["P1"].vendor, "X, Inc.")

    def test_export_distinguishes_review_mark_from_matching(self):
        invoice = replace(self.inv[2], source="=danger.pdf")
        report = list(csv.DictReader(StringIO(export_queue(reconcile([invoice], self.orders), {0}))))
        self.assertEqual(report[0]["Source"], "'=danger.pdf")
        self.assertEqual((report[0]["Outcome"], report[0]["Reviewed"]), ("Needs review", "Yes"))
        self.assertIn("p.2 Invoice total:", report[0]["Evidence pages and quotes"])
