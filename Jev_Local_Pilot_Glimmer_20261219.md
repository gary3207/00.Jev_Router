# Jev 로컬 위임 시범 운영 결과: Muse Glimmer 1.5 (2026-12-19)

> 이전 결과(Qwen4): [Jev_Local_Pilot_20261216.md](Jev_Local_Pilot_20261216.md)

12/16 Qwen4 시범 운영과 **같은 작업 카드 12건·숨은 테스트·검증 절차**를 로컬 모델만 `local-glimmer`(Muse Glimmer 1.5, llama.cpp 8081)로 바꿔 다시 실행했습니다.

## 결과 요약 (Qwen4와 비교)

| 항목 | Qwen4 (12/16) | **Glimmer 1.5 (12/19)** |
|---|---|---|
| Jev 배정 | 13회 모두 `로컬(L 등급)` | 13회 모두 `로컬(L 등급)` → Muse-Glimmer-1.5 |
| 첫 시도 통과 | 11/12 | **11/12** |
| 로컬 재시도 후 통과 | 12/12 (승격 0) | **12/12** (승격 0) |
| 허용 파일 밖 수정 | 0 | **0** |
| 자식 실행 시간 (첫 시도) | 중앙값 약 16초 (5~56초) | 중앙값 약 45초 (26~78초) |
| 재시도 1건 (T04) | 140초 | 91초 |
| 위임 1건 전체 시간 | 중앙값 약 34초 | 중앙값 약 58초 |

실패한 1건(T04)은 두 모델이 **같은 이유**로 걸렸습니다. 사용 중단 별칭을 검증하는 테스트를 `tests/test_report.py`에 추가해 "테스트 파일에 `calc_total`이 남으면 안 된다"는 숨은 검사에 걸렸고, 재시도 안내 후 고쳤습니다. 카드 문구보다 숨은 검사가 엄격한 설계 측 문제입니다.

## 작업별

| ID | 난이도 | 작업 | 첫 시도 | 최종 | 자식 호출 / 시간 | 수정 파일 |
|---|---|---|---|---|---|---|
| T01 | 하 | `format_currency` | ✅ | ✅ | 8회 / 41초 | util.py |
| T02 | 하 | `parse_date` 테스트 작성 | ✅ | ✅ | 6회 / 26초 | tests/test_dates.py (변이 3종 검출) |
| T03 | 하 | `--version` 옵션 | ✅ | ✅ | 7회 / 28초 | cli.py |
| T04 | 하 | 이름 변경(3파일) + 사용 중단 별칭 | ❌ | ✅ (재시도) | 10회 / 51초 → 13회 / 91초 | report.py, cli.py, test_report.py |
| T05 | 중하 | CSV memo 열, 검증(줄 번호) | ✅ | ✅ | 9회 / 49초 | models.py, parser.py |
| T06 | 중하 | `monthly_summary` | ✅ | ✅ | 8회 / 31초 | report.py |
| T07 | 중하 | `export_json` | ✅ | ✅ | 10회 / 50초 | export.py(신규) |
| T08 | 중하 | `load_config` | ✅ | ✅ | 12회 / 78초 | config.py(신규) |
| T09 | 중 | `over_budget` | ✅ | ✅ | 7회 / 31초 | report.py |
| T10 | 중 | `summary` 하위 명령 | ✅ | ✅ | 15회 / 59초 | cli.py |
| T11 | 중 | `find_duplicates` | ✅ | ✅ | 12회 / 75초 | dedupe.py(신규) |
| T12 | 중 | CSV 작성 중복 제거 리팩터링 | ✅ | ✅ | 5회 / 32초 | report.py |

## 해석과 한계

- 이 작업 묶음(설계가 끝난 1~3파일 작업)에서는 **Qwen4와 통과율이 같아 차이를 가르지 못했습니다**. 두 모델 모두 천장에 닿았습니다. AA 코딩 점수 차이(Terminal-Bench 21.2 → 34.8%)를 확인하려면 더 어려운 작업(4~5파일, 기존 코드 탐색 필요, 명세 일부 생략)이 필요합니다.
- Glimmer는 자식 실행이 약 2.8배 느립니다(중앙값 16초 → 45초). 원인(추론 토큰 양, 생성 속도)은 측정하지 않았습니다.
- 이번에는 상위 모델의 diff 리뷰를 하지 않았습니다. 판정은 보이는 테스트·숨은 테스트·전체 테스트·수정 파일 범위 자동 검증만으로 했습니다.
- 중계용 메인 턴은 `#openai-codex/gpt-6.1-terra` 태그를 달았지만 12건 중 5건은 응답 머리줄이 `claude-sonnet-5-5`였습니다. 자식(로컬) 배정에는 영향이 없으며 원인은 확인하지 않았습니다.
- 시험 저장소와 숨은 테스트는 12/16에 직접 만든 것이고, 각 작업을 한 번씩만 실행했습니다.

## 재현

```text
cd source/pilot
PILOT_WORK=~/.hermes/cache/scratch/jev-pilot-glimmer \
PILOT_RESULTS=~/.hermes/cache/scratch/jev-pilot-glimmer-results.jsonl \
  /usr/bin/python3 run_pilot.py all
```
`local_alias`가 `local-glimmer`이고 `delegation.backend: jev`여야 합니다. 결과는 위의 `PILOT_RESULTS` 경로에 저장합니다.
