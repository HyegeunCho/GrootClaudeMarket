// 게임 프로젝트 루트에서 실행한다. plan, check, stop은 파일을 쓰지 않는다.
import fs from 'node:fs';
import { parseArgs, isDeepStrictEqual } from 'node:util';
import { digest, indexFile, load, mediaDigest, prepare, read, resolveFile, save } from './document-store.mjs';
import { openAtomic } from './atomic-links.mjs';

const upstream = {
  brief: [], world: ['brief'], system: ['brief'], levels: ['system'],
  reference: ['brief', 'world', 'system'],
  feel: ['brief', 'world', 'system', 'reference'],
  balance: ['brief', 'system', 'levels'],
  playtest: ['brief', 'system', 'levels', 'reference', 'feel', 'balance'],
  qa: ['system', 'levels', 'reference', 'feel', 'balance'],
  production: ['brief', 'world', 'system', 'levels', 'reference', 'feel', 'balance', 'qa', 'playtest'],
};

function review(root, documents, role, snapshot) {
  const { path } = documents[role];
  const text = read(root, path);
  const lines = text.split('\n');
  const links = lines.filter(s => s.startsWith('**현재 Atom**'));
  const content = lines.filter(line => !/^(#|<!--|\*\*(현재 Atom|참조 파일|참조 미디어)\*\*)/.test(line)).join('').trim();
  if (!content || text.includes('[작성 필요]')) throw new Error('작성하지 않은 문서 또는 항목');
  if (!links.length) throw new Error('**현재 Atom** 근거 누락');
  const names = [];
  for (const line of links) {
    const refs = line.slice('**현재 Atom**'.length).trim();
    if (/^없음 — \S/.test(refs)) continue;
    const ids = refs.split(/[\s,]+/);
    for (const id of ids) {
      const match = id.match(/^\[\[([a-z][a-z0-9_]*_v[1-9]\d*)\]\]$/);
      if (!match) throw new Error('Atom 이름과 버전 또는 해당 사항이 없는 사유를 확인하세요.');
      names.push(match[1]);
    }
  }
  const files = Object.create(null);
  const media = new Set();
  for (const parent of upstream[role]) {
    const file = documents[parent]?.path;
    if (file && file !== path) files[file] = digest(read(root, file));
  }
  for (const line of lines) {
    const label = line.match(/^\*\*(참조 파일|참조 미디어)\*\*/)?.[1];
    if (!label) continue;
    const sources = [...line.matchAll(/`([^`]+)`/g)].map(m => m[1]);
    if (!sources.length) throw new Error(label + ' 경로를 백틱으로 감싸세요.');
    for (const file of sources) {
      if (file === indexFile || file === path) throw new Error('문서의 자기 참조: ' + file);
      if (label === '참조 미디어') media.add(file);
      else files[file] = digest(read(root, file));
    }
  }
  for (const file of media) {
    if (Object.hasOwn(files, file)) throw new Error('텍스트와 미디어 중 하나로만 참조하세요: ' + file);
    files[file] = mediaDigest(root, file);
  }
  return { text: digest(text), atoms: snapshot(names, documents[role].review?.atoms), files };
}

function inspect(root, state, reviewed) {
  if (!state || !Object.keys(state.documents).length) throw new Error('등록한 문서가 없습니다. prepare부터 실행하세요.');
  for (const role of reviewed) {
    if (!Object.hasOwn(state.documents, role)) throw new Error('등록되지 않은 문서: ' + role);
  }
  const snapshot = openAtomic(root, state.atomicRoot);
  const changes = {}, errors = {};
  for (const [role, doc] of Object.entries(state.documents)) {
    try {
      const before = doc.review;
      const now = review(root, state.documents, role, snapshot);
      const differences = [];
      if (now.text !== before?.text) differences.push(doc.path);
      for (const key of ['atoms', 'files']) {
        const old = before?.[key] ?? {};
        for (const id of new Set([...Object.keys(now[key]), ...Object.keys(old)])) {
          if (!isDeepStrictEqual(old[id], now[key][id])) differences.push(id);
        }
      }
      if (differences.length) {
        changes[role] = differences;
        if (!reviewed.includes(role)) throw new Error('재검토 필요');
        doc.review = now;
      }
    } catch (error) {
      errors[role] = doc.path + ' — ' + error.message;
    }
  }
  return { ok: !Object.keys(errors).length, changes, errors };
}

function run(root, action, args) {
  if (action === 'plan' || action === 'prepare') {
    const { values, positionals } = parseArgs({
      args, allowPositionals: true,
      options: { doc: { type: 'string', multiple: true }, atomic: { type: 'string' }, session: { type: 'string' } },
    });
    return prepare(root, positionals, values, action === 'prepare');
  }
  if (action !== 'check' && action !== 'sync') throw new Error('plan | prepare | sync | check');
  if (action === 'sync' && !args.length) throw new Error('검토한 문서 역할을 지정하세요. 예) sync brief system');
  if (action === 'check' && args.length) throw new Error('check는 등록된 문서 전체를 검사합니다.');
  const original = load(root);
  const state = structuredClone(original);
  const report = inspect(root, state, args);
  if (action === 'sync' && report.ok) {
    delete state.pending;
    save(root, state, original);
  } else if (action === 'check' && state.pending) {
    report.ok = false;
    report.errors.pending = '진행 중인 문서 작업의 검토가 끝나지 않았습니다.';
  }
  return report;
}

// 스킬을 실행하고 prepare를 기록한 세션에서만 한 차례 확인한다.
// 다른 프로젝트의 오류나 승인 대기가 무한 재시도로 이어지지 않게 한다.
function stop() {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  if (input.stop_hook_active || !input.session_id || !input.cwd) return;
  const root = fs.realpathSync(input.cwd);
  if (!fs.existsSync(resolveFile(root, indexFile))) return;
  if (load(root).pending !== digest(input.session_id)) return;
  console.log(JSON.stringify({
    decision: 'block',
    reason: 'Game Studio 문서 동기화가 남았습니다. check로 확인하고 변경된 문서와 Atom을 대조한 뒤 sync와 check를 실행하세요. 권한이나 결정이 필요하면 미완료 항목과 사유를 보고하세요.',
  }));
}

const [action, ...args] = process.argv.slice(2);
try {
  if (action === 'stop') {
    stop();
  } else {
    const report = run(process.cwd(), action, args);
    console.log(JSON.stringify(report, null, 2));
    if (report.ok === false) process.exitCode = 1;
  }
} catch (error) {
  console.error('Game Studio: ' + error.message);
  process.exitCode = 1;
}
