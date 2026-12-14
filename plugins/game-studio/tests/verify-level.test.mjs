import test from "node:test";
import assert from "node:assert/strict";
import { searchLevel, verifyMechanic } from "../scripts/verify-level.mjs";

function graph(edges, initial = "start") {
  return {
    initial,
    key: state => state,
    goal: state => state === "done",
    actions: state => Object.keys(edges[state] ?? {}),
    step: (state, action) => ({ state: edges[state][action], events: [action] }),
  };
}

const opened = (_before, _action, result) => result.events.includes("unlock");
const scenario = graph({
  start: { wait: "start", approach: "gate" },
  gate: { undo: "start", unlock: "open" },
  open: { enter: "done" },
});

test("정상 해법은 재생 가능하고 잠금 해제를 제외하면 순환 후 도달 불가", () => {
  const { status, normal, without } = verifyMechanic(scenario, opened);
  assert.equal(status, "required");
  assert.deepEqual(normal.moves, ["approach", "unlock", "enter"]);
  const end = normal.moves.reduce((s, a) => scenario.step(s, a).state, scenario.initial);
  assert.ok(scenario.goal(end));
  assert.deepEqual(without, { status: "unreachable", visited: 2 });
});

test("더 긴 우회로도 찾아내고 같은 상태에 도달하는 다른 입력을 보존", () => {
  const model = graph({
    start: { unlock: "done", move: "spare" },
    spare: { unlock: "done", detour: "done" },
  });
  const result = verifyMechanic(model, opened);
  assert.equal(result.status, "bypass");
  assert.deepEqual(result.normal.moves, ["unlock"]);
  assert.deepEqual(result.without.moves, ["move", "detour"]);
});

test("목표를 이미 달성했으면 0수 우회", () => {
  const result = verifyMechanic(graph({}, "done"), opened);
  assert.equal(result.status, "bypass");
  assert.deepEqual(result.without.moves, []);
});

test("정상 해법이 없으면 필수로 판정하지 않는다", () => {
  const result = verifyMechanic(graph({ start: { unlock: "start" } }), opened);
  assert.equal(result.status, "unreachable");
  assert.equal(result.without, undefined);
});

test("정상 탐색과 제외 탐색 모두 상태 예산을 지킨다", () => {
  assert.equal(verifyMechanic(scenario, opened, { maxStates: 3 }).status, "unknown");
  assert.equal(verifyMechanic(scenario, opened, { maxStates: 4 }).status, "required");
  const model = graph({ start: { unlock: "done", a: "one" }, one: { b: "two" } });
  const result = verifyMechanic(model, opened, { maxStates: 2 });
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
  assert.throws(() => searchLevel(scenario, { maxStates: -1 }), /maxStates/);
  assert.throws(() => searchLevel({ ...scenario, key: () => ({}) }), /key/);
  assert.throws(() => searchLevel({ ...scenario, goal: () => undefined }), /goal/);
  assert.throws(() => searchLevel({ ...scenario, step: () => ({ ok: false }) }), /step/);
  assert.throws(() => verifyMechanic(scenario, () => undefined), /exclude/);
});
