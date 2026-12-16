from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Entry:
    date: date
    payee: str
    amount: Decimal  # negative = refund
    category: str
