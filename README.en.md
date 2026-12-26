# 00.Decision_Router

> 한국어: [README.md](README.md)

Picks a model and reasoning effort suited to the work from the **models allowed by the user**. The Decision API (now TypeSafe **Jev**) judges the work. It applies to two targets:

| Target | Method | Model scope |
|---|---|---|
| **Each main conversation turn** | The `pre_llm_call` hook asks Jev once per turn for category, difficulty and importance → code picks model and effort from the A/B test, AA scores, cost and quota ([rules](#model-selection-rules-0220-0230)) → moves the session agent if the provider differs ([below](#main-turn-provider-switching-060)) → the `llm_request` middleware applies them | All allowed models (mixed providers) |
| **Subagent tasks** (`delegate_task`) | The model the user named, if any. Otherwise the `decision` delegation backend (`delegation.backend: decision`) picks per task by the [same rules](#model-selection-rules-0220-0230) as main turns | All allowed models (mixed providers) + the local model |

Scores come from the author's own [A/B test](https://github.com/gary3207/00.Model_AB_Test) and Artificial Analysis (AA). Parts of main-turn routing draw on [okjpg/jev-hermes-router](https://github.com/okjpg/jev-hermes-router) (MIT; see attribution below).

- **Keep the model for continuations**: Follow-up messages such as "ok" or "진행해" keep the previous model and effort to preserve the cache. They move up only when a stronger model is needed.
- **Stronger models for risky work**: Sending, deletion, deployment, payment, contracts and other work that does harm when wrong gets a higher pass line, even if it looks easy.
- **fail-open**: If the key is missing, Jev times out (1.5 seconds) or returns an error, or the plugin fails, the request is left unchanged and a `⚠️ 라우팅 안 됨 · <사유>` line appears above the response.
- **Status line**: A line such as `⚙️ gpt-6.1-terra · effort medium · 코딩 · 난이도 2 · 중요도 보통 · 이어감 · 190ms` (category, difficulty, importance, continuation) appears above the response. Hide it with `/router quiet`.
- **While a turn runs (Desktop, optional)**: `⚙️ 선택된 모델: …` (selected model) is shown above the input until the reply is done. It is the model picked at the start; the status line above the reply shows what was actually used. [Install](#6-show-the-model-while-a-turn-runs-desktop-optional)
- **Logging and reports**: The model actually used, tokens, and cache are recorded in `$HERMES_HOME/decision-router/usage.jsonl`. `/router report [24h|7d|30d|all]` estimates cost savings against the session model. Costs use AA list prices.
- **Subagents**: The standard Hermes `delegate_task` preserves parallel execution, `output_schema`, and progress indicators. If the user specifies a model, use `decision_model` (allowed models only) and `decision_effort`. If the Jev call fails, the task is treated as difficulty 5, so it never drops to a weak model.

### Command `/router`
| Command | Action |
|---|---|
| `/router` | Status, recent decisions, seven-day delegation metrics, and the 24-hour report |
| `/router setup` | Check the Jev key and make a test call → enable main-turn routing → set `delegation.backend: decision` |
| `/router model` | Re-select allowed and local models as in initial setup (choose a provider → select models to allow/disallow → save). Runs without an agent turn; changes nothing on screens where the selection dialog is unavailable |
| `/router doctor` | Check the key (without displaying its value), Jev response, allowed models, AA, and backend |
| `/router on` / `/router off` | Enable/disable main-turn routing |
| `/router quiet` | Hide/show the status line and the line shown while a turn runs |
| `/router context on\|off` | Whether to send the two preceding user messages to Jev |
| `/router report [기간]` | Usage report |

## Model selection rules (0.22.0, 0.23.0)

Each main turn and each delegated task calls the Decision API (now Jev) **once**, only to judge the work. Code (`selection.py`) picks the model and effort. Delegation follows these rules since 0.23.0.

| Judged by the API | Values |
|---|---|
| Category | coding, reasoning, summary, classification, other |
| Difficulty | 1–5 (the A/B test's L1–L5 scale) |
| Importance | low, normal, high (hard to undo: sending, deploying, deleting, payments, contracts) |
| Is it a follow-up; does the user want it fast (main turns only) | yes/no |
| Is a model being requested (main turns only) | run, delegate, only mentioned (asked only when the message contains a model name or effort) |

A model and effort pair must pass these gates **in turn**; scores are never blended.

1. **Usable**: on the allowlist, with at least 5% quota left (when another subscription has quota).
2. **A/B test**: on questions of the same category up to that difficulty, at most one more wrong answer than the best pair. Right answers in the wrong format count as right. Work outside the four categories skips this gate.
3. **AA index**: the engineering index for coding, the intelligence index otherwise, must reach the pass line. `need = difficulty + importance (0–2) − 1`, at least 4 when importance is high.

   | Need | 1 | 2 | 3 | 4 | 5 | 6 |
   |---|---|---|---|---|---|---|
   | Share of the top index | 15% | 30% | 45% | 59% | 72.5% | 90% |
4. **Balance**: a subscription whose weekly quota is 20 points or more behind is spared when a model of another one also passed (label: `구독 균형`).
5. **Cheapest**: the lowest AA cost per task. If the user asked for speed, step 4 is skipped and the shortest time wins (label: `빠른 처리`).

Pairs the A/B test did not measure are used only when no measured pair passes.

For delegation only:

- **The local model is a candidate**: It counts as free, so it wins whenever it passes. When it is unavailable, the router picks again from cloud candidates. The result depends on the current benchmark and quota data.
- **Speed**: If the user's message asked for speed, tasks delegated for that request also go to the fastest passing model.
- **Failed judgement**: If Jev does not answer, the task counts as other, difficulty 5, normal importance. If no allowed model has an AA score, the default Hermes delegation route is used.

### Naming a model and effort

| Request | Result |
|---|---|
| "이 검토는 오퍼스 5.6 하이로 해줘" (do this with Opus 5.6 high) | The main conversation answers with that model and effort |
| "Opus 5.6 xhigh로 위임해줘" (delegate to Opus 5.6 xhigh) | Subagent tasks of this request run on that model and effort |
| "소넷으로 요약해줘" (use Sonnet) | Sonnet, at the cheapest effort that passes |
| "effort xhigh로 검토해줘" (effort xhigh) | xhigh, with the model chosen by the rules |
| "로컬로 해줘", "글리머로 해줘" (use the local model) | The local model for this turn only, or the reason why not |
| "Opus랑 Sol 중 뭐가 나아?" (which is better?) | Only a mention: the usual rules |
| A model or version that is not allowed | Never replaced silently: the main conversation answers with the current model and says why; a delegation is refused |

Subscriptions cannot run max, so "max" runs as xhigh. Exclusions such as "any model but Opus" are not supported. "하이쿠로 고쳐줘" can be read as the poem form: write "하이쿠 모델로" or use a tag.

### Using another Decision API

An API that takes the same format (question types `noul`, `choice`, `score`) needs only settings. For another format, edit `decision.py`.

```yaml
plugins:
  entries:
    decision-router:
      settings:
        api_url: https://...
        api_model: <model name>
        api_key_env: <key name in .env>
```

<a id="메인-턴의-provider-전환-060"></a>
## Main-turn provider switching (0.6.0)

Through 0.5.0, main turns could switch models **only within the session provider**. Middleware can change only the `model` string in an already-created request; the API client, authentication, and `api_mode` are bound to the provider. From 0.6.0, if Jev selects a model from another provider, the session agent moves to that provider. For example, if Jev selects `openai-codex/gpt-6.2-sol` in an Anthropic session, that turn runs on Codex.

### Sequence
```
pre_llm_call (요청을 만들기 전)
  1. 턴 루프의 프레임에서 세션 agent를 찾음
  2. Jev에 일의 성격을 묻고, 코드가 허용 모델 중 모델과 effort를 고름
  3. 고른 모델이 다른 provider면 hermes_cli.model_switch.switch_model()로 인증·base_url·api_mode를 해석하고
     agent.switch_model()로 클라이언트를 다시 만듦 (/model 명령과 같은 경로)
llm_request middleware
  4. 이미 내려진 결정을 읽어 요청의 model/effort만 적용 (같은 턴의 도구 호출 반복은 Jev를 다시 부르지 않음)
```

### Rules
- **Candidates**: The models on the allowlist (`candidates.json`). A model without an AA index or cost is never picked automatically but can be named directly.
- **Quota**: When a provider has less than 5% remaining and another provider has quota available, its models are removed from the candidates. When all are low and a local model is configured and idle, main turns and delegations go to the local model (main-turn header: `잔량 부족 → 로컬`; they return to cloud models when quota recovers). If the local model is unavailable or quota is unknown, all cloud candidates are retained. Project pins, manual tags and `decision_model` take priority.
- **Score refresh**: A/B results and AA are read again every 24 hours. On failure the last good data stays in use, and after 7 days the status line says so (`A/B 점수 N일 전`). If the A/B pages change layout and the totals no longer add up, the new scores are not accepted. Set `local_ab_name` to the local model's row name.
- **Delegation labels**: The result label shows the judgement, such as `router 코딩 · 난이도 4 · 중요도 보통` (category, difficulty, importance), or `로컬(코딩 · 난이도 2 · 중요도 보통)` for the local model.
- **Cost baseline**: The comparison baseline for `/router report` is **the model the session started with**, even across provider switches. If the user changes the model manually with `/model`, that model becomes the new baseline and continuation detection starts over.
- **Cache cost calculation**: Actual cost uses cache tokens reported by the provider. Cache reads cost 10% of the input price and writes 125% (based on Anthropic's 5-minute TTL and GPT-5.6+; AA does not provide cache prices, so these ratios are used). The first call on a turn that switches models separately reports the loss relative to retaining the cache on the same model as `모델 전환 N턴에서 잃은 cache`. This amount is already included in actual cost and is not added again. Switching models within the same provider (e.g., Opus→Haiku) also incurs a loss because the cache is not shared.
- **Switch cost (0.6.2)**: When a new topic calls for another model but the current one also passes, the current model is kept and `전환비용 유지` is added if the cost of rewriting the cache on the new model (125% of input price) cannot be recovered in savings within `SWITCH_HORIZON` (5 turns). Savings = cached tokens × input price difference × 0.1 (cache read); output prices are excluded. It does not apply to requests for speed or to a subscription being spared.
- **Continuations**: If the previous model is no longer a candidate (e.g., low quota), a new one is picked without the continuation rule.
- **fail-open**: If switching fails, Hermes reverts, the turn runs on the original model, and the status line shows `⚠️ 라우팅 안 됨 · provider 전환 실패(...)`.
- **When the agent cannot be found**: Automatically falls back to the 0.5.0 method (routing within the session provider). Candidates are then limited to that provider's models.

### Notes
- **Depends on private Hermes internals.** The hook is not passed the agent, so it is found in the `_collect_pre_llm_call_context` frame. If this function is renamed, the fallback above is used; if Hermes starts passing the agent to the hook, `_find_agent` must be changed to use it.
- **Image context keeps the current model.** If the current input or the conversation context passed to the router contains an image, main-turn routing is skipped, including tags, project pins and quota-driven switches. Hermes calculates image-token costs before the routing hook. Keeping the live model avoids a mismatch without replacing a Core function at runtime. To use another model, select it in Hermes before sending the image. Routing resumes once no image remains in the supplied context. Delegation still uses its own routing rules.
- **The system prompt and prompt cache are rebuilt on every provider switch.** The existing rule that retains the model for continuations reduces this cost. Check `/router report` for frequent switching; the `모델 전환 N턴에서 잃은 cache` line shows its cost.
- **Switching in the middle of long conversations has not been sufficiently tested.** This includes long histories mixing Anthropic signed thinking blocks and Codex encrypted reasoning items, and histories with many accumulated tool calls.
- **Already-running Hermes processes require a restart.** Plugin code is read once at process startup.

## Local model delegation (subagents only)

The local model is chosen automatically only for subagent delegation. The main conversation runs on it only when a project pins it (`local:<alias>`), when the user names it ("로컬로 해줘", `#glimmer`), or when every subscription is below 5%.

Register a llama-server or Splash model in Hermes `model_aliases` and specify it as Decision Router's `local_alias`. Only one local model is specified; Decision Router does not start the server or switch models. The current example is Muse Glimmer 1.5 (`local-glimmer`, muse-inference on 8081). Qwen4 (Splash) and GLM-5.3-Flash in earlier records are no longer the default local route.

```yaml
model_aliases:
  local-glimmer:
    provider: custom
    model: Muse-Glimmer-1.5
    base_url: http://127.0.0.1:8081/v1
plugins:
  entries:
    decision-router:
      settings:
        local_alias: local-glimmer
delegation:
  backend: decision          # Required for all Jev subagent routing, including local delegation
```

### At a glance

The first matching row decides where work goes.

| Situation | Subagent delegation | Main conversation |
|---|---|---|
| Project pin, manual tag, model named in the message, or `decision_model` | The named model | The named model |
| Every subscription below 5% | Local | Local (returns to cloud when quota recovers) |
| Anything else | Cloud or local by the [rules](#model-selection-rules-0220-0230) (easy work goes local) | Cloud model by the same rules |

If the local model is busy or not responding, work goes to a cloud model, except when the user named it: a delegation is refused and the main conversation shows the reason.

Escalation after local failures:

| Task run locally | Moves to cloud after |
|---|---|
| With a test command | 3 local failures |
| Without a test command | 1 local failure |

Once escalated, a task does not return to local even when quota is low. Failures are not detected automatically: the parent must review the result, record the failure and retry with `decision_retry_of` for it to count.

### Detailed rules

- **Prerequisite**: Local delegation works only with `delegation.backend: decision`. With `default`, Hermes does not call Jev, so saving `local_alias` will not route locally. Check: `hermes config get delegation.backend`.
- **Division of roles**: The main conversation (parent model) designs and reviews; the local model handles easy work and implementation whose design is complete. When delegating implementation, put a task card in `context`.
  ```text
  Files you may change: <paths>            (everything else is read-only)
  Interface: <signatures / CLI / data format>
  Acceptance criteria: <expected behavior, errors and regressions to check>
  Rules: preserve existing behavior and error handling; no new dependencies or writes outside the allowed files
  Test command: <cmd>                      (tests written by the parent first, or existing tests)
  ```
- **Only Jev judges difficulty**: `decision_tier`, with which the parent agent chose local first (`L`) or automatic (`A`), was removed in 0.23.0. A value sent by an older session is ignored. To force the local model, use a `#sub:<local>` tag. When every subscription is below 5%, tasks go local without asking Jev.
- **Parent guidance**: New sessions that use Jev delegation and have a local model configured are prompted to delegate implementation with a finished design before editing. Handle one- or two-line and configuration edits directly. Ponytail's minimal-change rule and the parent's verification responsibility still apply.
- **Test command**: Put a `Test command: <cmd>` (or `테스트 명령: <cmd>`) line in the `goal` or `context` of an implementation card. A task without one can still go local, but moves to cloud after one failure. The existing `local_note` remains visible for reference via `decision_router_models action=options`.
- **One task at a time (no queue)**: The local server accepts one task at a time. If `local_media_lock`, a delegation lease, or server status (llama-server `/slots`; Splash `/status` if that returns 404; if both return 404, muse-inference: open connections on its port) indicates busy or no response, local is excluded. There is no waiting: automatic assignment goes to a cloud model, while `#sub:<local>` and local pins are rejected with `로컬 불가(사유)`. The lease is released at `subagent_stop`; leases that did not start expire after 120 seconds, and started leases after 2 hours 10 minutes.
- **Long input**: The delegation `goal` and `context` are counted using the configured local server's `/tokenize`. The input budget is the context size of a free slot reported by `/slots` (Splash uses `maximum_context_tokens` from `/status`; muse-inference uses `context_length` from `/v1/models` and, having no `/tokenize`, counts UTF-8 bytes as an upper bound on tokens) minus 8,192 tokens. A Glimmer slot with a 1,000,192-token context leaves **992,000 tokens** for input. If exceeded or unverifiable, local is excluded; an explicit `#sub:glimmer` is rejected with a reason. The reserve is for system prompt, tools, and output, not an output limit. Files read after delegation, tool results, and accumulated history cannot be measured in advance.
- **Verification and escalation**: The parent independently checks tests and edit scope, then records the route label's `Route-ID` with `decision_router_models action=task_verify`, `attempt_id` and `passed`. On failure, resubmit the same card with evidence and the previous ID in `decision_retry_of`. Three failed local attempts (one initial attempt and up to two retries) move the task to cloud. A task without a test command moves after one failure. Failed cloud models are retried the same way, and every model that failed on the task is excluded; the router stops when no candidate remains. A passing verdict needs recording only for local results. A cloud assignment due to local unavailability is not a local failure. `NEEDS_INPUT` is not failure either. The parent still determines acceptance and scope.
- **Resuming and upgrading**: After changing the plugin, reload it and use a new session. A task whose parent session is unknown cannot be tracked and is not sent to local automatically. If a timeout or background result omits the `Route-ID`, use `decision_router_models action=task_attempts` with the original `goal` to find it in the current session. For a child question or a refusal before spawning, record `disposition: needs_input` or `not_started` with `task_verify`, respectively. Keep `goal` unchanged and resume with the latest ID, adding the answer or fix in `context`. Neither disposition increments the failure count or adds an excluded model. A retry cannot be combined with a `#sub:` tag or `decision_model`.
- **7-day metrics**: `/router` and `/router report 7d` show logged delegation attempts (including retries), the share run locally, and the pass rate among reviewed first local attempts. Unreviewed attempts, resumed attempts without a verdict, and legacy L records whose attempt order is unknown are shown separately. `local_done` child status is not used as a pass verdict.
- **Pilot results (December 16 and 19, 2026)**: On the same 12 tasks with fixed designs and 1–3 files, [Qwen4](Jev_Local_Pilot_20261216.en.md) and Glimmer both passed 11/12 on the first attempt and 12/12 after one local retry. In a separate set of three harder Glimmer tasks, 3/3 passed functional tests and 2/3 passed when edit scope was included. The specified five-file task passed, but the root-cause task wrote a temporary script outside scope and was escalated. This does not establish the production auto-routing rate or reliability on five-or-more-file work in general.

A local model is selected only before delegation starts. If another model fails during execution, `delegation.fallback_providers` does not fall back to local. Local routes and retries cannot change models during execution. First cloud attempts retain configured cloud fallbacks.

There are cases the lease cannot prevent. (1) Conversations using the same local server outside delegation (where the session model is selected directly as `local-glimmer`) and Kanban tasks do not acquire a lease. While that conversation is idle between responses, the server may appear free and accept a delegation; the two requests then wait their turn inside the server. (2) Checking and writing the lease file is not atomic across processes, so if Desktop and gateway acquire local at the same moment, both may rarely enter. Concurrent requests may slow down; safe results are not guaranteed.

When migrating from 0.9.x, remove `local_models`, `local_switch`, and `local_idle_revert_s`, and set `local_alias` to the alias of the actual server model. The old tags `#sub:glm53` and `#sub:flash` no longer match the current `local_alias` and are rejected.

## Manual model selection tags

Use `#` tags to bypass Jev's decision and work with a user-selected model, optionally with `@effort` (low, medium, high, xhigh). Naming the model in a sentence works too, but tags also work while the Decision API is down.

| Target | Format | Example |
|---|---|---|
| Main conversation (this turn) | `#이름`, `#이름@effort` | `#gpt-6-sol@high 이 설계 검토해줘` |
| Subagent delegation (delegate_task) | `#sub:이름`, `#sub:이름@effort` | `#sub:glimmer 테스트 작성하고 실행해줘` |

**Recognized names**
- Main: Cloud model names on the allowlist, or the local name (`glimmer`). Use the final part of the model name (`gpt-6-sol`) or the full `provider/model`. If two models share a short name, that name is not used.
- Subagent: The cloud names above, or the name with the `local-` prefix removed from `local_alias` (`local-glimmer` → `glimmer`).

**Behavior**
- Main: With a tag, this turn runs on that model without asking Jev. Without an effort, the configured default applies. The label is `⚙️ <모델> · effort <값> · 수동 #<이름>`.
- Subagent (cloud): Delegates to that model without asking Jev. The label is `router: 수동 선택 #sub:<이름>`.
- Subagent (local): Delegates immediately if the server is idle and the input is within budget. The label is `로컬(수동 #sub:<이름>)`.

**Rejections (the reason is shown to the user)**
- A disallowed `#sub:` name: Delegation does not start.
- If local is busy, the server is unresponsive, or the context limit is exceeded, it is rejected with `로컬 불가(사유)`. It does not switch to another model.
- If the local model is named in the main conversation but unavailable: A `⚠️ 라우팅 안 됨` line shows the reason and the current model answers.

**Rules**
- Only known names are recognized as tags. Unknown hashtags such as `이슈 #12` are ignored. `#` inside paths or URLs is also ignored.
- The main tag can appear anywhere in the message; only the first is used.
- Tags are not removed. The model receives the message with its tag intact (the subtask goal is also passed unchanged).

For further examples and checks, see [docs/MANUAL-MODEL-TAGS.en.md](docs/MANUAL-MODEL-TAGS.en.md).

## Structure

```
source/decision-router/
  plugin.yaml, __init__.py   Manifest and registration for tools, hooks, middleware, delegation and /router
  decision.py               Jev HTTP client; sends the key only in Authorization and omits response bodies from errors
  policy.py                 Jev questions, answer interpretation and model-switch costs
  selection.py              A/B results, eligibility thresholds, cost/speed ranking and subscription balancing
  router.py                 Allowlist, AA model matching and prices, model tags and picker rendering
  report.py                 usage.jsonl reports (standalone: python3 report.py --window 7d)
  widget.html               Allowed-model picker
  projects-widget.html      Project exclusion picker
  pins-widget.html          Project model-and-effort picker
  desktop/plugin.js         Desktop plugin that shows the model while a turn runs
  skills/decision-model-router/   Bundled skill
  tests/                    Unit tests, including cross-provider switching
source/pilot/                        Local delegation pilot cards, hidden tests and runners
source/decision-router-live-check.py  Isolated Hermes runtime check with fixture API responses
source/decision-router-cross-provider-check.py  Three real turns using authenticated providers and Jev
```

API keys, Hermes configuration, conversation databases, the allowlist (`candidates.json`), and usage logs are not included in the repository.

## Restore after a fresh Hermes installation

### 1. Preparation
- Install Hermes and Git. If using GitHub CLI or pushing changes to the repository, also install GitHub CLI and run `gh auth login` and `gh auth setup-git` with your account. This repository is public.
- Log in to the model providers you intend to use in Hermes (`hermes model` or `hermes auth`). Allowed models can be selected **only from providers authenticated in this step**.
- Put the keys in `$HERMES_HOME/.env`. Enter them directly in an editor; do not paste them into chat.
  - `TYPESAFE_API_KEY=...`: Jev key (console.typesafe.ai/keys). Without it, main-turn judgement keeps the current model and delegation judgement treats the task as difficulty 5. To use OpenRouter, run `hermes config set plugins.entries.decision-router.settings.route openrouter` and use `OPENROUTER_API_KEY`.
  - `AA_API_KEY=...`: Free Artificial Analysis key. **Required**: picking a model needs the AA index and cost. Without it, main turns are not routed and subtasks use the default Hermes delegation route.

### 2. Install and enable the plugin
```text
hermes plugins install gary3207/00.Decision_Router/source/decision-router --enable
hermes plugins list --plain --no-bundled
```
To reproduce a specific version, append `--ref <commit SHA>`. If a plugin with the same name already exists, check the differences first. Do not blindly overwrite it with `--force`. The Jev MCP server used in 0.4.x is no longer needed.

### 3. Select allowed models (user decision)
Open a **new session** and ask `decision-model-router 설정해줘`.
- In the desktop app, a checkbox selection screen appears in the chat. Check only the models to allow and press **Save**. The button changes to "저장 요청 전송됨 ✓" once the request is delivered.
- The picker file is written to `.decision-router/` (git-ignored) in the conversation's working folder. Hermes desktop does not render HTML from outside the working folder inside the chat (only a file card), and saving does not work from the side preview pane.
- In a messenger or CLI, use clarify multi-select.
- Choose one local model not from the allowlist but from Hermes `model_aliases` entries with `model` and `base_url` (custom endpoint). Changing it via the selection screen's "local model" item or `/router model` saves it in `local_alias`; it is used for subagent delegation and for main turns when every subscription is below 5%.
- On saving, the selection is validated against the models authenticated in this environment. It is stored in `$HERMES_HOME/decision-router/candidates.json` separately for each profile.
- The selection screen can be reopened after saving. Ask `라우터 허용 모델 다시 고르기` in chat or use `/router model`.
- To exclude specific projects, ask `라우팅 제외 프로젝트 선택해줘` in chat, check the projects, and save. Registered projects are selected per profile; excluded projects retain the existing model for main conversations and use the default delegation path for subagents. If project identification fails, Jev routing is skipped for that call for safety.
- To pin a specific project to one model, ask `라우터 프로젝트 모델 고정해줘` in chat, select a model and optionally an effort per project, and save. Main conversations and subagents in pinned projects run only on that model (Jev, `#이름`/`#sub:` tags, quota, and local model are ignored; no subagent fallback path). Available models are all registered local models (`model_aliases`) and Jev's allowed models. Pinning a local model also switches the main conversation to that local endpoint; if the local server is busy or the context limit is exceeded, subagents are rejected rather than moved to another model. A project can be either excluded or pinned, not both; the later save wins. Main-conversation pinning requires main routing enabled (`/router on`); subagent pinning requires `delegation.backend: decision`.

### 4. Enable
```text
/router setup
/router doctor
```
`/router setup` handles:
- A Jev test call
- Enabling main-turn routing (`plugins.entries.decision-router.settings.enabled`)
- Setting `delegation.backend: decision`. It applies from the next turn in the current session and after `/new` in other sessions.

To enable only subagent routing, run `hermes config set delegation.backend decision` in the Mac terminal (effective from a new session). Current Hermes has no `/delegation` command (`unsupported_command` in Desktop). Ignore `/delegation jev`, `/delegation jev --now`, and `/delegation default` instructions in earlier records and documents.

To disable:
- Main-turn routing: `/router off`
- Subagent routing: `hermes config set delegation.backend default`

Check current status: `/router doctor` or `hermes config get delegation.backend`, `hermes config get plugins.entries.decision-router.settings`.

### 5. Daily report (optional)
```text
mkdir -p ~/.hermes/scripts && cp ~/.hermes/plugins/decision-router/report.py ~/.hermes/scripts/router_report.py
hermes cron create "0 21 * * *" --name router-report --no-agent --script router_report.py --deliver origin --failure-deliver local
```
The report is output even on days without routing records, so no output may indicate that cron has stopped.

### 6. Show the model while a turn runs (Desktop, optional)
Install one file on the **computer that runs the Desktop app**. If Hermes runs on another computer (such as a Mac) and you use Desktop on Windows, install it on Windows.
```text
# Mac
curl -fsSL --create-dirs -o ~/.hermes/desktop-plugins/decision-router/plugin.js https://raw.githubusercontent.com/gary3207/00.Decision_Router/main/source/decision-router/desktop/plugin.js
# Windows (PowerShell)
$d = "$env:LOCALAPPDATA\hermes\desktop-plugins\decision-router"; mkdir $d -Force; curl.exe -fsSL -o "$d\plugin.js" https://raw.githubusercontent.com/gary3207/00.Decision_Router/main/source/decision-router/desktop/plugin.js
```
The app loads it within a few seconds. If nothing appears, run **Reload desktop plugins** from the command palette (⌘K / Ctrl+K). To remove it, delete the `desktop-plugins/decision-router` folder.

- The router sends one line through a public API (`ctx.emit_to_session`), only to windows viewing that conversation, and the Desktop plugin draws it in the `composer.top` area. Hermes source is not modified.
- If the file is missing or sending fails, model selection and replies work as before.
- It needs router 0.24.0 or later. Restart the Gateway after updating the router.

## Information sent to Jev
- **Main turn**: Sends the user message (up to 2000 characters) and the two preceding user messages (can be disabled with `/router context off`). Assistant responses, tool results, file contents and model scores are not sent. The questions are category (choice), difficulty and importance (score), continuation and urgency (noul), plus whether a model is being requested (choice) when the message contains a model name or effort.
- **Subtasks**: Sends `goal` (up to 2000 characters) and `context` (up to 1000 characters, not sent when context is off). The three questions are category, difficulty and importance. The model list and scores are not sent.
- **AA benchmarks and quota**: Read only from cache to avoid delays.
  - AA benchmarks are cached for 24 hours and quota (`hermes usage --json`) for 5 minutes.
  - When the cache expires, the old value is used first and a fresh value is fetched in the background.
  - While Hermes keeps every login of a provider in cooldown because its usage limit is reached, its quota counts as 0% whatever the cache says. It becomes a candidate again when the cooldown ends.
  - When saving allowed models (selection screen, `/router model`), if the AA score for a newly selected model (including local) is not cached, it is fetched again immediately without waiting 24 hours. The result appears in the save response.
  - Per-evaluation scores (`aa-extra.json`) are not collected automatically. On request, run `python3 source/aa_refresh/fetch_leaderboard.py` from the repository root to refresh FrontierCode 2.0, Terminal-Bench 4.1, and AutomationBench. The script backs up the existing file. See the [bundled skill](source/decision-router/skills/decision-model-router/SKILL.md#extra-per-evaluation-scores-refresh-only-when-the-user-asks) for the procedure and fallback.
- **How effort is applied**
  - Codex (`openai-codex`, Responses API): `reasoning.effort`
  - Anthropic: `output_config.effort` for adaptive thinking, `budget_tokens` for the budget method. Thinking is disabled for haiku versions that do not support it (below 5.5). `max_tokens` is reduced to the switched model's limit.
  - Other providers: Only the model is changed.

## Tests
```text
python3 -m unittest discover -s source/decision-router/tests -v
node --test source/decision-router/tests/desktop.test.mjs
hermes plugins validate source/decision-router
HERMES_HOME=$(mktemp -d) <hermes python> -I -c "import sys,runpy; sys.path.insert(0,'<hermes-agent>'); import hermes_bootstrap; runpy.run_path('source/decision-router-live-check.py')"
```
`<hermes python>` and `<hermes-agent>` are paths shown by `hermes --print-runtime-command python`.

Provider switching is checked with a real account. It creates an independent `AIAgent` and runs turns, consuming a small number of tokens.
```text
<hermes python> -I source/decision-router-cross-provider-check.py [provider/모델]   # 기본: anthropic/claude-opus-5-6
```
If `provider`, `model`, and `api_mode` in the output differ from their initial values, the switch occurred. Desktop and CLI chats run in an already-running Hermes process, so this method allows checking plugin changes without restarting.

## Limitations and risks
- **Main-turn provider switching depends on private Hermes internals.** See [main-turn provider switching](#main-turn-provider-switching-060) for details and the fallback path.
- **Changing models rebuilds the prompt cache.** The rule retaining the model for continuations is intended to reduce this cost. Reports include this loss in costs.
- **Main-turn model switching does not check context limits.** A request is not guaranteed to fit the new model's context. When the context contains an image, the model is not switched ([why](#main-turn-provider-switching-060)).
- **The line shown while a turn runs is the pick at the start.** If another model takes over midway it can differ from what ran, so check the status line above the reply for the model actually used. The Desktop plugin uses `useComposerSession`, which is in the Desktop plugin SDK but not described in its documentation. If the line disappears after a Desktop update, check this first.
- **Session history and the actual model may differ.** Hermes session history retains the session model. Check `usage.jsonl` and the status line for the model actually used.
- **Models without AA scores are never picked automatically.** If no allowed model has one, main turns are not routed, subtasks use the default delegation route, and the status line or label gives the reason.
- **Private Hermes functions are used.** These are `list_authenticated_providers` (model listing and save-time validation), `_get_anthropic_max_output`, `_is_pre_thinking_haiku` (Anthropic request adjustment), and `hermes_cli.model_switch.switch_model` and `agent.switch_model` (provider switching). Validation emits warnings, and Hermes updates may break them. If broken, the two Anthropic functions are replaced with safe defaults.
- **Local validation:** From the repository root run `hermes plugins validate source/decision-router`. Since 0.23.0 the `no core override` check passes. Warnings about private imports still apply; passing this command does not establish catalog approval or compatibility with every Hermes version.
- **Subagents cannot ask the user questions.** The backend description instructs them to include the `NEEDS_INPUT:` rule in context. If the result starts with `NEEDS_INPUT`, the parent session asks the user and runs it again.
- **AA data must be attributed.** AA data belongs to Artificial Analysis and must be attributed when published externally.
- **Restorable ≠ guaranteed to work.** Being able to restore the repository does not guarantee successful login, key setup, or actual routing on a new PC.

## Changelog
| Version | Changes |
|---|---|
| 0.24.1 | Fixed picking a subscription that had reached its usage limit, which showed `provider 전환 실패 … is not connected`: a provider whose logins are all in cooldown now counts as 0% quota instead of unknown (main turns, delegation and the switch to local) |
| 0.24.0 | Shows the picked model above the Desktop input while a turn runs (install the Desktop plugin `desktop/plugin.js` separately). Model selection is unchanged |
| 0.23.0 | Delegation uses the same rules as main turns: Jev only judges category, difficulty and importance, and code picks the model. The local model is a free candidate. The parent-chosen `decision_tier` is removed. Requests for speed and subscription balancing also apply to delegation, and a failed Jev call counts as difficulty 5. Every automatic route has a `Route-ID`, so a failed cloud model is left out of the retry too. Metrics show the local share instead of the `L` share Removed the runtime override of Hermes Core; image-context turns now keep the live model. |
| 0.22.0 | New main-conversation selection: Jev only judges category, difficulty and importance; code then applies the A/B test, the AA index and the lowest cost. Adds requests for speed, naming a model and effort in a sentence (main and delegation), `#tag@effort`, `decision_effort`, subscription balancing, effort in project pins and naming the local model on main turns. Reads the A/B repository's new per-question pages. Pins Jev to 1.16 and adds settings for another API. Automatic choice for delegation is unchanged |
| 0.21.0 | Renamed from Jev Router to Decision Router (no behaviour change): repository `00.Decision_Router`, plugin and data directory `decision-router`, delegation backend `decision`, command `/router` (`/jev` still works), tool `decision_router_models`, task parameters `decision_model`, `decision_tier`, `decision_retry_of`, and `Route-ID`. The external API keeps its name, Jev, and usage-log field names are unchanged |
| 0.20.2 | Lower the low-quota threshold from below 10% to below 5% (both provider exclusion and the switch to local). |
| 0.20.1 | Lower the low-quota threshold from below 20% to below 10% (both provider exclusion and the switch to local). |
| 0.20.0 | Judge by the author's own A/B test results first (AA for untested models). Tell Jev to assess difficulty first, then pick the cheapest model that is accurate enough, with speed weighted least. Add the local model to the `A` delegation options. When every subscription is below 20%, send delegations and main turns to the local model and return when quota recovers. Add the `local_ab_name` setting. Includes muse-inference local server support. |
| 0.19.0 | Consolidate delegation into L (local first) and A (cloud automatic). Add parent delegation and Ponytail guidance, escalation after three local failures with failed-model exclusion, parent verification records and seven-day metrics. |
| 0.18.0 | Rebind image token estimates after main-turn model switches. Compare task-relevant benchmark scores across effort levels and add an AA leaderboard refresh tool. Include Glimmer pilot reports and the stage-two reproduction code. |
| 0.17.0 | Recommend `L` (local first) through medium-complexity implementation with a fixed design, edit scope, acceptance criteria, and tests. `A` is automatic selection; the tier values and local guards are unchanged. Update Korean and English operational examples to Glimmer. |
| 0.16.0 | Pickers (allowed models, excluded projects, model pins) render inside the chat again: Hermes desktop now shows HTML outside the working folder only as a file card, so picker files are written to `.jev-router/` (auto git-ignored) in the conversation's working folder. The Save button shows the delivery result (sent ✓ / re-enabled on failure; a notice in the side preview pane) |
| 0.15.0 | Local delegation "parent model designs and reviews, local implements" structure: exclude automatic local assignment without a `Test command:` line, update Jev local guidance (remove "slow") and configure `local_note` measurements, record local delegation completion (`kind=local_done`: child status, time, observed write targets) and aggregate reports, add task card, direct verification, and escalation after one local retry to delegation guidance (guidance, not automatic verification). Pilot: 12 tasks (11/12 first attempt, 12/12 after retry) |
| 0.14.0 | Add project model pin selection screen (all local `model_aliases` + allowed models). Pinned projects use only that model for main and subagents (Jev, tags, quota, local alias ignored; no delegation fallback), and local pins also switch main conversation to that endpoint. For exclusion vs pin, later save wins. Update docs: local example to Qwen4 (Splash), remove `/delegation` instructions (not in current Hermes), document local concurrent request handling and limitations |
| 0.13.1 | Local delegation also supports Splash: if llama-server `/slots` returns 404, check busy status and context size through Splash `/status` |
| 0.13.0 | Add selection screen for projects excluded from Jev routing (sorted by project name). Excluded projects skip main-conversation routing and use the default delegation path for subagents. Skip routing for the call if project identification fails |
| 0.12.0 | When saving allowed models, immediately refresh the AA cache if a newly selected model's score is missing (both selection screen and `/jev model`); show the result in the save response |
| 0.11.0 | Re-select allowed and local models via `/jev model`. Select custom-endpoint local models (`model_aliases`) in the selection screen. Reuse the screen after saving. Match and display AA scores for local GGUF models. Read the latest model list so the selection screen does not omit the latest Codex models (account verification required) |
| 0.10.0 | Use only one local alias. Remove switching and idle reversion. Check delegation input budget and exclude over-budget automatic assignments or reject manual local tags |
| 0.9.0 | Manual model selection tags: main `#이름`, subagent `#sub:이름`. Tagged models are used without asking Jev. Local tags switch models before delegation and are rejected if unavailable |
| 0.8.0 | Multiple local models (`local_models`, `local_switch`, `local_idle_revert_s`): per-model Jev options (AA, per-evaluation scores, loaded state), switch before delegation when an unloaded model is selected, default path on switch failure, revert to default model on idle. Add Terminal-Bench 4.1 to per-evaluation score labels |
| 0.7.0 | Add local models to subagents (`local_alias`, `local_media_lock`): `jev_tier` L/A/F, prefer local when all quotas are below 20% (except F), single-task lease (subagent_start/stop hooks), slot/media status checks, verification and escalation guidance |
| 0.6.2 | Add a switch-cost gate for downgrades (switch only if cache rewrite cost is recovered within 5 turns). Estimate session cache size from the previous call's input tokens |
| 0.6.1 | Reports: separately show cache cost lost on switching turns, account for cache write price (125%), add pre-switch model (`from`) and cache write tokens to turn logs. Older logs without switch records are compared against the previous turn's model |
| 0.6.0 | Main turns cross providers (all allowed models are candidates). Apply exclusion of providers with less than 20% quota to main turns too. Retain the session's starting model as the cost baseline. Handle a previous model removed from candidates without the continuation rule |
| 0.5.x | Main-session routing per turn (okjpg policy, HTTP Jev, effort, usage logging, reports, `/jev`), `jev` delegation backend, per-provider quota cache, `.env`-first key reading |

## Attribution
`jev.py`, main-turn decision rules in `policy.py`, cost calculations in `report.py`, and `_apply_anthropic_effort` were adapted from okjpg/jev-hermes-router (MIT License, Copyright (c) 2026 Bruno Okamoto). The full original license is in `THIRD_PARTY_NOTICES.md`.
