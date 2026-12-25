"""Run: HERMES_HOME=$(mktemp -d) <hermes python> -I -c "import sys,runpy; sys.path.insert(0, HERMES_AGENT); import hermes_bootstrap; runpy.run_path(THIS)"
Live-runtime check of decision-router against the installed Hermes (temp HERMES_HOME, no real Jev/LLM calls)."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent / "decision-router"
home = Path(os.environ["HERMES_HOME"])  # temp home created by the runner
shutil.copytree(SRC, home / "plugins" / "decision-router", ignore=shutil.ignore_patterns("tests", "__pycache__"))
(home / "config.yaml").write_text(
    "plugins:\n  enabled: [decision-router]\n  entries:\n    decision-router:\n      settings:\n        enabled: true\n"
    "delegation:\n  backend: decision\nagent:\n  reasoning_effort: medium\n")
(home / "decision-router").mkdir()
aa = [{"slug": s, "evaluations": {"artificial_analysis_intelligence_index": v},
       "artificial_analysis_intelligence_index_cost": {"cost_per_task": {"total_cost": a}},
       "pricing": {"price_1m_input_tokens": a, "price_1m_output_tokens": b}}
      for s, v, a, b in [("claude-haiku-5-5-medium", 30, 1, 5), ("claude-opus-5-5-medium", 55, 5, 25),
                         ("gpt-6-sol-medium", 50, 2, 10)]]
(home / "decision-router" / "aa-cache.json").write_text(json.dumps(aa))
(home / "decision-router" / "candidates.json").write_text(json.dumps({"candidates": [
    {"provider": "anthropic", "model": "claude-haiku-5-5"}, {"provider": "openai-codex", "model": "gpt-6-sol"}]}))
os.environ.pop("TYPESAFE_API_KEY", None)

from hermes_cli import plugins as P  # noqa: E402
from hermes_cli.middleware import apply_llm_request_middleware  # noqa: E402

mgr = P.get_plugin_manager()
mgr.discover_and_load(force=True)
info = [p for p in mgr.list_plugins() if p.get("name") == "decision-router"]
print("loaded:", info[0].get("enabled") if info else None, "| error:", info[0].get("error") if info else "missing")
print("middleware llm_request:", P.has_middleware("llm_request"))
for h in ("pre_llm_call", "post_api_request", "transform_llm_output"):
    print("hook", h, ":", bool(mgr._hooks.get(h)))
print("command /router:", "router" in mgr._plugin_commands)

from agent.delegation_registry import get_active_provider  # noqa: E402
from agent.subagents.routes import schema_extension  # noqa: E402
cfg = {"backend": "decision", "model": ""}
prov = get_active_provider(cfg)
print("delegation backend:", prov.name, "| schema params:", list(schema_extension(cfg)[0]))

mod = sys.modules[[m for m in sys.modules if m.endswith("decision-router") or m.endswith("decision_router")][0]] \
    if any(m.endswith(("decision-router", "decision_router")) for m in sys.modules) else None
if mod is None:
    mod = next(m for n, m in sys.modules.items() if getattr(m, "on_llm_request", None) and hasattr(m, "_make_backend"))
print("route without key ->", prov.route_task({"goal": "x", "index": 0}, cfg))


def turn(tid, ask=None):
    if ask:
        mod.api.ask = ask
    P.invoke_hook("pre_llm_call", session_id="s1", turn_id=tid, user_message="hello there", platform="cli",
                  model="claude-opus-5-5", parent_session_id="")
    req = {"model": "claude-opus-5-5", "max_tokens": 128000, "thinking": {"type": "adaptive"}, "messages": []}
    res = apply_llm_request_middleware(req, task_id="t", turn_id=tid, api_request_id="r", session_id="s1",
                                       platform="cli", model="claude-opus-5-5", provider="anthropic",
                                       base_url="", api_mode="anthropic_messages", api_call_count=1)
    out = P.invoke_hook("transform_llm_output", response_text="reply", session_id="s1", model="m", platform="cli",
                        turn_id=tid)
    return res, out


res, out = turn("turn-a")
print("no key: changed=", res.changed, "model=", res.payload["model"], "| header:", out)


def fake(state, questions, **kw):
    if "model" in questions:  # subagent task
        keys = list(questions["model"]["criteria"])
        answers = {"model": {"type": "choice", "probabilities": {keys[0]: 0.9, keys[1]: 0.1}},
                   "effort": {"type": "score", "score": 0, "probabilities": {}}}
    else:
        answers = {"category": {"type": "choice", "probabilities": {"other": 1.0}},
                   **{k: {"type": "score", "score": 0, "probabilities": {}} for k in ("difficulty", "importance")},
                   **{k: {"type": "noul", "noul": 0.0} for k in ("continuation", "fast")}}
    return mod.api.DecisionResult(answers=answers, usage={"input_tokens": 50}, ms=210)


res, out = turn("turn-b", fake)
print("fake Jev: changed=", res.changed, "model=", res.payload["model"], "max_tokens=", res.payload["max_tokens"],
      "thinking" in res.payload, "| trace:", res.trace, "| header:", out)
print("route with Jev ->", prov.route_task({"goal": "x", "index": 0}, cfg))
print("doctor:\n" + mod.router_command("doctor"))
print("usage rows:", len((home / "decision-router" / "usage.jsonl").read_text().splitlines()))
shutil.rmtree(home)
