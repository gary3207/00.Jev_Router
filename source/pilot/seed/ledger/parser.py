import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import List

from .models import Entry

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d")
REQUIRED = ("date", "payee", "amount", "category")


def parse_date(text: str) -> date:
    """Parse YYYY-MM-DD or YYYY/MM/DD (surrounding spaces allowed)."""
    text = text.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"bad date: {text!r}")


def parse_amount(text: str) -> Decimal:
    try:
        return Decimal(text.replace(",", "").strip())
    except InvalidOperation:
        raise ValueError(f"bad amount: {text!r}") from None


def parse_csv(path) -> List[Entry]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return [Entry(parse_date(r["date"]), r["payee"].strip(), parse_amount(r["amount"]), r["category"].strip())
            for r in rows]
