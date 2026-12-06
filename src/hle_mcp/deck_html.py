"""HTML のスライドを、スライドのスナップショットにする。

ヘッドレスの Chromium（Playwright）でファイルを開き、スクリプトも外部の
CSS・フォント・画像も、ふつうにブラウザで開いたときと同じに動かして描く。
1枚ごとにスクリーンショットを撮り、そのとき画面に見えている要素の位置を
DOM から読む。レビュー画面はこの画像と位置だけを使うので、対象の HTML の
スクリプトがレビュー画面のブラウザで動くことはない。

スライドの区切り方は、次の順に決める。
1. blocks: 縦（か横）に並んだ同じ大きさの要素（.slide、section など。
   slide_selector で指定もできる）を1枚ずつ撮る
2. steps: 1画面に1枚ずつ見せるデッキ（reveal.js、Marp、自作の切り替えなど）。
   次へ進む操作（reveal.js の API か、→・Space などのキー）で画面が
   変わらなくなるまで進めて、1画面ずつ撮る
3. page: 区切りが分からないページ。全体を1枚（長ければ画面の高さごと）に撮る

このモジュールは deck_render.py から別プロセスで呼ばれる。
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

from . import deck
from .deck import DeckError

VIEWPORT = (1280, 720)
# steps で進める回数の上限（同じ画面に戻るか、変わらなくなれば、そこで止める）
MAX_STEPS = 400
# page で1枚にまとめる高さの上限（画面の高さの何倍か）。超えたら画面ごとに分ける
PAGE_MAX_SCREENS = 8
_ADVANCE_KEYS = ("ArrowRight", "Space", "PageDown", "ArrowDown")

# スライドの区切りを探す。blocks（ページ座標の箱の一覧）か null を返し、
# 見つけた要素は window.__hleBlocks に控える（要素を読むときに使う）
_JS_PLAN = r"""
(sel) => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const de = document.documentElement, body = document.body;
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    return el.checkVisibility ? el.checkVisibility(
      {opacityProperty: true, visibilityProperty: true,
       checkOpacity: true, checkVisibilityCSS: true}) : true;
  };
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.left + window.scrollX, y: r.top + window.scrollY,
            w: r.width, h: r.height};
  };
  const outer = (els) => els.filter(
    (e) => !els.some((o) => o !== e && o.contains(e)));
  // 並んでいる（重なっていない）か。重なっていれば1画面に1枚ずつ見せるデッキ
  const inFlow = (bs) => bs.every((b, i) => i === 0 || (
    b.y >= bs[i - 1].y + bs[i - 1].h * 0.5 ||
    b.x >= bs[i - 1].x + bs[i - 1].w * 0.5));
  const tries = sel ? [sel] : [
    '.slide', '[data-slide]', '.slides > section', '.page', '.sheet',
    'body > section', 'main > section', 'body > article',
    'body > div > section', 'section'];
  let found = null, used = '', stacked = false, current = null;
  for (const s of tries) {
    let els;
    try { els = outer(Array.from(document.querySelectorAll(s))); }
    catch (e) { if (sel) return {error: 'slide_selector を解釈できません: ' + sel}; continue; }
    if (!els.length) continue;
    const vis = els.filter(shown);
    const bs = vis.map(box);
    if (sel) {
      if (vis.length >= 1 && vis.length === els.length && inFlow(bs)) {
        found = vis; used = s;
      } else {
        // 1画面に1枚ずつ見せるデッキ。今見えている1枚の箱を返す
        stacked = true; used = s;
        const cur = vis.slice().sort((a, b) => {
          const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
          return rb.width * rb.height - ra.width * ra.height;
        })[0];
        if (cur) { current = box(cur); found = null; window.__hleCurrent = cur; }
      }
      break;
    }
    if (vis.length < 2) { if (els.length >= 2) stacked = true; continue; }
    const mid = (arr) => arr.slice().sort((a, b) => a - b)[arr.length >> 1];
    const mw = mid(bs.map((b) => b.w)), mh = mid(bs.map((b) => b.h));
    if (mw < 300 || mh < 150) continue;
    const alike = bs.filter((b) =>
      Math.abs(b.w - mw) <= mw * 0.15 && Math.abs(b.h - mh) <= mh * 0.15);
    if (alike.length < bs.length * 0.8) continue;
    if (!inFlow(bs)) { stacked = true; continue; }
    found = vis; used = s;
    break;
  }
  window.__hleBlocks = found || (sel && window.__hleCurrent ? [window.__hleCurrent] : []);
  return {
    current: current,
    vw: vw, vh: vh,
    docW: Math.max(de.scrollWidth, body ? body.scrollWidth : 0, vw),
    docH: Math.max(de.scrollHeight, body ? body.scrollHeight : 0, vh),
    blocks: found ? found.map(box) : null, used: used, stacked: stacked,
    reveal: !!(window.Reveal && window.Reveal.next && window.Reveal.getIndices),
  };
}
"""

# block（window.__hleBlocks の番号。null なら body）の中の、clip（ページ座標の箱）に
# 見えている要素を返す。occlusion なら、ほかの要素に隠れているものを除く
_JS_ELEMENTS = r"""
(arg) => {
  const MAX = arg.max, clip = arg.clip;
  const root = arg.block == null ? document.body : window.__hleBlocks[arg.block];
  if (!root) return {elements: [], title: ''};
  const SKIP = new Set(['script', 'style', 'link', 'meta', 'head', 'br', 'wbr',
    'template', 'noscript', 'title', 'base', 'defs', 'clippath', 'lineargradient',
    'radialgradient', 'mask', 'pattern', 'symbol', 'marker', 'filter', 'stop',
    'tspan', 'textpath', 'option', 'source', 'track', 'col', 'colgroup',
    'tbody', 'thead', 'tfoot', 'tr']);
  const KEEP = new Set(['ul', 'ol', 'dl', 'table', 'figure', 'figcaption', 'section',
    'article', 'header', 'footer', 'nav', 'aside', 'blockquote', 'pre', 'p',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'a', 'button', 'dt', 'dd',
    'caption', 'label', 'code']);
  const MEDIA = new Set(['img', 'picture', 'canvas', 'video', 'iframe', 'object', 'embed']);
  const SVG_SHAPE = new Set(['rect', 'circle', 'ellipse', 'path', 'line', 'polygon',
    'polyline', 'image', 'use', 'foreignobject']);
  const clean = (s, n) => {
    const t = String(s || '').replace(/\s+/g, ' ').trim();
    return t.length > n ? t.slice(0, n - 1) + '…' : t;
  };
  const ownText = (el) => {
    let t = '';
    for (const n of el.childNodes) if (n.nodeType === 3) t += n.data;
    return t.replace(/\s+/g, ' ').trim();
  };
  // 透明な色。rgb(0, 150, 0) のような、最後の成分が 0 の不透明な色と取り違えない
  const transparent = (c) => !c || c === 'transparent' || /^rgba\(.*,\s*0\)$/.test(c);
  const plain = (cs) => transparent(cs.backgroundColor) &&
    cs.backgroundImage === 'none' && cs.boxShadow === 'none' &&
    parseFloat(cs.borderTopWidth) + parseFloat(cs.borderRightWidth) +
    parseFloat(cs.borderBottomWidth) + parseFloat(cs.borderLeftWidth) === 0;
  const uniqueId = (el) => {
    if (!el.id) return '';
    try {
      const q = '#' + CSS.escape(el.id);
      return document.querySelectorAll(q).length === 1 ? q : '';
    } catch (e) { return ''; }
  };
  const selector = (el) => {
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.documentElement; n = n.parentElement) {
      const id = uniqueId(n);
      if (id) { parts.unshift(id); break; }
      if (n === document.body) { parts.unshift('body'); break; }
      let k = 1;
      for (let s = n.previousElementSibling; s; s = s.previousElementSibling) {
        if (s.localName === n.localName) k++;
      }
      parts.unshift(n.localName + ':nth-of-type(' + k + ')');
    }
    return parts.join(' > ');
  };
  const startTag = (el) => {
    let s = '<' + el.localName;
    for (const a of el.attributes) {
      if (a.name === 'style' || a.name.startsWith('data-hle')) continue;
      s += ' ' + a.name + '="' + a.value + '"';
      if (s.length > 300) break;
    }
    return clean(s, 300) + '>';
  };
  const ids = new Map();
  const out = [];
  let title = '';
  for (const el of root.querySelectorAll('*')) {
    if (out.length >= MAX) break;
    const tag = el.localName.toLowerCase();
    if (SKIP.has(tag)) continue;
    if (el.checkVisibility && !el.checkVisibility(
      {opacityProperty: true, visibilityProperty: true,
       checkOpacity: true, checkVisibilityCSS: true})) continue;
    const r = el.getBoundingClientRect();
    if (r.width * r.height < 4 && Math.max(r.width, r.height) < 8) continue;
    const x0 = r.left + window.scrollX - clip.x, y0 = r.top + window.scrollY - clip.y;
    const x1 = Math.max(0, x0), y1 = Math.max(0, y0);
    const x2 = Math.min(clip.w, x0 + r.width), y2 = Math.min(clip.h, y0 + r.height);
    if (x2 <= x1 || y2 <= y1) continue;  // 撮る範囲の外
    const svg = el instanceof SVGElement;
    const own = svg ? (tag === 'text' ? clean(el.textContent, 2000) : '') : ownText(el);
    let kind;
    if (MEDIA.has(tag)) kind = 'image';
    else if (tag === 'svg') kind = 'figure';
    else if (tag === 'table') kind = 'table';
    else if (tag === 'td' || tag === 'th') kind = 'cell';
    else if (own) kind = 'text';
    else if (svg && SVG_SHAPE.has(tag)) kind = 'shape';
    else kind = 'box';
    const cs = getComputedStyle(el);
    if (kind === 'box' && !KEEP.has(tag) && (svg || plain(cs))) continue;
    if (arg.occlusion && cs.pointerEvents !== 'none') {
      const cx = Math.min(window.innerWidth - 1, Math.max(0, r.left + r.width / 2));
      const cy = Math.min(window.innerHeight - 1, Math.max(0, r.top + r.height / 2));
      const top = document.elementFromPoint(cx, cy);
      if (!top || !(top === el || el.contains(top) || top.contains(el))) continue;
    }
    const item = {
      id: 'e' + (out.length + 1), kind: kind, tag: tag,
      box: [x1 / clip.w, y1 / clip.h, (x2 - x1) / clip.w, (y2 - y1) / clip.h]
        .map((v) => Math.round(v * 1e5) / 1e5),
      selector: selector(el), html: startTag(el),
    };
    const text = kind === 'text' || kind === 'cell'
      ? clean(svg ? el.textContent : el.innerText, 2000)
      : (kind === 'image' ? '' : clean(svg ? el.textContent : el.innerText, 300));
    if (text) item.text = text;
    const alt = el.getAttribute('alt') || el.getAttribute('aria-label') ||
      el.getAttribute('title') || '';
    if (alt) item.alt = clean(alt, 200);
    if (kind === 'image') {
      const src = el.getAttribute('src') || '';
      if (src && !/^data:/i.test(src)) item.name = clean(src.split(/[?#]/)[0].split('/').pop(), 120);
    }
    for (let p = el.parentElement; p && p !== root.parentElement; p = p.parentElement) {
      if (ids.has(p)) { item.parent = ids.get(p); break; }
    }
    ids.set(el, item.id);
    out.push(item);
    if (!title && /^h[1-3]$/.test(tag) && text) title = clean(text, 200);
  }
  if (!title) {
    const first = out.find((e) => e.kind === 'text' && e.text);
    if (first) title = clean(first.text, 200);
  }
  return {elements: out, title: title};
}
"""

# 終わりのあるアニメーション・遷移を最後まで進め、描画が落ち着くのを待つ
_JS_SETTLE = r"""
async () => {
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  await frame();
  for (const a of document.getAnimations ? document.getAnimations() : []) {
    try { a.finish(); } catch (e) { /* 終わりの無いアニメーション */ }
  }
  await frame(); await frame();
}
"""

# その block が見える位置へスクロールし、中の画像の読み込みを待って、箱を返す
_JS_FOCUS_BLOCK = r"""
async (i) => {
  const el = window.__hleBlocks[i];
  el.scrollIntoView({block: 'start', inline: 'start'});
  await Promise.all(Array.from(el.querySelectorAll('img')).map((img) =>
    img.complete ? null : new Promise((res) => {
      img.addEventListener('load', res); img.addEventListener('error', res);
      setTimeout(res, 3000);
    })));
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const r = el.getBoundingClientRect();
  return {x: r.left + window.scrollX, y: r.top + window.scrollY, w: r.width, h: r.height};
}
"""

# reveal.js: 遷移を切って全ての断片を出し、API で次へ進む（縦のスライドも通る）
_JS_REVEAL_PREPARE = r"""
() => {
  try {
    window.Reveal.configure({transition: 'none', backgroundTransition: 'none',
      fragments: false, autoSlide: 0, controls: false, progress: false});
    window.Reveal.slide(0, 0);
  } catch (e) { /* 設定できなくても進める */ }
}
"""
_JS_REVEAL_NEXT = r"""
() => {
  const R = window.Reveal;
  if (R.isLastSlide && R.isLastSlide()) return false;
  const a = R.getIndices();
  R.next();
  const b = R.getIndices();
  return a.h !== b.h || a.v !== b.v || a.f !== b.f;
}
"""


def _launch(playwright: Any) -> Any:
    """Chromium を起動する。Playwright の Chromium が無ければ Chrome、Edge を使う。"""
    first = ""
    for kwargs in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            return playwright.chromium.launch(**kwargs)
        except Exception as e:  # noqa: BLE001
            first = first or str(e).strip().splitlines()[0]
    raise DeckError(
        "HTML のスライドの描画には Chromium が要りますが、起動できません。"
        "このリポジトリで `uv run playwright install chromium` を実行してください"
        f"（Chrome か Edge が入っていればそれを使います）: {first}")


def _open(context: Any, src: Path) -> Any:
    page = context.new_page()
    try:
        page.goto(src.as_uri(), wait_until="load", timeout=45000)
    except Exception as e:  # noqa: BLE001
        raise DeckError(f"HTML を開けませんでした: {str(e).splitlines()[0]}") from e
    try:
        # 外部の CSS・フォント・スクリプトの読み込みが落ち着くのを待つ（待ちきれなくても進める）
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    try:
        page.evaluate(
            "() => Promise.race([document.fonts ? document.fonts.ready : null,"
            " new Promise((r) => setTimeout(r, 5000))])")
    except Exception:  # noqa: BLE001
        pass
    return page


def _settle(page: Any, wait_ms: int = 0) -> None:
    if wait_ms:
        page.wait_for_timeout(wait_ms)
    try:
        page.evaluate(_JS_SETTLE)
    except Exception:  # noqa: BLE001  ページの遷移中など。撮るときにもう一度落ち着かせる
        page.wait_for_timeout(100)


def _png_size(data: bytes) -> tuple[int, int]:
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


class _Capture:
    """撮ったスライドを順に書き出す。"""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.slides: list[dict[str, Any]] = []

    def add(self, png: bytes, css_w: float, css_h: float, found: dict[str, Any]) -> None:
        number = len(self.slides) + 1
        name = deck.slide_file_name(number)
        (self.out_dir / name).write_bytes(png)
        width, height = _png_size(png)
        self.slides.append({
            "number": number, "image": name, "width": width, "height": height,
            "size": {"width": round(css_w, 2), "height": round(css_h, 2), "unit": "px"},
            "title": found.get("title", ""), "hidden": False,
            "elements": found.get("elements", []),
        })


def _elements(page: Any, block: int | None, clip: dict[str, float],
              occlusion: bool) -> dict[str, Any]:
    try:
        return page.evaluate(_JS_ELEMENTS, {
            "block": block, "clip": clip, "occlusion": occlusion,
            "max": deck.MAX_ELEMENTS})
    except Exception:  # noqa: BLE001  要素が読めなくても画像は出す
        return {"elements": [], "title": ""}


def _capture_blocks(page: Any, plan: dict[str, Any], cap: _Capture) -> None:
    for i in range(len(plan["blocks"])):
        box = page.evaluate(_JS_FOCUS_BLOCK, i)
        _settle(page, 80)
        box = page.evaluate(_JS_FOCUS_BLOCK, i)  # アニメーションで動いた分を取り直す
        if box["w"] < 1 or box["h"] < 1:
            continue
        png = page.screenshot(
            full_page=True, animations="disabled",
            clip={"x": box["x"], "y": box["y"], "width": box["w"], "height": box["h"]})
        cap.add(png, box["w"], box["h"], _elements(page, i, box, False))


def _capture_steps(page: Any, plan: dict[str, Any], cap: _Capture) -> None:
    """1画面ずつ撮り、次へ進める操作で画面が変わらなくなるまで繰り返す。"""
    reveal = bool(plan.get("reveal"))
    selector = plan["used"] if plan.get("current") else ""
    if reveal:
        page.evaluate(_JS_REVEAL_PREPARE)
    seen: set[str] = set()
    key: str | None = None

    def shoot() -> tuple[bytes, dict[str, float], int | None]:
        """今の画面を撮る。slide_selector があれば、見えている1枚だけを切り出す。"""
        if selector:
            cur = _plan(page, selector).get("current")
            if cur and cur["w"] >= 1 and cur["h"] >= 1:
                png = page.screenshot(animations="disabled", full_page=True, clip={
                    "x": cur["x"], "y": cur["y"], "width": cur["w"], "height": cur["h"]})
                return png, cur, 0
        png = page.screenshot(animations="disabled")
        return png, {"x": 0, "y": 0, "w": plan["vw"], "h": plan["vh"]}, None

    _settle(page, 150)
    shot, clip, block = shoot()
    for _ in range(MAX_STEPS):
        digest = hashlib.sha256(shot).hexdigest()
        if digest in seen:
            break  # 最初に戻った（繰り返すデッキ）か、次へ進めなかった
        seen.add(digest)
        cap.add(shot, clip["w"], clip["h"], _elements(page, block, clip, True))
        if reveal:
            if not page.evaluate(_JS_REVEAL_NEXT):
                break
            _settle(page, 200)
            shot, clip, block = shoot()
            continue
        # キーで進める。最初の1回で、画面が変わるキーを探して覚える
        moved = False
        for cand in ([key] if key else _ADVANCE_KEYS):
            page.keyboard.press(cand)
            _settle(page, 350)
            shot, clip, block = shoot()
            if hashlib.sha256(shot).hexdigest() != digest:
                key, moved = cand, True
                break
        if not moved:
            break


def _capture_page(page: Any, plan: dict[str, Any], cap: _Capture) -> None:
    """区切りの分からないページを、全体1枚（長ければ画面の高さごと）に撮る。"""
    _settle(page, 150)
    w, h, vh = plan["docW"], plan["docH"], plan["vh"]
    tile = h if h <= vh * PAGE_MAX_SCREENS else vh
    for i in range(max(1, math.ceil(h / tile))):
        clip = {"x": 0, "y": i * tile, "w": w, "h": min(tile, h - i * tile)}
        if clip["h"] < 1:
            break
        png = page.screenshot(
            full_page=True, animations="disabled",
            clip={"x": clip["x"], "y": clip["y"], "width": clip["w"], "height": clip["h"]})
        cap.add(png, clip["w"], clip["h"], _elements(page, None, clip, False))


def _plan(page: Any, selector: str) -> dict[str, Any]:
    plan = page.evaluate(_JS_PLAN, selector or None)
    if plan.get("error"):
        raise DeckError(plan["error"])
    return plan


def _mode(plan: dict[str, Any]) -> str:
    if plan["blocks"]:
        return "blocks"
    # 縦にスクロールするページは、キーで進めるとただスクロールするだけなので page にする。
    # ただし区切りの要素が重なっている（1画面に1枚ずつ見せる）なら steps
    if plan["reveal"] or plan["stacked"] or plan["docH"] <= plan["vh"] + 4:
        return "steps"
    return "page"


def render(src: Path, out_dir: Path, selector: str = "") -> dict[str, Any]:
    """HTML のスライドを描画して out_dir に画像を書き、deck.json の中身を返す。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise DeckError(
            f"playwright を読み込めません（uv sync を実行してください）: {e}") from e
    warnings: list[str] = []
    with sync_playwright() as p:
        browser = _launch(p)
        try:
            # 1回目: 区切り方とスライドの大きさを調べる。画像の長辺が
            # SLIDE_IMAGE_EDGE になる倍率を決め、2回目にその倍率で開き直して撮る
            viewport = {"width": VIEWPORT[0], "height": VIEWPORT[1]}
            probe = browser.new_context(viewport=viewport)
            plan = _plan(_open(probe, src), selector)
            probe.close()
            mode = _mode(plan)
            if mode == "blocks":
                edge = max(max(b["w"], b["h"]) for b in plan["blocks"])
            elif mode == "steps" and plan.get("current"):
                edge = max(plan["current"]["w"], plan["current"]["h"])
            elif mode == "steps":
                edge = max(plan["vw"], plan["vh"])
            else:
                edge = plan["docW"]
            scale = min(3.0, max(1.0, deck.SLIDE_IMAGE_EDGE / max(edge, 1)))
            context = browser.new_context(viewport=viewport, device_scale_factor=scale)
            page = _open(context, src)
            plan = _plan(page, selector)
            mode = _mode(plan)
            cap = _Capture(out_dir)
            if mode == "blocks":
                _capture_blocks(page, plan, cap)
            elif mode == "steps":
                _capture_steps(page, plan, cap)
            if not cap.slides:
                if mode != "page":
                    warnings.append("スライドを撮れなかったので、ページ全体を描いています。")
                mode = "page"
                _capture_page(page, plan, cap)
            version = browser.version
            context.close()
        finally:
            browser.close()
    if not cap.slides:
        raise DeckError("スライドが1枚も描画されませんでした")
    if mode == "page" and plan["docH"] > plan["vh"] + 4:
        warnings.append(
            "スライドの区切りを見つけられなかったので、ページ全体を"
            + ("1枚" if len(cap.slides) == 1 else "画面の高さごと")
            + "に描いています。open_review の slide_selector に、1枚のスライドに当たる"
            "要素の CSS セレクタ（例: .slide）を渡すと、スライドごとに分けられます。")
    return {
        "kind": "html", "renderer": f"Chromium {version}",
        "source": str(src), "layout": mode,
        "slide_selector": plan.get("used", "") if mode != "page" else "",
        "warnings": warnings, "slides": cap.slides,
    }
