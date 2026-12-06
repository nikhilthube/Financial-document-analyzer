"""Typed evidence, validated fields, and conservative extraction decisions."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from analysis_core import KNOWN, parse_amount

Kind = Literal["invoice", "contract"]
Status = Literal["queued", "processing", "needs_review", "verified", "rejected", "failed"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
REQUIRED = {
    "invoice": {"invoice_number", "vendor", "currency", "total"},
    "contract": {"title", "counterparty"},
}
REFERENCE = {"invoice": ("vendor", "invoice_number"), "contract": ("counterparty", "contract_number")}
MONEY = re.compile(r"^\d{1,12}(?:\.\d{1,2})?$", re.ASCII)
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
LABELS = {
    "invoice": {
        "invoice_number": ("invoice number", "invoice no", "invoice no.", "invoice #", "invoice id"),
        "po_number": ("purchase order", "purchase order number", "po", "po number", "po #", "p.o."),
        "vendor": ("vendor", "supplier", "seller"),
        "currency": ("currency", "invoice currency"),
        "total": ("invoice total", "grand total", "amount due", "total due", "balance due"),
        "invoice_date": ("invoice date",), "due_date": ("due date", "payment due"),
    },
    "contract": {
        "title": ("contract title", "agreement title", "title"),
        "contract_number": ("contract number", "contract id", "agreement number", "agreement id"),
        "counterparty": ("counterparty", "supplier", "service provider", "vendor"),
        "effective_date": ("effective date", "commencement date", "start date"),
        "expiry_date": ("expiration date", "expiry date", "end date"),
        "governing_law": ("governing law", "jurisdiction"),
        "contract_value": ("total contract value", "contract value", "agreement value"),
        "currency": ("currency", "contract currency"),
    },
}

class InvoiceFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_number: Text
    vendor: Text
    currency: Text
    total: Text
    po_number: Text | None = None
    invoice_date: Text | None = None
    due_date: Text | None = None

class ContractFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Text
    counterparty: Text
    contract_number: Text | None = None
    effective_date: Text | None = None
    expiry_date: Text | None = None
    governing_law: Text | None = None
    contract_value: Text | None = None
    currency: Text | None = None

class Candidate(BaseModel):
    field: Text
    value: Text
    page: int = Field(ge=1, le=30)
    quote: Annotated[str, StringConstraints(max_length=700)] = ""
    method: Literal["native", "paddleocr", "multimodal_grounded", "multimodal_visual_only"]
    score: float = Field(ge=0, le=1)

class Extraction(BaseModel):
    fields: dict[str, str]
    evidence: list[Candidate]
    missing: list[str]
    warnings: list[str]
    confidence: float = Field(ge=0, le=1)
    page_count: int = Field(ge=1, le=30)

class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    decision: Literal["verify", "reject"]
    fields: dict[str, Text] = Field(default_factory=dict, max_length=12)
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    checked_source: bool = False

    @model_validator(mode="after")
    def acknowledged(self):
        if self.decision == "verify" and not self.checked_source:
            raise ValueError("Confirm that you checked the document source.")
        if self.decision == "reject" and not self.note:
            raise ValueError("A rejection needs a reason.")
        return self


def normalize_field(field, value):
    value = str(value).strip()
    if not value or len(value) > 250 or any(ord(c) < 32 for c in value):
        raise ValueError("Missing, oversized, or invalid text.")
    if field in {"invoice_number","po_number","contract_number"}:
        if not IDENTIFIER.fullmatch(value):
            raise ValueError("Reference must contain 1–64 letters, digits, dots, slashes, underscores, or dashes.")
        return value.upper()
    if field == "currency":
        value = value.upper()
        if value not in KNOWN:
            raise ValueError("Use a supported ISO currency code.")
        return value
    if field.endswith("_date"):
        parsed = date.fromisoformat(value)
        if value != parsed.isoformat():
            raise ValueError("Use YYYY-MM-DD.")
        return value
    if field in {"total", "contract_value"}:
        if not MONEY.fullmatch(value) or Decimal(value) <= 0:
            raise ValueError("Use a positive decimal amount with at most two fractional digits.")
        return f"{Decimal(value):.2f}"
    return value


def validate_fields(kind, fields):
    model = InvoiceFields if kind == "invoice" else ContractFields
    selected = model.model_validate(fields).model_dump(exclude_none=True)
    normal = {}
    for field, value in selected.items():
        try:
            normal[field] = normalize_field(field, value)
        except (ValueError, InvalidOperation) as e:
            raise ValueError(f"{field}: {e}") from e
    first, last = ("invoice_date","due_date") if kind == "invoice" else ("effective_date","expiry_date")
    if first in normal and last in normal and normal[last] < normal[first]:
        raise ValueError(f"{last} cannot precede {first}.")
    if "contract_value" in normal and "currency" not in normal:
        raise ValueError("A contract value requires a currency.")
    return normal


def native_candidates(kind, page, text, method, scores):
    lookups = {label:field for field, labels in LABELS[kind].items() for label in labels}
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        quote = line.strip()
        score_inputs = [scores[idx]] if idx < len(scores) else []
        if method == "paddleocr" and quote.endswith((":", "=")) and idx + 1 < len(lines):
            tail = lines[idx + 1].strip()
            if tail and ":" not in tail and "=" not in tail:
                line = quote + " " + tail
                quote += "\n" + tail
                if idx + 1 < len(scores):
                    score_inputs.append(scores[idx + 1])
        match = re.fullmatch(r"\s*([^:=]{1,45})\s*[:=]\s*([^ \t].{0,249}?)\s*", line)
        if not match:
            continue
        field = lookups.get(" ".join(match[1].casefold().split()))
        if field is None:
            continue
        rank = .94 if method == "native" else .88 * (min(score_inputs) if score_inputs else .65)
        raw = match[2]
        try:
            if field in {"total","contract_value"}:
                if not re.fullmatch(r"(?:\([^\n]+\)|[-−]?(?:\s*(?:[$€£₹]|[A-Z]{3}))?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)", raw, re.I):
                    continue
                amount, marker = parse_amount(raw)
                if marker in KNOWN:
                    yield Candidate(field="currency", value=marker, page=page, quote=quote[:700], method=method, score=rank)
                raw = str(amount)
            yield Candidate(field=field, value=normalize_field(field, raw), page=page,
                            quote=quote[:700], method=method, score=rank)
        except (ValueError, InvalidOperation):
            continue


def collapsed(value):
    return " ".join(value.casefold().split())


def identity(kind, fields):
    party, ref = REFERENCE[kind]
    if fields.get(party) and fields.get(ref):
        return collapsed(fields[party]) + "\x1f" + fields[ref].upper()
    return None


def decide(kind, evidence, page_count, warnings=()):
    fields, hints = {}, list(warnings)
    ranks = {}
    for key in LABELS[kind]:
        candidates = [e for e in evidence if e.field == key and e.method != "multimodal_visual_only"]
        values = {collapsed(e.value) for e in candidates}
        if len(values) > 1:
            hints.append(f"Conflicting values for {key}; verify against the source.")
        elif values:
            best = max(candidates, key=lambda e:e.score)
            fields[key], ranks[key] = best.value, best.score
    missing = sorted(REQUIRED[kind] - fields.keys())
    confidence = sum(ranks.get(key, 0) for key in REQUIRED[kind]) / len(REQUIRED[kind])
    if any(e.method == "multimodal_visual_only" for e in evidence):
        hints.append("Visual-only AI suggestions were excluded from proposed fields; verify manually.")
    return Extraction(fields=fields, evidence=evidence, missing=missing, warnings=list(dict.fromkeys(hints)),
                      confidence=round(confidence, 3), page_count=page_count)
