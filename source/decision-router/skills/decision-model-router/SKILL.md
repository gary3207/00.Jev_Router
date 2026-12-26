---
name: decision-model-router
description: "Use when setting up model routing or delegating subagents."
version: 0.24.1
author: gary3207
license: MIT
---

# Decision Router

Picks a model and reasoning effort for each job from the models the user allowed. TypeSafe Jev (the Decision API) judges the
work; scores come from the user's A/B test and Artificial Analysis (AA). It works in two places, with no tool calls from you:

- **Main turns**: once `/router setup` has run, Jev judges category, difficulty and importance of every user turn and code
  picks the model and effort: A/B gate, AA gate, then the cheapest (the fastest if the user asks for speed), sparing the
  subscription whose weekly quota is 20 points or more behind. The live agent is switched like `/model` (header line
  `⚙️ <model> · effort <e> · <category> · 난이도 N · 중요도 …` above the reply). Follow-ups keep the model and effort.
  With `desktop/plugin.js` installed on the Desktop computer (README, step 6), the pick also shows above the input while
  the turn runs.
- **Subagents**: with `delegation.backend: decision`, every `delegate_task` task is judged and picked the same way, with
  the local model as a free candidate, unless the user named a model.
  Just call `delegate_task` normally (parallel `tasks`, `output_schema` all work).

## Setup (first install only: no allowed list saved yet)

0. **AA key check:** call `decision_router_models action=status`. If `aa_key_set` is false, tell the user `help` in one
   or two lines: get a free key at artificialanalysis.ai and add `AA_API_KEY=<key>` to `env_path`. Offer to open
   that file in their editor (macOS: `open -t "<env_path>"`; Windows: `powershell.exe -NoProfile -Command
   "Start-Process notepad.exe -ArgumentList '\"<env_path>\"'"`). Never read, print, or accept a key in chat. After
   they save it, run `status` again; only `aa_key_set` and `aa_data` are checked. Without AA scores (index and cost)
   main turns are not routed and subagents use the default delegation route.
1. `decision_router_models action=show`. If allowed models already exist, skip to step 5 unless the user asks to change
   them. Then `action=widget` reopens the picker with the saved list preselected. This skill invoked with the
   argument `model` (`/decision-router:decision-model-router model`) means "re-pick": go straight to `action=widget`.
2. **Desktop app (default):** call `decision_router_models action=widget`. Put the returned `show` line
   (`::preview{file="..."}`) alone on its own line in your reply (never open it in the side preview pane: Save only
   works inline), and add one sentence asking the user to check the
   models they allow and press 저장. Scores and quota are shown for reference only; there are no tiers.
3. When a hidden user turn arrives that starts with `decision-router save `, parse the JSON after it and call
   `decision_router_models action=save` with its `candidates` and, when present, its `local_alias` (a model_aliases name; empty = local off). Answer in one line (for example "저장됨: 5개" or the error
   details), plus the result's `aa` note when present (AA scores refetched for newly picked models).
4. **Fallback (no widget surface: messaging, CLI):** call `action=available`, then let the USER check models with
   `clarify` multi_select. Ask one question per provider, with at most 4 models per question and 5 questions per
   call. Then call `action=save`.
5. Tell the user to put `TYPESAFE_API_KEY=<key>` (console.typesafe.ai/keys) in the same `.env` themselves, then run
   `/router setup` (tests Jev, turns main-turn routing on, sets `delegation.backend: decision`) and `/router doctor`.
   Slash commands are the user's to type; you cannot run them.

## Excluding projects

When the user asks to select projects excluded from Jev, call `decision_router_models action=projects_widget` and display its `show` line alone. When a hidden turn starts `decision-router projects save `, parse the JSON array after it and call `decision_router_models action=projects_save` with `projects` set to that array, then report the result. Reopening the widget shows the saved selection. Only registered, active Hermes projects are selectable. Excluded projects skip Jev on main turns and use the configured default delegation route for subagents. Selection is per profile.

## Pinning a model per project

When the user asks to pin (고정) a model for a project, call `decision_router_models action=pins_widget` and display its `show` line alone. When a hidden turn starts `decision-router pins save `, parse the JSON object after it (`{project_id: "provider/model"}` or `"provider/model@effort"`, every pinned project) and call `decision_router_models action=pins_save` with `pins` set to it, then report the result. A pinned project's main turns and subagents run only that model: Jev, `#name`/`#sub:` tags, `decision_model`, quota and the configured `local_alias` are ignored, and subagent fallbacks are cleared. Choices are every local `model_aliases` entry (stored as `local:<alias>`) plus the allowed list. A local pin moves the main-turn agent onto that alias' endpoint; for subagents it takes the local lease and budget check like `#sub:<local>` and refuses (never reroutes) when busy. A project is either excluded or pinned: saving one removes the project from the other (the later save wins). Main-turn pins need main routing on (`enabled`); subagent pins need `delegation.backend: decision`.

## Updating the list after first setup

The user can re-pick at any time: `/router model` (a choice loop, no agent turn) or ask you to reopen the picker
(`action=widget`, saved list and local model preselected). The local model is not part of the allowed list: it is a
Hermes `model_aliases` entry with `base_url` (see `local` in `action=available`), stored as `local_alias`.

The AA refresh (Kanban job "Decision Router 모델 재선정", run when the user moves its card to Ready) updates the list
without the picker. It applies only firm recommendations (add / replace A→B / remove), keeps "검토" items as they
are, uses only models in `action=available`, backs up `candidates.json` first, and refuses to save an empty or
single-provider list. If the user names models to add or remove in chat, apply that with `action=save`.

The list lives at `$HERMES_HOME/decision-router/candidates.json`, one per profile. AA scores need `AA_API_KEY` in `.env`
(cached for 24h). Quota comes from `hermes usage --json` (cached for 5 minutes). Routing never waits for a refresh:
it uses the cached copy and refreshes in the background. A provider whose logins are all in cooldown (usage limit reached)
counts as 0% until Hermes puts one back in use.

## Extra per-evaluation scores (refresh ONLY when the user asks)

The free AA API has no coding or agentic index for most models. The user keeps per-evaluation scores
(Terminal-Bench, SciCode, GDPval, ...) in `$HERMES_HOME/decision-router/aa-extra.json`; the picker and `action=options` show
them. They are for reference: routing uses the A/B test and the AA index. This file is personal, non-commercial data and is never collected automatically. Refresh it only when the
user asks, for example because models changed or new scores are needed:
1. Run `python3 source/aa_refresh/fetch_leaderboard.py` from the project root (no browser needed). It reads the AA
   leaderboard page's embedded model x effort rows and writes FrontierCode 2.0 (코딩), Terminal-Bench 4.1
   (에이전트코딩) and AutomationBench (자동화/에이전트) per effort slug (`-low` … `-xhigh`, bare = max or best). The script
   uses `$HERMES_HOME` when set (otherwise `~/.hermes`), accepts an explicit `aa-extra.json` path, and backs up the
   old file. It updates the fetched evaluations without dropping other scores. AA publishes no coding/agentic
   index (null in the API).
2. Models measured only below Max (local open-weight, usually Xhigh) also get their best row under the base slug,
   tagged `측정 effort`.
3. Tell the user the fetch date.
4. Fallback if the page layout changes (`initialModels not found`): the older Aside comparison-page pipeline
   (`fetch_compare.sh` → `build_extra.py` → `write_extra.py`, one effort per run).

## Delegating

1. Answer directly, without delegating, for trivial chat or quick lookups.
2. Call `delegate_task` as usual. Do not pass a model: Decision Router picks it. Only if the user named a model or effort, set that task's
   `decision_model` to its allowed id `provider/model` and `decision_effort` to low, medium, high or xhigh. If you leave
   them out, the plugin applies what the user wrote in the message ("Opus 5.6 xhigh로 위임해줘") to that request's tasks.
3. Add the backend's `NEEDS_INPUT:` line to each task's `context`. When a result starts with `NEEDS_INPUT:`, ask the
   user with `clarify`, then run that task again with what the child already did plus `User answer: ...` in
   `context`.
4. Report each result's `route` (label = category, difficulty and importance, plus the provider/model/effort it ran on).

## Local model (mainly for subagents, when `local_alias` is set)

The local model (a `model_aliases` entry on a llama-server or Splash server; currently `local-glimmer`, Muse Glimmer 1.5 on
muse-inference port 8081) saves subscription tokens and takes one task at a time. A main turn runs locally only with a
project pin (`local:<alias>`), when the user names it ("로컬로 해줘", `#glimmer`; that turn only), or when every
subscription is below 5%. It needs `delegation.backend: decision`: with
`default` Hermes never asks Decision Router, so `local_alias` has no effect. Older records mention GLM-5.3-Flash
(`local-flash`, `#sub:flash`, 65,536-token slot); that setup is retired.

**Division of work: you design and review, the local model implements.** It does well on implementation whose design
is already fixed and poorly on finding where or why to change code. When delegating implementation, write a task card in
`context`:

```
Files you may change: <paths>            (everything else is read-only)
Interface: <signatures / CLI / data format the code must match>
Acceptance criteria: <expected behavior, errors and regressions to check>
Rules: preserve existing behavior and error handling; no new dependencies or writes outside the allowed files
Test command: <cmd>                      (tests you wrote first, or existing tests)
```

1. **Route**: Jev judges category, difficulty and importance from the goal and context, and code picks the cheapest model
   that passes the A/B and AA gates. Local counts as free, so easy work goes there; hard or risky work goes to cloud.
   You do not choose a tier. Delegate implementation with a fixed design before editing it yourself, except for trivial
   edits. When every subscription is below 5%, tasks go local without asking Jev. If Jev fails, the task counts as
   difficulty 5.
2. **Say what matters early**: only the first 2,000 characters of `goal` and 1,000 of `context` are judged. State real
   risks there (deploys, deletes, payments). Put a `Test command:` line in implementation cards.
3. The local model is skipped (label `로컬 불가(<reason>)`) while a media job holds `local_media_lock`, another
   delegated task holds the local lease, or the server is down/busy. There is no queue: an auto-routed task goes to a
   cloud model, while `#sub:<local>` and a local pin are refused. In a parallel batch only one task runs locally; the
   rest fall back to cloud. The lease does not cover sessions that chose the local model directly, Kanban jobs on the same
   server, or two processes (Desktop and gateway) claiming at the same instant; those cases queue inside the server.
   Decision Router uses one `local_alias` and never switches or starts the server. It tokenizes the full task goal and
   context at the configured local server and reserves 8,192 tokens from the slot's context (992,000 task tokens with
   the current 1,000,192-token Glimmer slot). A Splash server (no `/slots`) is read from `/status` as one slot; muse-inference (neither) is busy while a client connection is open, and its input is counted in UTF-8 bytes. An oversized or unmeasurable task is excluded. Files
   read later, tool results and accumulated history are not part of this check.
4. **Verify and escalate**: run the test command yourself, check the allowed-file scope with `git status` and
   `git diff` (and successful tool writes when available), and review the diff for scope, errors and duplication.
   Record your verdict on a local result with `decision_router_models` (`action: task_verify`, `attempt_id` = the label's
   `Route-ID`, `passed: true|false`), even on success. For a cloud result, record only a failure. On failure, keep user edits intact and retry the same card
   with the failure evidence and `decision_retry_of` set to the most recent failed ID. Three local failures move the
   task to cloud (one failure if the task has no test command). Any model that failed on the task is left out of its retries.
   No candidates left means stop. An unavailable
   local slot is not a local failure. If the label has no ID, use `decision_router_models action=task_attempts` with the
   exact `goal`. Record `disposition: needs_input` on a child question or `not_started` on a refusal before spawning.
   Resume with the same goal and latest ID, adding the answer or fix to context. Neither disposition counts as a
   failure. Do not combine retries with a `#sub:` tag or `decision_model`.
5. After updating the plugin, restart the process that serves the conversation: the gateway for gateway-backed
   sessions, or the local desktop runtime (quit and reopen the app). A new chat in an old process won't reload it.

## Manual model tags

The user can name a model in the message; Jev is then not asked for that turn or task.
- Main turn: `#<name>` or `#<name>@<effort>` in the user message, e.g. `#gpt-6-sol@high 설계 검토`. Allowed cloud models or
  the local name. A plain sentence ("이건 Opus 5.6 high로 해줘") works too, through Jev.
- Subagent: `#sub:<name>` (optionally `@<effort>`) in the task goal or context, e.g. `#sub:glimmer 테스트 작성`. Use the
  `local_alias` without its `local-` prefix (`local-glimmer` → `glimmer`) or an allowed cloud short name.
- Unknown names on the main turn are ignored (ordinary hashtags). An unknown `#sub:` name refuses the task.
  When an explicit local choice is unavailable or over its input budget, refuse with the reason, never silently
  move it to Frontier. Full guide: README 「수동 모델 선택 태그」.

## Reports

`/router` and `/router report 7d` show the last 7 days of logged attempts, the local share and verified first-local pass rate.
For other windows, `/router report [24h|7d|30d|all]` (user-typed) or run `python3 $HERMES_HOME/plugins/decision-router/report.py --window 7d`
in the terminal when the user asks how routing went. For a daily report, the user can ask you to set up the cron
job in the plugin README (step 5): `--no-agent --script router_report.py`, delivered to the origin chat.

## Pitfalls

- A route label `판단 실패(...)` means Jev was not reachable (often `missing_key`): the task was treated as difficulty 5.
  `router 실패(AA 점수 없음) → 기본 경로` means no allowed model has AA scores: it ran on the default delegation route. A header `⚠️ 라우팅 안 됨 · ...` means the main turn kept the session model. Report it.
- `delegate_task` refusing `decision_model` means the session's tools were built for another backend: tell the user to
  run `/router setup` (applies from the next turn) or start `/new`.
- To change the subagent backend, use `/router setup` or run
  `hermes config set delegation.backend decision|default` on the Mac (new sessions). Check it with
  `hermes config get delegation.backend`.
- When the current input or conversation context contains an image, keep the live model. For a different model, select
  it in Hermes before sending the image; a tag or pin does not override this safeguard.
- Main-turn routing spans every allowed provider; if Hermes internals change and the agent cannot be found it falls back to the session's provider.
- Subagents get a subset of tools and no memory. Put required paths and rules in `context`.
- To explain a choice, use the judgement in the route label with the rules in the README (「모델 선택 규칙」).
  `decision_router_models action=options` lists AA scores, price and quota per allowed model.
