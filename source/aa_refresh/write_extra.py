"""Write aa-extra.json from build_extra.py output; models AA no longer compares keep old values tagged with their date.
Usage: write_extra.py <merged.json> <aa-extra.json> <fetched YYYY-MM-DD>"""
import json
import shutil
import sys
from pathlib import Path

KEEP = ["AA-Briefcase v1.1", "AutomationBench-AA", "Terminal-Bench 4.0", "Terminal-Bench 4.1", "FrontierCode-AA 2.0", "AA-Omniscience v1.1",
        "GDP.pdf", "HLE-Diamond", "CritPt v2 (Hard Subset)", "Terminal-Bench-Science 0.1"]

merged, out, fetched = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2]), sys.argv[3]
old = json.loads(out.read_text(encoding="utf-8"))
backup = out.with_name(f"aa-extra.{fetched.replace('-', '')}.bak.json")
if not backup.exists():  # never overwrite the first backup on a re-run
    shutil.copy2(out, backup)
scores = {s: {k: v[k] for k in KEEP if v.get(k) not in (None, "", "--")} for s, v in merged["models"].items()}
for s, v in old["scores"].items():
    if s not in scores:  # deprecated on AA: comparison page 404, keep last values but say how old they are
        scores[s] = {"수집": f"{old['fetched']}(AA 폐기모델, 구버전 평가)", **v}
out.write_text(json.dumps({"source": old["source"], "fetched": fetched, "effort": "medium", "scores": scores},
                          ensure_ascii=False, indent=1), encoding="utf-8")
print("backup:", backup, "models:", sorted(scores))
