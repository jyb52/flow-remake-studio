// hualun-flow 的 Ego 浏览器层（作者：AI训练师花伦）。
// hualun-flow 把下面的参数占位换成一次调用的参数，经 stdin 交给 `ego-browser nodejs` 运行。
// 每次调用是一个新进程：TaskSpace 和 Page 标签（p1、p2…）留着，JS 变量不留。
// 最后一行输出 `HFRESULT {"ok":…}`；签名地址只在结果里，不进命令行参数。
const A = __ARGS__;

// 页面里记网络响应的钩子：Flow 的 batchexecute（项目资产、视频地址）和 flow-content 媒体请求。
// Ego 不在后台一直记网络；钩子装进页面 window，只要不整页刷新就一直记。
// 新进程不继承 addScriptToEvaluateOnNewDocument，所以缺钩子时注册后刷新一次，从页面加载起就记。
const HOOK = `(()=>{ if (window.__hfNet) return; const log = window.__hfNet = [];
const keep = (u) => /batchexecute|flow-content/.test(u);
const push = (e) => { log.push(e); if (log.length > 80) log.shift(); };
const of = window.fetch; window.fetch = async function(input, init) { const r = await of.apply(this, arguments);
 try { const u = typeof input === 'string' ? input : (input && input.url) || String(input);
  if (keep(u)) { const e = {url: u, method: (init && init.method) || (input && input.method) || 'GET', status: r.status, type: r.headers.get('content-type') || '', t: Date.now()}; push(e);
   if (/batchexecute/.test(u)) r.clone().text().then(b => { e.body = b.slice(0, 4000000); }).catch(() => {}); } } catch (_) {} return r; };
const oo = XMLHttpRequest.prototype.open, os = XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.open = function(m, u) { this.__hf = {method: m, url: String(u)}; return oo.apply(this, arguments); };
XMLHttpRequest.prototype.send = function() { const x = this; if (x.__hf && keep(x.__hf.url)) x.addEventListener('loadend', () => { try {
 push({...x.__hf, status: x.status, type: x.getResponseHeader('content-type') || '', t: Date.now(),
  body: /batchexecute/.test(x.__hf.url) && (x.responseType === '' || x.responseType === 'text') ? String(x.responseText).slice(0, 4000000) : undefined}); } catch (_) {} });
 return os.apply(this, arguments); }; })();`;

class Stop extends Error {}

async function openSpace() {
  try { return await taskSpace(A.space); }
  catch (e) {
    // 交给用户处理（登录/验证）后，用户说好了再运行 CLI：接回同一个空间，不新开。
    if (!/IN_USE|user/i.test(String(e?.code || e?.message))) throw e;
    const found = (await listTaskSpaces()).filter((s) => s.name === A.space);
    if (found.length !== 1) throw new Stop('Ego 里有 ' + found.length + ' 个叫 ' + A.space + ' 的空间，无法唯一接回');
    return await takeOverTaskSpace(found[0].id);
  }
}

async function hooked(page) { return await page.evaluate(() => !!window.__hfNet); }
async function installHook(page, url) {
  await page.cdp('Page.addScriptToEvaluateOnNewDocument', { source: HOOK });
  if (url) await page.goto(url, { timeout: 45000 }); else await page.reload({ timeout: 45000 });
  await page.waitForLoadState('load', { timeout: 30000 }).catch(() => {});
  // Flow 是单页应用，load 之后还要等提示框或首页项目列表渲染出来
  await page.waitForFunction(() => !!document.querySelector('flow-prompt-box, a[href*="/project/"], input[type=email]'), undefined, { timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(1500);
}

// 按「角色 + 名称」精确找唯一一个元素，打上临时标记再用 Ego 真实点击；名称 = aria-label，没有就用各段文字以空格相连（图标字 + 文字，如「videocam 视频」）。
const FIND = ({ role, name, token, all }) => {
  const T = (n) => { const w = document.createTreeWalker(n, NodeFilter.SHOW_TEXT); const out = []; while (w.nextNode()) out.push(w.currentNode.nodeValue); return out.join(' ').replace(/\s+/g, ' ').trim(); };
  const implicit = { button: 'button,[role=button]', textbox: '[role=textbox],textarea,input:not([type]),input[type=text],[contenteditable=true]',
    radio: '[role=radio],input[type=radio]', menuitem: '[role=menuitem],[role=menuitemradio]', option: '[role=option]', link: 'a[href],[role=link]', tab: '[role=tab]' };
  const sel = implicit[role] || `[role=${role}]`;
  const visible = (n) => { const r = n.getBoundingClientRect(); const s = getComputedStyle(n); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  // 素材选择器的选项前面有时带图标字（「image 文件名」），所以也认选项里的文件名标题 .asset-title
  const title = (n) => { const t = n.querySelector('.asset-title'); return t ? T(t) : null; };
  const hits = [...document.querySelectorAll(sel)].filter((n) => (n.getAttribute('aria-label') || T(n)).replace(/\s+/g, ' ').trim() === name || T(n) === name || title(n) === name).filter(visible);
  if (all) return hits.length;
  document.querySelectorAll('[data-hf-target]').forEach((n) => n.removeAttribute('data-hf-target'));
  if (hits.length !== 1) return hits.length;
  hits[0].setAttribute('data-hf-target', token);
  return 1;
};
async function target(page, find) {
  const token = String(Date.now()) + Math.random().toString(16).slice(2);
  let n = await page.evaluate(FIND, { ...find, token });
  // 页面还在渲染时找不到就再等一会儿（最多 6 秒）；找到多个不等，直接停
  for (const end = Date.now() + 6000; n === 0 && Date.now() < end;) {
    await page.waitForTimeout(400);
    n = await page.evaluate(FIND, { ...find, token });
  }
  if (n !== 1) throw new Stop('NOT_UNIQUE 找到 ' + n + ' 个 ' + find.role + '「' + find.name + '」');
  return `[data-hf-target="${token}"]`;
}

const QUERY = ({ selector, extract }) => {
  const T = (n) => { if (!n) return null; const w = document.createTreeWalker(n, NodeFilter.SHOW_TEXT); const out = []; while (w.nextNode()) out.push(w.currentNode.nodeValue); return out.join(' ').replace(/\s+/g, ' ').trim(); };
  const pick = (node, spec) => {
    if (spec === '.') return T(node);
    const at = spec.lastIndexOf('@');
    const sub = at < 0 ? spec : spec.slice(0, at);
    const attr = at < 0 ? null : spec.slice(at + 1);
    const n = sub ? node.querySelector(sub) : node;
    if (!n) return null;
    if (!attr) return T(n);
    if ((attr === 'src' || attr === 'href') && n[attr]) return n[attr];
    return n.getAttribute(attr);
  };
  return [...document.querySelectorAll(selector)].map((node) => {
    if (!extract) return T(node);
    if (typeof extract === 'string') return pick(node, extract);
    return Object.fromEntries(Object.entries(extract).map(([k, v]) => [k, pick(node, v)]));
  });
};

async function header(page) {
  const info = await page.evaluate(() => {
    const a = document.querySelector('[aria-label^="Google 账号"]');
    return { title: document.title, url: location.href, account: a ? a.getAttribute('aria-label').replace(/\s+/g, ' ').trim() : null,
      text: document.body ? document.body.innerText : '' };
  });
  return info;
}

async function run() {
  const task = await openSpace();
  if (A.cmd === 'tabs') {
    const tabs = await task.tabs();
    return JSON.stringify({ space: task.spaceId, name: task.name, tabs: tabs.map((t) => ({ tab: t.label || null, title: t.title, url: t.url, active: t.active, openedBy: t.openedBy })) }, null, 2);
  }
  if (A.cmd === 'open') {
    // 在本空间开一个 Flow 页（已有空白页或 Flow 首页就复用），返回标签。
    const pages = await task.tabs();
    const reusable = pages.find((t) => t.label && /^(chrome:\/\/newtab|about:blank|https:\/\/flow\.google\.com\/?$)/.test(t.url));
    const page = reusable ? task.page(reusable.label) : await task.newPage();
    await installHook(page, A.url);
    if (A.newProject) {
      // 在 Flow 首页点「新建项目」（不扣点数），新版 Flow 默认在「快速流程」标签页，需先切到「项目」标签页
      if (!/^https:\/\/flow\.google\.com\/?$/.test(await page.url())) throw new Stop('不在 Flow 首页，没新建项目');
      const hasNewBtn = await page.evaluate(FIND, { role: 'button', name: 'add 新建项目', all: true });
      if (hasNewBtn !== 1) {
        const hasProjectsTab = await page.evaluate(FIND, { role: 'tab', name: 'grid_view 项目', all: true });
        if (hasProjectsTab === 1) {
          await page.click(await target(page, { role: 'tab', name: 'grid_view 项目' }), { label: '切换到项目列表' });
          await page.waitForTimeout(800);
        }
      }
      await page.click(await target(page, { role: 'button', name: 'add 新建项目' }), { label: '新建 Flow 项目' });
      await page.waitForURL(/\/project\/[0-9a-f-]{36}/, { timeout: 30000 });
      await installHook(page);
    }
    return JSON.stringify({ tab: page.label, url: await page.url() });
  }
  if (A.cmd === 'handoff') { await task.handOff(); return 'handed-off'; }
  const page = task.page(A.tab);
  switch (A.cmd) {
    case 'snapshot': {
      const h = await header(page);
      const snap = await page.snapshot({ scope: 'full_page' });
      return `# ${h.title} — ${h.url}\n# account: ${h.account || ''}\n${snap}\n# text:\n${h.text}`;
    }
    case 'hook': {
      if (await hooked(page)) return 'hooked';
      await installHook(page);
      return 'installed';
    }
    case 'query':
      return JSON.stringify(await page.evaluate(QUERY, { selector: A.selector, extract: A.extract || null }), null, 1);
    case 'count':
      return String(await page.evaluate(FIND, { ...A.find, all: true }));
    case 'click': {
      let sel = A.selector ? A.selector : await target(page, A.find);
      if (A.selector) {
        // nth：同名卡片按页面先后数第几个（从 0 起）；不给 nth 就必须正好命中一个
        const token = String(Date.now()) + Math.random().toString(16).slice(2);
        const n = await page.evaluate(({ s, nth, token }) => { const all = [...document.querySelectorAll(s)];
          if (nth != null) { if (!all[nth]) return -all.length; all[nth].setAttribute('data-hf-target', token); return 1; } return all.length; }, { s: A.selector, nth: A.nth ?? null, token });
        if (n !== 1) throw new Stop('NOT_UNIQUE 选择器命中 ' + Math.abs(n) + ' 个');
        if (A.nth != null) sel = `[data-hf-target="${token}"]`;
      }
      // 底部浮着的提示框会盖住卡片：先把目标滚到屏幕中间（只滚视频列表这类长页，不影响浮层里的按钮）
      await page.evaluate((s) => { const el = document.querySelector(s); if (!el) return; const r = el.getBoundingClientRect();
        if (r.bottom > innerHeight * 0.72 || r.top < 0) el.scrollIntoView({ block: 'center' }); }, sel);
      let receipt;
      try { receipt = await page.click(sel, { label: A.label || 'Flow 操作' }); }
      catch (e) { throw new Stop('点「' + (A.find ? A.find.name : A.selector) + '」失败：' + String(e?.message || e).slice(0, 160)); }
      if (receipt?.dialog) throw new Stop('页面弹出对话框；暂停');
      await page.waitForTimeout(A.settle ?? 600);
      return 'clicked';
    }
    case 'slider': {
      // 时长滑杆（Omni 1.2 起时长不是按钮了）：聚焦后按 Home 回最左，再一格一格往右，直到页面显示「时长 N 秒」。
      const sel = 'input[type=range][aria-label="时长"]';
      const read = () => page.evaluate(() => { const m = (document.body.innerText || '').match(/时长\s*(\d+)\s*秒/); return m ? Number(m[1]) : null; });
      if ((await page.evaluate((s) => document.querySelectorAll(s).length, sel)) !== 1) throw new Stop('NOT_UNIQUE 时长滑杆不是唯一一个');
      await page.focus(sel);
      await page.keyboard.press('Home');
      await page.waitForTimeout(250);
      let now = await read();
      for (let i = 0; i < 40 && now !== null && now < A.seconds; i++) {
        await page.keyboard.press('ArrowRight');
        await page.waitForTimeout(200);
        now = await read();
      }
      return String(now);
    }
    case 'key':
      await page.keyboard.press(A.key);
      await page.waitForTimeout(300);
      return 'pressed';
    case 'type': {
      const sel = await target(page, A.find);
      await page.click(sel, { label: '输入提示词' });
      await page.keyboard.insertText(A.text);
      await page.waitForTimeout(400);
      return 'typed';
    }
    case 'navigate':
      await installHook(page, A.url);
      return 'navigated';
    case 'network': {
      // body/match：在请求地址里找这段字；index：从最新往旧数第几条。没有返回 NO_MATCH。
      if (!(await hooked(page))) await installHook(page);
      const want = A.body || A.match;
      const end = Date.now() + (A.wait ?? 15000);
      for (;;) {
        const rows = await page.evaluate(({ want, index, listing }) => {
          const hits = (window.__hfNet || []).filter((e) => e.url.includes(want) && (listing || typeof e.body === 'string')).reverse();
          const media = listing ? performance.getEntriesByType('resource').filter((e) => e.name.includes(want))
            .map((e) => ({ url: e.name, status: e.responseStatus || 200, method: 'GET', type: e.initiatorType })) : [];
          if (listing) return [...hits, ...media].map((e) => `${e.status} ${e.method} ${e.type || '-'} ${e.url}`);
          return hits[index] ? [hits[index].body] : [];
        }, { want, index: A.index || 0, listing: !!A.match });
        if (rows.length) return rows.join('\n');
        if (A.match || (A.index || 0) > 0 || Date.now() > end) throw new Stop('NO_MATCH');
        await page.waitForTimeout(500);
      }
    }
    case 'fetch': {
      // 下载：在 Flow 页面里用页面自己的登录态取，直接存盘，不经过命令行。
      const fs = await import('node:fs/promises');
      try { await fs.access(A.path); throw new Stop('目标临时文件已存在'); } catch (e) { if (e instanceof Stop) throw e; }
      let r;
      try { r = await page.fetch(A.url, { saveAs: A.path, timeout: 120000 }); }
      catch (e) { return JSON.stringify({ ok: false, reason: 'browser_fetch_failed', error: String(e?.message || e).replace(/https?:\/\/\S+/g, '[URL]').slice(0, 300) }); }
      const type = (r.headers && (r.headers['content-type'] || r.headers['Content-Type'])) || '';
      const good = r.status >= 200 && r.status < 300 && (A.kind === 'image' ? /^image\//i : /^video\//i).test(type);
      if (!good) { await fs.rm(A.path, { force: true }); return JSON.stringify({ ok: false, status: r.status, reason: r.status >= 200 && r.status < 300 ? 'wrong_media_type' : 'media_http_error', type }); }
      await fs.chmod(A.path, 0o600);
      const st = await fs.stat(A.path);
      return JSON.stringify({ ok: true, status: r.status, type, bytes: st.size });
    }
    case 'menu-download': {
      // 1080p：在视频详情点「下载媒体内容」→ 菜单里的「1080p 已高清重塑」。Flow 先高清重塑（约 40 秒）再发下载；
      // 先挂好 Ego 的下载监听再点，Ego 接住下载直接存到指定位置，不弹系统保存框（2026-11-10 实测）。
      const fs = await import('node:fs/promises');
      try { await fs.access(A.path); throw new Stop('目标临时文件已存在'); } catch (e) { if (e instanceof Stop) throw e; }
      const open = () => page.evaluate(() => document.querySelectorAll('[role=menuitem]').length);
      if (!(await open())) await page.click('button[aria-label="下载媒体内容"]', { label: '打开下载菜单' });
      await page.waitForSelector('[role=menuitem]', { timeout: 8000 });
      const n = await page.evaluate((want) => { const m = [...document.querySelectorAll('[role=menuitem]')].filter((b) => (b.textContent || '').includes(want));
        if (m.length === 1 && !m[0].disabled && m[0].getAttribute('aria-disabled') !== 'true') m[0].setAttribute('data-hf-target', 'hf-dl'); return m.length; }, A.item);
      if (n !== 1) throw new Stop('下载菜单里没有唯一的「' + A.item + '」');
      const dl = page.waitForEvent('download', { timeout: A.timeout || 300000 });
      await page.click('[data-hf-target="hf-dl"]', { label: '下载 ' + A.item });
      const d = await dl;
      await d.saveAs(A.path);
      await fs.chmod(A.path, 0o600);
      const st = await fs.stat(A.path);
      return JSON.stringify({ ok: true, status: 200, name: d.suggestedFilename(), bytes: st.size });
    }
    case 'upload': {
      // 上传：素材选择器已打开时，直接给页面的文件框塞文件；没有文件框才点「上传」并接住选文件框。不弹系统选文件窗口。
      const n = await page.evaluate(() => document.querySelectorAll('input[type=file]').length);
      if (n === 1) await page.setInputFiles('input[type=file]', [A.path]);
      else {
        const chooser = page.waitForFileChooser({ timeout: 15000 });
        await page.click(await target(page, A.find), { label: '上传媒体' });
        await (await chooser).setFiles(A.path);
      }
      await page.waitForTimeout(800);
      return JSON.stringify({ ok: true, via: n === 1 ? 'input' : 'chooser' });
    }
    default:
      throw new Stop('未知命令 ' + A.cmd);
  }
}

try {
  const out = await run();
  console.log('HFRESULT ' + JSON.stringify({ ok: true, out }));
} catch (e) {
  const msg = String(e?.code ? e.code + ' ' : '') + String(e?.message || e);
  console.log('HFRESULT ' + JSON.stringify({ ok: false, error: msg.replace(/https?:\/\/\S+/g, '[URL]').slice(0, 500) }));
}
