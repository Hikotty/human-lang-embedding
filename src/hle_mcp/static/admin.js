/* admin.js — 全セッションの校正結果を閲覧する管理画面 */
(function () {
  'use strict';

  const $ = (sel) => document.querySelector(sel);
  const openDetails = new Set(); // 再描画をまたいで展開状態を保持

  async function api(path) {
    const res = await fetch(path);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    return data;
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

  function fmtDate(iso) {
    return (iso || '').replace('T', ' ')
      .replace(/\.\d+/, '').replace(/([+-]\d{2}:\d{2}|Z)$/, '');
  }

  /* 注釈テキスト（【削除:】等のマーカー）をHTML表示に変換する。
     本文由来の記号は \【 のようにエスケープされているので、マーカー展開の前に
     退避し、展開後に生の記号へ戻す（誤展開の防止）。 */
  const _ESCAPED = [
    ['\\\\\\\\', '\u0011', '\\'],
    ['\\\\【', '\u0012', '【'],
    ['\\\\】', '\u0013', '】'],
    ['\\\\〖', '\u0014', '〖'],
    ['\\\\〗', '\u0015', '〗'],
  ];

  function renderAnnotated(text) {
    let html = esc(text);
    _ESCAPED.forEach(([pattern, holder]) => {
      html = html.replace(new RegExp(pattern, 'g'), holder);
    });
    html = html
      .replace(/【削除:([\s\S]*?)】/g, '<del>$1</del>')
      .replace(/【追加:([\s\S]*?)】/g, '<ins>$1</ins>')
      .replace(/【改行追加】/g, '<span class="nl-badge">改行追加</span>')
      .replace(/【改行削除】/g, '<span class="nl-badge">改行削除</span>')
      .replace(/【(画像|動画|音声)削除:([^】]*)】/g,
        '<span class="img-badge">$1削除: $2</span>')
      .replace(/【(画像|動画|音声)追加:([^】]*)】/g,
        '<span class="img-badge">$1追加: $2</span>')
      .replace(/〖C(\d+)〗/g,
        '<span class="cmt-label">C$1[</span><span class="cmt-mark">')
      .replace(/〖\/C(\d+)〗/g,
        '</span><span class="cmt-label">]C$1</span>');
    _ESCAPED.forEach(([, holder, literal]) => {
      html = html.split(holder).join(literal);
    });
    return html;
  }

  /* コメントの種類。指摘は修正稿に反映され、質問は返信で答えるだけになる */
  function tagBadge(c) {
    return c.tag === 'question'
      ? '<span class="tag-badge question">質問</span>'
      : '<span class="tag-badge issue">指摘</span>';
  }

  /* 範囲コメント（HTMLレビューでドラッグで囲んだ範囲）は、AIに渡した
     スクリーンショットを添えて表示する */
  function quoteHtml(c, sid) {
    // スライドレビューのコメントは、どのスライドか（S3）を先頭に添える
    const where = c.slide != null ? 'S' + esc(c.slide) + '・' : '';
    if (c.target === 'slide') {
      return where + 'スライド全体' + (c.quote ? '「' + esc(c.quote) + '」' : '');
    }
    if (c.target !== 'region' && !(c.target === 'element' && c.image)) {
      return where + '「' + esc(c.quote) + '」';
    }
    const url = '/api/sessions/' + encodeURIComponent(sid) + '/files/' +
      encodeURIComponent(c.image || '');
    const head = c.target === 'region'
      ? '<span class="inline-ico">' + HleIcons.html('screenshot_region') + '</span>' +
        where + '範囲「' + esc(c.quote || '文字なし') + '」'
      : where + '「' + esc(c.quote) + '」';
    return head +
      (c.image ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' +
        '<img class="region-thumb" src="' + esc(url) +
        '" alt="範囲のスクリーンショット"></a>' : '');
  }

  function renderComments(comments, sid) {
    if (!comments || !comments.length) {
      return '<div class="meta">コメントはありません</div>';
    }
    return comments.map((c, i) => {
      const who = c.author === 'ai'
        ? '<span class="who ai">AI</span>'
        : '<span class="who">人間</span>';
      const replies = (c.replies || []).map((r) => {
        const rwho = r.author === 'ai'
          ? '<span class="who ai">AI</span>'
          : '<span class="who">人間</span>';
        return '<div class="reply">' + rwho + esc(r.text) + '</div>';
      }).join('');
      return '<div class="admin-comment">' +
        '<div><b>C' + (c.number || i + 1) + '</b> ' + tagBadge(c) +
        quoteHtml(c, sid) + '</div><div>' + who + esc(c.text) + '</div>' +
        replies + '</div>';
    }).join('');
  }

  /* 解決済みのコメント。未解決のコメントとは別に、返信を除いて短く並べる */
  function renderResolved(resolved, sid) {
    if (!resolved || !resolved.length) return '';
    return '<h4>解決済みのコメント (' + resolved.length + ')</h4>' +
      resolved.map((c) => {
        const who = c.author === 'ai'
          ? '<span class="who ai">AI</span>'
          : '<span class="who">人間</span>';
        const by = c.resolved_by === 'ai' ? 'AI' : '人間';
        return '<div class="admin-comment resolved">' +
          '<div><b>C' + esc(c.number || '-') + '</b> ' + tagBadge(c) +
          quoteHtml(c, sid) + '</div><div>' + who + esc(c.text) + '</div>' +
          '<div class="meta">' + by + 'が解決（' + esc(fmtDate(c.resolved_at)) +
          '）' + (c.reply_count ? '　返信' + c.reply_count + '件' : '') +
          '</div></div>';
      }).join('');
  }

  function renderRevisions(detail) {
    return detail.revisions.map((rev, i) => {
      const isLast = i === detail.revisions.length - 1;
      let inner = '';
      if (rev.feedback_summary) {
        inner = '<div class="annotated">' +
          renderAnnotated(rev.feedback_summary.annotated_text) + '</div>';
      } else if (!isLast) {
        inner = '<div class="annotated">' + esc(rev.base_text) +
          '</div><div class="meta">（このリビジョンへの編集はありません）</div>';
      }
      return inner
        ? '<div class="rev-block"><div class="rev-title">第' + (i + 1) +
          '稿への校正</div>' + inner + '</div>'
        : '';
    }).join('');
  }

  async function renderDetail(container, sid) {
    container.innerHTML = '<div class="meta">読み込み中…</div>';
    try {
      const [session, fb] = await Promise.all([
        api('/api/sessions/' + sid),
        api('/api/sessions/' + sid + '/feedback'),
      ]);
      if (fb.mode === 'html' || fb.mode === 'slides') {
        // HTMLレビューとスライドレビューは本文編集がないため、コメントだけを表示する
        container.innerHTML =
          '<div class="meta">' + (fb.mode === 'slides' ? 'スライドレビュー' : 'HTMLレビュー') +
          '（第' + (fb.revision_index + 1) +
          '稿）' + (fb.source_path ? '　' + esc(fb.source_path) : '') +
          '</div>' +
          '<h4>コメント (' + fb.comments.length + ')</h4>' +
          renderComments(fb.comments, sid) +
          renderResolved(fb.resolved_comments, sid);
        return;
      }
      const past = renderRevisions(session);
      container.innerHTML =
        (past ? '<h4>過去リビジョンの校正（差分要約）</h4>' + past : '') +
        '<h4>現在の校正内容（第' + (fb.revision_index + 1) + '稿）</h4>' +
        '<div class="annotated">' + renderAnnotated(fb.annotated_text) +
        '</div>' +
        '<h4>校正反映後のテキスト</h4>' +
        '<div class="annotated">' + esc(fb.result_text) + '</div>' +
        '<h4>コメント (' + fb.comments.length + ')</h4>' +
        renderComments(fb.comments, sid) +
        renderResolved(fb.resolved_comments, sid);
    } catch (e) {
      container.innerHTML =
        '<div class="meta">読み込みに失敗しました: ' + esc(e.message) + '</div>';
    }
  }

  function statusBadge(s) {
    return s === 'reviewed'
      ? '<span class="badge reviewed">校正完了</span>'
      : '<span class="badge">校正中</span>';
  }

  /* 校正結果の開閉ボタン。アイコンの向きと名前（読み上げ・ツールチップ）を変える */
  function setToggle(btn, open) {
    const label = open ? '校正結果を隠す' : '校正結果を表示';
    btn.title = label;
    btn.setAttribute('aria-label', label);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    HleIcons.set(btn, open ? 'expand_less' : 'expand_more');
  }
  function card(s) {
    const el = document.createElement('div');
    el.className = 'admin-card';
    el.innerHTML =
      '<div class="row spread">' +
      '<h3>' + esc(s.title) + '</h3><div>' + statusBadge(s.status) +
      '</div></div>' +
      '<div class="meta">ID: ' + esc(s.id) + '　第' + s.revision_count +
      '稿　コメント' + s.comment_count + '件　' +
      (s.workspace ? esc(s.workspace) + '　' : '') +
      '更新: ' + esc(fmtDate(s.updated_at)) + '</div>' +
      '<div class="row">' +
      '<button class="icon-btn" data-toggle="' + esc(s.id) + '" title="校正結果を表示" ' +
      'aria-label="校正結果を表示" aria-expanded="false">' + HleIcons.html('expand_more') +
      '</button>' +
      '<a class="icon-btn" href="/session/' + esc(s.id) + '" title="エディタで開く" ' +
      'aria-label="エディタで開く">' + HleIcons.html('edit_note') + '</a>' +
      '</div>' +
      '<div class="admin-detail" data-detail="' + esc(s.id) + '" hidden></div>';
    return el;
  }

  async function renderList() {
    const q = encodeURIComponent($('#search-query').value || '');
    const w = encodeURIComponent($('#search-workspace').value || '');
    const data = await api(
      '/api/sessions?query=' + q + '&workspace=' + w + '&limit=200');
    const list = $('#admin-list');
    list.textContent = '';
    if (!data.sessions.length) {
      list.innerHTML = '<div class="empty-admin">セッションがありません</div>';
      return;
    }
    data.sessions.forEach((s) => {
      const el = card(s);
      list.appendChild(el);
      const btn = el.querySelector('[data-toggle]');
      const detail = el.querySelector('[data-detail]');
      btn.addEventListener('click', async () => {
        if (detail.hidden) {
          detail.hidden = false;
          setToggle(btn, true);
          openDetails.add(s.id);
          await renderDetail(detail, s.id);
        } else {
          detail.hidden = true;
          setToggle(btn, false);
          openDetails.delete(s.id);
        }
      });
      if (openDetails.has(s.id)) btn.click();
    });
  }

  /* ---------- ダークモードのトグル ----------
     既定はライト。オンにした時点で保存し、全画面に反映する（theme.js）。
     保存できなかったらトグルを元に戻し、理由を出す */
  function initThemeToggle() {
    const toggle = $('#dark-toggle');
    const sync = (theme) => { toggle.checked = theme === 'dark'; };
    sync(window.HleTheme.current());
    // 他の画面（別のタブの管理画面）で変えられたらトグルも合わせる
    document.addEventListener('hle-theme', (e) => sync(e.detail));
    toggle.addEventListener('change', async () => {
      const before = window.HleTheme.current();
      try {
        await window.HleTheme.save(toggle.checked ? 'dark' : 'light');
      } catch (e) {
        sync(before);
        alert('配色を保存できませんでした: ' + e.message);
      }
    });
  }

  /* ---------- コメントを折りたたむ文字数 ----------
     値はサーバーが持ち、画面を配信するときに <html data-fold-chars> に書く。
     確定（change）した時点で保存し、保存できなければ前の値に戻す */
  function initFoldSetting() {
    const input = $('#fold-chars');
    let saved = parseInt(document.documentElement.dataset.foldChars || '', 10);
    if (!Number.isFinite(saved)) saved = 0;
    input.value = saved;
    input.addEventListener('change', async () => {
      const v = Number(input.value);
      if (!Number.isInteger(v) || v < 0 || v > 5000) {
        input.value = saved;
        alert('0〜5000 の整数で指定してください（0 は折りたたまない）');
        return;
      }
      try {
        const res = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ fold_chars: v }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        saved = data.fold_chars;
        input.value = saved;
        document.documentElement.dataset.foldChars = String(saved);
      } catch (e) {
        input.value = saved;
        alert('折りたたむ文字数を保存できませんでした: ' + e.message);
      }
    });
  }
  let timer = null;
  ['#search-query', '#search-workspace'].forEach((sel) => {
    $(sel).addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(renderList, 300);
    });
  });
  initThemeToggle();
  initFoldSetting();
  renderList();
})();
