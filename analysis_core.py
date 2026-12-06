"""Deterministic analysis and safe, local document intake."""
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO, StringIO
import csv
import json
import re

MAX_BYTES = 12 * 1024 * 1024
MAX_PAGES = 40
MAX_PAGE_TEXT = 40_000
MAX_PIXELS = 24_000_000


@dataclass(frozen=True)
class Page:
    number: int
    text: str


@dataclass(frozen=True)
class Document:
    name: str
    pages: tuple[Page, ...]
    notes: tuple[str, ...] = ()


def load_document(name: str, data: bytes) -> Document:
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Choose a non-empty file no larger than 12 MB.")
    if data.startswith(b"%PDF-"):
        import pymupdf
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise ValueError("Password-protected PDFs aren't supported.")
                if not 1 <= len(pdf) <= MAX_PAGES:
                    raise ValueError("Choose a PDF with 1–40 pages.")
                raw = [page.get_text(sort=True) for page in pdf]
        except (RuntimeError, OSError) as e:
            raise ValueError("This PDF could not be read.") from e
        notes = []
        if any(not text.strip() for text in raw):
            notes.append("Some pages have no selectable text. Text search and calculations skip those pages.")
        if any(len(text) > MAX_PAGE_TEXT for text in raw):
            notes.append("Very long page text was shortened to 40,000 characters per page.")
        return Document(name, tuple(Page(i, text[:MAX_PAGE_TEXT]) for i, text in enumerate(raw, 1)), tuple(notes))
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
        raise ValueError("Use a PDF, PNG, or JPEG file.")
    from PIL import Image
    try:
        with Image.open(BytesIO(data)) as img:
            if img.width * img.height > MAX_PIXELS:
                raise ValueError("Image exceeds 24 megapixels.")
            img.verify()
    except (OSError, Image.DecompressionBombError) as e:
        raise ValueError("This image could not be read.") from e
    return Document(name, (Page(1, ""),), ("This image has no selectable text. Use vision Q&A to inspect it.",))


def preview(data: bytes, page: int = 1) -> bytes:
    """Return a bounded PNG suitable for both the browser and selected-page Q&A."""
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Invalid preview size.")
    if data.startswith(b"%PDF-"):
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            source = pdf[page - 1]
            zoom = min(1.6, 1450 / max(source.rect.width, source.rect.height))
            return source.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    from PIL import Image, ImageOps
    with Image.open(BytesIO(data)) as img:
        if img.width * img.height > MAX_PIXELS:
            raise ValueError("Image exceeds 24 megapixels.")
        image = ImageOps.exif_transpose(img).convert("RGB")
        image.thumbnail((1450, 1450))
        result = BytesIO()
        image.save(result, format="PNG")
        return result.getvalue()


ALIASES = {
    "revenue": r"(?:(?:total|net) )?(?:revenue|sales)",
    "cost_of_sales": r"(?:cost of (?:goods sold|revenue|sales)|cogs)",
    "net_income": r"(?:net (?:income(?: \(loss\))?|profit|loss)|profit for the (?:year|period))",
    "operating_income": r"(?:operating (?:income|profit|loss))",
    "current_assets": r"(?:total )?current assets",
    "current_liabilities": r"(?:total )?current liabilities",
    "total_debt": r"total debt",
    "equity": r"(?:total )?(?:shareholders['’]? |stockholders['’]? )?equity",
    "subtotal": r"(?:sub ?total)",
    "tax": r"(?:(?:total )?(?:tax|vat|gst|sales tax))",
    "amount_due": r"(?:amount due|balance due|total due|invoice total|grand total)",
}
AMOUNT = r"(?:\([ \t]*[-−]?[ \t]*(?:[$€£₹]|[A-Z]{3})?[ \t]*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?[ \t]*\)|[-−]?[ \t]*(?:[$€£₹]|[A-Z]{3})?[ \t]*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
ROW_RE = {key: re.compile(rf"^[ \t]*{alias}[ \t]*(?::|=|[–—])[ \t]*({AMOUNT})[ \t]*$", re.I)
          for key, alias in ALIASES.items()}
CURRENCIES = {"€": "EUR", "£": "GBP", "₹": "INR", "$": "$"}
KNOWN = set("USD EUR GBP INR CAD AUD NZD CHF JPY CNY HKD SGD AED SAR BRL ZAR MXN SEK NOK DKK PLN KES NGN PHP IDR KRW TWD THB ILS TRY VND MYR".split())


@dataclass(frozen=True)
class Fact:
    key: str
    value: Decimal
    currency: str
    page: int
    quote: str


def parse_amount(source: str) -> tuple[Decimal, str]:
    s = source.strip().replace("−", "-")
    parens = s.startswith("(") and s.endswith(")")
    if parens:
        s = s[1:-1].strip()
    sign = Decimal(1)
    if s.startswith("-"):
        sign = Decimal(-1)
        s = s[1:].strip()
    if parens:
        sign = Decimal(-1)
    currency = ""
    if s[0] in CURRENCIES:
        currency, s = CURRENCIES[s[0]], s[1:].strip()
    elif (match := re.match(r"([A-Za-z]{3})\s*(?=\d)", s)):
        currency, s = match[1].upper(), s[match.end():]
        if currency not in KNOWN:
            raise ValueError("Unrecognized currency")
    if len(s.replace(",", "")) > 25:
        raise ValueError("Amount too long")
    return Decimal(s.replace(",", "")) * sign, currency


def extract_facts(doc: Document) -> list[Fact]:
    facts = []
    for page in doc.pages:
        for line in page.text.splitlines():
            for key, pattern in ROW_RE.items():
                if (match := pattern.fullmatch(line)):
                    try:
                        value, currency = parse_amount(match[1])
                    except ValueError:
                        continue
                    facts.append(Fact(key, value, currency, page.number, line.strip()))
    return facts


METRICS = {
    "Gross margin": ("revenue", "cost_of_sales", "(Revenue − Cost of sales) / Revenue", "%"),
    "Net margin": ("net_income", "revenue", "Net income / Revenue", "%"),
    "Operating margin": ("operating_income", "revenue", "Operating income / Revenue", "%"),
    "Current ratio": ("current_assets", "current_liabilities", "Current assets / Current liabilities", "×"),
    "Debt to equity": ("total_debt", "equity", "Total debt / Equity", "×"),
}


def financial_checks(facts: list[Fact]) -> list[dict]:
    grouped = {key: [f for f in facts if f.key == key] for key in ALIASES}

    def pair(keys):
        if any(len(grouped[key]) > 1 for key in keys):
            return [], "Multiple matches; confirm the intended period before calculating."
        if any(not grouped[key] for key in keys):
            return [], "Missing unambiguous inputs."
        rows = [grouped[key][0] for key in keys]
        if len({f.page for f in rows}) != 1:
            return [], "Inputs span pages; confirm period and units before calculating."
        if len({f.currency for f in rows}) != 1:
            return [], "Currency labels differ or are missing from some inputs."
        return rows, ""

    out = []
    for name, (first, second, formula, suffix) in METRICS.items():
        rows, status = pair((first, second))
        value = None
        if rows:
            a, b = (row.value for row in rows)
            numerator, denominator = (a - b, a) if name == "Gross margin" else (a, b)
            if denominator <= 0:
                status = "The denominator is zero or negative."
            else:
                factor = 100 if suffix == "%" else 1
                value = f"{numerator / denominator * factor:,.2f}{suffix}"
        out.append(dict(check=name, value=value, formula=formula, pages=sorted({f.page for f in rows}), status=status))
    rows, status = pair(("subtotal", "tax", "amount_due"))
    value = None
    if rows:
        a, b, c = (row.value for row in rows)
        delta = c - a - b
        value = f"{delta:,.2f}"
        status = "Matches exactly" if not delta else "Difference found; check discounts, fees, or rounding."
    out.append(dict(check="Invoice reconciliation", value=value, formula="Amount due − Subtotal − Tax",
                    pages=sorted({f.page for f in rows}), status=status))
    return out


TOKEN = re.compile(r"[a-z0-9]+", re.I)


def search(doc: Document, query: str, limit: int = 6) -> list[dict]:
    words = {w.lower() for w in TOKEN.findall(query) if len(w) > 1} - {
        "the", "is", "are", "was", "what", "where", "when", "show", "for", "of", "in", "and", "to", "this", "document",
    }
    ranked = []
    for page in doc.pages:
        lines = [line.strip() for line in page.text.splitlines() if line.strip()]
        for i in range(0, len(lines), 4):
            quote = "\n".join(lines[max(0, i - 1):i + 4])[:1050]
            score = len(words & {w.lower() for w in TOKEN.findall(quote)})
            if score:
                ranked.append((-score, page.number, i, quote))
    ranked.sort()
    return [dict(id=f"S{i}", page=p, quote=q) for i, (_, p, _, q) in enumerate(ranked[:limit], 1)]


def csv_export(facts: list[Fact]) -> str:
    def safe(text: str) -> str:
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text
    buf = StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(["Field", "Amount", "Currency", "Page", "Exact source line"])
    writer.writerows((f.key, str(f.value), f.currency, f.page, safe(f.quote)) for f in facts)
    return buf.getvalue()


def json_export(doc: Document, facts: list[Fact], checks: list[dict]) -> str:
    return json.dumps({"document": doc.name, "page_count": len(doc.pages), "notes": doc.notes,
                       "facts": [dict(field=f.key, amount=str(f.value), currency=f.currency, page=f.page, quote=f.quote)
                                 for f in facts], "checks": checks}, ensure_ascii=False, indent=2)


def demo_document() -> Document:
    return Document("Northstar Components | Synthetic sample", (
        Page(1, "Northstar Components\nFY 2025 income statement · USD\nRevenue: USD 2,480,000\nCost of sales: USD 1,510,000\nOperating income: USD 610,000\nNet income: USD 418,000"),
        Page(2, "Northstar Components\nFY 2025 financial position · USD\nCurrent assets: USD 815,000\nCurrent liabilities: USD 425,000\nTotal debt: USD 690,000\nTotal equity: USD 1,230,000"),
    ))
