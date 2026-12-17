# 선택 도구 · 같은 시드에서 플레이 정책과 변경안 비교하기

Node.js 20 이상에서 추가 패키지 없이 동기식 게임 규칙을 반복 실행한다. 기존 검증 환경이 있으면 그 환경을 우선한다. 실제 게임에 연결한 프로젝트 쪽 모듈을 실행하고 이 파일 옆 `simulate-balance.mjs`의 절대 경로를 첫 인자로 전달한다. 설치 경로를 게임에 저장하지 않는다.

## 게임 규칙 연결

예를 들어 상점 게임에서 같은 기간 동안 다른 구매 전략으로 목표에 도달하는 날을 비교한다. 아래 함수와 필드를 프로젝트의 초기화·플레이어 관측·진행·판정 함수에 맞춘다.

```js
import { pathToFileURL } from 'node:url';
import { startDayOne, visibleState, advanceDay, goalReached, bankrupt } from './rules.mjs';
import { saveCash, buyStock } from './strategies.mjs';
const { simulateBalance } = await import(pathToFileURL(process.argv[2]));

const shop = choose => seed => {
  let state = startDayOne(seed);
  return {
    outcome: () => goalReached(state) ? 'success' : bankrupt(state) ? 'failure' : null,
    step() { state = advanceDay(state, choose(visibleState(state))); },
    metrics: () => ({ cash: state.cash, sold: state.totalSold }),
  };
};
const result = simulateBalance({ save: shop(saveCash), buy: shop(buyStock) },
  { seeds: [11, 12, 13, 14], maxSteps: 30 });
console.log(JSON.stringify(result));
```

- 각 조건은 `seed => { outcome, step, metrics? }` 형태의 새 판 생성 함수다. 시드는 중복 없는 안전한 정수로 지정한다. 같은 시드로 초기 상태·난수·정책을 재현할 책임은 게임 쪽에 있다. 행동에 필요한 내부 기억과 난수도 판마다 초기화한다.
- `step()`은 한 턴, 하루, 고정 시간 간격 등 합의한 한 단위를 진행한다. `maxSteps`는 한 판에서 실행할 최대 진행 횟수다. 호출 하나가 끝나지 않는 경우를 막는 시간제한은 프로젝트 실행 환경에서 설정한다.
- `outcome()`은 초기 상태와 마지막 스텝을 포함해 매번 판정한다. 진행 중은 `null`, 목표 달성은 `success`, 규칙상 실패는 `failure`, 근거 있는 교착은 `stalled`, 승패 없는 관측 기간 종료는 `complete`다. 상한에서 여전히 진행 중이면 도구가 `limit`으로 분류한다. 오류는 조건·시드를 붙여 실행을 중단한다.
- `metrics()`는 종료 시점의 지표를 같은 이름·단위의 유한한 숫자로 반환한다. 누적값과 최솟값 등은 판 안에서 추적한다. 행동 로그가 필요하면 해당 시드만 동일 정책으로 다시 실행하며 저장한다.

## 결과 해석

조건마다 `counts`는 전체 결과별 건수, `successSteps`는 성공한 표본의 수와 50·90백분위 진행량(오름차순에서 올림한 순위, 성공이 없으면 `null`), `runs`는 시드 순서대로 `seed, status, steps, metrics`를 담는다. 같은 시드끼리 성공 여부가 뒤집힌 사례부터 확인한다. 소요량 차이는 양쪽 모두 도달한 쌍의 수와 함께 쓴다. 서로 다른 시점에 끝난 판의 잔액을 비교할 때는 관측 기간도 맞춘다.

예시 시드와 기간은 사용법을 보여 주는 값이다. 튜닝에 사용한 판과 독립 확인용 판을 구별하고, 통계만으로 해법의 부재나 사람의 체감 난이도를 확정하지 않는다.
