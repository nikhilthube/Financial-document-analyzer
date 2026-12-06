# LedgerLens

LedgerLens reads invoices, contracts, and financial statements. It pulls out key details, shows where it found them, and lets a person check the results before exporting them.

## Try it in 2 minutes

Use the **Streamlit app** if you just want to try the project. You don’t need Docker, a database, or an AI key. On Windows, open PowerShell in the project folder with Python 3.11 or newer installed:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run main.py
```

- **Analyze documents → Sample statement** shows financial figures and the source lines behind them.
- **Reconcile invoices → Sample batch** checks invoices against purchase orders (POs). The demo gives **one match and four items to review**. Pick an item, open **Source explorer**, and export the queue.

## Run the full document workflow

Use **DocOps** if you want to upload invoices and contracts, process them in the background, and keep a record of who reviewed them.

1. With Docker and Compose installed, copy `.env.docops.example` to `.env.docops` and set a database password plus separate operator and reviewer tokens.
2. From the project folder, start the services:

   ```text
   docker compose --env-file .env.docops -f compose.docops.yml up --build
   ```

3. Open [localhost:8000](http://localhost:8000). Upload as the operator, then sign in as the reviewer to check the original page and verify or reject the record.
4. Match verified invoices against a PO CSV, or download verified records as CSV or JSON. Verification checks the data; it does not approve a payment.

The [DocOps setup guide](docs/DOCOPS.md) includes fictional files, a demo walkthrough, and instructions for turning on OCR and Gemini.

## What it does

- Reads text from PDFs. Optional **PaddleOCR** reads scanned pages; optional **Gemini** can help extract details when you opt in.
- Shows page numbers, source quotes, and scores that indicate how strong the evidence is. Scores are not guarantees.
- Catches identical uploads and flags possible duplicates, missing fields, and disagreements with the purchase order.
- Keeps a review history and exports only verified records from DocOps.

## Tests

From the project folder, install the test dependencies and run:

```text
python -m pip install -r requirements.txt -r docops/requirements.txt httpx
python -m unittest discover -s tests -v
```

The test suite exercises extraction, review, duplicates, exports, and PO matching. The demo does not need a live Gemini or OCR call.

**Use fictional data for demos.** DocOps stores uploaded originals in PostgreSQL. Before using sensitive documents, review the [privacy and deployment checklist](docs/DOCOPS.md#before-using-real-business-data).
