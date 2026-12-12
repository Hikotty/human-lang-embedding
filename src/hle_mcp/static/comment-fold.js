/* コメントと返信の本文の折りたたみ（校正画面・HTMLレビュー・スライドレビューで共通）。
 *
 * 本文が設定の文字数（管理画面で決める。サーバーが <html data-fold-chars> に
 * 書いて返す）を超えたら、カードには先頭だけを見せ、残りはボタンで開く。
 * 長いコメントや AI の長い返信でカードの大きさがばらつき、一覧が追いにくく
 * なるのを防ぐ。0 は折りたたまない。
 *
 * 一覧はポーリングや操作のたびに描き直すので、開いた本文は鍵（コメントIDと
 * 返信ID）で覚えておき、描き直しても開いたままにする。
 *
 *   HleFold.body(key, text)   … 本文の <div class="body"> の HTML
 *   HleFold.toggle(key, text) … 開閉のボタンの HTML（折りたたまない本文は空文字）
 *   HleFold.bind(root)        … root の中の開閉のボタンに動きを付ける
 */
(function () {
  'use strict';

  const expanded = new Set();

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function limit() {
    const v = parseInt(document.documentElement.dataset.foldChars || '', 10);
    return Number.isFinite(v) && v > 0 ? v : 0;
  }

  /* 折りたたむなら先頭の文字列を、折りたたまないなら null を返す。
     文字数はサロゲートペアを 1 字として数える */
  function shortText(text) {
    const n = limit();
    const chars = Array.from(String(text || ''));
    if (!n || chars.length <= n) return null;
    return chars.slice(0, n).join('').replace(/\s+$/, '');
  }

  /* 描いた本文（鍵 → 先頭と全文）。開閉のときに書き替える */
  const texts = new Map();

  function body(key, text) {
    const short = shortText(text);
    if (short === null) return '<div class="body">' + esc(text) + '</div>';
    texts.set(key, { short: short + '…', full: String(text) });
    const open = expanded.has(key);
    return '<div class="body foldable' + (open ? ' open' : '') +
      '" data-fold="' + esc(key) + '">' + esc(open ? text : short + '…') + '</div>';
  }

  function label(open) {
    return open ? '折りたたむ' : '全文を表示';
  }

  function toggle(key, text) {
    if (shortText(text) === null) return '';
    const open = expanded.has(key);
    return '<button class="icon-btn fold-toggle" data-fold-toggle="' + esc(key) +
      '" aria-expanded="' + open + '" title="' + label(open) + '" aria-label="' +
      label(open) + '">' + window.HleIcons.html(open ? 'expand_less' : 'expand_more') +
      '</button>';
  }

  function bind(root) {
    root.querySelectorAll('button[data-fold-toggle]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const key = btn.dataset.foldToggle;
        const open = !expanded.has(key);
        if (open) expanded.add(key); else expanded.delete(key);
        const t = texts.get(key);
        root.querySelectorAll('.body[data-fold]').forEach((b) => {
          if (b.dataset.fold !== key) return;
          b.classList.toggle('open', open);
          if (t) b.textContent = open ? t.full : t.short;
        });
        btn.setAttribute('aria-expanded', String(open));
        btn.title = label(open);
        btn.setAttribute('aria-label', label(open));
        window.HleIcons.set(btn, open ? 'expand_less' : 'expand_more');
      });
    });
  }

  window.HleFold = { body: body, toggle: toggle, bind: bind };
})();
