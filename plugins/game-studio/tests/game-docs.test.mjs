import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { stages } from '../scripts/document-store.mjs';

const plugin = fileURLToPath(new URL('../', import.meta.url));
const script = path.join(plugin, 'scripts/game-docs.mjs');
const index = 'docs/game/sync.json';

function project(t) {
  const cwd = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'game studio-')));
  t.after(() => fs.rmSync(cwd, { recursive: true, force: true }));
  const file = name => path.join(cwd, name);
  const read = name => fs.readFileSync(file(name), 'utf8');
  function write(name, value) {
    fs.mkdirSync(path.dirname(file(name)), { recursive: true });
    fs.writeFileSync(file(name), value);
  }
  function run(args, { fail = false, input } = {}) {
    const { status, stdout, stderr } = spawnSync(process.execPath, [script, ...args], {
      cwd, encoding: 'utf8', input: input && JSON.stringify({ cwd, ...input }),
    });
    assert.equal(status, fail ? 1 : 0, args.join(' ') + '\n' + stdout + stderr);
    return stdout.trim() ? JSON.parse(stdout) : stderr.trim();
  }
  function atom(id, { root = 'docs/atomic', status = 'draft', body = '정확한 입력은 한 번만 센다.',
    previous, required } = {}) {
    const key = root + '/_jit_manifest.json';
    const data = fs.existsSync(file(key)) ? JSON.parse(read(key)) : { schema: 'atomic-decomposition/v1', atoms: [] };
    const atomPath = 'atoms/rules/' + id + '.md';
    if (previous) {
      const prior = root + '/atoms/rules/' + previous + '.md';
      write(prior, read(prior).replace('status: draft', 'status: archived'));
    }
    data.atoms = data.atoms.filter(a => a.name !== previous && a.name !== id);
    data.atoms.push({ name: id, regex: '입력', score: 80, path: atomPath });
    write(key, JSON.stringify(data));
    write(root + '/layers/L1_input.md', '---\nname: L1_input\nlayer: 1\n---\n# 입력\n');
    write(root + '/maps/2026-01-01_' + id + '.md', '# 입력 판정\n[[' + id + ']]\n');
    write(root + '/' + atomPath, [
      '---', 'name: ' + id, 'status: ' + status, 'type: rule', 'layer: 1',
      previous ? 'conflicts_with:\n  - ' + previous : '',
      required ? 'requires:\n  - ' + required : '',
      '---', '# 입력 판정', '## Why', '중복 방지', '## Rule', body,
      '## Relations', '- part_of: [[L1_input]]', '',
    ].join('\n'));
  }
  return { cwd, file, read, write, run, atom };
}

const rule = 'timing_judgment_v1';
const note = (id = rule, body = '입력당 한 번만 판정한다.') => '# 기준\n' + body + '\n**현재 Atom** [[' + id + ']]\n';

test('모든 스킬의 직접 호출 경로와 Stop 검사, 마켓 의존성', () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(plugin, '.claude-plugin/plugin.json')));
  assert.ok(manifest.dependencies.includes('atomic-decomposition'));
  assert.deepEqual(fs.readdirSync(path.join(plugin, 'skills')).sort(), Object.keys(stages).sort());
  for (const name of Object.keys(stages)) {
    const md = fs.readFileSync(path.join(plugin, 'skills', name, 'SKILL.md'), 'utf8');
    assert.ok(md.includes('prepare ' + name) && md.includes('workflow.md'));
    assert.match(md, /Stop:[\s\S]+game-docs\.mjs", "stop"/);
    assert.match(md, /Atomic Decomposition \(필수\)/);
    assert.match(md, /EGM \(선택\)/);
  }
});

test('영상·이미지 단계는 브리프와 참조 문서만 준비하고 기존 명세를 재사용한다', t => {
  const { cwd, run, read, write, atom } = project(t);
  const stage = 'game-visual-reference';
  const plan = run(['plan', stage]);
  assert.deepEqual(plan.required, ['brief', 'reference']);
  assert.deepEqual(plan.missing, ['docs/game/brief.md', 'docs/game/reference.md']);
  assert.deepEqual(fs.readdirSync(cwd), []);
  const art = 'docs/visual-reference.md';
  const spec = note(rule, '화면 전환 중에도 현재 위치를 식별할 수 있다.');
  write(art, spec);
  atom(rule);
  const result = run(['prepare', stage, '--session', 'capture']);
  assert.deepEqual(result.created, ['docs/game/brief.md']);
  assert.equal(result.documents.reference, art);
  assert.equal(read(art), spec);
  const stop = () => run(['stop'], { input: { session_id: 'capture' } });
  assert.equal(stop().decision, 'block');
  write(result.documents.brief, note());
  run(['sync', 'brief', 'reference']);
  assert.equal(stop(), '');
  assert.ok(run(['check']).ok);
});

test('기존 제작 기록에 참조 단계를 추가하고 장면 개정 시 QA와 진행 기록을 재검토한다', t => {
  const { run, read, write, atom } = project(t);
  const base = ['game-production', 'game-system-design', 'game-automated-qa'];
  const docs = run(['prepare', ...base]).documents;
  atom(rule);
  for (const file of Object.values(docs)) write(file, note());
  run(['sync', ...Object.keys(docs)]);
  const before = read(index);
  const args = [...base, 'game-visual-reference'];
  assert.deepEqual(run(['plan', ...args]).missing, ['docs/game/reference.md']);
  assert.equal(read(index), before);
  const { documents, created } = run(['prepare', ...args]);
  assert.deepEqual(created, [documents.reference]);
  assert.match(run(['check'], { fail: true }).errors.reference, /작성/);
  write(documents.reference, note(rule, '전환이 시작되면 배경이 어두워진다.'));
  run(['sync', 'reference', 'qa', 'production']);
  write(documents.reference, note(rule, '전환 중에도 전경의 명도를 유지한다.'));
  const stale = run(['check'], { fail: true });
  assert.deepEqual(stale.changes, {
    reference: [documents.reference], qa: [documents.reference], production: [documents.reference],
  });
  run(['sync', 'reference', 'qa', 'production']);
  assert.ok(run(['check']).ok);
});

test('개별 스킬에서 기록한 개선 회차와 채택본을 통합 제작과 QA 재개 시 보존한다', t => {
  const { run, write, read, atom } = project(t);
  const stage = 'game-visual-reference';
  const { brief, reference } = run(['prepare', stage, '--doc', 'reference=art/spec.md']).documents;
  atom(rule);
  write(brief, note());
  const progress = note(rule, '화면 전환 / 지정 4회 / 사용 2회 / 첫 결과 채택 / 2회 검증 중');
  write(reference, progress);
  run(['sync', 'brief', 'reference']);
  const args = ['game-production', stage, 'game-automated-qa'];
  const { documents, created } = run(['prepare', ...args, '--session', 'resume']);
  assert.equal(documents.reference, 'art/spec.md');
  assert.equal(read(reference), progress);
  for (const file of created) write(file, note());
  const stale = run(['check'], { fail: true });
  assert.deepEqual(stale.changes.reference, [documents.system]);
  run(['sync', 'system', 'reference', 'qa', 'production']);
  run(['prepare', 'game-automated-qa', '--session', 'verify']);
  run(['sync', 'system', 'qa']);
  assert.equal(read(reference), progress);
  assert.ok(run(['check']).ok);
});

for (const [stage, role] of [['game-feel', 'feel'], ['game-balance-simulation', 'balance']]) {
  test(stage + ' 단독 준비와 기존 문서 재사용, 진행 중인 세션 확인', t => {
    const { cwd, run, write, read, atom } = project(t);
    const plan = run(['plan', stage]);
    assert.deepEqual(plan.required, ['system', role]);
    assert.deepEqual(plan.missing, ['docs/game/system.md', 'docs/game/' + role + '.md']);
    assert.deepEqual(fs.readdirSync(cwd), []);
    const existing = 'docs/' + stage + '.md';
    write(existing, note());
    atom(rule);
    const { documents, created } = run(['prepare', stage, '--session', 'new']);
    assert.deepEqual(created, [documents.system]);
    assert.equal(documents[role], existing);
    assert.equal(read(existing), note());
    const stop = () => run(['stop'], { input: { session_id: 'new' } });
    assert.equal(stop().decision, 'block');
    write(documents.system, note());
    run(['sync', 'system', role]);
    assert.equal(stop(), '');
    assert.ok(run(['check']).ok);
  });
}

test('기존 제작에 조작감과 밸런스를 연결하고 관련 검토만 다시 연다', t => {
  const { run, write, read, atom } = project(t);
  const original = ['game-production', 'game-visual-reference', 'game-level-generator', 'game-automated-qa'];
  const base = run(['prepare', ...original]).documents;
  atom(rule);
  for (const file of Object.values(base)) write(file, note());
  run(['sync', ...Object.keys(base)]);
  const before = read(index);
  const args = [...original, 'game-feel', 'game-balance-simulation'];
  assert.deepEqual(run(['plan', ...args]).missing, ['docs/game/feel.md', 'docs/game/balance.md']);
  assert.equal(read(index), before);
  const { documents, created } = run(['prepare', ...args]);
  assert.deepEqual(created, [documents.feel, documents.balance]);
  for (const file of Object.values(base)) assert.equal(read(file), note());
  for (const file of created) write(file, note());
  run(['sync', 'feel', 'balance'], { fail: true });
  run(['sync', 'feel', 'balance', 'qa', 'production']);
  for (const [source, affected] of [
    ['reference', ['feel', 'production', 'qa', 'reference']],
    ['levels', ['balance', 'levels', 'production', 'qa']],
    ['feel', ['feel', 'production', 'qa']],
    ['balance', ['balance', 'production', 'qa']],
  ]) {
    write(documents[source], note(rule, source + ' 변경'));
    const report = run(['check'], { fail: true });
    assert.deepEqual(Object.keys(report.changes).sort(), affected);
    run(['sync', ...affected]);
  }
  assert.deepEqual(run(['prepare', ...args]).created, []);
  assert.ok(run(['check']).ok);
});

test('빈 프로젝트에서 필요한 문서만 만들고 재실행해도 수작업 내용을 유지한다', t => {
  const { cwd, run, read, write, atom } = project(t);
  const args = ['game-worldbuilding'];
  assert.deepEqual(run(['plan', ...args]).required, ['brief', 'world']);
  assert.deepEqual(fs.readdirSync(cwd), []);
  const { created, needsInit } = run(['prepare', ...args]);
  assert.deepEqual(created, ['docs/game/brief.md', 'docs/game/world.md']);
  assert.ok(needsInit);
  assert.match(run(['sync', 'brief', 'world'], { fail: true }), /_jit_manifest/);
  atom(rule);
  write(created[0], note());
  const pending = run(['sync', 'brief', 'world'], { fail: true });
  assert.match(pending.errors.world, /작성/);
  assert.equal(JSON.parse(read(index)).documents.brief.review, undefined);
  write(created[1], note(rule, '정확한 입력에는 짧은 확인음을 들려준다.'));
  run(['sync', 'brief', 'world']);
  const before = read(index);
  assert.deepEqual(run(['prepare', ...args]).created, []);
  assert.equal(read(created[0]), note());
  run(['sync', 'brief', 'world']);
  assert.equal(read(index), before);
  assert.ok(run(['check']).ok);
});

test('기존 경로와 다른 위치의 Atom을 찾아 재사용하고 한 문서에 여러 역할을 연결한다', t => {
  const { file, write, read, run, atom } = project(t);
  const original = '기획/경기 규칙.md';
  write(original, note());
  atom(rule, { root: 'decisions' });
  const result = run(['prepare', 'game-system-design', '--doc', 'brief=' + original, '--doc', 'system=' + original]);
  assert.equal(result.atomicRoot, 'decisions');
  assert.deepEqual(result.created, []);
  assert.ok(!fs.existsSync(file('docs/game/system.md')));
  assert.equal(read(original), note());
  run(['sync', 'system', 'brief']);
  const again = run(['prepare', 'game-system-design']);
  assert.equal(again.documents.system, original);
  assert.equal(again.documents.brief, original);
});

test('두 저장소 또는 여러 문서 후보 중 임의로 쓰지 않는다', t => {
  const { run, file, atom, write } = project(t);
  atom(rule, { root: 'game-a' });
  atom(rule, { root: 'game-b' });
  assert.match(run(['prepare', 'game-brief'], { fail: true }), /--atomic/);
  write('docs/game-design.md', note());
  write('docs/game-brief.md', note());
  assert.match(run(['prepare', 'game-brief', '--atomic', 'game-b'], { fail: true }), /--doc/);
  assert.equal(fs.existsSync(file(index)), false);
  run(['prepare', 'game-brief', '--atomic', 'game-b', '--doc', 'brief=docs/game-design.md']);
  run(['sync', 'brief']);
});

test('사용자 규칙 변경 시 옛 링크와 불완전한 검토를 거부하고 과거 본문을 보존한다', t => {
  const { write, read, atom, run } = project(t);
  const next = 'timing_judgment_v2';
  const files = run(['prepare', 'game-automated-qa']).documents;
  atom(rule);
  write(files.system, note());
  write(files.qa, note());
  run(['sync', 'system', 'qa']);
  const prior = read(index);
  atom(next, { previous: rule, body: '입력 시각과 기기 보정값을 함께 사용한다.' });
  const stale = run(['check'], { fail: true });
  assert.match(stale.errors.qa, /timing_judgment_v2/);
  write(files.system, note(next, '기기 지연을 보정한다.'));
  run(['sync', 'system'], { fail: true });
  assert.equal(read(index), prior);
  write(files.qa, note(next, '지연 보정 전후를 재검사했다.'));
  run(['sync', 'system', 'qa']);
  assert.ok(run(['check']).ok);
  assert.match(read('docs/atomic/atoms/rules/' + rule + '.md'), /archived[\s\S]+한 번만 센다/);
});

test('에이전트가 새 데이터로 바꾸면 영향받은 문서만 재검토한다', t => {
  const { write, atom, run, read } = project(t);
  const files = run(['prepare', 'game-level-generator']).documents;
  atom(rule);
  write(files.system, note());
  write('data/tempo.json', '{"bpm":90}');
  write(files.levels, note() + '**참조 파일** `data/tempo.json`\n');
  run(['sync', 'system', 'levels']);
  const before = read(index);
  write('data/tempo.json', '{"bpm":120}');
  assert.deepEqual(run(['check'], { fail: true }).changes, { levels: ['data/tempo.json'] });
  run(['sync', 'system'], { fail: true });
  assert.equal(read(index), before);
  write(files.levels, read(files.levels) + '에이전트 판단으로 구간 속도를 수정하고 재생 확인.\n');
  run(['sync', 'levels']);
  assert.ok(run(['check']).ok);
});

test('같은 경로의 미디어 교체와 삭제를 원본 바이트 기준으로 검출한다', t => {
  const { run, file, read, write, atom } = project(t);
  const { brief, reference } = run(['prepare', 'game-visual-reference']).documents;
  atom(rule);
  write(brief, note());
  const clip = 'art/전환 장면.mp4';
  const bytes = Buffer.alloc(600_000, 0xff);
  write(clip, bytes);
  write('art/icon.png', Buffer.from([13, 10]));
  write(reference, note() + '**참조 미디어** `' + clip + '` `art/icon.png`\n');
  run(['sync', 'brief', 'reference']);
  const before = read(index);
  const hashes = JSON.parse(before).documents.reference.review.files;
  assert.equal(hashes[clip], createHash('sha256').update(bytes).digest('hex'));
  bytes[bytes.length - 1] = 0xfe; // UTF-8로 읽으면 두 바이트 모두 같은 대체 문자다.
  write(clip, bytes);
  write('art/icon.png', Buffer.from([10]));
  assert.deepEqual(run(['check'], { fail: true }).changes, { reference: [clip, 'art/icon.png'] });
  run(['sync', 'brief'], { fail: true });
  assert.equal(read(index), before);
  run(['sync', 'reference']);
  assert.ok(run(['check']).ok);
  fs.unlinkSync(file(clip));
  assert.match(run(['check'], { fail: true }).errors.reference, /전환 장면/);
});

test('미디어만 적은 빈 문서와 잘못된 미디어 참조는 동기화하지 않는다', t => {
  const { run, write, atom, file } = project(t);
  const { brief, reference } = run(['prepare', 'game-visual-reference']).documents;
  atom(rule);
  write(brief, note());
  write('icon.png', 'sample');
  fs.symlinkSync(file('icon.png'), file('link.png'));
  const invalid = (body, error) => {
    write(reference, body);
    assert.match(run(['sync', 'brief', 'reference'], { fail: true }).errors.reference, error);
  };
  invalid('**현재 Atom** [[' + rule + ']]\n**참조 미디어** `icon.png`', /작성/);
  invalid(note() + '**참조 미디어** icon.png', /백틱/);
  invalid(note() + '**참조 미디어** `../icon.png`', /상대 경로/);
  invalid(note() + '**참조 미디어** `link.png`', /링크/);
  invalid(note() + '**참조 미디어** `icon.png`\n**참조 파일** `icon.png`', /하나로만/);
});

test('누락된 분해 기록, 파괴적인 본문 변경, 오래된 선행 결정을 검출한다', t => {
  const { file, write, atom, run } = project(t);
  const child = 'input_feedback_v1';
  atom(rule);
  atom(child, { required: rule });
  const files = run(['prepare', 'game-brief']).documents;
  write(files.brief, note(child));
  run(['sync', 'brief']);
  fs.unlinkSync(file('docs/atomic/maps/2026-01-01_' + rule + '.md'));
  assert.match(run(['check'], { fail: true }).errors.brief, /maps/);
  atom(rule, { body: '중복 입력도 모두 점수로 처리한다.' });
  assert.match(run(['sync', 'brief'], { fail: true }).errors.brief, /같은 버전/);
  atom(rule);
  atom('timing_judgment_v2', { previous: rule });
  assert.match(run(['check'], { fail: true }).errors.brief, /timing_judgment_v2/);
});

test('다른 세션, 검사를 마친 작업과 재시도에서는 종료를 막지 않는다', t => {
  const { atom, run, write } = project(t);
  const checkStop = (session_id, stop_hook_active = false) => run(['stop'], { input: { session_id, stop_hook_active } });
  assert.equal(checkStop('here'), '');
  const files = run(['prepare', 'game-brief', '--session', 'here']).documents;
  assert.equal(checkStop('here').decision, 'block');
  assert.equal(checkStop('other'), '');
  assert.equal(checkStop('here', true), '');
  atom(rule);
  write(files.brief, note());
  run(['sync', 'brief']);
  assert.equal(checkStop('here'), '');
});

test('프로젝트 밖 경로·심볼릭 링크·잘못된 기존 기록을 거부한다', t => {
  const { file, write, run, read } = project(t);
  for (const p of ['../elsewhere.md', '/tmp/elsewhere.md', '.git/other.md']) {
    assert.match(run(['prepare', 'game-brief', '--doc', 'brief=' + p], { fail: true }), /상대 경로/);
  }
  fs.mkdirSync(file('notes'));
  fs.symlinkSync(file('notes'), file('linked'), 'dir');
  assert.match(run(['prepare', 'game-brief', '--doc', 'brief=linked/test.md'], { fail: true }), /링크/);
  write(index, '{}');
  run(['prepare', 'game-brief'], { fail: true });
  assert.equal(read(index), '{}');
});

test('상위 문서가 변경되면 관련 작업만 다시 확인하고 무관한 문서는 보존한다', t => {
  const { atom, run, write, read } = project(t);
  const files = run(['prepare', ...Object.keys(stages)]).documents;
  assert.equal(Object.keys(files).length, 10);
  atom(rule);
  for (const file of Object.values(files)) write(file, note());
  run(['sync', ...Object.keys(files)]);
  write(files.system, note(rule, '에이전트가 판정 시각의 설명을 보완했다.'));
  const stale = run(['check'], { fail: true });
  assert.deepEqual(Object.keys(stale.changes).sort(), ['balance', 'feel', 'levels', 'playtest', 'production', 'qa', 'reference', 'system']);
  run(['sync', 'system', 'qa', 'levels', 'reference', 'feel', 'balance', 'playtest', 'production']);
  assert.equal(read(files.world), note());
  assert.ok(run(['check']).ok);
});

test('버전을 올리는 과정에서 보관한 구버전 본문을 고치면 거부한다', t => {
  const { atom, run, write, read } = project(t);
  const files = run(['prepare', 'game-brief']).documents;
  atom(rule);
  write(files.brief, note());
  run(['sync', 'brief']);
  const next = 'timing_judgment_v2';
  atom(next, { previous: rule });
  const previous = 'docs/atomic/atoms/rules/' + rule + '.md';
  write(previous, read(previous) + '잘못된 덮어쓰기\n');
  write(files.brief, note(next));
  assert.match(run(['sync', 'brief'], { fail: true }).errors.brief, /구버전 본문/);
});

test('유효한 링크와 함께 잘못 쓴 링크가 있어도 자동으로 통과하지 않는다', t => {
  const { atom, run, write } = project(t);
  const files = run(['prepare', 'game-brief']).documents;
  atom(rule);
  write(files.brief, note().trim() + ' [[malformed]]\n');
  assert.match(run(['sync', 'brief'], { fail: true }).errors.brief, /Atom 이름/);
});

test('독립 AI 플레이 문서와 기존 QA 분리, 통합 제작 시 관련 문서만 재검토', t => {
  const { cwd, atom, run, read, write } = project(t);
  const stage = 'game-playtest-agent';
  assert.deepEqual(run(['plan', stage]).required, ['playtest']);
  assert.deepEqual(fs.readdirSync(cwd), []);
  atom(rule);
  const existing = 'docs/game-playtest-agent.md';
  write(existing, note());
  const first = run(['prepare', stage, '--session', 'player']);
  assert.equal(first.documents.playtest, existing);
  assert.deepEqual(first.created, []);
  run(['sync', 'playtest']);
  const { documents } = run(['prepare', 'game-production', 'game-automated-qa']);
  for (const role of ['brief', 'production', 'system', 'qa']) write(documents[role], note());
  run(['sync', ...Object.keys(documents)]);
  write(existing, note(rule, '초심자 시행의 화면과 입력을 대조했다.'));
  assert.deepEqual(Object.keys(run(['check'], { fail: true }).changes).sort(), ['playtest', 'production']);
  run(['sync', 'playtest', 'production']);
  assert.equal(read(documents.qa), note());
  assert.ok(run(['check']).ok);
});
