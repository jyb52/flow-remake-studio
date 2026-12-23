#!/usr/bin/env python3
"""
Native Windows / macOS / Linux Chrome & Edge CDP Browser Bridge for `hualun-hajimi-flow`.

Implements the exact 16-command stdin/stdout `HFRESULT` protocol from
`JasonHualun/hualun-hajimi-flow/docs/browser-adapter.md` over an already-running
Chrome/Edge browser launched with `--remote-debugging-port=9222` (see `launch_chrome_for_flow.bat`).

- Never exports cookies or tokens.
- Never bypasses login or CAPTCHA (brings browser to front on `handoff`).
- Works natively on Windows 10/11 without WSL2 or Ego browser!
"""

from __future__ import annotations

import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

CDP_URL = os.environ.get("HUALUN_CDP_URL", "http://127.0.0.1:9222").strip()

HOOK_JS = r"""(()=>{ if (window.__hfNet) return; const log = window.__hfNet = [];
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
 return os.apply(this, arguments); }; })();"""

FIND_JS = r"""({ role, name, token, all }) => {
  const T = (n) => { const w = document.createTreeWalker(n, NodeFilter.SHOW_TEXT); const out = []; while (w.nextNode()) out.push(w.currentNode.nodeValue); return out.join(' ').replace(/\s+/g, ' ').trim(); };
  const implicit = {
    button: 'button,[role=button]',
    textbox: '[role=textbox],textarea,input:not([type]),input[type=text],[contenteditable=true]',
    radio: '[role=radio],input[type=radio]',
    menuitem: '[role=menuitem],[role=menuitemradio]',
    option: '[role=option]',
    link: 'a[href],[role=link]',
    tab: '[role=tab]'
  };
  const sel = implicit[role] || `[role=${role}]`;
  const visible = (n) => { const r = n.getBoundingClientRect(); const s = getComputedStyle(n); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const title = (n) => { const t = n.querySelector('.asset-title'); return t ? T(t) : null; };
  const hits = [...document.querySelectorAll(sel)].filter((n) => (n.getAttribute('aria-label') || T(n)).replace(/\s+/g, ' ').trim() === name || T(n) === name || title(n) === name).filter(visible);
  if (all) return hits.length;
  document.querySelectorAll('[data-hf-target]').forEach((n) => n.removeAttribute('data-hf-target'));
  if (hits.length !== 1) return hits.length;
  hits[0].setAttribute('data-hf-target', token);
  return 1;
}"""

QUERY_JS = r"""({ selector, extract }) => {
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
}"""


class Stop(Exception):
    pass


def _tab_index(tab_label: str) -> int:
    m = re.fullmatch(r"p(\d+)", str(tab_label or ""))
    if not m:
        raise Stop(f"无效标签名: {tab_label}")
    return int(m.group(1)) - 1


def _install_hook(page, url: Optional[str] = None) -> None:
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": HOOK_JS})
    finally:
        try:
            cdp.detach()
        except Exception:
            pass
    if url:
        page.goto(url, timeout=45000)
    else:
        page.reload(timeout=45000)
    try:
        page.wait_for_load_state("load", timeout=30000)
    except Exception:
        pass
    try:
        page.wait_for_function(
            "() => !!document.querySelector('flow-prompt-box, a[href*=\"/project/\"], input[type=email]')",
            timeout=30000,
        )
    except Exception:
        pass
    page.wait_for_timeout(1500)


def _target(page, find: dict) -> str:
    token = f"{int(time.time() * 1000)}{random.randint(1000, 9999)}"
    n = page.evaluate(FIND_JS, {**find, "token": token, "all": False})
    deadline = time.time() + 6.0
    while n == 0 and time.time() < deadline:
        page.wait_for_timeout(400)
        n = page.evaluate(FIND_JS, {**find, "token": token, "all": False})
    if n != 1:
        raise Stop(f"NOT_UNIQUE 找到 {n} 个 {find.get('role')}「{find.get('name')}」")
    return f'[data-hf-target="{token}"]'


def _header(page) -> dict:
    return page.evaluate(
        """() => {
            const a = document.querySelector('[aria-label^="Google 账号"], [aria-label^="Google Account"]');
            return {
                title: document.title,
                url: location.href,
                account: a ? a.getAttribute('aria-label').replace(/\\s+/g, ' ').trim() : null,
                text: document.body ? document.body.innerText : ''
            };
        }"""
    )


def _run_cmd(args: dict[str, Any]) -> str:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise Stop(
            "缺少 playwright 依赖。请运行 `pip install playwright`（只需安装 Python 包即可连接本机 Chrome/Edge，无需下载浏览器内核）。"
        ) from e

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=8000)
        except Exception as e:
            raise Stop(
                f"无法连接本机 Chrome/Edge 调试端口 ({CDP_URL})。请先双击运行 `launch_chrome_for_flow.bat` 并在打开的窗口登录 flow.google.com。详情: {str(e)[:120]}"
            ) from e

        contexts = browser.contexts
        if not contexts:
            raise Stop("本机浏览器未找到活动上下文，请先在 Chrome/Edge 打开任意标签页。")
        ctx = contexts[0]
        pages = ctx.pages

        cmd = args.get("cmd")

        if cmd == "tabs":
            tab_rows = []
            for idx, pg in enumerate(pages):
                try:
                    t_title = pg.title()
                except Exception:
                    t_title = ""
                tab_rows.append({
                    "tab": f"p{idx + 1}",
                    "title": t_title,
                    "url": pg.url,
                    "active": idx == len(pages) - 1,
                })
            return json.dumps({"space": args.get("space", "hualun-flow"), "name": "chrome-cdp", "tabs": tab_rows}, ensure_ascii=False, indent=2)

        if cmd == "open":
            url = args["url"]
            blank_idx = next(
                (i for i, pg in enumerate(pages) if re.match(r"^(chrome://newtab|edge://newtab|about:blank|https://flow\.google\.com/?$)", pg.url or "")),
                None,
            )
            if blank_idx is not None:
                page = pages[blank_idx]
                tab_label = f"p{blank_idx + 1}"
            else:
                page = ctx.new_page()
                tab_label = f"p{len(ctx.pages)}"
            _install_hook(page, url)
            if args.get("newProject"):
                if not re.match(r"^https://flow\.google\.com/?$", page.url or ""):
                    raise Stop("不在 Flow 首页，没新建项目")
                has_new_btn = page.evaluate(FIND_JS, {"role": "button", "name": "add 新建项目", "token": "cnt", "all": True})
                if has_new_btn != 1:
                    has_proj_tab = page.evaluate(FIND_JS, {"role": "tab", "name": "grid_view 项目", "token": "cnt", "all": True})
                    if has_proj_tab == 1:
                        tab_sel = _target(page, {"role": "tab", "name": "grid_view 项目"})
                        page.click(tab_sel)
                        page.wait_for_timeout(800)
                sel = _target(page, {"role": "button", "name": "add 新建项目"})
                page.click(sel)
                page.wait_for_url(re.compile(r"/project/[0-9a-f-]{36}"), timeout=30000)
                _install_hook(page)
            return json.dumps({"tab": tab_label, "url": page.url}, ensure_ascii=False)

        if cmd == "handoff":
            if pages:
                try:
                    pages[-1].bring_to_front()
                except Exception:
                    pass
            return "handed-off"

        idx = _tab_index(args.get("tab"))
        if idx < 0 or idx >= len(pages):
            raise Stop(f"找不到标签页 {args.get('tab')}（当前共 {len(pages)} 个标签页）")
        page = pages[idx]

        if cmd == "snapshot":
            h = _header(page)
            aria_snap = ""
            try:
                aria_snap = page.locator("body").aria_snapshot(timeout=5000) or ""
            except Exception:
                aria_snap = ""
            return f"# {h['title']} — {h['url']}\n# account: {h['account'] or ''}\n{aria_snap}\n# text:\n{h['text']}"

        if cmd == "hook":
            if page.evaluate("() => !!window.__hfNet"):
                return "hooked"
            _install_hook(page)
            return "installed"

        if cmd == "query":
            res = page.evaluate(QUERY_JS, {"selector": args["selector"], "extract": args.get("extract")})
            return json.dumps(res, ensure_ascii=False, indent=1)

        if cmd == "count":
            n = page.evaluate(FIND_JS, {**args["find"], "token": "cnt", "all": True})
            return str(n)

        if cmd == "click":
            if args.get("selector"):
                token = f"{int(time.time() * 1000)}{random.randint(1000, 9999)}"
                n = page.evaluate(
                    """({ s, nth, token }) => {
                        const all = [...document.querySelectorAll(s)];
                        if (nth != null) {
                            if (!all[nth]) return -all.length;
                            all[nth].setAttribute('data-hf-target', token);
                            return 1;
                        }
                        return all.length;
                    }""",
                    {"s": args["selector"], "nth": args.get("nth"), "token": token},
                )
                if n != 1:
                    raise Stop(f"NOT_UNIQUE 选择器命中 {abs(n)} 个")
                sel = f'[data-hf-target="{token}"]' if args.get("nth") is not None else args["selector"]
            else:
                sel = _target(page, args["find"])

            page.evaluate(
                """(s) => {
                    const el = document.querySelector(s);
                    if (!el) return;
                    const r = el.getBoundingClientRect();
                    if (r.bottom > innerHeight * 0.72 || r.top < 0) el.scrollIntoView({ block: 'center' });
                }""",
                sel,
            )
            page.click(sel, timeout=15000)
            page.wait_for_timeout(int(args.get("settle", 600)))
            return "clicked"

        if cmd == "slider":
            sel = 'input[type=range][aria-label="时长"]'
            if page.evaluate("(s) => document.querySelectorAll(s).length", sel) != 1:
                raise Stop("NOT_UNIQUE 时长滑杆不是唯一一个")
            page.focus(sel)
            page.keyboard.press("Home")
            page.wait_for_timeout(250)
            read_js = "() => { const m = (document.body.innerText || '').match(/时长\\s*(\\d+)\\s*秒/); return m ? Number(m[1]) : null; }"
            now = page.evaluate(read_js)
            target_sec = int(args["seconds"])
            for _ in range(40):
                if now is None or now >= target_sec:
                    break
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(200)
                now = page.evaluate(read_js)
            return str(now)

        if cmd == "key":
            page.keyboard.press(args["key"])
            page.wait_for_timeout(300)
            return "pressed"

        if cmd == "type":
            sel = _target(page, args["find"])
            page.click(sel, timeout=15000)
            page.keyboard.insert_text(args["text"])
            page.wait_for_timeout(400)
            return "typed"

        if cmd == "navigate":
            _install_hook(page, args["url"])
            return "navigated"

        if cmd == "network":
            if not page.evaluate("() => !!window.__hfNet"):
                _install_hook(page)
            want = args.get("body") or args.get("match")
            index = int(args.get("index", 0))
            listing = bool(args.get("match"))
            wait_ms = int(args.get("wait", 15000))
            deadline = time.time() + (wait_ms / 1000.0)
            while True:
                rows = page.evaluate(
                    """({ want, index, listing }) => {
                        const hits = (window.__hfNet || []).filter((e) => e.url.includes(want) && (listing || typeof e.body === 'string')).reverse();
                        const media = listing ? performance.getEntriesByType('resource').filter((e) => e.name.includes(want))
                            .map((e) => ({ url: e.name, status: e.responseStatus || 200, method: 'GET', type: e.initiatorType })) : [];
                        if (listing) return [...hits, ...media].map((e) => `${e.status} ${e.method} ${e.type || '-'} ${e.url}`);
                        return hits[index] ? [hits[index].body] : [];
                    }""",
                    {"want": want, "index": index, "listing": listing},
                )
                if rows:
                    return "\n".join(rows)
                if listing or index > 0 or time.time() > deadline:
                    raise Stop("NO_MATCH")
                page.wait_for_timeout(500)

        if cmd == "fetch":
            out_path = Path(args["path"])
            if out_path.exists():
                raise Stop("目标临时文件已存在")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                resp = page.request.get(args["url"], timeout=120000)
                status = resp.status
                ctype = resp.headers.get("content-type", "")
                kind = args.get("kind", "video")
                good = (200 <= status < 300) and bool(re.match(r"^image/" if kind == "image" else r"^video/", ctype, re.I))
                if not good:
                    return json.dumps({"ok": False, "status": status, "reason": "wrong_media_type" if 200 <= status < 300 else "media_http_error", "type": ctype})
                data = resp.body()
                out_path.write_bytes(data)
                return json.dumps({"ok": True, "status": status, "type": ctype, "bytes": len(data)})
            except Exception as e:
                err_safe = re.sub(r"https?://\S+", "[URL]", str(e))[:300]
                return json.dumps({"ok": False, "reason": "browser_fetch_failed", "error": err_safe})

        if cmd == "menu-download":
            out_path = Path(args["path"])
            if out_path.exists():
                raise Stop("目标临时文件已存在")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if page.evaluate("() => document.querySelectorAll('[role=menuitem]').length") == 0:
                page.click('button[aria-label="下载媒体内容"]', timeout=10000)
            page.wait_for_selector("[role=menuitem]", timeout=8000)
            want = args["item"]
            n = page.evaluate(
                """(want) => {
                    const m = [...document.querySelectorAll('[role=menuitem]')].filter((b) => (b.textContent || '').includes(want));
                    if (m.length === 1 && !m[0].disabled && m[0].getAttribute('aria-disabled') !== 'true') {
                        m[0].setAttribute('data-hf-target', 'hf-dl');
                    }
                    return m.length;
                }""",
                want,
            )
            if n != 1:
                raise Stop(f"下载菜单里没有唯一的「{want}」")
            timeout_ms = int(args.get("timeout", 300000))
            with page.expect_download(timeout=timeout_ms) as dl_info:
                page.click('[data-hf-target="hf-dl"]')
            dl = dl_info.value
            dl.save_as(str(out_path))
            return json.dumps({"ok": True, "status": 200, "name": dl.suggested_filename, "bytes": out_path.stat().st_size})

        if cmd == "upload":
            file_path = str(Path(args["path"]).resolve())
            n = page.evaluate("() => document.querySelectorAll('input[type=file]').length")
            if n == 1:
                page.set_input_files("input[type=file]", [file_path])
                via = "input"
            else:
                sel = _target(page, args["find"])
                with page.expect_file_chooser(timeout=15000) as fc_info:
                    page.click(sel)
                fc_info.value.set_files(file_path)
                via = "chooser"
            page.wait_for_timeout(800)
            return json.dumps({"ok": True, "via": via})

        raise Stop(f"未知命令 {cmd}")


def main() -> None:
    raw = sys.stdin.read().strip()
    try:
        args = json.loads(raw)
        out = _run_cmd(args)
        print("HFRESULT " + json.dumps({"ok": True, "out": out}, ensure_ascii=False), flush=True)
    except Exception as e:
        msg = re.sub(r"https?://\S+", "[URL]", str(e))[:500]
        print("HFRESULT " + json.dumps({"ok": False, "error": msg}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
