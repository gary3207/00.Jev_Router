# 00.Decision_Router

> English: [README.en.md](README.en.md)

**사용자가 허용한 모델** 중에서 일에 맞는 모델과 reasoning effort를 고릅니다. 일의 성격은 Decision API(지금은 TypeSafe **Jev**)가 판단합니다. 대상은 두 가지입니다.

| 대상 | 방식 | 모델 범위 |
|---|---|---|
| **메인 대화의 매 턴** | `pre_llm_call` hook이 턴마다 1회 Jev에 카테고리·난이도·중요도를 물음 → 코드가 A/B 시험·AA 점수·비용·잔량으로 모델과 effort를 선택([규칙](#모델-선택-규칙-0220-0230)) → 다른 provider면 세션 agent를 옮김([아래](#메인-턴의-provider-전환-060)) → `llm_request` middleware가 적용 | 모든 허용 모델(provider 혼합) |
| **하위 에이전트 작업** (`delegate_task`) | 사용자가 모델을 지정했으면 그 모델. 아니면 delegation backend `decision`(`delegation.backend: decision`)가 작업마다 메인 대화와 [같은 규칙](#모델-선택-규칙-0220-0230)으로 고름 | 모든 허용 모델(provider 혼합) + 로컬 모델 |

점수는 직접 시험한 [A/B 결과](https://github.com/gary3207/00.Model_AB_Test)와 Artificial Analysis(AA)를 씁니다. 메인 턴의 일부 방식은 [okjpg/jev-hermes-router](https://github.com/okjpg/jev-hermes-router)(MIT)에서 가져왔습니다(아래 출처).

- **이어가는 말은 모델 유지**: "ok", "진행해" 같은 후속 메시지에서는 직전 모델과 effort를 유지해 cache를 지킵니다. 더 강한 모델이 필요할 때만 올립니다.
- **위험한 작업은 강한 모델로**: 전송·삭제·배포·결제·계약처럼 틀리면 피해가 큰 일은 쉬워 보여도 통과선을 높입니다.
- **fail-open**: 키가 없거나, Jev가 시간 초과(1.5초) 또는 오류를 내거나, 플러그인 오류가 나면 요청을 바꾸지 않고 응답 위에 `⚠️ 라우팅 안 됨 · <사유>` 한 줄을 붙입니다.
- **표시줄**: 응답 위에 `⚙️ gpt-6.1-terra · effort medium · 코딩 · 난이도 2 · 중요도 보통 · 이어감 · 190ms` 형식의 한 줄을 붙입니다. `/router quiet`로 숨길 수 있습니다.
- **작업 중 표시(Desktop, 선택 설치)**: 답변을 기다리는 동안 입력창 위에 `⚙️ 선택된 모델: …`을 보여 줍니다. 시작할 때 고른 모델이며, 실제로 쓴 모델은 응답 위 표시줄에서 확인합니다. [설치](#6-작업-중-모델-표시-desktop-선택)
- **기록·리포트**: 실제로 쓴 모델·토큰·cache를 `$HERMES_HOME/decision-router/usage.jsonl`에 기록합니다. `/router report [24h|7d|30d|all]`로 세션 모델 대비 비용 절감을 추정합니다. 비용은 AA 정가 기준입니다.
- **하위 에이전트**: Hermes 기본 `delegate_task`의 병렬 실행, `output_schema`, 진행 표시를 유지합니다. 사용자가 모델을 지정하면 `decision_model`(허용 목록만 가능)과 `decision_effort`를 씁니다. Jev 호출이 실패하면 난이도 5 작업으로 보고 고르므로, 약한 모델로 떨어지지 않습니다.

### 명령 `/router`
| 명령 | 동작 |
|---|---|
| `/router` | 상태, 최근 결정, 최근 7일 위임 지표와 24시간 리포트 |
| `/router setup` | Jev 키 확인과 시험 호출 → 메인 턴 라우팅 켜기 → `delegation.backend: decision` 설정 |
| `/router model` | 허용 모델·로컬 모델을 처음 설정할 때처럼 다시 고름(프로바이더 선택 → 모델을 고르면 허용/해제 → 저장). 에이전트 턴 없이 동작하며, 선택 창을 쓸 수 없는 화면에서는 아무것도 바꾸지 않음 |
| `/router doctor` | 키(값은 표시하지 않음)·Jev 응답·허용 모델·AA·backend 점검 |
| `/router on` / `/router off` | 메인 턴 라우팅 켜기/끄기 |
| `/router quiet` | 표시줄과 작업 중 표시 숨기기/보이기 |
| `/router context on\|off` | 직전 사용자 메시지 2개를 Jev에 보낼지 여부 |
| `/router report [기간]` | 사용 리포트 |

## 모델 선택 규칙 (0.22.0, 0.23.0)

메인 대화는 턴마다, 위임은 작업마다 Decision API(지금은 Jev)를 **한 번** 불러 일의 성격만 판단하고, 모델과 effort는 코드(`selection.py`)가 고릅니다. 위임에는 0.23.0부터 적용합니다.

| API가 판단하는 것 | 값 |
|---|---|
| 카테고리 | 코딩, 추론, 요약, 분류, 기타 |
| 난이도 | 1~5 (A/B 시험의 L1~L5와 같은 눈금) |
| 중요도 | 낮음, 보통, 높음(발송·배포·삭제·결제·계약처럼 되돌리기 어려움) |
| 이어지는 대화인가, 빨리 해 달라는 요청인가 (메인 대화만) | 예/아니요 |
| 모델을 지정한 것인가 (메인 대화만) | 직접 수행, 위임, 언급만 (메시지에 모델 이름이나 effort가 있을 때만 물음) |

모델·effort 조합은 아래 기준을 **차례로** 통과해야 합니다. 점수를 섞지 않습니다.

1. **쓸 수 있는가**: 허용 목록에 있고, 구독 잔량이 5% 이상(다른 구독에 여유가 있을 때).
2. **A/B 시험**: 같은 카테고리의 해당 난이도 이하 문항에서, 가장 잘한 조합보다 오답이 1개 이내로 많음. 형식만 틀린 답은 정답으로 셉니다. 네 영역 밖의 일은 이 단계를 건너뜁니다.
3. **AA 지수**: 코딩은 엔지니어링 지수, 나머지는 종합 지수가 통과선 이상. `필요 점수 = 난이도 + 중요도(0~2) − 1`이고, 중요도가 높으면 최소 4입니다.

   | 필요 점수 | 1 | 2 | 3 | 4 | 5 | 6 |
   |---|---|---|---|---|---|---|
   | 최고 지수 대비 | 15% | 30% | 45% | 59% | 72.5% | 90% |
4. **구독 균형**: 주간 잔량이 20%p 이상 뒤처진 구독은, 다른 구독에도 통과한 모델이 있으면 아껴 둡니다(표시: `구독 균형`).
5. **최저가**: 남은 것 중 AA의 작업당 비용이 가장 낮은 것. 빠른 처리를 요청했으면 4번을 건너뛰고 소요시간이 가장 짧은 것(표시: `빠른 처리`).

A/B에서 측정하지 않은 조합은 측정한 조합이 하나도 통과하지 못할 때만 씁니다.

위임에만 있는 규칙입니다.

- **로컬 모델도 후보**: 비용을 0으로 보므로 기준을 통과하면 먼저 뽑힙니다. 로컬을 사용할 수 없으면 클라우드 후보에서 다시 고릅니다. 실제 결과는 벤치마크와 구독 잔량에 따라 달라집니다.
- **빠른 처리**: 사용자가 메시지에서 빨리 해 달라고 했으면 그 요청에서 나가는 위임도 가장 빠른 모델로 갑니다.
- **판단 실패**: Jev가 응답하지 않으면 기타 · 난이도 5 · 중요도 보통으로 보고 고릅니다. 허용 모델에 AA 점수가 하나도 없으면 Hermes 기본 위임 경로를 씁니다.

### 모델과 effort 직접 지정

| 요청 | 처리 |
|---|---|
| "이 검토는 오퍼스 5.6 하이로 해줘" | 메인 대화가 그 모델·effort로 답함 |
| "Opus 5.6 xhigh로 위임해줘" | 이 요청에서 나가는 하위 작업을 그 모델·effort로 실행 |
| "소넷으로 요약해줘" | Sonnet 고정, effort는 기준을 통과하는 가장 싼 단계 |
| "effort xhigh로 검토해줘" | xhigh 고정, 모델은 규칙대로 |
| "로컬로 해줘", "글리머로 해줘" | 이번 턴만 로컬 모델로 실행. 쓸 수 없으면 이유를 표시 |
| "Opus랑 Sol 중 뭐가 나아?" | 언급이므로 평소 규칙 |
| 허용 목록에 없는 모델·버전 | 다른 모델로 바꾸지 않음. 메인은 현재 모델로 답하며 이유를 표시하고, 위임은 거부 |

구독에서 max를 쓸 수 없어 "max"는 xhigh로 실행합니다. "Opus 말고 다른 모델로" 같은 제외 요청은 지원하지 않습니다. "하이쿠로 고쳐줘"처럼 시 이름과 겹치는 말은 언급으로 읽힐 수 있으니 "하이쿠 모델로"라고 쓰거나 태그를 쓰세요.

### 다른 Decision API로 바꾸기

같은 형식(질문 유형 `noul`·`choice`·`score`)을 받는 API라면 설정만 바꿉니다. 형식이 다르면 `decision.py`를 고칩니다.

```yaml
plugins:
  entries:
    decision-router:
      settings:
        api_url: https://...
        api_model: <모델 이름>
        api_key_env: <.env의 키 이름>
```

## 메인 턴의 provider 전환 (0.6.0)

0.5.0까지 메인 턴은 **세션 provider 안에서만** 모델을 바꿀 수 있었습니다. middleware는 이미 만들어진 요청의 `model` 문자열만 바꿀 수 있고, API 클라이언트·인증·`api_mode`는 provider에 묶여 있기 때문입니다. 0.6.0부터는 Jev가 다른 provider의 모델을 고르면 세션 agent를 그 provider로 옮깁니다. 예를 들어 Anthropic 세션에서 Jev가 `openai-codex/gpt-6.2-sol`을 고르면 그 턴은 Codex로 실행됩니다.

### 동작 순서
```
pre_llm_call (요청을 만들기 전)
  1. 턴 루프의 프레임에서 세션 agent를 찾음
  2. Jev에 일의 성격을 묻고, 코드가 허용 모델 중 모델과 effort를 고름
  3. 고른 모델이 다른 provider면 hermes_cli.model_switch.switch_model()로 인증·base_url·api_mode를 해석하고
     agent.switch_model()로 클라이언트를 다시 만듦 (/model 명령과 같은 경로)
llm_request middleware
  4. 이미 내려진 결정을 읽어 요청의 model/effort만 적용 (같은 턴의 도구 호출 반복은 Jev를 다시 부르지 않음)
```

### 규칙
- **후보**: 허용 목록(`candidates.json`)의 모델. AA 지수나 비용이 없는 모델은 자동 후보에서 빠지고, 직접 지정하면 쓸 수 있습니다.
- **잔량**: 어떤 provider의 잔량이 5% 미만이면 다른 provider에 여유가 있을 때 후보에서 뺍니다. 모두 부족하고 로컬 모델이 설정돼 있으며 비어 있으면, 메인 턴과 위임을 로컬 모델로 보냅니다(메인 턴 표시: `잔량 부족 → 로컬`, 잔량이 회복되면 클라우드로 복귀). 로컬을 쓸 수 없거나 잔량을 모르면 클라우드 후보를 전부 유지합니다. 프로젝트 고정, 수동 태그, `decision_model`이 우선합니다.
- **점수 갱신**: A/B 결과와 AA는 24시간마다 다시 읽습니다. 실패하면 마지막 정상 데이터를 계속 쓰고, 7일이 넘으면 표시줄에 `A/B 점수 N일 전`처럼 표시합니다. A/B 문서 구조가 바뀌어 합계가 맞지 않으면 새 점수를 받아들이지 않습니다. 로컬 모델의 결과 행 이름은 `local_ab_name`으로 지정합니다.
- **위임의 표시**: 결과의 라벨에 `router 코딩 · 난이도 4 · 중요도 보통`처럼 판단 결과가 붙고, 로컬이면 `로컬(코딩 · 난이도 2 · 중요도 보통)`처럼 표시합니다.
- **비용 기준선**: `/router report`의 비교 기준은 provider를 옮겨 다녀도 **세션이 처음 시작한 모델**입니다. 사용자가 `/model`로 직접 바꾸면 그 모델이 새 기준이 되고, 이어가기 판단도 새로 시작합니다.
- **cache 비용 계산**: 실제 비용은 provider가 보고한 cache 토큰으로 계산합니다. cache 읽기는 입력가의 10%, cache 쓰기는 125%입니다(Anthropic 5분 TTL과 GPT-5.6+ 기준이며, AA에는 cache 가격이 없어 이 비율을 씁니다). 모델을 바꾼 턴의 첫 호출은 같은 모델이 cache를 유지했을 때와 비교한 손실을 `모델 전환 N턴에서 잃은 cache`로 따로 적습니다. 이 금액은 실제 비용에 이미 들어 있으므로 더하지 않습니다. 같은 provider 안의 모델 변경(예: Opus→Haiku)도 cache가 공유되지 않아 손실이 생깁니다.
- **전환 비용 (0.6.2)**: 새 주제에서 다른 모델이 뽑혀도 지금 모델이 기준을 통과하고, 새 모델에 cache를 다시 쓰는 비용(입력가의 125%)을 `SWITCH_HORIZON`(5턴) 안의 절감으로 회수하지 못하면 현재 모델을 유지하고 `전환비용 유지`를 붙입니다. 절감 = 캐시에 담긴 토큰 × 입력가 차이 × 0.1(cache 읽기)로, 출력 가격은 뺍니다. 빠른 처리 요청과 아껴 둘 구독의 모델에는 적용하지 않습니다.
- **이어가기**: 직전 모델이 후보에서 빠졌다면(예: 잔량 부족) 이어가기 규칙 없이 새로 고릅니다.
- **fail-open**: 전환이 실패하면 Hermes가 되돌리고, 그 턴은 원래 모델로 실행하며 표시줄에 `⚠️ 라우팅 안 됨 · provider 전환 실패(...)`를 남깁니다.
- **agent를 못 찾을 때**: 0.5.0 방식(세션 provider 안 라우팅)으로 자동 복귀합니다. 이때 후보는 세션 provider 모델로 한정됩니다.

### 알아둘 점
- **Hermes 비공개 내부에 의존합니다.** hook에는 agent가 전달되지 않아 `_collect_pre_llm_call_context` 프레임에서 찾습니다. 이 함수 이름이 바뀌면 위의 복귀 경로로 동작하며, Hermes가 hook에 agent를 넘겨주게 되면 `_find_agent`를 그 방식으로 바꿔야 합니다.
- **이미지 문맥이 있으면 현재 모델을 유지합니다.** 이번 입력이나 라우터에 전달된 대화 문맥에 이미지가 있으면 태그·프로젝트 고정·잔량 기반 전환을 포함한 메인 턴 라우팅을 건너뜁니다. Hermes가 라우팅 훅보다 먼저 이미지 토큰 비용을 계산하므로, Core 함수를 런타임에 교체하지 않고 현재 모델을 유지해 추정치가 어긋나는 일을 막습니다. 다른 모델로 이미지를 처리하려면 전송 전에 Hermes에서 모델을 선택하세요. 전달된 문맥에 이미지가 없으면 자동 선택이 다시 적용됩니다. 위임에는 별도 선택 규칙이 적용됩니다.
- **provider를 옮길 때마다 시스템 프롬프트와 prompt cache가 새로 만들어집니다.** 이어가는 말은 모델을 유지하는 기존 규칙이 이 비용을 줄입니다. 자주 오가는지는 `/router report`로 확인하세요. `모델 전환 N턴에서 잃은 cache` 줄이 그 비용입니다.
- **긴 대화 중간의 전환은 충분히 시험하지 않았습니다.** Anthropic의 서명된 thinking 블록과 Codex의 암호화된 reasoning 항목이 섞인 긴 기록, 도구 호출이 많이 쌓인 기록에서 전환하는 경우입니다.
- **이미 떠 있는 Hermes에는 재시작 후 적용됩니다.** 플러그인 코드는 프로세스 시작 시 한 번 읽습니다.

## 로컬 모델 위임 (하위 에이전트 전용)

자동으로 로컬 모델을 고르는 것은 하위 에이전트 위임뿐입니다. 메인 대화는 프로젝트 모델 고정(`local:<별칭>`), 직접 지정("로컬로 해줘", `#glimmer`), 모든 구독 잔량이 5% 미만일 때만 로컬 모델로 실행됩니다.

Hermes의 `model_aliases`에 llama-server 또는 Splash 모델을 등록하고 Decision Router의 `local_alias`로 지정합니다. 로컬 모델은 하나만 지정하며, Decision Router가 서버를 기동하거나 모델을 교체하지 않습니다. 현재 예시는 Muse Glimmer 1.5(`local-glimmer`, muse-inference 8081)입니다. 이전 기록의 Qwen4(Splash)와 GLM-5.3-Flash는 현재 기본 로컬 경로가 아닙니다.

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
  backend: decision          # 없으면 로컬 위임을 포함한 하위 에이전트 라우팅 전체가 동작하지 않음
```

### 한눈에 보기

어디로 보내는지는 위에서부터 먼저 맞는 줄로 정해집니다.

| 상황 | 하위 에이전트 위임 | 메인 대화 |
|---|---|---|
| 프로젝트 고정, 수동 태그, 문장 속 지정, `decision_model` | 지정한 모델 | 지정한 모델 |
| 모든 구독 잔량이 5% 미만 | 로컬 | 로컬(회복되면 클라우드로 복귀) |
| 그 밖의 경우 | [규칙](#모델-선택-규칙-0220-0230)에 따라 클라우드와 로컬 중에서 선택(쉬운 일은 로컬) | 같은 규칙으로 클라우드 중에서 선택 |

로컬이 사용 중이거나 응답하지 않으면 클라우드로 보냅니다. 단, 로컬을 직접 지정했으면 위임은 거부하고 메인은 이유를 표시합니다.

로컬이 실패했을 때의 승격은 다음과 같습니다.

| 로컬이 맡은 작업 | 클라우드로 올라가는 시점 |
|---|---|
| 테스트 명령이 있음 | 로컬 3회 실패 후 |
| 테스트 명령이 없음 | 로컬 1회 실패 후 |

올라간 뒤에는 구독 잔량이 부족해도 그 작업을 로컬로 되돌리지 않습니다. 실패는 자동으로 감지되지 않습니다. 부모가 결과를 검증해 실패로 기록하고 `decision_retry_of`로 재시도해야 횟수가 쌓입니다.

### 세부 규칙

- **전제 조건**: 로컬 위임은 `delegation.backend: decision`일 때만 동작합니다. `default`이면 Hermes가 Jev를 호출하지 않으므로 `local_alias`를 저장해도 로컬로 가지 않습니다. 확인: `hermes config get delegation.backend`.
- **역할 분담**: 메인 대화(상위 모델)가 설계하고 검수하며, 로컬 모델은 설계가 끝난 구현과 쉬운 일을 맡습니다. 구현을 위임할 때는 `context`에 작업 카드를 적습니다.
  ```text
  Files you may change: <경로>            (나머지는 읽기 전용)
  Interface: <시그니처·CLI·데이터 형식>
  Acceptance criteria: <기대 동작·오류·회귀 검증 기준>
  Rules: 기존 동작·오류 처리 유지, 새 의존성과 허용 밖 파일 쓰기 금지
  Test command: <명령>                    (상위 모델이 먼저 쓴 테스트 또는 기존 테스트)
  ```
- **난이도는 Jev만 판단**: 부모 에이전트가 로컬 우선(`L`)·자동(`A`)을 정하던 `decision_tier`는 0.23.0에서 없앴습니다. 예전 세션이 이 값을 보내도 무시합니다. 로컬을 꼭 쓰려면 `#sub:<로컬>` 태그를 씁니다. 모든 구독이 5% 미만이면 Jev를 묻지 않고 로컬로 보냅니다.
- **부모 지침**: Jev 위임과 로컬 모델을 쓰는 새 세션에서는 부모가 코드를 고치기 전에 설계가 끝난 구현을 위임하도록 안내합니다. 한두 줄·설정값 수정은 직접 합니다. Ponytail의 최소 변경 원칙과 부모의 검증 책임은 그대로입니다.
- **테스트 명령**: 구현 카드의 `goal`·`context`에는 `Test command: <명령>`(또는 `테스트 명령: <명령>`) 줄을 넣습니다. 없어도 로컬로 갈 수 있지만, 한 번 실패하면 바로 클라우드로 올라갑니다. 기존 `local_note`는 `decision_router_models action=options`에서 참고용으로 확인할 수 있습니다.
- **한 번에 1건 (대기열 없음)**: 로컬 서버는 한 번에 한 작업만 받습니다. `local_media_lock`, 위임 임대 또는 서버 상태(llama-server `/slots`, 404이면 Splash `/status`, 이것도 404이면 muse-inference로 보고 포트에 열린 연결)에서 사용 중·응답 없음이 확인되면 로컬을 제외합니다. 기다리지 않습니다: 자동 배정은 클라우드 모델로 가고, `#sub:<로컬>`·로컬 고정은 `로컬 불가(사유)`로 거부합니다. 임대는 `subagent_stop`에서 해제되며, 시작 못 한 임대는 120초 뒤, 시작한 임대는 2시간 10분 뒤 만료됩니다.
- **긴 입력**: 위임의 `goal`과 `context`를 설정된 로컬 서버의 `/tokenize`로 세고, `/slots`가 알려 준 빈 슬롯의 문맥 크기(Splash는 `/status`의 `maximum_context_tokens`, muse-inference는 `/v1/models`의 `context_length`이며 `/tokenize`가 없어 UTF-8 바이트 수를 토큰 수 상한으로 씀)에서 8,192토큰을 뺀 값을 입력 예산으로 씁니다. Glimmer 슬롯이 1,000,192토큰이라면 입력 예산은 **992,000토큰**입니다. 이를 넘거나 확인할 수 없으면 로컬을 제외하고, `#sub:glimmer`로 명시했다면 이유와 함께 거부합니다. 여유분은 시스템 프롬프트·도구·출력용이며 출력 상한은 아닙니다. 위임 후 읽는 파일·도구 결과·누적 이력은 사전에 측정할 수 없습니다.
- **검증·승격**: 부모가 테스트와 허용 파일 범위를 독립적으로 확인하고, 결과 라벨의 `Route-ID`를 `decision_router_models action=task_verify`에 `attempt_id`와 `passed`로 기록합니다. 실패하면 같은 카드와 실패 근거를 넘기면서 `decision_retry_of`에 직전 ID를 지정합니다. 로컬 시도 3회(최초 1회 + 재시도 최대 2회)가 실패하면 클라우드로 상향합니다. 테스트 명령이 없는 작업은 1회 실패로 상향합니다. 클라우드 모델이 실패했을 때도 같은 방법으로 재시도하며, 해당 작업에서 실패한 모델들을 후보에서 제외합니다. 후보가 없으면 중단합니다. 성공 판정은 로컬 결과에만 기록하면 됩니다. 로컬을 쓸 수 없어서 클라우드로 배정된 건은 로컬 실패로 세지 않습니다. 사용자의 답이 필요한 `NEEDS_INPUT`도 실패가 아닙니다. 파일 범위와 테스트 합격 여부는 부모가 판단합니다.
- **재시도·업그레이드**: 플러그인을 바꾼 뒤에는 다시 로드하고 새 세션에서 사용합니다. 부모 세션을 알 수 없어 추적할 수 없는 작업은 자동으로 로컬에 보내지 않습니다. 타임아웃이나 백그라운드 완료에 `Route-ID`가 빠지면 `decision_router_models action=task_attempts`에 원래 `goal`을 넣어 현재 세션에서 찾습니다. 자식이 질문했거나 Hermes가 실행 전에 거부했으면 각각 `task_verify`에 `disposition: needs_input` 또는 `not_started`를 기록합니다. `goal`은 유지하고 답변·보완 정보는 `context`에 넣어 최신 ID로 재개합니다. 두 경우 모두 실패 횟수와 모델 제외 목록을 그대로 유지합니다. 재시도에 `#sub:`나 `decision_model`을 함께 쓰면 거부합니다.
- **최근 7일 지표**: `/router` 및 `/router report 7d`에서 기록된 위임 시도 수(재시도 포함), 로컬이 맡은 비율, 검증된 첫 로컬 시도의 합격률을 봅니다. 미검증, 판정 없이 재개된 시도, 첫 시도 여부를 알 수 없는 이전 L 기록은 따로 표시합니다. `local_done`의 자식 종료 상태는 합격률에 쓰지 않습니다.
- **시범 운영 결과 (2026-12-16·19)**: 설계가 끝난 1~3파일 작업 12건에서 [Qwen4](Jev_Local_Pilot_20261216.md)와 Glimmer는 모두 첫 시도 11/12, 로컬 재시도 후 12/12였습니다. 별도의 어려운 Glimmer 시험 3건은 기능 테스트 3/3, 편집 범위까지 포함하면 2/3이었습니다. 명세가 고정된 5파일 작업은 통과했지만, 원인 분석 문항은 범위 밖 임시 스크립트를 작성해 상위 모델로 넘겼습니다. 이 시험은 운영의 자동 배정률이나 5파일 이상 작업 전반의 신뢰도를 입증하지 않습니다.

로컬 모델은 위임 시작 전에만 선택합니다. 실행 중 다른 모델이 실패해도 `delegation.fallback_providers`에서 로컬로 돌아가지는 않습니다. 로컬 위임과 재시도는 실행 중 다른 모델로 바뀌지 않습니다. 첫 클라우드 위임에서는 설정된 클라우드 폴백을 유지합니다.

임대가 막지 못하는 경우가 있습니다. (1) 위임 밖에서 같은 로컬 서버를 쓰는 대화(세션 모델을 직접 `local-glimmer`로 고른 대화)나 Kanban 작업은 임대를 잡지 않습니다. 그 대화가 응답 사이에 쉬는 동안에는 서버가 비어 보여 위임이 들어갈 수 있고, 이후 두 요청은 서버 안에서 차례를 기다립니다. (2) 임대 파일의 확인·기록은 프로세스 사이에서 원자적이지 않으므로, Desktop과 gateway가 같은 순간에 로컬을 잡으면 드물게 둘 다 들어갈 수 있습니다. 동시 요청은 느려질 수 있으며, 안전한 동작을 보장하지 않습니다.

0.9.x에서 옮길 때는 `local_models`, `local_switch`, `local_idle_revert_s`를 지우고 `local_alias`에 실제 서버 모델의 별칭을 지정하세요. 예전 태그 `#sub:glm53`, `#sub:flash`는 현재 `local_alias`와 맞지 않아 거부됩니다.

## 수동 모델 선택 태그

Jev 판단을 건너뛰고 사용자가 고른 모델로 작업할 때 `#` 태그를 씁니다. 이름 뒤에 `@effort`(low, medium, high, xhigh)를 붙일 수 있습니다. 문장으로 지정해도 되지만, 태그는 Decision API가 멈췄을 때도 동작합니다.

| 적용 대상 | 형식 | 예 |
|---|---|---|
| 메인 대화 (이번 턴) | `#이름`, `#이름@effort` | `#gpt-6-sol@high 이 설계 검토해줘` |
| 서브에이전트 위임 (delegate_task) | `#sub:이름`, `#sub:이름@effort` | `#sub:glimmer 테스트 작성하고 실행해줘` |

**이름으로 인정되는 것**
- 메인: 허용 목록의 클라우드 모델 이름, 또는 로컬 이름(`glimmer`). 모델명 뒷부분(`gpt-6-sol`)이나 `provider/model` 전체를 씁니다. 두 모델이 같은 짧은 이름을 가지면 그 이름은 쓰지 않습니다.
- 서브: 위 클라우드 이름, 또는 `local_alias`에서 `local-` 접두어를 뺀 이름(`local-glimmer` → `glimmer`).

**동작**
- 메인: 태그가 있으면 Jev를 묻지 않고 그 모델로 이번 턴을 실행합니다. effort를 쓰지 않으면 기본 설정을 씁니다. 라벨은 `⚙️ <모델> · effort <값> · 수동 #<이름>`입니다.
- 서브(클라우드): Jev를 묻지 않고 그 모델로 위임합니다. 라벨은 `router: 수동 선택 #sub:<이름>`입니다.
- 서브(로컬): 서버가 유휴 상태이고 입력 예산 안이면 바로 위임합니다. 라벨은 `로컬(수동 #sub:<이름>)`입니다.

**거부되는 경우 (사용자에게 이유를 보여 줍니다)**
- 허용되지 않은 `#sub:` 이름: 위임이 시작되지 않습니다.
- 로컬이 사용 중이거나 서버가 응답하지 않거나 문맥 한도를 넘으면 `로컬 불가(사유)`로 거부합니다. 다른 모델로 바꾸지 않습니다.
- 메인 대화에서 로컬을 지정했는데 쓸 수 없으면: `⚠️ 라우팅 안 됨` 줄로 이유를 보여 주고, 현재 모델로 답합니다.

**규칙**
- 아는 이름만 태그로 인정합니다. `이슈 #12`처럼 모르는 해시태그는 무시합니다. 경로나 URL 속 `#`도 무시합니다.
- 메인 태그는 메시지 어디에 있어도 되고, 첫 번째 것만 씁니다.
- 태그는 지우지 않습니다. 모델은 태그가 붙은 메시지를 그대로 받습니다(서브 작업의 goal도 그대로 전달됩니다).

자세한 사용 예와 점검 방법은 [docs/MANUAL-MODEL-TAGS.md](docs/MANUAL-MODEL-TAGS.md)를 보세요.

## 구성

```
source/decision-router/
  plugin.yaml, __init__.py   매니페스트와 도구·훅·미들웨어·위임 백엔드·/router·스킬 등록
  decision.py                     Jev HTTP 클라이언트(키는 Authorization 헤더로만 전송, 오류에 응답 본문을 남기지 않음)
  policy.py                  Jev 질문과 답 해석, 전환 비용 (네트워크·Hermes 의존 없음)
  selection.py               A/B 문서 읽기, 통과 기준, 최저가·최단 시간 선택, 구독 균형
  router.py                  허용 목록 검증·저장, AA 이름 매핑·가격, 모델 이름·태그 찾기, 모델별 점수 요약, 위젯 렌더링
  report.py                  usage.jsonl 리포트 (단독 실행 가능: python3 report.py --window 7d)
  widget.html                허용 모델 체크 화면 템플릿
  projects-widget.html       라우팅 제외 프로젝트 선택 화면
  pins-widget.html           프로젝트별 모델 고정 화면
  desktop/plugin.js          Desktop 화면용 플러그인(작업 중 모델 표시)
  skills/decision-model-router/   번들 Skill
  tests/                     단위 테스트 (provider 전환 포함)
source/pilot/                           로컬 위임 시범 운영(작업 카드·숨은 테스트·검증 실행기·결과)
source/decision-router-live-check.py          실제 Hermes 런타임 점검 스크립트
source/decision-router-cross-provider-check.py  provider 전환 실사용 점검(진짜 계정·Jev 키로 턴 3회 실행)
```

API 키, Hermes 설정, 대화 DB, 허용 목록(`candidates.json`), 사용 기록은 저장소에 포함하지 않습니다.

## 새 Hermes 설치 후 복원

### 1. 준비
- Hermes, Git을 설치합니다. GitHub CLI를 사용하거나 저장소에 변경을 푸시하려면 GitHub CLI도 설치하고, 계정으로 `gh auth login`과 `gh auth setup-git`을 실행합니다. 이 저장소는 공개 저장소입니다.
- 쓰려는 모델 provider를 Hermes에 로그인합니다(`hermes model` 또는 `hermes auth`). 허용 모델은 **이 단계에서 인증한 provider 안에서만** 고를 수 있습니다.
- `$HERMES_HOME/.env`에 키를 넣습니다. 편집기로 직접 넣고, 채팅에는 붙여 넣지 않습니다.
  - `TYPESAFE_API_KEY=...`: Jev 키입니다(console.typesafe.ai/keys). 없으면 라우팅하지 않고 원래 모델로 실행합니다. OpenRouter를 거치려면 `hermes config set plugins.entries.decision-router.settings.route openrouter`를 실행하고 `OPENROUTER_API_KEY`를 사용합니다.
  - `AA_API_KEY=...`: Artificial Analysis 무료 키입니다. 모델을 고르려면 AA 지수와 비용이 있어야 하므로 **필수**입니다. 없으면 메인 턴은 라우팅하지 않고, 하위 작업은 Hermes 기본 위임 경로로 갑니다.

### 2. 플러그인 설치·활성화
```text
hermes plugins install gary3207/00.Decision_Router/source/decision-router --enable
hermes plugins list --plain --no-bundled
```
특정 버전을 재현하려면 `--ref <commit SHA>`를 붙입니다. 같은 이름의 플러그인이 이미 있으면 먼저 차이를 확인하세요. 무조건 `--force`로 덮어쓰지 않습니다. 0.4.x에서 쓰던 Jev MCP 서버는 더 이상 필요하지 않습니다.

### 3. 허용 모델 선택 (사용자 결정)
**새 세션**을 열고 `decision-model-router 설정해줘`라고 요청합니다.
- 데스크톱 앱에서는 채팅 안에 체크박스 선택 화면이 나타납니다. 허용할 모델만 체크하고 **저장**을 누르면 됩니다. 버튼이 "저장 요청 전송됨 ✓"으로 바뀌면 전달된 것입니다.
- 선택 화면 파일은 현재 대화 작업 폴더의 `.decision-router/`(Git 무시 처리)에 만들어집니다. Hermes 데스크톱은 작업 폴더 밖의 HTML을 채팅 안에 띄우지 않고 파일 카드로만 보여 주며, 옆 미리보기 창에서는 저장할 수 없습니다.
- 메신저나 CLI에서는 clarify 다중 선택으로 고릅니다.
- 로컬 모델은 허용 목록이 아니라 Hermes `model_aliases` 중 `model`·`base_url`(custom 엔드포인트)이 있는 항목에서 하나를 고릅니다. 선택 창의 "로컬 모델" 항목이나 `/router model`로 바꾸면 `local_alias` 설정에 저장되며, 서브 에이전트 위임과 모든 구독 잔량이 5% 미만인 메인 턴에 쓰입니다.
- 저장할 때 이 환경에서 인증된 모델 목록과 대조해 검증합니다. 저장 위치는 `$HERMES_HOME/decision-router/candidates.json`이며 프로필별로 따로 저장됩니다.
- 선택 화면은 저장 후에도 다시 열 수 있습니다. 채팅에 `라우터 허용 모델 다시 고르기`라고 요청하거나 `/router model`을 사용합니다.
- 특정 프로젝트를 제외하려면 채팅에 `라우팅 제외 프로젝트 선택해줘`라고 요청하고 프로젝트를 체크해 저장합니다. 등록된 프로젝트를 프로필별로 선택하며, 제외된 프로젝트의 메인 대화는 기존 모델을 유지하고 하위 에이전트는 기본 위임 경로를 사용합니다. 프로젝트 판별에 실패하면 안전을 위해 해당 호출의 Jev 라우팅을 건너뜁니다.
- 특정 프로젝트를 한 모델로 고정하려면 채팅에 `라우터 프로젝트 모델 고정해줘`라고 요청하고, 프로젝트마다 모델과 effort(선택)를 골라 저장합니다. 고정된 프로젝트의 메인 대화와 하위 에이전트는 그 모델로만 실행됩니다(Jev·`#이름`/`#sub:` 태그·잔량·로컬 모델 무시, 하위 에이전트 대체 경로 없음). 고를 수 있는 모델은 등록된 로컬 모델(`model_aliases`) 전부와 Jev 허용 모델입니다. 로컬 모델을 고정하면 메인 대화도 그 로컬 엔드포인트로 전환되고, 하위 에이전트는 로컬 서버가 사용 중이거나 문맥 한도를 넘으면 다른 모델로 옮기지 않고 거부합니다. 한 프로젝트는 제외 또는 고정 중 하나만 적용되며, 나중에 저장한 쪽이 이깁니다. 메인 대화 고정은 메인 라우팅이 켜져 있어야(`/router on`), 하위 에이전트 고정은 `delegation.backend: decision`여야 적용됩니다.

### 4. 켜기
```text
/router setup
/router doctor
```
`/router setup`은 다음을 처리합니다.
- Jev 시험 호출
- 메인 턴 라우팅 켜기(`plugins.entries.decision-router.settings.enabled`)
- `delegation.backend: decision` 설정. 현재 세션은 다음 턴부터, 다른 세션은 `/new` 이후부터 적용됩니다.

하위 에이전트 라우팅만 켜려면 Mac 터미널에서 `hermes config set delegation.backend decision`를 실행합니다(새 세션부터 적용). 현재 Hermes에는 `/delegation` 명령이 없습니다(Desktop에서 `unsupported_command`). 이전 기록·문서의 `/delegation jev`, `/delegation jev --now`, `/delegation default` 안내는 무시하세요.

끄는 방법은 다음과 같습니다.
- 메인 턴 라우팅: `/router off`
- 하위 에이전트 라우팅: `hermes config set delegation.backend default`

현재 상태 확인: `/router doctor` 또는 `hermes config get delegation.backend`, `hermes config get plugins.entries.decision-router.settings`.

### 5. 매일 리포트 (선택)
```text
mkdir -p ~/.hermes/scripts && cp ~/.hermes/plugins/decision-router/report.py ~/.hermes/scripts/router_report.py
hermes cron create "0 21 * * *" --name router-report --no-agent --script router_report.py --deliver origin --failure-deliver local
```
리포트는 라우팅 기록이 없는 날에도 출력되므로, 출력이 없으면 cron이 멈춘 것으로 볼 수 있습니다.

### 6. 작업 중 모델 표시 (Desktop, 선택)
Desktop 앱을 쓰는 **컴퓨터**에 화면용 파일 하나를 설치합니다. Hermes가 다른 컴퓨터(예: Mac)에서 실행되고 Desktop은 Windows에서 쓰면 Windows에 설치합니다.
```text
# Mac
curl -fsSL --create-dirs -o ~/.hermes/desktop-plugins/decision-router/plugin.js https://raw.githubusercontent.com/gary3207/00.Decision_Router/main/source/decision-router/desktop/plugin.js
# Windows (PowerShell)
$d = "$env:LOCALAPPDATA\hermes\desktop-plugins\decision-router"; mkdir $d -Force; curl.exe -fsSL -o "$d\plugin.js" https://raw.githubusercontent.com/gary3207/00.Decision_Router/main/source/decision-router/desktop/plugin.js
```
앱이 몇 초 안에 자동으로 불러옵니다. 보이지 않으면 명령 팔레트(⌘K / Ctrl+K)에서 **Reload desktop plugins**를 실행하세요. 없애려면 `desktop-plugins/decision-router` 폴더를 지웁니다.

- 라우터는 공개 API(`ctx.emit_to_session`)로 해당 대화를 보는 화면에만 한 줄을 보내고, 화면용 플러그인은 `composer.top` 영역에 표시합니다. Hermes 소스는 수정하지 않습니다.
- 화면용 파일이 없거나 전송에 실패해도 모델 선택과 답변은 그대로 동작합니다.
- 라우터 0.24.0 이상이 필요합니다. 라우터를 바꾼 뒤에는 Gateway를 재시작하세요.

## Jev에게 보내는 정보
- **메인 턴**: 사용자 메시지(최대 2000자)와 직전 사용자 메시지 2개를 보냅니다(`/router context off`로 끌 수 있음). 어시스턴트 응답, 도구 결과, 파일 내용, 모델 점수는 보내지 않습니다. 질문은 카테고리(choice), 난이도·중요도(score), 이어가는 말인지·빠른 처리인지(noul)이고, 모델 이름이나 effort가 있으면 지정 여부(choice)를 더 묻습니다.
- **하위 작업**: `goal`(최대 2000자)과 `context`(최대 1000자, context off이면 보내지 않음)를 보냅니다. 질문은 카테고리, 난이도, 중요도 세 가지입니다. 모델 목록과 점수는 보내지 않습니다.
- **AA 벤치마크와 잔량**: 시간이 오래 걸리지 않게 캐시에서만 읽습니다.
  - AA 벤치마크는 24시간, 잔량(`hermes usage --json`)은 5분 동안 캐시합니다.
  - 캐시가 만료되면 이전 값을 먼저 쓰고, 새 값은 백그라운드에서 가져옵니다.
  - 사용 한도를 다 써서 Hermes가 provider의 모든 로그인을 대기시키는 동안에는 캐시와 관계없이 잔량을 0%로 봅니다. 대기가 풀리면 다시 후보가 됩니다.
  - 허용 모델을 저장할 때(선택 창, `/router model`) 새로 고른 모델(로컬 포함)의 AA 점수가 캐시에 없으면, 24시간을 기다리지 않고 바로 다시 받아옵니다. 결과는 저장 응답에 표시됩니다.
  - 평가별 점수(`aa-extra.json`)는 자동 수집하지 않습니다. 요청 시 저장소 루트에서 `python3 source/aa_refresh/fetch_leaderboard.py`로 FrontierCode 2.0, Terminal-Bench 4.1, AutomationBench 점수를 갱신할 수 있습니다. 기존 파일은 백업하며, 수집 절차와 대체 경로는 [번들 스킬](source/decision-router/skills/decision-model-router/SKILL.md#extra-per-evaluation-scores-refresh-only-when-the-user-asks)을 참고하세요.
- **effort 적용 방식**
  - Codex(`openai-codex`, Responses API): `reasoning.effort`
  - Anthropic: adaptive thinking이면 `output_config.effort`, budget 방식이면 `budget_tokens`. thinking을 지원하지 않는 haiku(5.5 미만)는 thinking을 끕니다. `max_tokens`는 바꾼 모델의 상한으로 줄입니다.
  - 그 밖의 provider: 모델만 바꿉니다.

## 테스트
```text
python3 -m unittest discover -s source/decision-router/tests -v
node --test source/decision-router/tests/desktop.test.mjs
hermes plugins validate source/decision-router
HERMES_HOME=$(mktemp -d) <hermes python> -I -c "import sys,runpy; sys.path.insert(0,'<hermes-agent>'); import hermes_bootstrap; runpy.run_path('source/decision-router-live-check.py')"
```
`<hermes python>`과 `<hermes-agent>`는 `hermes --print-runtime-command python` 출력에 나오는 경로입니다.

provider 전환은 실제 계정으로 확인합니다. 독립 `AIAgent`를 만들어 턴을 실행하므로 소량의 토큰을 씁니다.
```text
<hermes python> -I source/decision-router-cross-provider-check.py [provider/모델]   # 기본: anthropic/claude-opus-5-6
```
출력의 `provider`·`model`·`api_mode`가 시작 값과 달라지면 전환된 것입니다. 데스크톱·CLI의 채팅은 이미 떠 있는 Hermes 프로세스에서 돌기 때문에, 이 방식은 플러그인을 고친 뒤 재시작 없이 확인할 수 있습니다.

## 제약과 위험
- **메인 턴의 provider 전환은 Hermes 비공개 내부에 의존합니다.** 자세한 내용과 복귀 경로는 [메인 턴의 provider 전환](#메인-턴의-provider-전환-060)을 보세요.
- **모델을 바꾸면 prompt cache가 다시 만들어집니다.** 이어가는 말에서 모델을 유지하는 규칙은 이 비용을 줄이려는 장치입니다. 리포트는 이 손실을 비용에 포함합니다.
- **메인 턴 모델 전환은 문맥 한도를 확인하지 않습니다.** 바꾼 모델의 문맥 한도에 요청이 들어간다고 보장하지는 않습니다. 이미지가 있는 문맥에서는 모델을 바꾸지 않습니다([이유](#메인-턴의-provider-전환-060)).
- **작업 중 표시는 시작할 때의 선택입니다.** 도중에 다른 모델로 대체되면 실제와 다를 수 있으니, 실제로 쓴 모델은 응답 위 표시줄에서 확인하세요. 화면용 플러그인이 쓰는 `useComposerSession`은 Desktop 플러그인 SDK에 있지만 공식 문서에는 설명이 없습니다. Desktop 업데이트 후 줄이 보이지 않으면 이 부분을 먼저 확인하세요.
- **세션 기록과 실제 모델이 다를 수 있습니다.** Hermes 세션 기록에는 세션 모델이 남습니다. 실제로 쓴 모델은 `usage.jsonl`과 표시줄로 확인합니다.
- **AA 점수가 없는 모델은 자동으로 고르지 않습니다.** 허용 모델 모두 AA 점수가 없으면 메인 턴은 라우팅하지 않고, 하위 작업은 기본 위임 경로를 쓰며, 표시줄이나 라벨에 사유를 남깁니다.
- **비공개 Hermes 함수를 씁니다.** `list_authenticated_providers`(모델 목록과 저장 시 검증), `_get_anthropic_max_output`, `_is_pre_thinking_haiku`(Anthropic 요청 조정), `hermes_cli.model_switch.switch_model`·`agent.switch_model`(provider 전환)입니다. validate에서 경고가 나오고, Hermes가 업데이트되면 깨질 수 있습니다. 깨지더라도 Anthropic 쪽 두 함수는 안전한 기본값으로 대체됩니다.
- **로컬 검증:** 저장소 루트에서 `hermes plugins validate source/decision-router`를 실행하세요. 0.23.0부터 `no core override` 검사를 통과합니다. 비공개 함수 임포트 경고는 여전히 남으며, 이 명령의 통과가 카탈로그 승인이나 모든 Hermes 버전과의 호환성을 뜻하지는 않습니다.
- **하위 에이전트는 사용자에게 질문할 수 없습니다.** backend 설명이 `NEEDS_INPUT:` 규칙을 context에 넣도록 안내합니다. 결과가 `NEEDS_INPUT`으로 시작하면 부모 세션이 사용자에게 물어본 뒤 다시 실행합니다.
- **AA 데이터 출처를 표기해야 합니다.** AA 데이터는 Artificial Analysis 것이므로 외부에 공개할 때는 출처를 밝혀야 합니다.
- **복원 가능 ≠ 동작 보장.** 저장소를 복원할 수 있다고 해서 새 PC에서 로그인, 키 설정, 실제 라우팅까지 성공한다는 보장은 아닙니다.

## 변경 이력
| 버전 | 내용 |
|---|---|
| 0.24.1 | 사용 한도를 다 쓴 구독을 계속 골라 `provider 전환 실패 … is not connected`가 뜨던 문제 수정: 모든 로그인이 대기 중인 provider의 잔량을 "정보 없음"이 아니라 0%로 처리(메인 턴·위임·로컬 전환 공통) |
| 0.24.0 | 작업 중 모델 표시 추가: 턴을 시작할 때 고른 모델을 Desktop 입력창 위에 보여 줌(화면용 플러그인 `desktop/plugin.js` 별도 설치). 모델 선택 방식은 변화 없음 |
| 0.23.0 | 위임도 메인 대화와 같은 규칙으로 선택: Jev는 카테고리·난이도·중요도만 판단하고 코드가 모델을 고름. 로컬 모델은 비용 0인 후보. 부모가 정하던 `decision_tier` 삭제. 빠른 처리 요청과 구독 균형을 위임에도 적용, Jev 실패 시 난이도 5로 보고 선택. 모든 자동 위임에 `Route-ID`를 붙여 실패한 클라우드 모델도 재시도에서 제외. 지표를 `L` 비율에서 로컬 비율로 변경 Hermes Core 함수의 런타임 교체를 제거하고 이미지 문맥이 있는 턴은 현재 모델을 유지 |
| 0.22.0 | 메인 대화의 모델 선택을 새로 만듦: Jev는 카테고리·난이도·중요도만 판단하고 코드가 A/B 시험 → AA 지수 → 최저가 순으로 선택. 빠른 처리 요청, 문장으로 모델·effort 지정(메인·위임), `#태그@effort`, `decision_effort`, 구독 균형, 프로젝트 고정의 effort, 메인 대화 로컬 지정 추가. A/B 문서의 새 구조(문항별 결과)를 읽음. Jev 버전을 1.16으로 고정하고 API 교체 설정 추가. 위임의 자동 선택 방식은 그대로 |
| 0.21.0 | 이름을 Jev Router에서 Decision Router로 변경(동작 변화 없음): 저장소 `00.Decision_Router`, 플러그인·데이터 폴더 `decision-router`, 위임 backend `decision`, 명령 `/router`(`/jev`도 계속 동작), 도구 `decision_router_models`, 위임 항목 `decision_model`·`decision_tier`·`decision_retry_of`, `Route-ID`. 외부 API 이름인 Jev와 사용 기록의 필드 이름은 그대로 |
| 0.20.2 | 잔량 부족 기준을 10% 미만에서 5% 미만으로 변경(provider 제외와 로컬 전환에 공통 적용). |
| 0.20.1 | 잔량 부족 기준을 20% 미만에서 10% 미만으로 변경(provider 제외와 로컬 전환에 공통 적용). |
| 0.20.0 | 직접 시험한 A/B 결과를 우선 참고(없는 모델은 AA). Jev 지시를 "난이도 먼저 판단, 정답률이 충분한 것 중 가장 싼 모델, 속도 비중 최소"로 변경. `A` 위임 선택지에 로컬 모델 추가. 모든 구독이 20% 미만이면 위임과 메인 턴을 로컬로 보내고 회복 시 복귀. `local_ab_name` 설정 추가. muse-inference 로컬 서버 지원 포함. |
| 0.19.0 | 위임 경로를 L(로컬 우선)·A(클라우드 자동)로 통일. 부모 위임·Ponytail 안내, 로컬 3회 실패 후 실패 모델 제외 승격, 부모 검증 기록과 7일 지표 추가. |
| 0.18.0 | 메인 턴 모델 전환 뒤 첨부 이미지 토큰 추정치 보정. 작업에 맞는 평가 항목의 effort별 점수로 모델을 비교하고, AA 리더보드 점수 수집 도구 추가. Glimmer 위임 시험 보고서와 2단계 재현 코드 포함. |
| 0.17.0 | 설계·수정 범위·합격 기준·테스트가 확정된 중간 난이도 구현까지 `L`(로컬 우선) 권장. `A`는 자동 선택이며 등급과 로컬 보호 조건은 기존과 동일. 한·영 운영 예시를 Glimmer로 갱신. |
| 0.16.0 | 선택 창(허용 모델·제외 프로젝트·모델 고정)이 다시 채팅 안에 뜨도록 수정: Hermes 데스크톱이 작업 폴더 밖 HTML을 파일 카드로만 보여 주게 바뀌어, 선택 창 파일을 대화 작업 폴더의 `.jev-router/`(자동 Git 무시)에 생성. 저장 버튼이 전송 결과를 표시(전송됨 ✓ / 실패 시 다시 저장 가능, 옆 미리보기 창에서는 안내) |
| 0.15.0 | 로컬 위임 "상위 모델 설계·검수, 로컬 구현" 구조: `Test command:` 줄이 없으면 로컬 자동 배정 제외, Jev 로컬 안내 문구 갱신("느림" 삭제)과 `local_note` 실측 설정, 로컬 위임 종료 기록(`kind=local_done`: 자식 상태·시간·관측된 쓰기 대상)과 리포트 집계, 위임 지침에 작업 카드·직접 검증·로컬 1회 재시도 후 승격 추가(자동 검증은 아님). 시범 운영 12건(첫 시도 11/12, 재시도 후 12/12) |
| 0.14.0 | 프로젝트별 모델 고정 선택 창 추가(로컬 `model_aliases` 전부 + 허용 모델). 고정 프로젝트는 메인·하위 에이전트 모두 그 모델만 사용(Jev·태그·잔량·로컬 별칭 무시, 위임 대체 경로 없음), 로컬 고정은 메인 대화도 해당 엔드포인트로 전환. 제외·고정은 나중 저장이 이김. 문서 최신화: 로컬 모델 예시를 Qwen4(Splash)로, `/delegation` 명령 안내 삭제(현재 Hermes에 없음), 로컬 동시 요청 처리 방식과 한계 명시 |
| 0.13.1 | 로컬 위임이 Splash 서버도 지원: llama-server `/slots`가 404이면 Splash `/status`로 사용 중 여부와 문맥 크기를 확인 |
| 0.13.0 | Jev 라우팅 제외 프로젝트 선택 창 추가(프로젝트 이름순). 제외된 프로젝트는 메인 대화 라우팅을 건너뛰고 하위 에이전트는 기본 위임 경로 사용. 프로젝트 판별 실패 시 해당 호출의 라우팅을 건너뜀 |
| 0.12.0 | 허용 모델 저장 시 새로 고른 모델의 AA 점수가 캐시에 없으면 즉시 AA 캐시 갱신(선택 창·`/jev model` 공통), 결과를 저장 응답에 표시 |
| 0.11.0 | `/jev model`로 허용 모델·로컬 모델 재선택. 선택 창에서 custom 엔드포인트 로컬 모델(`model_aliases`) 선택. 저장된 뒤에도 선택 창 재사용. 로컬 GGUF 모델의 AA 점수 매칭·표시. 선택 창이 최신 Codex 모델(계정 확인 필요)을 빠뜨리지 않도록 모델 목록을 최신으로 읽음 |
| 0.10.0 | 로컬 별칭 한 개만 사용. 교체·유휴 복귀 제거. 위임 입력 예산을 확인하고 초과 시 자동 배정에서 제외하거나 수동 로컬 태그 거부 |
| 0.9.0 | 수동 모델 선택 태그: 메인 `#이름`, 서브 `#sub:이름`. 태그 모델은 Jev를 묻지 않고 사용. 로컬 태그는 교체 후 위임, 불가하면 거부 |
| 0.8.0 | 로컬 모델 여러 개(`local_models`, `local_switch`, `local_idle_revert_s`): 모델별 Jev 선택지(AA·평가별 점수·적재 상태), 안 떠 있는 모델 선택 시 교체 후 위임, 교체 실패 시 기본 경로, 유휴 시 기본 모델 복귀. 평가별 점수 라벨에 Terminal-Bench 4.1 추가 |
| 0.7.0 | 하위 에이전트에 로컬 모델 추가(`local_alias`, `local_media_lock`): `jev_tier` L/A/F, 전체 잔량 20% 미만 시 로컬 우선(F 제외), 1건 임대(subagent_start/stop 훅), 슬롯·미디어 상태 확인, 검증·승격 안내 |
| 0.6.2 | 하향 전환에 전환 비용 게이트 추가(cache 재작성 비용을 5턴 안에 회수할 때만 전환). 세션 cache 크기는 직전 호출의 입력 토큰으로 추정 |
| 0.6.1 | 리포트: 전환 턴에서 잃은 cache 비용을 따로 표시, cache 쓰기 가격(125%) 반영, 턴 기록에 전환 전 모델(`from`)과 cache 쓰기 토큰 추가. 전환 기록이 없는 이전 기록은 직전 턴 모델과 비교 |
| 0.6.0 | 메인 턴이 provider를 넘나듦(허용 모델 전체가 후보). 잔량 20% 미만 provider 제외를 메인 턴에도 적용. 세션 시작 모델을 비용 기준선으로 유지. 후보에서 빠진 직전 모델은 이어가기 규칙 없이 처리 |
| 0.5.x | 턴마다 메인 세션 라우팅(okjpg 정책, HTTP Jev, effort, 사용 기록, 리포트, `/jev`), delegation backend `jev`, provider별 잔량 캐시, `.env` 우선 키 읽기 |

## 출처
`jev.py`, `policy.py`의 메인 턴 판단 규칙, `report.py`의 비용 계산, `_apply_anthropic_effort`는 okjpg/jev-hermes-router(MIT License, Copyright (c) 2026 Bruno Okamoto)에서 가져와 수정했습니다. 원 라이선스 전문은 `THIRD_PARTY_NOTICES.md`에 있습니다.
