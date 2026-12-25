import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("router", Path(__file__).resolve().parents[1] / "router.py")
router = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(router)

AA = {
    "claude-opus-5-5-medium": {"name": "Claude Opus 5.5 (Medium)", "evaluations": {
        "artificial_analysis_intelligence_index": 51.2, "artificial_analysis_coding_index": None,
        "artificial_analysis_engineering_index": 53.7}, "pricing": {"price_1m_input_tokens": 4, "price_1m_output_tokens": 20}},
    "gpt-6-1-sol-medium": {"name": "GPT-6.1 Sol (Medium)", "evaluations": {
        "artificial_analysis_intelligence_index": 47.8}, "pricing": {}},
}
USAGE = {"anthropic": {"windows": [{"label": "Current session", "used_percent": 68.0},
                                   {"label": "Current week", "used_percent": 13.0}]},
         "openai-codex": {"unavailable_reason": "x"}}


def ab_row(name, effort, missed=0):
    """Two questions per category (L1, L5); ``missed`` reasoning answers were wrong."""
    levels = {c: [[1, 1], [0, 0], [0, 0], [0, 0], [1, 1]] for c in ("coding", "reasoning", "summary", "classification")}
    levels["reasoning"] = [[int(missed < 2), 1], [0, 0], [0, 0], [0, 0], [int(missed < 1), 1]]
    return {"name": name, "effort": effort, "levels": levels, "secs": dict.fromkeys(levels, 60)}


class RouterTest(unittest.TestCase):
    def test_has_test_command(self):
        for text in ("Test command: pytest -q", "goal\n테스트 명령: python3 -m unittest", "x. test command:make t"):
            self.assertTrue(router.has_test_command(text), text)
        for text in ("", None, "write tests", "Test command:", "test command:   \n", "Test command:\nno tests exist"):
            self.assertFalse(router.has_test_command(text), text)

    def test_aa_slug(self):
        self.assertEqual(router.aa_slug("gpt-6.1-sol", "medium"), "gpt-6-1-sol-medium")
        self.assertEqual(router.aa_slug("anthropic/claude-opus-5.5", "max"), "claude-opus-5-5")
        self.assertEqual(router.aa_slug("gpt-6-sol-900k", "xhigh"), "gpt-6-sol-xhigh")
        self.assertEqual(router.aa_slug("claude-haiku-5-5", "weird"), "claude-haiku-5-5-medium")
        self.assertEqual(router.aa_slug("/m/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf", "max"),
                         "qwen4-35b-a3b")
        self.assertEqual(router.aa_slug("GLM-5-Flash-UD-Q8_K_XL.gguf", "max"), "glm-5-flash")

    def test_options_lines(self):
        cands = [{"provider": "anthropic", "model": "claude-opus-5-5"}, {"provider": "openai-codex", "model": "gpt-6.1-sol"},
                 {"provider": "copilot", "model": "unknown-x"}]
        o = router.options(cands, AA, USAGE, "medium")
        self.assertEqual(list(o), ["anthropic/claude-opus-5-5", "openai-codex/gpt-6.1-sol", "copilot/unknown-x"])
        self.assertIn("AA[Claude Opus 5.5] effort low/medium/high/xhigh별 종합 -/51.2/-/-, 엔지니어링 -/53.7/-/- "
                      "| $4/$20/Mtok", o["anthropic/claude-opus-5-5"])
        self.assertNotIn("코딩", o["anthropic/claude-opus-5-5"])  # null scores are omitted
        self.assertIn("Current session 32% 남음, Current week 87% 남음", o["anthropic/claude-opus-5-5"])
        self.assertIn("잔량 정보 없음", o["openai-codex/gpt-6.1-sol"])
        self.assertTrue(o["copilot/unknown-x"].startswith("벤치마크 없음"))

    def test_low_quota_provider_dropped_unless_all_low(self):
        def u(*used):
            return {"windows": [{"label": "w", "used_percent": x} for x in used]}
        c = {"a/x": {"provider": "a", "model": "x"}, "b/y": {"provider": "b", "model": "y"}}
        self.assertEqual(list(router.drop_low_quota(c, {"a": u(96, 10), "b": u(50)})), ["b/y"])  # 4% left -> low
        self.assertEqual(list(router.drop_low_quota(c, {"a": u(95), "b": u(50)})), ["a/x", "b/y"])  # 5% is not low
        self.assertEqual(list(router.drop_low_quota(c, {"a": u(96), "b": u(97)})), ["a/x", "b/y"])  # both low: Jev decides
        self.assertEqual(list(router.drop_low_quota(c, {"a": u(99), "b": None})), ["b/y"])  # unknown is not low
        self.assertEqual(list(router.drop_low_quota(c, {})), ["a/x", "b/y"])

    def test_extra_scores_merge(self):
        extra = {"claude-opus-5-5-medium": {"Terminal-Bench 4.0": "53%", "NewEval": "7"},
                 "only-site-medium": {"SciCode": "50%"}}
        cands = [{"provider": "anthropic", "model": "claude-opus-5-5"}, {"provider": "x", "model": "only-site"}]
        o = router.options(cands, AA, USAGE, "medium", extra)
        self.assertIn("엔지니어링 -/53.7/-/-, TB4(에이전트코딩) -/53/-/-, NewEval -/7/-/- | $4/$20/Mtok",
                      o["anthropic/claude-opus-5-5"])
        self.assertTrue(o["x/only-site"].startswith("AA[site] effort low/medium/high/xhigh별 SciCode(코딩) -/50/-/-"))
        self.assertEqual(router.options(cands[:1], AA, USAGE, "medium"),
                         {"anthropic/claude-opus-5-5": router.options(cands[:1], AA, USAGE, "medium", {})["anthropic/claude-opus-5-5"]})

    def test_options_list_every_effort_in_order(self):
        aa = {"m-low": {"name": "M (Low)", "evaluations": {"artificial_analysis_intelligence_index": 30}},
              "m-xhigh": {"name": "M (Xhigh)", "evaluations": {"artificial_analysis_intelligence_index": 59,
                                                              "artificial_analysis_legal_index": 50}}}
        extra = {"m-high": {"FrontierCode-AA 2.0": "45.0%"}}
        o = router.options([{"provider": "p", "model": "m"}], aa, {}, "xhigh", extra)["p/m"]
        self.assertTrue(o.startswith("AA[M] effort low/medium/high/xhigh별 종합 30/-/-/59, 법률 -/-/-/50, "
                                     "FrontierCode(코딩) -/-/45.0/-"), o)
        self.assertNotIn("%", o.split("|")[0])

    def test_validate(self):
        avail = {"a": ["m1"], "b": ["m2"]}
        self.assertEqual(router.validate([{"provider": "a", "model": "m1"}], avail), [])
        self.assertEqual(len(router.validate([{"provider": "x", "model": "m"}, {"provider": "a", "model": "zz"}], avail)), 2)
        self.assertEqual(router.validate([], avail), ["candidates is empty"])

    def test_load_drops_legacy_tiers(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "candidates.json"
            self.assertEqual(router.load(p), [])
            router.save(p, [{"provider": "a", "model": "m", "tier": 2, "tasks": ["coding"]}])
            self.assertEqual(router.load(p), [{"provider": "a", "model": "m"}])

    def test_render_widget(self):
        html = router.render_widget("<script>const D = __DATA__;</script>", {"p": ["</script><b>"]}, [], "msg",
                                    {"effort": "medium"})
        self.assertNotIn("__DATA__", html)
        self.assertEqual(html.count("</script>"), 1)  # model id cannot close the script tag
        data = json.loads(html[len("<script>const D = "):-len(";</script>")].replace("<\\/", "</"))
        self.assertEqual(data["facts"], {"effort": "medium"})

    def test_price(self):
        self.assertEqual(router.price("claude-opus-5.5", AA, "medium"), [4, 20])
        self.assertIsNone(router.price("gpt-6.1-sol", AA, "medium"))

    def test_ab_text_orders_efforts_and_matches_by_slug(self):
        rows = [ab_row("Claude Opus 5.6", "high"), ab_row("Claude Opus 5.6", "medium", missed=1),
                ab_row("Muse Glimmer 1.5", "xhigh", missed=2), ab_row("Muse Glimmer 1.5 + DFlash", "high")]
        self.assertEqual(router.ab_text("claude-opus-5-6", rows),
                         "실측 정답률(우선) medium 7/8(코딩 2/2, 추론 1/2); high 8/8(코딩 2/2, 추론 2/2)")
        self.assertEqual(router.ab_text("Muse-Glimmer-1.5", rows), "실측 정답률(우선) xhigh 6/8(코딩 2/2, 추론 0/2)")
        self.assertEqual(router.ab_text("unknown", rows), "")
        self.assertEqual(router.ab_text("anything", rows, name="Muse Glimmer 1.5 + DFlash"),
                         "실측 정답률(우선) high 8/8(코딩 2/2, 추론 2/2)")

    def test_find_named(self):
        keys = ["anthropic/claude-opus-5-6", "openai-codex/gpt-6.2-sol", "openai-codex/gpt-6.1-terra"]
        for text, models, effort in (
                ("Opus 5.6 xhigh로 위임해줘", {"opus 5.6": keys[0]}, "xhigh"),
                ("오퍼스 5.6 하이로 해줘", {"opus 5.6": keys[0]}, "high"),
                ("GPT-6.2 Sol medium으로 고쳐줘", {"sol 6.2": keys[1]}, "medium"),
                ("claude-opus-5-6으로", {"opus 5.6": keys[0]}, ""),
                ("Opus max로", {"opus": keys[0]}, "xhigh"),
                ("Opus 5.5로 해줘", {"opus 5.5": None}, ""),
                ("하이쿠로 해줘", {"haiku": None}, ""),
                ("글리머로 돌려줘", {"glimmer": "local"}, ""),
                ("effort xhigh로 깊게", {}, "xhigh"),
                ("테라바이트 단위로, 테라폼 코드, 솔직히 하이라이트만 max(a, b)", {}, "")):
            self.assertEqual(router.find_named(text, keys, "local-glimmer"), {"models": models, "effort": effort}, text)
        self.assertEqual(router.find_named("로컬로 해줘", keys), {"models": {"local": None}, "effort": ""})

    def test_options_with_ab_and_local_option(self):
        ab = [ab_row("Claude Opus 5.6", "high")]
        aa = {"claude-opus-5-6-medium": {"name": "Claude Opus 5.6 (Medium)", "evaluations": {
            "artificial_analysis_intelligence_index": 55}, "pricing": {"price_1m_input_tokens": 5, "price_1m_output_tokens": 25}}}
        o = router.options([{"provider": "anthropic", "model": "claude-opus-5.6"},
                            {"provider": "x", "model": "unknown-x"}], aa, USAGE, "medium", ab=ab)
        self.assertTrue(o["anthropic/claude-opus-5.6"].startswith(
            "실측 정답률(우선) high 8/8(코딩 2/2, 추론 2/2) | 보조 AA[Claude Opus 5.6]"), o["anthropic/claude-opus-5.6"])
        self.assertTrue(o["x/unknown-x"].startswith("실측 없음 | 벤치마크 없음 | 잔량 정보 없음"), o["x/unknown-x"])
        local = router.local_option("claude-opus-5.6", {"claude-opus-5-6": aa["claude-opus-5-6-medium"]}, {}, ab)
        self.assertIn("실측 정답률(우선) high 8/8", local)
        self.assertNotIn("$5/$25", local)  # pricing removed
        self.assertTrue(local.endswith("로컬: 비용 없음, 구독 소모 없음"), local)

    def test_all_low(self):
        def u(*used):
            return {"windows": [{"label": "w", "used_percent": x} for x in used]}
        self.assertTrue(router.all_low(["a", "b"], {"a": u(96), "b": u(97)}))
        self.assertFalse(router.all_low(["a", "b"], {"a": u(96), "b": u(50)}))
        self.assertFalse(router.all_low(["a", "b"], {"a": u(96), "b": None}))
        self.assertFalse(router.all_low(["a", "b"], {"a": u(95), "b": u(97)}))  # 5% is not low
        self.assertFalse(router.all_low([], {"a": u(96)}))


if __name__ == "__main__":
    unittest.main()
