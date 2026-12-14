// Atomic Decomposition이 작성한 저장소는 읽기만 한다. 결정의 작성과 버전 관리는 해당 스킬이 맡는다.
import fs from 'node:fs';
import { digest, read, resolveFile } from './document-store.mjs';

const atomId = /^[a-z][a-z0-9_]*_v[1-9]\d*$/;
const baseId = name => name.replace(/_v\d+$/, '');
const decisionHash = text => digest(text.replace(/^(status|updated):.*$/gm, ''));
const folders = { rule: 'rules', feedback: 'rules', decision: 'decisions', concept: 'concepts', rnd: 'rnd' };

function fields(text) {
  const head = text.match(/^---\n([\s\S]*?)\n---(?:\n|$)/)?.[1] ?? '';
  // 템플릿의 단일 행 식별자만 사용한다. 임의의 YAML을 실행하거나 설정으로 해석하지 않는다.
  return Object.fromEntries([...head.matchAll(/^(name|type|status|layer):[ \t]*["']?([\w-]+)["']?[ \t]*(?:#.*)?$/gm)]
    .map(([, key, value]) => [key, value]));
}

function relation(text, key) {
  const pattern = new RegExp('^(?:-\\s*)?' + key + ':[^\\n]*(?:\\n[ \\t]+-[^\\n]*)*', 'gm');
  return (text.match(pattern) ?? []).join('\n');
}

export function openAtomic(root, folder) {
  const load = file => read(root, folder + '/' + file);
  const manifest = JSON.parse(load('_jit_manifest.json'));
  if (manifest.schema !== 'atomic-decomposition/v1' || !Array.isArray(manifest.atoms)) {
    throw new Error('올바른 Atomic Decomposition 색인이 필요합니다: ' + folder);
  }
  const current = new Map();
  for (const entry of manifest.atoms) {
    if (!atomId.test(entry.name) || typeof entry.path !== 'string' ||
        current.has(baseId(entry.name))) {
      throw new Error('잘못되었거나 중복된 Atom 색인: ' + entry.name);
    }
    current.set(baseId(entry.name), entry);
  }
  const maps = new Set();
  for (const file of fs.readdirSync(resolveFile(root, folder + '/maps'))) {
    if (file.endsWith('.md')) {
      const text = load('maps/' + file);
      for (const id of text.match(/\b[a-z][a-z0-9_]*_v[1-9]\d*\b/g) ?? []) maps.add(id);
    }
  }

  function archived(name) {
    const paths = [...new Set(Object.values(folders))].map(dir => 'atoms/' + dir + '/' + name + '.md')
      .filter(file => fs.existsSync(resolveFile(root, folder + '/' + file)));
    const text = paths.length === 1 ? load(paths[0]) : '';
    const meta = fields(text);
    if (meta.name !== name || meta.status !== 'archived') {
      throw new Error('이전 Atom의 보관 상태를 확인하세요: ' + name);
    }
    return text;
  }

  const cache = new Map();
  function inspect(name) {
    if (cache.has(name)) return cache.get(name);
    const entry = current.get(baseId(name));
    if (!entry || entry.name !== name) {
      throw new Error(name + '이 현재 색인에 없습니다.' + (entry ? ' 현재 버전: ' + entry.name : ''));
    }
    if (!new RegExp('^atoms/(rules|decisions|concepts|rnd)/' + name + '\\.md$').test(entry.path)) {
      throw new Error('잘못된 Atom 경로: ' + name);
    }
    const text = load(entry.path);
    const meta = fields(text);
    if (meta.name !== name || folders[meta.type] !== entry.path.split('/')[1] ||
        !['draft', 'pending', 'approved', 'active'].includes(meta.status) || text.includes('{{')) {
      throw new Error('Atom 이름·유형·상태·자리표시자를 확인하세요: ' + name);
    }
    const layer = relation(text, 'part_of').match(/\bL[0-4]_\w+\b/)?.[0];
    if (!layer || layer[1] !== meta.layer) throw new Error('part_of와 계층 불일치: ' + name);
    const master = load('layers/' + layer + '.md');
    if (fields(master).name !== layer) throw new Error('Layer 이름 불일치: ' + layer);
    if (!maps.has(name)) throw new Error('분해 기록(maps) 누락: ' + name);

    const version = Number(name.match(/_v(\d+)$/)[1]);
    if (version > 1) {
      const prior = baseId(name) + '_v' + (version - 1);
      archived(prior);
      if (!new RegExp('\\b' + prior + '\\b').test(relation(text, 'conflicts_with'))) {
        throw new Error('이전 Atom을 conflicts_with에 명시하세요: ' + prior);
      }
    }
    const deps = (relation(text, 'requires') + '\n' + relation(text, 'derives_from'))
      .match(/\b[a-z][a-z0-9_]*_v[1-9]\d*\b/g) ?? [];
    const result = {
      decision: decisionHash(text),
      revision: digest(JSON.stringify([entry, text, master])),
      deps,
    };
    cache.set(name, result);
    return result;
  }

  return function snapshot(names, before = {}) {
    const all = {};
    for (const name of new Set(names)) visit(name);
    function visit(name) {
      if (Object.hasOwn(all, name)) return;
      const { decision, revision, deps } = inspect(name);
      all[name] = { decision, revision };
      for (const dep of deps) visit(dep);
    }
    for (const [id, prior] of Object.entries(before)) {
      if (!atomId.test(id)) throw new Error('잘못된 검토 기록: ' + id);
      if (all[id] && prior.decision !== all[id].decision) {
        throw new Error('같은 버전의 Atom 본문이 바뀌었습니다. 이력과 버전 분리를 확인하세요: ' + id);
      }
      const latest = current.get(baseId(id));
      if (latest && latest.name !== id && decisionHash(archived(id)) !== prior.decision) {
        throw new Error('버전 변경 중 구버전 본문이 바뀌었습니다: ' + id);
      }
    }
    return all;
  };
}
