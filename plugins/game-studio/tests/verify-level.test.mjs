import test from "node:test";
import assert from "node:assert/strict";
import { searchLevel, verifyMechanic } from "../scripts/verify-level.mjs";

function board(edges, initial = "start") {
  return {
    initial,
    key: state => state,
    goal: state => state === "done",
    actions: state => Object.keys(edges[state] ?? {}),
    step: (state, action) => ({ state: edges[state][action], events: [action] }),
  };
}

const mixed = (_before, _action, result) => result.events.includes("mix");
const puzzle = board({
  start: { wait: "start", pick: "full" },
  full: { undo: "start", mix: "space" },
  space: { pour: "done" },
});

test("정상 해법은 재생 가능하고 배합을 제외하면 순환 후 도달 불가", () => {
  const { status, normal, without } = verifyMechanic(puzzle, mixed);
  assert.equal(status, "required");
  assert.deepEqual(normal.moves, ["pick", "mix", "pour"]);
  const end = normal.moves.reduce((s, a) => puzzle.step(s, a).state, puzzle.initial);
  assert.ok(puzzle.goal(end));
  assert.deepEqual(without, { status: "unreachable", visited: 2 });
});

test("더 긴 우회로도 찾아내고 같은 상태에 도달하는 다른 입력을 보존", () => {
  const model = board({
    start: { mix: "done", move: "spare" },
    spare: { mix: "done", sort: "done" },
  });
  const result = verifyMechanic(model, mixed);
  assert.equal(result.status, "bypass");
  assert.deepEqual(result.normal.moves, ["mix"]);
  assert.deepEqual(result.without.moves, ["move", "sort"]);
});

test("목표를 이미 달성했으면 0수 우회", () => {
  const result = verifyMechanic(board({}, "done"), mixed);
  assert.equal(result.status, "bypass");
  assert.deepEqual(result.without.moves, []);
});

test("정상 해법이 없으면 필수로 판정하지 않는다", () => {
  const result = verifyMechanic(board({ start: { mix: "start" } }), mixed);
  assert.equal(result.status, "unreachable");
  assert.equal(result.without, undefined);
});

test("정상 탐색과 제외 탐색 모두 상태 예산을 지킨다", () => {
  assert.equal(verifyMechanic(puzzle, mixed, { maxStates: 3 }).status, "unknown");
  assert.equal(verifyMechanic(puzzle, mixed, { maxStates: 4 }).status, "required");
  const model = board({ start: { mix: "done", a: "one" }, one: { b: "two" } });
  const result = verifyMechanic(model, mixed, { maxStates: 2 });
  assert.equal(result.status, "unknown");
  assert.deepEqual(result.without, { status: "unknown", visited: 2 });
});

test("상태와 입력이 객체여도 결과를 보존한다", () => {
  const model = {
    initial: { slots: 0 },
    key: s => String(s.slots),
    goal: s => s.slots === 2,
    actions: () => [{ add: 1 }, { add: 2 }],
    step: (s, a) => ({ state: { slots: s.slots + a.add } }),
  };
  assert.deepEqual(searchLevel(model).moves, [{ add: 2 }]);
  assert.deepEqual(model.initial, { slots: 0 });
});

test("잘못된 어댑터 결과와 예산으로 판정하지 않는다", () => {
  assert.throws(() => searchLevel(puzzle, { maxStates: -1 }), /maxStates/);
  assert.throws(() => searchLevel({ ...puzzle, key: () => ({}) }), /key/);
  assert.throws(() => searchLevel({ ...puzzle, goal: () => undefined }), /goal/);
  assert.throws(() => searchLevel({ ...puzzle, step: () => ({ ok: false }) }), /step/);
  assert.throws(() => verifyMechanic(puzzle, () => undefined), /exclude/);
});
