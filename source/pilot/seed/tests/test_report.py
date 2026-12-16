import os
import tempfile
import unittest
from decimal import Decimal

from ledger.parser import parse_csv
from ledger.report import by_category, calc_total, write_category_csv
from tests.helpers import SAMPLE, write_tmp


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.rows = parse_csv(write_tmp(SAMPLE))

    def test_total(self):
        self.assertEqual(calc_total(self.rows), Decimal("77350"))

    def test_by_category(self):
        self.assertEqual(by_category(self.rows), {"food": Decimal("59000"), "subscription": Decimal("17000"),
                                                  "transport": Decimal("1350")})

    def test_category_csv(self):
        out = os.path.join(tempfile.mkdtemp(), "c.csv")
        write_category_csv(self.rows, out)
        with open(out, encoding="utf-8") as f:
            self.assertEqual(f.read().splitlines()[-1], "TOTAL,77350.00")


if __name__ == "__main__":
    unittest.main()
