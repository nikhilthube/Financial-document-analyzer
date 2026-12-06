"""Local, deterministic invoice-to-PO reconciliation with page-level evidence."""
import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import StringIO
import re
from collections import Counter

from analysis_core import AMOUNT, KNOWN, Document, Page, parse_amount

MAX_PO_CSV_BYTES = 512_000
MAX_PO_ROWS = 2000
MAX_BATCH_FILES = 12
MAX_BATCH_BYTES = 32 * 1024 * 1024
PO_HEADERS = ("po_number", "vendor", "currency", "total")
REF = re.compile(r"[A-Z0-9][A-Z0-9._/-]{0,63}", re.I | re.ASCII)
CSV_DECIMAL = re.compile(r"\d{1,12}(?:\.\d{1,2})?", re.ASCII)
DOLLAR_CODES = {"USD", "CAD", "AUD", "NZD", "SGD", "HKD"}


@dataclass(frozen=True)
class PO:
    number: str
    vendor: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class Evidence:
    field: str
    page: int
    quote: str


@dataclass(frozen=True)
class Invoice:
    source: str
    number: str | None
    po_number: str | None
    vendor: str | None
    currency: str | None
    amount: Decimal | None
    evidence: tuple[Evidence, ...]
    problems: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    invoice: Invoice
    po: PO | None
    issues: tuple[str, ...]

    @property
    def matched(self) -> bool:
        return not self.issues


def ref(value: str) -> str:
    return value.strip().upper()


def vendor_key(value: str) -> str:
    return " ".join(value.casefold().split())


def parse_po_csv(data: bytes) -> dict[str, PO]:
    """Validate the entire sheet before matching. Totals are in major currency units."""
    if not data or len(data) > MAX_PO_CSV_BYTES:
        raise ValueError("Use a non-empty PO CSV up to 512 kB.")
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError("Save the PO file as UTF-8 CSV.") from e
    rows = csv.DictReader(StringIO(source, newline=""), strict=True)
    out = {}
    try:
        header = [s.strip().casefold() for s in (rows.fieldnames or [])]
        if len(header) != len(PO_HEADERS) or set(header) != set(PO_HEADERS):
            raise ValueError("PO CSV needs exactly these columns: po_number, vendor, currency, total.")
        rows.fieldnames = header
        for row_idx, row in enumerate(rows, 1):
            prefix = f"PO CSV row {rows.line_num}: "
            if row_idx > MAX_PO_ROWS:
                raise ValueError("PO CSV contains more than 2,000 records.")
            if None in row or any(v is None for v in row.values()):
                raise ValueError(prefix + "unexpected number of columns.")
            number, vendor, code, raw = (row[k].strip() for k in PO_HEADERS)
            code = code.upper()
            if not REF.fullmatch(number) or not vendor or len(vendor) > 120 or code not in KNOWN:
                raise ValueError(prefix + "invalid PO number, vendor, or currency code.")
            if not CSV_DECIMAL.fullmatch(raw) or Decimal(raw) <= 0:
                raise ValueError(prefix + "total must be positive, with at most two decimals and no commas or symbols.")
            key = ref(number)
            if key in out:
                raise ValueError(prefix + "duplicate PO number. Use one row per PO.")
            out[key] = PO(number, vendor, code, Decimal(raw))
    except csv.Error as e:
        raise ValueError("PO CSV has malformed quoting or fields.") from e
    if not out:
        raise ValueError("Add at least one PO row.")
    return out


# Accept only explicitly labeled lines, not any occurrence of a word or number.
PATTERNS = {
    "invoice": re.compile(r"^\s*invoice(?:\s+(?:number|no\.?|id)|\s*#)\s*[:=]?\s*([A-Z0-9][A-Z0-9._/-]{0,63})\s*$", re.I | re.ASCII),
    "po": re.compile(r"^\s*(?:p\.?o\.?|purchase order)(?:\s+(?:number|no\.?|id)|\s*#)?\s*[:=]\s*([A-Z0-9][A-Z0-9._/-]{0,63})\s*$", re.I | re.ASCII),
    "vendor": re.compile(r"^\s*(?:vendor|supplier|seller)\s*[:=]\s*(.{1,120}?)\s*$", re.I),
    "currency": re.compile(r"^\s*currency\s*[:=]\s*([A-Z]{3})\s*$", re.I | re.ASCII),
    "total": re.compile(rf"^\s*(?:amount due|balance due|total due|invoice total|grand total)\s*[:=]\s*({AMOUNT})\s*$", re.I),
}
LABELS = {"invoice":"Invoice number", "po":"PO number", "vendor":"Vendor", "currency":"Currency", "total":"Invoice total"}


def extract_invoice(doc: Document) -> Invoice:
    found: dict[str, dict] = {key:{} for key in PATTERNS}
    evidence: list[Evidence] = []
    problems = []
    for page in doc.pages:
        for line in page.text.splitlines():
            for key, pattern in PATTERNS.items():
                match = pattern.fullmatch(line)
                if not match:
                    continue
                value = match[1].strip()
                evidence.append(Evidence(LABELS[key], page.number, line.strip()))
                try:
                    if key == "total":
                        amount, marker = parse_amount(value)
                        if amount <= 0 or amount.as_tuple().exponent < -2:
                            raise ValueError("Unsupported amount")
                        normalized = (amount, marker)
                    elif key == "vendor":
                        normalized = vendor_key(value)
                    else:
                        normalized = ref(value)
                except (ValueError, InvalidOperation):
                    problems.append(f"Invalid {LABELS[key].lower()}.")
                    continue
                found[key].setdefault(normalized, value)

    def only(key):
        entries = found[key]
        if len(entries) > 1:
            problems.append(f"Conflicting {LABELS[key].lower()} values.")
        return next(iter(entries.items())) if len(entries) == 1 else (None, None)

    number, _ = only("invoice")
    po_number, _ = only("po")
    vendor_id, vendor = only("vendor")
    code, _ = only("currency")
    total, _ = only("total")
    amount, marker = total or (None, "")
    if code and code not in KNOWN:
        problems.append("Unsupported invoice currency code.")
        code = None
    if marker == "$":
        if code not in DOLLAR_CODES:
            problems.append("Dollar symbol needs an explicit supported currency code.")
    elif marker:
        if code and code != marker:
            problems.append("Invoice contains conflicting currency labels.")
        elif not code:
            code = marker
    if not any(p.text.strip() for p in doc.pages):
        problems.append("No selectable text. Manually review the original pages.")
    for attr, missing in [(number,"Invoice number"), (po_number,"PO number"), (vendor_id,"Vendor"),
                          (amount,"Invoice total"), (code,"Currency")]:
        if attr is None:
            problems.append(f"{missing} not confirmed.")
    return Invoice(doc.name, number, po_number, vendor, code, amount,
                   tuple(evidence), tuple(dict.fromkeys(problems)))


def reconcile(invoices: list[Invoice], orders: dict[str, PO]) -> list[Result]:
    counts = Counter((vendor_key(i.vendor), i.number) for i in invoices if i.vendor and i.number)
    po_counts = Counter(i.po_number for i in invoices if i.po_number)
    output = []
    for inv in invoices:
        flags = list(inv.problems)
        po = orders.get(inv.po_number) if inv.po_number else None
        if inv.vendor and inv.number and counts[vendor_key(inv.vendor), inv.number] > 1:
            flags.append("Duplicate invoice number for this vendor in this batch.")
        if inv.po_number and po_counts[inv.po_number] > 1:
            flags.append("Multiple invoices reference this PO in this batch.")
        if inv.po_number and not po:
            flags.append("PO not found in the uploaded CSV.")
        if po:
            if inv.vendor and vendor_key(inv.vendor) != vendor_key(po.vendor):
                flags.append("Vendor differs from the PO.")
            if inv.currency and inv.currency != po.currency:
                flags.append("Invoice and PO currencies differ.")
            if inv.amount is not None and inv.currency == po.currency and inv.amount != po.amount:
                flags.append("Invoice total differs from the PO total.")
        output.append(Result(inv, po, tuple(flags)))
    return output


def export_queue(results: list[Result], reviewed: set[int]) -> str:
    def cell(value):
        text = str(value)
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text

    buf = StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(("Source", "Invoice", "Vendor", "PO", "Currency", "Invoice total", "PO currency",
                     "PO total", "Outcome", "Reviewed", "Reasons", "Evidence pages and quotes"))
    for index, row in enumerate(results):
        i = row.invoice
        pages = " | ".join(f"p.{e.page} {e.quote}" for e in i.evidence)
        writer.writerow(map(cell, (i.source, i.number or "", i.vendor or "", i.po_number or "", i.currency or "",
                       i.amount if i.amount is not None else "", row.po.currency if row.po else "",
                       row.po.amount if row.po else "", "Matched" if row.matched else "Needs review",
                       "Yes" if index in reviewed else "No", " ".join(row.issues), pages)))
    return buf.getvalue()


DEMO_CSV = b"""po_number,vendor,currency,total
PO-100,Northstar Components,INR,15000.00
PO-200,Marigold Office Supplies,INR,2150.00
PO-300,Riverstone Logistics,INR,4200.00
"""


def demo_invoices() -> list[Document]:
    def make(name, vendor, number, po, total):
        return Document(name, (Page(1, f"Supplier: {vendor}\nInvoice number: {number}\nPurchase order: {po}"),
                               Page(2, f"Currency: INR\nInvoice total: INR {total}")))
    return [
        make("01 · Clean match", "Northstar Components", "INV-101", "PO-100", "15,000.00"),
        make("02 · Amount mismatch", "Marigold Office Supplies", "INV-201", "PO-200", "2,250.00"),
        make("03 · Unknown PO", "Juniper Services", "INV-301", "PO-999", "1,000.00"),
        make("04 · Repeated invoice", "Riverstone Logistics", "INV-401", "PO-300", "4,200.00"),
        make("05 · Repeated invoice copy", "Riverstone Logistics", "INV-401", "PO-300", "4,200.00"),
    ]
