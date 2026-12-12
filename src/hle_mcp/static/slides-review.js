/* slides-review.js — スライドレビューページ（pptx・HTML のスライド）。

   スライドは、レビューを始めるときにサーバー側で本物の描画エンジンが描いた
   1枚ごとの画像と、要素の位置の一覧（deck.json）になっている。このページは
   画像を並べ、その上の層に要素の枠を重ねるだけで、対象のファイルを自分では
   描かない（HTML のスライドのスクリプトも、ここでは動かない）。

   コメントの付け方は3つ。どれも押した（囲んだ）時点で下書き欄が開く。
   - 要素をクリックする: その要素へのコメント。同じ場所をもう一度クリックすると、
     ひとつ外側の要素（行 → 図形 → グループ）に切り替わる
   - スライドの上をドラッグで囲む: 囲んだ範囲へのコメント
   - スライドの見出しのボタンを押す: そのスライド全体へのコメント
   要素と範囲のコメントには、その部分の切り抜き（スライドの画像から切り出した
   PNG）を添えて保存する。AI はその画像と、要素の名前・文字・位置を受け取る。

   コメント一覧（カード・返信・編集・解決・絞り込み）は html-review.js と同じ。 */
(function () {
  'use strict';

  const $ = (sel) => document.querySelector(sel);
  const SHOT_MAX_EDGE = 1600;              // 切り抜きの長辺の上限（サーバーと同じ）
  const SHOT_MAX_BYTES = 3 * 1024 * 1024;  // 1枚の上限（サーバーと同じ）
  const DRAG_MIN = 8;   // これより小さい動きはクリックとして扱う（px）
  const HIT_MIN = 8;    // 細い要素（線など）でも押せるようにする当たり判定の最小幅（px）
  const KIND_LABELS = {
    text: 'テキスト', line: '行', shape: '図形', picture: '画像', image: '画像',
    table: '表', cell: 'セル', chart: 'グラフ', diagram: '図', figure: '図',
    group: 'グループ', connector: '線', box: 'ブロック', ole: '埋め込み',
    graphic: '図',
  };

  async function api(path, method, body) {
    const opts = { method: method || 'GET', headers: {} };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    noteServerVersion(res.headers.get('X-HLE-Version'));
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    return data;
  }

  /* 常駐Webサーバーが新しい版に入れ替わったら、再読み込みを促す。
     このページの本文は編集しないので、書きかけのコメントだけ気にすればよい */
  let loadedVersion = null;
  let updateNoticeShown = false;

  function noteServerVersion(v) {
    if (!v) return;
    if (loadedVersion === null) { loadedVersion = v; return; }
    if (v === loadedVersion || updateNoticeShown) return;
    const banner = document.getElementById('update-banner');
    if (!banner) return;
    updateNoticeShown = true;
    banner.hidden = false;
  }

  function reloadForUpdate() {
    if ((draft || sidebarBusy()) &&
        !window.confirm('書きかけのコメントは消えます。再読み込みしますか？')) {
      return;
    }
    location.reload();
  }

  function fmtDate(iso) {
    return (iso || '').replace('T', ' ')
      .replace(/\.\d+/, '').replace(/([+-]\d{2}:\d{2}|Z)$/, '');
  }

  /* HTML特殊文字をエスケープする。属性値へ埋め込むため引用符も対象にする */
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }
  let session = null;
  let sid = null;
  let deck = null;     // 現在の稿のスナップショット（deck.json）
  // 画面に並べるスライド。今の稿のスライド（鍵は番号の文字列）と、前の稿から
  // 消えたスライド（鍵は r<稿>s<番号>。最後にあった稿の画像で灰色に並べる）
  let allSlides = [];
  let placements = {}; // 前の稿へのコメントの今の置き場所（コメントID → deck_map の place）
  let draft = null;    // { cid, target, slide, element_id?, box?, rot?, region?, shot? }
  let activeCid = null;
  let editing = null;  // 編集中の対象 { cid, rid|null }
  let commentFilter = 'all'; // コメントの絞り込み（'all' | 'human' | 'ai'）
  let hover = null;    // 触れている要素 { slide, el }
  let drag = null;     // 押している間の状態 { slide, x0, y0, x1, y1, cx, cy, moved }

  async function init(id) {
    sid = id;
    try {
      session = await api('/api/sessions/' + sid);
      deck = await api('/api/sessions/' + sid + '/deck');
      placements = deck.placements || {};
      allSlides = orderSlides(deck, deck.ghosts || []);
    } catch (e) {
      $('#doc-title').textContent = 'スライドを読み込めません: ' + e.message;
      return;
    }
    document.title = session.title + ' - スライドレビュー';
    renderMeta();
    initCommentFilter();
    buildStage();
    renderComments();
    applyHighlights();
    $('#btn-complete').addEventListener('click', completeReview);
    $('#draft-submit').addEventListener('click', submitDraft);
    $('#draft-cancel').addEventListener('click', cancelDraft);
    $('#draft-text').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.isComposing) {
        e.preventDefault();
        submitDraft();
      }
    });
    $('#btn-update-reload').addEventListener('click', reloadForUpdate);
    $('#sidebar').addEventListener('focusout', () => {
      setTimeout(() => {
        if (wantedSlide != null && wantedSlide !== currentSlide) {
          showSlideComments(wantedSlide);
        }
      }, 0);
    });
    $('#stage').addEventListener('scroll', scheduleCurrent, { passive: true });
    document.addEventListener('keydown', onKeyDown);
    markCurrent();
    setInterval(pollRemote, 2500);
  }

  function renderMeta() {
    $('#doc-title').textContent = session.title;
    const revNo = session.revisions.length;
    const st = session.status === 'reviewed'
      ? '<span class="badge reviewed">校正完了</span>'
      : '<span class="badge">校正中</span>';
    const kind = deck.kind === 'pptx' ? 'PPTX' : 'HTML';
    $('#doc-meta').innerHTML = st +
      ' <span class="badge" title="' + esc(deck.renderer || '') + ' で描画">' +
      'スライド・' + kind + '</span>' +
      ' ID: ' + esc(session.id) + '　第' + revNo + '稿　' +
      deck.slides.length + '枚' +
      (session.workspace ? '　' + esc(session.workspace) : '');
    const done = session.status === 'reviewed';
    $('#btn-complete').classList.toggle('done', done);
    const label = done ? '校正完了済み' : '校正完了';
    $('#btn-complete').title = label;
    $('#btn-complete').setAttribute('aria-label', label);
  }

  /* ---------- スライドの並び ---------- */
  const slideByKey = (k) => allSlides.find((s) => s.key === k) || null;
  const cardOf = (k) => document.querySelector('.slide-card[data-slide="' + k + '"]');
  const ghostKey = (rev, n) => 'r' + rev + 's' + n;

  /* 今の稿のスライドの間に、消えたスライドを「直前にあったスライド」の後ろへ差し込む */
  function orderSlides(d, ghosts) {
    const cur = d.slides.map((s) => Object.assign({}, s, {
      key: String(s.number), revision: d.revision, ghost: false }));
    const out = [];
    const after = (n) => ghosts.filter((g) => g.after === n)
      .forEach((g) => out.push(Object.assign({}, g, { ghost: true })));
    after(0);
    cur.forEach((s) => { out.push(s); after(s.number); });
    // 直前のスライドが見つからないもの（念のため）は最後に置く
    ghosts.forEach((g) => {
      if (!out.some((x) => x.key === g.key)) out.push(Object.assign({}, g, { ghost: true }));
    });
    return out;
  }

  /* スライドの短い名前（カードや下書きの見出し）。消えたスライドはそう添える */
  function slideLabel(s) {
    return 'S' + s.number + (s.ghost ? '（削除）' : '');
  }

  /* コメントの置き場所 { key, slide, box, rot, lost, moved, element_id }。
     前の稿へのコメントはサーバーが求めた置き場所を、今の稿へのコメントは
     付けたときの場所をそのまま使う */
  function placeOf(c) {
    const p = placements[c.id];
    if (p) return p;
    const key = c.deck_revision != null ? ghostKey(c.deck_revision, c.slide)
      : String(c.slide);
    const at = commentBox(c);
    return {
      key: key, slide: c.slide, box: at ? at.box : null, rot: at ? at.rot : 0,
      lost: false, moved: false,
      element_id: c.target === 'element' && c.element ? c.element.id : null,
    };
  }
  const layerOf = (n) => {
    const card = cardOf(n);
    return card ? card.querySelector('.slide-layer') : null;
  };
  const imageUrl = (s) => '/api/sessions/' + encodeURIComponent(sid) + '/deck/' +
    s.revision + '/' + encodeURIComponent(s.image);

  function buildStage() {
    const notes = $('#deck-notes');
    notes.textContent = '';
    (deck.warnings || []).forEach((w) => {
      const el = document.createElement('div');
      el.className = 'deck-note';
      el.textContent = w;
      notes.appendChild(el);
    });
    const stage = $('#slides');
    const rail = $('#rail');
    stage.textContent = '';
    rail.textContent = '';
    allSlides.forEach((s) => {
      const card = document.createElement('section');
      card.className = 'slide-card' + (s.ghost ? ' ghost' : '') +
        (s.hidden ? ' is-hidden' : '');
      card.dataset.slide = s.key;
      const head = document.createElement('div');
      head.className = 'slide-head';
      const no = document.createElement('span');
      no.className = 'slide-no';
      no.textContent = s.number;
      const title = document.createElement('span');
      title.className = 'slide-title';
      title.textContent = s.title || '';
      head.appendChild(no);
      head.appendChild(title);
      if (s.ghost || s.hidden) {
        const flag = document.createElement('span');
        flag.className = 'slide-flag' + (s.ghost ? ' ghost' : '');
        flag.textContent = s.ghost ? '削除' : '非表示';
        if (s.ghost) {
          flag.title = '第' + (s.revision + 1) + '稿まであり、今の稿では消えたスライド';
        }
        head.appendChild(flag);
      }
      const tags = document.createElement('span');
      tags.className = 'slide-tags';
      head.appendChild(tags);
      const btn = document.createElement('button');
      btn.className = 'icon-btn slide-cmt';
      btn.title = 'このスライド全体にコメント';
      btn.setAttribute('aria-label', slideLabel(s) + ' にコメント');
      btn.appendChild(HleIcons.svg('add_comment'));
      btn.addEventListener('click', () => createSlideDraft(s.key));
      head.appendChild(btn);
      const box = document.createElement('div');
      box.className = 'slide-box';
      box.style.aspectRatio = s.width + ' / ' + s.height;
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.decoding = 'async';
      img.draggable = false;
      img.alt = 'スライド ' + s.number;
      img.src = imageUrl(s);
      const layer = document.createElement('div');
      layer.className = 'slide-layer';
      layer.addEventListener('pointerdown', (e) => onLayerDown(e, s.key));
      layer.addEventListener('pointermove', (e) => onLayerMove(e, s.key));
      layer.addEventListener('pointerup', (e) => onLayerUp(e, s.key));
      layer.addEventListener('pointercancel', () => onLayerCancel(s.key));
      layer.addEventListener('pointerleave', () => onLayerLeave(s.key));
      box.appendChild(img);
      box.appendChild(layer);
      card.appendChild(head);
      card.appendChild(box);
      stage.appendChild(card);

      const thumb = document.createElement('button');
      thumb.className = 'thumb' + (s.ghost ? ' ghost' : '') + (s.hidden ? ' is-hidden' : '');
      thumb.dataset.slide = s.key;
      thumb.title = slideLabel(s) + (s.title ? ': ' + s.title : '');
      thumb.setAttribute('aria-label', slideLabel(s) + ' へ');
      const timg = document.createElement('img');
      timg.loading = 'lazy';
      timg.decoding = 'async';
      timg.alt = '';
      timg.style.aspectRatio = s.width + ' / ' + s.height;
      timg.src = imageUrl(s);
      const tno = document.createElement('span');
      tno.className = 'thumb-no';
      tno.textContent = s.number;
      const tcount = document.createElement('span');
      tcount.className = 'thumb-count';
      tcount.hidden = true;
      thumb.appendChild(timg);
      thumb.appendChild(tno);
      thumb.appendChild(tcount);
      thumb.addEventListener('click', () => scrollToSlide(s.key));
      rail.appendChild(thumb);
    });
  }

  function scrollToSlide(n) {
    const card = cardOf(n);
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  /* 画面の中央にいちばん近いスライドを、左の一覧で示す */
  let currentQueued = false;
  function scheduleCurrent() {
    if (currentQueued) return;
    currentQueued = true;
    requestAnimationFrame(() => { currentQueued = false; markCurrent(); });
  }

  function markCurrent() {
    const stage = $('#stage').getBoundingClientRect();
    const mid = stage.top + stage.height / 2;
    let best = null;
    let bestDist = Infinity;
    document.querySelectorAll('.slide-card').forEach((card) => {
      const b = card.getBoundingClientRect();
      const d = mid < b.top ? b.top - mid : mid > b.bottom ? mid - b.bottom : 0;
      if (d < bestDist) { bestDist = d; best = card.dataset.slide; }
    });
    document.querySelectorAll('.thumb').forEach((t) => {
      const on = t.dataset.slide === best;
      if (on && !t.classList.contains('current')) {
        t.scrollIntoView({ block: 'nearest' });
      }
      t.classList.toggle('current', on);
    });
    if (best !== null) showSlideComments(best);
  }

  /* ---------- 今のスライドのコメント ----------
     右の一覧には、画面の中央にいちばん近いスライドのコメントだけを出す。
     スクロールでスライドが替わると一覧も入れ替わるので、どのカードがどの
     スライドのものかを探さずに済む。返信を書きかけ・編集中のときは、書いた
     文を消さないよう入れ替えを見送り、欄を離れてから入れ替える */
  let currentSlide = null;  // 一覧に出しているスライドの鍵
  let wantedSlide = null;   // 入れ替えを見送っている間に、出すべきになったスライド

  function showSlideComments(n) {
    wantedSlide = n;
    if (n === currentSlide) return;
    if (sidebarBusy() || editing) return;
    currentSlide = n;
    renderComments();
    const list = $('#comment-list');
    list.classList.remove('swap');
    void list.offsetWidth;  // アニメーションをかけ直す
    list.classList.add('swap');
  }

  /* 一覧に出すコメントか（今のスライドのもの）。今の稿に無いスライドへの
     コメントは、どのスライドを見ていても出す（見失わないように） */
  function onShownSlide(c) {
    const key = placeOf(c).key;
    if (key === currentSlide) return true;
    return !slideByKey(key);
  }

  function renderSlideHead() {
    const head = $('#comments-slide');
    const s = currentSlide == null ? null : slideByKey(currentSlide);
    head.textContent = '';
    if (!s) return;
    const no = document.createElement('span');
    no.className = 'slide-no';
    no.textContent = s.number;
    head.appendChild(no);
    const title = document.createElement('span');
    title.className = 'slide-title';
    title.textContent = s.title || 'スライド ' + s.number;
    head.appendChild(title);
    if (s.ghost || s.hidden) {
      const flag = document.createElement('span');
      flag.className = 'slide-flag' + (s.ghost ? ' ghost' : '');
      flag.textContent = s.ghost ? '削除' : '非表示';
      head.appendChild(flag);
    }
  }

  /* ---------- 要素の当たり判定 ---------- */
  function kindLabel(el) {
    return KIND_LABELS[el.kind] || el.kind || '要素';
  }

  function elementLabel(el) {
    const text = String(el.text || '').replace(/\s+/g, ' ').trim();
    const label = text || el.alt || el.name || el.tag || kindLabel(el);
    return label.length > 120 ? label.slice(0, 119) + '…' : label;
  }

  /* スライド上の点（割合 fx, fy）にある要素を、小さい順に返す。w と h は
     表示中のスライドの大きさ（px）。回転した要素は、点の方を回し戻して調べる */
  function hitList(slide, fx, fy, w, h) {
    const out = [];
    (slide.elements || []).forEach((el, i) => {
      const b = el.box;
      if (!b) return;
      let px = fx * w;
      let py = fy * h;
      const cx = (b[0] + b[2] / 2) * w;
      const cy = (b[1] + b[3] / 2) * h;
      if (el.rot) {
        const rad = -el.rot * Math.PI / 180;
        const dx = px - cx;
        const dy = py - cy;
        px = cx + dx * Math.cos(rad) - dy * Math.sin(rad);
        py = cy + dx * Math.sin(rad) + dy * Math.cos(rad);
      }
      const hw = Math.max(b[2] * w, HIT_MIN) / 2;
      const hh = Math.max(b[3] * h, HIT_MIN) / 2;
      if (Math.abs(px - cx) <= hw && Math.abs(py - cy) <= hh) {
        out.push({ el: el, area: b[2] * b[3], z: i });
      }
    });
    // 小さいものを先に。同じ大きさなら上に重なっている（後に描かれる）ものを先に
    out.sort((a, b) => a.area - b.area || b.z - a.z);
    return out.map((x) => x.el);
  }

  function layerPoint(n, e) {
    const b = layerOf(n).getBoundingClientRect();
    const clamp = (v) => Math.max(0, Math.min(1, v));
    return {
      fx: clamp((e.clientX - b.left) / b.width),
      fy: clamp((e.clientY - b.top) / b.height),
      w: b.width, h: b.height,
    };
  }

  /* ---------- ポインターの操作（触れる・クリック・ドラッグ） ---------- */
  function onLayerDown(e, n) {
    if (e.button !== 0 || e.target.closest('.el-tag')) return;
    e.preventDefault();
    const p = layerPoint(n, e);
    drag = {
      slide: n, x0: p.fx, y0: p.fy, x1: p.fx, y1: p.fy,
      cx: e.clientX, cy: e.clientY, moved: false,
    };
    try { layerOf(n).setPointerCapture(e.pointerId); } catch (err) { /* 無視 */ }
  }

  function onLayerMove(e, n) {
    if (drag && drag.slide === n) {
      const p = layerPoint(n, e);
      drag.x1 = p.fx;
      drag.y1 = p.fy;
      if (!drag.moved && Math.hypot(e.clientX - drag.cx, e.clientY - drag.cy) >= DRAG_MIN) {
        drag.moved = true;
        hover = null;
        layerOf(n).classList.add('dragging');
      }
      if (drag.moved) paintSlide(n);
      return;
    }
    const slide = slideByKey(n);
    const p = layerPoint(n, e);
    const el = hitList(slide, p.fx, p.fy, p.w, p.h)[0] || null;
    const prev = hover;
    if ((prev && prev.el) === el && (!prev || prev.slide === n)) return;
    hover = el ? { slide: n, el: el } : null;
    if (prev && prev.slide !== n) paintSlide(prev.slide);
    paintSlide(n);
  }

  function onLayerUp(e, n) {
    if (!drag || drag.slide !== n) return;
    const d = drag;
    drag = null;
    const layer = layerOf(n);
    layer.classList.remove('dragging');
    try { layer.releasePointerCapture(e.pointerId); } catch (err) { /* 無視 */ }
    const p = layerPoint(n, e);
    if (!d.moved) {
      clickAt(n, p);
      return;
    }
    const r = normRect(d);
    if (r.width * p.w < DRAG_MIN || r.height * p.h < DRAG_MIN) {
      paintSlide(n);
      return;
    }
    createRegionDraft(n, r);
  }

  function onLayerCancel(n) {
    drag = null;
    const layer = layerOf(n);
    if (layer) layer.classList.remove('dragging');
    paintSlide(n);
  }

  function onLayerLeave(n) {
    if (drag || !hover || hover.slide !== n) return;
    hover = null;
    paintSlide(n);
  }

  function normRect(d) {
    return {
      x: Math.min(d.x0, d.x1), y: Math.min(d.y0, d.y1),
      width: Math.abs(d.x1 - d.x0), height: Math.abs(d.y1 - d.y0),
    };
  }

  /* その要素に付いている、表示中のコメント（前の稿のものは、今の要素に移せたもの） */
  function commentOnElement(n, elementId) {
    return session.comments.find((c) => {
      if (c.target !== 'element' || !commentShown(c)) return false;
      const at = placeOf(c);
      return at.key === n && !at.lost && at.element_id === elementId;
    }) || null;
  }

  /* クリック。いちばん小さい要素を選ぶ。下書きがその場所の要素を指していれば、
     ひとつ外側の要素に切り替える。コメント済みの要素は、まずそのコメントを開く */
  function clickAt(n, p) {
    const list = hitList(slideByKey(n), p.fx, p.fy, p.w, p.h);
    if (!list.length) {
      if (draft) {
        cancelDraft();
      } else if (activeCid) {
        activeCid = null;
        renderComments();
        applyHighlights();
      }
      return;
    }
    let pick = list[0];
    if (draft && draft.target === 'element' && draft.slide === n) {
      const i = list.findIndex((el) => el.id === draft.element_id);
      if (i >= 0) pick = list[(i + 1) % list.length];
    } else if (!draft) {
      const c = commentOnElement(n, pick.id);
      if (c && activeCid !== c.id) {
        activateComment(c.id, false);
        return;
      }
    }
    createElementDraft(n, pick);
  }

  function onKeyDown(e) {
    // 変換中（IME）の Esc は変換の取り消しなので、下書きは閉じない
    if (e.key !== 'Escape' || e.isComposing) return;
    if (drag) {
      onLayerCancel(drag.slide);
      return;
    }
    if (draft) cancelDraft();
  }

  /* ---------- 切り抜き（AIに渡す画像） ----------
     スライドの画像から、箱（割合）の部分を PNG に切り出す。画像は描画エンジンが
     描いたものなので、切り抜きは表示と必ず一致する */
  async function cropSlide(n, box) {
    const card = cardOf(n);
    const img = card && card.querySelector('.slide-box img');
    if (!img) throw new Error('スライドの画像がありません');
    if (!img.complete || !img.naturalWidth) {
      img.loading = 'eager';
      await img.decode();
    }
    const W = img.naturalWidth;
    const H = img.naturalHeight;
    const sx = Math.max(0, Math.floor(box.x * W));
    const sy = Math.max(0, Math.floor(box.y * H));
    const sw = Math.max(1, Math.min(W - sx, Math.ceil(box.width * W)));
    const sh = Math.max(1, Math.min(H - sy, Math.ceil(box.height * H)));
    let scale = Math.min(1, SHOT_MAX_EDGE / Math.max(sw, sh));
    for (;;) {
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(sw * scale));
      canvas.height = Math.max(1, Math.round(sh * scale));
      canvas.getContext('2d').drawImage(
        img, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
      const url = canvas.toDataURL('image/png');
      // base64 は 4 文字で 3 バイト
      if ((url.length - url.indexOf(',') - 1) * 0.75 <= SHOT_MAX_BYTES || scale < 0.2) {
        return url;
      }
      scale *= 0.75;
    }
  }

  /* 要素の箱（回転していれば回した後の外接矩形）に少し余白を足した、切り抜く範囲 */
  function elementCropBox(slide, el) {
    const b = el.box;
    let w = b[2];
    let h = b[3];
    const cx = b[0] + w / 2;
    const cy = b[1] + h / 2;
    if (el.rot) {
      // 縦横の比が違う割合のままでは回せないので、画像の画素に直してから回す
      const rad = el.rot * Math.PI / 180;
      const pw = w * slide.width;
      const ph = h * slide.height;
      const rw = Math.abs(pw * Math.cos(rad)) + Math.abs(ph * Math.sin(rad));
      const rh = Math.abs(pw * Math.sin(rad)) + Math.abs(ph * Math.cos(rad));
      w = rw / slide.width;
      h = rh / slide.height;
    }
    const padX = Math.max(0.012, 6 / slide.width);
    const padY = padX * slide.width / slide.height;
    const x0 = Math.max(0, cx - w / 2 - padX);
    const y0 = Math.max(0, cy - h / 2 - padY);
    const x1 = Math.min(1, cx + w / 2 + padX);
    const y1 = Math.min(1, cy + h / 2 + padY);
    return { x: x0, y: y0, width: Math.max(x1 - x0, 0.001), height: Math.max(y1 - y0, 0.001) };
  }

  /* ---------- コメント下書き ---------- */
  function newCid() {
    return 'c' + Date.now().toString(36) +
      Math.random().toString(36).slice(2, 6);
  }

  /* 下書きの対象を差し替える。書いた文とコメントのIDは残す（選び直しても文を消さない） */
  function setDraft(next, label, icon) {
    const prevSlide = draft ? draft.slide : null;
    next.cid = draft ? draft.cid : newCid();
    draft = next;
    hover = null;
    showDraft(label, next.shot || null, icon);
    if (prevSlide != null && prevSlide !== next.slide) paintSlide(prevSlide);
    paintSlide(next.slide);
  }

  async function createElementDraft(n, el) {
    const slide = slideByKey(n);
    let shot = null;
    try {
      shot = await cropSlide(n, elementCropBox(slide, el));
    } catch (e) {
      shot = null;  // 切り抜きが無くても、要素の名前と文字でコメントできる
    }
    setDraft({
      target: 'element', slide: n, element_id: el.id,
      box: el.box, rot: el.rot || 0, shot: shot,
    }, slideLabel(slide) + '・' + kindLabel(el) + ': ' + elementLabel(el), 'image');
  }

  async function createRegionDraft(n, r) {
    paintSlide(n);
    let shot;
    try {
      shot = await cropSlide(n, r);
    } catch (e) {
      alert('範囲のスクリーンショットを作れませんでした: ' + (e && e.message ? e.message : e));
      return;
    }
    const round = (v) => Math.round(v * 1e5) / 1e5;
    const region = {
      x: round(r.x), y: round(r.y),
      width: round(Math.min(r.width, 1 - r.x)), height: round(Math.min(r.height, 1 - r.y)),
    };
    setDraft({ target: 'region', slide: n, region: region, shot: shot },
      slideLabel(slideByKey(n)) + '・囲んだ範囲', 'screenshot_region');
  }

  function createSlideDraft(n) {
    const s = slideByKey(n);
    setDraft({ target: 'slide', slide: n },
      slideLabel(s) + '・スライド全体' + (s.title ? ': ' + s.title : ''), 'image');
  }

  /* 下書き欄を開く。shotUrl は AI に渡る切り抜きで、そのまま見せる。既に開いていれば、
     本文と種類を残したまま対象だけを差し替える */
  function showDraft(label, shotUrl, icon) {
    const box = $('#comment-draft');
    const reuse = !box.hidden;
    box.hidden = false;
    const q = $('#draft-quote');
    q.textContent = '';
    q.classList.toggle('shot-quote', !!shotUrl);
    if (shotUrl) {
      const img = document.createElement('img');
      img.src = shotUrl;
      img.alt = '選んだ部分の切り抜き（AIに渡る画像）';
      q.appendChild(img);
    }
    if (icon) q.appendChild(HleIcons.svg(icon));
    q.appendChild(document.createTextNode(label));
    if (!reuse) {
      // 種類は毎回「指摘」から始める（前の下書きの選択を持ち越さない）
      $('#draft-tag').innerHTML = tagSelectHtml('draft-tag', 'issue');
      bindTagSelect($('#draft-tag'));
      $('#draft-text').value = '';
    }
    $('#draft-text').focus();
  }

  async function submitDraft() {
    if (!draft) return;
    const text = $('#draft-text').value.trim();
    if (!text) { $('#draft-text').focus(); return; }
    const entry = slideByKey(draft.slide);
    const body = {
      id: draft.cid, text: text, author: 'human',
      target: draft.target, slide: entry.number, tag: selectedTag('draft-tag'),
    };
    // 消えたスライドへは、最後にあった稿の番号と一緒に送る
    if (entry.ghost) body.deck_revision = entry.revision;
    if (draft.target === 'element') body.element_id = draft.element_id;
    if (draft.target === 'region') body.region = draft.region;
    if (draft.shot) body.screenshot = draft.shot.slice(draft.shot.indexOf(',') + 1);
    try {
      const comment = await api(
        '/api/sessions/' + sid + '/comments', 'POST', body);
      session.comments.push(comment);
      draft = null;
      $('#comment-draft').hidden = true;
      activeCid = comment.id;
      currentSlide = wantedSlide = placeOf(comment).key;
      renderComments();
      applyHighlights();
    } catch (e) {
      alert('コメントの保存に失敗しました: ' + e.message);
    }
  }

  function cancelDraft() {
    const n = draft ? draft.slide : null;
    draft = null;
    $('#comment-draft').hidden = true;
    if (n != null) paintSlide(n);
  }

  /* ---------- 枠の描画 ---------- */
  function boxEl(box, rot, cls) {
    const el = document.createElement('div');
    el.className = 'el-box ' + cls;
    el.style.left = (box[0] * 100) + '%';
    el.style.top = (box[1] * 100) + '%';
    el.style.width = (box[2] * 100) + '%';
    el.style.height = (box[3] * 100) + '%';
    if (rot) el.style.transform = 'rotate(' + rot + 'deg)';
    return el;
  }

  function tagEl(c, n, stale) {
    const tag = document.createElement('button');
    tag.className = 'el-tag' + (c.id === activeCid ? ' active' : '') + (stale ? ' stale' : '');
    tag.textContent = 'C' + n + (stale ? '・第' + (c.revision + 1) + '稿' : '');
    tag.title = 'クリックでコメントを開く';
    tag.addEventListener('pointerdown', (e) => e.stopPropagation());
    tag.addEventListener('click', () => activateComment(c.id, false));
    return tag;
  }

  /* コメントが指す箱 [x, y, 幅, 高さ] と回転（スライド全体へのコメントは null） */
  function commentBox(c) {
    if (c.target === 'region' && c.region) {
      return { box: [c.region.x, c.region.y, c.region.width, c.region.height], rot: 0 };
    }
    if (c.target === 'element' && c.element && Array.isArray(c.element.box)) {
      return { box: c.element.box, rot: c.element.rot || 0 };
    }
    return null;
  }

  /* 1枚のスライドの層（コメントの枠・下書き・触れている要素・囲みかけの矩形）を描き直す */
  function paintSlide(n) {
    const card = cardOf(n);
    if (!card) return;
    const layer = card.querySelector('.slide-layer');
    const tags = card.querySelector('.slide-tags');
    layer.textContent = '';
    tags.textContent = '';
    const cur = session.revisions.length - 1;
    let slideActive = false;
    session.comments.forEach((c, i) => {
      const at = placeOf(c);
      if (at.key !== n || !commentShown(c)) return;
      // 前の稿のコメントは、今の稿の位置へ移したもの（サーバーの deck_map）。
      // 見た目と番号で前の稿のものだと分かるようにする。スライドが作り直されて
      // 位置を移せなかったもの（lost）は枠を出さず、見出しの番号だけにする
      const stale = typeof c.revision === 'number' && c.revision < cur;
      if (!at.box) {
        const tag = tagEl(c, i + 1, stale);
        if (at.lost) {
          tag.classList.add('lost');
          tag.title = 'スライドが作り直されたため、枠は出していません（クリックでコメントを開く）';
        }
        tags.appendChild(tag);
        if (c.id === activeCid) slideActive = true;
        return;
      }
      const el = boxEl(at.box, at.rot || 0,
        'cmt' + (c.target === 'region' ? ' region' : '') +
        (c.id === activeCid ? ' active' : '') + (stale ? ' stale' : ''));
      el.dataset.cid = c.id;
      const tag = tagEl(c, i + 1, stale);
      if (at.box[1] < 0.04) tag.classList.add('inside');
      el.appendChild(tag);
      layer.appendChild(el);
    });
    card.classList.toggle('active', slideActive);
    const mine = draft && draft.slide === n ? draft : null;
    card.classList.toggle('draft', !!mine && mine.target === 'slide');
    if (mine && mine.target === 'element') {
      layer.appendChild(boxEl(mine.box, mine.rot, 'draft'));
    } else if (mine && mine.target === 'region') {
      const r = mine.region;
      layer.appendChild(boxEl([r.x, r.y, r.width, r.height], 0, 'draft region'));
    }
    if (drag && drag.slide === n && drag.moved) {
      const r = normRect(drag);
      layer.appendChild(boxEl([r.x, r.y, r.width, r.height], 0, 'draft region'));
    } else if (hover && hover.slide === n) {
      const el = boxEl(hover.el.box, hover.el.rot || 0, 'hover');
      const chip = document.createElement('span');
      chip.className = 'el-chip' + (hover.el.box[1] < 0.05 ? ' below' : '');
      chip.textContent = kindLabel(hover.el) + ': ' + elementLabel(hover.el);
      el.appendChild(chip);
      layer.appendChild(el);
    }
  }

  /* 全スライドの枠と、左の一覧のコメント数を描き直す（html-review.js の同名の関数に当たる） */
  function applyHighlights() {
    const counts = {};
    session.comments.forEach((c) => {
      if (!commentShown(c) || c.slide == null) return;
      const key = placeOf(c).key;
      counts[key] = (counts[key] || 0) + 1;
    });
    allSlides.forEach((s) => paintSlide(s.key));
    document.querySelectorAll('.thumb').forEach((t) => {
      const badge = t.querySelector('.thumb-count');
      const k = counts[t.dataset.slide] || 0;
      badge.hidden = !k;
      badge.textContent = k;
    });
  }

  function authorLabel(a) {
    return a === 'ai' ? '<span class="who ai">AI</span>'
      : '<span class="who human">あなた</span>';
  }

  /* ---------- コメントの絞り込み（著者別。app.jsと同じ考え方） ----------
     「すべて / 人間 / AI」で絞る。判定はトップレベルコメントの著者
     （未指定=human）で、スレッド丸ごと（返信を含む）出し入れする。
     隠れたコメントは本文のハイライト（text の Highlight、画像・図の枠、
     範囲の枠）も描かない。ロードのたびに「すべて」に戻る */
  function initCommentFilter() {
    commentFilter = 'all';
    document.querySelectorAll('input[name="comment-filter"]').forEach((r) => {
      r.checked = r.value === 'all';
      r.addEventListener('change', () => {
        if (!r.checked) return;
        commentFilter = r.value;
        renderComments();
        applyHighlights();
      });
    });
  }

  /* トップレベルの著者（未指定=human）がフィルタに合うか */
  function commentVisible(c) {
    if (commentFilter === 'all') return true;
    const author = c && c.author === 'ai' ? 'ai' : 'human';
    return author === commentFilter;
  }

  /* ---------- コメントの解決（完了済み。app.jsと同じ） ----------
     人間はカードのボタンで、AIは MCP の resolve_comment で、同じ扱いの
     「解決済み」を付ける。解決済みは一覧から外し、ページのハイライト・
     画像や図の枠・範囲の枠も描かない */
  function isResolved(c) {
    return !!(c && c.resolved_at);
  }

  /* 一覧に出し、ページにハイライトや枠を描くコメントか */
  function commentShown(c) {
    return !isResolved(c) && commentVisible(c);
  }

  async function resolveComment(cid, resolved) {
    try {
      const updated = await api('/api/sessions/' + sid + '/comments/' +
        cid + '/resolve', 'POST', { resolved: resolved });
      const i = session.comments.findIndex((x) => x.id === cid);
      // 未解決に戻すとサーバーは resolved_* のキーを消すので、置き換える
      if (i >= 0) session.comments[i] = updated;
      if (resolved && activeCid === cid) activeCid = null;
      if (editing && editing.cid === cid) editing = null;
      renderComments();
      applyHighlights();
    } catch (e) {
      alert((resolved ? '解決済みにできませんでした: ' : '未解決に戻せませんでした: ') +
        e.message);
    }
  }

  /* ---------- コメント一覧の区分（app.jsと同じ） ----------
     未解決のコメントを、今の稿へのもの（この稿）と前の稿へのもの（過去の稿）に
     分け、解決済みはそのどちらとも別の区分にまとめる。解決済みは既定で
     畳んでおき、見出しのボタンで開く。区分が「この稿」だけなら見出しを出さない */
  const GROUP_LABELS = { current: 'この稿', past: '過去の稿', resolved: '解決済み' };
  let resolvedOpen = false;

  function commentGroup(c) {
    if (isResolved(c)) return 'resolved';
    const cur = session.revisions.length - 1;
    return typeof c.revision === 'number' && c.revision < cur ? 'past' : 'current';
  }

  function groupToggleHtml() {
    const label = resolvedOpen ? '解決済みのコメントを隠す' : '解決済みのコメントを表示';
    return '<button class="icon-btn" data-group-toggle="resolved" title="' + label +
      '" aria-label="' + label + '" aria-expanded="' + resolvedOpen + '">' +
      HleIcons.html(resolvedOpen ? 'expand_less' : 'expand_more') + '</button>';
  }

  function groupsHtml(items, card, resolvedCard) {
    const groups = { current: [], past: [], resolved: [] };
    items.forEach((x) => groups[commentGroup(x.c)].push(x));
    const headed = groups.past.length > 0 || groups.resolved.length > 0;
    let html = groups.current.length || groups.past.length ? ''
      : '<div class="empty-note">未解決のコメントはありません。</div>';
    ['current', 'past', 'resolved'].forEach((name) => {
      const arr = groups[name];
      if (!arr.length) return;
      const isRes = name === 'resolved';
      const head = headed
        ? '<h3 class="cmt-group-head"><span class="cmt-group-title">' +
          GROUP_LABELS[name] + '</span><span class="cmt-group-count">' + arr.length +
          '</span>' + (isRes ? groupToggleHtml() : '') + '</h3>'
        : '';
      const cards = isRes && !resolvedOpen ? ''
        : arr.map((x) => (isRes ? resolvedCard : card)(x.c, x.n)).join('');
      html += '<section class="cmt-group" data-group="' + name + '">' + head +
        cards + '</section>';
    });
    return html;
  }

  function resolvedCardBody(c) {
    const who = c.resolved_by === 'ai' ? 'AI' : 'あなた';
    const replies = (c.replies || []).map((r) =>
      '<div class="reply">' + authorLabel(r.author) +
      '<span class="when">' + esc(fmtDate(r.created_at)) + '</span>' +
      '<div class="body">' + esc(r.text) + '</div></div>').join('');
    return tagBadge(c) + authorLabel(c.author) +
      '<span class="when">' + esc(fmtDate(c.created_at)) + '</span>' +
      '<div class="resolved-note"><span class="inline-ico">' +
      HleIcons.html('check_circle') + '</span>' + who + 'が解決（' +
      esc(fmtDate(c.resolved_at)) + '）</div>' +
      '<div class="body">' + esc(c.text) + '</div>' + replies +
      '<div class="card-actions"><button class="icon-btn" data-reopen="' +
      esc(c.id) + '" title="未解決に戻す: 一覧に戻す（AIにも伝わる）" ' +
      'aria-label="未解決に戻す">' + HleIcons.html('remove_done') + '</button></div>';
  }

  /* ---------- コメントの種類（指摘・質問。app.jsと同じ） ----------
     指摘は本文を直してほしいもの、質問は答えてほしいだけのもの */
  const TAG_LABELS = { issue: '指摘', question: '質問' };
  const TAG_HINTS = {
    issue: 'AIはこの指摘を踏まえて本文を直します',
    question: 'AIは返信で答えるだけで、本文は直しません',
  };

  function tagOf(c) {
    return c && c.tag === 'question' ? 'question' : 'issue';
  }

  function tagBadge(c) {
    const t = tagOf(c);
    return '<span class="tag-badge ' + t + '" title="' + esc(TAG_HINTS[t]) +
      '">' + TAG_LABELS[t] + '</span>';
  }

  function tagSelectHtml(name, current) {
    const cur = current === 'question' ? 'question' : 'issue';
    const opts = ['issue', 'question'].map((t) =>
      '<label class="' + t + '"><input type="radio" name="' + name +
      '" value="' + t + '"' + (t === cur ? ' checked' : '') + '>' +
      TAG_LABELS[t] + '</label>').join('');
    return '<div class="tag-field"><div class="tag-select" role="radiogroup" ' +
      'aria-label="コメントの種類">' + opts + '</div>' +
      '<div class="tag-hint">' + esc(TAG_HINTS[cur]) + '</div></div>';
  }

  function bindTagSelect(root) {
    root.querySelectorAll('.tag-field input[type="radio"]').forEach((r) => {
      r.addEventListener('change', () => {
        const hint = r.closest('.tag-field').querySelector('.tag-hint');
        if (hint) hint.textContent = TAG_HINTS[r.value] || '';
      });
    });
  }

  function selectedTag(name) {
    const r = document.querySelector('input[name="' + name + '"]:checked');
    return r && r.value === 'question' ? 'question' : 'issue';
  }

  /* ---------- コメント/返信の編集・削除（app.jsと同じキー方式） ---------- */
  function targetKey(cid, rid) {
    return esc(cid) + (rid ? '|' + esc(rid) : '');
  }

  function parseKey(key) {
    const parts = String(key).split('|');
    return { cid: parts[0], rid: parts[1] || null };
  }

  function isEditing(cid, rid) {
    return !!editing && editing.cid === cid &&
      (editing.rid || null) === (rid || null);
  }

  function editedMark(o) {
    return o.updated_at ? '<span class="when">（編集済み）</span>' : '';
  }

  /* 編集フォーム。種類（指摘・質問）はコメント本体にだけあり、返信には無い */
  function editFormHtml(cid, rid, text, tag) {
    const key = targetKey(cid, rid);
    return (rid ? '' : tagSelectHtml('edit-tag', tag)) +
      '<textarea class="edit-text" rows="3" data-edit-input="' + key +
      '">' + esc(text) + '</textarea>' +
      '<div class="card-actions edit-actions">' +
      '<button class="icon-btn primary" data-edit-save="' + key + '" title="保存" ' +
      'aria-label="保存">' + HleIcons.html('check') + '</button>' +
      '<button class="icon-btn" data-edit-cancel="1" title="キャンセル" ' +
      'aria-label="キャンセル">' + HleIcons.html('close') + '</button></div>';
  }

  /* スレッドを解決済みにするボタン（コメント本体にだけ付け、返信には無い） */
  function resolveBtnHtml(cid) {
    return '<button class="icon-btn" data-resolve="' + esc(cid) + '" ' +
      'title="解決済みにする: 一覧から外す（AIにも完了として伝わる）" ' +
      'aria-label="解決済みにする">' + HleIcons.html('check_circle') + '</button>';
  }

  function bodyHtml(cid, rid, o) {
    if (isEditing(cid, rid)) return editFormHtml(cid, rid, o.text, tagOf(o));
    const key = targetKey(cid, rid);
    return HleFold.body(key, o.text) +
      '<div class="card-actions">' + HleFold.toggle(key, o.text) +
      (rid ? '' : resolveBtnHtml(cid)) +
      '<button class="icon-btn" data-edit="' + key + '" title="編集" aria-label="編集">' +
      HleIcons.html('edit') + '</button>' +
      '<button class="icon-btn danger" data-del="' + key + '" title="削除" ' +
      'aria-label="削除">' + HleIcons.html('delete') + '</button></div>';
  }

  /* 返信欄（app.jsと同じ）。書いた分だけ伸ばすのはCSSが受け持つ */
  function replyRowHtml(cid) {
    return '<div class="reply-row"><textarea rows="1" placeholder="返信を入力" ' +
      'title="Enterで送信、Shift+Enterで改行" data-reply="' + esc(cid) +
      '"></textarea><button class="icon-btn primary" data-send="' + esc(cid) +
      '" title="送信（Enter）" aria-label="送信">' + HleIcons.html('send') +
      '</button></div>';
  }

  /* Enter で送信、Shift+Enter で改行。IMEの確定のEnterでは送らない */
  function isSendKey(e) {
    return e.key === 'Enter' && !e.shiftKey && !e.isComposing &&
      e.keyCode !== 229;
  }

  /* 古い稿に付けたコメントは今のページでは文が書き換わっていることがある。
     どの稿への指摘（質問）かを添え、飛んだ先が近傍になり得ることを伝える */
  function revNote(c) {
    const cur = session.revisions.length - 1;
    if (typeof c.revision !== 'number' || c.revision >= cur) return '';
    // 番号が変わったスライドは、付けたときの番号を添える。位置を移せなかった
    // （スライドが作り直された）ものは、枠を出していないことを添える
    const at = placeOf(c);
    return '<span class="rev-note">第' + (c.revision + 1) + '稿の' +
      (at.moved ? 'S' + esc(c.slide) + 'への' : '') + TAG_LABELS[tagOf(c)] +
      (at.lost ? '・作り直されたため枠なし' : '') + '</span>';
  }

  /* カード先頭の引用。どのスライドか（S3）を添え、切り抜きがあればその縮小を見せる */
  function cardQuoteHtml(c, n) {
    const at = placeOf(c);
    const entry = slideByKey(at.key);
    const where = esc(entry ? slideLabel(entry) : 'S' + at.slide);
    let what;
    if (c.target === 'region') {
      what = '<span class="inline-ico">' + HleIcons.html('screenshot_region') + '</span>' +
        esc(c.quote || '囲んだ範囲');
    } else if (c.target === 'element') {
      what = esc(c.quote || (c.element && c.element.kind) || '要素');
    } else {
      what = 'スライド全体' + (c.quote ? ': ' + esc(c.quote) : '');
    }
    const label = 'C' + n + ': ' + where + '・' + what;
    if (c.image) {
      const url = '/api/sessions/' + encodeURIComponent(sid) + '/files/' +
        encodeURIComponent(c.image);
      return '<div class="quote img-quote" title="クリックでスライドの位置へ">' +
        '<img src="' + esc(url) + '" alt=""><span>' + label + '</span>' +
        revNote(c) + '</div>';
    }
    return '<div class="quote" title="クリックでスライドの位置へ">' + revNote(c) +
      label + '</div>';
  }

  /* 未解決のコメントのカード */
  function cardHtml(c, n) {
    const replies = (c.replies || []).map((r) =>
      '<div class="reply">' + authorLabel(r.author) +
      '<span class="when">' + esc(fmtDate(r.created_at)) + '</span>' +
      editedMark(r) + bodyHtml(c.id, r.id, r) + '</div>'
    ).join('');
    return '<div class="comment-card' +
      (c.id === activeCid ? ' active' : '') +
      '" data-cid="' + esc(c.id) + '">' +
      cardQuoteHtml(c, n) +
      // 編集中は選択欄が種類を示すので、保存済みの種類のバッジは出さない
      (isEditing(c.id, null) ? '' : tagBadge(c)) + authorLabel(c.author) +
      '<span class="when">' + esc(fmtDate(c.created_at)) + '</span>' +
      editedMark(c) + bodyHtml(c.id, null, c) +
      replies + replyRowHtml(c.id) +
      '</div>';
  }

  /* 解決済みのコメントのカード（app.jsと同じ）。読むだけにして、返信・編集・
     削除の操作は出さない。押すとページの場所へ飛ぶ */
  function resolvedCardHtml(c, n) {
    return '<div class="comment-card resolved' +
      (c.id === activeCid ? ' active' : '') +
      '" data-cid="' + esc(c.id) + '">' +
      cardQuoteHtml(c, n) + resolvedCardBody(c) + '</div>';
  }

  function renderComments() {
    const list = $('#comment-list');
    // 見送っていた入れ替えは、書きかけの欄が無くなった時点で行う
    if (wantedSlide != null && wantedSlide !== currentSlide && !editing &&
        !sidebarBusy()) currentSlide = wantedSlide;
    renderSlideHead();
    // 番号は全コメントの通し番号を保ち、絞り込みで隠すものだけ描かない
    // （解決しても、残ったカードの番号は変わらない）
    const mine = session.comments
      .map((c, i) => ({ c: c, n: i + 1 }))
      .filter((x) => onShownSlide(x.c));
    if (!mine.length) {
      list.innerHTML = '<div class="empty-note">' +
        (session.comments.length ? 'このスライドにコメントはありません。'
          : 'コメントはまだありません。') + '</div>';
      return;
    }
    const visible = mine.filter((x) => commentVisible(x.c));
    if (!visible.length) {
      list.innerHTML = '<div class="empty-note">この絞り込みに合う' +
        'コメントはありません。</div>';
      return;
    }
    list.innerHTML = groupsHtml(visible, cardHtml, resolvedCardHtml);
    HleFold.bind(list);
    bindTagSelect(list);
    list.querySelectorAll('button[data-reopen]').forEach((btn) => {
      btn.addEventListener('click', () => resolveComment(btn.dataset.reopen, false));
    });
    list.querySelectorAll('button[data-group-toggle]').forEach((btn) => {
      btn.addEventListener('click', () => {
        resolvedOpen = !resolvedOpen;
        renderComments();
      });
    });
    list.querySelectorAll('.comment-card').forEach((card) => {
      card.addEventListener('click', (e) => {
        // 種類の選択（label）を押してもページへは飛ばない
        if (e.target.closest('input,button,textarea,label')) return;
        activateComment(card.dataset.cid, true);
      });
    });
    list.querySelectorAll('button[data-send]').forEach((btn) => {
      btn.addEventListener('click', () => sendReply(btn.dataset.send));
    });
    list.querySelectorAll('textarea[data-reply]').forEach((ta) => {
      ta.addEventListener('keydown', (e) => {
        if (isSendKey(e)) {
          e.preventDefault();
          sendReply(ta.dataset.reply);
        }
      });
    });
    list.querySelectorAll('button[data-resolve]').forEach((btn) => {
      btn.addEventListener('click', () => resolveComment(btn.dataset.resolve, true));
    });
    list.querySelectorAll('button[data-edit]').forEach((btn) => {
      btn.addEventListener('click', () => startEdit(btn.dataset.edit));
    });
    list.querySelectorAll('button[data-del]').forEach((btn) => {
      btn.addEventListener('click', () => removeTarget(btn.dataset.del));
    });
    list.querySelectorAll('button[data-edit-save]').forEach((btn) => {
      btn.addEventListener('click', () => saveEdit(btn.dataset.editSave));
    });
    list.querySelectorAll('button[data-edit-cancel]').forEach((btn) => {
      btn.addEventListener('click', () => { editing = null; renderComments(); });
    });
  }

  function startEdit(key) {
    editing = parseKey(key);
    renderComments();
    const ta = document.querySelector('textarea[data-edit-input]');
    if (ta) {
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
      // 高さの上限を超える長文は欄の中でスクロールするので、末尾を見せる
      ta.scrollTop = ta.scrollHeight;
    }
  }

  async function saveEdit(key) {
    const t = parseKey(key);
    const ta = document.querySelector('textarea[data-edit-input]');
    const text = ta ? (ta.value || '').trim() : '';
    if (!text) {
      alert('本文を空にはできません。消す場合は「削除」を押してください');
      return;
    }
    const base = '/api/sessions/' + sid + '/comments/' + t.cid;
    const path = t.rid ? base + '/replies/' + t.rid + '/update' : base + '/update';
    const body = { text: text };
    if (!t.rid) body.tag = selectedTag('edit-tag');
    try {
      const updated = await api(path, 'POST', body);
      const c = session.comments.find((x) => x.id === t.cid);
      if (c && t.rid) {
        const r = (c.replies || []).find((x) => x.id === t.rid);
        if (r) Object.assign(r, updated);
      } else if (c) {
        // 指摘に戻すとサーバーは tag キーを消すので、合成せずに置き換える
        session.comments[session.comments.indexOf(c)] = updated;
      }
      editing = null;
      renderComments();
    } catch (e) {
      alert('保存に失敗しました: ' + e.message);
    }
  }

  async function removeTarget(key) {
    const t = parseKey(key);
    const label = t.rid ? 'この返信' : 'このコメント（返信も含む）';
    if (!window.confirm(label + 'を削除します。よろしいですか？')) return;
    const base = '/api/sessions/' + sid + '/comments/' + t.cid;
    const path = t.rid ? base + '/replies/' + t.rid + '/delete' : base + '/delete';
    try {
      await api(path, 'POST', {});
      const c = session.comments.find((x) => x.id === t.cid);
      if (t.rid) {
        if (c) c.replies = (c.replies || []).filter((x) => x.id !== t.rid);
      } else {
        session.comments = session.comments.filter((x) => x.id !== t.cid);
        if (activeCid === t.cid) activeCid = null;
      }
      if (editing && editing.cid === t.cid) editing = null;
      renderComments();
      applyHighlights();
    } catch (e) {
      alert('削除に失敗しました: ' + e.message);
    }
  }

  async function sendReply(cid) {
    const ta = document.querySelector('textarea[data-reply="' + cid + '"]');
    const text = (ta.value || '').trim();
    if (!text) return;
    try {
      const reply = await api(
        '/api/sessions/' + sid + '/comments/' + cid + '/replies', 'POST',
        { text: text, author: 'human' });
      const c = session.comments.find((x) => x.id === cid);
      if (c) (c.replies = c.replies || []).push(reply);
      activeCid = cid;
      renderComments();
    } catch (e) {
      alert('返信に失敗しました: ' + e.message);
    }
  }

  function activateComment(cid, scrollStage) {
    activeCid = cid;
    const c = session.comments.find((x) => x.id === cid);
    const key = c ? placeOf(c).key : null;
    if (c && slideByKey(key) && key !== currentSlide) {
      wantedSlide = key;
      if (!editing && !sidebarBusy()) {
        currentSlide = key;
        renderComments();
      }
    }
    document.querySelectorAll('.comment-card').forEach((card) =>
      card.classList.toggle('active', card.dataset.cid === cid));
    applyHighlights();
    if (!scrollStage) {
      const card = document.querySelector(
        '.comment-card[data-cid="' + cid + '"]');
      if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      return;
    }
    jumpToComment(cid);
  }

  /* コメントの場所（枠。無ければそのスライド）へスクロールする */
  function jumpToComment(cid) {
    const c = session.comments.find((x) => x.id === cid);
    if (!c) return;
    const card = cardOf(placeOf(c).key);
    if (!card) {
      toast('スライド ' + c.slide + ' は今の稿にありません');
      return;
    }
    const box = card.querySelector('.el-box[data-cid="' + cid + '"]');
    (box || card).scrollIntoView({ behavior: 'smooth', block: box ? 'center' : 'start' });
  }

  let toastTimer = null;
  function toast(msg) {
    const el = $('#toast');
    if (!el) return;
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 2500);
  }

  /* ---------- ポーリング（AI返信・新リビジョン検知） ---------- */
  function sidebarBusy() {
    const el = document.activeElement;
    return el && ($('#sidebar').contains(el)) &&
      (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') &&
      (el.value || '').length > 0;
  }

  async function pollRemote() {
    if (!session) return;
    let remote;
    try {
      remote = await api('/api/sessions/' + sid);
    } catch (e) { return; }
    if (remote.revisions.length !== session.revisions.length) {
      location.reload();
      return;
    }
    if (remote.status !== session.status) {
      session.status = remote.status;
      renderMeta();
    }
    const localC = JSON.stringify(session.comments);
    // 編集中(editing)や下書き中は再描画するとフォームが消えるので見送る
    if (JSON.stringify(remote.comments) !== localC && !sidebarBusy() &&
        !draft && !editing) {
      session.comments = remote.comments;
      renderComments();
      applyHighlights();
    }
  }

  async function completeReview() {
    try {
      await api('/api/sessions/' + sid + '/status', 'POST',
        { status: 'reviewed' });
      session.status = 'reviewed';
      renderMeta();
    } catch (e) {
      alert('完了処理に失敗しました: ' + e.message);
    }
  }

  const m = location.pathname.match(/^\/session\/([A-Za-z0-9_-]+)$/);
  if (m) init(m[1]);
})();
