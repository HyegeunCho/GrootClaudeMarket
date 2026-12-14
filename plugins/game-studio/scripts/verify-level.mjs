// 단위 비용의 결정적 게임용 BFS. 규칙과 상태 식별 방법은 게임에서 제공한다.
function pathTo(node) {
  const moves = [];
  for (let current = node; current.parent; current = current.parent) {
    moves.push(current.action);
  }
  return moves.reverse();
}

function decision(value, name) {
  if (typeof value !== "boolean") throw new TypeError(name + " must return a boolean");
  return value;
}

export function searchLevel(model, { maxStates = 50_000, exclude } = {}) {
  if (!Number.isSafeInteger(maxStates) || maxStates < 1) {
    throw new RangeError("maxStates must be a positive safe integer");
  }
  const { initial, key, actions, step, goal } = model;
  const identify = state => {
    const id = key(state);
    if (typeof id !== "string") throw new TypeError("key must return a string");
    return id;
  };
  const queue = [{ state: initial, parent: null }];
  const seen = new Set([identify(initial)]);
  if (decision(goal(initial), "goal")) return { status: "solved", moves: [], visited: 1 };

  for (let head = 0; head < queue.length; head++) {
    const parent = queue[head];
    for (const action of actions(parent.state)) {
      const result = step(parent.state, action);
      if (!result || result.ok === false || !Object.hasOwn(result, "state")) {
        throw new TypeError("step must return { state } for each legal action");
      }
      // 같은 상태에 이르는 행동도 효과가 다를 수 있으므로 중복 검사 전에 제외한다.
      if (exclude && decision(exclude(parent.state, action, result), "exclude")) continue;
      const id = identify(result.state);
      if (seen.has(id)) continue;
      if (seen.size >= maxStates) return { status: "unknown", visited: seen.size };
      seen.add(id);
      const next = { state: result.state, action, parent };
      if (decision(goal(next.state), "goal")) {
        return { status: "solved", moves: pathTo(next), visited: seen.size };
      }
      queue.push(next);
    }
  }
  return { status: "unreachable", visited: seen.size };
}

export function verifyMechanic(model, isTarget, { maxStates } = {}) {
  if (typeof isTarget !== "function") throw new TypeError("isTarget must be a function");
  const normal = searchLevel(model, { maxStates });
  if (normal.status !== "solved") return { status: normal.status, normal };

  const without = searchLevel(model, { maxStates, exclude: isTarget });
  const status = { solved: "bypass", unreachable: "required", unknown: "unknown" }[without.status];
  return { status, normal, without };
}
