"""Prepare and grade isolated workspaces for direct stage-2 Jev delegations."""
import json
import os
import sqlite3
import sys
from pathlib import Path

import run_pilot as pilot
from stage2_tasks import TASKS


def prepare():
    if pilot.WORK.exists() or pilot.RESULTS.exists():
        raise SystemExit("Set PILOT_WORK and PILOT_RESULTS to fresh paths")
    pilot.WORK.mkdir(parents=True)
    pilot.RESULTS.parent.mkdir(parents=True, exist_ok=True)
    code, out = pilot.sh([pilot.PY, "-B", "-m", "unittest", "-q"], pilot.SEED)
    if code:
        raise SystemExit(out)
    print("Seed tests green:", out.strip(), flush=True)
    for key, task in TASKS.items():
        hidden = task["hidden"]
        assert isinstance(hidden, str)
        compile(hidden, key + " private tests", "exec")
        ws = pilot.setup(task)
        if pilot.changed(ws) or pilot.sh("git rev-parse --verify HEAD", ws)[0]:
            raise SystemExit(f"{key}: fixture initialization failed")
        code, out = pilot.sh([pilot.PY, "-B", "-m", "unittest", "tests.test_stage2"], ws)
        if code != 1 or task["red"] not in out:
            raise SystemExit(f"{key} unexpected red state:\n{out}")
        print(f"{key} expected red: {task['red']}", flush=True)


def grade(key, tier, child, route, *outside_writes):
    parent = os.environ["HERMES_SESSION_ID"]
    expected = os.environ.get("PILOT_MODEL", "Muse-Glimmer-1.5")
    with sqlite3.connect(f"file:{pilot.STATE_DB}?mode=ro", uri=True) as db:
        usage = db.execute("""select u.model, u.api_call_count, round(coalesce(s.ended_at, s.last_activity_at) - s.started_at, 1)
                              from sessions s join session_model_usage u on u.session_id = s.id
                              where s.parent_session_id = ? and s.id = ? and u.task = '' and u.api_call_count > 0""",
                           (parent, child)).fetchall()
    if len(usage) != 1 or (tier == "L" and (Path(usage[0][0]).name != expected or not route.startswith("로컬(L 등급)"))):
        raise SystemExit(f"{key}: unverified {tier} route: {usage}, {route}")
    model, calls, secs = usage[0]
    ws = pilot.WORK / key
    result = {"id": key, "tier": tier, "route": route, "parent": parent,
              "child": {"id": child, "model": Path(model).name, "calls": calls, "secs": secs},
              "verify": pilot.verify(TASKS[key], ws)}
    if outside_writes:
        result["verify"].update(outside_writes=list(outside_writes), scope_ok=False, **{"pass": False})
    with pilot.RESULTS.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["prepare"]:
        prepare()
    elif len(args) >= 5 and args[0] == "grade" and args[1] in TASKS and args[2] in {"L", "F"}:
        grade(*args[1:])
    else:
        raise SystemExit("stage2.py prepare | grade {H01|H02|H03} {L|F} CHILD_SESSION_ID ROUTE_LABEL [OUTSIDE_WRITE ...]")
