// 정책과 규칙은 게임에서 제공한다. 매번 같은 시드로 독립된 판을 생성한다.
function play(create, seed, maxSteps) {
  const game = create(seed);
  let steps = 0;
  let status = game.outcome();
  while (status === null && steps < maxSteps) {
    const result = game.step();
    if (typeof result?.then === 'function') throw new TypeError('step must be synchronous');
    steps++;
    status = game.outcome();
  }
  if (status === null) status = 'limit';
  else if (!['success', 'failure', 'stalled', 'complete'].includes(status)) {
    throw new TypeError('invalid outcome');
  }
  const metrics = game.metrics === undefined ? {} : game.metrics();
  if (!metrics || Object.getPrototypeOf(metrics) !== Object.prototype ||
      !Object.values(metrics).every(Number.isFinite)) {
    throw new TypeError('metrics must be a plain object of finite numbers');
  }
  return { seed, status, steps, metrics: { ...metrics } };
}

// 최근접 순위법. 미도달 표본은 성공 소요량 대신 결과별 건수에 남긴다.
function successSteps(runs) {
  const values = runs.filter(run => run.status === 'success').map(run => run.steps).sort((a, b) => a - b);
  const n = values.length;
  if (!n) return null;
  return { n, p50: values[Math.ceil(n * 0.5) - 1], p90: values[Math.ceil(n * 0.9) - 1] };
}

export function simulateBalance(profiles, { seeds, maxSteps }) {
  if (!Number.isSafeInteger(maxSteps) || maxSteps < 1) throw new RangeError('invalid maxSteps');
  if (!Array.isArray(seeds) || !seeds.length || new Set(seeds).size !== seeds.length ||
      !Array.from(seeds).every(Number.isSafeInteger)) {
    throw new RangeError('provide distinct integer seeds');
  }
  const cases = Object.entries(profiles);
  if (!cases.length || cases.some(([name, create]) => !name.trim() || typeof create !== 'function')) {
    throw new TypeError('provide named profiles');
  }
  let metricKeys;
  return Object.fromEntries(cases.map(([name, create]) => {
    const counts = { success: 0, failure: 0, stalled: 0, complete: 0, limit: 0 };
    const runs = seeds.map(seed => {
      try {
        const run = play(create, seed, maxSteps);
        const keys = JSON.stringify(Object.keys(run.metrics).sort());
        metricKeys ??= keys;
        if (metricKeys !== keys) throw new TypeError('inconsistent metric names');
        counts[run.status]++;
        return run;
      } catch (error) {
        throw new Error(name + ' / seed ' + seed + ' — ' + error.message, { cause: error });
      }
    });
    return [name, { counts, successSteps: successSteps(runs), runs }];
  }));
}
