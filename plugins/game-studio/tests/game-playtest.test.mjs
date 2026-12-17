import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';
import { validate, perform } from '../scripts/playtest-driver.mjs';

const script = fileURLToPath(new URL('../scripts/game-playtest.mjs', import.meta.url));
const view = { width: 375, height: 812, mobile: true };
const action = args => ({ observation: '버튼 표시', expected: '상태 변화', ...args });
const tap = action({ type: 'tap', at: [120, 110] });
const finish = { type: 'finish', observation: '목표 도달', reason: 'goal' };
const cmd = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: 'utf8', timeout: 18000 });

test('행동·좌표·시간·키·관찰을 제한하고 임의 코드나 추가 필드를 거절한다', () => {
  for (const move of [tap, finish, action({ type: 'tap', at: [0, 811] }),
    action({ type: 'hold', ms: 3000, key: 'ArrowLeft' })]) validate(move, view);
  for (const bad of [null, {}, { type: 'constructor' }, { type: 'evaluate' }, { ...tap, js: '1' },
    { ...tap, expected: '' }, { ...tap, observation: 1 }, { ...tap, at: [-1, 1] },
    { ...tap, at: [375, 1] }, { ...tap, at: [0, 812] }, { ...tap, at: [1.1, 3] },
    action({ type: 'drag', from: [1, 2] }), action({ type: 'key', key: 'Meta+A' }),
    action({ type: 'wait', ms: 3001 }), action({ type: 'hold', key: 'a', ms: 0 }),
    { ...finish, reason: 'pass' }]) assert.throws(() => validate(bad, view));
  assert.throws(() => validate(action({ type: 'cancel', from: [0, 0], to: [2, 2] }),
    { ...view, mobile: false }));
});

test('마우스 드래그가 도중에 실패해도 놓고, 키 누름 시간을 전달한다', async () => {
  const events = [];
  const page = {
    mouse: {
      move: (x, y) => { events.push([x, y]); if (x === 3) throw Error('test'); },
      down: () => events.push('down'), up: () => events.push('up'),
    },
    keyboard: { press: (...args) => events.push(args) },
  };
  await assert.rejects(perform(page, { type: 'drag', from: [1, 2], to: [3, 4] }, false), /test/);
  await perform(page, { type: 'hold', key: 'Space', ms: 77 }, false);
  assert.deepEqual(events, [[1, 2], 'down', [3, 4], 'up', ['Space', { delay: 77 }]]);
});

function project(t) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'playtest '));
  t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
  const build = path.join(tmp, '게임.html');
  fs.writeFileSync(build, `<!doctype html><meta name="viewport" content="width=device-width">
    <style>html {touch-action:none}</style><script>
    document.addEventListener('pointerup', () => document.body.style.background = 'red');
    document.addEventListener('pointercancel', () => document.body.style.background = 'blue');
    </script><body></body>`);
  return { tmp, build, out: path.join(tmp, 'session') };
}

test('기존 기록 보존, 예산·유형·중복 명령 검사', t => {
  const { build, out } = project(t);
  const run = (...args) => cmd('run', build, '--out', out, '--persona', 'novice', ...args);
  assert.equal(run('--seconds', '0').status, 1);
  assert.equal(run('--steps', '101').status, 1);
  assert.equal(cmd('run', build, '--out', out, '--persona', 'other').status, 1);
  assert.ok(!fs.existsSync(out));
  fs.mkdirSync(out);
  const file = path.join(out, 'move-0.json');
  fs.writeFileSync(file, 'previous');
  fs.writeFileSync(path.join(out, 'trace.json'), JSON.stringify({
    status: 'playing', viewport: view, frames: [{ index: 0, file: 'screen-0.png' }],
  }));
  assert.equal(run().status, 1);
  assert.equal(cmd('step', out, '0', JSON.stringify(tap)).status, 1);
  assert.equal(fs.readFileSync(file, 'utf8'), 'previous');
});

const tools = process.env.PLAYTEST_TOOLS;
const live = { skip: !tools && 'PLAYTEST_TOOLS에 playwright-core가 설치된 프로젝트 경로 필요', timeout: 30000 };

async function session(t, args) {
  const { build, out } = project(t);
  const proc = spawn(process.execPath, [script, 'run', build, '--out', out,
    '--tools', tools, '--persona', 'recovery', '--mobile', ...args]);
  const done = once(proc, 'close');
  t.after(() => { if (proc.exitCode === null) proc.kill(); });
  let errors = '';
  proc.stderr.on('data', data => { errors += data; });
  const file = path.join(out, 'trace.json');
  for (let i = 0; !fs.existsSync(file) && proc.exitCode === null && i < 300; i++) await delay(40);
  const trace = () => JSON.parse(fs.readFileSync(file, 'utf8'));
  assert.ok(fs.existsSync(file) && trace().status === 'playing', errors);
  function step(frame, move, success = true) {
    const result = cmd('step', out, String(frame), JSON.stringify(move));
    assert.equal(result.status, success ? 0 : 1, result.stderr + errors);
    if (success) return JSON.parse(result.stdout);
  }
  async function end() {
    const [code] = await done;
    assert.equal(code, 0, errors);
    return trace();
  }
  return { step, end, out };
}

test('Chrome에서 실제 터치와 취소를 구별하고 같은 화면 재전송을 거부한다', live, async t => {
  const { step, end, out } = await session(t, ['--steps', '5']);
  assert.equal(JSON.parse(cmd('status', out).stdout).frame, 0);
  step(0, action({ type: 'cancel', from: [50, 100], to: [250, 300] }));
  step(0, tap, false);
  step(1, action({ type: 'restart' }));
  step(2, tap);
  step(3, action({ type: 'observe' }));
  assert.equal(step(4, finish).status, 'finished');
  const trace = await end();
  assert.equal(trace.actions.length, 4);
  assert.equal(trace.finish.reason, 'goal');
  const hashes = trace.frames.map(f => f.sha256);
  assert.equal(hashes[0], hashes[2]);
  assert.notEqual(hashes[0], hashes[1]);
  assert.notEqual(hashes[3], hashes[0]);
  assert.notEqual(hashes[3], hashes[1]);
  assert.equal(hashes[3], hashes[4]);
  assert.deepEqual(trace.issues, { errors: 0, blocked: 0 });
  step(4, tap, false);
});

test('마지막 조작의 증거를 남기고 예산 소진으로 종료한다', live, async t => {
  const { step, end } = await session(t, ['--steps', '1']);
  assert.equal(step(0, tap).status, 'step-limit');
  const trace = await end();
  assert.equal(trace.actions[0].after, 1);
  assert.equal(trace.frames.length, 2);
  assert.ok(!trace.finish);
});

test('명령이 없어도 세션 시간 한도에 종료한다', live, async t => {
  const { end } = await session(t, ['--seconds', '1']);
  const trace = await end();
  assert.equal(trace.status, 'time-limit');
  assert.equal(trace.actions.length, 0);
});
