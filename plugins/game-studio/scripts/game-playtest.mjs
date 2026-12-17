// One live browser per run. File handoff lets a terminal agent inspect each PNG before acting.
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { parseArgs } from 'node:util';
import { setTimeout as delay } from 'node:timers/promises';
import { launch, openGame, perform, personas, validate } from './playtest-driver.mjs';

const hash = value => createHash('sha256').update(value).digest('hex');
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const say = data => console.log(JSON.stringify(data));
const request = (dir, frame) => path.join(dir, 'move-' + frame + '.json');
const traceFile = dir => path.join(dir, 'trace.json');

function number(value, max) {
  if (!/^[1-9]\d*$/.test(value) || Number(value) > max) throw Error('1~' + max + ' 정수가 필요합니다.');
  return Number(value);
}

function publish(dir, trace) {
  const tmp = path.join(dir, randomUUID());
  fs.writeFileSync(tmp, JSON.stringify(trace, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
  fs.renameSync(tmp, traceFile(dir));
}

function summary(dir, trace) {
  const last = trace.frames.at(-1);
  return { persona: trace.persona, status: trace.status, frame: last?.index,
    screen: last && path.join(dir, last.file), viewport: trace.viewport, trace: traceFile(dir) };
}

async function step(dir, index, input) {
  const trace = read(traceFile(dir));
  if (trace.status !== 'playing' || String(trace.frames.at(-1).index) !== index)
    throw Error('종료됐거나 이전 화면입니다. status를 확인하세요.');
  const move = JSON.parse(input);
  validate(move, trace.viewport);
  const tmp = path.join(dir, randomUUID());
  fs.writeFileSync(tmp, JSON.stringify(move), { flag: 'wx', mode: 0o600 });
  // Publish only complete inputs and never replace an action already submitted for this frame.
  try { fs.linkSync(tmp, request(dir, index)); }
  finally { fs.unlinkSync(tmp); }
  for (let attempt = 0; attempt < 200; attempt++) {
    await delay(75);
    const next = read(traceFile(dir));
    if (next.status !== 'playing' || next.frames.length !== trace.frames.length) {
      say(summary(dir, next));
      if (next.status === 'error') process.exitCode = 1;
      return;
    }
  }
  throw Error('입력 접수 후 대기 중입니다. 재전송하지 말고 status와 실행기 로그를 확인하세요.');
}

async function run(build, args) {
  const str = { type: 'string' };
  const { values: v } = parseArgs({ args, options: { out: str, persona: str, steps: str,
    seconds: str, tools: str, chrome: str, mobile: { type: 'boolean' } } });
  if (!v.out || !personas.includes(v.persona)) throw Error('--out 새폴더 --persona ' + personas.join('|'));
  const steps = number(v.steps ?? '10', 100);
  const seconds = number(v.seconds ?? '180', 1800);
  const viewport = v.mobile ? { width: 375, height: 812, mobile: true }
                            : { width: 1280, height: 900, mobile: false };
  if (!/\.html?$/i.test(build) || !fs.statSync(build).isFile()) throw Error('로컬 HTML 빌드가 필요합니다.');
  const html = fs.readFileSync(build);
  const dir = path.resolve(v.out);
  fs.mkdirSync(dir, { mode: 0o700 });
  const trace = { version: 1, build: hash(html), persona: v.persona, viewport, steps, seconds,
    status: 'starting', frames: [], actions: [], issues: { errors: 0, blocked: 0 } };
  let browser, page;
  let interrupted = false;
  const stop = () => { interrupted = true; };
  process.once('SIGINT', stop);
  process.once('SIGTERM', stop);
  const capture = async () => {
    await delay(180);
    const png = await page.screenshot({ timeout: 5000 });
    const index = trace.frames.length;
    const file = 'screen-' + index + '.png';
    fs.writeFileSync(path.join(dir, file), png, { flag: 'wx', mode: 0o600 });
    trace.frames.push({ index, file, sha256: hash(png), time: Date.now() });
  };
  try {
    browser = await launch(v.tools, v.chrome);
    trace.browser = browser.version();
    page = await openGame(browser, html, viewport, trace.issues);
    await capture();
    const deadline = trace.frames[0].time + seconds * 1000;
    trace.status = 'playing';
    publish(dir, trace);
    say(summary(dir, trace));
    while (!interrupted && Date.now() < deadline && trace.status === 'playing') {
      const current = trace.frames.at(-1);
      const file = request(dir, current.index);
      if (!fs.existsSync(file)) { await delay(100); continue; }
      const move = read(file);
      validate(move, viewport);
      if (move.type === 'finish') {
        trace.finish = move;
        trace.status = 'finished';
        break;
      }
      const row = { before: current.index, time: Date.now(), move };
      trace.actions.push(row);
      if (move.type === 'restart') {
        await page.context().close();
        page = await openGame(browser, html, viewport, trace.issues);
      } else {
        await perform(page, move, viewport.mobile);
      }
      await capture();
      row.after = trace.frames.at(-1).index;
      row.samePixels = current.sha256 === trace.frames.at(-1).sha256;
      if (trace.actions.length >= steps) trace.status = 'step-limit';
      if (Date.now() >= deadline) trace.status = 'time-limit';
      publish(dir, trace);
    }
    if (trace.status === 'playing') trace.status = interrupted ? 'interrupted' : 'time-limit';
  } catch (err) {
    trace.status = 'error';
    throw err;
  } finally {
    trace.ended = Date.now();
    try { publish(dir, trace); }
    finally { await browser?.close(); }
    say(summary(dir, trace));
  }
}

try {
  const [command, target, ...args] = process.argv.slice(2);
  if (command === 'run' && target) await run(target, args);
  else if (command === 'status' && target && !args.length)
    say(summary(path.resolve(target), read(traceFile(target))));
  else if (command === 'step' && target && args.length === 2) await step(target, ...args);
  else throw Error('run BUILD --out NEW_DIR --persona NAME [--mobile] | status DIR | step DIR FRAME JSON');
} catch (err) {
  console.error('Game Studio · ' + err.message);
  process.exitCode = 1;
}
