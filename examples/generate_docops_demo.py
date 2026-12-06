"""Generate fictional invoice and contract PDFs for the DocOps API."""
from argparse import ArgumentParser
from pathlib import Path
import pymupdf


def make(path, body):
    with pymupdf.open() as d:
        d.new_page().insert_text((48, 54), "SYNTHETIC PORTFOLIO DEMO\n\n" + body)
        data = d.tobytes()
    with path.open("xb") as out:
        out.write(data)


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=Path("docops-demo"))
    out = p.parse_args().output
    out.mkdir(parents=True, exist_ok=True)
    make(out / "invoice.pdf", "Invoice number: INV-301\nVendor: Sample Agency\nPO number: PO-301\nInvoice total: INR 900.00\nInvoice date: 2026-12-01")
    make(out / "contract.pdf", "Contract title: Demo Services Agreement\nCounterparty: Sample Agency\nContract number: CTR-201\nEffective date: 2026-12-01\nExpiry date: 2027-11-30\nContract value: INR 120000.00")
    with (out / "purchase-orders.csv").open("x", encoding="utf-8") as csv:
        csv.write("po_number,vendor,currency,total\nPO-301,Sample Agency,INR,900.00\n")
    print(f"Wrote three fictional sample files into {out}")


if __name__ == "__main__":
    main()
