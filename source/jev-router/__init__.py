"""jev-router: TypeSafe Jev picks the model for every main-session turn and every subagent task, from the models
the user allowed, using Artificial Analysis benchmarks and live subscription quota.

  main turn   pre_llm_call asks Jev once per turn (HTTP) over every allowed provider and moves the live agent to the
              chosen provider like /model; llm_request middleware applies model/effort (and asks Jev itself, within
              the session provider, when the agent cannot be found); post_api_request logs what ran;
              transform_llm_output adds a one-line header. Fails open: any error leaves the turn unchanged.
  subagents   delegation backend "jev" (delegation.backend: jev): delegate_task asks Jev per task and runs the
              child on the chosen provider/model/effort. Jev failure -> the default delegation route.
  /jev        status, setup, doctor, on/off, quiet, context on/off, report.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import jev as jevmod
from . import policy as pol
from . import report as rep
from . import router

logger = logging.getLogger("jev-router")
AA_URL = "https://artificialanalysis.ai/api/v2/language/models/free?page={}"
AA_TTL, USAGE_TTL = 24 * 3600, 300  # AA free tier: 1000 req/day, asks callers to cache
TURN_TIMEOUT, TASK_TIMEOUT = 1.5, 3.0
_ctx = None
_lock = threading.Lock()
_turn: dict = {}      # turn_id -> per-turn routing data
_session: dict = {}   # session_id -> {"recent": [...], "current": provider/model}
_refreshing: set = set()
_MAX_TURNS = 400


def _home() -> Path:
    from hermes_constants import get_hermes_home  # profile-safe
    return get_hermes_home() / "jev-router"


def _config_path() -> Path:
    return _home() / "candidates.json"


# ── settings (plugins.entries.jev-router.settings.*) ───────────────────────────

def _cfg(key: str, default=None):
    try:
        v = _ctx.get_config(key, default)
        return default if v is None else v
    except Exception:
        return default


def _set(key: str, value) -> None:
    try:
        _ctx.set_config(key, value)
    except Exception as exc:
        logger.warning("jev-router: could not save setting %s: %s", key, exc)


def _env(name: str):
    # .env first: a key saved after the process started must beat a stale/empty value inherited in os.environ
    from hermes_cli.config import get_env_value_prefer_dotenv
    return get_env_value_prefer_dotenv(name)


def _jev_key() -> tuple:
    """(route, key). Never logged or returned to the model."""
    route = str(_cfg("route", "typesafe"))
    return route, (_env(jevmod.KEY_ENV.get(route, "TYPESAFE_API_KEY")) or "").strip()


# ── cached facts: AA benchmarks (24h) and subscription quota (5 min) ──────────

def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except ValueError:
        return None


def _cached(name: str, ttl: int, fetch, block: bool = True):
    """JSON cache under $HERMES_HOME/jev-router; a failed refresh falls back to the stale copy.
    block=False (routing hot path) never waits: it returns the stale copy and refreshes in a background thread."""
    path = _home() / name
    if path.is_file() and time.time() - path.stat().st_mtime < ttl:
        return _read_json(path)
    if not block:
        with _lock:
            start = name not in _refreshing
            _refreshing.add(name)
        if start:
            def run():
                try:
                    _write_json(path, fetch())
                except Exception as exc:
                    logger.debug("jev-router: background refresh of %s failed: %s", name, exc)
                finally:
                    _refreshing.discard(name)
            threading.Thread(target=run, daemon=True).start()
        return _read_json(path)
    try:
        data = fetch()
    except Exception:
        return _read_json(path)
    _write_json(path, data)
    return data


AA_KEY_HELP = ("AA_API_KEY가 없어 벤치마크를 Jev에 보낼 수 없습니다. artificialanalysis.ai에 가입해 무료 API 키를 "
               "발급받고 {env}에 AA_API_KEY=<키> 한 줄을 추가하세요. 키는 채팅에 붙여넣지 마세요.")


def _aa_key():
    return _env("AA_API_KEY")


def _aa_status(aa: dict) -> dict:
    """Never returns the key itself."""
    from hermes_constants import get_hermes_home
    env = str(get_hermes_home() / ".env")
    key_set = bool(_aa_key())
    help_text = "" if key_set and aa else AA_KEY_HELP.format(env=env) if not key_set else \
        "AA_API_KEY는 있지만 벤치마크 조회에 실패했습니다(키 오류 또는 네트워크). 키를 확인하세요."
    return {"aa_key_set": key_set, "aa_data": bool(aa), "env_path": env, "help": help_text}


def _fetch_aa() -> list:
    api_key = _aa_key()
    if not api_key:
        raise RuntimeError("AA_API_KEY not set")
    rows, page = [], 1
    while True:
        req = urllib.request.Request(AA_URL.format(page), headers={"x-api-key": api_key})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.load(r)
        rows += body["data"]
        if not body.get("pagination", {}).get("has_more"):
            return rows
        page += 1


def _aa(block: bool = True) -> dict:
    return {r["slug"]: r for r in _cached("aa-cache.json", AA_TTL, _fetch_aa, block) or []}


def _extra() -> dict:
    """Per-evaluation scores the user had collected from the AA site ({slug: {eval: score}}); absent = {}."""
    data = _read_json(_home() / "aa-extra.json")
    return (data or {}).get("scores", {})


def _usage_one(provider: str):
    exe = shutil.which("hermes")
    if not exe:
        return None
    p = subprocess.run([exe, "usage", "--provider", provider, "--json"], capture_output=True, text=True,
                       timeout=60, encoding="utf-8", errors="replace")
    return json.loads(p.stdout) if p.returncode == 0 else None


def _usage(providers, block: bool = True) -> dict:
    """{provider: `hermes usage --json`}, each cached 5 minutes in its own file. One shared file let calls with
    different provider sets (main turn: one; subagents: several) overwrite each other, hiding GPT quota."""
    return {p: _cached(f"quota-{p}.json", USAGE_TTL, lambda p=p: _usage_one(p), block) for p in sorted(set(providers))}


def _effort() -> str:
    """Configured default reasoning effort: picks the AA score variant (effort-specific benchmark rows)."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly()
        value = (cfg.get("agent") or {}).get("reasoning_effort") or cfg.get("reasoning_effort") or "medium"
        return value if isinstance(value, str) else "medium"
    except Exception:
        return "medium"


def _available() -> dict:
    # shortcut: private Hermes helper (no public "authenticated models" API yet); revisit on Hermes updates
    from hermes_cli.model_switch_providers import list_authenticated_providers
    return {p["slug"]: list(p.get("models") or []) for p in list_authenticated_providers(non_blocking_catalogs=True)}


def _log(row: dict) -> None:
    try:
        path = _home() / "usage.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:
        logger.debug("jev-router: usage log write failed: %s", exc)


# ── main turn: hooks + llm_request middleware ─────────────────────────────────

def _user_text(msg) -> str:
    if isinstance(msg, str):
        return msg
    if isinstance(msg, list):
        return " ".join(p.get("text", "") for p in msg if isinstance(p, dict) and p.get("type") == "text")
    return str(msg or "")


def on_pre_llm_call(**kw):
    """Remember the user's text for this turn; Jev is asked by the middleware once the provider is known."""
    if not _cfg("enabled", False):
        return None
    if kw.get("parent_session_id") or os.environ.get("HERMES_KANBAN_TASK") or \
            str(kw.get("platform") or "") in ("cron", "subagent"):
        return None  # subagents are routed by the delegation backend; cron/kanban keep their model
    session_id, turn_id = str(kw.get("session_id") or ""), str(kw.get("turn_id") or "")
    text = _user_text(kw.get("user_message")).strip()
    if not text or text.startswith("/") or not session_id or not turn_id:
        return None
    with _lock:
        s = _session.setdefault(session_id, {"recent": [], "current": None})
        _turn[turn_id] = {"state": pol.build_state(text, s["recent"], bool(_cfg("send_context", True))),
                          "manual": _manual_main(text)}
        s["recent"] = (s["recent"] + [text])[-2:]
        for k in list(_turn)[: max(0, len(_turn) - _MAX_TURNS)]:
            _turn.pop(k, None)
    # The provider can only change before the request is built, so with a live agent decide (and switch) now.
    agent = _find_agent(session_id)
    if agent is not None:
        _guarded_decide(_turn[turn_id], session_id, agent=agent)
    return None


def _manual_main(text: str):
    """Model named by a '#name' tag in the user message (allowed cloud model), 'local:<name>' for a local_models
    name (refused on the main turn), or None. Only known names count, so ordinary #hashtags are ignored."""
    cloud = router.tag_index([router.key(c) for c in router.load(_config_path())])
    local = _local_models()
    for scope, name in router.find_tags(text):
        if scope == "main":
            if name in cloud:
                return cloud[name]
            if name in local:
                return f"local:{name}"
    return None


def _find_agent(session_id: str):
    """The session's live agent. Hooks get no agent handle, so look for the turn loop's frame (the hook may run on a
    timeout worker thread, hence every thread). shortcut: private function name; if Hermes renames it we get None and
    fall back to same-provider routing in the middleware. Upgrade when Hermes passes the agent to plugins."""
    for frame in sys._current_frames().values():
        while frame is not None:
            if frame.f_code.co_name == "_collect_pre_llm_call_context":
                a = frame.f_locals.get("agent")
                if getattr(a, "session_id", None) == session_id and hasattr(a, "switch_model"):
                    return a
            frame = frame.f_back
    logger.debug("jev-router: live agent not found; routing stays inside the session provider")
    return None


def _switch_provider(agent, provider: str, model: str) -> None:
    """Move the live agent to another provider like `/model` does (client, credentials, api_mode rebuilt; a failed
    switch is rolled back by Hermes and raises). shortcut: private Hermes helpers; revisit on Hermes updates."""
    from hermes_cli.model_switch import switch_model
    r = switch_model(raw_input=model, current_provider=agent.provider, current_model=agent.model,
                     current_base_url=agent.base_url or "", current_api_key=agent.api_key or "",
                     explicit_provider=provider)
    if not r.success:
        raise RuntimeError(r.error_message or "switch refused")
    agent.switch_model(new_model=r.new_model, new_provider=r.target_provider, api_key=r.api_key,
                       base_url=r.base_url, api_mode=r.api_mode, capabilities=r.runtime_capabilities)


def on_llm_request(**kw):
    """Apply model/effort (decided in pre_llm_call, else here within the session's provider). Returns None (request untouched) on any doubt."""
    data = _turn.get(str(kw.get("turn_id") or ""))
    if not data:
        return None
    if "decision" not in data:
        if "error" in data or "skip" in data:
            return None
        provider = str(kw.get("provider") or "")
        model = str((kw.get("request") or {}).get("model") or kw.get("model") or "")
        _guarded_decide(data, str(kw.get("session_id") or ""), provider=provider, model=model)
        if "decision" not in data:
            return None
    return _apply(kw, data)  # later calls of the same turn (tool loop, retries) reuse the decision


def _guarded_decide(data: dict, session_id: str, agent=None, provider: str = "", model: str = "") -> None:
    try:
        _decide_turn(data, session_id, agent, provider, model)
    except Exception as exc:  # never break the turn
        data.pop("decision", None)
        data["error"] = f"plugin: {type(exc).__name__}"
        logger.warning("jev-router turn routing failed: %s", exc, exc_info=True)


def _decide_turn(data: dict, session_id: str, agent, provider: str, model: str) -> None:
    """Ask Jev and store data["decision"]. With a live agent the ladder spans every allowed provider and the agent is
    moved to the chosen one; without it only the session provider's models are offered."""
    if agent is not None:
        provider, model = str(agent.provider or ""), str(agent.model or "")
    live = f"{provider}/{model}"
    data.update(provider=provider, session_model=model)
    if not model:
        data["skip"] = "세션 모델 알 수 없음"
        return
    s = _session.setdefault(session_id, {"recent": [], "current": None})
    if s.get("agent_key") != live:  # first turn, or the user changed the model by hand: this is the new baseline
        s.update(base=live, current=None, agent_key=live)
    data["session_model"] = s["base"].split("/", 1)[1]
    data["from_key"] = s["current"] or live  # the model that ran last turn: what this turn switches from
    effort_cfg = _effort()
    aa = _aa(block=False)
    cands = {router.key(c): c for c in router.load(_config_path())}
    for k in (live, s["base"]):  # the live and the session's own model are always allowed
        cands.setdefault(k, dict(zip(("provider", "model"), k.split("/", 1))))
    if agent is None:  # no agent to move: only the request's model can change
        cands = {k: c for k, c in cands.items() if c["provider"] == provider}
    if len(cands) < 2:
        data["skip"] = f"{provider} 허용 모델 1개 이하"
        return
    ladder, missing = router.ladder(list(cands.values()), aa, effort_cfg)
    if missing:
        data["skip"] = "AA 점수 없음: " + ", ".join(m.split("/", 1)[-1] for m in missing)
        return
    usage = _usage({c["provider"] for c in ladder}, block=False)
    kept = router.drop_low_quota({router.key(c): c for c in ladder}, usage)
    ladder = [c for c in ladder if router.key(c) in kept]
    keys = [router.key(c) for c in ladder]  # weakest -> strongest
    options = router.options(ladder, aa, usage, effort_cfg, _extra())
    cur = s.get("current")
    current = keys.index(cur) if cur in keys else keys.index(live) if live in keys else None
    manual = data.get("manual")
    if manual and manual.startswith("local:"):
        data["error"] = "메인 대화는 로컬 모델 태그(#%s)를 지원하지 않습니다. 허용 목록의 클라우드 모델 이름을 쓰세요" % manual[6:]
        return
    if manual and manual not in keys:
        data["error"] = f"#{manual.split('/', 1)[-1]} 모델을 이 세션에서 쓸 수 없습니다"
        return
    route, key = _jev_key()
    r = None
    if manual:  # the user's tag decides: Jev is not asked
        eff = effort_cfg if effort_cfg in pol.EFFORTS else "medium"
        d = pol.Decision(ladder=keys, tier=keys.index(manual), effort=eff, asked=keys.index(manual),
                         probs=[1.0 if k == manual else 0.0 for k in keys], cont=0.0, stakes=0.0,
                         tags=[f"수동 #{manual.split('/', 1)[-1]}"], current=current if current is not None else 0)
    else:
        try:
            r = jevmod.ask(data["state"], pol.turn_questions(options), key=key, route=route,
                           timeout=float(_cfg("timeout_s", TURN_TIMEOUT)))
        except jevmod.JevError as exc:
            data["error"] = exc.reason()
            return
        prices = {k: router.price(k.split("/", 1)[1], aa, effort_cfg) for k in keys}
        d = pol.decide(r.answers, keys, current, ms=r.ms, prices=prices, prefix=s.get("prefix", 0))
    target_provider, target = d.key.split("/", 1)
    if agent is not None and target_provider != provider:
        try:
            _switch_provider(agent, target_provider, target)
        except Exception as exc:  # rolled back by Hermes: the turn runs on the live model
            data["error"] = f"provider 전환 실패({target_provider}): {str(exc)[:80]}"
            return
        provider = str(agent.provider or "")
        data["provider"] = provider
    data.update(decision=d, jev_ms=r.ms if r else 0, jev_tokens=r.usage.get("input_tokens") if r else None,
                p_run=router.price(target, aa, effort_cfg),
                p_base=router.price(data["session_model"], aa, effort_cfg))
    s["current"], s["last"] = d.key, data
    s["agent_key"] = f"{agent.provider}/{agent.model}" if agent is not None else live


def _apply(kw: dict, data: dict):
    if str(kw.get("provider") or "") != data.get("provider"):
        return None  # credential rotation/fallback switched provider mid-turn: leave it alone
    d: pol.Decision = data["decision"]
    target = d.key.split("/", 1)[1]
    request = dict(kw.get("request") or {})
    request["model"] = target
    sent = None
    if kw.get("api_mode") == "codex_responses" or data["provider"] == "openai-codex":
        request["reasoning"] = {**(request.get("reasoning") or {}), "effort": d.effort}
        sent = d.effort
    elif data["provider"] == "anthropic":
        sent = _apply_anthropic_effort(request, target, d.effort)
    data["applied"], data["applied_effort"] = target, sent
    return {"request": request, "source": "jev-router", "reason": f"{target}/{d.effort}"}


def _apply_anthropic_effort(request: dict, model: str, effort: str):
    """Follows Hermes' Anthropic adapter contract (okjpg): adaptive thinking -> output_config.effort; budget thinking ->
    budget_tokens; pre-thinking haiku (< 5.5) gets none. max_tokens is clamped to the target model's ceiling."""
    try:
        # shortcut: private adapter helpers (same rules Hermes applies natively); fallbacks are safe for Claude 4.5+
        from agent.anthropic_adapter import _get_anthropic_max_output, _is_pre_thinking_haiku
        cap, no_thinking = _get_anthropic_max_output(model), _is_pre_thinking_haiku(model)
    except Exception:
        cap, no_thinking = 64_000, "haiku" in model
    if isinstance(request.get("max_tokens"), int) and request["max_tokens"] > cap:
        request["max_tokens"] = cap
    if no_thinking:
        request.pop("thinking", None)
        request.pop("output_config", None)
        return None
    thinking = request.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "adaptive":
        request["output_config"] = {**(request.get("output_config") or {}), "effort": effort}
        return effort
    if isinstance(thinking, dict) and "budget_tokens" in thinking:
        budget = {"low": 4000, "medium": 8000, "high": 16000, "xhigh": 32000}[effort]
        request["thinking"] = {"type": "enabled", "budget_tokens": budget}
        request["max_tokens"] = min(max(int(request.get("max_tokens") or 0), budget + 4096), cap)
        return effort
    return None


def on_post_api_request(**kw):
    """What actually ran: source of /jev report."""
    turn_id = str(kw.get("turn_id") or "")
    data = _turn.get(turn_id)
    if not data or "provider" not in data:
        return None
    usage = kw.get("usage") or {}
    s = _session.get(str(kw.get("session_id") or ""))
    if s and usage.get("prompt_tokens"):
        s["prefix"] = int(usage["prompt_tokens"])  # what the session cache now holds: the cost of a switch
    call = int(kw.get("api_call_count") or 1)
    d = data.get("decision")
    data["ran"] = kw.get("response_model") or kw.get("model")
    _log({"ts": round(time.time()), "kind": "turn", "session": str(kw.get("session_id") or ""), "turn": turn_id,
          "call": call, "provider": kw.get("provider"), "session_model": data.get("session_model"),
          "model": data["ran"], "applied": data.get("applied"), "effort": data.get("applied_effort"),
          "tags": d.tags if d else [], "jev": d.replay_record() if d and call == 1 else None,
          "prompt_tokens": usage.get("prompt_tokens"), "cache_read": usage.get("cache_read_tokens"),
          "cache_write": usage.get("cache_write_tokens"), "from": data.get("from_key") if call == 1 else None,
          "completion_tokens": usage.get("output_tokens", usage.get("completion_tokens")),
          "p_run": data.get("p_run"), "p_base": data.get("p_base"), "jev_ms": data.get("jev_ms"),
          "jev_tokens": data.get("jev_tokens"), "error": data.get("error"), "skip": data.get("skip")})
    return None


def on_transform_llm_output(**kw):
    if _cfg("quiet", False):
        return None
    data = _turn.get(str(kw.get("turn_id") or ""))
    if not data or data.get("lined"):
        return None
    text = kw.get("response_text") or ""
    if "decision" in data:
        prefix = data["decision"].line(effort=data.get("applied_effort"))
        ran, applied = str(data.get("ran") or ""), str(data.get("applied") or "")
        if ran and applied and not ran.startswith(applied):
            prefix += f" · 실제 {ran}"
    elif data.get("error"):
        prefix = f"⚠️ 라우팅 안 됨 · {data['error']}"
    elif data.get("skip"):
        prefix = f"⚙️ 라우팅 안 됨 · {data['skip']}"
    else:
        return None
    data["lined"] = True
    return f"{prefix}\n\n{text}"


# ── subagents: delegation backend "jev" ───────────────────────────────────────

CHILD_PROTOCOL = (f"If you cannot finish without a decision only the user can make, do not guess: stop and make "
                  f"your whole final answer one line '{router.NEEDS_INPUT} <one concise question>'.")


def _make_backend():
    from agent.delegation_provider import DelegationProvider, DelegationRouteError

    class JevBackend(DelegationProvider):
        @property
        def name(self) -> str:
            return "jev"

        @property
        def display_name(self) -> str:
            return "Jev"

        @property
        def summary(self) -> str:
            return "Jev picks each subagent's model and effort from your allowed models (AA benchmarks + quota)."

        def task_parameters(self, config):
            return {"jev_model": {"type": "string", "description": (
                "Only when the user named a model for this task: its allowed id 'provider/model'. "
                "Omit it to let Jev choose.")},
                "jev_tier": {"type": "string", "enum": ["L", "A", "F"], "description": (
                    "Set only when YOU designed this work or will verify it. L: clear spec, verifiable by a test "
                    "command, small (about 3 files / 300 lines) -> local model. F: design, ambiguous spec, security/"
                    "auth/crypto, DB migration, destructive ops, concurrency, hard-to-reproduce bugs, 5+ files, "
                    "user-facing Korean docs -> frontier. A or omitted: Jev decides (the local model is one option).")}}

        def description(self, config):
            return ("Jev routes every task: it picks the model and reasoning effort from the user's allowed models "
                    "(no model argument needed). Children cannot ask the user, so add this line to each task's "
                    f"context: \"{CHILD_PROTOCOL}\" When a result starts with {router.NEEDS_INPUT}, ask the user "
                    "with clarify and run the task again with the answer added to its context. When a result's "
                    f"route label starts with '{LOCAL_LABEL}', run its test command yourself; on failure, timeout, "
                    f"{router.NEEDS_INPUT} or no change, re-run that task once with jev_tier F and the local "
                    "attempt's notes in context.")

        def route_task(self, task, config):
            default = {k: v for k, v in dict(config).items() if k != "service_tier"}
            cands = {router.key(c): c for c in router.load(_config_path())}
            if task.get("jev_model"):
                pick = cands.get(task["jev_model"])
                if not pick:  # trust boundary: only models the user allowed
                    raise DelegationRouteError(f"jev_model '{task['jev_model']}' is not an allowed model. "
                                               f"Allowed: {', '.join(sorted(cands))}")
                return {"provider": pick["provider"], "model": pick["model"], "label": "jev: 사용자 지정"}
            if not cands:
                return {**default, "label": "jev: 허용 목록 없음 → 기본 경로"}
            manual = _route_manual(task, cands)
            return manual if manual else _route_task(task, cands, default)

    return JevBackend()


# ── local model (subagents only): model_aliases entry, one slot, lease until subagent_stop ──────────────────

LOCAL_LABEL = "로컬"
LEASE_TTL, LEASE_START_GRACE = 7200 + 600, 120  # 2h task budget + margin; a lease never claimed by a child expires


def _local_route():
    """Route for the local model from Hermes model_aliases[<local_alias>], or None when not configured."""
    alias = str(_cfg("local_alias", "") or "")
    if not alias:
        return None
    try:
        from hermes_cli.config import load_config_readonly
        a = (load_config_readonly().get("model_aliases") or {}).get(alias)
    except Exception:
        return None
    if not isinstance(a, dict) or not a.get("model") or not a.get("base_url"):
        return None
    return {k: a[k] for k in ("provider", "model", "base_url", "api_key") if a.get(k)}


def _slots(base_url: str) -> list:
    # shortcut: llama-server /slots (on by default); other local servers need their own busy check
    root = base_url.rstrip("/").removesuffix("/v1")
    with urllib.request.urlopen(root + "/slots", timeout=1.5) as r:
        return json.load(r)


def _lease_path() -> Path:
    return _home() / "local-lease.json"


def _lease_active() -> bool:
    lease = _read_json(_lease_path())
    if not lease:
        return False
    return time.time() - lease.get("ts", 0) < (LEASE_TTL if lease.get("child") else LEASE_START_GRACE)


def _local_busy(route: dict) -> str:
    """'' when the local model can take a task now, else the reason (Korean)."""
    lock = str(_cfg("local_media_lock", "") or "")
    if lock and Path(lock).expanduser().exists():
        return "미디어 작업 중"
    if _lease_active():
        return "다른 위임 처리 중"
    try:
        slots = _slots(route["base_url"])
    except Exception:
        return "서버 응답 없음"
    return "다른 요청 처리 중" if slots and all(s.get("is_processing") for s in slots) else ""


def _go_local(task: dict, local: dict, row: dict, why: str) -> dict:
    _write_json(_lease_path(), {"goal": (task.get("goal") or "")[:300], "ts": time.time(), "child": None})
    _log({**row, "model": router.key(local), "local": why})
    return {**local, "label": f"{LOCAL_LABEL}({why})"}


# Several local models on the one port (settings.local_models {switch target: {model, note}}, first = default),
# swapped by settings.local_switch (llm-switch.sh <target>|status). Unset = the single alias model, as before.
SWITCH_TIMEOUT = 900  # stop + wired release + cold load of the largest model, with margin
_local_stop_ts = 0.0


def _local_models() -> dict:
    m = _cfg("local_models", {}) or {}
    return m if isinstance(m, dict) and m and _cfg("local_switch", "") else {}


def _switch(target: str, timeout: int = SWITCH_TIMEOUT) -> tuple:
    """(exit code, last output line) of `local_switch <target>`; status prints the loaded target."""
    try:
        p = subprocess.run([str(Path(str(_cfg("local_switch"))).expanduser()), target], capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, (p.stdout.strip().splitlines() or [""])[-1]
    except Exception as exc:
        return 1, str(exc)


def _local_options(local: dict) -> dict:
    """{provider/model: (route, switch target or '', loaded)} for each local model (the alias alone when unset)."""
    models = _local_models()
    if not models:
        return {router.key(local): (local, "", True)}
    loaded = _switch("status", 10)[1]
    return {f"{local['provider']}/{m['model']}": ({**local, "model": m["model"]}, t, t == loaded)
            for t, m in models.items() if isinstance(m, dict) and m.get("model")}


def _idle_s() -> float:
    return float(_cfg("local_idle_revert_s", 1800) or 1800)


def _revert_idle() -> None:
    """Back to the default local model once no local task ran for local_idle_revert_s."""
    if time.time() - _local_stop_ts >= _idle_s() - 1 and not _lease_active():
        default = next(iter(_local_models()), "")
        if default:
            _switch(default)  # no-op when already loaded; refuses while a request runs


def on_subagent_start(child_goal=None, child_session_id=None, **_):
    lease = _read_json(_lease_path())
    if lease and not lease.get("child") and lease.get("goal") == (child_goal or "")[:300]:
        _write_json(_lease_path(), {**lease, "child": child_session_id or "?", "ts": time.time()})


def on_subagent_stop(child_session_id=None, **_):
    global _local_stop_ts
    lease = _read_json(_lease_path())
    if lease and child_session_id and lease.get("child") == child_session_id:
        _lease_path().unlink(missing_ok=True)
        if _local_models():
            # shortcut: in-process timer, lost if this process exits first; then the last model stays loaded
            # until the next local task ends. Upgrade to a scheduled job if that happens often.
            _local_stop_ts = time.time()
            t = threading.Timer(_idle_s(), _revert_idle)
            t.daemon = True
            t.start()


def _route_manual(task: dict, cands: dict) -> dict:
    """Route for a '#sub:<name>' tag in the task's goal or context, or None when there is none. Jev is not asked.
    A local choice that cannot run now is refused (the parent sees the error), not silently moved elsewhere."""
    from agent.delegation_provider import DelegationRouteError
    text = f"{task.get('goal') or ''}\n{task.get('context') or ''}"
    models, cloud = _local_models(), router.tag_index(list(cands))
    for scope, name in router.find_tags(text):
        if scope != "sub":
            continue
        row = {"ts": round(time.time()), "kind": "task", "task": task.get("index"), "manual": name}
        if name in models:
            lr = _local_route()
            if not lr:
                raise DelegationRouteError(f"#sub:{name}: local_alias 설정이 없습니다")
            busy = _local_busy(lr)
            if busy:
                raise DelegationRouteError(f"#sub:{name}: {LOCAL_LABEL} 불가({busy}). 잠시 후 다시 보내거나 태그를 빼세요")
            target = {**lr, "model": models[name]["model"]}
            why = f"수동 #sub:{name}"
            if _switch("status", 10)[1] != name:
                t0 = time.time()
                rc, msg = _switch(name)
                if rc != 0:
                    raise DelegationRouteError(f"#sub:{name}: 로컬 교체 실패({msg[:80]}). 태그를 빼고 다시 보내세요")
                why += f" · 교체 {round(time.time() - t0)}초"
            return _go_local(task, target, row, why)
        if name in cloud:
            c = cands[cloud[name]]
            _log({**row, "model": cloud[name]})
            return {"provider": c["provider"], "model": c["model"], "label": f"jev: 수동 선택 #sub:{name}"}
        raise DelegationRouteError(f"#sub:{name}: 허용 목록(또는 local_models)에 없는 이름입니다")
    return None


def _route_task(task: dict, cands: dict, default: dict) -> dict:
    effort_cfg = _effort()
    aa = _aa(block=False)
    usage = _usage({c["provider"] for c in cands.values()}, block=False)
    row = {"ts": round(time.time()), "kind": "task", "task": task.get("index")}
    tier, local, offer, note = str(task.get("jev_tier") or "").upper(), _local_route(), {}, ""
    if local and tier == "F":
        note = f" · F 등급({LOCAL_LABEL} 제외)"
    if local and tier != "F":
        busy = _local_busy(local)
        why = router.local_first(tier, router.all_low(usage, {c["provider"] for c in cands.values()}))
        if not busy:
            offer = _local_options(local)
            if why and offer:  # L / low quota: the model already loaded, never a swap
                route = next((v[0] for v in offer.values() if v[2]), next(iter(offer.values()))[0])
                return _go_local(task, route, row, why)
        note = f" · {LOCAL_LABEL} 불가({busy})" if busy else ""
    kept = router.drop_low_quota(cands, usage)  # low-quota provider is not offered while another one has room
    skipped = {c["provider"] for c in cands.values()} - {c["provider"] for c in kept.values()}
    extra = _extra()
    options = router.options(list(kept.values()), aa, usage, effort_cfg, extra)
    models = _local_models()
    for k, (lr, target, loaded) in offer.items():
        slug = router.aa_slug(lr["model"], "max")
        facts = (models.get(target) or {}).get("note", "") if target else ""
        where = "" if not target else " | 지금 적재됨" if loaded else " | 교체 필요(약 30초 대기)"
        options[k] = f"{router.bench_text(aa.get(slug), extra.get(slug))} | {router.LOCAL_NOTE}" \
                     + (f" | {facts}" if facts else "") + where
    route, key = _jev_key()
    try:
        state = pol.task_state(task.get("goal") or "", task.get("context") or "", bool(_cfg("send_context", True)))
        r = jevmod.ask(state, pol.task_questions(options), key=key, route=route,
                       timeout=float(_cfg("task_timeout_s", TASK_TIMEOUT)))
        p = pol.pick_task(r.answers, list(options))
    except jevmod.JevError as exc:
        _log({**row, "error": exc.reason()})
        return {**default, "label": f"jev 실패({exc.reason()}) → 기본 경로{note}"}
    if p["choice"] in offer:
        lr, target, loaded = offer[p["choice"]]
        why = f"jev {round(p['confidence'] * 100)}%"
        if not loaded:
            t0 = time.time()
            rc, msg = _switch(target)
            if rc != 0:
                _log({**row, "error": f"local switch {target}: {msg}"[:300]})
                return {**default, "label": f"{why} · {LOCAL_LABEL} 교체 실패({msg[:80]}) → 기본 경로{note}"}
            why += f" · 교체 {round(time.time() - t0)}초"
        return _go_local(task, lr, row, why)
    c = cands[p["choice"]]
    runner = f" · 차순위 {p['runner_up'].split('/', 1)[-1]}" if p["runner_up"] else ""
    _log({**row, "model": p["choice"], "effort": p["effort"], "confidence": round(p["confidence"], 3),
          "runner_up": p["runner_up"], "jev_ms": r.ms, "jev_tokens": r.usage.get("input_tokens")})
    return {"provider": c["provider"], "model": c["model"], "reasoning_effort": p["effort"],
            "label": f"jev {round(p['confidence'] * 100)}%{runner}"
                     + (f" · 잔량 {router.LOW_QUOTA}% 미만 제외: {', '.join(sorted(skipped))}" if skipped else "")
                     + note}


# ── tool: allowed-model list (first-setup picker, status) ─────────────────────

def _ok(**data) -> str:
    return json.dumps(data, ensure_ascii=False)


def _models(args: dict, **_) -> str:
    action = args.get("action")
    if action == "available":
        return _ok(available=_available())
    if action == "show":
        return _ok(path=str(_config_path()), candidates=router.load(_config_path()))
    if action == "save":
        cands = [{"provider": c.get("provider"), "model": c.get("model")} for c in args.get("candidates") or []]
        errors = router.validate(cands, _available())
        if errors:
            return _ok(error="not saved", details=errors)
        router.save(_config_path(), cands)
        return _ok(saved=len(cands), path=str(_config_path()))
    if action == "status":
        return _ok(**_aa_status(_aa()))
    if action == "options":  # what Jev sees for subagent picks (for reports and checks)
        cands = router.load(_config_path())
        if not cands:
            return _ok(error="no candidate models saved; run setup (action=widget) first")
        effort = _effort()
        aa, usage = _aa(), _usage(c["provider"] for c in cands)
        return _ok(options=router.options(cands, aa, usage, effort, _extra()), effort=effort,
                   notes=[] if aa else [_aa_status(aa)["help"]])
    if action == "widget":
        avail, saved, effort = _available(), router.load(_config_path()), _effort()
        if saved:  # picker is first-setup only; afterwards the AA refresh job updates the list
            return _ok(error="allowed models already saved; the picker is shown only at first setup",
                       candidates=saved)
        aa, usage, extra = _aa(), _usage(avail), _extra()
        facts = {"effort": effort, "aa_help": _aa_status(aa)["help"],
                 "bench": {router.key({"provider": p, "model": m}):
                           router.bench_text(aa.get(router.aa_slug(m, effort)), extra.get(router.aa_slug(m, effort)))
                           for p, ms in avail.items() for m in ms},
                 "quota": {p: router.quota_text(usage.get(p)) for p in avail}}
        out = _home() / "setup.html"
        tpl = (Path(__file__).parent / "widget.html").read_text(encoding="utf-8")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(router.render_widget(tpl, avail, saved, args.get("message", ""), facts), encoding="utf-8")
        return _ok(path=str(out), show=f'::preview{{file="{out.as_posix()}"}}')
    return _ok(error="action must be status, options, widget, available, show or save")


MODELS_SCHEMA = {
    "name": "jev_router_models",
    "description": ("jev-router allowed models. action=status reports whether AA_API_KEY is set and AA data loads "
                    "(never the key) with a Korean help text. action=options shows the facts Jev sees per allowed "
                    "model (AA scores, price, quota). action=widget (first setup only: refused once a list is saved) "
                    "writes a checkbox picker (desktop) and returns a ::preview line to put alone on its own line; its "
                    "Save button sends 'jev-router save {json}'. action=available lists models authenticated in THIS "
                    "Hermes; action=show prints the allowed list; action=save stores the list (validated against "
                    "available): the user's first-setup picks, later the AA refresh job's recommendations."),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["status", "options", "widget", "available", "show", "save"]},
        "message": {"type": "string", "description": "widget only: status text shown at the top (e.g. save result)."},
        "candidates": {"type": "array", "items": {"type": "object", "properties": {
            "provider": {"type": "string"}, "model": {"type": "string"}}, "required": ["provider", "model"]}}},
        "required": ["action"]},
}


# ── /jev ──────────────────────────────────────────────────────────────────────

def _test_jev(key: str, route: str) -> str:
    try:
        opts = {"a/x": "weaker", "a/y": "stronger"}
        r = jevmod.ask({"prompt": "hi", "recent_turns": ["(test)"]}, pol.turn_questions(opts), key=key, route=route,
                       timeout=8)
        return f"✓ Jev 응답 {r.ms}ms ({r.usage.get('model')})"
    except jevmod.JevError as exc:
        return f"✗ Jev 호출 실패: {exc.reason()}"


def _delegation_backend() -> str:
    try:
        from hermes_cli.config import load_config_readonly
        return str((load_config_readonly().get("delegation") or {}).get("backend") or "default")
    except Exception:
        return "?"


def _doctor() -> str:
    route, key = _jev_key()
    env = jevmod.KEY_ENV.get(route, "TYPESAFE_API_KEY")
    cands = router.load(_config_path())
    aa = _aa_status(_aa())
    return "\n".join([
        f"Jev 경로: {route} · 키 {env}: {'있음' if key else '없음 → ~/.hermes/.env 에 추가'}",
        _test_jev(key, route) if key else "✗ Jev 호출 건너뜀(키 없음)",
        f"허용 모델 {len(cands)}개: " + (", ".join(router.key(c) for c in cands) or "없음 → 첫 설정 필요"),
        f"AA 벤치마크: {'있음' if aa['aa_data'] else '없음 · ' + aa['help']}",
        f"메인 대화 라우팅: {'켜짐' if _cfg('enabled', False) else '꺼짐'} · 하위 에이전트 backend: "
        f"{_delegation_backend()}{'' if _delegation_backend() == 'jev' else ' (jev 아님)'}",
        f"Jev에 보내는 문맥: {'직전 사용자 메시지 2개 포함' if _cfg('send_context', True) else '현재 메시지만'} · "
        f"헤더 줄: {'숨김' if _cfg('quiet', False) else '표시'}",
    ])


def _setup(session_key: str) -> str:
    route, key = _jev_key()
    env = jevmod.KEY_ENV.get(route, "TYPESAFE_API_KEY")
    if not key:
        return (f"Jev API 키가 없습니다. TypeSafe(console.typesafe.ai/keys)에서 키를 발급받아 ~/.hermes/.env 에 "
                f"{env}=<키> 한 줄을 추가한 뒤 /jev setup 을 다시 실행하세요. 키는 채팅에 붙여넣지 마세요.")
    test = _test_jev(key, route)
    if test.startswith("✗"):
        return test + " — 키 또는 네트워크를 확인하세요."
    if not router.load(_config_path()):
        return test + "\n허용 모델이 없습니다. 먼저 \"Jev 라우터 첫 설정 해줘\"라고 요청해 모델을 고르세요."
    _set("enabled", True)
    try:
        _ctx.delegation_backends.set_global_backend("jev", session_key=session_key or "", apply_now=bool(session_key))
        deleg = "하위 에이전트 backend를 jev로 설정했습니다" + (" (이 세션은 다음 턴부터)." if session_key else " (새 세션부터).")
    except Exception as exc:
        deleg = f"하위 에이전트 backend 설정 실패: {exc}. `hermes config set delegation.backend jev` 로 설정하세요."
    return "\n".join([test, "메인 대화 라우팅을 켰습니다.", deleg,
                      "Jev에는 사용자 메시지와 직전 사용자 메시지 2개, 위임 작업의 goal/context 일부가 전송됩니다. "
                      "현재 메시지만 보내려면 /jev context off."])


def jev_command(raw_args: str = "", session_id: str = "", session_key: str = "") -> str:
    parts = (raw_args or "").strip().split(None, 1)
    sub = parts[0].lower() if parts else ""
    arg = parts[1].strip().lower() if len(parts) > 1 else ""
    if sub == "setup":
        return _setup(session_key)
    if sub == "doctor":
        return _doctor()
    if sub in ("on", "off"):
        _set("enabled", sub == "on")
        return f"메인 대화 라우팅 {'켜짐' if sub == 'on' else '꺼짐'}. (하위 에이전트는 delegation.backend 설정을 따릅니다.)"
    if sub == "quiet":
        q = not _cfg("quiet", False)
        _set("quiet", q)
        return "헤더 줄을 숨깁니다." if q else "헤더 줄을 다시 표시합니다."
    if sub == "context":
        on = arg not in ("off", "0", "no")
        _set("send_context", on)
        return "직전 사용자 메시지 2개도 Jev에 보냅니다." if on else "현재 메시지만 Jev에 보냅니다."
    if sub == "report":
        window = {"": "24h", "day": "24h", "week": "7d", "month": "30d"}.get(arg, arg)
        if window not in rep.WINDOWS:
            return "사용법: /jev report [24h|7d|30d|all]"
        return rep.report(_home().parent, window)
    if sub not in ("", "status"):
        return "사용법: /jev [status|setup|doctor|on|off|quiet|context on|off|report 24h|7d|30d|all]"
    t = (_session.get(session_id) or {}).get("last")
    last = ""
    if t:
        d = t["decision"]
        last = (f"\n이 세션 최근 결정: {d.line(t.get('applied_effort'))} · Jev 1순위 {d.ladder[d.asked]} · "
                f"이어감 {d.cont:.2f} · 위험 {d.stakes:.2f}")
    return (f"jev-router 메인 대화 {'켜짐' if _cfg('enabled', False) else '꺼짐'} · 하위 에이전트 backend "
            f"{_delegation_backend()}{last}\n\n{rep.report(_home().parent, '24h')}")


# ── registration ──────────────────────────────────────────────────────────────

def register(ctx):
    global _ctx
    _ctx = ctx
    root = Path(__file__).parent
    ctx.register_tool(name="jev_router_models", toolset="jev_router", schema=MODELS_SCHEMA, handler=_models)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_middleware("llm_request", on_llm_request)
    ctx.register_hook("post_api_request", on_post_api_request)
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
    ctx.register_hook("subagent_start", on_subagent_start)
    ctx.register_hook("subagent_stop", on_subagent_stop)
    ctx.register_delegation_provider(_make_backend())
    ctx.register_command("jev", jev_command, description="Jev 모델 라우터 (메인 대화 + 하위 에이전트)",
                         args_hint="[status|setup|doctor|on|off|quiet|context|report]")
    ctx.register_skill("jev-model-router", root / "skills" / "jev-model-router" / "SKILL.md",
                       description="Use when setting up Jev routing or delegating subagents. Jev routes.")
