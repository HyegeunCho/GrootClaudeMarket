// 프로젝트 바깥의 파일과 기존 문서 본문은 쓰지 않는다.
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';

export const digest = value => createHash('sha256').update(value).digest('hex');
export const indexFile = 'docs/game/sync.json';
export const stages = {
  'game-brief': ['brief'],
  'game-worldbuilding': ['brief', 'world'],
  'game-visual-reference': ['brief', 'reference'],
  'game-system-design': ['brief', 'system'],
  'game-level-generator': ['system', 'levels'],
  'game-feel': ['system', 'feel'],
  'game-balance-simulation': ['system', 'balance'],
  'game-playtest-agent': ['playtest'],
  'game-automated-qa': ['system', 'qa'],
  'game-production': ['brief', 'production'],
};

const templates = {
  brief: ['제작 브리프', '대상과 핵심 행동', '재미 가설과 관찰 방법', '범위와 제외 사항'],
  world: ['세계관과 표현', '핵심 정서와 일관성 기준', '표현 예시와 금지 사례', '상황별 피드백과 진행'],
  reference: ['영상·이미지 기반 제작', '장면별 관찰과 플레이 의도', '리소스 규격과 제작 결과', '연출 순서와 구현 조건', '전체·영역별 비교와 개선 횟수, 남은 차이'],
  system: ['시스템 설계', '규칙과 입력 전후 상태', '예외와 복귀', '데이터와 인수 조건'],
  levels: ['콘텐츠 설계', '경험 목표와 제약', '콘텐츠 구성과 데이터 경로', '난이도와 장르별 검증'],
  feel: ['조작감과 피드백', '입력·사건과 전달할 단서', '판정·반응·다음 입력 시간표', '전후 비교와 중단·복귀 검사'],
  balance: ['밸런스 시뮬레이션', '비교 질문과 목표 지표', '규칙·전략·시드와 실행 한도', '결과 분포와 반례, 채택 근거'],
  playtest: ['AI 플레이 테스트', '빌드·플레이어·사전 정보와 실행 한도', '화면별 관찰·예상·입력과 실제 결과', '정체와 복구·비교 한계·사람에게 확인할 사항'],
  qa: ['게임 QA', '환경과 검증 범위', '기대와 관측, 재현 입력', '미실행과 남은 위험'],
  production: ['제작 현황', '목표와 진행 단계', '산출물과 검증 결과', '변경 영향과 다음 작업'],
};

const alternatives = {
  brief: ['docs/brief.md', 'docs/game-brief.md', 'docs/game-design.md'],
  world: ['docs/world.md', 'docs/worldbuilding.md', 'docs/style-guide.md'],
  reference: ['docs/visual-reference.md', 'docs/game-reference.md'],
  system: ['docs/system.md', 'docs/game-spec.md', 'docs/system-design.md'],
  levels: ['docs/levels.md', 'docs/content-design.md', 'docs/level-design.md'],
  feel: ['docs/feel.md', 'docs/game-feel.md'],
  balance: ['docs/balance.md', 'docs/game-balance.md', 'docs/balance-simulation.md', 'docs/game-balance-simulation.md'],
  playtest: ['docs/playtest.md', 'docs/game-playtest-agent.md'],
  qa: ['docs/qa.md', 'docs/game-qa.md'],
  production: ['docs/production.md', 'docs/game-production.md'],
};

export function resolveFile(root, file) {
  if (typeof file !== 'string' || !file || path.isAbsolute(file) ||
      file.includes('\\') || /[\x00-\x1f]/.test(file) ||
      file.split('/').some(part => !part || ['.', '..', '.git'].includes(part))) {
    throw new Error('프로젝트 안의 상대 경로가 필요합니다: ' + file);
  }
  let current = root;
  for (const segment of file.split('/')) {
    current = path.join(current, segment);
    if (fs.lstatSync(current, { throwIfNoEntry: false })?.isSymbolicLink()) {
      throw new Error('심볼릭 링크 경로는 사용할 수 없습니다: ' + file);
    }
  }
  return current;
}

function regularFile(root, file) {
  const target = resolveFile(root, file);
  if (!fs.statSync(target).isFile()) throw new Error('파일이 아닙니다: ' + file);
  return target;
}

export function read(root, file) {
  return fs.readFileSync(regularFile(root, file), 'utf8').replace(/\r\n/g, '\n');
}

// 영상 전체를 메모리에 올리거나 텍스트로 변환하지 않고 원본 바이트를 비교한다.
export function mediaDigest(root, file) {
  const hash = createHash('sha256');
  const buffer = Buffer.allocUnsafe(256 * 1024);
  const fd = fs.openSync(regularFile(root, file), 'r');
  try {
    let size;
    while ((size = fs.readSync(fd, buffer)) > 0) hash.update(buffer.subarray(0, size));
    return hash.digest('hex');
  } finally {
    fs.closeSync(fd);
  }
}

const ignored = new Set(['.git', 'node_modules', 'Library', 'Temp', 'Logs', 'bin', 'obj',
  '.next', 'build', 'dist', 'coverage', '_templates', '.work', 'worktrees', '.worktrees', 'vendor']);

function findStore(root) {
  const found = [];
  function scan(folder) {
    for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
      const file = path.join(folder, entry.name);
      if (entry.isDirectory() && !ignored.has(entry.name)) scan(file);
      if (entry.isFile() && entry.name === '_jit_manifest.json') {
        const manifest = JSON.parse(fs.readFileSync(file, 'utf8'));
        if (manifest.schema === 'atomic-decomposition/v1') {
          found.push(path.relative(root, folder).split(path.sep).join('/'));
        }
      }
    }
  }
  scan(root);
  if (found.length > 1) throw new Error('Atom 저장소가 여러 개입니다. --atomic 경로를 지정하세요: ' + found.join(', '));
  return found[0] ?? 'docs/atomic';
}

const schema = 'game-studio/v1';
export function load(root) {
  if (!fs.existsSync(resolveFile(root, indexFile))) return null;
  const state = JSON.parse(read(root, indexFile));
  if (state.schema !== schema || !state.documents || Array.isArray(state.documents) ||
      typeof state.documents !== 'object') throw new Error('지원하지 않는 동기화 기록: ' + indexFile);
  resolveFile(root, state.atomicRoot);
  for (const [role, doc] of Object.entries(state.documents)) {
    if (!Object.hasOwn(templates, role) || !doc.path?.endsWith('.md')) throw new Error('잘못된 문서 등록: ' + role);
    resolveFile(root, doc.path);
  }
  return state;
}

export function save(root, state, original) {
  const file = resolveFile(root, indexFile);
  const text = JSON.stringify(state, null, 2) + '\n';
  if (JSON.stringify(load(root)) !== JSON.stringify(original)) throw new Error('작업 중 기록이 바뀌었습니다. 다시 확인하세요.');
  if (JSON.stringify(state) === JSON.stringify(original)) return;
  fs.mkdirSync(path.dirname(file), { recursive: true });
  if (!original) return fs.writeFileSync(file, text, { flag: 'wx' });
  const tmp = file + '.' + randomUUID();
  fs.writeFileSync(tmp, text, { flag: 'wx' });
  fs.renameSync(tmp, file);
}

function choose(root, role, previous, requested) {
  const primary = 'docs/game/' + role + '.md';
  const exists = file => fs.existsSync(resolveFile(root, file));
  const matches = requested || (previous && exists(previous)) ? [] :
    [primary, ...alternatives[role]].filter(exists);
  if (matches.length > 1) throw new Error('기존 문서 중 --doc ' + role + '=경로로 지정하세요: ' + matches.join(', '));
  const file = requested ?? matches[0] ?? previous ?? primary;
  if (!file.endsWith('.md')) throw new Error('문서 경로를 확인하세요: ' + file);
  resolveFile(root, file);
  return file;
}

function starter(role) {
  const [title, ...sections] = templates[role];
  return ['# ' + title, ...sections.map(s => '## ' + s + '\n\n[작성 필요]'),
    '## 변경 근거', '[작성 필요]', '**현재 Atom** [작성 필요]'].join('\n\n') + '\n';
}

export function prepare(root, skills, options, write) {
  const original = load(root);
  const state = structuredClone(original) ?? {
    schema, atomicRoot: options.atomic ?? findStore(root), documents: {},
  };
  if (options.atomic && options.atomic !== state.atomicRoot) {
    throw new Error('이미 연결한 Atom 저장소를 먼저 확인하세요: ' + state.atomicRoot);
  }
  const manifest = resolveFile(root, state.atomicRoot + '/_jit_manifest.json');
  const roles = new Set();
  for (const skill of skills) {
    if (!Object.hasOwn(stages, skill)) throw new Error('알 수 없는 스킬: ' + skill);
    for (const role of stages[skill]) roles.add(role);
  }
  if (!roles.size) throw new Error('사용할 game-* 스킬을 지정하세요.');
  const overrides = new Map();
  for (const pair of options.doc ?? []) {
    const [role, ...value] = pair.split('=');
    if (!Object.hasOwn(templates, role) || !value.join('=') || overrides.has(role)) {
      throw new Error('--doc 역할=경로를 확인하세요: ' + pair);
    }
    overrides.set(role, value.join('='));
    roles.add(role);
  }
  const existing = new Set(), missing = new Set();
  for (const role of roles) {
    const old = state.documents[role];
    const file = choose(root, role, old?.path, overrides.get(role));
    if (file.startsWith(state.atomicRoot + '/')) throw new Error('게임 문서와 Atom 원본을 분리하세요: ' + file);
    const present = fs.existsSync(resolveFile(root, file));
    if (present) read(root, file);
    (present ? existing : missing).add(file);
    if (old?.path !== file || !present) state.documents[role] = { path: file };
  }
  if (write) {
    for (const file of missing) {
      const target = resolveFile(root, file);
      fs.mkdirSync(path.dirname(target), { recursive: true });
      const combined = [...roles].filter(r => state.documents[r].path === file);
      fs.writeFileSync(target, combined.map(starter).join('\n'), { flag: 'wx' });
    }
    if (options.session) state.pending = digest(options.session);
    save(root, state, original);
  }
  return {
    atomicRoot: state.atomicRoot, needsInit: !fs.existsSync(manifest),
    documents: Object.fromEntries(Object.entries(state.documents).map(([r, d]) => [r, d.path])),
    required: [...roles], existing: [...existing], [write ? 'created' : 'missing']: [...missing],
  };
}
