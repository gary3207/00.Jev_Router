"""Routing policy: Jev questions and decisions. Pure code: no network, no Hermes.

Main-turn hysteresis (DOWN/UP mass, continuation hold, stakes floor) is adapted from okjpg/jev-hermes-router
policy.py (MIT, Copyright (c) 2026 Bruno Okamoto), generalised from its fixed 4-tier ladder to the user's
allowed models ordered weakest -> strongest by AA intelligence index.
"""
from __future__ import annotations

from dataclasses import dataclass, field

EFFORTS = ("low", "medium", "high", "xhigh")
# Probability mass, not argmax confidence (okjpg thresholds, validated there on 162 real turns).
DOWN_MASS = 0.60     # step down to a model only if P(that model or weaker) >= 0.60
UP_MASS = 0.50       # step up to the strongest model with P(that model or stronger) >= 0.50
CONT_HOLD = 0.50     # continuation >= 0.50 -> never step down
STAKES_FLOOR = 0.80  # stakes >= 0.80 -> never step down, effort at least medium
POLICY_ID = f"d{DOWN_MASS}-u{UP_MASS}-c{CONT_HOLD}-s{STAKES_FLOOR}"
CAP_CHARS = 2000
CACHE_READ_RATIO = 0.1    # same as report.py: cache read at 10% of input
CACHE_WRITE_RATIO = 1.25  # same as report.py: cache write at 125% of input
SWITCH_HORIZON = 5        # shortcut: turns a new model is expected to stay; a step-down must repay its cache rewrite
                          # within this many turns. Upgrade by measuring switch durations in usage.jsonl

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
TURN_MODEL_INSTR = (
    "Which model should answer `prompt`, given `recent_turns` as context for what the user is doing? Options are "
    "listed weakest to strongest with test results, benchmark scores, price and remaining quota." + ACCURACY_FIRST + CATEGORY_GUIDE)
TASK_MODEL_INSTR = (
    "Which model should run `task` as an autonomous subagent? Options carry test results, benchmark scores, price "
    "and remaining quota. A 로컬 option costs nothing and uses no subscription." + ACCURACY_FIRST + CATEGORY_GUIDE)
CONTINUATION_Q = {"type": "noul", "instructions": (
    "`prompt` is a follow-up that depends on the previous turn rather than a new task: an approval (\"yes\", "
    "\"go ahead\"), \"continue\", a small tweak to what was just produced, or a reaction to it.")}
STAKES_Q = {"type": "noul", "instructions": (
    "Carrying out `prompt` has real-world consequences if done wrong: it sends or publishes something, deletes or "
    "overwrites data, deploys, spends money, or produces legal/financial text that someone will rely on.")}


def turn_questions(options: dict) -> dict:
    """options = {provider/model: facts}, weakest -> strongest."""
    return {"model": {"type": "choice", "instructions": TURN_MODEL_INSTR, "criteria": options},
            "effort": EFFORT_Q, "continuation": CONTINUATION_Q, "stakes": STAKES_Q}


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
    ladder: list              # provider/model keys, weakest -> strongest
    tier: int                 # chosen index
    effort: str
    asked: int                # Jev's argmax index
    probs: list
    cont: float
    stakes: float
    tags: list = field(default_factory=list)
    ms: int = 0
    score: float = 1.0
    current: int = 0          # index the decision started from (last turn's model)

    @property
    def key(self) -> str:
        return self.ladder[self.tier]

    def replay_record(self) -> dict:
        """Numbers only (no text): enough to re-run decide() offline when recalibrating."""
        return {"ladder": self.ladder, "p": [round(x, 4) for x in self.probs], "cont": round(self.cont, 4),
                "stakes": round(self.stakes, 4), "score": round(self.score, 4), "from": self.current,
                "policy": POLICY_ID}

    def line(self, effort: str | None = None) -> str:
        """Header shown above the reply; ``effort`` = what was actually sent to the provider (None = unchanged)."""
        parts = [f"⚙️ {self.key.split('/', 1)[-1]}", f"effort {effort or '기본'}",
                 f"{round(self.probs[self.tier] * 100)}%"] + self.tags
        if self.ms:
            parts.append(f"{self.ms}ms")
        return " · ".join(parts)


def decide(answers: dict, ladder: list, current: int, ms: int = 0, prices: dict = None, prefix: int = 0) -> Decision:
    """Main-turn policy. ``current`` = index of the model that ran the previous turn (None = not on the ladder).
    ``prices`` {key: [input, output] US$/Mtok} and ``prefix`` (tokens in the session cache) enable the switch-cost gate."""
    p_raw = answers["model"]["probabilities"]
    probs = [float(p_raw.get(k, 0.0)) for k in ladder]
    n = len(ladder)
    asked = max(range(n), key=lambda i: probs[i])
    cont = float(answers["continuation"]["noul"])
    stakes = float(answers["stakes"]["noul"])
    effort, score = effort_of(answers)
    tags: list = []

    current = asked if current is None else current  # the previous model is not on the ladder: no hysteresis
    tier = current
    if cont < CONT_HOLD and stakes < STAKES_FLOOR:
        for t in range(current - 1, -1, -1):
            if sum(probs[: t + 1]) >= DOWN_MASS:
                tier = t
            else:
                break
    for t in range(current + 1, n):
        if sum(probs[t:]) >= UP_MASS:
            tier = t

    if cont >= CONT_HOLD and tier == current:
        tags.append("이어감")
    if stakes >= STAKES_FLOOR:
        tier = max(tier, current)
        tags.append("위험")
        effort = EFFORTS[max(EFFORTS.index(effort), 1)]
    pc, pn = (prices or {}).get(ladder[current]), (prices or {}).get(ladder[tier])
    if tier < current and prefix and pc and pn:  # step-down only: quality step-ups are never blocked by cost
        saved = prefix * (pc[0] - pn[0]) * CACHE_READ_RATIO / 1e6  # per turn: the prefix read cheaper
        rewrite = prefix * pn[0] * CACHE_WRITE_RATIO / 1e6        # once: the prefix written to the new model's cache
        if saved * SWITCH_HORIZON < rewrite:
            tier = current
            tags.append("전환비용 유지")
    if tier == current and asked != current and "이어감" not in tags:
        tags.append(f"유지(Jev:{ladder[asked].split('/', 1)[-1]})")
    return Decision(ladder=list(ladder), tier=tier, effort=effort, asked=asked, probs=probs, cont=cont,
                    stakes=stakes, tags=tags, ms=ms, score=score, current=current)


def pick_task(answers: dict, keys: list) -> dict:
    """Subagent pick: Jev's argmax over allowed models (no hysteresis: each task is new)."""
    probs = answers["model"]["probabilities"]
    ranked = sorted(keys, key=lambda k: -float(probs.get(k, 0.0)))
    effort, _ = effort_of(answers)
    return {"choice": ranked[0], "confidence": float(probs.get(ranked[0], 0.0)),
            "runner_up": ranked[1] if len(ranked) > 1 else None, "effort": effort}
