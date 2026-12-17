// Only pixels leave the game. Never pass DOM hints, game state or executable model output.
import { createRequire } from 'node:module';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

export const personas = ['novice', 'casual', 'expert', 'optimizer', 'explorer', 'recovery', 'idle'];
const keys = /^(?:[A-Za-z0-9]|Arrow(?:Up|Down|Left|Right)|Space|Enter|Escape|Tab|Backspace|Shift)$/;
const fields = {
  observe: [], tap: ['at'], drag: ['from', 'to'], cancel: ['from', 'to'],
  key: ['key'], hold: ['key', 'ms'], wait: ['ms'], restart: [], finish: ['reason'],
};

export function validate(move, { width, height, mobile }) {
  if (!move || typeof move !== 'object' || typeof move.type !== 'string' ||
      !Object.hasOwn(fields, move.type)) throw Error('허용되지 않은 행동입니다.');
  const required = fields[move.type];
  const all = ['type', 'observation', ...required];
  if (move.type !== 'finish') all.push('expected');
  if (all.length !== Object.keys(move).length || !all.every(k => Object.hasOwn(move, k)))
    throw Error('필드 확인 · ' + all.join(', '));
  for (const k of ['observation', 'expected'].filter(k => all.includes(k))) {
    if (typeof move[k] !== 'string' || !move[k].trim() || move[k].length > 400)
      throw Error(k + '은 1~400자입니다.');
  }
  for (const k of ['at', 'from', 'to'].filter(k => required.includes(k))) {
    const pt = move[k];
    if (!Array.isArray(pt) || pt.length !== 2 ||
        !pt.every((v, i) => Number.isInteger(v) && v >= 0 && v < [width, height][i]))
      throw Error(k + ' 좌표는 화면 안의 정수 [x,y]여야 합니다.');
  }
  if (required.includes('key') && (typeof move.key !== 'string' || !keys.test(move.key)))
    throw Error('지원하지 않는 키입니다.');
  if (required.includes('ms') && (!Number.isInteger(move.ms) || move.ms < 1 || move.ms > 3000))
    throw Error('ms 범위는 1~3000입니다.');
  if (move.type === 'cancel' && !mobile) throw Error('터치 취소는 --mobile에서만 지원합니다.');
  if (move.type === 'finish' && !['goal', 'stuck', 'stop', 'blocked'].includes(move.reason))
    throw Error('종료 사유를 확인하세요.');
}

export async function perform(page, move, mobile) {
  switch (move.type) {
    case 'tap':
      return mobile ? page.touchscreen.tap(...move.at) : page.mouse.click(...move.at);
    case 'drag':
    case 'cancel': {
      const [x, y] = move.from;
      const [a, b] = move.to;
      if (!mobile) {
        await page.mouse.move(x, y);
        await page.mouse.down();
        try { await page.mouse.move(a, b, { steps: 10 }); }
        finally { await page.mouse.up(); }
        return;
      }
      const cdp = await page.context().newCDPSession(page);
      const touch = (type, touchPoints = []) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints });
      try {
        await touch('touchStart', [{ x, y }]);
        for (let i = 1; i <= 10; i++)
          await touch('touchMove', [{ x: x + (a - x) * i / 10, y: y + (b - y) * i / 10 }]);
        await touch(move.type === 'cancel' ? 'touchCancel' : 'touchEnd');
      } finally { await cdp.detach(); }
      return;
    }
    case 'key': return page.keyboard.press(move.key);
    case 'hold': return page.keyboard.press(move.key, { delay: move.ms });
    case 'wait': return delay(move.ms);
    case 'observe': return;
    default: throw Error('브라우저 입력이 아닙니다.');
  }
}

export async function launch(tools, chrome) {
  const require = createRequire(tools ? path.resolve(tools, 'package.json') : import.meta.url);
  let chromium;
  try { ({ chromium } = require('playwright-core')); }
  catch { throw Error('playwright-core를 찾지 못했습니다. --tools에 설치된 도구 프로젝트 경로를 지정하세요.'); }
  return chromium.launch({
    headless: true, chromiumSandbox: true, executablePath: chrome, channel: chrome ? undefined : 'chrome',
    args: ['--disable-background-networking', '--disable-component-update', '--disable-sync'],
  });
}

export async function openGame(browser, html, { width, height, mobile }, issues) {
  const context = await browser.newContext({
    viewport: { width, height }, deviceScaleFactor: 1, hasTouch: mobile, isMobile: mobile,
    locale: 'ko-KR', serviceWorkers: 'block', acceptDownloads: false, permissions: [],
  });
  const url = 'https://playtest.invalid/index.html';
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  context.on('page', popup => popup.close().catch(() => {}));
  page.on('dialog', dialog => dialog.dismiss().catch(() => {}));
  page.on('pageerror', () => { issues.errors++; });
  const csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; " +
    "img-src data: blob:; media-src data: blob:; font-src data:; form-action 'none'; base-uri 'none'";
  await context.route('**/*', async route => {
    const r = route.request();
    if (r.url() === url && r.isNavigationRequest() && r.frame() === page.mainFrame())
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html,
        headers: { 'Content-Security-Policy': csp } });
    issues.blocked++;
    return route.abort();
  });
  await page.goto(url, { waitUntil: 'load' });
  return page;
}
