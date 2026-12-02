import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(tempfile.mkdtemp())
ENV = {"TYPESAFE_API_KEY": "apikey_secret"}
CONFIG = {"agent": {"reasoning_effort": "medium"}}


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

_spec = importlib.util.spec_from_file_location("jevr_pkg2", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
plugin = importlib.util.module_from_spec(_spec)
sys.modules["jevr_pkg2"] = plugin
_spec.loader.exec_module(plugin)
jev, pol, rep = plugin.jevmod, plugin.pol, plugin.rep

AA = [{"slug": s, "evaluations": {"artificial_analysis_intelligence_index": v},
       "pricing": {"price_1m_input_tokens": pin, "price_1m_output_tokens": pout}}
      for s, v, pin, pout in [("claude-haiku-5-5-medium", 30, 1, 5), ("claude-sonnet-5-medium", 45, 2, 10),
                              ("claude-opus-5-5-medium", 55, 5, 25), ("gpt-6-sol-medium", 50, 2, 10)]]


class Ctx:
    def __init__(self, **settings):
        self.settings = {"enabled": True, **settings}

    def get_config(self, k, default=None):
        return self.settings.get(k, default)

    def set_config(self, k, v):
        self.settings[k] = v


def answers(probs, effort=1.0, cont=0.0, stakes=0.0):
    return {"model": {"type": "choice", "probabilities": probs},
            "effort": {"type": "score", "score": effort, "probabilities": {}},
            "continuation": {"type": "noul", "noul": cont}, "stakes": {"type": "noul", "noul": stakes}}


class Base(unittest.TestCase):
    def setUp(self):
        for f in HOME.glob("jev-router/*"):
            f.unlink()
        (HOME / "jev-router").mkdir(exist_ok=True)
        (HOME / "jev-router" / "aa-cache.json").write_text(json.dumps(AA))
        plugin._ctx = Ctx()
        # module-level stubs can be replaced by other test files at discover time; pin what routing reads
        plugin._home, plugin._env, plugin._effort = (lambda: HOME / "jev-router"), ENV.get, (lambda: "medium")
        plugin._usage_one = lambda provider: None  # no real `hermes usage` calls in tests
        plugin._turn.clear()
        plugin._session.clear()
        self.asked = []
        self.reply = None
        self._ask = jev.ask

        def fake_ask(state, questions, **kw):
            self.asked.append((state, questions, kw))
            if isinstance(self.reply, Exception):
                raise self.reply
            return jev.JevResult(answers=self.reply, usage={"input_tokens": 100}, ms=300)
        jev.ask = fake_ask

    def tearDown(self):
        jev.ask = self._ask

    def save(self, *keys):
        plugin.router.save(plugin._config_path(), [dict(zip(("provider", "model"), k.split("/", 1))) for k in keys])


class JevTransportTest(unittest.TestCase):
    def test_key_sent_as_bearer_and_errors_sanitized(self):
        seen = {}

        def fetch(url, body, headers, timeout):
            seen.update(url=url, headers=headers)
            return 200, json.dumps({"model": "jev-1", "answers": {"s": {"type": "noul", "noul": 0.2}}}).encode()
        q = {"s": {"type": "noul", "instructions": "x"}}
        r = jev.ask({"prompt": "hi"}, q, key="k1", fetch=fetch)
        self.assertEqual(seen["headers"]["Authorization"], "Bearer k1")
        self.assertTrue(seen["url"].startswith("https://"))
        self.assertEqual(r.answers["s"]["noul"], 0.2)
        with self.assertRaises(jev.JevError) as e:
            jev.ask({}, q, key="k1", fetch=lambda *a: (401, b"secret body"))
        self.assertEqual(e.exception.reason(), "http_error 401")
        with self.assertRaises(jev.JevError):
            jev.ask({}, q, key="", fetch=fetch)


class PolicyTest(unittest.TestCase):
    L = ["a/weak", "a/mid", "a/strong"]

    def test_steps_down_only_with_mass_and_holds_on_continuation(self):
        d = pol.decide(answers({"a/weak": 0.7, "a/mid": 0.2, "a/strong": 0.1}), self.L, current=2)
        self.assertEqual(d.key, "a/weak")
        d = pol.decide(answers({"a/weak": 0.7, "a/mid": 0.2, "a/strong": 0.1}, cont=0.9), self.L, current=2)
        self.assertEqual((d.key, d.tags), ("a/strong", ["이어감"]))

    def test_stakes_never_steps_down_and_raises_effort(self):
        d = pol.decide(answers({"a/weak": 0.9, "a/mid": 0.1}, effort=0, stakes=0.9), self.L, current=1)
        self.assertEqual((d.key, d.effort), ("a/mid", "medium"))
        self.assertIn("위험", d.tags)

    def test_steps_up_with_half_mass(self):
        d = pol.decide(answers({"a/weak": 0.3, "a/mid": 0.2, "a/strong": 0.5}, effort=3), self.L, current=0)
        self.assertEqual((d.key, d.effort), ("a/strong", "xhigh"))

    def test_step_down_must_repay_cache_rewrite(self):
        prices = {"a/weak": [1, 5], "a/mid": [2, 10], "a/strong": [5, 25]}
        # mid saves 0.3/turn x 5 turns = 1.5 < rewrite 2.5 at a 1M prefix: stay on strong
        d = pol.decide(answers({"a/mid": 0.9, "a/weak": 0.05}), self.L, current=2, prices=prices, prefix=1_000_000)
        self.assertEqual((d.key, d.tags), ("a/strong", ["전환비용 유지", "유지(Jev:mid)"]))
        # weak saves 0.4/turn x 5 = 2.0 >= rewrite 1.25: switch
        d = pol.decide(answers({"a/weak": 0.9}), self.L, current=2, prices=prices, prefix=1_000_000)
        self.assertEqual(d.key, "a/weak")
        # without prices or prefix (first turn) the gate is off
        self.assertEqual(pol.decide(answers({"a/mid": 0.9, "a/weak": 0.05}), self.L, current=2).key, "a/mid")

    def test_step_up_not_blocked_by_cost(self):
        prices = {"a/weak": [1, 5], "a/mid": [2, 10], "a/strong": [5, 25]}
        d = pol.decide(answers({"a/strong": 0.9}), self.L, current=0, prices=prices, prefix=10_000_000)
        self.assertEqual(d.key, "a/strong")

    def test_pick_task(self):
        p = pol.pick_task(answers({"a/weak": 0.1, "a/mid": 0.6, "a/strong": 0.3}, effort=2), self.L)
        self.assertEqual((p["choice"], p["runner_up"], p["effort"]), ("a/mid", "a/strong", "high"))


class MainTurnTest(Base):
    def turn(self, text="build me a parser", provider="anthropic", model="claude-opus-5-5", request=None):
        plugin.on_pre_llm_call(session_id="s1", turn_id="t1", user_message=text, platform="desktop")
        req = request or {"model": model, "max_tokens": 128000, "thinking": {"type": "adaptive"}}
        return plugin.on_llm_request(turn_id="t1", session_id="s1", provider=provider, model=model, request=req,
                                     api_call_count=1, api_mode="anthropic_messages")

    def test_swaps_model_and_effort_within_session_provider(self):
        self.save("anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5", "openai-codex/gpt-6-sol")
        self.reply = answers({"anthropic/claude-haiku-5-5": 0.8, "anthropic/claude-sonnet-5": 0.15,
                              "anthropic/claude-opus-5-5": 0.05}, effort=0)
        out = self.turn()
        state, questions, kw = self.asked[0]
        self.assertEqual(list(questions["model"]["criteria"]),  # session provider only, weakest -> strongest
                         ["anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5", "anthropic/claude-opus-5-5"])
        self.assertEqual(kw["key"], "apikey_secret")
        self.assertEqual(state["prompt"], "build me a parser")
        req = out["request"]
        self.assertEqual(req["model"], "claude-haiku-5-5")
        self.assertNotIn("thinking", req)  # haiku: no thinking
        self.assertLessEqual(req["max_tokens"], 64000)
        # tool-loop call of the same turn reuses the decision without asking Jev again
        again = plugin.on_llm_request(turn_id="t1", session_id="s1", provider="anthropic", api_call_count=2,
                                      request={"model": "claude-opus-5-5"})
        self.assertEqual((again["request"]["model"], len(self.asked)), ("claude-haiku-5-5", 1))
        plugin.on_post_api_request(turn_id="t1", session_id="s1", provider="anthropic", api_call_count=1,
                                   response_model="claude-haiku-5-5",
                                   usage={"prompt_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 100})
        head = plugin.on_transform_llm_output(turn_id="t1", response_text="hello")
        self.assertTrue(head.startswith("⚙️ claude-haiku-5-5") and head.endswith("hello"))
        self.assertIsNone(plugin.on_transform_llm_output(turn_id="t1", response_text=head))  # once per turn
        log = (HOME / "jev-router" / "usage.jsonl").read_text()
        row = json.loads(log.splitlines()[0])
        self.assertEqual((row["applied"], row["p_run"], row["p_base"]), ("claude-haiku-5-5", [1, 5], [5, 25]))
        self.assertNotIn("apikey_secret", log)

    def test_adaptive_effort_on_non_haiku(self):
        self.save("anthropic/claude-sonnet-5")
        self.reply = answers({"anthropic/claude-sonnet-5": 0.9}, effort=2)
        req = self.turn()["request"]
        self.assertEqual((req["model"], req["output_config"]["effort"]), ("claude-sonnet-5", "high"))

    def test_codex_effort(self):
        self.save("openai-codex/gpt-6-sol")
        (HOME / "jev-router" / "aa-cache.json").write_text(json.dumps(
            AA + [{"slug": "gpt-6-astra-medium", "evaluations": {"artificial_analysis_intelligence_index": 60}}]))
        self.reply = answers({"openai-codex/gpt-6-sol": 0.9}, effort=0)
        req = self.turn(provider="openai-codex", model="gpt-6-astra", request={"model": "gpt-6-astra"})["request"]
        self.assertEqual((req["model"], req["reasoning"]["effort"]), ("gpt-6-sol", "low"))

    def test_fails_open(self):
        self.save("anthropic/claude-haiku-5-5")
        self.reply = jev.JevError("timeout_or_transport")
        self.assertIsNone(self.turn())
        self.assertIn("timeout_or_transport", plugin.on_transform_llm_output(turn_id="t1", response_text="x"))

    def test_skips_without_aa_score_or_when_disabled(self):
        self.save("anthropic/claude-mystery")
        self.reply = answers({})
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
    def _collect_pre_llm_call_context(self, agent, text, turn_id):  # name of the Hermes frame the plugin looks for
        plugin.on_pre_llm_call(session_id="s1", turn_id=turn_id, user_message=text, platform="desktop")

    def test_switches_provider_before_request_and_keeps_baseline(self):
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        self.reply = answers({"openai-codex/gpt-6-sol": 0.9, "anthropic/claude-opus-5-5": 0.1}, effort=0)
        self._collect_pre_llm_call_context(agent, "build me a parser", "t1")
        self.assertEqual(list(self.asked[0][1]["model"]["criteria"]),  # every allowed provider, weakest -> strongest
                         ["anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol", "anthropic/claude-opus-5-5"])
        self.assertEqual(agent.switched, [("openai-codex", "gpt-6-sol", "codex_responses")])
        out = plugin.on_llm_request(turn_id="t1", session_id="s1", provider="openai-codex", model="gpt-6-sol",
                                    request={"model": "gpt-6-sol"}, api_call_count=1, api_mode="codex_responses")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning"]["effort"]), ("gpt-6-sol", "low"))
        self.assertEqual(len(self.asked), 1)  # the middleware reuses the pre_llm_call decision
        self.assertEqual(plugin._turn["t1"]["p_base"], [5, 25])  # cost baseline stays the session's own model
        # next turn starts on the switched agent: same baseline, hysteresis from gpt-6-sol, back to anthropic
        self.reply = answers({"anthropic/claude-opus-5-5": 0.9, "openai-codex/gpt-6-sol": 0.1})
        self._collect_pre_llm_call_context(agent, "now review the architecture", "t2")
        self.assertEqual(agent.switched[-1][:2], ("anthropic", "claude-opus-5-5"))
        self.assertEqual(plugin._session["s1"]["base"], "anthropic/claude-opus-5-5")
        self.assertEqual(plugin._turn["t2"]["from_key"], "openai-codex/gpt-6-sol")  # the model that ran last turn

    def test_from_key_is_last_model_run_when_agent_not_moved(self):
        self.save("anthropic/claude-haiku-5-5", "anthropic/claude-opus-5-5")
        agent = FakeAgent("anthropic", "claude-opus-5-5")  # same provider: the agent object keeps opus
        self.reply = answers({"anthropic/claude-haiku-5-5": 0.9})
        self._collect_pre_llm_call_context(agent, "x", "t1")
        self._collect_pre_llm_call_context(agent, "y", "t2")
        self.assertEqual(plugin._turn["t1"]["from_key"], "anthropic/claude-opus-5-5")
        self.assertEqual(plugin._turn["t2"]["from_key"], "anthropic/claude-haiku-5-5")

    def test_failed_switch_leaves_turn_on_live_model(self):
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        agent = FakeAgent("anthropic", "claude-opus-5-5")
        agent.switch_model = lambda **kw: (_ for _ in ()).throw(ValueError("no base_url"))
        self.reply = answers({"openai-codex/gpt-6-sol": 0.9})
        self._collect_pre_llm_call_context(agent, "x", "t1")
        self.assertNotIn("decision", plugin._turn["t1"])
        self.assertIn("provider 전환 실패", plugin._turn["t1"]["error"])
        self.assertIsNone(plugin.on_llm_request(turn_id="t1", session_id="s1", provider="anthropic",
                                                request={"model": "claude-opus-5-5"}))


class BackendTest(Base):
    def test_routes_task_with_effort_across_providers(self):
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        self.reply = answers({"anthropic/claude-haiku-5-5": 0.2, "openai-codex/gpt-6-sol": 0.8}, effort=2)
        route = plugin._make_backend().route_task({"goal": "refactor", "context": "repo x", "index": 0},
                                                  {"model": "", "service_tier": "fast"})
        self.assertEqual((route["provider"], route["model"], route["reasoning_effort"]),
                         ("openai-codex", "gpt-6-sol", "high"))
        self.assertIn("80%", route["label"])
        self.assertEqual(self.asked[0][0], {"task": "refactor", "context": "repo x"})

    def quota(self, **used):
        for p, pct in used.items():
            (HOME / "jev-router" / f"quota-{p.replace('_', '-')}.json").write_text(
                json.dumps({"windows": [{"label": "w", "used_percent": pct}]}))

    def route(self):
        return plugin._make_backend().route_task({"goal": "x"}, {"model": ""})

    def test_low_quota_provider_not_offered_to_jev(self):
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        self.reply = answers({"openai-codex/gpt-6-sol": 1.0})
        self.quota(anthropic=85, openai_codex=3)
        route = self.route()
        self.assertEqual(list(self.asked[0][1]["model"]["criteria"]), ["openai-codex/gpt-6-sol"])
        self.assertIn("제외: anthropic", route["label"])

    def test_every_provider_low_leaves_choice_to_jev(self):
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        self.reply = answers({"anthropic/claude-haiku-5-5": 0.9, "openai-codex/gpt-6-sol": 0.1})
        self.quota(anthropic=85, openai_codex=95)
        route = self.route()
        self.assertEqual(len(self.asked[0][1]["model"]["criteria"]), 2)
        self.assertEqual(route["model"], "claude-haiku-5-5")
        self.assertNotIn("제외", route["label"])

    def test_user_override_validated_and_failure_falls_back(self):
        self.save("anthropic/claude-haiku-5-5")
        b = plugin._make_backend()
        self.assertEqual(b.route_task({"jev_model": "anthropic/claude-haiku-5-5"}, {})["model"], "claude-haiku-5-5")
        with self.assertRaises(RouteError):
            b.route_task({"jev_model": "openai/gpt-x"}, {})
        self.reply = jev.JevError("missing_key")
        route = b.route_task({"goal": "x"}, {"model": "default-model", "service_tier": "fast"})
        self.assertEqual(route["model"], "default-model")
        self.assertNotIn("service_tier", route)
        self.assertIn("missing_key", route["label"])


class LocalTest(Base):
    LOCAL = "custom/glm-5.3-flash"

    def setUp(self):
        super().setUp()
        CONFIG["model_aliases"] = {"local-glm": {"model": "glm-5.3-flash", "provider": "custom",
                                                 "base_url": "http://127.0.0.1:8080/v1", "api_key": "x"}}
        sys.modules["hermes_cli.config"].load_config_readonly = lambda: CONFIG  # other test files swap the stub
        self.lock = HOME / "media-busy"
        self.lock.unlink(missing_ok=True)
        plugin._ctx = Ctx(local_alias="local-glm", local_media_lock=str(self.lock))
        self.slots = [{"is_processing": False}]
        plugin._slots = lambda base: self.slots
        self.save("anthropic/claude-haiku-5-5", "openai-codex/gpt-6-sol")
        self._switch = plugin._switch

    def tearDown(self):
        super().tearDown()
        CONFIG.pop("model_aliases", None)
        plugin._switch = self._switch

    def two_models(self, loaded="flash", rc=0, idle=1800.0):
        """settings.local_models with a fake llm-switch.sh: records calls, 'status' prints the loaded target."""
        plugin._ctx = Ctx(local_alias="local-glm", local_media_lock=str(self.lock), local_switch="/x/llm-switch.sh",
                          local_idle_revert_s=idle, local_models={"flash": {"model": "glm-5.3-flash", "note": "빠름"},
                                                                  "glm53": {"model": "glm-5.3", "note": "고품질"}})
        self.loaded, self.switched = loaded, []

        def fake(target, timeout=0):
            self.switched.append(target)
            if target == "status":
                return 0, self.loaded
            if rc == 0:
                self.loaded = target
            return rc, "OK" if rc == 0 else "refused: media guard"
        plugin._switch = fake

    def test_jev_picks_unloaded_local_model_switches_then_runs_it(self):
        self.two_models("flash")
        self.reply = answers({"custom/glm-5.3": 0.8, "custom/glm-5.3-flash": 0.2})
        r = self.route()
        crit = self.asked[0][1]["model"]["criteria"]
        self.assertIn("교체 필요", crit["custom/glm-5.3"])
        self.assertIn("지금 적재됨", crit["custom/glm-5.3-flash"])
        self.assertIn("빠름", crit["custom/glm-5.3-flash"])
        self.assertEqual((r["provider"], r["model"]), ("custom", "glm-5.3"))
        self.assertEqual(self.switched, ["status", "glm53"])
        self.assertTrue(r["label"].startswith("로컬(jev 80% · 교체"))
        self.assertTrue(plugin._lease_active())

    def test_loaded_local_model_needs_no_switch(self):
        self.two_models("glm53")
        self.reply = answers({"custom/glm-5.3": 0.9})
        self.assertEqual(self.route()["model"], "glm-5.3")
        self.assertEqual(self.switched, ["status"])

    def test_switch_failure_falls_back_to_default_route(self):
        self.two_models("flash", rc=75)
        self.reply = answers({"custom/glm-5.3": 0.8})
        r = plugin._make_backend().route_task({"goal": "x"}, {"model": "default-model"})
        self.assertEqual(r["model"], "default-model")
        self.assertIn("교체 실패(refused: media guard) → 기본 경로", r["label"])
        self.assertFalse(r["label"].startswith("로컬"))  # the parent must not treat it as a local run
        self.assertFalse(plugin._lease_active())

    def test_tier_l_uses_loaded_model_and_idle_revert_goes_back_to_default(self):
        self.two_models("glm53", idle=0.05)
        r = self.route("L")
        self.assertEqual((r["model"], self.switched, self.asked), ("glm-5.3", ["status"], []))
        plugin.on_subagent_start(child_goal="write tests", child_session_id="c1")
        plugin.on_subagent_stop(child_session_id="c1")
        time.sleep(0.3)
        self.assertEqual(self.switched[-1], "flash")

    def test_idle_revert_waits_for_idle_time_and_lease(self):
        self.two_models("glm53")
        plugin._local_stop_ts = time.time()
        plugin._revert_idle()
        self.assertEqual(self.switched, [])  # a later task ended less than local_idle_revert_s ago
        plugin._local_stop_ts = time.time() - 4000
        plugin._write_json(plugin._lease_path(), {"goal": "y", "ts": time.time(), "child": "c2"})
        plugin._revert_idle()
        self.assertEqual(self.switched, [])  # a local task is running
        plugin._lease_path().unlink()
        plugin._revert_idle()
        self.assertEqual(self.switched, ["flash"])

    def route(self, tier=None, goal="write tests"):
        task = {"goal": goal, **({"jev_tier": tier} if tier else {})}
        return plugin._make_backend().route_task(task, {"model": ""})

    def test_tier_l_goes_local_and_holds_one_slot_until_stop(self):
        r = self.route("L")
        self.assertEqual((r["provider"], r["model"], r["base_url"]), ("custom", "glm-5.3-flash",
                                                                      "http://127.0.0.1:8080/v1"))
        self.assertEqual(self.asked, [])  # no Jev call
        self.reply = answers({"anthropic/claude-haiku-5-5": 0.9, "openai-codex/gpt-6-sol": 0.1})
        r2 = self.route("L", goal="second")  # lease taken by the first task, child not started yet
        self.assertEqual(r2["model"], "claude-haiku-5-5")
        self.assertIn("로컬 불가(다른 위임 처리 중)", r2["label"])
        self.assertNotIn(self.LOCAL, self.asked[0][1]["model"]["criteria"])
        plugin.on_subagent_start(child_goal="write tests", child_session_id="c1")
        plugin.on_subagent_stop(child_session_id="other")
        self.assertTrue(plugin._lease_active())
        plugin.on_subagent_stop(child_session_id="c1")
        self.assertFalse(plugin._lease_active())

    def test_tier_f_never_local_even_when_quota_low(self):
        self.quota(anthropic=90, openai_codex=95)
        self.reply = answers({"anthropic/claude-haiku-5-5": 1.0})
        r = self.route("F")
        self.assertEqual(r["provider"], "anthropic")
        self.assertIn("F 등급", r["label"])
        self.assertNotIn(self.LOCAL, self.asked[0][1]["model"]["criteria"])

    def test_no_tier_jev_decides_with_local_offered(self):
        self.reply = answers({self.LOCAL: 0.7, "openai-codex/gpt-6-sol": 0.3})
        r = self.route()
        self.assertIn(self.LOCAL, self.asked[0][1]["model"]["criteria"])
        self.assertEqual(r["provider"], "custom")
        self.assertTrue(r["label"].startswith("로컬(jev 70%"))

    def test_low_quota_on_every_provider_goes_local_without_jev(self):
        self.quota(anthropic=90, openai_codex=95)
        r = self.route()
        self.assertEqual((r["provider"], self.asked), ("custom", []))
        self.assertIn("구독 잔량 부족", r["label"])

    def test_busy_or_down_or_media_falls_back_to_frontier(self):
        self.reply = answers({"openai-codex/gpt-6-sol": 1.0})
        for setup, reason in ((lambda: self.slots.__setitem__(0, {"is_processing": True}), "다른 요청 처리 중"),
                              (lambda: setattr(plugin, "_slots", lambda b: 1 / 0), "서버 응답 없음"),
                              (lambda: self.lock.write_text("x"), "미디어 작업 중")):
            setup()
            r = self.route("L")
            self.assertEqual(r["provider"], "openai-codex")
            self.assertIn(reason, r["label"])

    def test_not_configured_is_unchanged(self):
        plugin._ctx = Ctx()
        self.reply = answers({"openai-codex/gpt-6-sol": 1.0})
        self.assertEqual(self.route("L")["provider"], "openai-codex")
        self.assertNotIn(self.LOCAL, self.asked[0][1]["model"]["criteria"])

    def route_goal(self, goal):
        return plugin._make_backend().route_task({"goal": goal}, {"model": ""})

    def test_sub_local_tag_switches_when_not_loaded(self):
        self.two_models("flash")
        r = self.route_goal("write tests #sub:glm53")
        self.assertEqual((r["model"], self.switched), ("glm-5.3", ["status", "glm53"]))
        self.assertTrue(r["label"].startswith("로컬(수동 #sub:glm53 · 교체"))
        self.assertEqual(self.asked, [])  # Jev is not asked

    def test_sub_local_tag_refused_when_busy_never_moved(self):
        self.two_models("flash")
        self.slots[0] = {"is_processing": True}
        with self.assertRaises(Exception) as cm:
            self.route_goal("#sub:glm53 do it")
        self.assertIn("다른 요청 처리 중", str(cm.exception))
        self.assertEqual(self.switched, [])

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
        self.assertEqual(plugin._manual_main("#gpt-6-sol 설계 검토"), "openai-codex/gpt-6-sol")
        self.assertIsNone(plugin._manual_main("이슈 #12 확인"))  # unknown name: an ordinary hashtag
        self.assertIsNone(plugin._manual_main("see /docs#gpt-6-sol"))  # inside a path/URL: not a tag

    def test_main_tag_decides_without_asking_jev(self):
        agent = types.SimpleNamespace(provider="anthropic", model="claude-haiku-5-5")
        data = {"state": {}, "manual": "openai-codex/gpt-6-sol"}
        plugin._decide_turn(data, "tag-s1", agent, "anthropic", "claude-haiku-5-5")
        self.assertEqual(self.asked, [])
        self.assertEqual(data["decision"].key, "openai-codex/gpt-6-sol")
        self.assertIn("수동 #gpt-6-sol", data["decision"].line())

    def test_main_local_tag_is_refused_with_reason(self):
        agent = types.SimpleNamespace(provider="anthropic", model="claude-haiku-5-5")
        data = {"state": {}, "manual": "local:glm53"}
        plugin._decide_turn(data, "tag-s2", agent, "anthropic", "claude-haiku-5-5")
        self.assertNotIn("decision", data)
        self.assertIn("지원하지 않습니다", data["error"])

    def test_sub_tag_cloud_model_skips_jev(self):
        r = plugin._make_backend().route_task({"goal": "write tests #sub:claude-haiku-5-5"}, {"model": ""})
        self.assertEqual((r["provider"], r["model"]), ("anthropic", "claude-haiku-5-5"))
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


if __name__ == "__main__":
    unittest.main()
