"""Stage-2 pilot runner: frontier designs (task cards + tests), a #sub: tag sends them to the local model (tier L), then
this script verifies like the parent should (tests, hidden tests, scope), retries once locally, then uses A (automatic). This historical benchmark is not the production retry policy.

Usage (Mac): python3 run_pilot.py T01 [T02 ...] | all. Logs and workspaces default to ~/.hermes/cache/scratch/.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from tasks import COMMON_RULES, TASKS

HERE = Path(__file__).resolve().parent
SEED = HERE / "seed"
SCRATCH = Path.home() / ".hermes/cache/scratch"
WORK = Path(os.environ.get("PILOT_WORK", SCRATCH / "jev-pilot"))
RESULTS = Path(os.environ.get("PILOT_RESULTS", SCRATCH / "jev-pilot-results.jsonl"))
STATE_DB = Path.home() / ".hermes/state.db"
PY = "/usr/bin/python3"  # the Python 3.9 the cards promise
RUN_TIMEOUT = 2400
CHILD_PROTOCOL = ("If you cannot finish without a decision only the user can make, do not guess: stop and make your "
                  "whole final answer one line 'NEEDS_INPUT: <one concise question>'.")
LOCAL_TAG = os.environ.get("PILOT_LOCAL_TAG", "#sub:glimmer")  # local_alias without "local-"
MAIN_TAG = "#openai-codex/gpt-6.1-terra"  # relay only; the designer/reviewer role is this pilot script + Opus


def sh(cmd, cwd, timeout=600):
    p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr)[-6000:]


def test_cmd(t):
    return t.get("test_cmd", "python3 -m unittest -q")


def card(t, ws):
    return (f"# Task {t['id']}: {t['title']}\n\nWorkspace: {ws} (git repo)\n"
            f"Files you may change: {', '.join(t['allowed'])}\n\n{t['spec']}\n\n{COMMON_RULES}\n\n"
            f"Test command: cd {ws} && {test_cmd(t)}\n\n"
            "When done, reply with the files you changed and the final test output.\n")


def setup(t):
    ws = WORK / t["id"]
    shutil.rmtree(ws, ignore_errors=True)
    shutil.copytree(SEED, ws, ignore=shutil.ignore_patterns("__pycache__"))
    for rel, text in t["visible"].items():
        (ws / rel).write_text(text, encoding="utf-8")
    (ws / "CARD.md").write_text(card(t, ws), encoding="utf-8")
    (ws / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
    sh("git init -q && git add -A && git -c user.name=pilot -c user.email=p@x commit -qm seed", ws)
    return ws


def context(t, ws, tier, retry_file=None):
    lines = [LOCAL_TAG] * (tier == "L") + [f"Files you may change: {', '.join(t['allowed'])}", f"Test command: cd {ws} && {test_cmd(t)}"]
    if retry_file:
        lines.append(f"Your previous attempt failed verification. Read {retry_file} first and fix the cause; "
                     "keep the parts that were right.")
    return "\n".join(lines + [CHILD_PROTOCOL])


def relay(t, ws, tier, retry_file=None):
    goal = f"Implement the task card in {ws}/CARD.md. Read it first and follow it exactly. Work only inside {ws}."
    prompt = (f"{MAIN_TAG}\nPilot relay. Do not read, run or edit any file yourself. Call delegate_task exactly once "
              f"with one task whose fields are copied verbatim from the JSON below, then reply with three lines "
              f"'ROUTE: <the task route label>', 'MODEL: <model it ran on>', 'STATUS: <status>' followed by the "
              f"child's final answer verbatim.\n"
              + json.dumps({"goal": goal, "context": context(t, ws, tier, retry_file)}, ensure_ascii=False, indent=1))
    qf = WORK / f"{t['id']}.{tier}.{int(time.time())}.prompt.txt"
    qf.write_text(prompt, encoding="utf-8")
    t0 = time.time()
    try:
        code, out = sh(["hermes", "chat", "--query-file", str(qf), "-Q", "--in", str(ws), "--source", "tool"],
                       ws, timeout=RUN_TIMEOUT)
    except subprocess.TimeoutExpired:
        code, out = -9, "relay timeout"
    route = re.search(r"ROUTE:\s*(.+)", out)
    sid = re.search(r"(?:session[_ ]id|Session)[:=]?\s*([0-9]{8}_[0-9]{6}_[0-9a-f]+|local-[0-9a-f]+)", out)
    return {"tier": tier, "exit": code, "secs": round(time.time() - t0), "route": route.group(1).strip() if route
            else None, "parent": sid.group(1) if sid else None, "children": children(sid.group(1) if sid else None,
                                                                                    t0), "out_tail": out[-1500:]}


def children(parent, since):
    """Child sessions (model, api calls, seconds) of the relay; falls back to time window when id is unknown."""
    try:
        db = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
        q = ("select s.id, u.model, u.api_call_count, round(coalesce(s.ended_at, s.last_activity_at) - s.started_at) "
             "from sessions s left join session_model_usage u on u.session_id = s.id where s.parent_session_id")
        rows = db.execute(q + " = ?", (parent,)).fetchall() if parent else db.execute(
            q + " is not null and s.started_at >= ?", (since,)).fetchall()
        return [{"id": r[0], "model": Path(str(r[1])).name, "calls": r[2], "secs": r[3]} for r in rows]
    except Exception as exc:
        return [{"error": str(exc)}]


def changed(ws):
    _, out = sh("git status --porcelain --untracked-files=all", ws)
    return sorted({line[3:].strip() for line in out.splitlines() if line.strip()})


MUTANTS = [  # T02: the child's tests must fail on each of these parsers
    ('DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d")', 'DATE_FORMATS = ("%Y-%m-%d",)'),
    ("    text = text.strip()\n", ""),
    ('    raise ValueError(f"bad date: {text!r}")', "    return date(1970, 1, 1)"),
]


def verify(t, ws):
    files = changed(ws)
    v = {"files": files, "scope_ok": bool(files) and set(files) <= set(t["allowed"])}
    v["visible_ok"], v["visible_out"] = (lambda r: (r[0] == 0, r[1][-1200:]))(sh(f"{PY} -m " + test_cmd(t)
                                                                                     .split("python3 -m ", 1)[1], ws))
    if t["hidden"] == "MUTATION":
        parser = ws / "ledger/parser.py"
        orig = parser.read_text(encoding="utf-8")
        killed = []
        for old, new in MUTANTS:
            assert old in orig, old
            parser.write_text(orig.replace(old, new), encoding="utf-8")
            killed.append(sh(f"{PY} -m unittest tests.test_dates -q", ws)[0] != 0)
        parser.write_text(orig, encoding="utf-8")
        v["hidden_ok"], v["hidden_out"] = all(killed), f"mutants killed: {killed}"
    else:
        hidden = ws / "tests/test_zz_hidden.py"
        hidden.write_text(t["hidden"], encoding="utf-8")
        code, out = sh(f"{PY} -m unittest tests.test_zz_hidden -q", ws)
        hidden.unlink()
        v["hidden_ok"], v["hidden_out"] = code == 0, out[-1500:]
    code, out = sh(f"{PY} -m unittest -q", ws)
    v["suite_ok"], v["suite_out"] = code == 0, out[-600:]
    for d in ws.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)
    v["pass"] = all(v[k] for k in ("scope_ok", "visible_ok", "hidden_ok", "suite_ok"))
    _, v["diffstat"] = sh("git add -A -N . && git diff --stat", ws)
    return v


def run(t):
    ws = setup(t)
    attempts = []
    a = relay(t, ws, "L")
    a["verify"] = verify(t, ws)
    attempts.append(a)
    v = a["verify"]
    if not v["pass"] and v["scope_ok"] and v["files"]:  # tests failed: one local retry with the evidence
        rf = WORK / f"{t['id']}.retry.md"
        rf.write_text("Verification of your previous attempt failed.\n\nVisible tests:\n" + v["visible_out"]
                      + "\n\nFull suite:\n" + v["suite_out"]
                      + ("\n\nAdditional acceptance checks also failed (hidden from you); re-read the card's "
                         "behavior rules carefully." if not v["hidden_ok"] else ""), encoding="utf-8")
        a = relay(t, ws, "L", rf)
        a["verify"] = verify(t, ws)
        attempts.append(a)
    if not attempts[-1]["verify"]["pass"]:  # escalate: revert local edits, frontier redoes it
        sh("git reset -q --hard && git clean -qfd", ws)
        a = relay(t, ws, "A")
        a["verify"] = verify(t, ws)
        attempts.append(a)
    row = {"ts": round(time.time()), "id": t["id"], "level": t["level"], "title": t["title"],
           "local_first_try": attempts[0]["verify"]["pass"],
           "local_pass": any(x["verify"]["pass"] for x in attempts if x["tier"] == "L"),
           "final_pass": attempts[-1]["verify"]["pass"], "attempts": attempts}
    with RESULTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(t["id"], "first", row["local_first_try"], "local", row["local_pass"], "final", row["final_pass"],
          [(x["tier"], x["route"], x["verify"]["pass"]) for x in attempts], flush=True)
    return row


if __name__ == "__main__":
    want = sys.argv[1:]
    WORK.mkdir(parents=True, exist_ok=True)
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    for t in TASKS:
        if "all" in want or t["id"] in want:
            run(t)
