"""Public task cards and private behavior checks for the harder Jev pilot."""

BOOK = '''import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from ledger.cli import main


class BookTest(unittest.TestCase):
    def run_cli(self, text, *args, command="total"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.csv"
            path.write_text(text, encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main([command, str(path), *args])
            return code, out.getvalue(), err.getvalue()


'''

CURRENCIES = '''HEADER = "date,payee,amount,category,currency\\n"


def book(*rows):
    return HEADER + "".join(f"2026-01-01,Shop,{amount},food,{cur}\\n" for amount, cur in rows)


'''

RECON = '''import unittest
from datetime import date, timedelta
from decimal import Decimal

from ledger.models import Entry
from ledger.reconcile import reconcile


def e(day, who="A", value="1"):
    return Entry(date(2026, 3, 1) + timedelta(days=day), who, Decimal(value), "food")


'''

TASKS = {str(t["id"]): t for t in [
    {
        "id": "H01", "level": "중상", "title": "Currency totals across model, CSV, report and CLI",
        "allowed": ["ledger/models.py", "ledger/parser.py", "ledger/report.py", "ledger/cli.py", "ledger/currency.py"],
        "spec": """Add independent totals by currency without converting currencies.
- Add a trailing Entry.currency field defaulting to "KRW", keeping old 4-argument callers valid. Add ledger.currency.normalize_currency(text): strip whitespace, accept exactly 3 ASCII letters (upper or lower), return uppercase; ValueError for any other value. Use this function at the CSV, reporting and CLI boundaries rather than duplicating validation.
- parse_csv: optional lowercase header `currency`. A file with no such column defaults each row to KRW; when the column exists, blank, missing and invalid cells raise ValueError. Valid codes are stored normalized on each Entry.
- Public ledger.report.totals_by_currency(entries) returns a dict of normalized currency to Decimal sum in ascending code order. Consume one-shot input once. Keep existing report APIs (including calc_total) unchanged.
- Existing `total FILE` remains the numeric 2-decimal total for a single currency (or `0.00` if empty). Mixed currencies without a filter are rejected; no silent sum. New `total FILE --currency CODE` prints the selected currency total or `0.00` when absent. New `currencies FILE` prints `CODE,amount` per currency, sorted, no header, no output for an empty book. Use `.2f` formatting. On either command, for ValueError, return 2 and print a diagnostic to stderr; no stdout. Argparse's existing behavior for invalid command syntax stays unchanged. Do not change how amounts are parsed.""",
        "red": "invalid choice: 'currencies'",
        "visible": {"tests/test_stage2.py": BOOK + CURRENCIES + '''class Public(BookTest):
    def test_currencies_command(self):
        self.assertEqual(self.run_cli(book(("2.5", " usd "), ("3", "KRW"), ("-1", "USD")),
                                      command="currencies"), (0, "KRW,3.00\\nUSD,1.50\\n", ""))
'''},
        "hidden": BOOK + CURRENCIES + '''from decimal import Decimal

from ledger.currency import normalize_currency
from ledger.report import totals_by_currency
from tests.helpers import E, SAMPLE


class Private(BookTest):
    def test_total_variants(self):
        mixed = book(("2", " usd "), ("3", "EUR"), ("-1.25", "USD"))
        self.assertEqual(self.run_cli(SAMPLE), (0, "77350.00\\n", ""))
        self.assertEqual(self.run_cli(book()), (0, "0.00\\n", ""))
        self.assertEqual(self.run_cli(book(), command="currencies"), (0, "", ""))
        self.assertEqual(self.run_cli(book(("-6", "EUR"))), (0, "-6.00\\n", ""))
        for code, wanted in [(" uSd ", "0.75"), ("KRW", "0.00")]:
            self.assertEqual(self.run_cli(mixed, "--currency", code), (0, wanted + "\\n", ""))
        status, out, err = self.run_cli(mixed)
        self.assertEqual((status, out), (2, ""))
        self.assertTrue(err.strip())

    def test_invalid_codes(self):
        for raw in ("", "U5D", "US", "USDD", "UßX", "ＵＳＤ", "U D"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_currency(raw)
                for args, source in [((), book(("1", raw))), (("--currency", raw), SAMPLE)]:
                    status, out, err = self.run_cli(source, *args)
                    self.assertEqual((status, out), (2, ""))
                    self.assertTrue(err.strip())
        status, out, err = self.run_cli(HEADER + "2026-01-01,Shop,1,food\\n", command="currencies")
        self.assertEqual((status, out), (2, ""))
        self.assertTrue(err.strip())

    def test_streamed_currency_report(self):
        from dataclasses import replace
        base = E("2026-01-01", "Shop", "2.25")
        rows = (x for x in [replace(base, currency=" usd "), base, replace(base, currency="usd", amount=Decimal("-.1"))])
        self.assertEqual(list(totals_by_currency(rows).items()), [("KRW", Decimal("2.25")), ("USD", Decimal("2.15"))])
'''},
    {
        "id": "H02", "level": "중상", "title": "Trace CSV validation failures from CLI to physical source lines",
        "allowed": ["ledger/parser.py", "ledger/cli.py"],
        "spec": """Fix the CSV import path of the existing ledger `total FILE` command; trace the current behavior yourself. Keep `parse_csv(path) -> list[Entry]` and valid input/output compatible. Implement at existing boundaries, not via a separate CLI-only parser.
- Missing header (including empty input), missing required columns (date, payee, amount, category), or duplicate header names raise ValueError whose text starts `line 1:`. Required columns may be reordered; extra named columns are legal. Header names are exact (no normalization); the input may begin with a UTF-8 BOM. A valid header with no data produces an empty list.
- Report the first bad record as ValueError starting `line N:`, with N the one-based *physical starting line* of that record, not its end line. Skip physically empty lines between records; do not skip comma-only rows. Reject short/long rows relative to the entire header, malformed CSV quoting (as rejected by Python csv.reader with strict=True), invalid dates, invalid amounts and non-finite Decimal amounts. A present empty payee or category remains legal. Keep valid multiline fields and current whitespace/date/amount parsing behavior.
- For CSV validation failures or OSError reading the input, `main(["total", path])` returns 2, writes a diagnostic to stderr (include the `line N:` prefix for validation failures), and writes nothing to stdout. A valid result behaves like before. No other CLI behavior changes.""",
        "red": "ValueError not raised",
        "visible": {"tests/test_stage2.py": BOOK + '''from ledger.parser import parse_csv


class Public(BookTest):
    def test_header_only_still_validates_required_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.csv"
            path.write_text("date,payee,category\\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"^line 1:"):
                parse_csv(path)

    def test_total_line_error(self):
        code, out, err = self.run_cli("date,payee,amount,category\\n2026-02-30,Shop,1,food\\n")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("line 2:", err)
'''},
        "hidden": BOOK + '''from decimal import Decimal
from ledger.parser import parse_csv

HEADER = "date,payee,amount,category\\n"


class Private(BookTest):
    def test_diagnostics(self):
        cases = [("", 1), ("\\ndate,payee,payee,amount,category\\n", 1),
                 ("date,payee,amount,category,extra,extra\\n", 1),
                 (HEADER + "2026-01-01,Shop,1\\n", 2), (HEADER + "2026-01-01,Shop,1,food,z\\n", 2),
                 (HEADER + "2026-01-01,Shop,NaN,food\\n", 2), (HEADER + "2026-01-01,Shop,-Infinity,food\\n", 2),
                 (HEADER + "2026-01-01,Shop,wat,food\\n", 2), (HEADER + ",,,\\n", 2),
                 (HEADER + '2026-01-01,Good,1,food\\n\\n2026-01-03,"start\\nend",no,food\\n', 4),
                 (HEADER + '2026-01-01,"multi\\nline",2,food\\n\\n2026-01-04,"open\\nnot closed', 5)]
        for data, line in cases:
            with self.subTest(data=data):
                code, out, err = self.run_cli(data)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(f"line {line}:", err)

    def test_valid_bom_blank_and_multiline(self):
        data = '\\ufeffcategory,extra,amount,payee,date\\r\\n\\r\\n,ignored,"1,200","A\\r\\nB",2026/01/03\\r\\nfood,ignored,-2,,2026-01-05\\r\\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.csv"
            path.write_text(data, encoding="utf-8")
            rows = parse_csv(path)
            self.assertEqual([(r.payee, r.amount, r.category) for r in rows],
                             [("A\\r\\nB", Decimal("1200"), ""), ("", Decimal("-2"), "food")])
        self.assertEqual(self.run_cli(data), (0, "1198.00\\n", ""))
        self.assertEqual(self.run_cli(HEADER), (0, "0.00\\n", ""))

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(main(["total", str(Path(tmp) / "not-there")]), 2)
            self.assertEqual(out.getvalue(), "")
            self.assertTrue(err.getvalue().strip())
'''},
    {
        "id": "H03", "level": "상", "title": "Noncrossing reconciliation with deterministic global tie-breaks",
        "allowed": ["ledger/reconcile.py"],
        "spec": """Create `ledger.reconcile.reconcile(left, right, *, max_days=2)` for pairs of one-shot or reusable iterables of existing Entry objects, in their given order. Return a list of (zero-based left index, zero-based right index) tuples. Each index may occur once and both index sequences must increase strictly (no crossing). Eligible pairs have equal Decimal amount, equal `payee.strip().casefold()`, and absolute calendar-day gap <= max_days. Category does not participate. `max_days` is an int; negative values raise ValueError.
Choose a globally best result: maximize number of pairs, then minimize sum of absolute day gaps, then return the lexicographically smallest list of index pairs. Empty/no-match returns []. Do not sort or mutate either input. No I/O. The implementation design is up to you; it must handle at least 120 x 120 entries including dense tie cases without enumerating all matchings.""",
        "red": "No module named 'ledger.reconcile'",
        "visible": {"tests/test_stage2.py": RECON + '''class Public(unittest.TestCase):
    def test_global_count_beats_greedy_nearest(self):
        self.assertEqual(reconcile([e(1), e(0)], [e(0), e(1)], max_days=1), [(0, 0), (1, 1)])

    def test_nearest_then_index_order(self):
        self.assertEqual(reconcile([e(1)], [e(0), e(1), e(1)]), [(0, 1)])
'''},
        "hidden": RECON + '''import random
import signal
from itertools import combinations


def oracle(left, right, window):
    for k in range(min(len(left), len(right)), -1, -1):
        valid = []
        for ii in combinations(range(len(left)), k):
            for jj in combinations(range(len(right)), k):
                pairs = list(zip(ii, jj))
                gaps = [abs((left[i].date - right[j].date).days) for i, j in pairs]
                if all(gap <= window and (left[i].amount, left[i].payee.strip().casefold()) ==
                       (right[j].amount, right[j].payee.strip().casefold()) for (i, j), gap in zip(pairs, gaps)):
                    valid.append((sum(gaps), pairs))
        if valid:
            return min(valid)[1]


class Private(unittest.TestCase):
    def test_exhaustive_oracle_on_varied_small_books(self):
        rng = random.Random(417)
        for _ in range(160):
            left, right = [[e(rng.randrange(5), rng.choice(("Straße", " STRASSE ", "B")),
                              rng.choice(("1", "1.0", "-2.5"))) for _ in range(rng.randrange(7))] for _ in range(2)]
            window = rng.randrange(3)
            with self.subTest(left=left, right=right, window=window):
                self.assertEqual(reconcile(iter(left), iter(right), max_days=window), oracle(left, right, window))

    def test_crossing_is_forbidden(self):
        self.assertEqual(reconcile([e(0, "A"), e(0, "B")], [e(0, "B"), e(0, "A")]), [(0, 1)])

    def test_dense_ties(self):
        left = [e(0)] * 120
        right = [e(0, "B")] * 20 + [e(0)] * 100
        signal.alarm(10)
        try:
            self.assertEqual(reconcile(left, right, max_days=0), [(i, i + 20) for i in range(100)])
        finally:
            signal.alarm(0)

    def test_negative_window(self):
        with self.assertRaises(ValueError):
            reconcile([], [], max_days=-1)
''',
    },
]}
