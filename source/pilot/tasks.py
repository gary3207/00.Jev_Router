"""Pilot task cards for 'frontier designs, local Qwen4 implements' (decision-router stage 2).

Each task: the designer (frontier) fixes the interface and writes visible tests first; hidden tests stay out of the
workspace until verification, to catch code fitted to the visible tests.
"""

COMMON_RULES = ("Rules: Python 3.9 (use typing.List/Dict/Optional/Tuple, no `X | Y` unions, no match, no tomllib); "
                "no new dependencies; keep existing behavior and error handling; no unrelated edits; do not edit "
                "files outside 'Files you may change' (tests written by the designer are read-only unless listed).")

TASKS = [
    {
        "id": "T01", "level": "하", "title": "format_currency",
        "allowed": ["ledger/util.py"],
        "spec": """Add to ledger/util.py:
    def format_currency(amount: Decimal, symbol: str = "₩") -> str
- Thousands separators with commas.
- If the amount (rounded half-up to 2 decimals) has no fractional part, show no decimals: Decimal("1234") -> "₩1,234".
- Otherwise show exactly 2 decimals: Decimal("1234.5") -> "₩1,234.50"; Decimal("12.345"), "$" -> "$12.35".
- Negative amounts put the sign before the symbol: Decimal("-2300") -> "-₩2,300".
- Zero -> "₩0".""",
        "visible": {"tests/test_util.py": '''import unittest
from decimal import Decimal

from ledger.util import format_currency


class FormatCurrencyTest(unittest.TestCase):
    def test_integer(self):
        self.assertEqual(format_currency(Decimal("1234")), "₩1,234")

    def test_negative(self):
        self.assertEqual(format_currency(Decimal("-2300")), "-₩2,300")


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import unittest
from decimal import Decimal

from ledger.util import format_currency


class Hidden(unittest.TestCase):
    def test_cases(self):
        for amount, sym, want in [("1234.5", "₩", "₩1,234.50"), ("0", "₩", "₩0"), ("1000000", "₩", "₩1,000,000"),
                                  ("12.345", "$", "$12.35"), ("-1234.56", "₩", "-₩1,234.56"), ("999.999", "₩", "₩1,000"),
                                  ("5.00", "₩", "₩5")]:
            self.assertEqual(format_currency(Decimal(amount), sym), want, amount)
''',
    },
    {
        "id": "T02", "level": "하", "title": "tests for parse_date",
        "allowed": ["tests/test_dates.py"],
        "spec": """Create tests/test_dates.py (unittest) for ledger.parser.parse_date. Do not change ledger/.
Cover at least: YYYY-MM-DD, YYYY/MM/DD, surrounding spaces, an impossible date ("2026-02-30") raising ValueError,
an unsupported separator ("2026.12.01") raising ValueError, and an empty string raising ValueError.
The tests must pass against the current parser.""",
        "test_cmd": "python3 -m unittest tests.test_dates -v",
        "visible": {},
        "hidden": "MUTATION",
    },
    {
        "id": "T03", "level": "하", "title": "--version flag",
        "allowed": ["ledger/cli.py"],
        "spec": """Add a top-level --version option to the CLI parser in ledger/cli.py:
`ledger --version` prints "ledger <version>" and exits with status 0 (argparse's version action is fine).
<version> must come from ledger.__version__; do not write the version number literally in cli.py.""",
        "visible": {"tests/test_version.py": '''import contextlib
import io
import unittest

import ledger
from ledger.cli import main


class VersionTest(unittest.TestCase):
    def test_version(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(buf.getvalue().strip(), "ledger " + ledger.__version__)


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import pathlib
import unittest

from ledger.cli import main


class Hidden(unittest.TestCase):
    def test_no_literal_version(self):
        self.assertNotIn("0.3.0", pathlib.Path("ledger/cli.py").read_text(encoding="utf-8"))

    def test_total_still_needs_subcommand(self):
        with self.assertRaises(SystemExit) as cm:
            main([])
        self.assertNotEqual(cm.exception.code, 0)
''',
    },
    {
        "id": "T04", "level": "하", "title": "rename calc_total -> total_amount",
        "allowed": ["ledger/report.py", "ledger/cli.py", "tests/test_report.py"],
        "spec": """Rename ledger.report.calc_total to total_amount and update every caller (ledger/report.py,
ledger/cli.py, tests/test_report.py). Keep a deprecated alias in ledger/report.py:
    def calc_total(entries): warns DeprecationWarning("calc_total is deprecated; use total_amount") and returns
    total_amount(entries).
Nothing inside the package may still call calc_total.""",
        "visible": {},
        "hidden": '''import pathlib
import unittest
import warnings
from decimal import Decimal

from ledger import report
from tests.helpers import E


class Hidden(unittest.TestCase):
    def test_alias_warns_and_matches(self):
        rows = [E("2026-12-01", "a", "10"), E("2026-12-02", "b", "-3")]
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            self.assertEqual(report.calc_total(rows), Decimal("7"))
        self.assertTrue(any(issubclass(x.category, DeprecationWarning) for x in w))
        self.assertEqual(report.total_amount(rows), Decimal("7"))

    def test_no_internal_callers(self):
        for f in ("ledger/cli.py", "tests/test_report.py"):
            self.assertNotIn("calc_total", pathlib.Path(f).read_text(encoding="utf-8"), f)
        src = pathlib.Path("ledger/report.py").read_text(encoding="utf-8")
        self.assertEqual(src.count("calc_total("), 1, "only the alias definition may mention calc_total(")
''',
    },
    {
        "id": "T05", "level": "중하", "title": "memo column and row validation",
        "allowed": ["ledger/models.py", "ledger/parser.py"],
        "spec": """1. Entry gets a 5th field `memo: str = ""` (existing 4-argument construction must keep working).
2. parse_csv reads an optional "memo" column (stripped); files without it give memo "".
3. If the header lacks a required column (date, payee, amount, category), raise
   ValueError("missing column: <name>") for the first missing one in that order.
4. If a required value is empty or only spaces, raise ValueError("line <n>: empty <column>") where n is the CSV
   line number (header is line 1, first data row is line 2). Check columns in the order date, payee, amount,
   category.""",
        "visible": {"tests/test_memo.py": '''import unittest

from ledger.parser import parse_csv
from tests.helpers import write_tmp


class MemoTest(unittest.TestCase):
    def test_memo(self):
        rows = parse_csv(write_tmp("date,payee,amount,category,memo\\n2026-12-01,A,10,food, lunch \\n"))
        self.assertEqual(rows[0].memo, "lunch")

    def test_missing_column(self):
        with self.assertRaisesRegex(ValueError, "^missing column: amount$"):
            parse_csv(write_tmp("date,payee,category\\n2026-12-01,A,food\\n"))


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import unittest
from datetime import date
from decimal import Decimal

from ledger.models import Entry
from ledger.parser import parse_csv
from tests.helpers import SAMPLE, write_tmp


class Hidden(unittest.TestCase):
    def test_no_memo_column(self):
        self.assertTrue(all(r.memo == "" for r in parse_csv(write_tmp(SAMPLE))))

    def test_positional_entry(self):
        self.assertEqual(Entry(date(2026, 1, 1), "a", Decimal(1), "c").memo, "")

    def test_empty_value_line_number(self):
        text = "date,payee,amount,category\\n2026-12-01,A,1,f\\n2026-12-02,B,2,f\\n2026-12-03,C, ,f\\n"
        with self.assertRaisesRegex(ValueError, "^line 4: empty amount$"):
            parse_csv(write_tmp(text))

    def test_first_missing_in_order(self):
        with self.assertRaisesRegex(ValueError, "^missing column: payee$"):
            parse_csv(write_tmp("date,category\\n2026-12-01,f\\n"))

    def test_first_empty_in_order(self):
        with self.assertRaisesRegex(ValueError, "^line 2: empty payee$"):
            parse_csv(write_tmp("date,payee,amount,category\\n2026-12-01,,,f\\n"))
''',
    },
    {
        "id": "T06", "level": "중하", "title": "monthly_summary",
        "allowed": ["ledger/report.py"],
        "spec": """Add to ledger/report.py:
    def monthly_summary(entries, category: Optional[str] = None) -> Dict[str, Decimal]
Keys are "YYYY-MM" strings in ascending order; values are the sum of amounts (refunds included) for that month.
With `category`, only entries of that category count. Months without counted entries are absent. Empty -> {}.""",
        "visible": {"tests/test_monthly.py": '''import unittest
from decimal import Decimal

from ledger.parser import parse_csv
from ledger.report import monthly_summary
from tests.helpers import SAMPLE, write_tmp


class MonthlyTest(unittest.TestCase):
    def test_sample(self):
        self.assertEqual(monthly_summary(parse_csv(write_tmp(SAMPLE))),
                         {"2026-11": Decimal("4500"), "2026-12": Decimal("72850")})


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import unittest
from decimal import Decimal

from ledger.parser import parse_csv
from ledger.report import monthly_summary
from tests.helpers import E, SAMPLE, write_tmp


class Hidden(unittest.TestCase):
    def test_category(self):
        self.assertEqual(monthly_summary(parse_csv(write_tmp(SAMPLE)), category="food"),
                         {"2026-11": Decimal("4500"), "2026-12": Decimal("54500")})
        self.assertEqual(monthly_summary(parse_csv(write_tmp(SAMPLE)), category="none"), {})

    def test_empty_and_order(self):
        self.assertEqual(monthly_summary([]), {})
        rows = [E("2027-01-03", "a", 1), E("2026-02-01", "b", 2), E("2026-10-09", "c", 3)]
        self.assertEqual(list(monthly_summary(rows)), ["2026-02", "2026-10", "2027-01"])
''',
    },
    {
        "id": "T07", "level": "중하", "title": "export_json",
        "allowed": ["ledger/export.py"],
        "spec": """Create ledger/export.py with:
    def export_json(entries, path) -> int
Writes a JSON array of objects {"date": "YYYY-MM-DD", "payee": str, "amount": "<2 decimals>", "category": str}
in input order, with ensure_ascii=False, indent=2, UTF-8, and a trailing newline. amount is a string with exactly
2 decimals (Decimal("-2300") -> "-2300.00"). Returns the number of entries written. Empty input writes "[]\\n".""",
        "visible": {"tests/test_export.py": '''import json
import os
import tempfile
import unittest

from ledger.export import export_json
from ledger.parser import parse_csv
from tests.helpers import SAMPLE, write_tmp


class ExportTest(unittest.TestCase):
    def test_export(self):
        out = os.path.join(tempfile.mkdtemp(), "e.json")
        self.assertEqual(export_json(parse_csv(write_tmp(SAMPLE)), out), 6)
        with open(out, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data[0], {"date": "2026-11-30", "payee": "Coffee Bean", "amount": "4500.00",
                                   "category": "food"})


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import os
import tempfile
import unittest

from ledger.export import export_json
from tests.helpers import E


class Hidden(unittest.TestCase):
    def path(self):
        return os.path.join(tempfile.mkdtemp(), "e.json")

    def test_korean_negative_newline(self):
        p = self.path()
        export_json([E("2026-12-05", "이마트", "-2300", "식비")], p)
        text = open(p, encoding="utf-8").read()
        self.assertIn('"이마트"', text)
        self.assertIn('"-2300.00"', text)
        self.assertTrue(text.endswith("\\n") and not text.endswith("\\n\\n"))
        self.assertIn('\\n  {', text)  # indent=2

    def test_empty(self):
        p = self.path()
        self.assertEqual(export_json([], p), 0)
        self.assertEqual(open(p, encoding="utf-8").read(), "[]\\n")

    def test_rounding_two_decimals(self):
        p = self.path()
        export_json([E("2026-12-05", "a", "1.5")], p)
        self.assertIn('"1.50"', open(p, encoding="utf-8").read())
''',
    },
    {
        "id": "T08", "level": "중하", "title": "load_config",
        "allowed": ["ledger/config.py"],
        "spec": """Create ledger/config.py with:
    DEFAULTS = {"currency": "₩", "budgets": {}}
    def load_config(path) -> dict
- Missing file -> a fresh copy of the defaults (callers mutating the result must not change DEFAULTS).
- Otherwise read a JSON object and merge it over the defaults.
- Unknown top-level key -> ValueError("unknown key: <key>") (first unknown key in file order).
- currency must be a non-empty string, else ValueError("currency must be a non-empty string").
- budgets must be an object whose values are int or float (not bool), converted with Decimal(str(value));
  otherwise ValueError("budget for <category> must be a number").""",
        "visible": {"tests/test_config.py": '''import json
import os
import tempfile
import unittest
from decimal import Decimal

from ledger.config import load_config


class ConfigTest(unittest.TestCase):
    def test_missing_file(self):
        self.assertEqual(load_config("/nonexistent/x.json"), {"currency": "₩", "budgets": {}})

    def test_budgets(self):
        p = os.path.join(tempfile.mkdtemp(), "c.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"budgets": {"food": 50000, "fun": 12.5}}, f)
        self.assertEqual(load_config(p)["budgets"], {"food": Decimal("50000"), "fun": Decimal("12.5")})


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import json
import os
import tempfile
import unittest

from ledger.config import DEFAULTS, load_config


def cfg(obj):
    p = os.path.join(tempfile.mkdtemp(), "c.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    return p


class Hidden(unittest.TestCase):
    def test_unknown_key(self):
        with self.assertRaisesRegex(ValueError, "^unknown key: colour$"):
            load_config(cfg({"currency": "$", "colour": 1, "zz": 2}))

    def test_bad_budget(self):
        for bad in ("abc", True, None, [1]):
            with self.assertRaisesRegex(ValueError, "^budget for food must be a number$"):
                load_config(cfg({"budgets": {"food": bad}}))

    def test_currency(self):
        for bad in ("", 5):
            with self.assertRaisesRegex(ValueError, "^currency must be a non-empty string$"):
                load_config(cfg({"currency": bad}))
        self.assertEqual(load_config(cfg({"currency": "$"}))["currency"], "$")

    def test_defaults_not_shared(self):
        c = load_config("/nonexistent/x.json")
        c["budgets"]["x"] = 1
        c["currency"] = "?"
        self.assertEqual(DEFAULTS, {"currency": "₩", "budgets": {}})
        self.assertEqual(load_config("/nonexistent/x.json")["budgets"], {})
''',
    },
    {
        "id": "T09", "level": "중", "title": "over_budget",
        "allowed": ["ledger/report.py"],
        "spec": """Add to ledger/report.py:
    def over_budget(entries, budgets: Dict[str, Decimal]) -> List[Tuple[str, Decimal, Decimal]]
Returns (category, spent, budget) for categories present in `budgets` whose spent (sum of amounts, refunds reduce
it) is strictly greater than the budget. Order: overage (spent - budget) descending, ties by category ascending.
Categories with no entries are never over budget.""",
        "visible": {"tests/test_budget.py": '''import unittest
from decimal import Decimal

from ledger.parser import parse_csv
from ledger.report import over_budget
from tests.helpers import SAMPLE, write_tmp


class BudgetTest(unittest.TestCase):
    def test_sample(self):
        rows = parse_csv(write_tmp(SAMPLE))
        self.assertEqual(over_budget(rows, {"food": Decimal("50000"), "transport": Decimal("2000")}),
                         [("food", Decimal("59000"), Decimal("50000"))])


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import unittest
from decimal import Decimal as D

from ledger.report import over_budget
from tests.helpers import E


class Hidden(unittest.TestCase):
    def test_order_and_edges(self):
        rows = [E("2026-12-01", "a", 30, "b"), E("2026-12-01", "a", 30, "a"), E("2026-12-01", "a", 50, "c"),
                E("2026-12-02", "a", 10, "eq"), E("2026-12-03", "a", 40, "r"), E("2026-12-04", "a", -20, "r")]
        budgets = {"a": D(20), "b": D(20), "c": D(10), "eq": D(10), "r": D(25), "none": D(0)}
        self.assertEqual(over_budget(rows, budgets), [("c", D(50), D(10)), ("a", D(30), D(20)), ("b", D(30), D(20))])

    def test_empty(self):
        self.assertEqual(over_budget([], {"a": D(1)}), [])
''',
    },
    {
        "id": "T10", "level": "중", "title": "summary subcommand",
        "allowed": ["ledger/cli.py"],
        "spec": """Add a `summary FILE --month YYYY-MM` subcommand to ledger/cli.py (main returns the exit status).
- --month is required and must be YYYY-MM with month 01-12; otherwise print
  "error: month must be YYYY-MM" to stderr and return 2 (do not raise).
- For entries in that month print one line per category, sorted by category: "<category>\\t<amount>" with 2
  decimals, then "TOTAL\\t<amount>". Use the existing by_category and calc_total from ledger.report.
- If the month has no entries print "no entries" and return 0.""",
        "visible": {"tests/test_summary.py": '''import contextlib
import io
import unittest

from ledger.cli import main
from tests.helpers import SAMPLE, write_tmp


class SummaryTest(unittest.TestCase):
    def test_december(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(main(["summary", write_tmp(SAMPLE), "--month", "2026-12"]), 0)
        self.assertEqual(buf.getvalue().splitlines(), ["food\\t54500.00", "subscription\\t17000.00",
                                                      "transport\\t1350.00", "TOTAL\\t72850.00"])


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import contextlib
import io
import unittest

from ledger.cli import main
from tests.helpers import SAMPLE, write_tmp


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


class Hidden(unittest.TestCase):
    def test_bad_months(self):
        f = write_tmp(SAMPLE)
        for m in ("2026-13", "2026-1", "2026/12", "26-12", "2026-00"):
            code, out, err = run("summary", f, "--month", m)
            self.assertEqual((code, err.strip()), (2, "error: month must be YYYY-MM"), m)

    def test_empty_month(self):
        self.assertEqual(run("summary", write_tmp(SAMPLE), "--month", "2025-01")[:2], (0, "no entries\\n"))

    def test_november(self):
        self.assertEqual(run("summary", write_tmp(SAMPLE), "--month", "2026-11")[1].splitlines(),
                         ["food\\t4500.00", "TOTAL\\t4500.00"])

    def test_total_unchanged(self):
        self.assertEqual(run("total", write_tmp(SAMPLE))[1].strip(), "77350.00")
''',
    },
    {
        "id": "T11", "level": "중", "title": "find_duplicates",
        "allowed": ["ledger/dedupe.py"],
        "spec": """Create ledger/dedupe.py with:
    def find_duplicates(entries, window_days: int = 1) -> List[List[Entry]]
Two entries are linked when payee matches case-insensitively after strip(), amounts are equal, and their dates are
at most window_days apart. Groups are the connected sets of linked entries (links chain: a~b and b~c put a, b, c in
one group even if a and c are further apart). Return only groups with 2+ entries. Inside a group sort by date, keeping
input order for equal dates; order groups by their first entry's date, then by lower-cased payee.""",
        "visible": {"tests/test_dedupe.py": '''import unittest

from ledger.dedupe import find_duplicates
from ledger.parser import parse_csv
from tests.helpers import SAMPLE, write_tmp


class DedupeTest(unittest.TestCase):
    def test_sample(self):
        rows = parse_csv(write_tmp(SAMPLE))
        self.assertEqual(find_duplicates(rows), [[rows[0], rows[1]]])


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import unittest

from ledger.dedupe import find_duplicates
from tests.helpers import E


class Hidden(unittest.TestCase):
    def test_chain(self):
        a, b, c = E("2026-12-01", "X", 5), E("2026-12-02", "x ", 5), E("2026-12-03", " X", 5)
        self.assertEqual(find_duplicates([c, a, b]), [[a, b, c]])

    def test_window_zero_and_amount(self):
        a, b, c = E("2026-12-01", "X", 5), E("2026-12-01", "X", 5), E("2026-12-02", "X", 5)
        d = E("2026-12-01", "X", 6)
        self.assertEqual(find_duplicates([a, b, c, d], window_days=0), [[a, b]])

    def test_group_order(self):
        z1, z2 = E("2026-12-01", "zed", 1), E("2026-12-01", "zed", 1)
        a1, a2 = E("2026-12-01", "Abc", 1), E("2026-12-02", "abc", 1)
        e1, e2 = E("2026-11-01", "e", 2), E("2026-11-02", "e", 2)
        self.assertEqual(find_duplicates([z1, z2, a1, a2, e1, e2]), [[e1, e2], [a1, a2], [z1, z2]])

    def test_far_apart(self):
        self.assertEqual(find_duplicates([E("2026-12-01", "x", 1), E("2026-12-03", "x", 1)]), [])
''',
    },
    {
        "id": "T12", "level": "중", "title": "refactor csv writers",
        "allowed": ["ledger/report.py"],
        "spec": """Refactor ledger/report.py: write_category_csv and write_payee_csv duplicate their file writing.
Extract one private helper
    def _write_rows(path, header: str, rows: Dict[str, Decimal], total: Decimal) -> None
and make both functions use it. Their output must stay byte-for-byte identical (header row, one row per key with 2
decimals, final TOTAL row, csv module defaults). Only the two public functions and the new helper may change.""",
        "visible": {"tests/test_payee_csv.py": '''import os
import tempfile
import unittest

from ledger.parser import parse_csv
from ledger.report import write_payee_csv
from tests.helpers import SAMPLE, write_tmp


class PayeeCsvTest(unittest.TestCase):
    def test_payee_csv(self):
        out = os.path.join(tempfile.mkdtemp(), "p.csv")
        write_payee_csv(parse_csv(write_tmp(SAMPLE)), out)
        with open(out, encoding="utf-8") as f:
            self.assertEqual(f.read().splitlines()[1], "Coffee Bean,9000.00")


if __name__ == "__main__":
    unittest.main()
'''},
        "hidden": '''import ast
import os
import pathlib
import tempfile
import unittest

from ledger.parser import parse_csv
from ledger.report import write_category_csv, write_payee_csv
from tests.helpers import SAMPLE, write_tmp

CAT = (b"category,amount\\r\\nfood,59000.00\\r\\nsubscription,17000.00\\r\\ntransport,1350.00\\r\\n"
       b"TOTAL,77350.00\\r\\n")
PAY = (b"payee,amount\\r\\nCoffee Bean,9000.00\\r\\nMart,50000.00\\r\\nMetro,1350.00\\r\\nNetflix,17000.00\\r\\n"
       b"TOTAL,77350.00\\r\\n")


class Hidden(unittest.TestCase):
    def test_golden_bytes(self):
        rows = parse_csv(write_tmp(SAMPLE))
        for fn, want in ((write_category_csv, CAT), (write_payee_csv, PAY)):
            p = os.path.join(tempfile.mkdtemp(), "o.csv")
            fn(rows, p)
            self.assertEqual(pathlib.Path(p).read_bytes(), want, fn.__name__)

    def test_single_writer(self):
        tree = ast.parse(pathlib.Path("ledger/report.py").read_text(encoding="utf-8"))
        funcs = {f.name: f for f in tree.body if isinstance(f, ast.FunctionDef)}
        self.assertIn("_write_rows", funcs)
        for name in ("write_category_csv", "write_payee_csv"):
            src = ast.dump(funcs[name])
            self.assertNotIn("writer", src, name)
            self.assertIn("_write_rows", src, name)
''',
    },
]
