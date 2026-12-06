import os
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class AppTests(unittest.TestCase):
    def test_offline_workspace_and_search(self):
        with patch.dict(os.environ, {"GOOGLE_API_KEY":"", "GEMINI_API_KEY":"", "LLMAPIKEY":""}):
            at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "main.py"), default_timeout=20).run()
            self.assertFalse(at.exception)
            self.assertEqual(at.metric[0].value, "2")
            self.assertEqual(len(at.get("download_button")), 2)
            at.text_input[0].set_value("net income").run()
            self.assertFalse(at.exception)
            self.assertTrue(any("Page 1" in el.label for el in at.expander))
            at.radio(key="mode").set_value("Upload document").run()
            self.assertFalse(at.exception)
            self.assertTrue(at.get("file_uploader"))

    def test_invoice_queue_demo_and_review_state(self):
        at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "main.py"), default_timeout=20).run()
        at.radio(key="workspace").set_value("Reconcile invoices").run()
        self.assertFalse(at.exception)
        self.assertEqual([x.value for x in at.metric], ["5", "1", "4"])
        self.assertEqual(len(at.get("download_button")), 2)
        queue = next(x for x in at.selectbox if x.label == "Choose flagged invoice")
        review = next(x for x in at.checkbox if x.label == "Mark reviewed")
        review.set_value(True).run()
        self.assertTrue(next(x for x in at.checkbox if x.label == "Mark reviewed").value)
        at.selectbox(key=queue.key).set_value(2).run()
        self.assertFalse(next(x for x in at.checkbox if x.label == "Mark reviewed").value)
        at.selectbox(key=queue.key).set_value(1).run()
        self.assertTrue(next(x for x in at.checkbox if x.label == "Mark reviewed").value)
        at.radio(key="recon_mode").set_value("Upload invoices").run()
        self.assertFalse(at.exception)
        self.assertEqual(len(at.get("file_uploader")), 2)
