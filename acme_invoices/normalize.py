"""Turn messy text into comparable values."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d-%b-%Y",
    "%b %d %Y",
    "%B %d %Y",
    "%d %b %Y",
    "%d %B %Y",
    "%Y/%m/%d",
)


def fix_ocr_digits(text: str) -> str:
    """Repair letter O and l inside tokens that are otherwise numeric, such as 2O26."""

    def repair(match: re.Match) -> str:
        token = match.group()
        return re.sub("[Oo]", "0", token).replace("l", "1")

    return re.sub(r"(?<![A-Za-z0-9])[$]?\d[\dOol.,]*[Ool][\dOol.,]*(?![A-Za-z])", repair, text)


def parse_decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    text = fix_ocr_digits(str(value)).strip()
    negative = text.startswith("(") and text.endswith(")")
    text = re.sub(r"[^\d.\-]", "", text)
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return -number if negative else number


def parse_date(value) -> date | None:
    text = fix_ocr_digits(str(value or "")).strip().replace(",", "")
    text = re.sub(r"\s+", " ", text)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def invoice_number(value: str) -> str:
    """INV 1012, 1012 and inv-1012 are the same invoice."""
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"(?:INV(?:OICE)?)?[\s\-#:]*(\d+)", text)
    return f"INV-{match.group(1)}" if match else re.sub(r"\s+", "-", text)


def vendor_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def item_key(value: str) -> str:
    """Drop spacing and trailing remarks: 'Widget A' and 'WidgetA (rush order)' match."""
    without_remark = re.sub(r"\(.*?\)", "", str(value or ""))
    return re.sub(r"[^a-z0-9]", "", without_remark.lower())


def money(amount: Decimal | None, currency: str = "USD") -> str:
    if amount is None:
        return "not stated"
    sign = "-" if amount < 0 else ""
    text = f"{sign}{'$' if currency == 'USD' else ''}{abs(amount):,.2f}"
    return text if currency == "USD" else f"{text} {currency}"
