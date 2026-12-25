# Manual Model Tag Guide (decision-router 0.22.0)

> 한국어: [MANUAL-MODEL-TAGS.md](MANUAL-MODEL-TAGS.md)

Use a `#` tag when you want to choose the model yourself instead of letting Jev choose.
Add `@effort` (low, medium, high, xhigh) after the name if you want. A sentence such as "Opus 5.6 xhigh로 해줘" works too ([README](../README.en.md#naming-a-model-and-effort)); tags also work while the Decision API is down.

## 1. Examples

### Main conversation (this message only)

```
#gpt-6-sol 이 아키텍처의 약점을 찾아줘
#claude-opus-5-5@xhigh 이 버그 원인을 같이 봐줘
```

- Use the name of a cloud model in the allowed list, or the local name (`#glimmer`). Without an effort, the configured default applies.
- It applies only to this turn. If the next message is a follow-up, the same cloud model is kept; a new topic is routed again.

### Subagent delegation (delegate_task)

```
#sub:glimmer slugify 함수와 테스트를 작성하고 실행해줘
#sub:claude-haiku-5-5@high 문서 오타 점검
```

- The tag is recognized anywhere in the delegated task's goal or context.
- The current local tag is `#sub:glimmer` (`local_alias: local-glimmer`). The old `#sub:qwen4`, `#sub:flash`, and `#sub:glm53` tags do not match the current local alias. For ordinary local-first delegation, see [local model delegation](../README.en.md#local-model-delegation-subagents-only) rather than forcing a manual tag.
- Main-turn tags do not apply when the input or conversation context contains an image. To use a different model, select it in Hermes before sending the image.
- Sub tags work only when `delegation.backend: decision`. With `default`, Decision Router never sees delegations, including tagged ones. To enable it: `/router setup`, or on the Mac `hermes config set delegation.backend decision` (current Hermes has no `/delegation` command).

## 2. Name rules

| Scope | Recognized names |
|---|---|
| Main `#name` | A cloud model in the allowed list, or `local_alias` without its `local-` prefix: the model-name suffix (`gpt-6-sol`) or the full `provider/model` |
| Sub `#sub:name` | The cloud names above, or `local_alias` without its `local-` prefix (`local-glimmer` → `glimmer`) |

- If two models share a short name, that short name is not recognized. Use the full `provider/model` instead.
- The old `#flash` and `#glm53` are ignored like ordinary hashtags.

## 3. What happens

| Case | Result | Label |
|---|---|---|
| Main `#gpt-6-sol` | This turn runs on GPT-6 Sol; Jev is not called | `⚙️ gpt-6-sol · … · 수동 #gpt-6-sol` |
| Sub `#sub:claude-haiku-5-5` | Delegated to that cloud model; Jev is not called | `router: 수동 선택 #sub:claude-haiku-5-5` |
| Main `#glimmer`, local server idle | This turn runs on the local model | `⚙️ Muse-Glimmer-1.5 · … · 수동 #glimmer` |
| Sub `#sub:glimmer`, local server idle and within the input budget | Delegated to Glimmer; Jev is not called | `로컬(수동 #sub:glimmer)` |

## 4. Refusals

A refused delegation does not start, and the parent agent receives the reason. The task is never silently moved to another model.

| Message | Cause | What to do |
|---|---|---|
| `#sub:이름: 허용 목록 또는 로컬 별칭에 없는 이름입니다` | Unsupported name (for example `#sub:flash`, `#sub:glm53`) | Use `#sub:glimmer` or an allowed cloud tag |
| `#sub:glimmer: 로컬 불가(다른 요청 처리 중)` or `로컬 불가(다른 위임 처리 중)` | The local server handles one task at a time and is busy (no queue) | Retry later, or remove the tag to delegate to a cloud model |
| `#sub:glimmer: 로컬 불가(미디어 작업 중)` | A media job holds the local lock | Retry after the media job finishes |
| `#sub:glimmer: 로컬 불가(문맥 한도 초과: …)` | `goal` and `context` exceed the local server's input budget | Shorten the input, or remove the tag to delegate to a cloud model |
| `#sub:glimmer: 로컬 불가(서버 응답 없음)` or `로컬 불가(토큰 수 확인 실패)` | The server, `/slots` (`/status` for Splash), or `/tokenize` is unavailable | Check the server, or remove the tag |
| Main `⚠️ 라우팅 안 됨 · 수동 #glimmer: 로컬 불가(…)` | The local server is busy or not responding | The current model answers; retry later |
| Main `… 전환할 수 없습니다(세션 에이전트 없음)` | The session cannot be moved to that model | Use it in another session |

## 5. Rule summary

- **Only known names are tags.** Unknown hashtags such as `이슈 #12` are ignored, as is `#` inside paths (`/docs#x`) or URLs.
- **Only the first main tag is used.** If there are several, the first one applies.
- **Tags are not removed.** The model receives the message with the tag intact. Subtask goals are also passed unchanged.
- **Do not use `/`.** It can be confused with Hermes commands (`/...`) and paths.
- **No Jev decision is logged.** Manual choices are recorded in `usage.jsonl` with a `manual` marker (subagents). Main turns show `수동` in the label.

## 6. Checks

After changing the plugin, restart the process serving that conversation. On the current Mac setup, Desktop conversations and `hermes chat -q` go through the gateway, so run `hermes gateway restart` in a Mac terminal or reopen the app. Without a restart, the old code keeps running. Restarting the gateway from inside a Desktop conversation can cut off the current turn. If a tag is ignored, no `"manual"` line appears in `~/.hermes/decision-router/usage.jsonl`.

1. Unit tests:
   ```
   cd source/decision-router
   python3 -m unittest discover -s tests
   ```
2. Main tag: in a new session, send `#gpt-6-sol 한 줄로 답해줘` and check that the reply header contains `수동 #gpt-6-sol`.
3. Sub tag (cloud): put `#sub:claude-haiku-5-5` in one delegation and check that the label is `수동 선택 #sub:claude-haiku-5-5`.
4. Sub tag (local): with the Glimmer server (8081) idle, send a short `#sub:glimmer` task and check for `로컬(수동 #sub:glimmer)`. `#sub:flash` should produce an allowed-list error.

## 7. Known limits

- Naming the local model in the main conversation applies to one turn. To keep using it, pin the project to it.
- A Glimmer slot with a 1,000,192-token context leaves 992,000 input tokens (1,000,192 − 8,192). Only the initial `goal` and `context` are checked. Files read or tool results produced during the run are not guaranteed to fit.
- Manual choices are logged as `manual`, but reports do not count them separately from other delegations.
