import contextlib
import io
import unittest

from ledger.cli import main
from tests.helpers import SAMPLE, write_tmp


class CliTest(unittest.TestCase):
    def test_total(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(main(["total", write_tmp(SAMPLE)]), 0)
        self.assertEqual(buf.getvalue().strip(), "77350.00")


if __name__ == "__main__":
    unittest.main()
