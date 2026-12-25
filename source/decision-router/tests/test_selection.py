import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_pkg = types.ModuleType("sel_pkg")
_pkg.__path__ = [str(ROOT)]
sys.modules["sel_pkg"] = _pkg
sel = importlib.import_module("sel_pkg.selection")

OVERALL = """## 모델별 점수표

| 순\u2060위 | 구\u2060성 | 추론 강도 | 코딩<br>2 | 추론<br>1 | 요약<br>1 | 분류<br>1 | 전체<br>5 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 🥇 | GPT\u20116.2 Sol | high | 1 (+1) | 1 | 1 | 1 | **4** (+1) |
| 2 | Glimmer + DF | xhigh | 1 | 1 | 1 | 0 | **3** |
""" + "".join(f"""
## {name} 순위

| 순위 | 구성 | 엔진 | 통과 | 소요시간 |
| --- | --- | --- | --- | --- |
| 1 | GPT\u20116.2 Sol (high) | OpenAI | **1** | {time} |
| 2 | Glimmer + DF | llama.cpp | **1** | 1시간 2분 |
""" for name, time in (("코딩", "8\u2060분"), ("추론", "1분"), ("요약", "50초"), ("분류", "2분")))
QUESTIONS = """<summary><b>L1 · 하</b></summary>

| ID | 영\u2060역 | 문항 | Sol high | Glimmer |
| --- | --- | --- | --- | --- |
| L1-01 | 코\u2060딩 | a | ❌ | ✅ |
| L1-02 | 추론 | b | ✅ | ✅ |
| L1-03 | 요약 | c | ✅ | ✅ |

| ID | 영역 | 문항 | Sol high | Glimmer |
| --- | --- | --- | --- | --- |
| L5-01 | 코딩 | d | ✅ | ❌ |
| L5-02 | 분류 | e | ✅ | ❌ |
"""
FAILURES = """<summary><b>GPT\u20116.2 Sol (high)</b> · OpenAI · 1문항</summary>

| 문항 | 영역 | 유형 | 원인 |
| --- | --- | --- | --- |
| L1-01 | 코딩 | 형식 오류 | x |
"""


class ParseTest(unittest.TestCase):
    def test_reads_levels_times_and_counts_format_errors_as_right(self):
        sol, local = sel.parse_ab(OVERALL, QUESTIONS, FAILURES)
        self.assertEqual((sol["name"], sol["effort"], sol["levels"]["coding"]),
                         ("GPT-6.2 Sol", "high", [[1, 1], [0, 0], [0, 0], [0, 0], [1, 1]]))
        self.assertEqual(sol["secs"], {"coding": 480, "reasoning": 60, "summary": 50, "classification": 120})
        self.assertEqual((local["levels"]["coding"][4], local["secs"]["coding"]), ([0, 1], 3720))

    def test_changed_layout_raises_instead_of_swapping_models(self):
        with self.assertRaises(ValueError):  # question columns in another order than the score table
            sel.parse_ab(OVERALL, QUESTIONS.replace("| ❌ | ✅ |", "| ✅ | ❌ |"), FAILURES)
        with self.assertRaises(ValueError):
            sel.parse_ab(OVERALL.replace("모델별 점수표", "점수"), QUESTIONS, FAILURES)


def fact(index, cost, secs=1, wrong=0):
    return {"index": index, "cost": cost, "secs": secs, "wrong": wrong}


class ChooseTest(unittest.TestCase):
    TABLE = {("a/weak", "low"): fact(30, 1, secs=9), ("b/mid", "low"): fact(75, 2, secs=5, wrong=2),
             ("b/mid", "high"): fact(80, 3, secs=7, wrong=1), ("a/top", "low"): fact(100, 9, secs=1)}

    def test_gates_then_cheapest_or_fastest(self):
        self.assertEqual(sel.choose(self.TABLE, 1)[0], ("a/weak", "low"))
        self.assertEqual(sel.choose(self.TABLE, 5), [("b/mid", "high"), ("a/top", "low")])  # mid@low: 2 more wrong
        self.assertEqual(sel.choose(self.TABLE, 5, fast=True)[0], ("a/top", "low"))
        self.assertEqual(sel.choose(self.TABLE, 6), [("a/top", "low")])

    def test_limits_do_not_lower_the_bar(self):
        only = lambda key: lambda p: p[0] == key
        self.assertEqual(sel.choose(self.TABLE, 6, only("b/mid")), [("b/mid", "high")])  # none passes: the strongest
        self.assertEqual(sel.choose(self.TABLE, 1, only("nope")), [])

    def test_unmeasured_pair_is_used_only_when_no_measured_one_passes(self):
        table = {("a/new", "low"): fact(100, 1, wrong=None), ("b/old", "low"): fact(80, 5)}
        self.assertEqual(sel.choose(table, 5), [("b/old", "low")])
        self.assertEqual(sel.choose(table, 6), [("a/new", "low")])

    def test_need(self):
        self.assertEqual([sel.need(d, i) for d, i in ((1, 0), (3, 1), (5, 1), (1, 2), (5, 2))], [1, 3, 5, 4, 6])

    def test_facts_use_the_category_and_only_questions_up_to_the_difficulty(self):
        aa = {"gpt-6-2-sol-high": {"evaluations": {"artificial_analysis_intelligence_index": 50,
                                                   "artificial_analysis_engineering_index": 60},
                                   "artificial_analysis_intelligence_index_cost": {"cost_per_task": {"total_cost": 0.5}},
                                   "performance_v3": {"mean_output_tokens_per_second": 50,
                                                      "mean_time_to_first_answer_token_seconds": 2}}}
        ab = [{"name": "GPT-6.2 Sol", "effort": "high", "secs": dict.fromkeys(sel.CATEGORIES, 10),
               "levels": {c: [[1, 1], [0, 0], [0, 0], [0, 0], [3, 4]] for c in sel.CATEGORIES}}]
        cands = [{"provider": "openai-codex", "model": "gpt-6.2-sol"}, {"provider": "x", "model": "no-scores"}]
        k = ("openai-codex/gpt-6.2-sol", "high")
        self.assertEqual(sel.facts(cands, aa, ab, "coding", 4), {k: fact(60, 0.5, 2, 0)})
        self.assertEqual(sel.facts(cands, aa, ab, "reasoning", 5), {k: fact(50, 0.5, 2, 1)})
        self.assertEqual(sel.facts(cands, aa, ab, "other", 5), {k: fact(50, 0.5, 12, None)})

    def test_local_model_is_free_and_judged_by_its_own_test_row(self):
        aa = {"muse-glimmer-1-5": {"evaluations": {"artificial_analysis_intelligence_index": 31,
                                                   "artificial_analysis_engineering_index": 28},
                                   "artificial_analysis_intelligence_index_cost": {"cost_per_task": {"total_cost": 0.4}},
                                   "performance_v3": {"mean_output_tokens_per_second": 200}}}
        row = lambda name, right: {"name": name, "effort": "xhigh", "secs": dict.fromkeys(sel.CATEGORIES, 500),
                                   "levels": {c: [[1, 1], [0, 0], [0, 0], [0, 0], [right, 4]] for c in sel.CATEGORIES}}
        ab = [row("Muse Glimmer 1.5", 0), row("Muse Glimmer 1.5 + DFlash", 2)]
        name = "Muse Glimmer 1.5 + DFlash"
        self.assertEqual(sel.local_fact("Muse-Glimmer-1.5", aa, ab, name, "coding", 5), fact(28, 0, 100, 2))
        self.assertEqual(sel.local_fact("Muse-Glimmer-1.5", aa, ab, name, "coding", 4), fact(28, 0, 100, 0))
        # AA's speed is a cloud host's, not this machine's
        self.assertEqual(sel.local_fact("Muse-Glimmer-1.5", aa, ab, name, "other", 5), fact(31, 0, float("inf"), None))
        self.assertIsNone(sel.local_fact("unknown", aa, ab, name, "coding", 1))

    def test_balance_keeps_the_order_and_never_empties_the_list(self):
        u = lambda week: {"windows": [{"label": "Weekly", "used_percent": week}]}
        ranked = [("a/x", "low"), ("custom/l", ""), ("b/y", "low")]
        usage = {"a": u(90), "b": u(60)}
        self.assertEqual(sel.balance(ranked, {"a", "b"}, usage), ranked[1:])
        self.assertEqual(sel.balance(ranked[:1], {"a", "b"}, usage), ranked[:1])

    def test_spared_provider_by_weekly_quota_only(self):
        u = lambda week, session=0: {"windows": [{"label": "Session", "used_percent": session},
                                                 {"label": "Weekly", "used_percent": week}]}
        self.assertEqual(sel.spared({"a", "b"}, {"a": u(90), "b": u(70)}), {"a"})
        self.assertEqual(sel.spared({"a", "b"}, {"a": u(89), "b": u(70, session=99)}), set())
        self.assertEqual(sel.spared({"a", "b"}, {"a": u(90), "b": None}), set())


if __name__ == "__main__":
    unittest.main()
