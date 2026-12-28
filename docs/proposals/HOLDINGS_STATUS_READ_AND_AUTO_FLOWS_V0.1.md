# 제안: Claude가 holdings 검사 상태를 읽고, Toss 입출금은 규칙으로 자동 분류한다 (DRAFT v0.1)

**상태:** IMPLEMENTED 2026-10-26 — **2026-12-28:** 읽기 통로에 이번 달 매도 점검의 상태를 더한다(v1.4, §2.1c, Thomas "예, 만들기"). **2026-11-04 상태 정정:** 결정된 것이 모두 지어져 배포됐다. v1은 candidate-1329, v2는 candidate-1339(2026-10-28), v3는 candidate-1348(2026-11-03)부터 돈다. **이전 상태(DECIDED):** R1 예, R2 예, R3 예, F1 A, F2 아니오(Thomas). PR-1(R1–R3: `toss_needs`, `holdings_status` v1.1, Claude 프로필, CLAUDE.md, #1314)과 PR-2(F1–F2: `quiet_window.v1`, Thomas 재분류 1회, 방향·개수 알림)를 지었다. 둘 다 병합·배포됐다(candidate-1329부터). 2026-10-28: 규칙이 닫지 않은 이유를 조건 이름으로 원장과 `--flows`에 남긴다(§3.2, Thomas). 같은 날 규칙 v2(§3.2a, Thomas): 체결 구간 포함, 1만 원 단위와 끝전 허용 범위, 미체결 주문 구간 제외. 2026-11-03: 규칙 v3(§3.2b, Thomas INC1–INC4): 체결·정산이 없는 창의 5천 원 미만 원화 유입을 이자(`income`)로 닫는다. 소액 유출은 그대로 Thomas가 본다. **결정 전 상태:** DRAFT — Thomas 결정 다섯 건(R1–R3, F1–F2)을 기다렸다. Thomas가 두 가지를 요청했다(2026-10-26). 하나는 holdings 검사의 이름과 상태만 Claude read door로 읽는 것이다(금액 없음). 다른 하나는 입출금을 사람이 닫지 않고 자동으로 확인하는 것이다. 코드·정책·스키마 변경은 없다.

**대상:** Claude read door의 `holdings_status` 읽기(`HOST_PRIVILEGE_SEPARATION_V0.1.md` §4.19.2의 응답 계약 v1)와 H6 현금흐름 원장의 Toss 잔차 처리(`PORTFOLIO_CASH_FLOW_LEDGER_V0.1.md`, `holdings/cash_flows.py`).

**기준 시점:** 2026-10-26, origin/main `4b6953fe`. [확인]은 코드·공식 문서로 확인한 것이다. [추정]은 계산하거나 짐작한 것이다.

---

## 0. 한 줄

- **Claude가 holdings 보드를 볼 수 없다.** C6b 이후 Claude는 docker를 쓰지 못한다. read door는 `schedules`·`scheduler_events`만 읽는다. 그래서 H6 준비 상태를 확인할 때마다 Thomas가 보드를 읽어 옮겨야 한다.
  - 기존 `holdings_status` 계약 v1(신선도만)에 H6 검사의 **이름과 상태, 개수**를 더해 Claude 프로필에 넣는다.
  - 금액, 비중, 종목, 예외 키, 자유 문구는 나가지 않는다.
- **입출금은 지금 전부 사람이 닫는다.** Toss API에는 입출금 기록이 없다. 그래서 체결로 설명되지 않는 현금 변화(잔차)는 모두 예외가 되고, Thomas가 `--resolve`로 닫는다. 자동매매로 가려면 이 손작업이 없어야 한다.
  - "거래가 전혀 없는 창의 둥근 금액"만 규칙으로 입금·출금으로 닫는다.
  - 그 밖의 잔차(배당일 수 있는 것)는 지금처럼 사람이 본다.

## 1. 사실

### 1.1 Toss에는 입출금 기록 API가 없다 [확인]

- 2026-10-11 공식 스펙 v1.2.24 기록(`PORTFOLIO_AND_STOCK_TRADING_PLAN_AUDIT_V0.1.md` §D): "토스에는 현금 거래 API가 없다."
- 2026-10-26에 공개 문서를 다시 읽었다(`openapi-docs/latest/api-reference/README.md`, 엔드포인트 41개). 엔드포인트는 호출하지 않았다.
  - 입금, 출금, 이체, 배당, 거래내역, 현금 원장 엔드포인트가 없다.
  - 현금 쪽은 `GET /api/v1/accounts`, `/buying-power`, `/commissions`, `/orders`뿐이다.
- 그러므로 "API 기록을 근거로 입출금을 확인"하는 자동화는 Toss에서는 할 수 없다. 남는 근거는 창의 모양뿐이다: 거래가 있었는지, 결제가 있었는지, 금액이 어떤지.

### 1.2 지금 입금 하나가 하는 일 [확인, `holdings/cash_flows.py`]

1. `holdings_refresh` 사이의 창마다 현금 변화를 체결로 설명한다(`reconcile_window`).
2. 설명되지 않은 몫은 `toss_residual` 예외가 된다(`_toss_rows`, 1529행). 텔레그램에는 개수만 알린다(`store.py` 207행).
3. 예외가 열려 있는 동안 `post_cutover_exceptions`가 FAIL이고, `H6b_shadow_ready`가 막힌다.
4. Thomas가 `--resolve KEY --kind deposit`으로 닫으면 외부 흐름이 된다. 그 창은 매매 증거에서 빠지고, 그 창 끝까지 모은 증거도 무효가 된다(`toss_evidence`).

### 1.3 저장 스냅샷에 이미 있는 것 [확인, `store.py` 199–202행]

`snapshot.cash_flows.readiness` = `{checks, ready, shadow_days, shadow_success_dates, exceptions, next_step}`.
- `checks`는 12개 이름의 닫힌 목록이다: `binance_access`, `binance_real_schema`, `cross_source_dedupe`, `current_health`, `cutover_boundary`, `history_completeness`, `internal_transfer_guard`, `ledger_chain`, `ledger_state_consistency`, `post_cutover_exceptions`, `shadow_observation`, `toss_cash_semantics`.
- 값은 다섯 개다: `PASS`, `FAIL`, `WAITING`, `RUNNING`, `UNCHECKED`.
- `next_step`은 사람이 읽는 문구다.
- Toss 현금 검사가 무엇을 기다리는지(`toss_note`)는 스냅샷에 없다. 텔레그램 준비 알림에만 문구로 들어간다.

---

## 2. Claude read door: `holdings_status` 계약 v1.1

### 2.1 응답

§4.19.2의 v1(신선도)에 `h6` 블록 하나를 더한다. 원본 스냅샷이 아니라 허용 목록으로 새로 만든다. v1의 공통 규칙은 그대로다: 닫힌 스키마, 알 수 없는 값은 `UNKNOWN` + `v1-partial`, 고정된 오류 문구.

| 필드 | 값 | 출처 |
|---|---|---|
| `available`, `reason_code`, `snapshot_as_of`, `age_seconds`, `stale`, `partial` | v1 그대로 | v1 |
| `h6.ready` | true/false | `cash_flows.readiness.ready` |
| `h6.checks` | `{이름: 상태}`. 이름은 §1.3의 12개, 상태는 5개 값. 목록 밖 이름은 버리고 partial로 표시한다 | `cash_flows.readiness.checks` |
| `h6.open_exceptions` | 0 이상의 정수 | `cash_flows.readiness.exceptions` |
| `h6.shadow_days` | 0 이상의 수, 소수 첫째 자리 | `…shadow_days` |
| `h6.shadow_success_dates` | 0 이상의 정수 | `…shadow_success_dates` |
| `h6.toss_needs` (R3) | `["buy", "sell", "settlement_day"]`의 부분집합 | 새 구조 필드(§2.3) |

**나가지 않는 것:**
- 금액, 비중, 손익, 보유 수, 종목;
- `next_step`과 `toss_note` 문구;
- 예외 키(창 시각이 들어 있다), 계좌, `cash_flows`의 나머지;
- 스냅샷에 앞으로 생길 키.

### 2.1a v1.2 (H6B_UNIT_SHADOW S5, Thomas 2026-10-28)

v1.1에 `unit_shadow` 블록 하나를 더한다. 같은 규칙을 따른다: 허용 목록으로 새로 만들고, 모르는 상태는 `UNKNOWN` + `v1-partial`로 둔다.

| 필드 | 값 | 출처 |
|---|---|---|
| `unit_shadow.state` | `waiting_ready` / `running` / `held` / `broken` | 스냅샷의 `unit_shadow.state` |
| `unit_shadow.days` | 0 이상의 수, 소수 첫째 자리 | `…days` |
| `unit_shadow.deposits`, `unit_shadow.withdrawals` | 반영한 입금·출금 건수 | `…flows_applied` |
| `unit_shadow.held` | 경로를 멈춘 항목 수 | `…held` |
| `unit_shadow.h6c_askable` | true/false | `…h6c_askable` |

NAV/unit, unit 고점, 낙폭, 보류 이유, 시작 시각은 나가지 않는다. 그 값들은 보드에만 보인다.

### 2.1b v1.3 (결제일 진단, Thomas 2026-11-07)

**왜:** 2026-11-07에 `toss_needs`가 여전히 `settlement_day`였다. 11-03 매도의 결제일(11-05)이 지났는데도 그랬다. 결제일이 왜 깨끗하지 않은지는 문에 나오지 않았다. 그래서 Thomas 없이는 원인을 좁힐 수 없었다. Thomas: "진단 추가 승인" (2026-11-07).

v1.2의 `h6`에 `settlement` 블록 하나를 더한다. 같은 규칙을 따른다: 허용 목록으로 새로 만든다. 모르는 판정 주체나 사유는 버리거나 `UNKNOWN`으로 두고 `v1-partial`로 표시한다.

| 필드 | 값 | 출처 |
|---|---|---|
| `h6.settlement.epoch` | 토스 의미 epoch, 0 이상의 정수 | `cash_flows.toss_epoch` |
| `h6.settlement.judged_by` | `legacy_counters`(epoch 0: H6d 이전에 고정된 카운터가 판정한다) / `windows` | epoch에서 |
| `h6.settlement.settlement_entries` | 그 epoch의 창들이 기록한 결제 항목 수 | 창 줄 |
| `h6.settlement.sells_explained` | 증거로 인정된 매도 수 | `toss_evidence` |
| `h6.settlement.clean_days`, `legacy_clean_days` | 깨끗한 결제일 수(창 기준), epoch 0이면 고정 카운터 기준 수 | `toss_evidence`, 레거시 카운터 |
| `h6.settlement.days[]` | 최근 14개 KST 날짜마다 `day`, `windows`(그날 끝난 창 수), `settlement_windows`(그날 결제를 기록한 셈에 드는 창 수), `clean`, `reasons` | `cash_flows.settlement_diagnosis` |

`reasons`는 닫힌 목록이다: `no_settlement_record`, `too_few_windows`, `pocket_not_clear`, `residual_open`, `truncated`, `exchange`, `identity_unstable`, `late_amendment`, `transactions_unread`(2026-11-07, `PORTFOLIO_CASH_FLOW_LEDGER_V0.1.md` §10: 그날 끝난 창이 거래내역을 온전히 읽지 못했다), `settlement_revised`, `problem_window`, `before_last_problem`, `not_yet_passed`.

- `clean`은 `toss_evidence`에서 그대로 가져온다. 진단과 판정이 서로 다른 답을 낼 수 없다.
- 진단은 `toss_evidence`를 고치지 않고 따라 계산한다. `toss_evidence`의 출력은 `reconciliation_digest`에 들어 있고, digest가 바뀌면 epoch 전환이 되기 때문이다.
- 진단이 실패하면 스냅샷에서 빠질 뿐이다. 판정과 알림은 그대로 돈다.
- **나가지 않는 것:** 주문 해시, 창 시각, 잔차 값, 금액, 포켓별 금액.
- **남는 노출:** KST 날짜와 그날 잔차가 있었는지 여부다. "그날 현금이 설명 없이 움직였다"가 드러나지만 금액은 드러나지 않는다. §2.2가 이미 받아들인 예외 변화 시각과 같은 등급이다.
- 읽는 법:
  - 매도는 셌는데 `settlement_entries`가 0이면 `settlementDate` 형식이 코드의 `YYYY-MM-DD` 비교와 맞지 않는다는 신호다.
  - `judged_by: legacy_counters`이면 창에서 깨끗한 결제일이 생겨도 검사는 PASS가 되지 않는다. 그 경우의 해법은 Thomas 터미널의 `--semantics-epoch`이고, 코드 수정이 아니다.

### 2.1c v1.4 (매도 점검, Thomas 2026-12-28)

**왜:** G6-sell을 켠 날(2026-12-28), 터미널의 "이번 달 점검: 아직"이 정상인지 멈춘 것인지 가릴 수 없었다. 점검이 이유 없이 넘어간 실행은 기록도 알림도 남기지 않았고, 문에도 나오지 않았다. 매도 점검이 멈추면 알리고 결과를 단어로 문에 싣는 안에 Thomas가 "예, 만들기"라고 답했다.

v1.3에 `sell_check` 블록 하나를 더한다. 같은 규칙을 따른다: 허용 목록으로 새로 만들고, 모르는 단어는 `UNKNOWN` + `v1-partial`로 둔다. 블록이 없으면 없는 그대로다(partial이 아니다).

| 필드 | 값 |
|---|---|
| `sell_check.month` | `YYYY-MM` (KST) |
| `sell_check.state` | 끝남: `not_due` / `nothing_to_sell` / `drafted`. 정상 대기: `before_check_day` / `not_trading_day` / `scenario_active`. 막힘: `plan_refused` / `classification_unreadable` / `not_run` / `error` |
| `sell_check.looked_at` | 마지막으로 본 실행의 시각 |
| `sell_check.blocked_since` | 막힌 채 맞은 첫 거래일(막혔을 때만) |

- 출처는 `holdings_autosell_check.json`이다. 보유 자산 실행이 끝날 때마다 `autosell.watch_check`가 쓴다. 단어와 날짜만 들어 있다. 문은 매도안 파일(LOCAL_ONLY)을 열지 않고, 주문을 내는 모듈도 불러오지 않는다.
- **나가지 않는 것:** 종목, 수량, 금액, 계산기의 거절 이유 문구, 오류 코드.
- **남는 노출:** `looked_at`이 최근이면 매도 게이트가 열려 있다는 것이 드러난다. `nothing_to_sell`과 `drafted`는 비중 범위를 벗어난 자산군이 있다는 것을 드러낸다. 어느 자산군인지, 얼마인지는 드러나지 않는다.
- 게이트를 닫으면 파일을 쓰지 않는다. 마지막 단어가 남으므로 `looked_at`을 함께 읽는다.

### 2.2 경계

- **H3**(`holdings/disclosure.py`, "프로세스를 떠나는 표는 하나"): H3가 지키는 것은 종목별 몫이 드러나는 내역이다. `h6`에는 금액도 종목도 없고, 운영 검사의 이름과 상태만 있다. 그래서 H3의 "표"에 넣지 않고 운영 상태로 분류하는 것을 권고한다(R2).
  - 남는 노출: 예외 개수와 그 변화 시각. "언제 Thomas가 돈을 넣거나 뺐는가"가 대략 드러난다. 금액은 드러나지 않는다.
- **CLAUDE.md 가드레일:** "Claude reads the holdings lane only through its one table"은 바뀌어야 한다. 바꾼 뒤의 뜻: Claude는 그 표(Thomas 터미널)와 door의 `holdings_status` 투영만 읽는다. 금지 명령 목록은 그대로다. 이 문장은 Thomas의 거버넌스라 R2의 결정으로 고친다.
- **정책:** `assistant_read.verbs`에는 이미 `holdings_status`가 있다(1.6.2). Claude 프로필은 정책이 아니라 `read_bridge.PROFILES`(코드)가 정한다. 프로필에 넣는 일은 §4.19.3의 조건을 따른다: 구현, 시험, 결함 주입, 운영 검증 뒤 별도 승인.

### 2.3 `toss_needs` (R3)

- 지금 `toss_semantics`는 무엇이 모자라는지를 문구로만 돌려준다(`"epoch N: needs a buy, a sell"`).
- 문구를 파싱하지 않는다. `toss_evidence`의 세 불리언에서 `toss_needs` 목록을 만들어 `readiness`와 스냅샷에 넣는다(작은 코드 변경).
- 그러면 Claude가 "매수 1건이 아직 필요하다" 같은 상태를 Thomas 없이 알 수 있다.

### 2.4 시험

- **허용 목록:** 금액·비중·`next_step`·`toss_note`·예외 키·`cash_flows`의 다른 키를 원본에 주입해도 응답에 나오지 않는다(누출 주입).
- **알 수 없는 값:** 목록 밖 검사 이름과 상태는 `UNKNOWN` + partial로 처리한다. 스냅샷이 없을 때 v1처럼 `available:false`다.
- **닫힌 스키마:** `additionalProperties: false`이고, 패턴에 `\Z` 앵커를 쓴다.
- **프로필:** Claude 프로필의 읽기가 정확히 3개다(`schedules`, `scheduler_events`, `holdings_status`). 보류 읽기 3개는 그대로다.
- **운영 검증:** 배포 뒤 `claude`(2101) 계정에서 읽는다. 응답 키가 계약과 같아야 하고, 금액이 0개여야 한다.

---

## 3. Toss 입출금 자동 분류

### 3.1 선택지

| 안 | 내용 | 장점 | 비용·위험 |
|---|---|---|---|
| **A. 조용한 창 규칙 (권고)** | 체결·결제·환전·식별 변화가 없는 창의 KRW 잔차가 1,000원의 배수이면, 원장이 스스로 `deposit`(+) 또는 `withdrawal`(−)로 닫는다 | 사람 손이 없다. 근거가 기록된다(규칙 id, 창, 부호) | 둥근 금액의 배당·이자를 입금으로 잘못 닫을 수 있다(§3.3) |
| B. 미리 알린 흐름 | Thomas가 입출금할 때 컨트롤 봇에 `/flow deposit 200000`을 보낸다. 같은 금액의 잔차가 정해진 시간 안에 나오면 자동으로 닫힌다 | 정확하다 | 매번 Thomas 입력이 필요하다. 완전 자동이 아니다 |
| C. 지금처럼 | 모든 잔차를 Thomas가 `--resolve`로 닫는다 | 가장 보수적이다 | 입출금마다 손작업. 자동매매와 맞지 않는다 |
| D. 다른 브로커 | 입출금 기록 API가 있는 브로커 | 근거가 API에서 온다 | P3·D-A2 안의 큰 결정이다. "토스만"(2026-10-07)을 바꿔야 한다 |

### 3.2 A의 규칙 (`quiet_window.v1`)

다음을 모두 만족하는 잔차만 규칙이 닫는다. 하나라도 어긋나면 지금처럼 예외로 남는다.
1. 그 창에 매수·매도 체결이 없다.
2. 결제가 없다.
3. 환전 쌍이 없다.
4. 주문 조회가 잘리지 않았다.
5. 식별(`identity_stable`)이 안정이다.
6. KRW 주머니만 움직였고, USD는 0이다. 미국 ETF 배당은 USD로 들어오므로 USD 잔차는 규칙 밖이다.
7. 잔차의 절댓값이 1,000원의 배수이고 0이 아니다.

닫힐 때 동작:
- 원장에 `flow_resolved` 한 줄을 쓴다: `by: "rule:quiet_window.v1"`, `kind: deposit|withdrawal`(부호로 정함). 사람이 닫은 것과 구분된다.
- 그 창은 지금처럼 외부 흐름이다. 매매 증거에서 빠진다.
- 텔레그램 알림: "입금 1건 자동 분류" 식으로 방향과 개수만 보낸다. 금액을 넣을지는 F2에서 정한다.
- 되돌리기: Thomas가 `--resolve`로 다른 kind를 줄 수 있어야 한다. 그러려면 규칙이 닫은 것을 다시 여는 명령이 필요하다(새 코드, 같은 PR).
- **닫지 않은 이유 (Thomas 2026-10-28):** 규칙이 KRW 잔차를 닫지 않으면, 처음 어긋난 조건의 이름을 잔차 줄의 `quiet_window_declined`에 남긴다.
  - 값은 닫힌 목록이다: `orders_truncated`, `exchange_pair`, `identity_unstable`, `settlement`, `fill`, `krw_not_open`, `usd_moved`, `not_round`.
  - 금액은 남기지 않는다. 터미널의 `--flows`가 `rule: <이름>`으로 보여 준다.
  - 이 필드가 생기기 전 줄은 저장된 창에서 다시 계산해 `(derived)`를 붙인다.
  - 저장된 금액이 반올림돼 있어 1원 미만, 1센트 미만의 어긋남과 규칙 이전의 창은 구분되지 않는다. 그런 줄은 `undetermined`로 보인다.
  - 계기: 2026-10-27의 2만 원 입금이 규칙으로 닫히지 않았는데, 이유가 어디에도 남지 않았다.

### 3.2a 규칙 v2 (`quiet_window.v2`, Thomas 2026-10-28)

**결정:** "승인: 입금 자동 정리 규칙 v2(Q1 체결 구간 포함, Q2 1만 원 단위, Q3 끝전 허용 체결액 0.1%+100원·상한 1,000원, Q4 미체결 주문 구간 제외, Q5 나머지 조건 유지·금액은 원장만) 설계·구현 (Thomas 2026-10-28)"

**왜:** v1은 매수와 입금이 같은 날 있으면 입금을 닫지 못한다.
- 10-26 입금(그날 매수 없음)은 1,000원 단위로 떨어졌다(`undetermined (derived)`, 규칙 배포 전 구간).
- 10-27 입금(그날 오전 G6 매수)은 `not_round (derived)`였다.
- 매수 쪽 조정이 장 마감 뒤 구간에 반영된 것으로 본다. [추정: 두 사례와 맞지만 끝전의 실제 출처는 확인하지 못했다]

**v2 조건** (처음 어긋난 조건의 이름이 `quiet_window_declined`에 남는다):
1. 주문 조회가 잘리지 않았다(`orders_truncated`).
2. 환전 짝이 없다(`exchange_pair`).
3. 식별이 안정이다(`identity_unstable`).
4. **새 조건:** 창의 시작과 끝 시점에 미체결 주문이 0건이다(`open_order`).
   - 매수 대기 주문은 매수 가능 금액을 묶는다.
   - 매 실행이 토스 `GET /api/v1/orders?status=OPEN`으로 건수만 읽어 상태 파일의 현금 시점에 둔다.
   - 읽지 못하면 그 시점에 닿는 창을 닫지 않는다.
   - 배포 뒤 첫 창은 직전 시점에 건수가 없으므로 닫지 않는다.
5. KRW 주머니가 열렸고, USD는 움직이지 않았다(`krw_not_open`, `usd_moved`).
6. **새 금액 판정:**
   - 잔차를 가장 가까운 10,000원으로 반올림한 금액이 0이 아니어야 한다(`too_small`).
   - 남은 끝전이 허용 범위 안이어야 한다(`not_round`). 허용 범위는 창의 KST 날짜(시작·끝)에 체결된 원화 금액(매수·매도 합)의 0.1% + 100원이고, 상한은 1,000원이다.
- **v1에서 뺀 조건:** "체결 없음"(`fill`)과 "결제 없음"(`settlement`). 체결 금액은 이미 잔차에서 빠져 있다.

**기록:**
- 규칙이 닫으면 `flow_resolved` 줄에 다음을 남긴다: `requested_by: rule:quiet_window.v2`, `rule_amount_krw`(입출금으로 본 금액), `rule_remainder_krw`(조정으로 둔 끝전), `rule_tolerance_krw`.
- 이 금액들은 로컬 원장에만 있다. `--flows`, 텔레그램, Claude door에는 나가지 않는다(Q5).
- v1(`rule:quiet_window.v1`)이 닫은 줄도 계속 규칙의 것으로 본다. Thomas가 한 번 다시 분류할 수 있다.
- 필드가 생기기 전의 줄(`(derived)`)은 그때 적용되던 v1로 다시 계산한다.

**바뀌지 않는 것:**
- 체결이 있는 창을 입금으로 닫아도 그 창은 매매 증거가 되지 않는다(`problem_windows`). Thomas가 손으로 닫을 때와 같다.
  - 그래서 `toss_cash_semantics`의 증거는 그 창 끝에서 다시 모인다. MIXED는 아니다.
  - 증거를 지키려면 입금을 매수와 다른 시간대(장 마감 뒤)에 하는 편이 낫다.
- `reconcile_window`와 대조 digest는 그대로다. 새 의미 epoch는 필요 없다.

**틀리는 경우:**
- 1만 원 단위에 가까운 배당·이자(끝전 허용 범위 안)는 입금으로 닫힌다.
  - 1만 원 이상인 배당이 우연히 맞을 확률은 허용 범위 양쪽 폭을 1만 원으로 나눈 값이다 [계산]. 체결 없는 날(100원)은 2%이고, 상한(1,000원)일 때 20%다.
  - 지금 보유 규모의 국내 분배금은 1만 원보다 작아 `too_small`로 남는다. (v3부터는 체결·정산이 없는 창이면 이자로 닫힌다, §3.2b.)
- H6c 전에 Thomas가 `--flows`로 규칙이 닫은 것을 다시 볼 수 있다는 점은 그대로다.

### 3.2b 규칙 v3 (`quiet_window.v3`, Thomas 2026-11-03)

**결정:** "기본값대로 승인" (Thomas 2026-11-03, 아래 INC1–INC4 결정안에 대한 답).

**왜:**
- 2026-11-03 `--flows`에 열린 예외 2건은 모두 토스 원화 유입이었고, 둘 다 `too_small`이었다.
  - 창: `2026-10-29T17:34:01Z..2026-10-29T18:34:11Z`, `2026-11-03T04:33:53Z..2026-11-03T05:34:16Z`.
  - Thomas: "이자 같은거" (2026-11-03).
- 토스에는 입출금 기록 API가 없다(§1.1). 그래서 이자도 창의 모양으로만 알아볼 수 있다.
- 이자는 자주 들어오는데, 매번 사람이 닫아야 했다.

**v3에서 더하는 것** (v2의 조건 1–5는 그대로 먼저 본다):
- **INC1:** 잔차를 1만 원 단위로 반올림한 금액이 0이고(5천 원 미만), 잔차가 들어온 돈(+)이며, 창 안에 체결도 정산도 없으면 → 규칙이 `income`으로 닫는다.
  - 체결이나 정산이 있는 창은 뺀다. 거기서 생긴 소액은 수수료나 정산 끝전일 수 있기 때문이다. 그런 창은 지금처럼 `too_small`로 남는다.
- **INC2:** 소액 유출(−)은 자동으로 닫지 않는다(`too_small`). 수수료일 수 있다.
- **INC3:** 배포 전에 열린 2건은 Thomas가 터미널에서 `income`으로 닫는다. 규칙은 배포 뒤에 기록되는 창부터 적용한다.
- **INC4:** 알림은 입금·출금·이자의 개수만 보낸다. 규칙이 닫은 것을 Thomas가 한 번 다시 닫을 수 있다는 점은 그대로다.

**기록:**
- `flow_resolved` 줄에 `requested_by: rule:quiet_window.v3`를 쓴다. `rule_amount_krw`는 유입 전체이고, `rule_remainder_krw`는 0이다. 둘 다 로컬 원장에만 남는다.
- v1·v2가 닫은 줄도 계속 규칙의 것으로 본다(`RULE_IDS`).

**바뀌지 않는 것:**
- 체결·정산이 없는 창만 닫으므로, 매매 증거(`toss_cash_semantics`)에는 영향이 없다. 그 창은 `problem_windows`가 아니다.
- unit 회계(H6b-shadow)에서 `income`은 단위를 늘리지 않는다. 계좌 자신의 수익으로 잡힌다.
- `reconcile_window`와 대조 digest는 그대로다. 새 의미 epoch는 필요 없다.

**틀리는 경우:**
- Thomas가 5천 원 미만을 직접 입금하면, 체결 없는 창에서는 이자로 닫힌다. 그러면 H6c 이후 수익이 그만큼 높게 잡힌다. Thomas가 `--flows`로 보고 한 번 다시 닫을 수 있다.
- 체결 없는 창에 들어온 다른 소액(예: 수수료 환급)도 이자로 닫힌다. [추정: 아직 그런 사례는 보지 못했다]

### 3.3 A가 틀리는 경우 [추정]

- **국내 배당·분배금:** 원천징수(15.4%) 뒤 금액이라 1,000원의 배수일 가능성이 낮다. 둥글게 떨어지면 입금으로 잘못 닫힌다.
  - 그러면 unit 회계에서 단위가 늘어 수익률이 그만큼 낮게 잡힌다(H6c 이후).
  - 지금 목표 배분에서 국내 배당 자산은 국내 주식 10%와 국고채 ETF 몫이다. 분배금은 연 몇 번이다.
- **수수료·세금 정산:** 대개 작은 비정수 금액이라 규칙 밖으로 남는다.
- **입금과 매수를 한 창에 한 경우:** 조건 1이 깨져 규칙 밖이고, 지금처럼 사람이 본다. Thomas에게 "입금 뒤 보드 시각이 한 번 바뀐 다음 매수"를 권한다.
- 틀리는 방향은 "자동으로 닫지 않음"(안전) 아니면 "작은 수익을 입금으로 봄"(성과가 조금 낮게 잡힘)이다. 돈이 빠져나가는 방향의 오류는 없다. 출금을 손실로 보는 반대 방향 오류도 조건 6·7로 줄어든다.

### 3.4 거버넌스

- `PORTFOLIO_CASH_FLOW_LEDGER_V0.1.md`의 원칙("운영자가 봤다고 증거가 되지 않는다", 예외는 Thomas가 닫는다)을 바꾸는 일이다. 그래서 새 결정이다(F1).
- 규칙이 닫는 것은 Toss 잔차뿐이다. 바이낸스 쪽 예외(지급 미확인, 중복, 역전, 형식 오류)는 그대로 사람이 닫는다.
- H6c(unit 권위 전환) 전에는 이 분류가 판정에 쓰이지 않는다. 표시와 준비 상태에만 영향을 준다. 그래서 H6c 전에 몇 주 돌려 보고, 잘못 닫힌 것이 있는지 Thomas가 `--flows`로 확인할 수 있다.

---

## 4. 순서

1. **PR-1(R1–R3):**
   - `toss_needs` 구조 필드;
   - `holdings_status` v1.1 투영과 스키마;
   - Claude 프로필에 추가;
   - 시험;
   - CLAUDE.md 가드레일 한 줄(R2가 예일 때).
   - 병합 → 배포 1회 → 운영 검증.
2. **PR-2(F1–F2):** `quiet_window.v1` 규칙, 규칙이 닫은 것을 다시 여는 명령, 알림, 시험. 병합 → 배포 1회.
3. 두 PR은 서로 기다리지 않는다. PR-2가 먼저 들어가도 된다.

## 5. Thomas 결정 요청

| 결정 | 질문 | 권고 |
|---|---|---|
| **R1** | Claude read door에 `holdings_status` v1.1(신선도 + H6 검사 이름·상태·개수)을 넣는가 | **예** |
| **R2** | 이 투영을 H3의 "표"가 아닌 운영 상태로 보고, CLAUDE.md의 holdings 읽기 문장을 그에 맞게 고치는가 | **예.** 금지 명령 목록은 그대로 둔다 |
| **R3** | `toss_needs`(매수·매도·결제일 중 무엇이 남았는지)를 구조 필드로 더하는가 | **예** |
| **F1** | Toss 입출금을 어떻게 확인하는가: A 조용한 창 규칙 / B 미리 알린 흐름 / C 지금처럼 / D 다른 브로커 | **A.** 규칙 밖은 지금처럼 사람이 본다 |
| **F2** | 자동 분류 알림에 금액을 넣는가 | **아니오.** 방향과 개수만 보낸다(지금 예외 알림과 같은 수준) |

## 6. 이 문서가 하지 않는 것

- 코드, 정책, 스키마, CLAUDE.md를 바꾸지 않는다. 결정 뒤 §4의 PR로 한다.
- 보류 읽기 `runtime_status`, `heartbeat`, `crypto_readiness`는 다루지 않는다.
- H6b-shadow와 H6c의 승인은 다루지 않는다. 그것은 `PORTFOLIO_CASH_FLOW_LEDGER_V0.1.md`의 결정이다.
- Toss 주문 경로(P3)는 다시 열지 않는다.

## 결정 (Thomas 2026-10-26) — 권고대로

"승인: #1313 R1 예, R2 예, R3 예, F1 A, F2 아니오 / #1313 병합, PR-1·PR-2 구현 (Thomas 2026-10-26)"

- **R1 예:** Claude read door가 `holdings_status` v1.1을 답한다.
- **R2 예:** 그 검사 상태는 H3의 표가 아니라 운영 상태다. CLAUDE.md의 holdings 읽기 문장을 그에 맞게 고친다. 금지 명령 목록은 그대로다.
- **R3 예:** `toss_needs`를 구조 필드로 더한다.
- **F1 A:** `quiet_window.v1` 규칙으로 조용한 창의 둥근 KRW 잔차를 입금·출금으로 닫는다. 규칙 밖은 지금처럼 Thomas가 본다.
- **F2 아니오:** 자동 분류 알림에는 방향과 개수만 넣는다.
