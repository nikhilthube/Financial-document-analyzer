# LedgerLens

## What it does

LedgerLens helps you review invoices, contracts, and financial statements without copying the details by hand.

- **Invoices:** Pulls out suppliers, invoice numbers, and totals. It flags duplicates and checks invoices against purchase orders so you can spot missing orders or amount mismatches.
- **Contracts and financial statements:** Pulls out key details and figures and shows the page or lines they came from so you can check them.
- **Review and export:** In the full DocOps workflow, a reviewer can correct, verify, or reject invoice and contract records. Verified records can be downloaded as CSV or JSON.

## How to use it

### Try the sample data

On Windows, install Python 3.11 or newer and open PowerShell in the project folder. No Docker, database, or AI key is needed for this demo.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run main.py
```

1. Select **Analyze documents → Sample statement** to see extracted figures and their source lines.
2. Select **Reconcile invoices → Sample batch** to see one matched invoice and four that need review. Open **Source explorer** to see why an invoice was flagged.

### Run the full review workflow

1. With Docker and Compose installed, copy `.env.docops.example` to `.env.docops`. Set a database password and separate operator and reviewer tokens.
2. Start the app from the project folder:

   ```text
   docker compose --env-file .env.docops -f compose.docops.yml up --build
   ```

3. Open [localhost:8000](http://localhost:8000). Upload as an operator, then sign in as a reviewer to check the source page and verify or reject each record.
4. Match verified invoices against a purchase-order CSV, or export verified records as CSV or JSON. Verification checks the record; it does not approve payment.

Use fictional documents for demos. The [DocOps guide](docs/DOCOPS.md) covers scanned pages, optional Gemini setup, and what to check before uploading sensitive files.
