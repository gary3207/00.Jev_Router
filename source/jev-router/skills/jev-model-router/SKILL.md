---
name: jev-model-router
description: "Use when setting up Jev routing or delegating subagents. Jev routes."
version: 0.17.0
author: gary3207
license: MIT
---

# Jev model router

TypeSafe Jev picks the model and reasoning effort from the models the user allowed, using Artificial Analysis (AA)
benchmark scores, price and live subscription quota. It works in two places, with no tool calls from you:

- **Main turns**: once `/jev setup` has run, every user turn is routed across all allowed providers (the live agent is switched like `/model`) (header line
  `⚙️ <model> · effort <e> · <conf>%` above the reply). Follow-ups keep the model; risky work never steps down.
- **Subagents**: with `delegation.backend: jev`, every `delegate_task` task is routed to any allowed provider/model
  with its own effort. Just call `delegate_task` normally (parallel `tasks`, `output_schema` all work).

## Setup (first install only: no allowed list saved yet)

0. **AA key check:** call `jev_router_models action=status`. If `aa_key_set` is false, tell the user `help` in one
   or two lines: get a free key at artificialanalysis.ai and add `AA_API_KEY=<key>` to `env_path`. Offer to open
   that file in their editor (macOS: `open -t "<env_path>"`; Windows: `powershell.exe -NoProfile -Command
   "Start-Process notepad.exe -ArgumentList '\"<env_path>\"'"`). Never read, print, or accept a key in chat. After
   they save it, run `status` again; only `aa_key_set` and `aa_data` are checked. Without AA scores main-turn routing
   is skipped (it needs a weakest -> strongest order) and subagent picks see quota only.
1. `jev_router_models action=show`. If allowed models already exist, skip to step 5 unless the user asks to change
   them. Then `action=widget` reopens the picker with the saved list preselected. This skill invoked with the
   argument `model` (`/jev-router:jev-model-router model`) means "re-pick": go straight to `action=widget`.
2. **Desktop app (default):** call `jev_router_models action=widget`. Put the returned `show` line
   (`::preview{file="..."}`) alone on its own line in your reply (never open it in the side preview pane: Save only
   works inline), and add one sentence asking the user to check the
   models they allow and press 저장. Scores and quota are shown for reference only; there are no tiers.
3. When a hidden user turn arrives that starts with `jev-router save `, parse the JSON after it and call
   `jev_router_models action=save` with its `candidates` and, when present, its `local_alias` (a model_aliases name; empty = local off). Answer in one line (for example "저장됨: 5개" or the error
   details), plus the result's `aa` note when present (AA scores refetched for newly picked models).
4. **Fallback (no widget surface: messaging, CLI):** call `action=available`, then let the USER check models with
   `clarify` multi_select. Ask one question per provider, with at most 4 models per question and 5 questions per
   call. Then call `action=save`.
5. Tell the user to put `TYPESAFE_API_KEY=<key>` (console.typesafe.ai/keys) in the same `.env` themselves, then run
   `/jev setup` (tests Jev, turns main-turn routing on, sets `delegation.backend: jev`) and `/jev doctor`.
   Slash commands are the user's to type; you cannot run them.

## Excluding projects

When the user asks to select projects excluded from Jev, call `jev_router_models action=projects_widget` and display its `show` line alone. When a hidden turn starts `jev-router projects save `, parse the JSON array after it and call `jev_router_models action=projects_save` with `projects` set to that array, then report the result. Reopening the widget shows the saved selection. Only registered, active Hermes projects are selectable. Excluded projects skip Jev on main turns and use the configured default delegation route for subagents. Selection is per profile.

## Pinning a model per project

When the user asks to pin (고정) a model for a project, call `jev_router_models action=pins_widget` and display its `show` line alone. When a hidden turn starts `jev-router pins save `, parse the JSON object after it (`{project_id: "provider/model"}`, every pinned project) and call `jev_router_models action=pins_save` with `pins` set to it, then report the result. A pinned project's main turns and subagents run only that model: Jev, `#name`/`#sub:` tags, `jev_model`, quota and the configured `local_alias` are ignored, and subagent fallbacks are cleared. Choices are every local `model_aliases` entry (stored as `local:<alias>`) plus the allowed list. A local pin moves the main-turn agent onto that alias' endpoint; for subagents it takes the local lease and budget check like `#sub:<local>` and refuses (never reroutes) when busy. A project is either excluded or pinned: saving one removes the project from the other (the later save wins). Main-turn pins need main routing on (`enabled`); subagent pins need `delegation.backend: jev`.

## Updating the list after first setup

The user can re-pick at any time: `/jev model` (a choice loop, no agent turn) or ask you to reopen the picker
(`action=widget`, saved list and local model preselected). The local model is not part of the allowed list: it is a
Hermes `model_aliases` entry with `base_url` (see `local` in `action=available`), stored as `local_alias`.

The AA refresh (Kanban job "JEV router 모델 재선정", run when the user moves its card to Ready) updates the list
without the picker. It applies only firm recommendations (add / replace A→B / remove), keeps "검토" items as they
are, uses only models in `action=available`, backs up `candidates.json` first, and refuses to save an empty or
single-provider list. If the user names models to add or remove in chat, apply that with `action=save`.

The list lives at `$HERMES_HOME/jev-router/candidates.json`, one per profile. AA scores need `AA_API_KEY` in `.env`
(cached for 24h). Quota comes from `hermes usage --json` (cached for 5 minutes). Routing never waits for a refresh:
it uses the cached copy and refreshes in the background.

## Extra per-evaluation scores (refresh ONLY when the user asks)

The free AA API has no coding or agentic index for most models. The user keeps per-evaluation scores
(Terminal-Bench, SciCode, GDPval, ...) in `$HERMES_HOME/jev-router/aa-extra.json`, and Jev's option lines include
them. This file is personal, non-commercial data and is never collected automatically. Refresh it only when the
user asks, for example because models changed or new scores are needed:
1. Make sure Aside works (`aside --version`). Use `aside repl` (no Aside model needed); `aside exec` is slow on
   these chart-heavy pages.
2. Open AA comparison pages for pairs of the allowed models at the current effort:
   `https://artificialanalysis.ai/models/comparisons/<slugA>-vs-<slugB>`, where slugs come from `aa_slug`, e.g.
   `gpt-6-1-sol-medium`. Read `table tr` cells. Map columns by the header model names, not by URL order: the site
   reorders them. Since 2026-11 one page lists every effort of both families, so base slugs (`gpt-6-2-sol-vs-
   claude-fable-5-2`) are enough; models AA marks deprecated return 404 there. Poll for `table tr` (up to ~30 s)
   instead of one fixed sleep. `source/aa_refresh/` (fetch_compare.sh → build_extra.py → write_extra.py) does
   this; write_extra.py backs up the old file and keeps deprecated models' old values tagged with their date.
3. Write `{"source", "fetched", "effort", "scores": {slug: {"Terminal-Bench 4.0": "53%", ...}}}` with the
   displayed strings. Cross-check one model that appears on two pages. Close the AA tabs you opened.
4. Tell the user the fetch date and any values marked "Under review".

## Delegating

1. Answer directly, without delegating, for trivial chat or quick lookups.
2. Call `delegate_task` as usual. Do not pass a model: Jev picks it. Only if the user named a model, set that task's
   `jev_model` to its allowed id `provider/model`.
3. Add the backend's `NEEDS_INPUT:` line to each task's `context`. When a result starts with `NEEDS_INPUT:`, ask the
   user with `clarify`, then run that task again with what the child already did plus `User answer: ...` in
   `context`.
4. Report each result's `route` (label = Jev confidence and runner-up, plus the provider/model/effort it ran on).

## Local model (subagents only, when `local_alias` is set)

The local model (a `model_aliases` entry on a llama-server or Splash server; currently `local-glimmer`, Muse Glimmer 1.5 on
llama.cpp port 8081) saves subscription tokens and takes one task at a time. Jev never picks it for main
turns; only a project pin (`local:<alias>`) runs a main turn locally. It needs `delegation.backend: jev`: with
`default` Hermes never calls Jev, so `local_alias` has no effect. Older records mention GLM-5.3-Flash
(`local-flash`, `#sub:flash`, 65,536-token slot); that setup is retired.

**Division of work: you design and review, the local model implements.** It does well on implementation whose design
is already fixed and poorly on finding where or why to change code. Before an `L` task, write a task card in
`context`:

```
Files you may change: <paths>            (everything else is read-only)
Interface: <signatures / CLI / data format the code must match>
Acceptance criteria: <expected behavior, errors and regressions to check>
Rules: preserve existing behavior and error handling; no new dependencies or writes outside the allowed files
Test command: <cmd>                      (tests you wrote first, or existing tests)
```

1. **Tier**: use `L` (local first) for low- to medium-complexity implementation when you fixed the design and will
   verify it. This includes multi-file work such as a specified CLI change spanning the parser, report, CLI and tests.
   Keep the scope reviewable (typically up to 4 files; guidance, not an enforced limit). Split larger work into
   independent cards or use `F`. Use `F` for unresolved design, ambiguous specs, root-cause analysis, security/auth/crypto,
   DB migrations, destructive ops, concurrency, and user-facing Korean docs. `A` or omitted means Jev decides,
   not medium difficulty. Keep independent acceptance tests out of the child’s view when possible.
2. **No `Test command:` line = never local automatically** (label `로컬 불가(테스트 명령 없음)`), whatever the tier
   or quota. Manual `#sub:<local>` tags and project pins are explicit choices and skip this rule. Otherwise every
   task goes local when all subscription providers are under 20% quota; `F` never does.
3. The local model is skipped (label `로컬 불가(<reason>)`) while a media job holds `local_media_lock`, another
   delegated task holds the local lease, or the server is down/busy. There is no queue: an auto-routed task goes to a
   cloud model, while `#sub:<local>` and a local pin are refused. Send at most one `L` task per batch; the rest go
   to frontier. The lease does not cover sessions that chose the local model directly, Kanban jobs on the same
   server, or two processes (Desktop and gateway) claiming at the same instant; those cases queue inside the server.
   Jev Router uses one `local_alias` and never switches or starts the server. It tokenizes the full task goal and
   context at the configured local server and reserves 8,192 tokens from the slot's context (992,000 task tokens with
   the current 1,000,192-token Glimmer slot). A Splash server (no `/slots`) is read from `/status` as one slot. An oversized or unmeasurable task is excluded even with `L` or low quota. Files
   read later, tool results and accumulated history are not part of this check.
4. **Verify and escalate**: a route label starting with `로컬` means the task was assigned locally. Never accept the
   child's own "tests pass" report. (a) Run the test command (and your hidden tests) yourself. (b) `git status` /
   `git diff --stat`: only the allowed files changed. Check successful tool writes when available; temporary out-of-scope
   scripts might not appear in Git. (c) Read the diff for scope creep, swallowed errors, duplication and needless code. On a test failure re-run once with `jev_tier: L` and the failing output in context; on a second
   failure, timeout (2 h, `delegation.child_timeout_seconds`), `NEEDS_INPUT:`, no change or edits outside the allowed
   files, clean up only the local edits while preserving existing user changes, then re-run with `jev_tier: F` plus
   the local attempt's notes. When the lease is linked to that child, completion writes a `kind=local_done` row in
   `usage.jsonl` (child status, seconds, `write_file`/`patch` targets); `/jev report` counts them. Terminal edits may
   be missing, failed writes may appear, and the status is not proof that your tests passed.
5. After updating the plugin, restart the process that serves the conversation: the gateway for gateway-backed
   sessions, or the local desktop runtime (quit and reopen the app). A new chat in an old process won't reload it.

## Manual model tags

The user can name a model in the message; Jev is then not asked for that turn or task.
- Main turn: `#<name>` in the user message, e.g. `#gpt-6-sol 설계 검토`. Allowed cloud models only; a local name is refused.
- Subagent: `#sub:<name>` in the task goal or context, e.g. `#sub:glimmer 테스트 작성`. Use the `local_alias` without
  its `local-` prefix (`local-glimmer` → `glimmer`) or an allowed cloud short name.
- Unknown names on the main turn are ignored (ordinary hashtags). An unknown `#sub:` name refuses the task.
  When an explicit local choice is unavailable or over its input budget, refuse with the reason, never silently
  move it to Frontier. Full guide: README 「수동 모델 선택 태그」.

## Reports

`/jev report [24h|7d|30d|all]` (user-typed) or run `python3 $HERMES_HOME/plugins/jev-router/report.py --window 7d`
in the terminal when the user asks how routing went. For a daily report, the user can ask you to set up the cron
job in the plugin README (step 5): `--no-agent --script jev_report.py`, delivered to the origin chat.

## Pitfalls

- A route label `jev 실패(...) → 기본 경로` means Jev was not reachable (often `missing_key`): the task ran on the
  default delegation route. A header `⚠️ 라우팅 안 됨 · ...` means the main turn kept the session model. Report it.
- `delegate_task` refusing `jev_model` means the session's tools were built for another backend: tell the user to
  run `/jev setup` (applies from the next turn) or start `/new`.
- This Hermes has no `/delegation` command (Desktop: `unsupported_command`). To change the subagent backend use
  `/jev setup`, or on the Mac `hermes config set delegation.backend jev|default` (new sessions). Check it with
  `hermes config get delegation.backend`; do not tell the user to type `/delegation ...`.
- Main-turn routing spans every allowed provider; if Hermes internals change and the agent cannot be found it falls back to the session's provider.
- Subagents get a subset of tools and no memory. Put required paths and rules in `context`.
- `jev_router_models action=options` shows what Jev sees for subagent picks; use it to explain a choice.
