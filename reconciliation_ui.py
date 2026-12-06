"""Streamlit workflow for a session-only invoice review queue."""
from dataclasses import replace
import hashlib

import streamlit as st

from analysis_core import Document, Page, load_document, preview
from reconciliation import (DEMO_CSV, MAX_BATCH_BYTES, MAX_BATCH_FILES, MAX_PO_CSV_BYTES,
                            demo_invoices, export_queue, extract_invoice, parse_po_csv, reconcile)


def digest(batch):
    h = hashlib.sha256()
    for name, data in batch:
        for part in (name.encode("utf-8"), data):
            h.update(len(part).to_bytes(8, "big"))
            h.update(part)
    return h.hexdigest()


def summarize(results):
    return [
        {
            "Document": f"#{i+1} · {item.invoice.source}",
            "Invoice": item.invoice.number or "—",
            "PO": item.invoice.po_number or "—",
            "Invoice total": show_amount(item.invoice.currency, item.invoice.amount),
            "PO total": show_amount(item.po.currency, item.po.amount) if item.po else "—",
            "Outcome": "Matched" if item.matched else "Needs review",
            "Reason": "; ".join(item.issues),
        }
        for i, item in enumerate(results)
    ]


def show_amount(currency, amount):
    return f"{currency or '?'} {amount:,.2f}" if amount is not None else "—"


def prepare_documents(batch):
    docs, failures = [], {}
    for idx, (name, data) in enumerate(batch):
        try:
            docs.append(load_document(name, data))
        except (ValueError, RuntimeError, OSError):
            docs.append(Document(name, (Page(1, ""),)))
            failures[idx] = "File could not be read. Check file type, page count, size or password protection."
    return docs, failures


def render_reconciliation():
    st.header("Invoice reconciliation")
    st.caption("Compare invoices with a purchase-order register and review exceptions with page-level evidence.")
    mode = st.radio("Batch source", ["Sample batch", "Upload invoices"], horizontal=True, key="recon_mode")
    item_bytes = []
    failures = {}
    if mode == "Sample batch":
        st.caption("Fictional data. No credentials needed.")
        docs = demo_invoices()
        batch_id = "demo-v1"
        outcomes = reconcile([extract_invoice(d) for d in docs], parse_po_csv(DEMO_CSV))
        st.download_button("Download sample PO CSV", DEMO_CSV, "sample-purchase-orders.csv", "text/csv")
    else:
        st.caption("Runs on the server hosting this app. This workspace does not send data to Gemini.")
        st.download_button("Download PO CSV template", b"po_number,vendor,currency,total\n",
                           "purchase-orders-template.csv", "text/csv")
        with st.form(f"invoice_batch_{st.session_state.get('invoice_upload_reset', 0)}"):
            po = st.file_uploader("Purchase orders CSV", type=["csv"])
            items = st.file_uploader("Invoice PDFs or images", type=["pdf", "png", "jpg", "jpeg"],
                                     accept_multiple_files=True)
            submit = st.form_submit_button("Reconcile batch", type="primary")
        previous = st.session_state.get("ledger_invoice_batch")
        if submit:
            st.session_state.pop("ledger_invoice_batch", None)
            if not po or not items:
                st.info("Upload a PO CSV and at least one invoice.")
                return
            if po.size > MAX_PO_CSV_BYTES:
                st.error("Use a PO CSV no larger than 512 kB.")
                return
            if len(items) > MAX_BATCH_FILES or sum(item.size for item in items) > MAX_BATCH_BYTES:
                st.error("Use at most 12 invoices and 32 MB total per batch.")
                return
            try:
                orders = parse_po_csv(po.getvalue())
            except ValueError as e:
                st.error(str(e))
                return
            item_bytes = [(item.name, item.getvalue()) for item in items]
            docs, failures = prepare_documents(item_bytes)
            extracted = [extract_invoice(d) for d in docs]
            for i, issue in failures.items():
                extracted[i] = replace(extracted[i], problems=(issue,))
            outcomes = reconcile(extracted, orders)
            batch_id = digest([(po.name, po.getvalue()), *item_bytes])
            st.session_state.ledger_invoice_batch = (batch_id, item_bytes, docs, failures, outcomes)
        elif previous:
            batch_id, item_bytes, docs, failures, outcomes = previous
            st.caption("Showing the last submitted batch. Press Reconcile batch to process changed uploads.")
        else:
            st.info("For the fastest demo, choose Sample batch. For your own records, upload the CSV and invoices.")
            return
        if st.button("Clear submitted batch", type="secondary"):
            st.session_state.pop("ledger_invoice_batch", None)
            st.session_state.pop("invoice_reviewed_upload", None)
            for key in list(st.session_state):
                if key.startswith(("invoice_review_", "invoice_queue_", "invoice_doc_", "invoice_page_", "invoice_preview_", "invoice_text_")):
                    st.session_state.pop(key, None)
            # Use a new form identity so the next run also clears the file widgets.
            st.session_state["invoice_upload_reset"] = st.session_state.get("invoice_upload_reset", 0) + 1
            st.rerun()

    review_key = "invoice_reviewed_demo" if mode == "Sample batch" else "invoice_reviewed_upload"
    remembered_id, reviewed = st.session_state.get(review_key, ("", set()))
    if remembered_id != batch_id:
        reviewed = set()

    def record_review(index, checkbox_key):
        updated = set(reviewed)
        if st.session_state[checkbox_key]:
            updated.add(index)
        else:
            updated.discard(index)
        st.session_state[review_key] = (batch_id, updated)

    matches = sum(row.matched for row in outcomes)
    review_indices = [i for i, row in enumerate(outcomes) if not row.matched]
    for col, (label, value) in zip(st.columns(3), (
        ("Invoices", len(outcomes)), ("Matched", matches), ("Needs review", len(review_indices))
    )):
        col.metric(label, value)
    st.dataframe(summarize(outcomes), hide_index=True, width="stretch")

    queue, evidence = st.tabs(["Review queue", "Source explorer"])
    with queue:
        if not review_indices:
            st.success("No flagged exceptions. A match is not payment approval.")
        else:
            i = st.selectbox("Choose flagged invoice", review_indices, format_func=lambda n: f"Document #{n+1}",
                             key=f"invoice_queue_{batch_id}")
            row = outcomes[i]
            st.text(f"{row.invoice.source}\n" + "\n".join(f"• {issue}" for issue in row.issues))
            st.caption("Marking an item reviewed does not remove the exception or approve payment.")
            checkbox_key = f"invoice_review_{batch_id}_{i}"
            st.checkbox("Mark reviewed", value=i in reviewed, key=checkbox_key,
                        on_change=record_review, args=(i, checkbox_key))
        st.download_button("Export reconciliation CSV", export_queue(outcomes, reviewed),
                           "invoice-reconciliation.csv", "text/csv")
    with evidence:
        i = st.selectbox("Choose source document", range(len(docs)), format_func=lambda n: f"Document #{n+1}",
                         key=f"invoice_doc_{batch_id}")
        row = outcomes[i]
        st.text(row.invoice.source)
        if row.invoice.evidence:
            st.dataframe([{"Field": item.field, "Page": item.page, "Exact quote": item.quote}
                          for item in row.invoice.evidence], hide_index=True, width="stretch")
        else:
            st.caption("No supported fields were extracted. Inspect the source page.")
        if i not in failures:
            page = st.selectbox("Source page", range(1, len(docs[i].pages) + 1), key=f"invoice_page_{batch_id}_{i}")
            text = docs[i].pages[page-1].text
            if text.strip():
                st.text_area("Source text", value=text, disabled=True, height=180,
                             key=f"invoice_text_{batch_id}_{i}_{page}")
            if item_bytes and st.checkbox("Render source page", key=f"invoice_preview_{batch_id}_{i}"):
                try:
                    st.image(preview(item_bytes[i][1], page))
                except (ValueError, RuntimeError, OSError):
                    st.warning("This page could not be rendered.")
    st.caption("Checks only explicit fields and exact totals. It never posts to an ERP or authorizes payment.")
