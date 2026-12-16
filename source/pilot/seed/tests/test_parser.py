import unittest
from datetime import date
from decimal import Decimal

from ledger.parser import parse_csv
from tests.helpers import SAMPLE, write_tmp


class ParserTest(unittest.TestCase):
    def test_parse_sample(self):
        rows = parse_csv(write_tmp(SAMPLE))
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[2].date, date(2026, 12, 2))
        self.assertEqual(rows[3].amount, Decimal("52300"))
        self.assertEqual(rows[4].amount, Decimal("-2300"))


if __name__ == "__main__":
    unittest.main()
