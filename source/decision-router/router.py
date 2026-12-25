"""decision-router core (stdlib only): candidates, AA benchmark matching, quota text, Jev option lines, model order."""
import json
import re
from pathlib import Path

NEEDS_INPUT = "NEEDS_INPUT:"
# AA slug suffix per Hermes reasoning effort; AA's bare slug is the max-effort run.
EFFORT_SUFFIX = {"none": "-non-reasoning", "minimal": "-low", "low": "-low", "medium": "-medium",
                 "high": "-high", "xhigh": "-xhigh", "max": ""}
AA_FIELDS = (("artificial_analysis_intelligence_index", "종합"), ("artificial_analysis_coding_index", "코딩"),
             ("artificial_analysis_agentic_index", "에이전트"), ("artificial_analysis_engineering_index", "엔지니어링"),
             ("artificial_analysis_strategy_and_ops_index", "전략"),
             ("artificial_analysis_finance_and_accounting_index", "금융"), ("artificial_analysis_legal_index", "법률"))
# Short labels for per-evaluation scores the user collects into aa-extra.json (AA site, personal use, on request).
EXTRA_LABELS = {"Terminal-Bench 4.0": "TB4(에이전트코딩)", "Terminal-Bench 4.1": "TB4.1(에이전트코딩)", "SciCode": "SciCode(코딩)", "AutomationBench-AA": "자동화(에이전트)",
                "GDPval-AA v2.1": "GDPval", "AA-Briefcase v1.1": "Briefcase", "Humanity's Last Exam": "HLE",
                "AA-LCR v1.1": "긴문맥", "AA-Omniscience": "지식신뢰", "GDP.pdf": "문서추론", "CritPt": "물리추론",
                "FrontierCode-AA 2.0": "FrontierCode(코딩)", "AA-Omniscience v1.1": "지식신뢰", "HLE-Diamond": "HLE",
                "CritPt v2 (Hard Subset)": "물리추론", "Terminal-Bench-Science 0.1": "TB과학"}


def key(c: dict) -> str:
    return f"{c['provider']}/{c['model']}"


def load(path: Path) -> list:
    if not path.is_file():
        return []
    # tier/tasks saved by 0.1-0.2 are dropped: Jev chooses the model now
    return [{"provider": c["provider"], "model": c["model"]}
            for c in json.loads(path.read_text(encoding="utf-8")).get("candidates", [])]


def save(path: Path, candidates: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"candidates": candidates}, ensure_ascii=False, indent=2), encoding="utf-8")


def validate(candidates: list, available: dict) -> list:
    """Errors for candidates not usable in THIS environment; available = {provider_slug: [model ids]}."""
    if not candidates:
        return ["candidates is empty"]
    errors = []
    for i, c in enumerate(candidates):
        p, m = c.get("provider"), c.get("model")
        if p not in available:
            errors.append(f"#{i} provider '{p}' is not authenticated here; available: {sorted(available)}")
        elif m not in available[p]:
            errors.append(f"#{i} model '{m}' not offered by '{p}'")
    return errors


def local_choices(aliases) -> dict:
    """{alias: entry} of Hermes model_aliases a local llama-server route can be built from (custom endpoint)."""
    return {a: v for a, v in (aliases or {}).items() if isinstance(v, dict) and v.get("model") and v.get("base_url")}


def aa_slug(model: str, effort: str) -> str:
    # shortcut: AA slug derived by rule (vendor prefix, dots, -900k variants); add an alias table if AA renames
    name = model.split("/")[-1].lower()
    # local GGUF file: Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf -> qwen4-35b-a3b (drop shard and quant suffixes)
    name = re.sub(r"(-ud)?-(i?q\d\w*|bf16|f16|f32|mxfp4\w*)$", "", re.sub(r"(-\d{5}-of-\d{5})?\.gguf$", "", name))
    base = re.sub(r"-\d+k$", "", name.replace(".", "-"))
    return base + EFFORT_SUFFIX.get(effort, "-medium")


def bench_text(row, extra=None) -> str:
    """row = AA API record; extra = {evaluation name: displayed score} from aa-extra.json."""
    if not row and not extra:
        return "벤치마크 없음"
    row = row or {}
    ev = row.get("evaluations") or {}
    parts = [f"{label} {ev[f]:g}" for f, label in AA_FIELDS if ev.get(f) is not None]
    parts += [f"{EXTRA_LABELS.get(k, k)} {v}" for k, v in (extra or {}).items()]
    pr = row.get("pricing") or {}
    price = f" | ${pr['price_1m_input_tokens']:g}/${pr['price_1m_output_tokens']:g}/Mtok" \
        if pr.get("price_1m_input_tokens") is not None and pr.get("price_1m_output_tokens") is not None else ""
    return f"AA[{row.get('name') or 'site'}] " + ", ".join(parts) + price


def quota_text(usage) -> str:
    """usage = parsed `hermes usage --json` for the provider, or None."""
    if not usage or usage.get("unavailable_reason"):
        return "잔량 정보 없음"
    wins = [f"{w['label']} {100 - w['used_percent']:g}% 남음" for w in usage.get("windows", [])
            if w.get("used_percent") is not None]
    return "잔량 " + ", ".join(wins) if wins else "잔량 정보 없음"


LOW_QUOTA = 5  # % remaining; a provider below this is skipped while another provider is not low


def remaining(usage):
    """Lowest remaining % over the provider's windows (session, week, ...); None when unknown."""
    if not usage or usage.get("unavailable_reason"):
        return None
    left = [100 - w["used_percent"] for w in usage.get("windows", []) if w.get("used_percent") is not None]
    return min(left) if left else None


def drop_low_quota(cands: dict, usage: dict) -> dict:
    """{provider/model: candidate} without providers under LOW_QUOTA. Every provider low (or unknown quota) -> all kept."""
    def low(c):
        r = remaining(usage.get(c["provider"]))
        return r is not None and r < LOW_QUOTA
    return {k: c for k, c in cands.items() if not low(c)} or cands


TEST_COMMAND = re.compile(r"(?i)\b(?:test command|테스트 명령)[ \t]*:[ \t]*\S")


def has_test_command(text: str) -> bool:
    """Automatic local routing needs a 'Test command: ...' line the parent will run to verify the child."""
    return bool(TEST_COMMAND.search(text or ""))


TABLE_EFFORTS = ("low", "medium", "high", "xhigh")  # the efforts Jev can pick (policy.EFFORTS)


def effort_text(model: str, aa: dict, extra: dict) -> str:
    """Every category at each effort Jev can pick ('-' = AA has no score); '' when AA has no per-effort row."""
    rows = [((aa.get(aa_slug(model, e)) or {}).get("evaluations") or {}) for e in TABLE_EFFORTS]
    xs = [extra.get(aa_slug(model, e)) or {} for e in TABLE_EFFORTS]
    if not any(rows) and not any(xs):
        return ""

    def cell(v):
        return "-" if v in (None, "") else f"{v:g}" if isinstance(v, (int, float)) else str(v).rstrip("%")
    parts = [f"{label} " + "/".join(cell(r.get(f)) for r in rows)
             for f, label in AA_FIELDS if any(r.get(f) is not None for r in rows)]
    parts += [f"{EXTRA_LABELS.get(k, k)} " + "/".join(cell(x.get(k)) for x in xs)
              for k in dict.fromkeys(k for x in xs for k in x)]
    return "effort " + "/".join(TABLE_EFFORTS) + "별 " + ", ".join(parts)


def ab_rows(model: str, rows, name: str = "") -> list:
    """The A/B rows of a model (one per effort), or of the exact row name when given."""
    if name:
        return [r for r in rows or [] if r["name"] == name]
    return [r for r in rows or [] if aa_slug(r["name"].lower().replace(" ", "-"), "max") == aa_slug(model, "max")]


def ab_text(model: str, rows, name: str = "") -> str:
    """'실측 정답률(우선) ...' from the A/B rows, efforts low/medium/high/xhigh first."""
    order = {e: i for i, e in enumerate(TABLE_EFFORTS)}
    parts = []
    for r in sorted(ab_rows(model, rows, name), key=lambda r: order.get(r["effort"], len(order))):
        got = {c: [sum(x) for x in zip(*levels)] for c, levels in r["levels"].items()}
        ok, asked = map(sum, zip(*got.values()))
        parts.append(f"{r['effort']} {ok}/{asked}(코딩 {got['coding'][0]}/{got['coding'][1]}, "
                     f"추론 {got['reasoning'][0]}/{got['reasoning'][1]})")
    return "실측 정답률(우선) " + "; ".join(parts) if parts else ""


def options(candidates: list, aa: dict, usage: dict, effort: str, extra: dict = None, ab=()) -> dict:
    """Jev choice options {provider/model: one-line facts}; aa/extra keyed by AA slug, usage by provider."""
    extra = extra or {}
    out = {}
    for c in candidates:
        slug = aa_slug(c["model"], effort)
        table = effort_text(c["model"], aa, extra)
        if table:
            row = aa.get(slug) or {}
            name = re.sub(r" \([^)]*\)$", "", row.get("name") or "site")
            p = price(c["model"], aa, effort)
            bench = f"AA[{name}] {table}" + (f" | ${p[0]:g}/${p[1]:g}/Mtok" if p else "")
        else:
            bench = bench_text(aa.get(slug), extra.get(slug))
        quota = quota_text(usage.get(c["provider"]))
        measured = ab_text(c["model"], ab) if ab else ""
        if measured:
            out[key(c)] = f"{measured} | 보조 {bench} | {quota}"
        elif ab:
            out[key(c)] = f"실측 없음 | {bench} | {quota}"
        else:
            out[key(c)] = f"{bench} | {quota}"
    return out


def local_option(model: str, aa: dict, extra, ab, ab_name: str = "") -> str:
    slug = aa_slug(model, "max")
    row = {k: v for k, v in (aa.get(slug) or {}).items() if k != "pricing"}
    bench = bench_text(row, (extra or {}).get(slug))
    return f"{ab_text(model, ab, ab_name) or '실측 없음'} | 보조 {bench} | 로컬: 비용 없음, 구독 소모 없음"


def all_low(providers, usage: dict) -> bool:
    """True only when every (non-empty) provider's lowest remaining quota is known and below LOW_QUOTA."""
    providers = list(providers or [])
    return bool(providers) and all((r := remaining((usage or {}).get(p))) is not None and r < LOW_QUOTA for p in providers)


def price(model: str, aa: dict, effort: str):
    """AA list price (input, output) US$/Mtok, or None."""
    for slug in (aa_slug(model, effort), aa_slug(model, "max")):
        pr = (aa.get(slug) or {}).get("pricing") or {}
        if pr.get("price_1m_input_tokens") is not None and pr.get("price_1m_output_tokens") is not None:
            return [pr["price_1m_input_tokens"], pr["price_1m_output_tokens"]]
    return None


# Manual model tags: "#name" in a user message (main turn), "#sub:name" in a delegated task, each with an optional
# "@effort". A tag is only honoured when the name is known, so ordinary #hashtags are ignored.
TAG_RE = re.compile(r"(?<![\w/&])#(sub:)?([A-Za-z0-9][\w.\-]*)(?:@(low|medium|high|xhigh)\b)?")


def find_tags(text: str) -> list:
    """[(scope 'main' | 'sub', name, effort or "")] for every tag in text, in order."""
    return [("sub" if m.group(1) else "main", m.group(2), m.group(3) or "") for m in TAG_RE.finditer(text or "")]


# Model names written in a sentence. Families the user may not have allowed are listed too, so that asking for one is
# refused instead of silently served by another model.
FAMILIES = {"opus": "opus|오퍼스|오푸스", "sonnet": "sonnet|소넷|소네트", "haiku": "haiku|하이쿠",
            "sol": r"(?<![a-z])sol(?![a-z])|(?<![가-힣])솔(?=\s*\d)", "terra": "terra(?!form)|테라(?!바이트|폼)",
            "astra": "astra|아스트라", "luna": "(?<![a-z])luna(?![a-z])|(?<![가-힣])루나", "glimmer": "glimmer|글리머",
            "local": r"로컬\s*모델|로컬로|local model"}
EFFORT_WORDS = {"xhigh": r"x[- ]?high|엑스\s*하이", "high": r"(?<!x)(?<!x[- ])high|(?<!엑스)(?<!엑스 )하이(?!쿠)",
                "medium": "medium|미디엄", "low": r"(?<![a-z])low(?![a-z])|로우", "max": r"(?<![a-z])max(?![a-z])|맥스"}
_VERSION = r"\d+[.\-]\d+"
_ANY_MODEL = "|".join(FAMILIES.values())


def find_named(text: str, keys, local_alias: str = "") -> dict:
    """{"models": {label: provider/model | "local" | None}, "effort": effort or ""} written in the text; None = a model
    (or version) that is not allowed. Whether the user asks for it or only mentions it is for the Decision API."""
    text, models = (text or "").lower(), {}
    for family, pattern in FAMILIES.items():
        m = re.search(rf"(?:gpt[-\s]?({_VERSION})[-\s]*)?(?:{pattern})(?:[-\s]*({_VERSION}))?", text)
        if not m:
            continue
        version = (m.group(1) or m.group(2) or "").replace("-", ".")
        if family == "local" or family in local_alias:
            models[family] = "local" if local_alias else None
            continue
        found = [k for k in keys if family in re.split(r"[-./]", k.split("/", 1)[-1])
                 and (not version or ".".join(re.findall(r"\d+", k.split("/", 1)[-1])) == version)]
        models[f"{family} {version}".strip()] = found[0] if len(found) == 1 else None
    effort = next((e for e, w in EFFORT_WORDS.items() if re.search(
        rf"(?:{_ANY_MODEL})[\s\d.\-]*(?:{w})|(?:effort|에포트|추론\s*강도)\s*(?:{w})|(?:{w})\s*(?:effort|에포트|추론\s*강도)", text)), "")
    return {"models": models, "effort": "xhigh" if effort == "max" else effort}  # subscriptions cannot run max


def tag_index(keys) -> dict:
    """short name (model part or full key) -> provider/model key; names that map to two models are dropped."""
    idx, clash = {}, set()
    for k in keys:
        for name in {k, k.split("/", 1)[-1]}:
            if name in idx and idx[name] != k:
                clash.add(name)
            idx.setdefault(name, k)
    return {n: k for n, k in idx.items() if n not in clash}


def render_widget(template: str, available: dict, saved: list, message: str = "", facts: dict = None) -> str:
    data = json.dumps({"available": available, "saved": saved, "message": message, "facts": facts or {}},
                      ensure_ascii=False)
    return template.replace("__DATA__", data.replace("</", "<\\/"))  # no </script> breakout from model ids
