Decision Router 허용 모델과 Hermes 메인 모델 재선정 (AA 조사 + 자동 반영). 수동 실행 전용 작업이다. 한국어로 작성한다.

목적: 새 모델 공개·변경에 맞춰 Decision Router(플러그인 decision-router, 스킬 decision-router:decision-model-router)가 분기할 허용 모델 목록과 Hermes 메인 모델을 AA 근거로 다시 고르고, 확정 권고를 자동 반영한다.
사용자 승인: 사용자가 이 작업에 한해 위젯 선택 없이 권고를 자동 반영하도록 명시적으로 승인했다(스킬의 사용자 선택 절차 대신 이 지시를 따른다). 선택 위젯(action=widget)은 쓰지 않는다.

절차 (단계 진행은 카드 단계표 1~4에 맞춰 보고한다):
1. 현재 상태 확인
   - decision_router_models action=status / show / available (도구가 없으면 $HERMES_HOME/decision-router/candidates.json 과 `hermes usage --json`).
   - 메인 모델: `hermes config get model.provider`, `hermes config get model.default`.
   - 현재 허용 모델, 쓸 수 있는 모델(provider별), 구독 잔량, 현재 메인 모델을 기록한다.
2. AA 수집
   - artificialanalysis.ai 에서 새 모델과 현재 허용 모델·메인 모델·사용 가능 모델의 지수와 평가별 점수(Intelligence Index, Coding/Agentic 지수, Terminal-Bench, SciCode, GDPval 등), 가격, 속도를 확인한다. 스킬의 "Extra per-evaluation scores" 절차를 따른다.
   - $HERMES_HOME/decision-router/aa-extra.json 을 갱신하되, 덮어쓰기 전에 aa-extra.YYYYMMDD.bak.json 으로 백업한다.
   - AA에서 직접 확인한 값과 2차/벤더 자체 발표 값은 구분 표기한다. "Under review" 값과 확인 못 한 모델은 그대로 밝힌다. 값을 추정하거나 지어내지 않는다.
3. 권고 리포트: C:\Hermes\Projects\00.Agent\00.Jev\reports\JEV_Model_Selection_YYYY-MM-DD.html (읽기 쉬운 표, 출처 링크·수집 시각 포함).
   - 허용 목록 권고: provider별 비교표, 작업 유형(코딩·에이전트·문서·간단 질의)별 강점, 가격·잔량. "추가 / 교체(A→B) / 제외"(확정)와 "검토"(근거 약함·보류)로 구분한다.
   - 메인 모델 권고: 메인 모델은 대화·오케스트레이션·도구 사용을 맡고 사용량이 가장 많다. 종합 지능, 에이전트·도구 사용 점수, 한국어 문서 품질, 해당 구독의 잔량·한도를 기준으로 "변경(A→B)" 또는 "유지"를 확정하고 근거를 쓴다. 근거가 약하면 "유지".
4. 반영
   4-1. 허용 목록
   - 확정 권고만 반영하고 "검토" 항목은 현재 상태를 유지한다.
   - action=available 에 있는 모델만 넣는다. 없으면 반영하지 않고 리포트에 적는다.
   - 반영 전 candidates.json 을 candidates.YYYYMMDD.bak.json 으로 백업한다.
   - decision_router_models action=save 로 저장한다. 도구가 없으면 같은 형식({"candidates":[{"provider","model"}]})으로 candidates.json 을 직접 쓴다. 저장 후 다시 읽어 검증한다.
   - 결과가 비거나 provider 하나만 남으면 저장하지 말고 실패로 보고한다.
   4-2. 메인 모델
   - "변경"일 때만 반영한다. 대상은 이 Hermes에서 인증된 provider의 모델이어야 한다(action=available).
   - 반영 전 `hermes config path` 의 config.yaml 을 같은 폴더에 config.YYYYMMDD.bak.yaml 로 백업한다.
   - `hermes config set model.provider <provider>` 후 `hermes config set model.default <model>`.
   - `hermes config get` 으로 두 값을 다시 읽어 검증한다. 실패하면 백업으로 되돌리고 실패로 보고한다.
   - 새 메인 모델은 새 세션부터 적용되고, 모델을 고정하지 않은 cron job 도 다음 실행부터 따른다는 점을 리포트에 적는다.
   - 리포트에 허용 목록과 메인 모델의 반영 전/후를 표로 넣는다.
5. source/ 아래 변경이 있으면 로컬 git 커밋한다.

최종 응답 (Kanban 카드에는 앞 1500자만 남는다. 아래 순서를 지키고 1200자 이내로 쓴다. 상세는 리포트에 둔다):
[허용 목록] 추가: <모델, …|없음> / 제외: <모델, …|없음>
[허용 목록] 반영 후(<N>개): <provider/model, …>
[메인 모델] <변경: A → B | 유지: A> — <근거 한 줄>
[보류(검토)] <모델: 사유, …|없음>
[리포트] <절대 경로>
[AA] aa-extra.json <갱신|미갱신>, 수집 <일시>
[확인 못 함] <항목|없음>
교체(A→B)는 추가 B와 제외 A로 나눠 적는다. 반영에 실패한 항목은 해당 줄에 "실패: 사유"로 적는다.
