"""decision-router: picks the model and effort for every main-session turn and every subagent task, from the models the
user allowed.

  main turn   pre_llm_call asks the Decision API (Jev) once per turn what kind of work it is and how hard and important;
              selection.py picks model and effort from the A/B test, AA scores, cost and quota, and the live agent is
              moved to the chosen provider like /model. llm_request middleware applies model/effort (and decides itself,
              within the session provider, when the agent cannot be found); post_api_request logs what ran;
              transform_llm_output adds a one-line header. Fails open: any error leaves the turn unchanged.
  subagents   delegation backend "decision" (delegation.backend: decision): a model named by the user is used as is,
              else each task is judged and picked by the same rules, with the local model as a free candidate.
  /router        status, setup, model (re-pick allowed models and the local model), doctor, on/off, quiet, context, report.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from . import decision as api
from . import policy as pol
from . import report as rep
from . import router
from . import selection as sel

logger = logging.getLogger("decision-router")
AA_URL = "https://artificialanalysis.ai/api/v2/language/models/free?page={}"
AB_URL = "https://raw.githubusercontent.com/gary3207/00.Model_AB_Test/main/docs/{}.md"
STALE_DAYS = 7  # scores older than this are flagged in the header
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
    return get_hermes_home() / "decision-router"


def _config_path() -> Path:
    return _home() / "candidates.json"


def _projects() -> list:
    from hermes_cli.projects_db import connect_closing, list_projects
    with connect_closing() as conn:
        return [p.to_dict() for p in sorted(list_projects(conn), key=lambda p: p.name.casefold())]


EXCLUDED = "exclude"  # _project_route result: skip Jev; any other non-None result is a pinned provider/model


def _session_record(session_id: str = ""):
    """The calling session's persisted record (project_id, cwd), or None when it cannot be identified."""
    session_id = session_id or _parent_session_id()
    if not session_id:
        return None
    from persistence_assembly import open_persistence_reader
    from persistence.core.identity import SessionId
    with open_persistence_reader(_home().parent, record_init_error=False) as reader:
        return reader.sessions.get(SessionId(session_id))


def _widget_path(name: str, session_id: str = "") -> Path:
    """Where a picker HTML goes. Desktop renders ::preview inline only for files inside the session's workspace
    (cwd), so write to a self-gitignored <cwd>/.decision-router/; fall back to the profile dir (card only)."""
    try:
        cwd = getattr(_session_record(session_id), "cwd", "") or ""
    except Exception:
        logger.warning("decision-router: session cwd lookup failed; widget falls back to profile dir", exc_info=True)
        cwd = ""
    if cwd and Path(cwd).is_dir():
        d = Path(cwd) / ".decision-router"
        try:
            d.mkdir(exist_ok=True)
            ignore = d / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
            return d / name
        except OSError:
            logger.warning("decision-router: cannot write widget into %s; using profile dir", d, exc_info=True)
    else:
        logger.warning("decision-router: no session cwd (session_id=%r, cwd=%r); %s shows as a card only", session_id, cwd, name)
    return _home() / name


def _project_route(session_id: str = ""):
    """None = Jev routes; EXCLUDED = skip Jev; else the project's pinned 'provider/model', maybe with '@effort'."""
    excluded = _read_json(_home() / "excluded-projects.json") or []
    pins = _read_json(_home() / "pinned-projects.json") or {}
    if not excluded and not pins:
        return None
    try:
        from hermes_cli.projects_db import connect_closing, get_project, project_for_path
        session = _session_record(session_id)
        if not session:
            logger.warning("decision-router: session not found for project rules; routing skipped")
            return EXCLUDED
        if session.project_id == "":
            return None
        with connect_closing() as conn:
            project = get_project(conn, session.project_id) if session.project_id else None
            if not project or project.archived:
                project = project_for_path(conn, session.cwd or "")
        if not project:
            return None
        return EXCLUDED if project.id in excluded else pins.get(project.id)
    except Exception:
        logger.warning("decision-router: project rule lookup failed; routing skipped", exc_info=True)
        return EXCLUDED


# ── settings (plugins.entries.decision-router.settings.*) ───────────────────────────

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
        logger.warning("decision-router: could not save setting %s: %s", key, exc)


def _env(name: str):
    # .env first: a key saved after the process started must beat a stale/empty value inherited in os.environ
    from hermes_cli.config import get_env_value_prefer_dotenv
    return get_env_value_prefer_dotenv(name)


def _decision_key() -> tuple:
    """(route, key). Never logged or returned to the model."""
    route = str(_cfg("route", "typesafe"))
    return route, (_env(_key_env(route)) or "").strip()


def _key_env(route: str) -> str:
    return str(_cfg("api_key_env", "") or api.KEY_ENV.get(route, "TYPESAFE_API_KEY"))


def _ask(state: dict, questions: dict, timeout: float):
    """One Decision API call. Settings api_url, api_model and api_key_env point it at another API of the same shape."""
    route, key = _decision_key()
    return api.ask(state, questions, key=key, route=route, timeout=timeout,
                   url=str(_cfg("api_url", "") or ""), model=str(_cfg("api_model", "") or ""))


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
    """JSON cache under $HERMES_HOME/decision-router; a failed refresh falls back to the stale copy.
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
                    logger.warning("decision-router: refresh of %s failed, older data stays in use: %s", name, exc)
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


def _fetch_ab() -> list:
    def page(name):
        with urllib.request.urlopen(AB_URL.format(name), timeout=10) as r:
            return r.read().decode("utf-8")
    return sel.parse_ab(page("overall"), page("questions"), page("failures"))


def _ab(block: bool = True) -> list:
    return _cached("ab-scores.json", AA_TTL, _fetch_ab, block) or []


def _stale_tags() -> list:
    """Refreshes fall back to the last good copy; say so once it is old."""
    ages = {label: (time.time() - p.stat().st_mtime) / 86400 for label, name in (("A/B", "ab-scores.json"), ("AA", "aa-cache.json"))
            if (p := _home() / name).is_file()}
    return [f"{label} 점수 {days:.0f}일 전" for label, days in ages.items() if days > STALE_DAYS]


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


def _cooling(provider: str) -> bool:
    """True while Hermes keeps every login of the provider out of use (usage limit reached, signed out)."""
    try:
        from agent.credential_pool import load_pool
        pool = load_pool(provider)
        return pool.has_credentials() and not pool.has_available()
    except Exception as exc:
        logger.warning("decision-router: login state of %s unknown, the quota reading stays in use: %s", provider, exc)
        return False


def _usage(providers, block: bool = True) -> dict:
    """{provider: `hermes usage --json`}, each cached 5 minutes in its own file. One shared file let calls with
    different provider sets (main turn: one; subagents: several) overwrite each other, hiding GPT quota."""
    out = {p: _cached(f"quota-{p}.json", USAGE_TTL, lambda p=p: _usage_one(p), block) for p in sorted(set(providers))}
    # `hermes usage` fails during a cooldown, so the cache would say "unknown" or show an outdated reading
    return {p: {"windows": [{"label": "사용 한도", "used_percent": 100}]} if _cooling(p) else u for p, u in out.items()}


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
    # Blocking read: the cache-only path hides account-gated models (gpt-6.2-sol/astra) whenever the catalog is
    # stale. Only user actions (picker, save, /router model) call this, never routing, so a short live fetch is fine.
    return {p["slug"]: list(p.get("models") or []) for p in list_authenticated_providers()}


def _log(row: dict) -> bool:
    try:
        path = _home() / "usage.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except Exception as exc:
        logger.debug("decision-router: usage log write failed: %s", exc)
        return False


# ── main turn: hooks + llm_request middleware ─────────────────────────────────

def _user_text(msg) -> str:
    if isinstance(msg, str):
        return msg
    if isinstance(msg, list):
        return " ".join(p.get("text", "") for p in msg if isinstance(p, dict) and p.get("type") == "text")
    return str(msg or "")


def _has_images(content) -> bool:
    return isinstance(content, list) and any(
        isinstance(p, dict) and p.get("type") in {"image_url", "input_image", "image"} for p in content
    )


def on_pre_llm_call(**kw):
    """Remember the user's text for this turn; Jev is asked by the middleware once the provider is known."""
    if not _cfg("enabled", False):
        return None
    if kw.get("parent_session_id") or os.environ.get("HERMES_KANBAN_TASK") or \
            str(kw.get("platform") or "") in ("cron", "subagent"):
        return None  # subagents are routed by the delegation backend; cron/kanban keep their model
    session_id, turn_id = str(kw.get("session_id") or ""), str(kw.get("turn_id") or "")
    rule = _project_route(session_id)
    if rule == EXCLUDED:
        return None
    if not session_id or not turn_id:
        return None
    text = _user_text(kw.get("user_message")).strip()
    # shortcut: Hermes binds the image cost before this hook; retain the live model until images leave the context.
    has_images = any(_has_images(content) for content in (
        kw.get("user_message"), *(m.get("content") for m in kw.get("conversation_history") or () if isinstance(m, dict)),
    ))
    if not has_images and (not text or text.startswith("/")):
        return None
    with _lock:
        s = _session.setdefault(session_id, {"recent": [], "current": None})
        if has_images:
            s.pop("assigned", None)
            s.pop("fast", None)
            _turn[turn_id] = {"skip": "문맥에 이미지가 있어 현재 모델 유지"}
        else:
            _turn[turn_id] = {"state": pol.build_state(text, s["recent"], bool(_cfg("send_context", True))),
                              "manual": _manual_main(text), "pin": rule}
        if text:
            s["recent"] = (s["recent"] + [text])[-2:]
        for k in list(_turn)[: max(0, len(_turn) - _MAX_TURNS)]:
            _turn.pop(k, None)
    if has_images:
        _announce(session_id, _turn[turn_id])
        return None
    # The provider can only change before the request is built, so with a live agent decide (and switch) now.
    agent = _find_agent(session_id)
    if agent is not None:
        _guarded_decide(_turn[turn_id], session_id, agent=agent)
        return _named_note(_turn[turn_id])
    return None


def _named_note(data: dict):
    """Tell the model that the user's choice is already in effect: its system prompt still names the session's model, so
    it would deny the switch or delegate the request to "reach" the named model."""
    d = data.get("decision")
    if not d or not any(t in ("직접 지정", "effort 지정") or t.startswith("수동 #") for t in d.tags):
        return None
    return {"context": f"[decision-router] The user's model choice is already applied: you are {d.key.split('/', 1)[-1]} at "
                       f"effort {d.effort} for this turn, whatever the system prompt says. Do the work yourself instead of "
                       "delegating it to reach that model, and do not comment on the switch."}


def _manual_main(text: str):
    """(provider/model or "local", effort or "", tag name) of the first known '#name' or '#name@effort' tag, or None."""
    cloud = router.tag_index([router.key(c) for c in router.load(_config_path())])
    local = _local_alias().removeprefix("local-")
    for scope, name, effort in router.find_tags(text):
        if scope == "main" and (name in cloud or name == local):
            return ("local" if name == local else cloud[name]), effort, name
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
    logger.debug("decision-router: live agent not found; routing stays inside the session provider")
    return None


def _switch_provider(agent, provider: str, model: str) -> None:
    """Move the live agent to another provider like `/model` does (client, credentials, api_mode rebuilt; a failed
    switch is rolled back by Hermes and raises). provider "" = model is a model_aliases name (its own endpoint and
    key). shortcut: private Hermes helpers; revisit on Hermes updates."""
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
        logger.warning("decision-router turn routing failed: %s", exc, exc_info=True)
    _announce(session_id, data)


def _headline(data: dict, effort) -> str:
    """The turn's one-line summary, "" when there is nothing to say."""
    if "decision" in data:
        return data["decision"].line(effort=effort)
    if data.get("error"):
        return f"⚠️ 라우팅 안 됨 · {data['error']}"
    return f"⚙️ 라우팅 안 됨 · {data['skip']}" if data.get("skip") else ""


def _announce(session_id: str, data: dict) -> None:
    """Show the pick above the Desktop input while the turn runs (desktop/plugin.js). Display only: never fails the turn."""
    emit = getattr(_ctx, "emit_to_session", None)  # absent in older Hermes
    if emit is None or _cfg("quiet", False):
        return
    d = data.get("decision")
    text = _headline(data, d.effort if d else None)
    if d:  # what ran is only known at the end, in the reply header
        text = text.replace("⚙️ ", "⚙️ 선택된 모델: ", 1)
    if text:
        try:
            emit(session_id, "model", {"text": text})
        except Exception as exc:
            logger.debug("decision-router: model event not sent: %s", exc)


def _judged(j, answers: dict) -> dict:
    """Basis text and numbers record for a judgement, shared by main turns and subagent tasks."""
    basis = f"{sel.CATEGORIES.get(j.category, '기타')} · 난이도 {j.difficulty} · 중요도 {pol.IMPORTANCE[j.importance]}"
    return {"basis": basis,
            "record": {"category": j.category, "difficulty": j.difficulty, "importance": j.importance,
                       "score": [round(float(answers[k]["score"]), 3) for k in ("difficulty", "importance")]}}


def _decide_turn(data: dict, session_id: str, agent, provider: str, model: str) -> None:
    """Judge the turn and store data["decision"]. With a live agent every allowed provider is a candidate and the agent
    is moved to the chosen one; without it only the session provider's models are."""
    if agent is not None:
        provider, model = str(agent.provider or ""), str(agent.model or "")
    live = f"{provider}/{model}"
    data.update(provider=provider, session_model=model)
    if not model:
        data["skip"] = "세션 모델 알 수 없음"
        return
    s = _session.setdefault(session_id, {"recent": [], "current": None})
    assigned = s.pop("assigned", None)  # the model named for delegated work: kept only while the request continues
    fast_prev = s.pop("fast", False)  # a fast request: kept only while the request continues
    if s.get("agent_key") != live:  # first turn, or the user changed the model by hand: this is the new baseline
        s.update(base=live, current=None, effort=None, agent_key=live)
    data["session_model"] = s["base"].split("/", 1)[1]
    data["from_key"] = s["current"] or live  # the model that ran last turn: what this turn switches from
    default_effort = _effort() if _effort() in pol.EFFORTS else "medium"
    aa = _aa(block=False)

    def commit(key, effort, tags, r=None, **kw):
        _commit_turn(data, s, agent, live, pol.Decision(key, effort, tags, ms=r.ms if r else 0, **kw), r, aa)

    def fixed(key, effort, tag):
        """A model set by the project or the user: used as is, or the turn says why it could not be."""
        if key.startswith("local"):
            error = _move_to_local(data, agent, key.partition(":")[2])
            if error:
                data["error"] = f"{tag}: {error}"
                return
            key = f"{agent.provider}/{agent.model}"
        elif agent is None and key.split("/", 1)[0] != provider:
            data["error"] = f"{tag}: {key.split('/', 1)[1]}로 전환할 수 없습니다(세션 에이전트 없음)"
            return
        commit(key, effort or default_effort, [tag])

    if data.get("pin"):  # only this model runs: tags, quota and the Decision API do not apply
        key, _, effort = data["pin"].partition("@")
        return fixed(key, effort, "프로젝트 고정")
    if data.get("manual"):  # the user's tag decides: the Decision API is not asked
        key, effort, name = data["manual"]
        return fixed(key, effort, f"수동 #{name}")
    allowed = router.load(_config_path())
    providers = {c["provider"] for c in allowed}
    usage = _usage(providers, block=False)
    if agent is not None and _local_route() and router.all_low(providers, usage) and not _move_to_local(data, agent):
        return commit(f"{agent.provider}/{agent.model}", default_effort, ["잔량 부족 → 로컬"])
    cands = [c for c in allowed if agent is not None or c["provider"] == provider]
    ab = _ab(block=False)
    if not sel.facts(cands, aa, ab, "other", 1):
        data["skip"] = "허용 모델 없음" if not cands else "허용 모델의 AA 점수 없음"
        return

    named = router.find_named(data["state"]["prompt"], [router.key(c) for c in allowed], _local_alias())
    try:
        r = _ask(data["state"], pol.turn_questions(named), float(_cfg("timeout_s", TURN_TIMEOUT)))
    except api.DecisionError as exc:
        data["error"] = exc.reason()
        return
    j = pol.judge(r.answers, named)
    s["fast"] = j.fast or (j.cont >= pol.CONT_HOLD and fast_prev)
    table = sel.facts(cands, aa, ab, j.category, j.difficulty)
    level = sel.need(j.difficulty, j.importance)
    kept = router.drop_low_quota({router.key(c): c for c in cands}, usage)
    judged = _judged(j, r.answers)
    judged["record"].update(cont=round(j.cont, 3), fast=j.fast, intent=j.intent)
    judged["record"]["from"] = data["from_key"]
    tags = _stale_tags()
    if j.cont >= pol.CONT_HOLD and assigned:
        s["assigned"] = assigned

    def pick(key="", effort="", fast=j.fast):
        return sel.choose(table, level, lambda p: (p[0] == key if key else p[0] in kept) and effort in ("", p[1]), fast)

    target = named["models"].get(j.model)
    if j.intent == "delegate":
        best = pick(target, named["effort"]) if target and target != "local" else []
        s["assigned"] = {"model": target, "effort": named["effort"] or (best[0][1] if best else ""), "name": j.model}
        tags.append("위임 지정: " + " ".join(filter(None, [j.model, named["effort"]])))
    elif j.intent == "run" and j.model:
        if not target:
            data["error"] = f"{j.model}은(는) 허용 목록에 없어 현재 모델로 답합니다"
            return
        if target == "local" or not pick(target, named["effort"]):  # local, or a model of another provider/without scores
            return fixed(target, named["effort"], "직접 지정")
        return commit(*pick(target, named["effort"])[0], ["직접 지정", *tags], r, **judged)
    elif j.intent == "run" and pick(effort=named["effort"]):
        return commit(*pick(effort=named["effort"])[0], ["effort 지정", *tags], r, **judged)

    ranked = passing = pick()
    if j.fast:
        tags.append("빠른 처리")
    else:  # both subscriptions are flat-rate: among passing models spare the one that is running out faster
        balanced = sel.balance(ranked, providers, usage)
        if balanced and balanced[0] != ranked[0]:
            tags.append("구독 균형")
        ranked = balanced
    best, last = ranked[0], (s["current"] or live, s.get("effort") or default_effort)
    if last in table and last[0] in kept:
        same = [p for p in ranked if p[0] == last[0]]
        old, new = (router.price(k.split("/", 1)[1], aa, default_effort) for k in (last[0], best[0]))
        if j.cont >= pol.CONT_HOLD:
            if last in passing or table[best]["index"] <= table[last]["index"]:
                best = last
                tags.append("이어감")
        elif same and same[0][0] != best[0] and not j.fast and not pol.switch_pays(old, new, s.get("prefix", 0)):
            best = same[0]
            tags.append("전환비용 유지")
    commit(*best, tags, r, **judged)


def _move_to_local(data: dict, agent, alias: str = "") -> str:
    """Run this turn on a local model: a pinned alias, or the configured one behind the same guards as delegation.
    Returns why it cannot, "" when the live agent is on it."""
    local = _local_route(alias)
    if not local or agent is None:
        return "로컬 모델 설정이 없습니다" if not local else "로컬로 전환할 수 없습니다(세션 에이전트 없음)"
    on_local = (agent.model, (agent.base_url or "").rstrip("/")) == (local["model"], str(local["base_url"]).rstrip("/"))
    if not alias:
        reason = _local_unavailable(local, {"goal": data["state"]["prompt"]})
        if reason and not (on_local and reason == "다른 요청 처리 중"):  # already on local: that connection is ours
            return f"로컬 불가({reason})"
    try:
        if not on_local:
            _switch_provider(agent, "", alias or _local_alias())
    except Exception as exc:  # rolled back by Hermes
        logger.warning("decision-router: switch to local failed: %s", exc)
        return f"로컬 전환 실패({str(exc)[:80]})"
    data["provider"] = str(agent.provider or "")
    return ""


def _commit_turn(data: dict, s: dict, agent, live: str, d, r, aa: dict) -> None:
    """Move the live agent to the decided provider (if needed) and store the decision for the middleware."""
    target_provider, target = d.key.split("/", 1)
    if agent is not None and target_provider != data["provider"]:
        try:
            _switch_provider(agent, target_provider, target)
        except Exception as exc:  # rolled back by Hermes: the turn runs on the live model
            data["error"] = f"provider 전환 실패({target_provider}): {str(exc)[:80]}"
            return
        data["provider"] = str(agent.provider or "")
    data.update(decision=d, jev_ms=r.ms if r else 0, jev_tokens=r.usage.get("input_tokens") if r else None,
                p_run=router.price(target, aa, d.effort),
                p_base=router.price(data["session_model"], aa, d.effort))
    s["current"], s["effort"], s["last"] = d.key, d.effort, data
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
    return {"request": request, "source": "decision-router", "reason": f"{target}/{d.effort}"}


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
    """What actually ran: source of /router report."""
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
          "tags": d.tags if d else [], "jev": d.record if d and call == 1 else None,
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
    prefix = _headline(data, data.get("applied_effort"))
    if not prefix:
        return None
    if "decision" in data:
        ran, applied = str(data.get("ran") or ""), str(data.get("applied") or "")
        if ran and applied and not ran.startswith(applied):
            prefix += f" · 실제 {ran}"
    data["lined"] = True
    # Fenced: shown on screen, but Desktop read-aloud skips code blocks, so the header is never spoken.
    return f"```\n{prefix}\n```\n\n{text}"


# ── subagents: delegation backend "decision" ───────────────────────────────────────

CHILD_PROTOCOL = (f"If you cannot finish without a decision only the user can make, do not guess: stop and make "
                  f"your whole final answer one line '{router.NEEDS_INPUT} <one concise question>'.")


def _make_backend():
    from agent.delegation_provider import DelegationProvider, DelegationRouteError

    class DecisionBackend(DelegationProvider):
        @property
        def name(self) -> str:
            return "decision"

        @property
        def display_name(self) -> str:
            return "Decision Router"

        @property
        def summary(self) -> str:
            return "Picks each subagent's model and effort from your allowed cloud models and the local model (A/B test results, AA benchmarks, cost, quota)."

        def task_parameters(self, config):
            return {"decision_model": {"type": "string", "description": (
                "Only when the user named a cloud model for this task: its allowed id 'provider/model'. "
                "Omit it to let Decision Router choose.")},
                "decision_effort": {"type": "string", "enum": list(pol.EFFORTS), "description": (
                    "Only when the user named a reasoning effort for this task.")},
                "decision_retry_of": {"type": "string", "description": (
                    "Retry or resume the same goal using the latest Route-ID from its route label or task_attempts "
                    "after recording failure or a resume reason with task_verify. Omit decision_model and manual tags. "
                    "The local model gets three tries (one without a 'Test command:' line), then a cloud model takes over; "
                    "models that failed are left out for this task only.")}}

        def description(self, config):
            return ("Decision Router picks every task's model and reasoning effort from the user's allowed models and the "
                    "local model, by how hard and important the goal and context are (no model argument needed). For "
                    "implementation, put the editable files, interfaces, acceptance criteria and a 'Test command: <cmd>' "
                    "line in context. Children cannot ask the user, so add this line to each task's "
                    f"context: \"{CHILD_PROTOCOL}\" When a result starts with {router.NEEDS_INPUT}, ask the user "
                    "with clarify and run the task again with the answer added to its context. When a result's "
                    f"route label starts with '{LOCAL_LABEL}', verify it yourself before using it: run its test "
                    "command, check that only the allowed files changed (git status/diff), and review the diff for "
                    "scope, error handling and duplication, then call decision_router_models action=task_verify with the "
                    "label's Route-ID as attempt_id and passed (boolean), even on success. For other routes record only a "
                    "result that failed your check (passed=false). "
                    "Retry failures via decision_retry_of with the previous ID, same card and failure evidence. Preserve "
                    "user edits and remove only rejected changes when needed. If the result has no route label "
                    "(e.g. timeout or background launch), use decision_router_models action=task_attempts with the exact "
                    "goal to recover the ID. Record disposition=needs_input after the child asks, then resume "
                    "with the user's answer in context. If Hermes refused before spawning, record "
                    "disposition=not_started and resume after fixing the refusal. Neither counts as failure.")

        def route_task(self, task, config):
            default = {k: v for k, v in dict(config).items() if k != "service_tier"}
            rule = _project_route()
            retry_of, effort = task.get("decision_retry_of"), task.get("decision_effort") or ""
            if effort and effort not in pol.EFFORTS:
                raise DelegationRouteError(f"decision_effort '{effort}' must be one of {', '.join(pol.EFFORTS)}")
            if rule and retry_of:
                raise DelegationRouteError("프로젝트 고정 또는 제외 상태에서는 Jev 재시도를 사용할 수 없습니다")
            if rule == EXCLUDED:
                return default
            if rule and rule.startswith("local:"):  # same guards as '#sub:<local>': lease + budget, refuse if busy
                local = _local_route(rule[6:])
                if not local:
                    raise DelegationRouteError(f"프로젝트 고정 로컬 모델 {rule[6:]} 설정이 없습니다")
                row = {"ts": round(time.time()), "kind": "task", "task": task.get("index"), "pin": True}
                reason = _local_unavailable(local, task)
                if not reason:
                    result, reason = _go_local(task, local, row, "프로젝트 고정")
                    if result:
                        return {**result, "fallback_providers": []}
                raise DelegationRouteError(f"프로젝트 고정 {rule[6:]}: {LOCAL_LABEL} 불가({reason}). 다른 모델로 옮기지 않습니다")
            if rule:  # project pin beats decision_model, #sub: tags and the local model
                rule, _, pin_effort = rule.partition("@")
                provider, model = rule.split("/", 1)
                _log({"ts": round(time.time()), "kind": "task", "task": task.get("index"), "model": rule, "pin": True})
                return {"provider": provider, "model": model, "label": "router: 프로젝트 고정", "fallback_providers": [],
                        **({"reasoning_effort": pin_effort} if pin_effort else {})}
            cands = {router.key(c): c for c in router.load(_config_path())}
            local = _local_route()
            if local:
                cands.pop(router.key(local), None)  # the local route must pass its guards, not enter as a cloud pick
            fast = (_session.get(_parent_session_id()) or {}).get("fast")
            if retry_of:
                return _retry_task(task, cands, default, local, fast=fast)
            # What the user named in the message itself, in case the parent agent left it out of the task.
            assigned = (_session.get(_parent_session_id()) or {}).get("assigned") or {}
            named = task.get("decision_model") or ""
            result = None if named else _route_manual(task, cands, local)
            if not named and not result and assigned.get("name"):
                named = assigned["model"] or assigned["name"]
                if named == "local":
                    result = _go_named_local(task, local, "직접 지정")
            if named and not result:
                effort = effort or (assigned.get("effort") or "" if assigned.get("model") == named else "")
                pick = cands.get(named)
                if not pick:  # trust boundary: only models the user allowed
                    raise DelegationRouteError(f"'{named}' is not an allowed model. Allowed: {', '.join(sorted(cands))}")
                result = _record_task({"provider": pick["provider"], "model": pick["model"], "label": "router: 사용자 지정",
                                       **({"reasoning_effort": effort} if effort else {})},
                                      {"ts": round(time.time()), "kind": "task", "task": task.get("index"), "manual": True,
                                       "effort": effort or None})
            if not result:
                result = _route_task(task, cands, default, local,
                                     effort=effort or (assigned.get("effort") or ""), fast=fast)
            if local:
                # An inherited fallback must not send a task to the local model without checking its budget and lease.
                fallbacks = result.get("fallback_providers", config.get("fallback_providers"))
                root, names = _llama_root(local["base_url"]), (local["model"], _local_alias())
                result["fallback_providers"] = [
                    b for b in (fallbacks if isinstance(fallbacks, list) else [])
                    if isinstance(b, dict) and b.get("model") not in names
                    and _llama_root(b.get("base_url")) != root
                ]
            return result

    return DecisionBackend()


# ── local model (subagents only): model_aliases entry, one slot, lease until subagent_stop ──────────────────

LOCAL_LABEL = "로컬"
LEASE_TTL, LEASE_START_GRACE = 7200 + 600, 120  # 2h task budget + margin; a lease never claimed by a child expires
LOCAL_CONTEXT_RESERVE = 8192  # room for system prompt, tools and generation
_lease_lock = threading.Lock()


def _local_alias() -> str:
    return str(_cfg("local_alias", "") or "")


def _local_aliases() -> dict:
    """Selectable local models: Hermes model_aliases entries that point at a custom endpoint."""
    try:
        from hermes_cli.config import load_config_readonly
        return router.local_choices(load_config_readonly().get("model_aliases"))
    except Exception:
        return {}


def _local_route(alias: str = "") -> dict | None:
    """Route for a local model from Hermes model_aliases[<alias or local_alias>], or None when not configured."""
    a = _local_aliases().get(alias or _local_alias())
    if not a:
        return None
    return {**{k: a[k] for k in ("model", "base_url", "api_key") if a.get(k)},
            "provider": a.get("provider") or "custom"}


def _local_text(a: dict) -> str:
    slug = router.aa_slug(str(a["model"]), "max")  # same score row Jev sees for the local option
    bench = router.bench_text(_aa(block=False).get(slug), _extra().get(slug))
    return f"{Path(str(a['model'])).name} · {a['base_url']} | {bench}"


def _llama_root(base_url: str | None) -> str:
    return base_url.rstrip("/").removesuffix("/v1") if isinstance(base_url, str) else ""


def _slots(base_url: str) -> list:
    root = _llama_root(base_url)
    try:
        with urllib.request.urlopen(root + "/slots", timeout=1.5) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code != 404:
            raise
    # Splash has one local worker from Jev's perspective, backed by /status instead of /slots.
    try:
        with urllib.request.urlopen(root + "/status", timeout=3) as r:
            status = json.load(r)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code != 404:
            raise
        return _muse_slots(root)
    active = status["active_requests"]
    prep = [status["frontend"][k] for k in ("active", "waiting")]
    if (status["ready"] is not True or status["transport"]["status_stale"] is not False
            or not isinstance(active, list) or any(type(n) is not int or n < 0 for n in prep)):
        raise ValueError("Splash status unavailable")
    return [{"n_ctx": status["maximum_context_tokens"], "is_processing": bool(active or any(prep))}]


def _muse_slots(root: str) -> list:
    """muse-inference has no status API: an open client connection is a request (or one that ended under 5 s ago)."""
    with urllib.request.urlopen(root + "/v1/models", timeout=3) as r:
        limit = json.load(r)["data"][0]["context_length"]
    # shortcut: sees connections on this machine only, use a status API when the local model runs on another host.
    r = subprocess.run(["/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{urlsplit(root).port}", "-sTCP:ESTABLISHED"],
                       capture_output=True, text=True, timeout=5)
    if r.stderr:
        raise ValueError("lsof failed")
    return [{"n_ctx": limit, "is_processing": bool(r.stdout)}]


def _lease_path() -> Path:
    return _home() / "local-lease.json"


def _lease_active() -> bool:
    lease = _read_json(_lease_path())
    if not lease:
        return False
    return time.time() - lease.get("ts", 0) < (LEASE_TTL if lease.get("child") else LEASE_START_GRACE)


def _local_lock_reason() -> str:
    lock = str(_cfg("local_media_lock", "") or "")
    if lock and Path(lock).expanduser().exists():
        return "미디어 작업 중"
    return "다른 위임 처리 중" if _lease_active() else ""


def _local_unavailable(route: dict, task: Mapping) -> str:
    if reason := _local_lock_reason():
        return reason
    try:
        slots = _slots(route["base_url"])
        idle = [s for s in slots if not s.get("is_processing")]
        if slots and not idle:
            return "다른 요청 처리 중"
        limit = max((int(s.get("n_ctx") or 0) for s in idle), default=0)
    except Exception:
        return "서버 응답 없음"
    budget = limit - LOCAL_CONTEXT_RESERVE
    if budget < 1:
        return "사용 가능한 문맥 예산 없음"

    # shortcut: count only the task text; actual system/tool/history tokens are known after dispatch.
    text = f"{task.get('goal') or ''}\n{task.get('context') or ''}"
    req = urllib.request.Request(_llama_root(route["base_url"]) + "/tokenize",
                                 data=json.dumps({"content": text, "add_special": True}, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1.5) as r:
            tokens = json.load(r)["tokens"]
        if not isinstance(tokens, list):
            return "토큰 수 확인 실패"
        count = len(tokens)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code != 404:
            return "토큰 수 확인 실패"
        count = len(text.encode())  # muse-inference has no tokenizer API; a text never has more tokens than bytes
    except Exception:
        return "토큰 수 확인 실패"
    return f"문맥 한도 초과: {count} > {budget} 토큰" if count > budget else ""


def _go_local(task: Mapping, local: dict, row: dict, why: str) -> tuple[dict | None, str]:
    # Recheck after tokenization and Jev: another task can claim the slot while either request runs.
    with _lease_lock:
        if reason := _local_lock_reason():
            return None, reason
        _write_json(_lease_path(), {"goal": (task.get("goal") or "")[:300], "ts": time.time(), "child": None})
        try:
            result = _record_task({**local, "label": f"{LOCAL_LABEL}({why})"}, {**row, "local": why})
        except Exception:
            _lease_path().unlink(missing_ok=True)
            raise
    return result, ""


def on_subagent_start(child_goal=None, child_session_id=None, **_):
    with _lease_lock:
        lease = _read_json(_lease_path())
        if lease and not lease.get("child") and lease.get("goal") == (child_goal or "")[:300]:
            _write_json(_lease_path(), {**lease, "child": child_session_id or "?", "ts": time.time()})


def on_subagent_stop(child_session_id=None, child_status=None, duration_ms=None, tool_call_history=None, **_):
    with _lease_lock:
        lease = _read_json(_lease_path())
        if not (lease and child_session_id and lease.get("child") == child_session_id):
            return
        _lease_path().unlink(missing_ok=True)
    # What the local child touched, for the parent's scope check and later success-rate review.
    files = sorted({str(((t.get("tool_input") or {}).get("targets") or {}).get("path"))
                    for t in tool_call_history or [] if isinstance(t, dict)
                    and t.get("tool_name") in ("write_file", "patch")
                    and ((t.get("tool_input") or {}).get("targets") or {}).get("path")})
    _log({"ts": round(time.time()), "kind": "local_done", "child": child_session_id, "status": child_status,
          "secs": round(duration_ms / 1000) if isinstance(duration_ms, (int, float)) else None,
          "files": files, "goal": str(lease.get("goal") or "")[:120]})


def _route_manual(task: Mapping, cands: dict, local: dict | None) -> dict | None:
    """Honor the first '#sub:<name>' in the task, or refuse it rather than silently rerouting."""
    from agent.delegation_provider import DelegationRouteError
    text = f"{task.get('goal') or ''}\n{task.get('context') or ''}"
    local_tag, cloud = _local_alias().removeprefix("local-"), router.tag_index(cands)
    for scope, name, effort in router.find_tags(text):
        if scope != "sub":
            continue
        if name == local_tag:
            return _go_named_local(task, local, f"수동 #sub:{name}")
        if name in cloud:
            c = cands[cloud[name]]
            _log({"ts": round(time.time()), "kind": "task", "task": task.get("index"), "manual": name,
                  "model": cloud[name], "effort": effort or None})
            return {"provider": c["provider"], "model": c["model"], "label": f"router: 수동 선택 #sub:{name}",
                    **({"reasoning_effort": effort} if effort else {})}
        raise DelegationRouteError(f"#sub:{name}: 허용 목록 또는 로컬 별칭에 없는 이름입니다")
    return None


def _go_named_local(task: Mapping, local: dict | None, why: str) -> dict:
    """The user chose the local model: run there or refuse with the reason, never move the task elsewhere."""
    from agent.delegation_provider import DelegationRouteError
    if not local:
        raise DelegationRouteError(f"{why}: local_alias 설정을 확인하세요")
    reason = _local_unavailable(local, task)
    if not reason:
        row = {"ts": round(time.time()), "kind": "task", "task": task.get("index"), "manual": why.rpartition(":")[2]}
        result, reason = _go_local(task, local, row, why)
        if result:
            return result
    raise DelegationRouteError(f"{why}: {LOCAL_LABEL} 불가({reason}). 원인을 확인하거나 지정을 빼세요")


LOCAL_MAX_FAILURES = 3


@contextmanager
def _attempt_lock():
    # Serialize verdict and retry reservations across Desktop and Gateway processes.
    home = _home()
    home.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(home / "attempt-lock.sqlite3", timeout=12)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def _parent_session_id() -> str:
    try:
        from gateway.session_context import bound_session_env
        return bound_session_env("HERMES_SESSION_ID")
    except ImportError:
        return ""


def _attempt_rows(session: str, attempt_id: str) -> list:
    return [r for r in rep.load(_home() / "usage.jsonl", None) if r.get("session") == session
            and attempt_id in (r.get("attempt_id"), r.get("retry_of"))]


def _task_goal_key(goal: str) -> str:
    return sha256(goal.encode()).hexdigest()


def _task_attempts(session: str, goal) -> str:
    if not session or not isinstance(goal, str) or not goal.strip():
        return _ok(error="현재 세션과 위임에 사용한 원래 goal이 필요합니다")
    rows = [r for r in rep.load(_home() / "usage.jsonl", None) if r.get("session") == session]
    verdicts = {r["attempt_id"]: r.get("disposition", r.get("passed")) for r in rows
                if r.get("kind") == "task_verdict"}
    key = _task_goal_key(goal)
    attempts = [{k: r.get(k) for k in ("attempt_id", "retry_of", "ts", "task", "model", "local_failures")}
                for r in reversed(rows) if r.get("kind") == "task" and r.get("goal_key") == key][:20]
    for attempt in attempts:
        attempt["verdict"] = verdicts.get(attempt["attempt_id"])
    return _ok(attempts=attempts)


def _verify_task(session: str, attempt_id, passed, disposition=None) -> str:
    if (not session or not isinstance(attempt_id, str) or not attempt_id or
            not (type(passed) is bool and disposition is None or
                 passed is None and disposition in ("needs_input", "not_started"))):
        return _ok(error="현재 세션의 Route-ID와 passed 또는 disposition 중 하나가 필요합니다")
    result = {"disposition": disposition} if disposition else {"passed": passed}
    with _attempt_lock():
        rows = _attempt_rows(session, attempt_id)
        if not any(r.get("kind") == "task" and r.get("attempt_id") == attempt_id for r in rows):
            return _ok(error="현재 세션의 위임 기록에 없는 Route-ID입니다")
        verdict = next((r for r in rows if r.get("kind") == "task_verdict"), None)
        if verdict and any(verdict.get(k) != v for k, v in result.items()):
            return _ok(error="이 시도의 검증 결과는 이미 기록되어 있습니다")
        if not verdict and not _log({"ts": round(time.time()), "kind": "task_verdict", "session": session,
                                     "attempt_id": attempt_id, **result}):
            return _ok(error="검증 결과를 저장하지 못했습니다")
    return _ok(attempt_id=attempt_id, **result)


def _retry_task(task: Mapping, cands: dict, default: dict, local: dict | None, fast=False) -> dict:
    from agent.delegation_provider import DelegationRouteError
    session, retry_of = _parent_session_id(), task.get("decision_retry_of")
    text = f"{task.get('goal') or ''}\n{task.get('context') or ''}"
    if (not session or not isinstance(retry_of, str) or task.get("decision_model")
            or any(tag[0] == "sub" for tag in router.find_tags(text))):
        raise DelegationRouteError("재시도에는 현재 세션의 Route-ID만 사용하세요. decision_model과 #sub: 태그는 함께 쓸 수 없습니다")
    with _attempt_lock():
        rows = _attempt_rows(session, retry_of)
        previous = next((r for r in rows if r.get("kind") == "task" and r.get("attempt_id") == retry_of), None)
        verdict = next((r for r in rows if r.get("kind") == "task_verdict"), {})
        failed = verdict.get("passed") is False
        if not previous or not (failed or verdict.get("disposition") in ("needs_input", "not_started")):
            raise DelegationRouteError("현재 세션의 실패 검증 또는 재개 사유를 먼저 기록하세요 (task_verify)")
        if previous.get("goal_key") and previous["goal_key"] != _task_goal_key(task.get("goal") or ""):
            raise DelegationRouteError("같은 작업을 재시도하려면 goal을 유지하고 context에 추가 정보를 적으세요")
        if any(r.get("retry_of") == retry_of for r in rows):
            raise DelegationRouteError("이미 재시도한 Route-ID입니다. task_attempts에서 가장 최근 시도를 찾으세요")
        failures = previous["local_failures"] + bool(failed and previous.get("local"))
        again = bool(previous.get("local")) and failures < LOCAL_MAX_FAILURES and \
            (failures == 0 or router.has_test_command(text))
        excluded = set(previous["excluded_models"])
        if failed:
            excluded.add(previous["model"])
        return _route_task(task, {k: c for k, c in cands.items() if k not in excluded}, default, local,
                           effort=task.get("decision_effort") or "", fast=fast,
                           retry={"session": session, "retry_of": retry_of, "local_failures": failures,
                                  "excluded_models": sorted(excluded)}, again=again)


def _record_task(route: dict, row: dict) -> dict:
    model = router.key(route) if route.get("provider") and route.get("model") else route.get("model")
    saved = _log({**row, "model": model})
    attempt_id = row.get("attempt_id")
    if not attempt_id:
        return route
    if not saved:
        from agent.delegation_provider import DelegationRouteError
        raise DelegationRouteError("Jev 시도를 저장하지 못했습니다. 기록 없이 위임하지 않습니다")
    out = {**route, "label": f"{route['label']} · Route-ID {attempt_id}"}
    if row.get("local") or row.get("retry_of"):
        out["fallback_providers"] = []
    return out


def _route_task(task: Mapping, cands: dict, default: dict, local: dict | None, effort: str = "", fast=False,
                retry: dict | None = None, again: bool = False) -> dict:
    from agent.delegation_provider import DelegationRouteError
    row = {"ts": round(time.time()), "kind": "task", "task": task.get("index")}
    session = retry["session"] if retry else _parent_session_id()
    if session:
        row.update(retry or {"session": session, "local_failures": 0, "excluded_models": []},
                   attempt_id=uuid4().hex, goal_key=_task_goal_key(task.get("goal") or ""))

    note = ""

    def take_local(why: str):
        nonlocal note
        if not session:
            reason = "부모 세션 식별 불가"
        elif not local:
            reason = "로컬 모델 미설정"
        else:
            reason = _local_unavailable(local, task)
            if not reason:
                result, reason = _go_local(task, local, row, why)
                if result:
                    return result
        note = f" · 로컬 불가({reason})"
        return None

    local_key = router.key(local) if local else None
    excluded = row.get("excluded_models") or []
    candidate = bool(local and local_key not in excluded)
    if local and local_key in excluded and not again:
        note = f" · 로컬 {row.get('local_failures', 0)}회 실패 → 클라우드"
    if again:
        if result := take_local("재시도"):
            return result
        candidate = False
    elif candidate and not effort:
        configured = {c["provider"] for c in router.load(_config_path()) if router.key(c) != local_key}
        if router.all_low(configured, _usage(configured, block=False)):
            if result := take_local("잔량 부족"):
                return result
            candidate = False  # slot taken meanwhile: local is no longer a candidate
    if not cands:
        if retry or local or note:
            raise DelegationRouteError(f"사용할 수 있는 클라우드 후보가 없습니다{note}")
        return _record_task({**default, "label": "router: 허용 목록 없음 → 기본 경로"}, row)

    providers = {c["provider"] for c in cands.values()}
    usage = _usage(providers, block=False)
    kept = router.drop_low_quota(cands, usage)
    skipped = providers - {c["provider"] for c in kept.values()}
    aa, ab = _aa(block=False), _ab(block=False)

    def error_path(reason: str) -> dict:
        if retry or (local and (default.get("base_url") or
                                f"{default.get('provider')}/{default.get('model')}" not in kept)):
            return _record_task({**next(iter(kept.values())),
                                 "label": f"router 실패({reason}) → 허용 목록 첫 후보{note}"},
                                {**row, "error": reason})
        return _record_task({**default, "label": f"router 실패({reason}) → 기본 경로{note}"},
                            {**row, "error": reason})

    if not sel.facts(list(cands.values()), aa, ab, "other", 1):
        return error_path("AA 점수 없음")

    try:
        r = _ask(pol.task_state(task.get("goal") or "", task.get("context") or "", bool(_cfg("send_context", True))),
                 pol.WORK_Q, float(_cfg("task_timeout_s", TASK_TIMEOUT)))
        j = pol.judge(r.answers)
        judged = _judged(j, r.answers)
        basis = judged["basis"]
        row.update(judged["record"], jev_ms=r.ms, jev_tokens=r.usage.get("input_tokens"))
    except api.DecisionError as exc:
        j = pol.Judgement("other", 5, 1, 0.0, False)
        basis = f"판단 실패({exc.reason()}) → 난이도 5로 처리"
        row["error"] = exc.reason()

    table = sel.facts(list(cands.values()), aa, ab, j.category, j.difficulty)
    if candidate:
        if lf := sel.local_fact(local["model"], aa, ab, _cfg("local_ab_name", ""), j.category, j.difficulty):
            table[(local_key, "")] = lf
    tags = ["빠른 처리"] if fast else []

    def pick(with_local: bool, use_effort: str = effort) -> list:
        def usable(p):
            if p[0] == local_key:
                return with_local and not use_effort
            return p[0] in kept and (not use_effort or p[1] == use_effort)
        ranked = sel.choose(table, sel.need(j.difficulty, j.importance), usable, fast)
        if not fast:
            balanced = sel.balance(ranked, providers, usage)
            if balanced and balanced[0] != ranked[0] and "구독 균형" not in tags:
                tags.append("구독 균형")
            ranked = balanced
        return ranked

    ranked = pick(candidate)
    if not ranked and effort:
        ranked = pick(candidate, "")
    if ranked and ranked[0][0] == local_key:
        if result := take_local(basis):
            return result
        ranked = pick(False)
    if not ranked:
        return error_path("AA 점수 없음")
    c = kept[ranked[0][0]]
    quota_note = f" · 잔량 {router.LOW_QUOTA}% 미만 제외: {', '.join(sorted(skipped))}" if skipped else ""
    label = "router " + " · ".join([basis, *tags, *_stale_tags()]) + quota_note + note
    effort = effort or ranked[0][1]
    return _record_task({"provider": c["provider"], "model": c["model"], "reasoning_effort": effort, "label": label},
                        {**row, "effort": effort})


# ── tool: allowed-model list (first-setup picker, status) ─────────────────────

def _ok(**data) -> str:
    return json.dumps(data, ensure_ascii=False)


def _aa_missing(models: list, aa: dict, effort: str) -> list:
    """Models with no AA row at this effort nor the base (max) slug: the rows router.strength reads."""
    return [m for m in models if not any(s in aa for s in (router.aa_slug(m, effort), router.aa_slug(m, "max")))]


def _refresh_aa_for(models: list) -> str:
    """Newly picked models missing from the AA cache: refetch it now, ignoring the 24h TTL. Returns a Korean note."""
    path, effort = _home() / "aa-cache.json", _effort()
    missing = _aa_missing(models, {r["slug"]: r for r in _read_json(path) or []}, effort)
    if not missing:
        return ""
    try:
        rows = _fetch_aa()
    except Exception as exc:  # the save itself stands; routing just lacks scores for these until the next refresh
        return f"AA 점수 갱신 실패({exc}): {', '.join(missing)}"
    _write_json(path, rows)
    still = _aa_missing(missing, {r["slug"]: r for r in rows}, effort)
    note = f"AA 점수 갱신: 새 모델 {len(missing) - len(still)}/{len(missing)}개 점수 확보"
    return note + (f" · AA에 아직 없음: {', '.join(still)}" if still else "")


def _save_selection(cands: list, local_alias) -> tuple:
    """Validate and store the allowed cloud list; local_alias None = leave unchanged, "" = local off.
    Returns (errors, note); note reports the AA refresh for models that were not picked before."""
    errors = router.validate(cands, _available())
    locals_ = _local_aliases()
    if local_alias and local_alias not in locals_:
        errors.append(f"local_alias '{local_alias}' is not a model_aliases entry with model and base_url; "
                      f"available: {sorted(locals_)}")
    if errors:
        return errors, ""
    before = {router.key(c) for c in router.load(_config_path())}
    new = [c["model"] for c in cands if router.key(c) not in before]
    if local_alias and local_alias != _local_alias():
        new.append(str(locals_[local_alias]["model"]))
    router.save(_config_path(), cands)
    if local_alias is not None:
        _set("local_alias", local_alias)
    return [], _refresh_aa_for(new)


def _pin_options() -> dict:
    """Project pin choices: {group: [[value, label], ...]} — every local model_aliases entry ('local:<alias>')
    first, then Jev's allowed list ('provider/model') by provider."""
    groups = {"로컬 모델": [[f"local:{a}", f"{a} · {Path(str(v['model'])).name}"] for a, v in _local_aliases().items()]}
    for c in router.load(_config_path()):
        groups.setdefault(c["provider"], []).append([router.key(c), c["model"]])
    return {g: items for g, items in groups.items() if items}


def _models(args: dict, session_id: str = "", **_) -> str:
    action = args.get("action")
    if action == "task_attempts":
        return _task_attempts(session_id or _parent_session_id(), args.get("goal"))
    if action == "task_verify":
        return _verify_task(session_id or _parent_session_id(), args.get("attempt_id"), args.get("passed"),
                            args.get("disposition"))
    if action in ("projects_show", "projects_widget", "projects_save", "pins_widget", "pins_save"):
        projects = _projects()
        path, pin_path = _home() / "excluded-projects.json", _home() / "pinned-projects.json"
        excluded, pins = _read_json(path) or [], _read_json(pin_path) or {}
        known = {p["id"] for p in projects}
        if action == "projects_show":
            return _ok(projects=projects, excluded=excluded, pins=pins)
        if action == "projects_save":
            selected = args.get("projects")
            if not isinstance(selected, list) or any(not isinstance(p, str) for p in selected) or not set(selected) <= (known | set(excluded)):
                return _ok(error="invalid project selection; nothing saved")
            _write_json(path, list(dict.fromkeys(selected)))
            _write_json(pin_path, {p: m for p, m in pins.items() if p not in selected})  # last action wins
            return _ok(saved=len(set(selected)))
        if action == "pins_save":
            chosen = args.get("pins")
            offered = {v for items in _pin_options().values() for v, _ in items}
            offered |= {f"{v}@{e}" for v in offered if not v.startswith("local:") for e in pol.EFFORTS} | set(pins.values())
            if not isinstance(chosen, dict) or not set(chosen) <= (known | set(pins)) or \
                    any(not isinstance(m, str) or m not in offered for m in chosen.values()):
                return _ok(error="invalid project pins (unknown project, or model not in the allowed list or "
                                 "local models); nothing saved")
            _write_json(pin_path, chosen)
            _write_json(path, [p for p in excluded if p not in chosen])  # last action wins
            return _ok(saved=len(chosen))
        pin_ui = action == "pins_widget"
        out = _widget_path("pins.html" if pin_ui else "projects.html", session_id)
        tpl = (Path(__file__).parent / ("pins-widget.html" if pin_ui else "projects-widget.html")).read_text(encoding="utf-8")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(router.render_widget(tpl, _pin_options() if pin_ui else {}, pins if pin_ui else excluded,
                                            facts={"projects": projects, "excluded": excluded}), encoding="utf-8")
        return _ok(path=str(out), show=f'::preview{{file="{out.as_posix()}"}}')
    if action == "available":
        return _ok(available=_available(), local={a: _local_text(v) for a, v in _local_aliases().items()},
                   local_alias=_local_alias())
    if action == "show":
        return _ok(path=str(_config_path()), candidates=router.load(_config_path()), local_alias=_local_alias())
    if action == "save":
        cands = [{"provider": c.get("provider"), "model": c.get("model")} for c in args.get("candidates") or []]
        errors, note = _save_selection(cands, args.get("local_alias"))
        if errors:
            return _ok(error="not saved", details=errors)
        return _ok(saved=len(cands), path=str(_config_path()), local_alias=_local_alias(), **({"aa": note} if note else {}))
    if action == "status":
        return _ok(**_aa_status(_aa()))
    if action == "options":  # facts per allowed model (for reports and checks)
        cands = router.load(_config_path())
        if not cands:
            return _ok(error="no candidate models saved; run setup (action=widget) first")
        effort = _effort()
        aa, usage = _aa(), _usage(c["provider"] for c in cands)
        return _ok(options=router.options(cands, aa, usage, effort, _extra()), effort=effort,
                   local_note=str(_cfg("local_note", "") or ""), notes=[] if aa else [_aa_status(aa)["help"]])
    if action == "widget":
        avail, saved, effort = _available(), router.load(_config_path()), _effort()  # saved = preselected checkboxes
        aa, usage, extra = _aa(), _usage(avail), _extra()
        facts = {"effort": effort, "aa_help": _aa_status(aa)["help"],
                 "bench": {router.key({"provider": p, "model": m}):
                           router.bench_text(aa.get(router.aa_slug(m, effort)), extra.get(router.aa_slug(m, effort)))
                           for p, ms in avail.items() for m in ms},
                 "quota": {p: router.quota_text(usage.get(p)) for p in avail},
                 "local": {a: _local_text(v) for a, v in _local_aliases().items()}, "local_alias": _local_alias()}
        out = _widget_path("setup.html", session_id)
        tpl = (Path(__file__).parent / "widget.html").read_text(encoding="utf-8")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(router.render_widget(tpl, avail, saved, args.get("message", ""), facts), encoding="utf-8")
        return _ok(path=str(out), show=f'::preview{{file="{out.as_posix()}"}}')
    return _ok(error="action must be status, options, widget, available, show or save")


MODELS_SCHEMA = {
    "name": "decision_router_models",
    # First sentence = the deferred catalog line (80-char cap): it must tell any routed model to open the picker.
    "description": ("decision-router models: user (re)picks models -> action=widget, show the picker. action=status reports whether AA_API_KEY is set and AA data loads "
                    "(never the key) with a Korean help text. action=options shows each allowed "
                    "model's AA scores, price and quota. action=widget writes a checkbox picker (desktop; the saved "
                    "list is preselected, so the user can reopen it any time to edit) and returns a ::preview line "
                    "to put alone on its own line; its Save button sends 'decision-router save {json}' (candidates plus "
                    "local_alias). action=available lists models authenticated in THIS Hermes plus the selectable "
                    "local models (model_aliases with a custom endpoint); action=show prints the allowed list and "
                    "the local alias; action=save stores the list (validated against available) and, when "
                    "local_alias is given, the local model (empty = off): the user's picks, later the AA refresh "
                    "job's recommendations. action=projects_widget opens the excluded projects picker; "
                    "projects_show lists projects, exclusions and pins; projects_save saves the projects array. "
                    "action=pins_widget opens the per-project model pin picker; pins_save saves the pins object. "
                    "A project is either excluded or pinned: the later save wins. action=task_verify records the "
                    "parent's independent check of a Route-ID using attempt_id and passed (boolean)."),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["status", "options", "widget", "available", "show", "save", "projects_widget", "projects_show", "projects_save", "pins_widget", "pins_save", "task_verify", "task_attempts"]},
        "attempt_id": {"type": "string", "description": "task_verify: Route-ID from the result's route label or task_attempts."},
        "passed": {"type": "boolean", "description": "task_verify: did independent checks pass? Use passed or disposition, not both."},
        "disposition": {"type": "string", "enum": ["needs_input", "not_started"], "description": (
            "task_verify: needs_input only after the child asked a question; not_started only when Hermes refused before spawning. Neither counts as failure.")},
        "goal": {"type": "string", "description": "task_attempts: exact goal sent to delegate_task, for finding recent Route-IDs in this session."},
        "projects": {"type": "array", "items": {"type": "string"}, "description": "projects_save: excluded project IDs (empty removes all exclusions)."},
        "pins": {"type": "object", "additionalProperties": {"type": "string"},
                 "description": "pins_save: {project_id: 'provider/model' or 'provider/model@effort'} for every pinned project (omitted = unpinned)."},
        "message": {"type": "string", "description": "widget only: status text shown at the top (e.g. save result)."},
        "local_alias": {"type": "string", "description": "save only: model_aliases name of the local model for "
                                                         "subagents; omit = unchanged, empty = off."},
        "candidates": {"type": "array", "items": {"type": "object", "properties": {
            "provider": {"type": "string"}, "model": {"type": "string"}}, "required": ["provider", "model"]}}},
        "required": ["action"]},
}


# ── /router ──────────────────────────────────────────────────────────────────────

def _test_decision_api() -> str:
    try:
        r = _ask({"prompt": "hi", "recent_turns": ["(test)"]}, pol.turn_questions(), 8)
        return f"✓ Jev 응답 {r.ms}ms ({r.usage.get('model')})"
    except api.DecisionError as exc:
        return f"✗ Jev 호출 실패: {exc.reason()}"


def _delegation_backend() -> str:
    try:
        from hermes_cli.config import load_config_readonly
        return str((load_config_readonly().get("delegation") or {}).get("backend") or "default")
    except Exception:
        return "?"


def _doctor() -> str:
    route, key = _decision_key()
    env = _key_env(route)
    cands = router.load(_config_path())
    aa = _aa_status(_aa())
    return "\n".join([
        f"Jev 경로: {route} · 키 {env}: {'있음' if key else '없음 → ~/.hermes/.env 에 추가'}",
        _test_decision_api() if key else "✗ Jev 호출 건너뜀(키 없음)",
        f"허용 모델 {len(cands)}개: " + (", ".join(router.key(c) for c in cands) or "없음 → 첫 설정 필요"),
        f"AA 벤치마크: {'있음' if aa['aa_data'] else '없음 · ' + aa['help']} · A/B 시험: {len(_ab())}개 구성",
        f"메인 대화 라우팅: {'켜짐' if _cfg('enabled', False) else '꺼짐'} · 하위 에이전트 backend: "
        f"{_delegation_backend()}{'' if _delegation_backend() == 'decision' else ' (decision 아님)'}",
        f"Jev에 보내는 문맥: {'직전 사용자 메시지 2개 포함' if _cfg('send_context', True) else '현재 메시지만'} · "
        f"헤더 줄: {'숨김' if _cfg('quiet', False) else '표시'}",
    ])


def _setup(session_key: str) -> str:
    route, key = _decision_key()
    env = _key_env(route)
    if not key:
        return (f"Jev API 키가 없습니다. TypeSafe(console.typesafe.ai/keys)에서 키를 발급받아 ~/.hermes/.env 에 "
                f"{env}=<키> 한 줄을 추가한 뒤 /router setup 을 다시 실행하세요. 키는 채팅에 붙여넣지 마세요.")
    test = _test_decision_api()
    if test.startswith("✗"):
        return test + " — 키 또는 네트워크를 확인하세요."
    if not router.load(_config_path()):
        return test + "\n허용 모델이 없습니다. 먼저 \"Decision Router 첫 설정 해줘\"라고 요청해 모델을 고르세요."
    _set("enabled", True)
    try:
        _ctx.delegation_backends.set_global_backend("decision", session_key=session_key or "", apply_now=bool(session_key))
        deleg = "하위 에이전트 backend를 decision으로 설정했습니다" + (" (이 세션은 다음 턴부터)." if session_key else " (새 세션부터).")
    except Exception as exc:
        deleg = f"하위 에이전트 backend 설정 실패: {exc}. `hermes config set delegation.backend decision` 로 설정하세요."
    return "\n".join([test, "메인 대화 라우팅을 켰습니다.", deleg,
                      "Jev에는 사용자 메시지와 직전 사용자 메시지 2개, 위임 작업의 goal/context 일부가 전송됩니다. "
                      "현재 메시지만 보내려면 /router context off."])


def _pick_models() -> str:
    """/router model: the picker as a clarify loop (provider -> toggle models, local model, save). Runs inside the
    command, so it needs no agent turn and works on every surface that can ask; with none it changes nothing."""
    raw = getattr(_ctx, "ask_choice", None)

    def ask(question, choices):  # logged: shows whether the surface shows the card or answers None at once
        if raw is None:
            logger.warning("/router model: ctx.ask_choice missing (Hermes too old)")
            return None
        t = time.monotonic()
        picked = raw(question, choices)
        logger.info("/router model: ask %r -> %s (%.1fs)", question[:30], picked, time.monotonic() - t)
        return picked
    avail, locals_, alias = _available(), _local_aliases(), _local_alias()
    ok = {f"{p}/{m}" for p, ms in avail.items() for m in ms}
    saved = {router.key(c) for c in router.load(_config_path())}
    chosen = saved & ok  # a saved model that is no longer authenticated cannot be kept
    while True:
        menu = [{"value": p, "label": p, "description": f"{sum(f'{p}/{m}' in chosen for m in ms)}/{len(ms)}개 허용"}
                for p, ms in avail.items()]
        if locals_:
            menu.append({"value": "__local__", "label": "로컬 모델", "description": alias or "사용 안 함"})
        menu += [{"value": "__save__", "label": "저장", "description": f"허용 {len(chosen)}개"},
                 {"value": "__cancel__", "label": "취소"}]
        pick = ask("decision-router 허용 모델: 프로바이더를 고르세요", menu)
        if pick in (None, "__cancel__"):
            return "변경하지 않았습니다. 선택 창을 쓸 수 없는 화면이면 " + PICK_IN_CHAT
        if pick == "__save__":
            break
        if pick == "__local__":
            sel = ask("로컬 모델(서브 에이전트 전용, 1개)",
                      [{"value": "__off__", "label": "사용 안 함"}] +
                      [{"value": a, "label": ("✓ " if a == alias else "") + a, "description": _local_text(v)}
                       for a, v in locals_.items()])
            alias = alias if sel is None else "" if sel == "__off__" else sel
            continue
        while True:  # picking a model flips it; 뒤로 returns to the providers
            sel = ask(f"{pick}: 모델을 고르면 허용/해제가 바뀝니다 (허용 {len(chosen)}개)",
                      [{"value": m, "label": ("✓ " if f"{pick}/{m}" in chosen else "  ") + m} for m in avail[pick]] +
                      [{"value": "__back__", "label": "← 뒤로"}])
            if sel in (None, "__back__"):
                break
            chosen ^= {f"{pick}/{sel}"}
    cands = [dict(zip(("provider", "model"), k.split("/", 1))) for k in sorted(chosen)]
    errors, note = _save_selection(cands, alias if alias != _local_alias() else None)
    if errors:
        return "저장하지 않았습니다: " + "; ".join(errors)
    dropped = f" · 인증 안 된 {len(saved - ok)}개는 제외" if saved - ok else ""
    return f"저장됨: 허용 {len(cands)}개 · 로컬 {alias or '사용 안 함'}{dropped}" + (f"\n{note}" if note else "")


PICK_IN_CHAT = "채팅에 \"라우터 허용 모델 다시 고르기\"라고 입력하세요(체크박스 선택 창을 띄웁니다)."


def router_command(raw_args: str = "", session_id: str = "", session_key: str = "", platform: str = "") -> str:
    parts = (raw_args or "").strip().split(None, 1)
    sub = parts[0].lower() if parts else ""
    arg = parts[1].strip().lower() if len(parts) > 1 else ""
    if sub == "setup":
        return _setup(session_key)
    if sub == "doctor":
        return _doctor()
    if sub == "model":
        # "local" = a gateway-hosted local session (Desktop): it never renders a command's clarify, so don't ask
        return PICK_IN_CHAT if platform == "local" else _pick_models()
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
            return "사용법: /router report [24h|7d|30d|all]"
        return rep.report(_home().parent, window)
    if sub not in ("", "status"):
        return "사용법: /router [status|setup|model|doctor|on|off|quiet|context on|off|report 24h|7d|30d|all]"
    t = (_session.get(session_id) or {}).get("last")
    last = ""
    if t:
        last = f"\n이 세션 최근 결정: {t['decision'].line(t.get('applied_effort'))}"
    rows = rep.load(_home() / "usage.jsonl", time.time() - rep.WINDOWS["7d"])
    weekly = rep.delegation_summary(rep.summarize(rows))
    return (f"decision-router 메인 대화 {'켜짐' if _cfg('enabled', False) else '꺼짐'} · 하위 에이전트 backend "
            f"{_delegation_backend()}{last}\n\n{weekly}\n\n{rep.report(_home().parent, '24h')}")


# ── registration ──────────────────────────────────────────────────────────────

def _parent_guidance(info: Mapping) -> str:
    if (info.get("platform") == "subagent" or _delegation_backend() != "decision" or not _local_alias()
            or _project_route(info.get("session_id") or "")):
        return ""
    return ("# 구현 위임\n"
            "- 코드를 수정하기 전에, 설계·허용 파일·합격 기준·테스트가 확정된 구현은 직접 하지 말고 위임하세요. "
            "한두 줄·설정값 수정은 직접 합니다. 모델은 난이도와 중요도로 자동 선택되고, 쉬운 일은 구독을 쓰지 않는 로컬 모델이 맡습니다.\n"
            "- 카드에 목표·허용 파일·인터페이스·합격 기준·`Test command:`를 적고, 부모가 테스트·변경 범위를 직접 검증하세요.\n"
            "- 이 위임은 Ponytail과 충돌하지 않습니다. 변경 범위는 늘리지 않고 부모의 설계·검증은 유지하며, "
            "구현에 드는 구독 토큰을 줄입니다.\n"
            "- 로컬 결과의 검증 판정과 실패한 결과는 Route-ID로 `decision_router_models`의 `task_verify`에 기록하세요. "
            "실패 재시도는 같은 카드에서 `decision_retry_of`로 연결하세요.")


def register(ctx):
    global _ctx
    _ctx = ctx
    root = Path(__file__).parent
    ctx.register_tool(name="decision_router_models", toolset="decision_router", schema=MODELS_SCHEMA, handler=_models)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_middleware("llm_request", on_llm_request)
    ctx.register_hook("post_api_request", on_post_api_request)
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
    ctx.register_hook("subagent_start", on_subagent_start)
    ctx.register_hook("subagent_stop", on_subagent_stop)
    ctx.register_delegation_provider(_make_backend())
    if register_section := getattr(ctx, "register_system_prompt_section", None):
        register_section("router-parent-delegation", _parent_guidance, position="after_memory", max_chars=1200)
    for name in ("router", "jev"):  # /jev: the command's name before 0.21.0
        ctx.register_command(name, router_command, description="Decision Router: 메인 대화와 하위 에이전트의 모델 선택",
                             args_hint="[status|setup|model|doctor|on|off|quiet|context|report]")
    ctx.register_skill("decision-model-router", root / "skills" / "decision-model-router" / "SKILL.md",
                       description="Use when setting up model routing or delegating subagents.")
