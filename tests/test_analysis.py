from decimal import Decimal
from io import BytesIO
import json
import unittest

import pymupdf
from PIL import Image

from analysis_core import (Document, Page, MAX_BYTES, csv_export, demo_document,
                           extract_facts, financial_checks, json_export, load_document,
                           parse_amount, preview, search)
from model import parse_answer


class AnalysisTests(unittest.TestCase):
    def checks(self, text):
        return {c["check"]:c for c in financial_checks(extract_facts(Document("example", (Page(1, text),))))}

    def test_demo_calculations(self):
        d = demo_document()
        values = {x["check"]: x["value"] for x in financial_checks(extract_facts(d))}
        self.assertEqual(values["Gross margin"], "39.11%")
        self.assertEqual(values["Net margin"], "16.85%")
        self.assertEqual(values["Current ratio"], "1.92×")

    def test_mixed_currency_is_not_calculated(self):
        self.assertIn("Currency", self.checks("Revenue: USD 10\nNet income: EUR 5")["Net margin"]["status"])

    def test_duplicate_is_ambiguous(self):
        self.assertIn("Multiple", self.checks("Revenue: 10\nRevenue: 20\nNet income: 5")["Net margin"]["status"])

    def test_zero_denominator(self):
        self.assertIsNone(self.checks("Revenue: 0\nNet income: 2")["Net margin"]["value"])

    def test_multi_column_values_not_guessed(self):
        self.assertIsNone(self.checks("Revenue: 10 20\nNet income: 2")["Net margin"]["value"])

    def test_cross_page_period_not_guessed(self):
        doc = Document("multi", (Page(1, "Revenue: 10"), Page(2, "Net income: 2")))
        rows = financial_checks(extract_facts(doc))
        self.assertIn("span pages", next(r for r in rows if r["check"] == "Net margin")["status"])

    def test_invoice_exact_decimals(self):
        row = self.checks("Subtotal: USD 0.20\nTax: USD 0.10\nAmount due: USD 0.30")["Invoice reconciliation"]
        self.assertEqual((row["value"], row["status"]), ("0.00", "Matches exactly"))

    def test_accounting_negative(self):
        self.assertEqual(parse_amount("(USD 1,234.56)"), (Decimal("-1234.56"), "USD"))

    def test_evidence_and_exports(self):
        doc = demo_document()
        facts = extract_facts(doc)
        self.assertEqual(search(doc, "current liabilities")[0]["page"], 2)
        self.assertIn("Exact source line", csv_export(facts))
        self.assertEqual(json.loads(json_export(doc, facts, financial_checks(facts)))["page_count"], 2)

    def test_citations_validated(self):
        self.assertEqual(parse_answer('{"answer":"2","citations":["S1","S9","S1",42]}', {"S1"}), ("2", ["S1"]))

    def test_invalid_uploads(self):
        for input_ in (b"", b"random bytes", b"x" * (MAX_BYTES + 1), b"%PDF-invalid"):
            with self.subTest(header=input_[:20]), self.assertRaises(ValueError):
                load_document("test", input_)

    def test_pdf_intake_and_preview(self):
        with pymupdf.open() as pdf:
            p = pdf.new_page()
            p.insert_text((50, 50), "Revenue: USD 124")
            data = pdf.tobytes()
        doc = load_document("test.pdf", data)
        self.assertEqual(extract_facts(doc)[0].value, Decimal(124))
        self.assertTrue(preview(data).startswith(b"\x89PNG"))

    def test_image_no_automatic_ai(self):
        data = BytesIO()
        Image.new("RGB", (200, 100), "white").save(data, format="PNG")
        doc = load_document("test.png", data.getvalue())
        self.assertFalse(extract_facts(doc))
        self.assertTrue(preview(data.getvalue()).startswith(b"\x89PNG"))
