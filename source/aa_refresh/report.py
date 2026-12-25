"""Render the model-selection HTML report from AA data already collected (no network).
Usage: report.py <merged.json> <decision-router dir> <out.html> <collected-at text>"""
import html
import json
import sys
from pathlib import Path

merged = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
jr = Path(sys.argv[2])
out, collected = Path(sys.argv[3]), sys.argv[4]
api = {m["slug"]: m for m in json.loads((jr / "aa-cache.json").read_text(encoding="utf-8"))}
usage = {p.stem[len("quota-"):]: json.loads(p.read_text(encoding="utf-8")) for p in jr.glob("quota-*.json")}
allowed = {f"{c['provider']}/{c['model']}" for c in json.loads((jr / "candidates.json").read_text(encoding="utf-8"))["candidates"]}
old = json.loads(next(jr.glob("aa-extra.*.bak.json")).read_text(encoding="utf-8"))

AA = "https://artificialanalysis.ai"
# (provider, hermes model id, AA base slug, status note)
ROWS = [
    ("openai-codex", "gpt-6.2-astra", "gpt-6-2-astra", "신규(2026-11-17)"),
    ("openai-codex", "gpt-6.2-sol", "gpt-6-2-sol", "신규(2026-11-17)"),
    ("openai-codex", "gpt-6-astra", "gpt-6-astra", "AA 폐기(→6.2 Astra)"),
    ("openai-codex", "gpt-6.1-sol", "gpt-6-1-sol", "AA 폐기(→6.2 Sol)"),
    ("openai-codex", "gpt-6-sol", "gpt-6-sol", "AA 폐기(→6.1 Sol)"),
    ("openai-codex", "gpt-6.1-terra", "gpt-6-1-terra", ""),
    ("openai-codex", "gpt-6-luna", "gpt-6-luna", ""),
    ("anthropic", "claude-fable-5-2", "claude-fable-5-2", "신규(2026-11-09)"),
    ("anthropic", "claude-fable-5-1", "claude-fable-5-1", "AA 폐기(→Fable 5.2)"),
    ("anthropic", "claude-opus-5-5", "claude-opus-5-5", ""),
    ("anthropic", "claude-sonnet-5-5", "claude-sonnet-5-5", ""),
    ("anthropic", "claude-haiku-5-5", "claude-haiku-5-5", ""),
]
EVALS = [("Terminal-Bench 4.0", "TB4<br>에이전트코딩"), ("FrontierCode-AA 2.0", "FrontierCode<br>코딩"),
         ("AutomationBench-AA", "Automation<br>자동화"), ("AA-Briefcase v1.1", "Briefcase<br>문서/업무"),
         ("GDP.pdf", "GDP.pdf<br>문서추론"), ("AA-Omniscience v1.1", "Omniscience<br>지식신뢰"),
         ("HLE-Diamond", "HLE-Diamond"), ("CritPt v2 (Hard Subset)", "CritPt v2"),
         ("Terminal-Bench-Science 0.1", "TB-Science")]
e = html.escape


def fmt(v, nd=1):
    return "–" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else e(str(v)))


def model_row(p, mid, base, note):
    slug = base + "-medium"
    a = api.get(slug) or {}
    ev, pr, pf = a.get("evaluations") or {}, a.get("pricing") or {}, a.get("performance_v3") or {}  # legacy "performance" is null since 2026-12-10
    site = merged["models"].get(slug)
    cost = ((a.get("artificial_analysis_intelligence_index_cost") or {}).get("cost_per_task") or {}).get("total_cost")
    if site:
        cells = [site.get(k, "–") for k, _ in EVALS]
        src = "AA 사이트 직접(" + str(len(merged["pages"][slug])) + "p)"
    elif slug in old["scores"]:
        o = old["scores"][slug]
        cells = [f"<i>{e(o[k])}</i>" if k in o else "–" for k, _ in EVALS]  # only same-named evals carry over
        src = f"<i>{old['fetched']} 구값(비교페이지 404)</i>"
    else:
        cells, src = ["–"] * len(EVALS), "평가별 미확인(비교페이지 404)"
    tag = "✅ 현재 허용" if f"{p}/{mid}" in allowed else ""
    tds = "".join(f"<td>{c if c.startswith('<i>') else e(c)}</td>" for c in cells)
    return (f"<tr><td><a href='{AA}/models/{base}'>{e(mid)}</a><div class=s>{e(note)} {tag}</div></td>"
            f"<td><b>{fmt(ev.get('artificial_analysis_intelligence_index'))}</b></td>"
            f"<td>{fmt(ev.get('artificial_analysis_engineering_index'))}</td>{tds}"
            f"<td>${fmt(pr.get('price_1m_input_tokens'))}/${fmt(pr.get('price_1m_output_tokens'))}</td>"
            f"<td>{'$%.2f' % cost if cost else '–'}</td><td>{fmt(round(pf['mean_output_tokens_per_second']) if pf.get('mean_output_tokens_per_second') else None)}</td>"
            f"<td>{fmt(pf.get('mean_time_to_first_token_seconds'))}</td><td class=s>{src}</td></tr>")


def table(provider):
    head = "".join(f"<th>{h}</th>" for _, h in EVALS)
    body = "".join(model_row(*r) for r in ROWS if r[0] == provider)
    return (f"<table><tr><th>모델 (Medium)</th><th>Intelligence<br>Index</th><th>Engineering</th>{head}"
            f"<th>가격 in/out<br>$/1M tok</th><th>Index 과제당<br>비용</th><th>출력<br>tok/s</th><th>TTFT<br>s</th><th>점수 출처</th></tr>{body}</table>")


def quota(p):
    u = usage.get(p) or {}
    w = ", ".join(f"{x['label']} {100 - x['used_percent']:g}% 남음" for x in u.get("windows", []))
    return f"{e(p)} ({e(u.get('plan') or '-')}) — {e(w)} <span class=s>[{e(u.get('fetched_at', ''))[:16]} UTC]</span>"


CSS = """body{font-family:'Malgun Gothic',sans-serif;margin:24px;color:#222;max-width:1500px}
table{border-collapse:collapse;margin:8px 0 20px;font-size:13px}th,td{border:1px solid #ccc;padding:4px 7px;text-align:center}
th{background:#f0f3f8}td:first-child{text-align:left}.s{font-size:11px;color:#666}h2{border-bottom:2px solid #345;padding-bottom:3px}
.add{color:#0a6b2d}.rep{color:#8a5a00}.del{color:#a11}li{margin:4px 0}code{background:#f4f4f4;padding:0 3px}"""

REC = """
<h2>3. 추천 (허용 목록 변경안 — 저장은 사용자가 위젯에서)</h2>
<table><tr><th>구분</th><th>모델</th><th>근거 (AA, Medium)</th></tr>
<tr><td class=rep>교체</td><td>gpt-6.1-sol, gpt-6-sol → <b>gpt-6.2-sol</b></td><td>같은 가격($2/$10). Intelligence 53 vs 46(6.1 Sol). TB4 56.1%, Automation 70.3%, GDP.pdf 29.2%(후보 중 최고). 과제당 $0.41로 상위권 중 가장 쌈. 6.1 Sol·6 Sol은 AA에서 폐기 표시됨.</td></tr>
<tr><td class=rep>교체</td><td>gpt-6-astra → <b>gpt-6.2-astra</b></td><td>Intelligence 57 vs 52이고 더 쌈($8/$40 vs $10/$50, 과제당 $1.62 vs $2.73). 코딩·에이전트·과학 1위: TB4 58.6%, FrontierCode 46.6%, Automation 72.8%, TB-Science 74.8%.</td></tr>
<tr><td class=add>추가</td><td><b>claude-fable-5-2</b></td><td>Anthropic 최상위. Intelligence 56, Engineering 65(후보 중 최고), Briefcase 1622(최고). Omniscience 64로 지식 신뢰도가 다른 후보(34~45)보다 훨씬 높음. 대신 과제당 $3.80, TTFT 9.5s로 비싸고 느림 → 고난도·고위험 작업 전용.</td></tr>
<tr><td>유지</td><td>claude-opus-5-5</td><td>Briefcase 1617로 Fable 5.2와 비슷하고 비용은 약 64%($2.45/과제). Anthropic 쿼터로 하는 문서·업무 작업용. 코딩(FrontierCode 33.1%)은 GPT-6.2 계열보다 약함.</td></tr>
<tr><td>유지</td><td>gpt-6.1-terra, claude-haiku-5-5</td><td>중간·저가 구간. Terra는 $1/$5, 과제당 $0.17, CritPt 56.5%. Haiku는 $0.1/$0.5에 224 tok/s로 간단 질의용 최저가·최고속.</td></tr>
<tr><td class=del>제외 검토</td><td>claude-sonnet-5-5</td><td>같은 가격($2/$10)의 gpt-6.2-sol이 9개 평가 전부와 Intelligence(53 vs 31)에서 앞섬. 남길 이유는 Anthropic 쿼터 분산과 속도(131 tok/s, TTFT 5.0s)뿐.</td></tr>
<tr><td class=del>제외 검토(약)</td><td>gpt-6-luna</td><td>같은 가격의 Haiku 5.5가 Intelligence(25 vs 18), TB4, FrontierCode, Omniscience(4 vs −14: 환각 위험), 속도에서 앞섬. Luna가 앞서는 것은 Automation(40.5% vs 28.6%) 정도. Codex 쿼터를 쓰는 초저가 모델이 필요하면 유지.</td></tr>
</table>
<p><b>변경안 목록(7):</b> openai-codex: gpt-6.2-astra, gpt-6.2-sol, gpt-6.1-terra, (gpt-6-luna 선택) · anthropic: claude-fable-5-2, claude-opus-5-5, claude-haiku-5-5</p>
<h3>작업 유형별 1순위 (AA 근거)</h3><ul>
<li><b>코딩·에이전트:</b> gpt-6.2-astra(TB4 58.6, FrontierCode 46.6) &gt; gpt-6.2-sol(56.1 / 41.4, 비용 1/4) ≈ claude-fable-5-2(55.1 / 41.3)</li>
<li><b>문서·업무 산출물:</b> claude-fable-5-2(Briefcase 1622) ≈ claude-opus-5-5(1617) &gt; gpt-6.2-sol(1498). PDF 추론(GDP.pdf)은 gpt-6.2-sol 29.2%가 최고.</li>
<li><b>사실 정확도가 중요한 조사:</b> claude-fable-5-2(Omniscience 64)</li>
<li><b>간단 질의:</b> claude-haiku-5-5(과제당 $0.09, 224 tok/s), 중간 난도는 gpt-6.1-terra</li></ul>
<p class=s>쿼터: 두 구독 모두 여유가 있어 이번 추천은 쿼터 영향을 받지 않음. 구독제에서는 토큰 가격을 쿼터 소모량의 대리 지표로 보았음.</p>
"""

UNVER = """
<h2>4. 확인 못 한 항목 / 주의</h2><ul>
<li>AA에서 폐기 표시된 GPT-6.1 Sol, GPT-6 Astra, GPT-6 Sol, Claude Fable 5.1은 비교 페이지가 404여서 <b>평가별 점수를 새로 받지 못함</b>. 모델 페이지에서는 Intelligence만 확인(6.1 Sol Medium 46, 6 Astra 52, Fable 5.1 43, 6 Sol Medium은 “-”). 표의 <i>기울임</i> 값은 2026-10-27에 받은 구버전 평가이고, 새 평가와 직접 비교할 수 없음.</li>
<li>AA 비교표에 GDPval-AA, SciCode, AA-LCR(긴 문맥)이 더 이상 나오지 않음. HLE→HLE-Diamond, Omniscience→v1.1, CritPt→v2로 판이 바뀌어 10-27 값과 연속 비교가 안 됨.</li>
<li>AA 무료 API의 Coding·Agentic Index는 모든 후보에서 null이라 표에 넣지 않음.</li>
<li>Claude Fable 5.2 Medium의 Healthcare 지수는 사이트에 “--”로 표시됨. “Under review” 표시는 수집한 페이지에서 발견되지 않음.</li>
<li>nous provider의 모델(Gemini, Grok, DeepSeek 등)은 이번 범위 밖이라 조사하지 않음.</li>
<li>벤더가 자체 발표한 수치나 2차 출처 수치는 쓰지 않음. 모든 값은 AA 사이트 직접 확인 또는 AA API(같은 1차 출처) 값.</li>
<li>교차검증: GPT-6.2 Sol(Medium)이 비교 페이지 5개에 같은 값으로 나옴(충돌 0건).</li></ul>
"""

pages = sorted({u for v in merged["pages"].values() for u in v})
doc = f"""<!doctype html><html lang=ko><meta charset=utf-8><title>모델 재선정 {collected[:10]}</title><style>{CSS}</style><body>
<h1>Decision Router 후보 모델 재선정 — AA 근거 자료</h1>
<p class=s>수집 시각: {e(collected)} · 기준 effort: Medium(세션 기본값) · 1차 출처: <a href="{AA}">Artificial Analysis</a>
(비교 페이지 aside repl 직접 판독 + AA API 캐시 aa-cache.json, {e(sys.argv[5] if len(sys.argv) > 5 else '')}) · 개인 비상업 용도</p>
<h2>1. 현재 상태</h2><ul>
<li>현재 허용 모델(8): {', '.join(sorted(e(a) for a in allowed))}</li>
<li>구독 잔량: {quota('openai-codex')}<br>{quota('anthropic')}</li>
<li>이 환경에서 쓸 수 있는 신규 모델: openai-codex <code>gpt-6.2-sol</code>, <code>gpt-6.2-astra</code> · anthropic <code>claude-fable-5-2</code>
(이외 목록은 <code>decision_router_models action=available</code>)</li></ul>
<h2>2. Provider별 후보 비교 (Medium)</h2>
<p class=s>Intelligence/Engineering/가격/과제당 비용/속도는 AA API, 평가별 점수는 AA 비교 페이지(직접 판독). 굵은 값이 종합 지수.</p>
<h3>openai-codex (ChatGPT {e((usage.get('openai-codex') or {}).get('plan') or '')})</h3>{table('openai-codex')}
<h3>anthropic</h3>{table('anthropic')}
{REC}{UNVER}
<h2>5. 출처 페이지</h2><ul>{''.join(f'<li><a href="{e(u)}">{e(u)}</a></li>' for u in pages)}
<li>모델 페이지(폐기 확인): {', '.join(f'<a href="{AA}/models/{s}">{s}</a>' for s in ('gpt-6-1-sol', 'gpt-6-astra', 'gpt-6-sol', 'claude-fable-5-1'))}</li></ul>
<p class=s>aa-extra.json 갱신(2026-11-18), 백업: aa-extra.20261118.bak.json. candidates.json은 변경하지 않음.</p>
</body></html>"""
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(doc, encoding="utf-8")
assert "gpt-6.2-sol" in doc and doc.count("<tr>") > 12
print(out)
