# 수동 모델 선택 태그 가이드 (decision-router 0.22.0)

> English: [MANUAL-MODEL-TAGS.en.md](MANUAL-MODEL-TAGS.en.md)

Jev가 고르는 모델 대신 내가 고른 모델로 작업하고 싶을 때 `#` 태그를 씁니다.
이름 뒤에 `@effort`(low, medium, high, xhigh)를 붙일 수 있습니다. 태그 대신 "Opus 5.6 xhigh로 해줘"처럼 문장으로 써도 됩니다([README](../README.md#모델과-effort-직접-지정)). 태그는 Decision API가 멈췄을 때도 동작합니다.

## 1. 사용 예

### 메인 대화 (이번 메시지 한 턴)

```
#gpt-6-sol 이 아키텍처의 약점을 찾아줘
#claude-opus-5-5@xhigh 이 버그 원인을 같이 봐줘
```

- 허용 목록에 있는 클라우드 모델 이름이나 로컬 이름(`#glimmer`)을 씁니다. effort를 쓰지 않으면 기본 설정을 씁니다.
- 이번 턴 하나에만 적용됩니다. 다음 메시지가 이어지는 말이면 같은 클라우드 모델을 유지하고, 새 주제면 다시 고릅니다.

### 서브에이전트 위임 (delegate_task)

```
#sub:glimmer slugify 함수와 테스트를 작성하고 실행해줘
#sub:claude-haiku-5-5@high 문서 오타 점검
```

- 위임 작업의 목표(goal)나 컨텍스트(context) 어디에 있어도 인식합니다.
- 현재 로컬 태그는 `#sub:glimmer`입니다(`local_alias: local-glimmer`). 예전 `#sub:qwen4`, `#sub:flash`, `#sub:glm53`은 현재 로컬 별칭에 해당하지 않습니다. 일반적인 로컬 우선 위임은 수동 태그 대신 [위임 경로 안내](../README.md#로컬-모델-위임-하위-에이전트-전용)를 따릅니다.
- 메인 턴의 입력이나 전달된 대화 문맥에 이미지가 있으면 메인 태그는 적용되지 않습니다. 다른 모델을 쓰려면 이미지를 보내기 전에 Hermes에서 직접 선택하세요.
- 서브 태그는 `delegation.backend: decision`일 때만 동작합니다. `default`이면 태그를 포함해 Decision Router가 위임을 보지 않습니다. 켜기: `/router setup` 또는 Mac에서 `hermes config set delegation.backend decision`(`/delegation` 명령은 현재 Hermes에 없음).

## 2. 이름 규칙

| 적용 | 인식되는 이름 |
|---|---|
| 메인 `#이름` | 허용 목록의 클라우드 모델, 또는 `local_alias`에서 `local-`를 뺀 이름. 모델명 뒷부분(`gpt-6-sol`)이나 `provider/model` 전체 |
| 서브 `#sub:이름` | 위의 클라우드 이름, 또는 `local_alias`에서 `local-`를 뺀 이름(`local-glimmer` → `glimmer`) |

- 두 모델이 같은 짧은 이름을 가지면 그 이름은 인식하지 않습니다. 이때는 `provider/model` 전체를 쓰세요.
- 예전 `#flash`, `#glm53`은 일반 해시태그처럼 무시합니다.

## 3. 무엇이 일어나는가

| 상황 | 결과 | 라벨 |
|---|---|---|
| 메인 `#gpt-6-sol` | 이번 턴을 GPT-6 Sol로 실행, Jev 미호출 | `⚙️ gpt-6-sol · … · 수동 #gpt-6-sol` |
| 서브 `#sub:claude-haiku-5-5` | 해당 클라우드 모델로 위임, Jev 미호출 | `router: 수동 선택 #sub:claude-haiku-5-5` |
| 메인 `#glimmer`, 로컬 서버 유휴 | 이번 턴을 로컬 모델로 실행 | `⚙️ Muse-Glimmer-1.5 · … · 수동 #glimmer` |
| 서브 `#sub:glimmer`, 로컬 서버 유휴·입력 예산 이내 | Glimmer로 위임, Jev 미호출 | `로컬(수동 #sub:glimmer)` |

## 4. 거부되는 경우

거부하면 위임이 시작되지 않고, 부모 에이전트가 이유를 받습니다. 다른 모델로 몰래 바꾸지 않습니다.

| 메시지 | 원인 | 할 일 |
|---|---|---|
| `#sub:이름: 허용 목록 또는 로컬 별칭에 없는 이름입니다` | 지원하지 않는 이름(예: `#sub:flash`, `#sub:glm53`) | `#sub:glimmer` 또는 허용된 클라우드 태그 쓰기 |
| `#sub:glimmer: 로컬 불가(다른 요청 처리 중)` 또는 `로컬 불가(다른 위임 처리 중)` | 로컬 서버가 한 번에 1건만 처리하며 사용 중(대기열 없음) | 잠시 후 다시 보내거나 태그를 빼서 클라우드로 위임 |
| `#sub:glimmer: 로컬 불가(미디어 작업 중)` | 미디어 작업이 로컬 잠금을 잡음 | 미디어 작업이 끝난 뒤 다시 보내기 |
| `#sub:glimmer: 로컬 불가(문맥 한도 초과: …)` | `goal`·`context`가 로컬 서버의 입력 예산을 초과 | 입력을 줄이거나 태그를 빼서 클라우드로 위임 |
| `#sub:glimmer: 로컬 불가(서버 응답 없음)` 또는 `로컬 불가(토큰 수 확인 실패)` | 서버나 `/slots`(Splash는 `/status`)·`/tokenize` 사용 불가 | 서버를 확인하거나 태그를 빼기 |
| 메인 `⚠️ 라우팅 안 됨 · 수동 #glimmer: 로컬 불가(…)` | 로컬 서버가 사용 중이거나 응답하지 않음 | 현재 모델이 답함. 잠시 후 다시 보내기 |
| 메인 `… 전환할 수 없습니다(세션 에이전트 없음)` | 그 모델로 세션을 옮길 수 없음 | 다른 세션에서 쓰기 |

## 5. 규칙 요약

- **아는 이름만 태그입니다.** `이슈 #12`처럼 모르는 해시태그는 무시합니다. 경로(`/docs#x`)나 URL 속 `#`도 무시합니다.
- **메인 태그는 첫 번째 것만 씁니다.** 여러 개 쓰면 앞에 있는 것이 적용됩니다.
- **태그는 지우지 않습니다.** 모델은 태그가 붙은 문장을 그대로 받습니다. 서브 작업의 goal도 그대로 전달됩니다.
- **`/`는 쓰지 않습니다.** Hermes 명령(`/...`)과 경로와 겹쳐 잘못 인식될 수 있습니다.
- **Jev 판단 로그는 남지 않습니다.** 수동 선택은 `usage.jsonl`에 `manual` 표시와 함께 기록됩니다(서브). 메인 턴은 라벨에 `수동`이 붙습니다.

## 6. 점검 방법

플러그인 변경 후에는 그 대화를 처리하는 프로세스를 재시작해야 합니다. 현재 Mac 환경에서는 Desktop 대화와 `hermes chat -q`가 gateway를 거치므로 Mac 터미널에서 `hermes gateway restart`를 실행하거나 앱을 다시 켭니다. 재시작하지 않으면 예전 코드가 계속 돕니다. Desktop 대화 안에서 gateway를 재시작하면 현재 턴이 끊길 수 있습니다. 태그가 무시되면 `~/.hermes/decision-router/usage.jsonl`에 `"manual"` 줄이 생기지 않습니다.

1. 단위 테스트:
   ```
   cd source/decision-router
   python3 -m unittest discover -s tests
   ```
2. 메인 태그: 새 세션에서 `#gpt-6-sol 한 줄로 답해줘`를 보내고, 응답 머리글에 `수동 #gpt-6-sol`이 있는지 확인합니다.
3. 서브 태그(클라우드): 위임 한 건에 `#sub:claude-haiku-5-5`를 넣고, 라벨이 `수동 선택 #sub:claude-haiku-5-5`인지 확인합니다.
4. 서브 태그(로컬): Glimmer 서버(8081)가 유휴 상태에서 짧은 `#sub:glimmer` 작업을 보내 `로컬(수동 #sub:glimmer)`를 확인합니다. `#sub:flash`는 허용 목록 오류가 나야 합니다.

## 7. 알려진 한계

- 메인 대화의 로컬 지정은 한 턴만 적용됩니다. 계속 로컬로 쓰려면 프로젝트 모델 고정을 씁니다.
- Glimmer 슬롯이 1,000,192토큰이라면 입력 예산은 992,000토큰(1,000,192 − 8,192)입니다. 초기 `goal`·`context`만 확인합니다. 실행 중 읽는 파일이나 도구 결과까지 문맥에 들어간다는 보장은 아닙니다.
- 수동 선택은 로그에는 `manual`로 남지만 리포트 집계에서는 일반 위임과 구분하지 않습니다.