import importlib.util
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(tempfile.mkdtemp())
ENV = {"TYPESAFE_API_KEY": "apikey_secret"}
CONFIG: dict = {"agent": {"reasoning_effort": "medium"}}


class _Provider:  # minimal stand-in for agent.delegation_provider.DelegationProvider
    pass


class RouteError(ValueError):
    pass


sys.modules["hermes_constants"] = types.SimpleNamespace(get_hermes_home=lambda: HOME)
sys.modules.setdefault("hermes_cli", types.ModuleType("hermes_cli"))
sys.modules["hermes_cli.config"] = types.SimpleNamespace(get_env_value=lambda k: ENV.get(k),
                                                         load_config_readonly=lambda: CONFIG)
sys.modules.setdefault("agent", types.ModuleType("agent"))
sys.modules["agent.delegation_provider"] = types.SimpleNamespace(DelegationProvider=_Provider,
                                                                 DelegationRouteError=RouteError)
sys.modules["agent.credential_pool"] = types.SimpleNamespace(
    load_pool=lambda provider: types.SimpleNamespace(has_credentials=lambda: False))

_spec = importlib.util.spec_from_file_location("router_pkg2", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
plugin = importlib.util.module_from_spec(_spec)
sys.modules["router_pkg2"] = plugin
_spec.loader.exec_module(plugin)
api, pol, rep = plugin.api, plugin.pol, plugin.rep

def aa_row(slug, index, cost, pin, pout):
    return {"slug": slug, "pricing": {"price_1m_input_tokens": pin, "price_1m_output_tokens": pout},
            "evaluations": {"artificial_analysis_intelligence_index": index, "artificial_analysis_engineering_index": index},
            "artificial_analysis_intelligence_index_cost": {"cost_per_task": {"total_cost": cost}},
            "performance_v3": {"mean_output_tokens_per_second": 100, "mean_time_to_first_answer_token_seconds": 100 / cost}}


# index and cost per effort: haiku 30.., sol 50.., opus 60..; a costlier pair is also the faster one here
AA = [aa_row(f"{m}-{e}", index + i, cost + i / 10, pin, pout)
      for m, index, cost, pin, pout in [("claude-haiku-5-5", 30, 0.1, 1, 5), ("claude-sonnet-5", 45, 1, 2, 10),
                                        ("claude-opus-5-5", 60, 2, 5, 25), ("gpt-6-sol", 50, 0.5, 2, 10)]
      for i, e in enumerate(("low", "medium", "high", "xhigh"))]
AA.append(aa_row("glm-5-3-flash", 25, 7, 1, 2))  # the local model of LocalTest: AA's price for it must not count
HAIKU, SOL, OPUS = "anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol", "anthropic/claude-opus-5-5"


class Ctx:
    def __init__(self, **settings):
        self.settings = {"enabled": True, **settings}

    def get_config(self, k, default=None):
        return self.settings.get(k, default)

    def set_config(self, k, v):
        self.settings[k] = v


def judged(difficulty=1, importance=1, category="other", cont=0.0, fast=0.0, named=None, which=None):
    """What the API says about the work; difficulty is 1..5."""
    a = {"category": {"type": "choice", "probabilities": {category: 0.9}},
         "difficulty": {"type": "score", "score": difficulty - 1, "probabilities": {}},
         "importance": {"type": "score", "score": importance, "probabilities": {}},
         "continuation": {"type": "noul", "noul": cont}, "fast": {"type": "noul", "noul": fast}}
    for k, v in (("named", named), ("which", which)):
        if v:
            a[k] = {"type": "choice", "probabilities": {v: 0.9}}
    return a


class Base(unittest.TestCase):
    def setUp(self):
        for f in HOME.glob("decision-router/*"):
            f.unlink()
        (HOME / "decision-router").mkdir(exist_ok=True)
        (HOME / "decision-router" / "aa-cache.json").write_text(json.dumps(AA))
        (HOME / "decision-router" / "ab-scores.json").write_text("[]")
        plugin._ctx = Ctx()
        # module-level stubs can be replaced by other test files at discover time; pin what routing reads
        plugin._home, plugin._env, plugin._effort = (lambda: HOME / "decision-router"), ENV.get, (lambda: "medium")
        plugin._usage_one = lambda provider: None  # no real `hermes usage` calls in tests
        plugin._turn.clear()
        plugin._session.clear()
        self.asked = []
        self.reply = None
        self._ask = api.ask

        def fake_ask(state, questions, **kw):
            self.asked.append((state, questions, kw))
            if isinstance(self.reply, Exception):
                raise self.reply
            return api.DecisionResult(answers=self.reply, usage={"input_tokens": 100}, ms=300)
        api.ask = fake_ask

    def tearDown(self):
        api.ask = self._ask

    def save(self, *keys):
        plugin.router.save(plugin._config_path(), [dict(zip(("provider", "model"), k.split("/", 1))) for k in keys])


class ProjectExclusionTest(Base):
    def test_project_selection_saved_and_validated(self):
        with patch.object(plugin, "_projects", return_value=[{"id": "p1", "name": "one"}], create=True):
            result = json.loads(plugin._models({"action": "projects_save", "projects": ["p1"]}))
            self.assertEqual(result["saved"], 1)
            self.assertEqual(json.loads(plugin._models({"action": "projects_show"}))["excluded"], ["p1"])
            self.assertIn("error", json.loads(plugin._models({"action": "projects_save", "projects": ["unknown"]})))
            self.assertEqual(json.loads(plugin._models({"action": "projects_show"}))["excluded"], ["p1"])

    def test_project_identity_uses_session_membership_and_folder_fallback(self):
        from contextlib import nullcontext
        projects = {"p1": types.SimpleNamespace(id="p1", archived=False),
                    "p2": types.SimpleNamespace(id="p2", archived=False)}
        session = types.SimpleNamespace(project_id="p1", cwd="/other")
        reader = types.SimpleNamespace(sessions=types.SimpleNamespace(get=lambda _: session))
        db = types.SimpleNamespace(connect_closing=lambda: nullcontext(None), get_project=lambda _, p: projects.get(p),
                                   project_for_path=lambda _, cwd: projects["p2"] if cwd == "/other" else None)
        modules = {"persistence_assembly": types.SimpleNamespace(open_persistence_reader=lambda *a, **k: nullcontext(reader)),
                   "persistence.core.identity": types.SimpleNamespace(SessionId=lambda s: s),
                   "hermes_cli.projects_db": db}
        plugin._write_json(HOME / "decision-router" / "excluded-projects.json", ["p1"])
        with patch.dict(sys.modules, modules):
            self.assertEqual(plugin._project_route("s1"), plugin.EXCLUDED)
            session.project_id = None
            self.assertIsNone(plugin._project_route("s1"))
            plugin._write_json(HOME / "decision-router" / "excluded-projects.json", ["p2"])
            self.assertEqual(plugin._project_route("s1"), plugin.EXCLUDED)
            plugin._write_json(HOME / "decision-router" / "pinned-projects.json", {"p2": "anthropic/claude-haiku-5-5"})
            plugin._write_json(HOME / "decision-router" / "excluded-projects.json", [])
            self.assertEqual(plugin._project_route("s1"), "anthropic/claude-haiku-5-5")
            session.project_id = ""
            self.assertIsNone(plugin._project_route("s1"))

    def test_missing_session_is_safely_skipped_when_exclusions_exist(self):
        plugin._write_json(HOME / "decision-router" / "excluded-projects.json", ["p1"])
        with patch.dict(sys.modules, {"gateway.session_context": types.SimpleNamespace(bound_session_env=lambda _: "")}):
            self.assertEqual(plugin._project_route(), plugin.EXCLUDED)

    def test_widget_includes_projects_and_saved_selection(self):
        with patch.object(plugin, "_projects", return_value=[{"id": "p1", "name": "one"}]):
            plugin._write_json(HOME / "decision-router" / "excluded-projects.json", ["p1"])
            result = json.loads(plugin._models({"action": "projects_widget"}))
            html = Path(result["path"]).read_text()
            self.assertIn('"name": "one"', html)
            self.assertIn('"saved": ["p1"]', html)

    def test_excluded_project_skips_main_and_delegation_routing(self):
        with patch.object(plugin, "_project_route", return_value=plugin.EXCLUDED):
            plugin.on_pre_llm_call(session_id="excluded", turn_id="excluded-turn", user_message="hello")
            self.assertNotIn("excluded-turn", plugin._turn)
            route = plugin._make_backend().route_task({"goal": "work"}, {"model": "default-model"})
            self.assertEqual(route["model"], "default-model")
            self.assertEqual(self.asked, [])


class ProjectPinTest(Base):
    PROJECTS = [{"id": "p1", "name": "one"}, {"id": "p2", "name": "two"}]
    AVAIL = {"anthropic": ["claude-haiku-5-5", "claude-opus-5-5"], "openai-codex": ["gpt-6-sol"]}
    LOCALS = {"local-qwen4": {"model": "/m/Qwen4-35B.gguf", "base_url": "http://127.0.0.1:8081/v1"}}

    def setUp(self):
        super().setUp()
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")

    def models(self, **args):
        with patch.object(plugin, "_projects", return_value=self.PROJECTS), \
                patch.object(plugin, "_available", return_value=self.AVAIL), \
                patch.object(plugin, "_local_aliases", return_value=self.LOCALS):
            return json.loads(plugin._models(args))

    def test_last_action_wins_between_pin_and_exclusion(self):
        self.models(action="projects_save", projects=["p1", "p2"])
        self.assertEqual(self.models(action="pins_save", pins={"p1": "openai-codex/gpt-6-sol"})["saved"], 1)
        shown = self.models(action="projects_show")
        self.assertEqual((shown["excluded"], shown["pins"]), (["p2"], {"p1": "openai-codex/gpt-6-sol"}))
        self.models(action="projects_save", projects=["p1"])
        shown = self.models(action="projects_show")
        self.assertEqual((shown["excluded"], shown["pins"]), (["p1"], {}))

    def test_pin_save_rejects_unknown_model_or_project(self):
        self.assertIn("error", self.models(action="pins_save", pins={"p1": "openai-codex/nope"}))
        self.assertIn("error", self.models(action="pins_save", pins={"px": "openai-codex/gpt-6-sol"}))
        self.assertIn("error", self.models(action="pins_save", pins={"p1": "anthropic/claude-opus-5-5"}))  # not allowed
        self.assertIn("error", self.models(action="pins_save", pins={"p1": "local:nope"}))
        self.assertEqual(self.models(action="projects_show")["pins"], {})
        self.assertIn("error", self.models(action="pins_save", pins={"p1": "openai-codex/gpt-6-sol@max"}))
        self.assertIn("error", self.models(action="pins_save", pins={"p1": "local:local-qwen4@high"}))
        self.assertEqual(self.models(action="projects_show")["pins"], {})
        self.assertEqual(self.models(action="pins_save", pins={"p1": "local:local-qwen4", "p2": "openai-codex/gpt-6-sol@high"})["saved"], 2)

    def test_pin_widget_offers_only_allowed_and_local_models(self):
        self.models(action="pins_save", pins={"p1": "anthropic/claude-haiku-5-5"})
        html = Path(self.models(action="pins_widget")["path"]).read_text()
        self.assertIn('"name": "two"', html)
        self.assertIn('"openai-codex/gpt-6-sol"', html)
        self.assertIn('"local:local-qwen4"', html)
        self.assertNotIn("claude-opus-5-5", html)
        self.assertIn('"saved": {"p1": "anthropic/claude-haiku-5-5"}', html)

    def test_pinned_local_model_main_turn_switches_to_the_alias(self):
        agent = types.SimpleNamespace(provider="anthropic", model="claude-haiku-5-5", base_url="")
        calls = []

        def switch(a, provider, model):
            calls.append((provider, model))
            a.provider, a.model, a.base_url = "custom", "/m/Qwen4-35B.gguf", "http://127.0.0.1:8081/v1"
        data = {"state": {}, "pin": "local:local-qwen4"}
        with patch.object(plugin, "_switch_provider", switch), patch.object(plugin, "_local_aliases", return_value=self.LOCALS):
            plugin._decide_turn(data, "pin-l", agent, "anthropic", "claude-haiku-5-5")
        self.assertEqual(calls, [("", "local-qwen4")])
        self.assertEqual((data["decision"].key, data["provider"]), ("custom//m/Qwen4-35B.gguf", "custom"))
        self.assertEqual(self.asked, [])

    def test_pinned_local_model_delegation_uses_lease_or_refuses(self):
        with patch.object(plugin, "_project_route", return_value="local:local-qwen4"), \
                patch.object(plugin, "_local_aliases", return_value=self.LOCALS):
            with patch.object(plugin, "_local_unavailable", return_value=""):
                r = plugin._make_backend().route_task({"goal": "x"}, {"model": "default"})
            self.assertEqual((r["model"], r["base_url"], r["fallback_providers"]),
                             ("/m/Qwen4-35B.gguf", "http://127.0.0.1:8081/v1", []))
            self.assertTrue(plugin._lease_path().exists())
            with patch.object(plugin, "_local_unavailable", return_value="다른 요청 처리 중"):
                with self.assertRaises(Exception) as cm:
                    plugin._make_backend().route_task({"goal": "x"}, {"model": "default"})
            self.assertIn("다른 요청 처리 중", str(cm.exception))

    def test_pinned_project_main_turn_uses_only_the_pinned_model(self):
        self.save("anthropic/claude-haiku-5-5")  # main turn: pin bypasses the ladder (no AA score or 2nd model needed)
        with patch.object(plugin, "_project_route", return_value="openai-codex/gpt-6-sol"):
            plugin.on_pre_llm_call(session_id="pin-s", turn_id="pin-t", user_message="#claude-haiku-5-5 hi")
        data = plugin._turn["pin-t"]
        agent = types.SimpleNamespace(provider="anthropic", model="claude-haiku-5-5")
        with patch.object(plugin, "_switch_provider", lambda *a: None):
            plugin._decide_turn(data, "pin-s", agent, "anthropic", "claude-haiku-5-5")
        self.assertEqual(self.asked, [])
        self.assertEqual(data["decision"].key, "openai-codex/gpt-6-sol")
        self.assertIn("프로젝트 고정", data["decision"].line())

    def test_pinned_effort_applies_to_main_turn_and_delegation(self):
        agent = types.SimpleNamespace(provider="openai-codex", model="gpt-6-sol")
        data = {"state": {}, "pin": "openai-codex/gpt-6-sol@xhigh"}
        plugin._decide_turn(data, "pin-e", agent, "openai-codex", "gpt-6-sol")
        self.assertEqual((data["decision"].key, data["decision"].effort), ("openai-codex/gpt-6-sol", "xhigh"))
        with patch.object(plugin, "_project_route", return_value="openai-codex/gpt-6-sol@xhigh"):
            r = plugin._make_backend().route_task({"goal": "x"}, {"model": ""})
        self.assertEqual((r["model"], r["reasoning_effort"]), ("gpt-6-sol", "xhigh"))

    def test_pinned_project_main_turn_without_agent_cannot_cross_provider(self):
        data = {"state": {}, "pin": "openai-codex/gpt-6-sol"}
        plugin._decide_turn(data, "pin-s2", None, "anthropic", "claude-haiku-5-5")
        self.assertNotIn("decision", data)
        self.assertIn("프로젝트 고정", data["error"])

    def test_pinned_project_delegation_overrides_tags_and_decision_model(self):
        self.save("anthropic/claude-haiku-5-5")
        with patch.object(plugin, "_project_route", return_value="openai-codex/gpt-6-sol"):
            for task in ({"goal": "x"}, {"goal": "x #sub:claude-haiku-5-5"},
                         {"goal": "x", "decision_model": "anthropic/claude-haiku-5-5"}):
                r = plugin._make_backend().route_task(task, {"model": "default"})
                self.assertEqual((r["provider"], r["model"]), ("openai-codex", "gpt-6-sol"))
        self.assertEqual(self.asked, [])


class DecisionTransportTest(unittest.TestCase):
    def test_key_sent_as_bearer_and_errors_sanitized(self):
        seen = {}

        def fetch(url, body, headers, timeout):
            seen.update(url=url, headers=headers)
            return 200, json.dumps({"model": "jev-1", "answers": {"s": {"type": "noul", "noul": 0.2}}}).encode()
        q = {"s": {"type": "noul", "instructions": "x"}}
        r = api.ask({"prompt": "hi"}, q, key="k1", fetch=fetch)
        self.assertEqual(seen["headers"]["Authorization"], "Bearer k1")
        self.assertTrue(seen["url"].startswith("https://"))
        self.assertEqual(r.answers["s"]["noul"], 0.2)
        with self.assertRaises(api.DecisionError) as e:
            api.ask({}, q, key="k1", fetch=lambda *a: (401, b"secret body"))
        self.assertEqual(e.exception.reason(), "http_error 401")
        with self.assertRaises(api.DecisionError):
            api.ask({}, q, key="", fetch=fetch)

    def test_answer_without_a_score_or_choice_is_an_api_failure(self):
        for kind in ("score", "choice"):  # a DecisionError is handled; a KeyError would stop the delegation
            body = json.dumps({"answers": {"a": {"type": kind, "probabilities": {}}}}).encode()
            with self.assertRaises(api.DecisionError):
                api.ask({}, {"a": {"type": kind, "instructions": "x"}}, key="k", fetch=lambda *a: (200, body))


class PolicyTest(unittest.TestCase):
    def test_judge_reads_levels_and_rounds_up_when_a_mistake_is_costly(self):
        j = pol.judge(judged(2.3, 1, "coding"))
        self.assertEqual((j.category, j.difficulty, j.importance, j.intent), ("coding", 2, 1, "mention"))
        self.assertEqual(pol.judge(judged(2.3, 2)).difficulty, 3)
        self.assertEqual(pol.judge(judged(2.04, 2)).difficulty, 2)
        self.assertEqual(pol.judge(judged(5, 2)).difficulty, 5)

    def test_model_questions_only_when_a_model_is_named(self):
        self.assertNotIn("named", pol.turn_questions({"models": {}, "effort": ""}))
        self.assertIn("named", pol.turn_questions({"models": {}, "effort": "high"}))
        q = pol.turn_questions({"models": {"opus": "a/opus", "sol": None}, "effort": ""})
        self.assertEqual(list(q["which"]["criteria"]), ["opus", "sol"])

    def test_switch_must_repay_cache_rewrite(self):
        # 5 -> 2: saves 0.3/turn x 5 = 1.5 < rewrite 2.5; 5 -> 1: 0.4 x 5 = 2.0 >= 1.25
        self.assertFalse(pol.switch_pays([5, 25], [2, 10], 1_000_000))
        self.assertTrue(pol.switch_pays([5, 25], [1, 5], 1_000_000))
        self.assertTrue(pol.switch_pays([5, 25], [2, 10], 0))  # nothing cached yet
        self.assertTrue(pol.switch_pays(None, [2, 10], 1_000_000))

    def test_task_answers_have_no_conversation_questions(self):
        self.assertEqual(set(pol.WORK_Q), {"category", "difficulty", "importance"})
        j = pol.judge({k: v for k, v in judged(4, 1, "coding").items() if k in pol.WORK_Q})
        self.assertEqual((j.category, j.difficulty, j.cont, j.fast, j.intent), ("coding", 4, 0.0, False, "mention"))


class MainTurnTest(Base):
    def turn(self, text="build me a parser", provider="anthropic", model="claude-opus-5-5", request=None):
        plugin.on_pre_llm_call(session_id="s1", turn_id="t1", user_message=text, platform="desktop")
        req = request or {"model": model, "max_tokens": 128000, "thinking": {"type": "adaptive"}}
        return plugin.on_llm_request(turn_id="t1", session_id="s1", provider=provider, model=model, request=req,
                                     api_call_count=1, api_mode="anthropic_messages")

    def test_swaps_model_and_effort_within_session_provider(self):
        self.save(HAIKU, OPUS, SOL)
        self.reply = judged(1)
        out = self.turn()
        state, questions, kw = self.asked[0]
        self.assertEqual(set(questions), {"category", "difficulty", "importance", "continuation", "fast"})
        self.assertEqual(kw["key"], "apikey_secret")
        self.assertEqual(state["prompt"], "build me a parser")
        req = out["request"]
        self.assertEqual(req["model"], "claude-haiku-5-5")
        self.assertNotIn("thinking", req)  # haiku: no thinking
        self.assertLessEqual(req["max_tokens"], 64000)
        # tool-loop call of the same turn reuses the decision without asking again
        again = plugin.on_llm_request(turn_id="t1", session_id="s1", provider="anthropic", api_call_count=2,
                                      request={"model": "claude-opus-5-5"})
        self.assertEqual((again["request"]["model"], len(self.asked)), ("claude-haiku-5-5", 1))
        plugin.on_post_api_request(turn_id="t1", session_id="s1", provider="anthropic", api_call_count=1,
                                   response_model="claude-haiku-5-5",
                                   usage={"prompt_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 100})
        head = plugin.on_transform_llm_output(turn_id="t1", response_text="hello")
        self.assertTrue(head.startswith("```\n⚙️ claude-haiku-5-5") and head.endswith("```\n\nhello"))
        self.assertIn("기타 · 난이도 1 · 중요도 보통", head)
        self.assertIsNone(plugin.on_transform_llm_output(turn_id="t1", response_text=head))  # once per turn
        log = (HOME / "decision-router" / "usage.jsonl").read_text()
        row = json.loads(log.splitlines()[0])
        self.assertEqual((row["applied"], row["p_run"], row["p_base"]), ("claude-haiku-5-5", [1, 5], [5, 25]))
        self.assertEqual((row["jev"]["category"], row["jev"]["difficulty"]), ("other", 1))
        self.assertNotIn("apikey_secret", log)
        self.assertNotIn("build me a parser", log)

    def test_adaptive_effort_on_non_haiku(self):
        self.save(HAIKU, OPUS)
        self.reply = judged(5, 2)
        req = self.turn()["request"]
        self.assertEqual((req["model"], req["output_config"]["effort"]), ("claude-opus-5-5", "low"))

    def test_codex_effort(self):
        self.save(SOL)
        self.reply = judged(1)
        req = self.turn(provider="openai-codex", model="gpt-6-astra", request={"model": "gpt-6-astra"})["request"]
        self.assertEqual((req["model"], req["reasoning"]["effort"]), ("gpt-6-sol", "low"))

    def test_another_api_is_only_settings(self):
        plugin._ctx = Ctx(api_url="https://other/v1", api_model="m2", api_key_env="OTHER_KEY")
        self.save(HAIKU)
        self.reply = judged(1)
        with patch.dict(ENV, {"OTHER_KEY": "k2"}):
            self.turn()
        kw = self.asked[0][2]
        self.assertEqual((kw["url"], kw["model"], kw["key"]), ("https://other/v1", "m2", "k2"))

    def test_fails_open(self):
        self.save("anthropic/claude-haiku-5-5")
        self.reply = api.DecisionError("timeout_or_transport")
        self.assertIsNone(self.turn())
        self.assertIn("timeout_or_transport", plugin.on_transform_llm_output(turn_id="t1", response_text="x"))

    def test_skips_without_aa_score_or_when_disabled(self):
        self.save("anthropic/claude-mystery")
        self.assertIsNone(self.turn())
        self.assertEqual(self.asked, [])
        self.assertIn("AA 점수 없음", plugin._turn["t1"]["skip"])
        plugin._ctx = Ctx(enabled=False)
        plugin._turn.clear()
        self.assertIsNone(self.turn())
        self.assertEqual(plugin._turn, {})

    def test_subagent_and_cron_turns_untouched(self):
        plugin.on_pre_llm_call(session_id="c", turn_id="t9", user_message="x", parent_session_id="p")
        plugin.on_pre_llm_call(session_id="c", turn_id="t8", user_message="x", platform="cron")
        self.assertEqual(plugin._turn, {})


class FakeAgent:
    def __init__(self, provider, model):
        self.session_id, self.provider, self.model, self.base_url, self.api_key = "s1", provider, model, "u", "k"
        self.switched = []

    def switch_model(self, new_model, new_provider, **kw):
        self.switched.append((new_provider, new_model, kw["api_mode"]))
        self.provider, self.model = new_provider, new_model


def _switch(raw_input, explicit_provider, **_):
    return types.SimpleNamespace(success=True, new_model=raw_input, target_provider=explicit_provider, api_key="",
                                 base_url="https://x", api_mode="codex_responses", runtime_capabilities=None)


sys.modules["hermes_cli.model_switch"] = types.SimpleNamespace(switch_model=_switch)


class CrossProviderTest(Base):
    def test_pick_is_sent_to_the_chat_window_when_the_turn_starts(self):
        self.save(HAIKU, SOL, OPUS)
        sent = []
        plugin._ctx.emit_to_session = lambda *a: sent.append(a)
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        self.say(agent, "t1", judged(1))
        self.assertEqual([s[:2] for s in sent], [("s1", "model")])
        self.assertTrue(sent[0][2]["text"].startswith("⚙️ 선택된 모델: claude-haiku-5-5 · effort "), sent[0][2])
        plugin.on_llm_request(turn_id="t1", session_id="s1", provider=agent.provider, request={"model": agent.model})
        self.assertEqual(len(sent), 1)  # once per turn, not per model call
        self.reply = api.DecisionError("missing_key")
        self.say(agent, "t2", self.reply)
        self.assertEqual(sent[-1][2]["text"], "⚠️ 라우팅 안 됨 · missing_key")
        plugin._ctx.settings["quiet"] = True
        self.say(agent, "t3", judged(1))
        self.assertEqual(len(sent), 2)

    def test_failed_display_event_does_not_touch_the_turn(self):
        self.save(HAIKU, SOL, OPUS)

        def broken(*a):
            raise RuntimeError("no viewer")
        plugin._ctx.emit_to_session = broken
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        self.say(agent, "t1", judged(1))
        self.assertIn("claude-haiku-5-5", plugin._turn["t1"]["decision"].key)
        self.assertNotIn("error", plugin._turn["t1"])

    def test_image_context_keeps_live_model_without_a_router_request(self):
        self.save(HAIKU, SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        image = [{"type": "image_url", "image_url": {"url": "https://example.invalid/image.png"}}]
        for turn, fields in (
            ("attachment", {"user_message": image}),
            ("followup", {"user_message": "#gpt-6-sol", "conversation_history": [{"content": image}]}),
        ):
            plugin.on_pre_llm_call(session_id="s1", turn_id=turn, platform="desktop", **fields)
            self.assertIsNone(plugin.on_llm_request(turn_id=turn, session_id="s1", provider=agent.provider,
                                                   request={"model": agent.model}))
            header = plugin.on_transform_llm_output(turn_id=turn, response_text="reply")
            self.assertIn("이미지", header or "")
        self.assertEqual(self.asked, [])
        self.assertFalse(agent.switched)
        self.say(agent, "text", judged(5))
        self.assertTrue(agent.switched)  # routing resumes when the image no longer enters the turn

    def _collect_pre_llm_call_context(self, agent, text, turn_id):  # name of the Hermes frame the plugin looks for
        plugin.on_pre_llm_call(session_id="s1", turn_id=turn_id, user_message=text, platform="desktop")

    def say(self, agent, turn_id, reply, text="build me a parser"):
        self.reply = reply
        self._collect_pre_llm_call_context(agent, text, turn_id)
        return plugin._turn[turn_id]

    def quota(self, **used):
        for p, week in used.items():
            (HOME / "decision-router" / f"quota-{p.replace('_', '-')}.json").write_text(json.dumps(
                {"windows": [{"label": "Session", "used_percent": 0}, {"label": "Current week", "used_percent": week}]}))

    def test_switches_provider_before_request_and_keeps_baseline(self):
        self.save(HAIKU, SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        self.say(agent, "t1", judged(5, 1))  # needs 72.5% of 63: sol at 50 is enough and cheapest
        self.assertEqual(agent.switched, [("openai-codex", "gpt-6-sol", "codex_responses")])
        out = plugin.on_llm_request(turn_id="t1", session_id="s1", provider="openai-codex", model="gpt-6-sol",
                                    request={"model": "gpt-6-sol"}, api_call_count=1, api_mode="codex_responses")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning"]["effort"]), ("gpt-6-sol", "low"))
        self.assertEqual(len(self.asked), 1)  # the middleware reuses the pre_llm_call decision
        self.assertEqual(plugin._turn["t1"]["p_base"], [5, 25])  # cost baseline stays the session's own model
        data = self.say(agent, "t2", judged(5, 2), "now review the architecture")
        self.assertEqual(agent.switched[-1][:2], ("anthropic", "claude-opus-5-5"))
        self.assertEqual(plugin._session["s1"]["base"], OPUS)
        self.assertEqual(data["from_key"], SOL)  # the model that ran last turn

    def test_from_key_is_last_model_run_when_agent_not_moved(self):
        self.save(HAIKU, OPUS)
        agent = FakeAgent("anthropic", "claude-opus-5-5")  # same provider: the agent object keeps opus
        self.assertEqual(self.say(agent, "t1", judged(1))["from_key"], OPUS)
        self.assertEqual(self.say(agent, "t2", judged(1))["from_key"], HAIKU)

    def test_failed_switch_leaves_turn_on_live_model(self):
        self.save(HAIKU, SOL)
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        agent.switch_model = lambda **kw: (_ for _ in ()).throw(ValueError("no base_url"))
        data = self.say(agent, "t1", judged(5))
        self.assertNotIn("decision", data)
        self.assertIn("provider 전환 실패", data["error"])
        self.assertIsNone(plugin.on_llm_request(turn_id="t1", session_id="s1", provider="anthropic",
                                                request={"model": "claude-opus-5-5"}))

    def test_follow_up_keeps_model_and_effort_unless_a_stronger_one_is_needed(self):
        self.save(HAIKU, SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        self.assertEqual(self.say(agent, "t1", judged(5))["decision"].key, SOL)
        d = self.say(agent, "t2", judged(1, cont=0.9), "응 진행해")["decision"]
        self.assertEqual((d.key, d.effort, d.tags), (SOL, "low", ["이어감"]))
        self.assertEqual(self.say(agent, "t3", judged(5, 2, cont=0.9), "이제 배포해")["decision"].key, OPUS)

    def test_new_topic_steps_down_only_when_the_cache_rewrite_pays(self):
        self.save(SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        self.say(agent, "t1", judged(5, 2))
        plugin._session["s1"]["prefix"] = 100_000
        d = self.say(agent, "t2", judged(1))["decision"]  # opus 5 -> sol 2 does not repay
        self.assertEqual((d.key, d.tags), (OPUS, ["전환비용 유지"]))
        self.save(HAIKU, OPUS)
        self.assertEqual(self.say(agent, "t3", judged(1))["decision"].key, HAIKU)  # 5 -> 1 does

    def test_weekly_quota_gap_moves_work_to_the_fuller_subscription(self):
        self.save(SOL, OPUS)
        agent = FakeAgent("openai-codex", "gpt-6-sol")
        self.quota(openai_codex=80, anthropic=61)  # 19 points: still the cheapest
        self.assertEqual(self.say(agent, "t1", judged(5))["decision"].key, SOL)
        self.quota(openai_codex=80, anthropic=60)
        d = self.say(agent, "t2", judged(5))["decision"]
        self.assertEqual((d.key, d.tags), (OPUS, ["구독 균형"]))
        self.save(SOL, HAIKU)
        self.assertEqual(self.say(agent, "t3", judged(5))["decision"].key, SOL)  # haiku does not pass: no balancing

    def test_low_quota_provider_is_left_out(self):
        self.save(SOL, OPUS)
        self.quota(openai_codex=96, anthropic=90)
        self.assertEqual(self.say(FakeAgent("openai-codex", "gpt-6-sol"), "t1", judged(1))["decision"].key, OPUS)

    def test_fast_request_takes_the_fastest_passing_pair(self):
        self.save(HAIKU, SOL, OPUS)
        d = self.say(FakeAgent("anthropic", "claude-opus-5-5"), "t1", judged(1, fast=0.9), "빨리 해줘")["decision"]
        self.assertEqual((d.key, d.effort, d.tags), (OPUS, "xhigh", ["빠른 처리"]))

    def test_named_model_and_effort_run_the_turn(self):
        self.save(HAIKU, SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-haiku-5-5")
        d = self.say(agent, "t1", judged(1, named="run"), "이건 오퍼스 5.5 xhigh로 해줘")["decision"]
        self.assertEqual((d.key, d.effort, d.tags), (OPUS, "xhigh", ["직접 지정"]))
        d = self.say(agent, "t2", judged(5, named="run"), "하이쿠로 해줘")["decision"]  # below the bar: still the user's pick
        self.assertEqual((d.key, d.effort), (HAIKU, "xhigh"))
        d = self.say(agent, "t3", judged(1, named="run"), "effort high로 검토해줘")["decision"]
        self.assertEqual((d.effort, d.tags), ("high", ["effort 지정"]))
        d = self.say(agent, "t4", judged(1, named="mention"), "Opus가 뭐야?")["decision"]
        self.assertEqual(d.key, HAIKU)
        d = self.say(agent, "t5", judged(1, named="run", which="sol"), "Opus 말고 Sol로 해줘")["decision"]
        self.assertEqual(d.key, SOL)

    def test_model_is_told_when_the_named_choice_is_applied(self):
        self.save(HAIKU, OPUS)
        agent = FakeAgent("anthropic", "claude-haiku-5-5")
        with patch.object(plugin, "_find_agent", return_value=agent):
            for i, (named, text, told) in enumerate((("run", "Opus 5.5 high로 해줘", True), ("mention", "Opus가 뭐야?", False),
                                                     ("run", "소넷으로 해줘", False))):
                self.reply = judged(1, named=named)
                out = plugin.on_pre_llm_call(session_id="n1", turn_id=f"n{i}", user_message=text, platform="cli")
                self.assertEqual(bool(out), told, text)
                if told:
                    self.assertIn("claude-opus-5-5 at effort high", out["context"])

    def test_named_model_that_is_not_allowed_is_not_replaced_silently(self):
        self.save(HAIKU, OPUS)
        agent = FakeAgent("anthropic", "claude-haiku-5-5")
        for turn_id, text in (("t1", "소넷으로 해줘"), ("t2", "Opus 5.4로 해줘")):
            data = self.say(agent, turn_id, judged(1, named="run"), text)
            self.assertNotIn("decision", data)
            self.assertIn("허용 목록에 없어", data["error"])

    def test_model_named_for_delegation_reaches_the_task(self):
        self.save(HAIKU, SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-haiku-5-5")
        route = lambda **task: plugin._make_backend().route_task({"goal": "x", **task}, {"model": ""})
        with patch.object(plugin, "_parent_session_id", return_value="s1"):
            d = self.say(agent, "t1", judged(1, named="delegate"), "Opus 5.5 xhigh로 이 업무를 위임해줘")["decision"]
            self.assertEqual((d.key, d.tags), (HAIKU, ["위임 지정: opus 5.5 xhigh"]))  # the main turn follows the rule
            asked = len(self.asked)
            r = route()
            self.assertEqual((r["provider"] + "/" + r["model"], r["reasoning_effort"]), (OPUS, "xhigh"))
            r = route(decision_model=SOL, decision_effort="high")  # what the parent passes wins
            self.assertEqual((r["model"], r["reasoning_effort"]), ("gpt-6-sol", "high"))
            self.assertEqual(route(decision_model=OPUS)["reasoning_effort"], "xhigh")
            self.assertEqual(len(self.asked), asked)
            self.say(agent, "t2", judged(1, cont=0.9), "응 진행해")
            self.assertEqual(route()["model"], "claude-opus-5-5")  # still the same request
            self.say(agent, "t3", judged(1), "다른 일 하자")
            self.assertEqual(route()["model"], "claude-haiku-5-5")
            self.say(agent, "t4", judged(1, named="delegate"), "소넷한테 위임해줘")
            with self.assertRaises(RouteError):
                route()
            self.say(agent, "t5", judged(1, named="delegate"), "effort xhigh로 위임해줘")
            self.assertEqual((route()["model"], route()["reasoning_effort"]), ("claude-haiku-5-5", "xhigh"))
        with self.assertRaises(RouteError):
            route(decision_effort="max")

    def test_fast_request_also_speeds_up_its_delegated_tasks(self):
        self.save(HAIKU, SOL, OPUS)
        agent = FakeAgent("anthropic", "claude-haiku-5-5")
        route = lambda: plugin._make_backend().route_task({"goal": "x"}, {"model": ""})
        with patch.object(plugin, "_parent_session_id", return_value="s1"):
            self.say(agent, "t1", judged(1, fast=0.9), "빨리 위임해서 처리해줘")
            r = route()
            self.assertEqual((r["model"], r["reasoning_effort"]), ("claude-opus-5-5", "xhigh"))
            self.assertIn("빠른 처리", r["label"])
            self.say(agent, "t2", judged(1, cont=0.9), "응 진행해")
            self.assertEqual(route()["model"], "claude-opus-5-5")  # still the same request
            self.say(agent, "t3", judged(1), "다른 일 하자")
            self.assertEqual(route()["model"], "claude-haiku-5-5")

    def test_delegated_task_spares_the_emptier_subscription(self):
        self.save(SOL, OPUS)
        self.quota(openai_codex=80, anthropic=60)
        self.reply = judged(5)
        r = plugin._make_backend().route_task({"goal": "x"}, {"model": ""})
        self.assertEqual(r["model"], "claude-opus-5-5")
        self.assertIn("구독 균형", r["label"])

    def test_old_scores_are_flagged(self):
        import os
        self.save(HAIKU)
        old = time.time() - 9 * 86400
        os.utime(HOME / "decision-router" / "ab-scores.json", (old, old))
        with patch.object(plugin, "_fetch_ab", side_effect=ValueError("layout")):
            d = self.say(FakeAgent("anthropic", "claude-haiku-5-5"), "t1", judged(1))["decision"]
        self.assertEqual(d.tags, ["A/B 점수 9일 전"])


class BackendTest(Base):
    def test_code_picks_model_and_effort_from_the_judged_work(self):
        self.save(HAIKU, SOL)
        self.reply = judged(5)
        route = plugin._make_backend().route_task({"goal": "refactor", "context": "repo x", "index": 0},
                                                  {"model": "", "service_tier": "fast"})
        self.assertEqual((route["provider"], route["model"], route["reasoning_effort"]),
                         ("openai-codex", "gpt-6-sol", "low"))
        self.assertIn("기타 · 난이도 5 · 중요도 보통", route["label"])
        self.assertEqual(self.asked[0][0], {"prompt": "refactor", "context": "repo x"})
        self.assertEqual(set(self.asked[0][1]), {"category", "difficulty", "importance"})
        row = json.loads((HOME / "decision-router" / "usage.jsonl").read_text().splitlines()[-1])
        self.assertEqual((row["model"], row["effort"], row["category"], row["difficulty"]), (SOL, "low", "other", 5))

    def quota(self, **used):
        for p, pct in used.items():
            (HOME / "decision-router" / f"quota-{p.replace('_', '-')}.json").write_text(
                json.dumps({"windows": [{"label": "w", "used_percent": pct}]}))

    def route(self):
        return plugin._make_backend().route_task({"goal": "x"}, {"model": ""})

    def test_low_quota_provider_is_left_out(self):
        self.save(HAIKU, SOL)
        self.reply = judged(1)
        self.quota(anthropic=96, openai_codex=3)
        route = self.route()
        self.assertEqual(route["model"], "gpt-6-sol")
        self.assertIn("제외: anthropic", route["label"])

    def test_every_provider_low_keeps_all_candidates(self):
        self.save(HAIKU, SOL)
        self.reply = judged(1)
        self.quota(anthropic=96, openai_codex=97)
        route = self.route()
        self.assertEqual(route["model"], "claude-haiku-5-5")
        self.assertNotIn("제외", route["label"])

    def test_user_override_validated_and_api_failure_counts_as_hard_work(self):
        self.save(HAIKU, SOL)
        b = plugin._make_backend()
        self.assertEqual(b.route_task({"decision_model": HAIKU}, {})["model"], "claude-haiku-5-5")
        with self.assertRaises(RouteError):
            b.route_task({"decision_model": "openai/gpt-x"}, {})
        self.reply = api.DecisionError("missing_key")
        route = b.route_task({"goal": "x"}, {"model": "default-model", "service_tier": "fast"})
        self.assertEqual((route["model"], route["reasoning_effort"]), ("gpt-6-sol", "low"))
        self.assertIn("missing_key", route["label"])

    def test_models_without_scores_use_the_default_route_without_asking(self):
        self.save("anthropic/claude-mystery")
        route = plugin._make_backend().route_task({"goal": "x"}, {"model": "default-model", "service_tier": "fast"})
        self.assertEqual(route["model"], "default-model")
        self.assertNotIn("service_tier", route)
        self.assertIn("AA 점수 없음", route["label"])
        self.assertEqual(self.asked, [])

    def test_failed_cloud_model_is_left_out_of_the_retry(self):
        self.save(HAIKU, SOL)
        self.reply = judged(1)
        b, task = plugin._make_backend(), {"goal": "x"}
        with patch.object(plugin, "_parent_session_id", return_value="parent"):
            first = b.route_task(task, {"model": ""})
            self.assertEqual(first["model"], "claude-haiku-5-5")
            self.assertNotIn("fallback_providers", first)  # the configured cloud fallback stays
            attempt = first["label"].split("Route-ID ")[1]
            plugin._models({"action": "task_verify", "attempt_id": attempt, "passed": False}, session_id="parent")
            again = b.route_task({**task, "decision_retry_of": attempt, "decision_effort": "high"}, {"model": ""})
        self.assertEqual((again["model"], again["reasoning_effort"], again["fallback_providers"]), ("gpt-6-sol", "high", []))


class LocalTest(Base):
    LOCAL = "custom/glm-5.3-flash"

    def setUp(self):
        super().setUp()
        CONFIG["model_aliases"] = {"local-flash": {"model": "glm-5.3-flash", "provider": "custom",
                                                   "base_url": "http://127.0.0.1:8080/v1", "api_key": "x"}}
        sys.modules["hermes_cli.config"].load_config_readonly = lambda: CONFIG  # other test files swap the stub
        self.lock = HOME / "media-busy"
        self.lock.unlink(missing_ok=True)
        plugin._ctx = Ctx(local_alias="local-flash", local_media_lock=str(self.lock))
        self.slots = [{"is_processing": False, "n_ctx": 65536}]
        http = patch.object(plugin.urllib.request, "urlopen", side_effect=self.llama)
        self.open_url = http.start()
        self.addCleanup(http.stop)
        self.save(HAIKU, SOL)
        self.reply = judged(1)
        session = patch.object(plugin, "_parent_session_id", return_value="parent")
        session.start()
        self.addCleanup(session.stop)

    def llama(self, req, *, timeout):
        if isinstance(req, str):
            self.assertEqual(req, "http://127.0.0.1:8080/slots")
            return io.BytesIO(json.dumps(self.slots).encode())
        self.assertEqual(req.full_url, "http://127.0.0.1:8080/tokenize")
        words = json.loads(req.data)["content"].split()
        return io.BytesIO(json.dumps({"tokens": [0] * len(words)}).encode())

    def tearDown(self):
        super().tearDown()
        CONFIG.pop("model_aliases", None)

    def route(self, goal="write tests", context="Test command: t", default=None):
        return plugin._make_backend().route_task({"goal": goal, "context": context}, default or {"model": ""})

    def test_long_goal_and_context_skip_local(self):
        self.slots[0]["n_ctx"] = 8196
        r = self.route(context="a b c")
        self.assertEqual(r["model"], "claude-haiku-5-5")  # the next cheapest
        self.assertIn("문맥 한도 초과: 5 > 4 토큰", r["label"])
        self.assertFalse(plugin._lease_active())

    def test_excluded_flash_is_removed_from_runtime_fallback_chain(self):
        self.slots[0]["n_ctx"] = 8196
        cloud = {"provider": "anthropic", "model": "claude-haiku-5-5"}
        cfg = {"fallback_providers": [
            {"provider": "custom", "model": "glm-5.3-flash"},
            {"provider": "custom", "model": "other", "base_url": "http://127.0.0.1:8080/"},
            cloud,
        ]}
        route = self.route(context="a b c", default=cfg)
        self.assertEqual(route["fallback_providers"], [cloud])
        self.assertEqual(len(cfg["fallback_providers"]), 3)

    def test_media_lock_appearing_during_tokenization_blocks_manual_route(self):
        def late_media(req, *, timeout):
            if not isinstance(req, str):
                self.lock.touch()
            return self.llama(req, timeout=timeout)
        self.open_url.side_effect = late_media
        with self.assertRaisesRegex(RouteError, "미디어 작업 중"):
            self.route(goal="#sub:flash check")
        self.assertFalse(plugin._lease_active())

    def test_lease_claimed_during_tokenization_cannot_be_overwritten(self):
        def claim_after_count(req, *, timeout):
            answer = self.llama(req, timeout=timeout)
            if not isinstance(req, str):
                plugin._write_json(plugin._lease_path(), {"goal": "first", "ts": time.time(), "child": "c1"})
            return answer
        self.open_url.side_effect = claim_after_count
        route = self.route()
        self.assertEqual(route["provider"], "anthropic")
        self.assertIn("다른 위임 처리 중", route["label"])
        self.assertEqual(plugin._read_json(plugin._lease_path())["child"], "c1")

    def test_api_failure_never_uses_a_local_default_route(self):
        self.reply = api.DecisionError("missing_key")
        r = self.route(default={"provider": "custom", "model": self.LOCAL.split("/")[1]})
        self.assertEqual(r["provider"], "openai-codex")
        self.assertIn("missing_key", r["label"])
        self.assertFalse(plugin._lease_active())

    def test_local_tag_at_context_budget_runs_without_jev(self):
        self.slots[0]["n_ctx"] = 8196
        r = self.route(context="#sub:flash a")
        self.assertEqual(r["model"], self.LOCAL.split("/")[1])
        self.assertEqual(r["label"], "로컬(수동 #sub:flash)")
        self.assertEqual(self.asked, [])

    def test_local_tag_over_context_budget_is_refused_without_jev(self):
        self.slots[0]["n_ctx"] = 8196
        with self.assertRaisesRegex(RouteError, "문맥 한도 초과"):
            self.route(context="#sub:flash a b")
        self.assertEqual(self.asked, [])
        self.assertFalse(plugin._lease_active())

    def test_splash_local_route_uses_live_status_and_token_budget(self):
        state = {"ready": True, "transport": {"status_stale": False}, "active_requests": [],
                 "frontend": {"active": 0, "waiting": 0}, "maximum_context_tokens": 8196}

        def splash(req, *, timeout):
            if req == "http://127.0.0.1:8080/slots":
                raise plugin.urllib.error.HTTPError(req, 404, "", None, io.BytesIO())
            if req == "http://127.0.0.1:8080/status":
                return io.BytesIO(json.dumps(state).encode())
            return self.llama(req, timeout=timeout)

        self.open_url.side_effect = splash
        route = {"base_url": "http://127.0.0.1:8080/v1"}
        self.assertEqual(plugin._local_unavailable(route, {"goal": "a b c d"}), "")
        self.assertIn("문맥 한도 초과", plugin._local_unavailable(route, {"goal": "a b c d e"}))
        state["active_requests"] = [{"phase": "prefill"}]
        self.assertEqual(plugin._local_unavailable(route, {}), "다른 요청 처리 중")
        state["transport"]["status_stale"] = True
        self.assertEqual(plugin._local_unavailable(route, {}), "서버 응답 없음")

    def test_tokenizer_failure_excludes_local(self):
        self.open_url.side_effect = [io.BytesIO(json.dumps(self.slots).encode()), OSError("timeout")]
        r = self.route()
        self.assertEqual(r["provider"], "anthropic")
        self.assertIn("토큰 수 확인 실패", r["label"])

    def test_muse_inference_uses_connections_and_byte_count(self):
        def muse(req, *, timeout):
            url = req if isinstance(req, str) else req.full_url
            if url == "http://127.0.0.1:8080/v1/models":
                return io.BytesIO(json.dumps({"data": [{"id": "m", "context_length": 8196}]}).encode())
            raise plugin.urllib.error.HTTPError(url, 404, "", None, io.BytesIO())

        self.open_url.side_effect = muse
        route = {"base_url": "http://127.0.0.1:8080/v1"}
        done = plugin.subprocess.CompletedProcess
        with patch.object(plugin.subprocess, "run", return_value=done([], 1, "", "")) as lsof:
            self.assertEqual(plugin._local_unavailable(route, {"goal": "abc"}), "")  # 3 bytes + newline = 4
            self.assertIn("-iTCP:8080", lsof.call_args.args[0])
            self.assertIn("문맥 한도 초과", plugin._local_unavailable(route, {"goal": "abcd"}))
            lsof.return_value = done([], 0, "123\n", "")
            self.assertEqual(plugin._local_unavailable(route, {}), "다른 요청 처리 중")
            lsof.return_value = done([], 1, "", "lsof: error")
            self.assertEqual(plugin._local_unavailable(route, {}), "서버 응답 없음")

    def test_retired_local_tag_is_unknown(self):
        with self.assertRaisesRegex(RouteError, "허용 목록"):
            self.route(goal="write tests #sub:glm53")
        self.assertEqual(self.asked, [])

    def test_only_the_api_judges_difficulty(self):
        self.assertEqual(set(plugin._make_backend().task_parameters({})),
                         {"decision_model", "decision_effort", "decision_retry_of"})
        self.reply = judged(5)  # an old session may still send the removed tier: it changes nothing
        r = plugin._make_backend().route_task({"goal": "x", "decision_tier": "L"}, {"model": ""})
        self.assertEqual(r["provider"], "openai-codex")

    def test_easy_task_goes_local_and_holds_one_slot_until_stop(self):
        goal = "Implement the specified CSV summary through parser, report, CLI and tests."
        self.reply = judged(2)
        r = self.route(goal=goal, context="Files you may change: parser.py, report.py, cli.py, test_cli.py\n"
                                         "Interface: summary FILE --month YYYY-MM\n"
                                         "Test command: python3 -m unittest test_cli")
        self.assertEqual((r["provider"], r["model"], r["base_url"]), ("custom", "glm-5.3-flash",
                                                                      "http://127.0.0.1:8080/v1"))
        self.assertNotIn("reasoning_effort", r)  # the local server has one setting
        row = json.loads((HOME / "decision-router" / "usage.jsonl").read_text().splitlines()[-1])
        self.assertEqual((row["difficulty"], row["jev_ms"]), (2, 300))
        self.assertTrue(r["label"].startswith("로컬(기타 · 난이도 2 · 중요도 보통) · Route-ID "), r["label"])
        r2 = self.route(goal="second")  # lease taken by the first task, child not started yet
        self.assertEqual(r2["model"], "claude-haiku-5-5")
        self.assertIn("로컬 불가(다른 위임 처리 중)", r2["label"])
        plugin.on_subagent_start(child_goal=goal, child_session_id="c1")
        plugin.on_subagent_stop(child_session_id="other")
        self.assertTrue(plugin._lease_active())
        plugin.on_subagent_stop(child_session_id="c1")
        self.assertFalse(plugin._lease_active())

    def test_hard_or_risky_task_skips_local_without_probing_it(self):
        for reply, model in ((judged(5), "gpt-6-sol"), (judged(1, 2), "claude-haiku-5-5")):
            self.reply = reply
            r = self.route()
            self.assertEqual(r["model"], model)
            self.assertNotIn("로컬", r["label"])
        self.open_url.assert_not_called()

    def test_measured_weakness_of_the_local_model_moves_the_task_to_cloud(self):
        row = lambda name, effort, right: {"name": name, "effort": effort, "secs": dict.fromkeys(plugin.sel.CATEGORIES, 60),
                                           "levels": {c: [[right, 4]] + [[0, 0]] * 4 for c in plugin.sel.CATEGORIES}}
        plugin._ctx.settings["local_ab_name"] = "GLM Flash + DF"
        self.reply = judged(1, category="coding")
        for right, provider in ((3, "custom"), (2, "anthropic")):  # one more wrong answer is accepted, two are not
            (HOME / "decision-router" / "ab-scores.json").write_text(json.dumps(
                [row("Claude Haiku 5.5", "low", 4), row("GLM Flash + DF", "xhigh", right)]))
            self.assertEqual(self.route()["provider"], provider)
            plugin._lease_path().unlink(missing_ok=True)

    def test_named_effort_stays_on_cloud_models(self):
        r = plugin._make_backend().route_task({"goal": "x", "decision_effort": "high"}, {"model": ""})
        self.assertEqual((r["model"], r["reasoning_effort"]), ("claude-haiku-5-5", "high"))

    def test_local_done_records_status_and_written_files(self):
        self.route()
        plugin.on_subagent_start(child_goal="write tests", child_session_id="c9")
        hist = [{"tool_name": "write_file", "tool_input": {"targets": {"path": "a.py"}}},
                {"tool_name": "patch", "tool_input": {"targets": {"path": "b.py"}}},
                {"tool_name": "terminal", "tool_input": {"targets": {}}}]
        plugin.on_subagent_stop(child_session_id="c9", child_status="completed", duration_ms=61500,
                                tool_call_history=hist)
        row = [json.loads(l) for l in (HOME / "decision-router" / "usage.jsonl").read_text().splitlines()][-1]
        self.assertEqual((row["kind"], row["status"], row["secs"], row["files"]),
                         ("local_done", "completed", 62, ["a.py", "b.py"]))
        self.assertEqual(rep.summarize([row])["local_done"], {"completed": 1})

    def test_local_note_is_visible_in_options(self):
        plugin._ctx = Ctx(local_alias="local-flash", local_media_lock=str(self.lock), local_note="own test 27/27")
        options = json.loads(plugin._models({"action": "options"}))
        self.assertEqual(options["local_note"], "own test 27/27")
        self.assertNotIn(self.LOCAL, options["options"])

    def test_both_providers_low_sends_task_to_local_without_jev(self):
        self.quota(anthropic=96, openai_codex=97)
        r = self.route()
        self.assertEqual((r["provider"], r["model"]), ("custom", "glm-5.3-flash"))
        self.assertIn("잔량 부족", r["label"])
        self.assertEqual(self.asked, [])

    def test_only_one_provider_low_still_judges_the_task(self):
        self.quota(anthropic=96, openai_codex=3)
        self.reply = judged(5)
        self.assertEqual(self.route()["provider"], "openai-codex")
        self.assertEqual(len(self.asked), 1)

    def test_local_escalates_after_three_failures_or_one_without_test_command(self):
        backend = plugin._make_backend()
        for context, attempts, low in (("Test command: t", 3, False), ("no command", 1, False),
                                       ("Test command: t", 3, True)):
            with self.subTest(context=context, low=low):
                task = {"goal": f"goal {attempts} {low}", "context": context}
                for i in range(attempts):
                    route = backend.route_task(task, {"model": ""})
                    self.assertEqual(route["provider"], "custom")
                    task["decision_retry_of"] = attempt = route["label"].split("Route-ID ")[1]
                    plugin._models({"action": "task_verify", "attempt_id": attempt, "passed": False}, session_id="parent")
                    plugin.on_subagent_start(child_goal=task["goal"], child_session_id=str(i))
                    plugin.on_subagent_stop(child_session_id=str(i))
                if low:
                    self.quota(anthropic=96, openai_codex=97)
                route = backend.route_task(task, {"model": ""})
                self.assertEqual(route["provider"], "anthropic")
                self.assertIn(f"로컬 {attempts}회 실패", route["label"])

    def test_main_turn_quota_low_switches_to_local_and_back(self):
        self.quota(anthropic=96, openai_codex=97)
        agent = FakeAgent("anthropic", "claude-haiku-5-5")
        calls = []

        def switch(a, provider, model):
            calls.append((provider, model))
            if model == "local-flash":
                a.provider, a.model, a.base_url = "custom", "glm-5.3-flash", "http://127.0.0.1:8080/v1"
            else:
                a.provider, a.model, a.base_url = provider, model, ""
        with patch.object(plugin, "_switch_provider", switch):
            data = {"state": {"prompt": "hello"}}
            plugin._decide_turn(data, "s1", agent, "anthropic", "claude-haiku-5-5")
            self.assertEqual(calls, [("", "local-flash")])
            self.assertEqual((data["decision"].key, data["decision"].tags), ("custom/glm-5.3-flash", ["잔량 부족 → 로컬"]))
            self.assertEqual(self.asked, [])
            self.quota(anthropic=3, openai_codex=3)
            self.reply = judged(1, cont=0.9)
            data2 = {"state": {"prompt": "again"}}
            plugin._decide_turn(data2, "s1", agent, agent.provider, agent.model)
        self.assertEqual((agent.provider, agent.model), ("anthropic", "claude-haiku-5-5"))
        self.assertEqual(data2["decision"].key, "anthropic/claude-haiku-5-5")

    def test_three_reviewed_local_failures_escalate_and_failed_cloud_is_not_reused(self):
        backend = plugin._make_backend()
        task = {"goal": "write tests", "context": "Test command: t"}
        config = {"provider": "anthropic", "model": "claude-haiku-5-5",
                  "fallback_providers": [{"provider": "anthropic", "model": "claude-haiku-5-5"}]}
        with patch.object(plugin, "_parent_session_id", return_value="parent", create=True):
            for i in range(3):
                route = backend.route_task(task, config)
                self.assertEqual(route["provider"], "custom")
                attempt = route["label"].split("Route-ID ")[1]
                task["decision_retry_of"] = attempt
                with self.assertRaisesRegex(RouteError, "검증"):
                    backend.route_task(task, config)
                self.assertEqual(json.loads(plugin._models({"action": "task_verify", "attempt_id": attempt,
                                                            "passed": False}, session_id="parent"))["passed"], False)
                plugin.on_subagent_start(child_goal=task["goal"], child_session_id=str(i))
                plugin.on_subagent_stop(child_session_id=str(i))
            self.assertEqual(len(self.asked), 1)  # retries on local are not judged again
            route = backend.route_task(task, config)
            self.assertEqual(route["provider"], "anthropic")
            self.assertIn("로컬 3회 실패", route["label"])
            attempt = route["label"].split("Route-ID ")[1]
            self.assertIn("error", json.loads(plugin._models({"action": "task_verify", "attempt_id": attempt,
                                                              "passed": False}, session_id="another-session")))
            plugin._models({"action": "task_verify", "attempt_id": attempt, "passed": False}, session_id="parent")
            task["decision_retry_of"] = attempt
            self.reply = api.DecisionError("timeout")
            route = backend.route_task(task, config)
            self.assertEqual(route["provider"], "openai-codex")
            self.assertEqual(route["fallback_providers"], [])
            task["decision_retry_of"] = route["label"].split("Route-ID ")[1]
            plugin._models({"action": "task_verify", "attempt_id": task["decision_retry_of"], "passed": False},
                           session_id="parent")
            with self.assertRaisesRegex(RouteError, "후보"):
                backend.route_task(task, config)

    def test_recovery_quietly_preserves_retry_history_without_a_label(self):
        backend = plugin._make_backend()
        task = {"goal": "recover exact task", "context": "Test command: t"}
        cfg = {"provider": "anthropic", "model": "claude-haiku-5-5"}

        def lookup(session="parent"):
            return json.loads(plugin._models({"action": "task_attempts", "goal": task["goal"]},
                                             session_id=session))["attempts"]

        def verdict(**result):
            attempt = lookup()[0]["attempt_id"]
            task["decision_retry_of"] = attempt
            self.assertEqual(json.loads(plugin._models({"action": "task_verify", "attempt_id": attempt, **result},
                                                       session_id="parent"))["attempt_id"], attempt)

        for n in range(3):
            self.assertEqual(backend.route_task(task, cfg)["provider"], "custom")
            self.assertEqual(lookup()[0]["local_failures"], n)
            plugin._lease_path().unlink()
            verdict(passed=False)
            if n == 0:
                with patch.object(plugin, "_write_json", side_effect=OSError("read-only lease")):
                    with self.assertRaisesRegex(OSError, "read-only lease"):
                        backend.route_task(task, cfg)
                self.assertEqual(len(lookup()), 1)  # no reservation survives the lease failure
        with self.assertRaisesRegex(RouteError, "#sub:"):
            backend.route_task({**task, "context": "#sub:flash\nTest command: t"}, cfg)
        self.assertEqual(len(lookup()), 3)
        self.assertEqual(backend.route_task(task, cfg)["provider"], "anthropic")
        verdict(disposition="not_started")
        self.assertEqual(backend.route_task(task, cfg)["provider"], "anthropic")
        verdict(passed=False)
        self.assertEqual(backend.route_task(task, cfg)["provider"], "openai-codex")
        verdict(disposition="needs_input")
        self.assertEqual(backend.route_task({**task, "context": "Answer: blue"}, cfg)["provider"], "openai-codex")
        self.assertEqual(lookup()[0]["local_failures"], 3)
        self.assertEqual(lookup("unrelated"), [])

    def test_attempt_lock_is_exclusive_across_processes(self):
        code = "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=0).execute('BEGIN IMMEDIATE')"
        cmd = [sys.executable, "-c", code, str(plugin._home() / "attempt-lock.sqlite3")]
        with plugin._attempt_lock():
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("database is locked", result.stderr)
        subprocess.run(cmd, check=True, timeout=5)

    def test_local_requires_a_bound_session_to_track_retries(self):
        with patch.object(plugin, "_parent_session_id", return_value=""):
            route = self.route()
        self.assertEqual(route["provider"], "anthropic")
        self.assertIn("부모 세션 식별 불가", route["label"])
        self.open_url.assert_not_called()

    def test_parent_guidance_precedes_editing_and_skips_disabled_or_pinned_routes(self):
        with (patch.object(plugin, "_delegation_backend", return_value="decision"),
              patch.object(plugin, "_project_route", return_value=None) as project):
            info = {"session_id": "s1", "platform": "local"}
            text = plugin._parent_guidance(info)
            self.assertIn("수정하기 전에", text)
            self.assertIn("Ponytail", text)
            self.assertIn("Test command:", text)
            self.assertNotIn("decision_tier", text)
            self.assertEqual(plugin._parent_guidance({**info, "platform": "subagent"}), "")
            project.return_value = "local:other"
            self.assertEqual(plugin._parent_guidance(info), "")
        with patch.object(plugin, "_delegation_backend", return_value="default"):
            self.assertEqual(plugin._parent_guidance(info), "")

    def test_status_reports_seven_day_local_share_and_first_attempt_review(self):
        now = time.time()
        for row in (
            {"kind": "task", "local": "코딩 · 난이도 2 · 중요도 보통", "attempt_id": "a", "model": self.LOCAL},
            {"kind": "task", "tier": "L", "local": "L 등급", "attempt_id": "b", "model": self.LOCAL},
            {"kind": "task", "tier": "L", "local": "L 등급", "attempt_id": "c", "model": self.LOCAL},
            {"kind": "task", "tier": "L", "local": "L 등급", "attempt_id": "d", "retry_of": "b", "model": self.LOCAL},
            {"kind": "task", "attempt_id": "e", "model": "openai-codex/gpt-6-sol"},
            {"kind": "task", "local": "수동 #sub:flash", "model": self.LOCAL},  # the user's pick: no attempt to review
            {"kind": "task_verdict", "attempt_id": "a", "passed": True},
            {"kind": "task_verdict", "attempt_id": "b", "passed": False},
            {"kind": "task_verdict", "attempt_id": "d", "passed": True},
            {"kind": "task", "tier": "L", "model": self.LOCAL, "ts": now - 8 * 86400},
        ):
            plugin._log({"ts": now - 2 * 86400, **row})
        output = plugin.router_command()
        self.assertIn("최근 7일 위임 시도 6건 · 로컬 5/6 (83%)", output)
        self.assertIn("로컬 첫 시도 검증 합격 1/2 (50%) · 미검증 1건", output)
        self.assertNotIn("순서 미확인", output)
        self.assertIn("로컬 첫 시도 검증 합격 1/2 (50%)", plugin.router_command("report 7d"))

    def test_busy_or_down_or_media_falls_back_to_frontier(self):
        for setup, reason in ((lambda: self.slots[0].update(is_processing=True), "다른 요청 처리 중"),
                              (lambda: setattr(self.open_url, "side_effect", OSError("down")), "서버 응답 없음"),
                              (lambda: self.lock.write_text("x"), "미디어 작업 중")):
            setup()
            r = self.route()
            self.assertEqual(r["provider"], "anthropic")
            self.assertIn(reason, r["label"])

    def test_not_configured_is_unchanged(self):
        plugin._ctx = Ctx()
        r = self.route()
        self.assertEqual(r["provider"], "anthropic")
        self.assertNotIn("로컬", r["label"])

    def test_sub_local_tag_refused_when_busy_never_moved(self):
        self.slots[0]["is_processing"] = True
        with self.assertRaisesRegex(RouteError, "다른 요청 처리 중"):
            self.route(goal="#sub:flash do it")
        self.assertEqual(self.asked, [])

    quota = BackendTest.quota

class QuotaTest(Base):
    def test_main_turn_call_does_not_hide_subagent_quota(self):
        seen = {"anthropic": {"windows": [{"label": "Current week", "used_percent": 9}]},
                "openai-codex": {"windows": [{"label": "Weekly", "used_percent": 3}]}}
        plugin._usage_one = lambda provider: seen[provider]
        plugin._usage(["openai-codex"])  # warm GPT quota
        plugin._usage(["anthropic"])  # main turn asks for one provider
        got = plugin._usage(["anthropic", "openai-codex"], block=False)  # subagent route, never waits
        self.assertIn("97% 남음", plugin.router.quota_text(got["openai-codex"]))

    def test_provider_in_cooldown_is_empty_until_it_reopens(self):
        self.save(HAIKU, SOL)
        self.reply = judged(5, 1)  # only sol passes
        cooling = {"openai-codex"}
        pools = types.SimpleNamespace(load_pool=lambda p: types.SimpleNamespace(
            has_credentials=lambda: p != "custom", has_available=lambda: p not in cooling and p != "custom"))
        route = lambda: plugin._make_backend().route_task({"goal": "x"}, {"model": ""})
        with patch.dict(sys.modules, {"agent.credential_pool": pools}):
            for cached in (None, {"windows": [{"label": "Weekly", "used_percent": 60}]}):  # failed or outdated reading
                plugin._write_json(HOME / "decision-router" / "quota-openai-codex.json", cached)
                r = route()
                self.assertEqual(r["model"], "claude-haiku-5-5")
                self.assertIn("제외: openai-codex", r["label"])
            cooling.clear()
            self.assertEqual(route()["model"], "gpt-6-sol")
            self.assertIsNone(plugin._usage(["custom"])["custom"])  # no login at all: unknown, not empty
        with patch.dict(sys.modules, {"agent.credential_pool": None}):  # Hermes moved the module: the reading stays
            self.assertEqual(plugin._usage(["openai-codex"])["openai-codex"], cached)


class TagTest(Base):
    """'#name' on the main turn and '#sub:name' in a delegated task pick the model without Jev."""

    def setUp(self):
        super().setUp()
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        self._switch_provider = plugin._switch_provider
        plugin._switch_provider = lambda agent, provider, model: None  # no live agent in tests

    def tearDown(self):
        super().tearDown()
        plugin._switch_provider = self._switch_provider

    def test_main_tag_resolves_allowed_model_and_ignores_hashtags(self):
        self.assertEqual(plugin._manual_main("#gpt-6-sol 설계 검토"), (SOL, "", "gpt-6-sol"))
        self.assertEqual(plugin._manual_main("#gpt-6-sol@xhigh 설계 검토"), (SOL, "xhigh", "gpt-6-sol"))
        self.assertIsNone(plugin._manual_main("이슈 #12 확인"))  # unknown name: an ordinary hashtag
        self.assertIsNone(plugin._manual_main("see /docs#gpt-6-sol"))  # inside a path/URL: not a tag

    def test_main_tag_decides_without_asking_jev(self):
        agent = types.SimpleNamespace(provider="anthropic", model="claude-haiku-5-5")
        data = {"state": {}, "manual": (SOL, "high", "gpt-6-sol")}
        plugin._decide_turn(data, "tag-s1", agent, "anthropic", "claude-haiku-5-5")
        self.assertEqual(self.asked, [])
        self.assertEqual((data["decision"].key, data["decision"].effort), (SOL, "high"))
        self.assertIn("수동 #gpt-6-sol", data["decision"].line())

    def test_main_local_tag_runs_locally_or_says_why_not(self):
        plugin._ctx = Ctx(local_alias="local-flash")
        self.assertIsNone(plugin._manual_main("#glm53 확인"))
        agent = types.SimpleNamespace(provider="anthropic", model="claude-haiku-5-5", base_url="")
        manual = plugin._manual_main("#flash 확인")
        self.assertEqual(manual, ("local", "", "flash"))
        route = {"model": "flash", "base_url": "http://127.0.0.1:8080/v1", "provider": "custom"}

        def switch(a, provider, model):
            a.provider, a.model, a.base_url = "custom", "flash", "http://127.0.0.1:8080/v1"
        with patch.object(plugin, "_local_route", return_value=route), patch.object(plugin, "_switch_provider", switch):
            data = {"state": {"prompt": "x"}, "manual": manual}
            with patch.object(plugin, "_local_unavailable", return_value="다른 요청 처리 중"):
                plugin._decide_turn(data, "tag-s2", agent, "", "")
            self.assertNotIn("decision", data)
            self.assertIn("다른 요청 처리 중", data["error"])
            data = {"state": {"prompt": "x"}, "manual": manual}
            with patch.object(plugin, "_local_unavailable", return_value=""):
                plugin._decide_turn(data, "tag-s2", agent, "", "")
        self.assertEqual((data["decision"].key, data["provider"]), ("custom/flash", "custom"))
        self.assertEqual(self.asked, [])

    def test_sub_tag_cloud_model_skips_jev(self):
        r = plugin._make_backend().route_task({"goal": "write tests #sub:claude-haiku-5-5"}, {"model": ""})
        self.assertEqual((r["provider"], r["model"]), ("anthropic", "claude-haiku-5-5"))
        r = plugin._make_backend().route_task({"goal": "write tests #sub:gpt-6-sol@high"}, {"model": ""})
        self.assertEqual((r["model"], r["reasoning_effort"]), ("gpt-6-sol", "high"))
        self.assertEqual(self.asked, [])

    def test_sub_tag_unknown_name_is_refused(self):
        with self.assertRaises(Exception) as cm:
            plugin._make_backend().route_task({"goal": "x #sub:nope"}, {"model": ""})
        self.assertIn("허용 목록", str(cm.exception))


class ReportTest(unittest.TestCase):
    def test_warm_cache_baseline_and_switch_cost(self):
        rows = [
            {"kind": "turn", "session": "s", "call": 1, "applied": "haiku", "p_run": [1, 5], "p_base": [5, 25],
             "prompt_tokens": 1_000_000, "cache_read": 0, "completion_tokens": 0, "jev_tokens": 1000, "jev_ms": 300},
            {"kind": "turn", "session": "s", "call": 2, "applied": "haiku", "p_run": [1, 5], "p_base": [5, 25],
             "prompt_tokens": 1_000_000, "cache_read": 1_000_000, "completion_tokens": 0},
            {"kind": "task", "model": "a/m", "jev_tokens": 0},
            {"kind": "turn", "session": "s", "call": 1, "applied": None},
        ]
        s = rep.summarize(rows)
        self.assertAlmostEqual(s["actual"], 1.0 + 0.1)
        self.assertAlmostEqual(s["baseline"], 5.0 + 0.5)
        self.assertEqual((s["turns"], s["tasks"], s["unrouted"], s["down"][0]), (1, 1, 1, 2))
        self.assertIn("절감", rep.render(s, "24h"))


class SwitchCostTest(unittest.TestCase):
    def test_switch_loses_cache_and_cache_write_costs_more(self):
        rows = [
            {"kind": "turn", "session": "x", "call": 1, "applied": "claude-opus-5-5", "provider": "anthropic",
             "from": None, "p_run": [5, 25], "p_base": [5, 25], "prompt_tokens": 1_000_000, "cache_read": 0,
             "completion_tokens": 0},
            {"kind": "turn", "session": "x", "call": 1, "applied": "gpt-6.2-sol", "provider": "openai-codex",
             "from": "anthropic/claude-opus-5-5", "p_run": [2, 10], "p_base": [5, 25],
             "prompt_tokens": 1_001_000, "cache_read": 0, "completion_tokens": 0},
        ]
        s = rep.summarize(rows)
        self.assertEqual(s["switch_turns"], 1)
        # cold on gpt: 1,001,000 tokens at input price; with the 1M warm prefix the same call would cost 0.202
        self.assertAlmostEqual(s["switch_loss"], 2.002 - 0.202)
        same = rep.summarize([dict(rows[1], applied="claude-opus-5-5", provider="anthropic")])
        self.assertEqual(same["switch_turns"], 0)
        written = rep.summarize([{"kind": "turn", "session": "y", "call": 1, "applied": "claude-opus-5-5",
                                  "provider": "anthropic", "from": "anthropic/claude-opus-5-5", "p_run": [5, 25],
                                  "p_base": [5, 25], "prompt_tokens": 1_000_000, "cache_read": 0,
                                  "cache_write": 1_000_000, "completion_tokens": 0}])
        self.assertAlmostEqual(written["actual"], 6.25)  # 5 x 1.25


class PickModelsTest(Base):
    """`/router model` and the save tool: cloud list plus the local (custom endpoint) model."""
    ALIAS = {"model": "/m/qwen4.gguf", "provider": "custom", "base_url": "http://127.0.0.1:8081/v1"}

    def setUp(self):
        super().setUp()
        CONFIG["model_aliases"] = {"local-qwen4": self.ALIAS, "opus": {"model": "claude-opus-5", "provider": "anthropic"}}
        sys.modules["hermes_cli.config"].load_config_readonly = lambda: CONFIG
        self._available = plugin._available
        plugin._available = lambda: {"anthropic": ["claude-haiku-5-5", "claude-opus-5-5"], "nous": ["x"]}
        self.save("anthropic/claude-haiku-5-5", "gone/old")
        self.menus = []

    def tearDown(self):
        super().tearDown()
        plugin._available = self._available
        CONFIG.pop("model_aliases", None)

    def run_cmd(self, *picks):
        script = iter(picks)

        def ask(question, choices):
            self.menus.append((question, choices))
            return next(script, None)
        plugin._ctx = Ctx(local_alias="")
        plugin._ctx.ask_choice = ask
        return plugin.router_command("model")

    def test_only_custom_endpoint_aliases_are_local_choices(self):
        self.assertEqual(list(plugin._local_aliases()), ["local-qwen4"])

    def test_toggle_model_pick_local_and_save(self):
        out = self.run_cmd("anthropic", "claude-opus-5-5", "__back__", "__local__", "local-qwen4", "__save__")
        keys = [plugin.router.key(c) for c in plugin.router.load(plugin._config_path())]
        self.assertEqual(sorted(keys), ["anthropic/claude-haiku-5-5", "anthropic/claude-opus-5-5"])  # gone/old dropped
        self.assertEqual(plugin._ctx.settings["local_alias"], "local-qwen4")
        self.assertIn("저장됨: 허용 2개 · 로컬 local-qwen4", out)
        self.assertIn("1개는 제외", out)
        labels = [c["label"] for c in self.menus[1][1]]  # the model menu marks the saved haiku
        self.assertEqual(labels[:2], ["✓ claude-haiku-5-5", "  claude-opus-5-5"])

    def test_cancel_or_no_asker_changes_nothing(self):
        before = plugin._config_path().read_text()
        self.assertIn("변경하지 않았습니다", self.run_cmd("__cancel__"))
        self.assertIn("변경하지 않았습니다", self.run_cmd())  # no answer: surface cannot ask
        self.assertEqual(plugin._config_path().read_text(), before)

    def test_desktop_local_session_skips_the_picker(self):
        plugin._ctx = Ctx(local_alias="")
        plugin._ctx.ask_choice = lambda *a: self.fail("Desktop must not be asked")
        self.assertEqual(plugin.router_command("model", platform="local"), plugin.PICK_IN_CHAT)

    def test_save_rejects_unknown_local_alias_and_keeps_list(self):
        before = plugin._config_path().read_text()
        out = json.loads(plugin._models({"action": "save", "local_alias": "opus",
                                         "candidates": [{"provider": "anthropic", "model": "claude-opus-5-5"}]}))
        self.assertEqual(out["error"], "not saved")
        self.assertEqual(plugin._config_path().read_text(), before)
        plugin._ctx = Ctx(local_alias="local-qwen4")
        ok = json.loads(plugin._models({"action": "save", "local_alias": "",
                                        "candidates": [{"provider": "anthropic", "model": "claude-opus-5-5"}]}))
        self.assertEqual((ok["saved"], ok["local_alias"]), (1, ""))

    def test_save_refreshes_aa_only_for_new_unscored_models(self):
        calls = []
        qwen = {"slug": plugin.router.aa_slug(self.ALIAS["model"], "max"), "evaluations": {}}
        orig = plugin._fetch_aa
        plugin._fetch_aa = lambda: calls.append(1) or AA + [qwen]
        try:
            # opus is new but already cached; the local qwen4 is new and missing -> one refetch
            out = json.loads(plugin._models({"action": "save", "local_alias": "local-qwen4", "candidates": [
                {"provider": "anthropic", "model": "claude-opus-5-5"}]}))
            self.assertEqual(len(calls), 1)
            self.assertIn("1/1", out["aa"])
            cache = json.loads((plugin._home() / "aa-cache.json").read_text())
            self.assertIn(qwen["slug"], {r["slug"] for r in cache})
            plugin._ctx = Ctx(local_alias="local-qwen4")
            again = json.loads(plugin._models({"action": "save", "candidates": [  # nothing new -> no fetch
                {"provider": "anthropic", "model": "claude-opus-5-5"}]}))
            self.assertEqual((len(calls), "aa" in again), (1, False))
            plugin._fetch_aa = lambda: (_ for _ in ()).throw(RuntimeError("net down"))
            bad = json.loads(plugin._models({"action": "save", "candidates": [  # unknown to AA, fetch fails
                {"provider": "nous", "model": "x"}, {"provider": "anthropic", "model": "claude-opus-5-5"}]}))
            self.assertEqual(bad["saved"], 2)  # the save stands
            self.assertIn("갱신 실패(net down): x", bad["aa"])
        finally:
            plugin._fetch_aa = orig


if __name__ == "__main__":
    unittest.main()
