# 유한 퍼즐의 목표 행동 검사

가능한 입력을 빠짐없이 열거할 수 있고 같은 상태와 입력에서 같은 결과가 나오는 게임에 사용한다. **한 입력이 한 수**인 경우 너비 우선 탐색으로 최소 입력 수를 구한다. 기존 게임에 같은 기능이 있으면 그 검사를 먼저 쓴다.

## 게임 로직 연결

Node.js 20 이상에서 외부 패키지 없이 사용한다. 아래는 프로젝트의 기존 함수에 연결하는 임시 검증 모듈의 예다. 함수 이름과 결과 필드를 실제 게임에 맞춘다. 첫 인자로 이 문서 옆 `verify-level.mjs`의 절대 경로를 넘긴다. 설치 경로를 프로젝트 코드에 고정하지 않는다.

```js
import { pathToFileURL } from "node:url";
import { createBoard, legalMoves, applyMove, isComplete } from "./kernel.mjs";
import { mission } from "./fixture.mjs";
const { verifyMechanic } = await import(pathToFileURL(process.argv[2]));

const model = {
  initial: createBoard(mission),
  // 이 예시는 수 제한이 없고 moves가 기록용 통계인 경우다.
  key: ({ moves, ...board }) => JSON.stringify(board),
  actions: state => legalMoves(mission, state),
  step: (state, input) => {
    const { ok, board, events } = applyMove(mission, state, input);
    if (!ok) throw new Error("legalMoves와 applyMove의 판정 불일치");
    return { state: board, events };
  },
  goal: state => isComplete(mission, state),
};
const isTarget = (before, input, result) => result.events.includes("mixed:O");
const check = verifyMechanic(model, isTarget, { maxStates: 50_000 });
console.log(JSON.stringify(check));
```

- `initial`은 새 판의 상태다. `actions`는 각 상태의 **모든 합법적 입력**을 유한하게 열거한다. 실제 플레이에 없는 치트와 디버그 조작은 제외한다.
- `step`은 원본을 바꾸지 않고 새 `{ state, events }`를 반환한다. 게임이 상태를 직접 변경한다면 호출마다 깊은 복사본을 사용한다. 실패한 전이는 어댑터 오류로 처리한다. 모든 함수는 동기식이다.
- `key`는 이후의 전이, 목표 및 제외 조건에 영향을 주는 모든 정보를 담은 안정적인 문자열이다. 남은 수, 잠금, 해금, 튜토리얼 진행도, 필요한 이력 등을 포함한다. 기록용 누적 수와 시각 효과는 무관함을 확인한 후 제외한다. 서로 다른 가능성을 가진 상태가 같은 키를 쓰면 판정은 무효다.
- `goal`과 `isTarget`은 참·거짓을 반환한다. `isTarget`은 **그 한 번의 전이**에서 목표 행동이 발생했는지를 본다. 여러 수에 걸친 조건이면 필요한 진행도를 상태와 키에 포함한다.

## 결과 해석

| `status` | 해석 |
|---|---|
| `required` | 정상 해법이 있고 목표 행동을 뺀 탐색은 도달 가능한 상태를 모두 소진했다. 모델과 입력 집합의 범위 안에서 필수다. |
| `bypass` | `without.moves`가 우회 반례다. 초기 상태에서 이미 성공한 경우 빈 배열이다. |
| `unreachable` | 정상 탐색부터 목표에 도달하지 못하고 소진됐다. 필수 판정은 하지 않는다. |
| `unknown` | 정상 또는 제외 탐색이 상태 수 한도에 걸렸다. 판정을 보류한다. |

`maxStates`는 탐색별 고유 상태 수 한도다. 기본값은 초기 상태를 포함해 50,000개다. `normal.visited`와 가능한 경우 `without.visited`를 남긴다. 해법만 필요하면 `searchLevel(model, { maxStates })`의 `status`(`solved`, `unreachable`, `unknown`)와 `moves`를 쓴다. 모든 해법과 반례를 게임의 초기화 함수부터 따로 재생해 실제 결과를 확인한다. 프로젝트 테스트로 남길 때는 프로젝트의 표준 검증 환경에서 다시 실행할 수 있게 한다.
