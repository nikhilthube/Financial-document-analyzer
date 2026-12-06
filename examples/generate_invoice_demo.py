"""Generate fictional PDF invoices and their PO register for the upload workflow."""
from argparse import ArgumentParser
from pathlib import Path

import pymupdf
from reconciliation import DEMO_CSV, demo_invoices


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("demo-output"))
    folder = parser.parse_args().output
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / "purchase-orders.csv"]
    with paths[0].open("xb") as f:
        f.write(DEMO_CSV)
    for i, invoice in enumerate(demo_invoices(), 1):
        path = folder / f"invoice-{i:02d}.pdf"
        with pymupdf.open() as pdf:
            for source in invoice.pages:
                page = pdf.new_page()
                page.insert_text((54, 60), "DEMO INVOICE  |  Fictional data", fontsize=14)
                page.insert_text((54, 102), source.text)
            data = pdf.tobytes()
        with path.open("xb") as f:
            f.write(data)
        paths.append(path)
    print(f"Wrote {len(paths)} demo files to {folder}")


if __name__ == "__main__":
    main()
