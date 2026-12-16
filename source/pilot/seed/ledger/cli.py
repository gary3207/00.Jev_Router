import argparse
import sys

from .parser import parse_csv
from .report import calc_total


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledger")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("total", help="print the total of a CSV file")
    t.add_argument("file")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "total":
        print(f"{calc_total(parse_csv(args.file)):.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
