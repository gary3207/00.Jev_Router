# Manual Model Tag Guide (decision-router 0.15.0)

> 한국어: [MANUAL-MODEL-TAGS.md](MANUAL-MODEL-TAGS.md)

Use a `#` tag when you want to choose the model yourself instead of letting Jev choose.
Without a tag, Jev chooses as usual.

## 1. Examples

### Main conversation (this message only)

```
#gpt-6-sol 이 아키텍처의 약점을 찾아줘
#claude-opus-5-5 이 버그 원인을 같이 봐줘
```

- Use the name of a cloud model in the allowed list.
- It applies only to this turn. Jev decides again on the next turn.

### Subagent delegation (delegate_task)

```
#sub:glimmer slugify 함수와 테스트를 작성하고 실행해줘
#sub:claude-haiku-5-5 문서 오타 점검
```

- The tag is recognized anywhere in the delegated task's goal or context.
- The current local tag is `#sub:glimmer` (`local_alias: local-glimmer`). The old `#sub:qwen4`, `#sub:flash`, and `#sub:glm53` tags do not match the current local alias. For ordinary local-first delegation, see [local model delegation](../README.en.md#local-model-delegation-subagents-only) rather than forcing a manual tag.
- Sub tags work only when `delegation.backend: decision`. With `default`, Jev never sees delegations, including tagged ones. To enable it: `/router setup`, or on the Mac `hermes config set delegation.backend decision` (current Hermes has no `/delegation` command).

## 2. Name rules

| Scope | Recognized names |
|---|---|
| Main `#name` | A cloud model in the allowed list: the model-name suffix (`gpt-6-sol`) or the full `provider/model` |
| Sub `#sub:name` | The cloud names above, or `local_alias` without its `local-` prefix (`local-glimmer` → `glimmer`) |

- If two models share a short name, that short name is not recognized. Use the full `provider/model` instead.
- Using `#glimmer` in the main conversation refuses the local choice and answers with the session model. The old `#flash` and `#glm53` are ignored like ordinary hashtags.

## 3. What happens

| Case | Result | Label |
|---|---|---|
| Main `#gpt-6-sol` | This turn runs on GPT-6 Sol; Jev is not called | `⚙️ gpt-6-sol · … · 수동 #gpt-6-sol` |
| Sub `#sub:claude-haiku-5-5` | Delegated to that cloud model; Jev is not called | `router: 수동 선택 #sub:claude-haiku-5-5` |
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
| Main `⚠️ 라우팅 안 됨 · 메인 대화는 로컬 모델 태그(#이름)를 지원하지 않습니다` | A local name was used in the main conversation | Use a cloud name, or send without a tag |
| Main `… 이 세션에서 쓸 수 없습니다` | That model is unavailable through the current session's provider | Use it in another session, or check the allowed list |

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

- Jev's main-conversation routing does not support local tags. Use a project model pin to run main conversations locally.
- A Glimmer slot with a 1,000,192-token context leaves 992,000 input tokens (1,000,192 − 8,192). Only the initial `goal` and `context` are checked. Files read or tool results produced during the run are not guaranteed to fit.
- Manual choices are logged as `manual`, but reports do not count them separately from other delegations.
