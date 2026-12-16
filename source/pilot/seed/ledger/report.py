import csv
from collections import defaultdict
from decimal import Decimal
from typing import Dict, Iterable

from .models import Entry


def calc_total(entries: Iterable[Entry]) -> Decimal:
    return sum((e.amount for e in entries), Decimal("0"))


def by_category(entries: Iterable[Entry]) -> Dict[str, Decimal]:
    out = defaultdict(lambda: Decimal("0"))
    for e in entries:
        out[e.category] += e.amount
    return dict(sorted(out.items()))


def write_category_csv(entries, path) -> None:
    rows = by_category(entries)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["category", "amount"])
        for k, v in rows.items():
            w.writerow([k, f"{v:.2f}"])
        w.writerow(["TOTAL", f"{calc_total(entries):.2f}"])


def write_payee_csv(entries, path) -> None:
    rows = defaultdict(lambda: Decimal("0"))
    for e in entries:
        rows[e.payee] += e.amount
    rows = dict(sorted(rows.items()))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["payee", "amount"])
        for k, v in rows.items():
            w.writerow([k, f"{v:.2f}"])
        w.writerow(["TOTAL", f"{calc_total(entries):.2f}"])
