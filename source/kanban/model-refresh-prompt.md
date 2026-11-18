JEV router 후보 모델 재선정용 AA(Artificial Analysis) 조사. 수동 실행 전용 작업이다. 한국어로 작성한다.

배경: GPT 6.2 sol이 공개되었고 Claude 모델에도 변화가 있다. JEV router(플러그인 jev-router, 스킬 jev-router:jev-model-router)가 분기할 허용 모델을 다시 고르기 위한 근거 자료를 만든다.

절차:
1. 현재 상태 확인: jev_router_models action=status / show / available (도구가 없으면 $HERMES_HOME/jev-router/candidates.json 과 `hermes usage --json`). 현재 허용 모델, 이 환경에서 쓸 수 있는 모델(provider별), 구독 잔량을 기록한다.
2. AA 1차 출처 확인: artificialanalysis.ai 에서 새 모델(GPT 6.2 sol, 변경된 Claude 모델)과 현재 허용 모델·사용 가능 모델의 지수와 평가별 점수(Intelligence Index, Coding/Agentic 지수, Terminal-Bench, SciCode, GDPval 등), 가격, 속도를 확인한다. 스킬의 "Extra per-evaluation scores" 절차(comparison 페이지, 헤더 이름으로 열 매핑, 두 페이지에 걸친 모델 1개 교차검증, 연 탭 닫기)를 따른다. 사용자가 이번 갱신을 요청했으므로 $HERMES_HOME/jev-router/aa-extra.json 을 갱신하되, 덮어쓰기 전에 기존 파일을 aa-extra.YYYYMMDD.bak.json 으로 백업한다.
3. AA 사이트에서 직접 확인한 값과 2차/벤더 자체 발표 값은 반드시 구분 표기한다. "Under review" 값과 확인 못 한 모델은 그대로 밝힌다. 값을 추정하거나 지어내지 않는다.
4. 리포트 작성: C:\Hermes\Projects\00.Agent\00.Jev\reports\JEV_Model_Selection_YYYY-MM-DD.html (읽기 쉬운 표, 출처 링크·수집 시각 포함). 내용: provider별 후보 비교표, 이전 허용 목록 대비 추가/교체/제외 추천과 근거(작업 유형: 코딩·에이전트·문서·간단 질의 별 강점, 가격·잔량), 확인 못 한 항목.
5. candidates.json(허용 모델 목록)은 변경하지 않는다. 최종 선택과 저장은 사용자가 채팅의 위젯에서 한다.
6. source/ 아래 변경이 있으면 로컬 git 커밋한다(aa-extra.json 과 reports/ 는 저장소 외 또는 .gitignore 확인 후 판단).

최종 응답: 리포트 절대 경로, aa-extra.json 갱신 여부와 수집 일자, 추천 요약(추가/교체/제외 3~6줄), 확인 못 한 항목.
