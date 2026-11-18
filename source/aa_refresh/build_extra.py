"""Merge AA comparison-page tables (aside repl dumps) into aa-extra.json format. Usage: build_extra.py <dump dir> <out.json>"""
import glob
import json
import sys

EFFORT = "medium"
SKIP = {"Intelligence", "Cost", "Performance", "Features", "Context Window", "Creator", "License", "Input Modality",
        "Output Modality", "Providers"}
INDEXES = {"Intelligence Index", "Finance & Accounting", "Strategy & Ops", "Legal", "Healthcare & Medical",
           "Engineering", "Economics"}  # already in the AA API feed; kept only in the report data


def slug(header: str) -> str:
    # "GPT-6.2 Sol (medium)" -> "gpt-6-2-sol-medium"
    name, eff = header.rsplit(" (", 1)
    return name.lower().replace(".", "-").replace(" ", "-") + "-" + eff.rstrip(")").lower().replace(" ", "-")


def tables(dump_dir: str):
    for f in sorted(glob.glob(f"{dump_dir}/out_*.txt")):
        s = open(f, encoding="utf-8").read()
        if "@@" not in s:
            continue
        for page, v in json.loads(s[s.find("@@") + 2:s.rfind("}") + 1]).items():
            rows = v.get("rows") or []
            if rows and rows[0] and rows[0][0] == "" and "Intelligence Index" in [r[0] for r in rows if r]:
                yield v["url"], rows


def collect(dump_dir: str):
    seen, conflicts, pages = {}, [], {}
    for url, rows in tables(dump_dir):
        header = rows[0]
        for col, h in enumerate(header[1:], 1):
            if not h.endswith(f"({EFFORT})"):
                continue
            s = slug(h)
            vals = {r[0].split("\n")[0]: r[col] for r in rows[1:] if len(r) > col and r[0] not in SKIP}
            pages.setdefault(s, []).append(url)
            if s in seen and seen[s] != vals:
                conflicts.append((s, url))
            seen.setdefault(s, vals)
    return seen, conflicts, pages


if __name__ == "__main__":
    data, conflicts, pages = collect(sys.argv[1])
    assert data, "no comparison tables parsed"
    assert "gpt-6-2-sol-medium" in data and len(pages["gpt-6-2-sol-medium"]) >= 2, "cross-check model missing"
    json.dump({"models": data, "pages": pages, "conflicts": conflicts}, open(sys.argv[2], "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print({k: len(v) for k, v in pages.items()}, "conflicts:", conflicts)
