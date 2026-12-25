"""decision-router usage report. Pure: reads usage.jsonl only (no network, no LLM, no Hermes imports).

    python3 report.py                     # last 24h of this Hermes home
    python3 report.py --window 7d         # 24h | 7d | 30d | all
    python3 report.py --all-profiles      # ~/.hermes + ~/.hermes/profiles/*

Accounting adapted from okjpg/jev-hermes-router report.py (MIT, Copyright (c) 2026 Bruno Okamoto).
Subscriptions bill in quota, not tokens, and there is no public quota API, so API list price (from Artificial
Analysis, written into each row at log time) is the proxy. Per call:
  actual   = tokens that ran, priced at the model decision-router applied (cache read 0.1x, cache write 1.25x)
  baseline = the same tokens on the session model, assuming its cache would always be warm
so switching models pays for the cache it loses: the number is conservative. The first call after a switch also
reports the cache it lost (actual minus the same call on the new model with a warm cache); it is already in actual.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

CACHE_READ_RATIO = 0.1  # shortcut: cache read priced at 10% of input (AA has no cached price); upgrade if AA adds one
JEV_PER_M = 0.042       # TypeSafe Jev input price, US$/Mtok
WINDOWS = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}
LABELS = {"24h": "최근 24시간", "7d": "최근 7일", "30d": "최근 30일", "all": "설치 이후 전체"}


CACHE_WRITE_RATIO = 1.25  # shortcut: cache write billed at 1.25x input (Anthropic 5m TTL, GPT-5.6+ documented); AA has no write price


def _cost(p, fresh: float, cached: float, out: float, written: float = 0.0) -> float:
    return (fresh * p[0] + written * p[0] * CACHE_WRITE_RATIO + cached * p[0] * CACHE_READ_RATIO + out * p[1]) / 1e6


def load(path: Path, since) -> list:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and (since is None or (r.get("ts") or 0) >= since):
            rows.append(r)
    return sorted(rows, key=lambda r: r.get("ts") or 0)


def summarize(rows: list) -> dict:
    s = {"calls": 0, "turns": 0, "by_model": {}, "switches": 0, "switch_turns": 0, "switch_loss": 0.0,
         "actual": 0.0, "baseline": 0.0, "jev": 0.0,
         "prompt": 0, "cache": 0, "jev_ms": [], "down": [0, 0.0, 0.0], "up": [0, 0.0, 0.0], "unrouted": 0,
         "unpriced": 0, "tasks": 0, "task_models": {}, "task_fail": 0, "local_done": {}, "tier_l": 0,
         "first_local": 0, "first_reviewed": 0, "first_passed": 0, "legacy_local": 0}
    prev_prompt, prev_key, verdicts, first_local = {}, {}, {}, []
    for r in rows:
        if r.get("kind") == "task_verdict":
            verdicts[r["attempt_id"]] = r.get("disposition", r.get("passed"))
            continue
        if r.get("kind") == "local_done":
            st = str(r.get("status") or "?")
            s["local_done"][st] = s["local_done"].get(st, 0) + 1
            continue
        if r.get("kind") == "task":
            s["tasks"] += 1
            is_l = r.get("tier") == "L" or r.get("local") == "L 등급"  # older rows only recorded successful L routing
            s["tier_l"] += is_l
            if is_l and r.get("local") and not r.get("retry_of"):
                if attempt_id := r.get("attempt_id"):
                    first_local.append(attempt_id)
                else:
                    s["legacy_local"] += 1  # historical rows cannot distinguish first attempts from retries
            if r.get("error"):
                s["task_fail"] += 1
            if model := r.get("model"):
                s["task_models"][model] = s["task_models"].get(model, 0) + 1
            s["jev"] += (r.get("jev_tokens") or 0) * JEV_PER_M / 1e6
            continue
        sess = str(r.get("session") or "")
        s["calls"] += 1
        model = r.get("applied")
        if not model:
            s["unrouted"] += 1
            continue
        key, switched = f"{r.get('provider')}/{model}", False
        if r.get("call") == 1:
            if "from" in r:  # logged from 0.6.1: what the session ran before this turn
                switched = bool(r["from"]) and r["from"] != key
            else:  # older rows: the previous turn's model in this session
                switched = sess in prev_key and prev_key[sess] != key
            prev_key[sess] = key
            s["turns"] += 1
            s["by_model"][model] = s["by_model"].get(model, 0) + 1
            s["jev"] += (r.get("jev_tokens") or 0) * JEV_PER_M / 1e6
            if r.get("jev_ms"):
                s["jev_ms"].append(r["jev_ms"])
            if switched:
                s["switches"] += 1
        pt = int(r.get("prompt_tokens") or 0)
        cr = min(int(r.get("cache_read") or 0), pt)
        cw = min(int(r.get("cache_write") or 0), pt - cr)  # written to the cache this call: write premium
        out = int(r.get("completion_tokens") or 0)
        p_run, p_base = r.get("p_run"), r.get("p_base")
        if p_run and p_base and pt:
            new = pt - cr  # not read from cache: written (cw) or plain input
            actual = _cost(p_run, new - cw, cr, out, cw)
            warm = max(cr, min(prev_prompt.get(sess, 0), pt))  # without jev the session cache stays warm
            base_new = pt - warm
            share = cw / new if new else 0.0  # the session model writes its new part at the same rate
            base = _cost(p_base, base_new * (1 - share), warm, out, base_new * share)
            s["actual"] += actual
            s["baseline"] += base
            if switched:  # first call after a switch, priced on the same model with the cache it lost
                s["switch_turns"] += 1
                s["switch_loss"] += max(0.0, actual - _cost(p_run, base_new * (1 - share), warm, out, base_new * share))
            if p_run != p_base:
                b = s["down"] if p_run[1] < p_base[1] else s["up"]
                b[0] += 1
                b[1] += actual
                b[2] += base
            s["prompt"] += pt
            s["cache"] += cr
        elif pt:
            s["unpriced"] += 1
        prev_prompt[sess] = pt
    first_verdicts = [verdicts.get(a) for a in first_local]
    s["first_local"] = len(first_local)
    s["first_reviewed"] = sum(type(v) is bool for v in first_verdicts)
    s["first_passed"] = sum(v is True for v in first_verdicts)
    s["first_resumed"] = sum(isinstance(v, str) for v in first_verdicts)
    return s


def delegation_summary(s: dict) -> str:
    total, tier_l = s["tasks"], s["tier_l"]
    first, reviewed, passed = s["first_local"], s["first_reviewed"], s["first_passed"]
    share = f"{tier_l}/{total} ({tier_l / total:.0%})" if total else "집계 없음"
    success = f"{passed}/{reviewed} ({passed / reviewed:.0%})" if reviewed else "검증 기록 없음"
    resumed = s["first_resumed"]
    return (f"최근 7일 위임 시도 {total}건 · L {share}\n"
            f"로컬 첫 시도 검증 합격 {success} · 미검증 {first - reviewed - resumed}건"
            + (f" · 판정 없는 재개 {resumed}건" if resumed else "")
            + (f" · 순서 미확인 이전 L 기록 {s['legacy_local']}건" if s["legacy_local"] else ""))


def _usd(v: float) -> str:
    return f"US$ {v:.2f}" if v >= 0.01 else f"US$ {v:.4f}"


def render(s: dict, window: str, label: str = "") -> str:
    head = f"⚙️ Jev · {LABELS[window]}" + (f" · {label}" if label else "")
    lines = [head]
    if window == "7d":
        lines.append(delegation_summary(s))
    if not s["calls"] and not s["tasks"]:
        lines.append("라우팅된 메시지·작업이 없습니다. (리포트는 매번 출력해 cron이 살아 있음을 보여 줍니다.)")
        return "\n".join(lines)
    if s["calls"]:
        dist = " · ".join(f"{m.split('/', 1)[-1]} {n}" for m, n in sorted(s["by_model"].items(), key=lambda x: -x[1]))
        lines.append(f"메인 대화: {s['turns']}턴, 모델 호출 {s['calls']}회 · {dist or '라우팅 없음'}")
    if s["baseline"]:
        total = s["actual"] + s["jev"]
        saving = 1 - total / s["baseline"]
        lines.append(f"소비: {_usd(total)} 상당 (세션 모델 그대로였다면 {_usd(s['baseline'])})")
        lines.append(f"세션 모델 대비 순{'절감' if saving >= 0 else '추가 지출'}: {abs(saving) * 100:.0f}% "
                     "(모델 전환으로 잃은 cache 비용 포함)")
        if s["switch_turns"]:
            lines.append(f"  · 모델 전환 {s['switch_turns']}턴에서 잃은 cache: {_usd(s['switch_loss'])} (위 비용에 포함)")
        for sign, (n, actual, base), word in (("↓", s["down"], "낮춤"), ("↑", s["up"], "높임")):
            if n:
                lines.append(f"  {sign} {n}회 모델 {word}: {_usd(actual)} (세션 모델이면 {_usd(base)})")
    if s["calls"]:
        cache = f"{100 * s['cache'] / s['prompt']:.0f}%" if s["prompt"] else "데이터 없음"
        ms = f"{sum(s['jev_ms']) // len(s['jev_ms'])}ms" if s["jev_ms"] else "데이터 없음"
        lines.append(f"모델 전환 {s['switches']}회 · cache 읽기 {cache} · Jev 평균 {ms}")
    if s["tasks"]:
        dist = " · ".join(f"{m} {n}" for m, n in sorted(s["task_models"].items(), key=lambda x: -x[1]))
        lines.append(f"하위 에이전트: {s['tasks']}건 · {dist or '-'}" + (f" · Jev 실패 {s['task_fail']}건" if s["task_fail"] else ""))
    if s["local_done"]:
        lines.append("로컬 위임 종료: " + ", ".join(f"{k} {v}건" for k, v in sorted(s["local_done"].items())))
    lines.append(f"Jev 비용: {_usd(s['jev'])}")
    notes = []
    if s["calls"] and s["turns"] < 50:
        notes.append(f"표본이 작음({s['turns']}턴), 결론은 보류")
    if s["unrouted"]:
        notes.append(f"라우팅 안 된 호출 {s['unrouted']}회(Jev 오류·설정 밖 모델)")
    if s["unpriced"]:
        notes.append(f"AA 가격이 없어 비용 계산에서 빠진 호출 {s['unpriced']}회")
    if notes:
        lines.append("참고: " + "; ".join(notes) + ".")
    lines.append("금액은 API 정가(AA) 기준 쿼터 추정치이며, 구독은 토큰 단위로 과금하지 않습니다.")
    return "\n".join(lines)


def homes(root: Path, all_profiles: bool) -> list:
    if all_profiles and (root / "profiles").is_dir():
        return [("default", root)] + [(p.name, p) for p in sorted((root / "profiles").iterdir()) if p.is_dir()]
    return [("", root)]


def report(root: Path, window: str = "24h", all_profiles: bool = False, now=None) -> str:
    secs = WINDOWS[window]
    since = None if secs is None else (now or time.time()) - secs
    found = []
    for name, home in homes(root, all_profiles):
        rows = load(home / "decision-router" / "usage.jsonl", since)
        if rows or not all_profiles:
            found.append((name, summarize(rows)))
    if not found:
        return render(summarize([]), window)
    if len(found) == 1:
        return render(found[0][1], window)
    return "\n\n".join(render(s, window, name) for name, s in found)


def main() -> None:
    ap = argparse.ArgumentParser(description="decision-router usage report")
    ap.add_argument("--window", default="24h", choices=sorted(WINDOWS))
    ap.add_argument("--home", default=os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"))
    ap.add_argument("--all-profiles", action="store_true")
    a = ap.parse_args()
    print(report(Path(a.home), a.window, a.all_profiles))


if __name__ == "__main__":
    main()
