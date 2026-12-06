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
            at.radio[0].set_value("Upload document").run()
            self.assertFalse(at.exception)
            self.assertTrue(at.get("file_uploader"))
