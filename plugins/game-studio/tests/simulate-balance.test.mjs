import test from 'node:test';
import assert from 'node:assert/strict';
import { simulateBalance } from '../scripts/simulate-balance.mjs';

const shop = gain => seed => {
  let cash = seed;
  return {
    outcome: () => cash >= 10 ? 'success' : cash < 0 ? 'failure' : null,
    step() { cash += gain; },
    metrics: () => ({ cash }),
  };
};

test('같은 시드끼리 비교하고 진행 한도에서 성공한 판과 미도달 판을 구분한다', () => {
  const options = { seeds: [10, 7, 8, 5, -1], maxSteps: 3 };
  const profiles = { original: shop(1), increased: shop(2) };
  const result = simulateBalance(profiles, options);
  assert.deepEqual(result, simulateBalance(profiles, options));
  const { original, increased } = result;
  for (const group of [original, increased]) assert.deepEqual(group.runs.map(r => r.seed), options.seeds);
  assert.deepEqual(original.counts, { success: 3, failure: 1, stalled: 0, complete: 0, limit: 1 });
  assert.deepEqual(original.successSteps, { n: 3, p50: 2, p90: 3 });
  assert.deepEqual(original.runs[0], { seed: 10, steps: 0, status: 'success', metrics: { cash: 10 } });
  assert.deepEqual(original.runs[3], { seed: 5, steps: 3, status: 'limit', metrics: { cash: 8 } });
  assert.deepEqual(increased.runs[3], { seed: 5, steps: 3, status: 'success', metrics: { cash: 11 } });
  assert.equal(increased.counts.success, 4);
});

test('승패 없는 관측 종료와 교착을 구별하고 성공 표본이 없을 때 백분위를 만들지 않는다', () => {
  const observe = seed => {
    let steps = 0;
    return { outcome: () => seed === 0 ? 'stalled' : steps === 2 ? 'complete' : null, step() { steps++; } };
  };
  const { trial } = simulateBalance({ trial: observe }, { seeds: [0, 1], maxSteps: 2 });
  assert.deepEqual(trial.counts, { success: 0, failure: 0, stalled: 1, complete: 1, limit: 0 });
  assert.equal(trial.successSteps, null);
});

test('잘못된 한도·시드·전략과 측정 오류를 게임 실패로 집계하지 않는다', () => {
  const run = (create, seeds = [5], maxSteps = 1) => simulateBalance({ test: create }, { seeds, maxSteps });
  for (const bad of [[], [1, 1], [0.5]]) assert.throws(() => run(shop(1), bad), /seeds/);
  assert.throws(() => run(shop(1), [1], 0), /maxSteps/);
  assert.throws(() => run(null), /profiles/);
  assert.throws(() => run(() => ({ outcome: () => 'limit' })), /test .*seed 5.*outcome/);
  assert.throws(() => run(() => ({ outcome: () => null, step: async () => {} })), /synchronous/);
  assert.throws(() => run(() => ({ outcome: () => 'success', metrics: () => ({ x: NaN }) })), /finite/);
  assert.throws(() => run(x => ({ outcome: () => 'failure', metrics: () => ({ [x]: x }) }), [1, 2]), /seed 2.*metric/);
});
