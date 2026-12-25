"""Live check of main-turn provider switching (uses your real accounts and Jev key; three short turns).

Run with Hermes' own python:  <hermes python> -I source/decision-router-cross-provider-check.py [provider/model]
It builds a standalone AIAgent on provider/model (default anthropic/claude-opus-5-6) with plugins loaded in-process
and prints the provider/model/api_mode the agent ends up on after each turn. A change means decision-router switched it.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.expanduser("~/.hermes/hermes-agent"))
import hermes_bootstrap  # noqa: E402,F401
from hermes_cli.plugins import discover_plugins  # noqa: E402
from hermes_cli.runtime_provider import resolve_runtime_provider  # noqa: E402
from run_agent import AIAgent  # noqa: E402

discover_plugins()  # a bare AIAgent does not load them
router = next(m for m in list(sys.modules.values()) if str(getattr(m, "__file__", "")).endswith("/decision-router/__init__.py"))
router._project_route = lambda *a: None  # this session is not in the session DB, which would skip routing
provider, _, model = (sys.argv[1] if len(sys.argv) > 1 else "anthropic/claude-opus-5-6").partition("/")
rt = resolve_runtime_provider(requested=provider, target_model=model)
agent = AIAgent(model=model, provider=rt.get("provider"), api_key=rt.get("api_key"), base_url=rt.get("base_url"),
                api_mode=rt.get("api_mode"), quiet_mode=True, platform="cli",
                session_id=f"jevcheck-{int(time.time())}", max_iterations=2, enabled_toolsets=["delegation"])
for q in ["1+1은? 숫자만 답해", "분산 시스템에서 exactly-once 처리를 위한 아키텍처 트레이드오프를 3줄로 설계 비교해줘",
          "이건 Sonnet 5.6 low로 해줘: 바다를 한 문장으로 묘사해줘"]:
    t = time.time()
    out = agent.chat(q) or ""  # the reply starts with decision-router's header line: ⚙️ <model> · effort ...
    print(json.dumps({"start": f"{provider}/{model}", "now": f"{agent.provider}/{agent.model}", "api_mode": agent.api_mode,
                      "secs": round(time.time() - t, 1), "reply": out[:200]}, ensure_ascii=False))
