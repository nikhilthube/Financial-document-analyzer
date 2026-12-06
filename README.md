# LedgerLens · Financial Document Analyzer

LedgerLens is a Streamlit workspace for reviewing financial documents and tracing results back to their source. It runs locally without an API key. Gemini Q&A is optional, explicitly opt-in, and separated from calculations.

## Document Operations API and workspace

[LedgerLens DocOps](docs/DOCOPS.md) adds queued invoice and contract intake, PaddleOCR and opt-in multimodal extraction, confidence scores, duplicate detection, a verification queue, purchase-order reconciliation, and verified CSV/JSON exports. The FastAPI service, Celery worker, PostgreSQL and Redis run separately from the Streamlit app.

## What's inside

| Area | Capabilities |
| --- | --- |
| Analysis | Supported figures, a same-page income statement chart, Decimal-based ratios and invoice reconciliation |
| Source explorer | Exact lines with page numbers, extracted text, optional PDF or image previews |
| Document Q&A | Local excerpt search by default; optional Gemini answers from shown excerpts and up to three selected page images |
| Exports | CSV for matched figures and JSON for review data, with exact source lines |
| Try it first | Two fictional statement pages included; no credentials or calls to Google required |

## Quick start

Requires Python 3.11+. Tested on Python 3.12.

    python -m venv .venv
    # Windows PowerShell
    .venv\Scripts\Activate.ps1
    # macOS/Linux (instead)
    # source .venv/bin/activate
    python -m pip install -r requirements.txt
    python -m streamlit run main.py

Select **Sample statement** first. Gross margin should be **39.11%** and current ratio **1.92×**. Search **current liabilities** in Document Q&A; Page 2 should be the first source. Download both review formats from Exports.

For your own document, choose **Upload document**. Supported inputs: PDF, PNG, and JPEG, capped at 12 MB; PDFs are capped at 40 pages and images at 24 megapixels. Image-only pages can be previewed locally, but the app does not run OCR locally. Text extracted from complex or multi-period tables may require manual review.

## Invoice reconciliation queue

Choose **Reconcile invoices → Sample batch**. You should see **1 matched** invoice and **4 requiring review**: a wrong total, an unknown PO, and two copies of a duplicate invoice. Select a flagged document to see why it was routed, open **Source explorer** for the original page and exact lines, mark it reviewed, and export the queue to CSV. Marking reviewed is not approval and does not clear the exception.

To exercise the real upload path with fictional data, run this from the repo root:

    python -m examples.generate_invoice_demo

The generator creates a PO register and five text-based PDFs in a fresh **demo-output** folder. Choose **Upload invoices**, add the CSV and the PDFs, and select **Reconcile batch**. To rerun the generator without replacing files, give it a new folder with **--output**.

### Input format and matching rules

The UTF-8 PO register needs exactly these headers and one row per PO:

    po_number,vendor,currency,total
    PO-100,Northstar Components,INR,15000.00

For reliable extraction, use explicit invoice labels such as **Invoice number:**, **Purchase order:**, **Supplier:**, **Currency:**, and **Invoice total:**. A clean match requires a unique invoice reference for its vendor within the batch, one invoice per PO within the batch, and matching vendor, currency, and exact total. The queue also flags missing or conflicting fields. It detects duplicates within the uploaded batch only and does not perform OCR, line-item or goods-receipt matching, cumulative matching, currency conversion, or payment approval. Scans, unsupported layouts, partial invoices, and credits need manual review.

Upload up to 12 PDFs or images, 32 MB combined, plus a PO CSV of up to 512 kB. Invoices and review marks stay in the current Streamlit session until cleared or the session ends. The reconciliation workspace does not call Gemini or write to an accounting system.

### Calculations

LedgerLens recognizes explicit single-value lines such as **Revenue: USD 2,480,000**. It calculates gross, operating, and net margins, current ratio, debt to equity, and invoice amount due minus subtotal and tax. It skips ambiguous duplicate values, mixed currency labels, nonpositive denominators, and inputs from different pages. Same-page figures can still be from different periods or scales: verify the quoted inputs before relying on results. A nonzero invoice difference calls for review; it does not, by itself, establish an error.

### Optional Gemini Q&A

Set **GEMINI_API_KEY** in your environment or copy **.env.example** to **.env** and configure it. **GOOGLE_API_KEY** and the original README's **LLMAPIKEY** also work. Set **GEMINI_MODEL** if your account uses a different compatible model. Only after you opt in and submit does the app send the question, displayed excerpts, and any selected page images to Google. No full-document upload to Gemini is required. Source labels point to supplied evidence; always verify the answer against it. Never give an API key or sensitive data in a public issue or commit.

### Privacy and deployment

The app does not persist documents in a database or write uploaded files to disk. A self-hosted app still receives data on the Streamlit server; use your own machine or a trusted server. Add authentication and appropriate service controls before hosting for others; this project does not implement multi-user auth. Downloads may contain sensitive source text.

## Run the checks

    python -m unittest discover -s tests -v

The test suite covers Decimal calculations, ambiguity guardrails, PDF/image intake, evidence and downloads, model-response validation, and the key-free Streamlit entry point. Live Gemini requires a valid API key and is not part of the offline suite.
