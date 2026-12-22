"""Read invoice files. Structured formats are parsed by code; the rest becomes text."""

import csv
import io
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import Element, ParseError

import pdfplumber
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from .models import Invoice, LineItem
from .normalize import fix_ocr_digits, parse_date, parse_decimal

SUPPORTED = {".txt", ".pdf", ".csv", ".json", ".xml"}
logging.getLogger("pdfminer").setLevel(logging.ERROR)


class DocumentError(Exception):
    """The file cannot be opened as an invoice."""


@dataclass(frozen=True)
class Document:
    name: str
    text: str
    # Set only when code could parse the file's own structure.
    parsed: Invoice | None = None


def read_document(path: Path, max_bytes: int) -> Document:
    if not path.is_file():
        raise DocumentError(f"File not found: {path}")
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise DocumentError(
            f"Unsupported file type '{suffix}'. Use one of: {', '.join(sorted(SUPPORTED))}"
        )
    if path.stat().st_size > max_bytes:
        raise DocumentError(f"File is larger than {max_bytes:,} bytes: {path.name}")

    if suffix == ".pdf":
        return Document(path.name, _pdf_text(path))
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    parser = {".json": _parse_json, ".xml": _parse_xml, ".csv": _parse_csv}.get(suffix)
    return Document(path.name, text, parser(text) if parser else None)


def _pdf_text(path: Path) -> str:
    try:
        with pdfplumber.open(path) as pdf:
            return "\n".join(page.extract_text(layout=True) or "" for page in pdf.pages).strip()
    except Exception as error:  # pdfplumber raises many unrelated types on bad files
        raise DocumentError(f"Could not open {path.name} as a PDF") from error


# Structured formats. Each returns None when the layout is not recognised, and the
# document is then handled as free text.


def _parse_json(text: str) -> Invoice | None:
    try:
        data = json.loads(text, parse_float=str)
    except (json.JSONDecodeError, RecursionError):
        return None
    return _from_mapping(data) if isinstance(data, dict) else None


def _parse_xml(text: str) -> Invoice | None:
    try:
        root = ElementTree.fromstring(text)
    except (ParseError, DefusedXmlException, ValueError):
        return None
    data: dict = {}

    def collect(node: Element) -> None:
        for child in node:
            if child.tag == "line_items":
                data["line_items"] = [{f.tag: f.text or "" for f in item} for item in child]
            elif len(child):
                collect(child)
            else:
                data[child.tag] = child.text or ""

    collect(root)
    return _from_mapping(data)


def _from_mapping(data: dict) -> Invoice | None:
    items = data.get("line_items") or data.get("items")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        return None
    vendor = data.get("vendor")
    if isinstance(vendor, dict):
        vendor = vendor.get("name")
    try:
        lines = [
            LineItem(
                item=str(i.get("item") or i.get("name") or i.get("description") or ""),
                quantity=parse_decimal(i.get("quantity", i.get("qty"))),
                unit_price=parse_decimal(i.get("unit_price")),
                amount=parse_decimal(i.get("amount")),
                note=str(i.get("note") or ""),
            )
            for i in items
        ]
    except ValueError:  # a line without a usable quantity
        return None
    due = str(data.get("due_date") or "")
    return Invoice(
        invoice_number=str(data.get("invoice_number") or ""),
        revision=str(data.get("revision") or ""),
        vendor=str(vendor or ""),
        invoice_date=parse_date(data.get("date")),
        due_date=parse_date(due),
        due_date_text=due,
        line_items=lines,
        subtotal=parse_decimal(data.get("subtotal")),
        tax=parse_decimal(data.get("tax_amount", data.get("tax"))),
        shipping=parse_decimal(data.get("shipping")),
        total=parse_decimal(data.get("total")),
        currency=str(data.get("currency") or "USD").upper(),
        payment_terms=str(data.get("payment_terms") or ""),
        notes=str(data.get("notes") or ""),
    )


def _parse_csv(text: str) -> Invoice | None:
    rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text)) if any(row)]
    if not rows:
        return None
    header = [cell.lower() for cell in rows[0]]
    if header == ["field", "value"]:
        return _csv_fields(rows[1:])
    if {"item", "qty", "unit price"} <= set(header):
        return _csv_table(header, rows[1:])
    return None


def _csv_fields(rows: list[list[str]]) -> Invoice | None:
    """One field per row. A repeated 'item' row starts a new line item."""
    data: dict = {"line_items": []}
    for row in rows:
        if len(row) != 2:
            return None
        name, value = row
        if name == "item":
            data["line_items"].append({"item": value})
        elif name in {"quantity", "unit_price", "amount"} and data["line_items"]:
            data["line_items"][-1][name] = value
        else:
            data[name] = value
    return _from_mapping(data)


def _csv_table(header: list[str], rows: list[list[str]]) -> Invoice | None:
    """One line item per row, then summary rows such as ',,,,,,Total:,15525.00'."""
    data: dict = {"line_items": []}
    for row in rows:
        cells = dict(zip(header, row, strict=False))
        if cells.get("item"):
            data["line_items"].append(
                {
                    "item": cells["item"],
                    "quantity": cells.get("qty"),
                    "unit_price": cells.get("unit price"),
                    "amount": cells.get("line total"),
                }
            )
            for source, target in {
                "invoice number": "invoice_number",
                "vendor": "vendor",
                "date": "date",
                "due date": "due_date",
            }.items():
                data.setdefault(target, cells.get(source, ""))
        else:
            label, value = ([c for c in row if c] + ["", ""])[:2]
            name = re.sub(r"[^a-z]", "", label.lower())
            if name in {"subtotal", "tax", "shipping", "total"}:
                data[name] = value
    return _from_mapping(data)


# Free text without a model. This covers common layouts, not every possible one.

LABELS = {
    "vendor": r"vendor|vndr|supplier",
    "from": r"from",
    "number": r"invoice\s*(?:number|no\.?|#)|inv\s*(?:no\.?|#)|invoice",
    "due": r"due\s*(?:date|dt)|due",
    "date": r"invoice\s*date|date|dt",
    "terms": r"payment\s*terms|pymnt\s*terms|terms",
    "notes": r"notes?",
}
ANY_LABEL = "|".join(LABELS.values())
MONEY = r"-?\$?\s?-?[\d,]*\d(?:\.\d+)?"
ITEM_LINE = re.compile(
    rf"^\s*(?:-\s*)?(?P<item>[A-Za-z][^:$]*?)\s+(?:qty:?\s*|x\s?)?(?P<quantity>-?\d+(?:\.\d+)?)\s+"
    rf"(?:unit\s*price:?\s*|@\s*)?(?P<price>{MONEY})(?:\s*(?:each|ea)\b)?"
    rf"(?:\s+(?P<amount>{MONEY}))?(?:\s+(?P<note>[A-Za-z].*?))?\s*$",
    re.IGNORECASE,
)


def parse_text(text: str) -> Invoice:
    clean = fix_ocr_digits(text)
    due = _label(clean, "due")
    vendor = _label(clean, "vendor") or _label(clean, "from")
    former = re.search(r"\(\s*formerly\s+(.+?)\)", clean, re.IGNORECASE)
    lines = [
        LineItem(
            item=m["item"].strip(),
            quantity=parse_decimal(m["quantity"]),
            unit_price=parse_decimal(m["price"]),
            amount=parse_decimal(m["amount"]),
            note=(m["note"] or "").strip(),
        )
        for m in map(ITEM_LINE.match, clean.splitlines())
        if m and not re.match(rf"(?:{ANY_LABEL}|total|amount|tax)\b", m["item"], re.IGNORECASE)
    ]
    header = re.search(r"invoice\s*#\s*(\S+)", clean, re.IGNORECASE)
    currency = re.search(r"\b(EUR|GBP|CAD|INR|JPY)\b|([€£])", clean)
    symbols = {"€": "EUR", "£": "GBP"}
    return Invoice(
        invoice_number=header.group(1) if header else _label(clean, "number"),
        revision=_first(r"^\s*revision:?\s*(\S+)", clean),
        vendor="" if "@" in vendor else vendor,
        former_vendor_name=former.group(1).strip() if former else "",
        invoice_date=parse_date(_label(clean, "date")),
        due_date=parse_date(due),
        due_date_text=due,
        line_items=lines,
        subtotal=_amount(clean, r"sub-?\s?total"),
        tax=_amount(clean, r"(?:sales\s*)?tax(?:\s*\([^)]*\))?"),
        shipping=_amount(clean, r"shipping"),
        total=_amount(clean, r"(?:grand\s*)?total(?:\s*amount)?|amount\s*due|amt"),
        currency=(currency.group(1) or symbols[currency.group(2)]) if currency else "USD",
        payment_terms=_label(clean, "terms"),
        notes=_label(clean, "notes"),
        corrections=[
            f"{a} read as {b}" for a, b in zip(text.split(), clean.split(), strict=True) if a != b
        ],
    )


def _first(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    return match.group(1).strip() if match else ""


def _label(text: str, name: str) -> str:
    """The value after a label, up to a wide gap, another label or the line end."""
    # A due date often shares its line with another field, one space away.
    start = r"(?:^|(?<!amount)\s)" if name == "due" else r"(?:^|\s{2,})"
    return _first(
        rf"{start}(?:{LABELS[name]})\s*:\s*(\S.*?)(?=\s{{3,}}|\s+(?:{ANY_LABEL})\s*:|\s*$)",
        text,
    )


def _amount(text: str, label: str):
    value = _first(rf"(?:^|\s{{2,}})(?:{label})\s*:\s*({MONEY})", text)
    return parse_decimal(value) if value else None
