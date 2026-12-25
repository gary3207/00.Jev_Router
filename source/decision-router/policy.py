"""Decision API questions and what is read from the answers. Pure code: no network, no Hermes.

Main turns: the API judges the work (category, difficulty, importance, ...) and selection.py picks the model.
Subagents still let the API pick from option lines. The continuation question and the switch-cost rule are adapted from
okjpg/jev-hermes-router policy.py (MIT, Copyright (c) 2026 Bruno Okamoto).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

EFFORTS = ("low", "medium", "high", "xhigh")
CONT_HOLD = 0.50     # continuation >= 0.50 -> keep the model and effort unless the turn needs a stronger one
CAP_CHARS = 2000
CACHE_READ_RATIO = 0.1    # same as report.py: cache read at 10% of input
CACHE_WRITE_RATIO = 1.25  # same as report.py: cache write at 125% of input
SWITCH_HORIZON = 5        # shortcut: turns a new model is expected to stay; a step-down must repay its cache rewrite
                          # within this many turns. Upgrade by measuring switch durations in usage.jsonl
IMPORTANCE = ("낮음", "보통", "높음")

EFFORT_LEVELS = [
    "Answer directly; no deliberation needed.",
    "A little thought; one obvious approach.",
    "Real thinking; several parts or an approach to choose.",
    "Deep deliberation; tradeoffs, hidden causes or high cost of error.",
]
EFFORT_Q = {"type": "score", "instructions": "How much deliberation does doing this well require?",
            "criteria": EFFORT_LEVELS}
# Category-first judging: options list every category at each effort (router.effort_text).
CATEGORY_GUIDE = (
    " Each option lists category scores at effort low/medium/high/xhigh. Judge by the category that matches the "
    "work, not only 종합: code changes, debugging and tests -> FrontierCode(코딩), TB4.1(에이전트코딩) and 엔지니어링; "
    "multi-step tool use or automation -> 자동화(에이전트) and TB4.1; planning and operations -> 전략; finance -> 금융; "
    "legal -> 법률; anything else -> 종합. Compare models at the effort the work needs.")
ACCURACY_FIRST = (" First judge how hard the task is, then choose the cheapest model whose accuracy is enough for it "
                  "(로컬 is free, then lower $/Mtok). Easy work (typo, lookup, small routine function or edit) does not "
                  "need the top scorer: a few test items of difference do not matter there. Hard, ambiguous or "
                  "costly-mistake work: choose the most accurate. '실측 정답률' is the user's own test and outweighs "
                  "other benchmarks. Speed matters least.")
TASK_MODEL_INSTR = (
    "Which model should run `task` as an autonomous subagent? Options carry test results, benchmark scores, price "
    "and remaining quota. A 로컬 option costs nothing and uses no subscription." + ACCURACY_FIRST + CATEGORY_GUIDE)
CONTINUATION_Q = {"type": "noul", "instructions": (
    "`prompt` is a follow-up that depends on the previous turn rather than a new task: an approval (\"yes\", "
    "\"go ahead\"), \"continue\", a small tweak to what was just produced, or a reaction to it.")}
CATEGORY_Q = {"type": "choice", "instructions": "What kind of work does `prompt` mainly ask for?", "criteria": {
    "coding": "writing, changing, debugging, testing or deploying code, scripts or software configuration",
    "reasoning": "a math, logic, probability, algorithm, scheduling or optimisation problem with a checkable answer",
    "summary": "condensing or restructuring given documents, notes, chats or meetings",
    "classification": "labelling, filtering, judging or extracting given items by rules",
    "other": "anything else: conversation, explanation, planning, strategy, research, writing, legal or financial "
             "documents, file operations"}}
DIFFICULTY_Q = {"type": "score", "instructions": "How hard is it to do what `prompt` asks completely and correctly?",
                "criteria": [  # the A/B test's L1..L5
                    "One basic rule or fact; a typo, lookup, greeting or tiny edit",
                    "Two rules combined, ordinary edge cases; a small routine script, edit or note",
                    "Several conditions to keep consistent across steps, states or a few files",
                    "Must hold invariants across modules, versions or conflicting sources; unclear cause to find",
                    "Plausible approaches fail; needs proof, optimality, concurrency, large scope or open design with "
                    "trade-offs"]}
IMPORTANCE_Q = {"type": "score", "instructions": "How much harm is done if the result of `prompt` is wrong?", "criteria": [
    "None: casual talk, practice, curiosity or a rough draft",
    "Ordinary work: someone uses it, but a mistake is noticed and fixed cheaply",
    "Serious: hard to undo or affects others: sending, publishing, deploying, deleting, payments, legal, tax or "
    "contract documents, decisions about people"]}
FAST_Q = {"type": "noul", "instructions": "`prompt` asks for this request itself to be handled quickly or urgently."}
NAMED_Q = {"type": "choice", "instructions": "How does `prompt` use the AI model name or effort level it contains?", "criteria": {
    "run": "asks that this request itself be done with that model or effort level",
    "delegate": "asks to delegate, hand over or assign this request to a subagent or another agent running that model",
    "mention": "only talks about it: asks about, compares, excludes, edits text or code that contains it, or refers to "
               "a past run"}}


def turn_questions(named: dict | None = None) -> dict:
    """``named`` = router.find_named(): the questions about a model are asked only when the prompt contains one."""
    q = {"category": CATEGORY_Q, "difficulty": DIFFICULTY_Q, "importance": IMPORTANCE_Q,
         "continuation": CONTINUATION_Q, "fast": FAST_Q}
    models = list((named or {}).get("models") or {})
    if models or (named or {}).get("effort"):
        q["named"] = NAMED_Q
    if len(models) > 1:
        q["which"] = {"type": "choice", "instructions": "Which AI model does `prompt` ask to use?",
                      "criteria": {m: f"the work should be done by {m}" for m in models}}
    return q


@dataclass
class Judgement:
    category: str
    difficulty: int     # 1..5
    importance: int     # 0..2
    cont: float
    fast: bool
    intent: str = "mention"   # run | delegate | mention
    model: str = ""           # label from find_named()


def _top(answer: dict) -> str:
    return max(answer["probabilities"], key=lambda k: float(answer["probabilities"][k]))


def judge(answers: dict, named: dict | None = None) -> Judgement:
    score = float(answers["difficulty"]["score"])
    importance = min(2, max(0, round(float(answers["importance"]["score"]))))
    # High importance rounds an unclear difficulty up: picking too weak a model is the costlier mistake there.
    level = math.ceil(score - 0.05) if importance == 2 else round(score)
    models = list((named or {}).get("models") or {})
    return Judgement(_top(answers["category"]), min(5, max(1, level + 1)), importance,
                     float(answers["continuation"]["noul"]), float(answers["fast"]["noul"]) >= 0.5,
                     _top(answers["named"]) if "named" in answers else "mention",
                     _top(answers["which"]) if "which" in answers else models[0] if models else "")


def switch_pays(old, new, prefix: int) -> bool:
    """Does moving a session cached at ``old`` price [input, output] to ``new`` repay the cache rewrite in time?"""
    if not (old and new and prefix):
        return True
    saved = prefix * (old[0] - new[0]) * CACHE_READ_RATIO  # per turn: the prefix read cheaper
    return saved * SWITCH_HORIZON >= prefix * new[0] * CACHE_WRITE_RATIO  # once: the prefix written to the new cache


def task_questions(options: dict) -> dict:
    return {"model": {"type": "choice", "instructions": TASK_MODEL_INSTR, "criteria": options}, "effort": EFFORT_Q}


def build_state(prompt: str, recent: list, send_context: bool) -> dict:
    prompt = prompt[:CAP_CHARS]
    if not send_context:
        return {"prompt": prompt, "recent_turns": ["(context off)"]}
    return {"prompt": prompt, "recent_turns": [r[: CAP_CHARS // 2] for r in recent[-2:]] or ["(session start)"]}


def task_state(goal: str, context: str, send_context: bool) -> dict:
    state = {"task": (goal or "")[:CAP_CHARS]}
    if send_context and context:
        state["context"] = context[: CAP_CHARS // 2]
    return state


def effort_of(answers: dict) -> tuple[str, float]:
    score = float(answers["effort"].get("score", 1.0))
    return EFFORTS[min(max(int(round(score)), 0), 3)], score


@dataclass
class Decision:
    key: str                  # provider/model
    effort: str
    tags: list = field(default_factory=list)
    basis: str = ""           # what was judged, for the header
    ms: int = 0
    record: dict | None = None  # numbers only (no text), logged to recalibrate the gates

    def line(self, effort: str | None = None) -> str:
        """Header shown above the reply; ``effort`` = what was actually sent to the provider (None = unchanged)."""
        parts = [f"⚙️ {self.key.split('/', 1)[-1]}", f"effort {effort or '기본'}", *filter(None, [self.basis]), *self.tags]
        if self.ms:
            parts.append(f"{self.ms}ms")
        return " · ".join(parts)


def pick_task(answers: dict, keys: list) -> dict:
    """Subagent pick: Jev's argmax over allowed models (no hysteresis: each task is new)."""
    probs = answers["model"]["probabilities"]
    ranked = sorted(keys, key=lambda k: -float(probs.get(k, 0.0)))
    effort, _ = effort_of(answers)
    return {"choice": ranked[0], "confidence": float(probs.get(ranked[0], 0.0)),
            "runner_up": ranked[1] if len(ranked) > 1 else None, "effort": effort}
