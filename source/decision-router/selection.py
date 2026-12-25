"""Which model and effort does a job: the user's A/B test, then the AA index, then cost. Pure code, no network.

A pair (provider/model, effort) must pass two gates in turn; the scores are never blended, so a weakness in one
category cannot hide in an average:
  1. A/B: on questions of the same category up to the job's difficulty, at most EXTRA_WRONG more wrong answers than
     the best allowed pair. An answer that is right but badly formatted counts as right.
  2. AA index: at least PASS_SHARE of the best allowed pair's index, by what the job needs (difficulty + importance).
The cheapest pair left wins; the fastest when the user asked for speed.
"""
from __future__ import annotations

import re

from . import router

EFFORTS = router.TABLE_EFFORTS
CATEGORIES = {"coding": "코딩", "reasoning": "추론", "summary": "요약", "classification": "분류"}
# Share of the best index needed for 1..6. The lines sit in the gaps between today's model scores: a line right under
# one model's score would flip many picks when AA moves that score by a point.
PASS_SHARE = (0.15, 0.30, 0.45, 0.59, 0.725, 0.90)
EXTRA_WRONG = 1
BALANCE_GAP = 20  # %p of weekly quota: a provider this far behind the fullest one is spared when another passes too


# ── the A/B repository's pages ────────────────────────────────────────────────

def _cells(line: str) -> list:
    for a, b in (("\u2060", ""), ("\u2011", "-"), ("\u00a0", " "), ("**", ""), ("<br>", " ")):
        line = line.replace(a, b)
    return [" ".join(c.split()) for c in line.strip().strip("|").split("|")]


def _tables(text: str, start: str) -> list:
    """Every markdown table whose first header cell is ``start``: (last '## ' title or <summary> before it, rows)."""
    out, title, rows = [], "", None
    for line in text.splitlines():
        if line.startswith("|"):
            cells = _cells(line)
            if rows is None:
                rows = []
                if cells[0] == start:
                    out.append((title, rows))
            if not set(cells[0]) <= set("- :"):
                rows.append(cells)
            continue
        rows = None
        if line.startswith("## "):
            title = _cells(line[3:])[0]
        elif line.startswith("<summary>"):
            title = _cells(re.sub(r"<[^>]+>", "", line))[0]
    return out


def _seconds(text: str) -> int:
    return sum(int(n) * {"시간": 3600, "분": 60, "초": 1}[u] for n, u in re.findall(r"(\d+)\s*(시간|분|초)", text))


def _full_name(name: str, effort: str, names) -> str:
    """Cloud rows are named 'Model (effort)' outside the score table, local rows just 'Model'."""
    return f"{name} ({effort})" if f"{name} ({effort})" in names else name


def parse_ab(overall: str, questions: str, failures: str) -> list:
    """[{name, effort, levels: {category: [[right, asked] for L1..L5]}, secs: {category: seconds}}].
    The question table has short column names in the score table's order, so every column is checked against the
    score table's totals: a changed layout raises instead of giving a model someone else's results."""
    korean = {v: k for k, v in CATEGORIES.items()}
    scores = next((rows for title, rows in _tables(overall, "순위") if title == "모델별 점수표"), None)
    if not scores:
        raise ValueError("A/B: no 모델별 점수표 table")
    times = {korean[title.split()[0]]: {r[1]: _seconds(r[4]) for r in rows[1:]}
             for title, rows in _tables(overall, "순위") if title.split()[0] in korean}
    asked = [r for _, rows in _tables(questions, "ID") for r in rows[1:]]
    if set(times) != set(CATEGORIES) or not asked:
        raise ValueError("A/B: time or question tables missing")
    misformatted = {(title.split(" · ")[0], r[0]) for title, rows in _tables(failures, "문항")
                    for r in rows[1:] if "형식 오류" in r[2:3]}
    out = []
    for i, row in enumerate(scores[1:]):
        name, effort = row[1], row[2]
        full = _full_name(name, effort, times["coding"])
        levels = {c: [[0, 0] for _ in range(5)] for c in CATEGORIES}
        strict = dict.fromkeys(CATEGORIES, 0)
        for q in asked:
            cat, cell = korean[q[1]], levels[korean[q[1]]][int(q[0][1]) - 1]
            ok = q[3 + i].startswith("✅")
            strict[cat] += ok
            cell[0] += ok or (full, q[0]) in misformatted
            cell[1] += 1
        for cat, text in zip(CATEGORIES, row[3:7]):
            right, extra = re.fullmatch(r"(\d+)(?: \(\+(\d+)\))?", text).groups()
            if (strict[cat], sum(a for a, _ in levels[cat])) != (int(right), int(right) + int(extra or 0)):
                raise ValueError(f"A/B: {full} {cat} does not add up to {text}")
        out.append({"name": name, "effort": effort, "levels": levels, "secs": {c: times[c][full] for c in CATEGORIES}})
    return out


# ── gates ─────────────────────────────────────────────────────────────────────

def _index(row: dict, category: str):
    field = "engineering" if category == "coding" else "intelligence"
    return (row.get("evaluations") or {}).get(f"artificial_analysis_{field}_index")


def _ab_stats(t: dict, category: str, difficulty: int) -> tuple:
    """(wrong, secs) of an A/B row up to ``difficulty``; secs is per question over all levels."""
    levels = t["levels"][category]
    return sum(n - ok for ok, n in levels[:difficulty]), t["secs"][category] / max(1, sum(n for _, n in levels))


def facts(cands: list, aa: dict, ab: list, category: str, difficulty: int) -> dict:
    """{(provider/model, effort): {index, cost, secs, wrong}}; wrong is None when the A/B test did not measure it.
    Pairs without an AA index or cost cannot be judged and are left out."""
    out = {}
    for c in cands:
        tested = {r["effort"]: r for r in router.ab_rows(c["model"], ab)} if category in CATEGORIES else {}
        for effort in EFFORTS:
            row = aa.get(router.aa_slug(c["model"], effort)) or {}
            index = _index(row, category)
            cost = ((row.get("artificial_analysis_intelligence_index_cost") or {}).get("cost_per_task") or {}).get("total_cost")
            if index is None or cost is None:
                continue
            t = tested.get(effort)
            if t:
                wrong, secs = _ab_stats(t, category, difficulty)
            else:
                p, wrong = row.get("performance_v3") or {}, None
                speed = p.get("mean_output_tokens_per_second")
                secs = (p.get("mean_time_to_first_answer_token_seconds") or 0) + 500 / speed if speed else float("inf")
            out[router.key(c), effort] = {"index": index, "cost": cost, "secs": secs, "wrong": wrong}
    return out


def local_fact(model, aa, ab, name, category, difficulty):
    """The local model's fact, same keys as a facts() value; None when AA has no base (max) row or index for it.
    Cost is 0; wrong/secs come from its A/B row (first match) only in a measured category, else None/inf
    (AA's speed is a cloud host's, not this machine's)."""
    row = aa.get(router.aa_slug(model, "max")) or {}
    index = _index(row, category)
    if index is None:
        return None
    wrong, secs = None, float("inf")
    if category in CATEGORIES:
        rows = router.ab_rows(model, ab, name)
        if rows:
            wrong, secs = _ab_stats(rows[0], category, difficulty)
    return {"index": index, "cost": 0, "secs": secs, "wrong": wrong}


def need(difficulty: int, importance: int) -> int:
    """1..6. Work that is easy but does harm when wrong still needs 4."""
    return max(4 if importance == 2 else 1, difficulty + importance - 1)


def choose(table: dict, level: int, usable=None, fast: bool = False) -> list:
    """Passing pairs, best first (never empty for a non-empty pool). ``usable`` limits the pool (quota, a named model or
    effort) without lowering the bar, which always comes from the whole table."""
    pool = [p for p in table if usable is None or usable(p)]
    if not pool:
        return []
    bar = PASS_SHARE[level - 1] * max(f["index"] for f in table.values())
    best = min((f["wrong"] for f in table.values() if f["wrong"] is not None), default=0)
    strong = [p for p in pool if table[p]["index"] >= bar]
    passing = [p for p in strong if table[p]["wrong"] is not None and table[p]["wrong"] <= best + EXTRA_WRONG] \
        or [p for p in strong if table[p]["wrong"] is None] \
        or [max(pool, key=lambda p: table[p]["index"])]
    order = ("secs", "cost") if fast else ("cost", "secs")
    return sorted(passing, key=lambda p: [table[p][k] for k in order])


def _weekly_left(usage):
    left = [100 - w["used_percent"] for w in (usage or {}).get("windows", [])
            if w.get("used_percent") is not None and "week" in str(w.get("label")).lower()]
    return min(left) if left else None


def spared(providers, usage: dict) -> set:
    """Providers whose weekly quota is BALANCE_GAP or more behind the fullest one."""
    left = {p: v for p in providers if (v := _weekly_left(usage.get(p))) is not None}
    return {p for p, v in left.items() if max(left.values()) - v >= BALANCE_GAP}


def balance(ranked, providers, usage: dict) -> list:
    """Ranked pairs without those whose provider is spared, order kept; ranked itself when nothing would be left."""
    behind = spared(providers, usage)
    return [p for p in ranked if p[0].split("/", 1)[0] not in behind] or ranked
