# LedgerLens DocOps

An operations workspace for turning invoice and contract files into verified structured records. The existing Streamlit analyzer remains available and does not share data with DocOps.

## Start locally

Requires Docker with Compose, or PostgreSQL, Redis and Python if running services yourself. The Docker example publishes the API only at localhost. It is for a trusted single-team environment and is not configured for public hosting.

1. Copy **.env.docops.example** to **.env.docops**. Replace the example secrets with different, long random values. Use a URL-safe database password and never commit this file.
2. Start the services:

       docker compose --env-file .env.docops -f compose.docops.yml up --build

3. Open [localhost:8000](http://localhost:8000); the OpenAPI console is at [/docs](http://localhost:8000/docs). Use the operator token to upload, and a separate reviewer token to verify or reject.
4. With PyMuPDF installed, run **python -m examples.generate_docops_demo** for a fictional invoice, contract, and PO CSV. Upload the two PDFs under their document types, refresh the queue and wait for **needs_review**.
5. Connect as the reviewer. Open the original page, compare fields with evidence, correct anything needed, acknowledge source review, and verify. Use the verified invoice ID and fixture CSV to reconcile. Export verified rows as CSV or JSON.

### Enable OCR or multimodal extraction

For CPU-based PaddleOCR, set **DOC_INSTALL_OCR=1** and **DOC_OCR=paddle** in the env file, then rebuild. First use needs access to the model files. For offline workers, provision compatible detection and recognition models inside the worker and set both **DOC_OCR_DET_DIR** and **DOC_OCR_REC_DIR** to those directories. This example uses an English OCR model and prefers existing selectable text; scanned and image-only pages are OCR candidates. If OCR is unavailable, the document still goes to manual review.

For multimodal extraction, configure **GEMINI_API_KEY** and a compatible **GEMINI_MODEL** on the worker, then explicitly opt in for each eligible upload. Only up to three selected page images and bounded page text are sent; textless pages come first. Without opt-in or a key, no provider call is made. Provider failure leaves local evidence available. Do not opt in for documents your policy prohibits sending.

### Pipeline and decisions

    Upload → SHA-256 deduplication → PostgreSQL queued record
          → Celery worker through Redis → native PDF / PaddleOCR / optional Gemini
          → evidence + exceptions → human verification → verified exports / PO reconciliation

- **Deduplication:** Exact bytes reuse the existing record without adding a second job or changing prior consent. Different files with the same normalized vendor and invoice reference (or counterparty and agreement reference) appear as possible duplicates. Verified duplicates are flagged during reconciliation.
- **Evidence:** Every candidate carries a method, page number, quote, and score. Native labeled fields score 0.94. OCR uses recognition scores with a discount. Text-corroborated AI suggestions are capped at 0.68. Visual-only guesses score 0.35 and are excluded from proposed fields. Conflicting candidates are not selected. Document score averages evidence strength across required fields, with missing fields counted as zero. These are not calibrated probabilities.
- **Human verification:** A reviewer checks the source, confirms final fields or rejects with a reason, and is recorded by name. Version checking prevents concurrent reviewers from silently replacing a decision. Verification is not payment approval.
- **Recovery:** Queue publish failure leaves the record saved. Operators can retry. Workers take a time-limited claim, and repeated messages do not process completed jobs twice. Work killed mid-run may need retry after the 15-minute lease.
- **Limits:** 12 MB per upload and 20 pages per PDF by default. The contract workflow captures labeled key fields, not legal interpretation. Reconciliation checks exact vendor, currency, and totals for one invoice per PO within the selected batch. It does not handle goods receipts, line items, partial payments, or ERP posting. The UTF-8 PO CSV needs one row per reference and headers **po_number,vendor,currency,total**.

### Before using real business data

This is a portfolio-grade, single-workspace reference implementation. Use TLS and an authenticated reverse proxy or identity provider before wider use. Set proxy body limits (including chunked requests), rate limits, retention/deletion, secrets, database backups, and logging. The example stores originals and extraction evidence in PostgreSQL with no automatic retention. It does not include SSO or tenant isolation.

### Tests

Install the existing root requirements plus DocOps and httpx to run both app suites:

    python -m pip install -r requirements.txt -r docops/requirements.txt httpx
    python -m unittest discover -s tests -v

Tests cover real PDF intake, both document types, confidence and evidence decisions, mocked OCR and multimodal paths, queue outage recovery, upload deduplication, named review, verified-only exports, and reconciliation. Unit and API tests do not send documents to external services.

Adapter references: [PaddleOCR pipeline](https://www.paddleocr.ai/v3.0.0/en/version3.x/pipeline_usage/OCR.html) and [Gemini structured outputs](https://ai.google.dev/gemini-api/docs/structured-output).
