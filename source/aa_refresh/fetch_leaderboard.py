"""Coding/agentic scores per model x effort from the AA leaderboard page into aa-extra.json (personal use, on request).

The free AA API has no coding/agentic index (null for every model); the leaderboard page embeds every model x effort
row with per-evaluation scores, so no browser is needed.
Usage: fetch_leaderboard.py [aa-extra.json]   (default: decision-router/aa-extra.json under $HERMES_HOME or ~/.hermes)
"""
import datetime
import json
import os
import re
import shutil
import sys
import urllib.request
from pathlib import Path
from typing import Optional

URL = "https://artificialanalysis.ai/leaderboards/models"
EVALS = {"frontiercode-2-0": "FrontierCode-AA 2.0", "terminalbench-4-1": "Terminal-Bench 4.1",
         "automationbench-aa": "AutomationBench-AA"}  # fractions 0-1
ORDER = ("max", "xhigh", "high", "medium", "low")  # a model without a Max row uses its best row for the base slug


def models(html: str) -> list:
    """The leaderboard's initialModels array, decoded from the Next.js RSC chunks."""
    s = "".join(json.loads('"' + c + '"') for c in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S))
    i = s.find("initialModels")
    if i < 0:
        raise ValueError("initialModels not found: AA page layout changed")
    return json.JSONDecoder().raw_decode(s, s.find("[", i))[0]


def scores(rows: list) -> dict:
    """{AA slug as router.aa_slug builds it: {evaluation name: "41.4%"}}."""
    out, best = {}, {}
    for o in rows:
        base, effort = o["release"]["slug"], (o.get("suffix") or "max").split(",")[0].strip().lower()
        vals = {name: f"{o['scores'][k] * 100:.1f}%" for k, name in EVALS.items()
                if isinstance((o.get("scores") or {}).get(k), (int, float))}
        if not vals:
            continue
        out[base if effort == "max" else f"{base}-{effort.replace(' ', '-')}"] = vals
        if effort in ORDER and (base not in best or ORDER.index(effort) < ORDER.index(best[base][0])):
            best[base] = (effort, vals)
    for base, (effort, vals) in best.items():
        if effort != "max":  # e.g. local open-weight models measured only at Xhigh
            out[base] = {"측정 effort": effort.capitalize(), **vals}
    return out


def main(path: Optional[Path] = None) -> None:
    if path is None:
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()
        path = home / "decision-router" / "aa-extra.json"
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    new = scores(models(urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")))
    if not new:
        raise SystemExit("no scores parsed; aa-extra.json left unchanged")
    old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"scores": {}}
    today = datetime.date.today().isoformat()
    if path.is_file():
        backup = path.with_name(f"aa-extra.{today.replace('-', '')}.bak.json")
        if not backup.exists():  # never overwrite the first backup on a re-run
            shutil.copy2(path, backup)
        print("backup:", backup)
    merged = old.get("scores", {})
    for slug, evaluations in new.items():
        row = merged.setdefault(slug, {})
        row.pop("측정 effort", None)  # an updated base slug may now have an actual Max row
        row.update(evaluations)
    path.write_text(json.dumps({"source": f"{URL} (personal use)", "fetched": today,
                                "effort": "per slug (-low/-medium/-high/-xhigh, bare = max or best)", "scores": merged},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("written:", path, "slugs:", len(new), "kept old:", len(merged) - len(new))


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
