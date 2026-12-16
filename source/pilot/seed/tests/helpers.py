import os
import tempfile
from datetime import date
from decimal import Decimal

from ledger.models import Entry

SAMPLE = """date,payee,amount,category
2026-11-30,Coffee Bean,4500,food
2026-12-01,Coffee Bean,4500,food
2026/12/02,Metro,1350,transport
2026-12-05,Mart,"52,300",food
2026-12-05,Mart,-2300,food
2026-12-20,Netflix,17000,subscription
"""


def write_tmp(text: str, suffix=".csv") -> str:
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def E(d, payee, amount, cat="food"):
    return Entry(date.fromisoformat(d), payee, Decimal(str(amount)), cat)
