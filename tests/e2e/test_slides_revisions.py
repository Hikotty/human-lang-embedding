"""稿をまたいだスライドとコメントの表示の E2E テスト（消えた・動いた・作り直された）。"""

from __future__ import annotations

from playwright.sync_api import expect

from hle_mcp import storage
from tests.conftest import make_png
from tests.deck_history_util import add_revision, el, session_with, slide

A = slide("表紙", el("e1", "2026年度の計画", (0.1, 0.4, 0.8, 0.2)))
B = slide("売上の推移",
          el("e1", "売上の推移", (0.05, 0.05, 0.6, 0.1)),
          el("e2", "東京は前年より 12% 伸びた", (0.05, 0.3, 0.5, 0.1)))
C = slide("まとめ", el("e1", "次の一手は値上げの検討", (0.1, 0.3, 0.8, 0.2)))
B_MOVED = slide("売上の推移",
                el("e1", "売上の推移", (0.05, 0.05, 0.6, 0.1)),
                el("e7", "東京は前年より 12% 伸びた", (0.05, 0.5, 0.5, 0.1)))
A_REBUILT = slide("表紙", el("e5", "新しい表紙の文", (0.5, 0.7, 0.4, 0.1)))


def open_page(browser, web_port, sid):
    context = browser.new_context(viewport={"width": 1500, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"http://127.0.0.1:{web_port}/session/{sid}")
    page.wait_for_selector(".slide-card .slide-layer")
    page.errors = errors  # type: ignore[attr-defined]
    return context, page


def card(page, key):
    return page.locator(f".slide-card[data-slide='{key}']")


def show(page, key):
    page.locator(f".thumb[data-slide='{key}']").click()
    expect(page.locator("#comments-slide .slide-no")).to_have_text(
        key if key.isdigit() else key.split("s")[1])


def test_moved_deleted_and_rebuilt_slides(browser, web_port):
    s = session_with([A, B, C])
    sid = s["id"]
    on_b = storage.add_slide_comment(sid, "element", 2, "数字の根拠は？", element_id="e2")
    on_a = storage.add_slide_comment(
        sid, "region", 1, "この計画の文", screenshot=make_png(20, 10),
        region={"x": 0.1, "y": 0.4, "width": 0.5, "height": 0.2})
    on_c = storage.add_slide_comment(sid, "slide", 3, "まとめが弱い")
    add_revision(sid, [B_MOVED, A_REBUILT])
    context, page = open_page(browser, web_port, sid)
    try:
        # 消えた「まとめ」は、直前にあった「売上の推移」（今は 1 枚目）の後ろに並ぶ
        keys = page.locator(".slide-card").evaluate_all(
            "cs => cs.map(c => c.dataset.slide)")
        assert keys == ["1", "r0s3", "2"]
        ghost = card(page, "r0s3")
        expect(ghost).to_have_class("slide-card ghost")
        expect(ghost.locator(".slide-flag")).to_have_text("削除")
        assert "grayscale(1)" in ghost.locator(".slide-box img").evaluate(
            "i => getComputedStyle(i).filter")
        expect(page.locator(".thumb[data-slide='r0s3']")).to_have_class("thumb ghost")

        # 動いたスライド: 枠は今の稿の要素の位置へ移る
        box = card(page, "1").locator(f".el-box.cmt[data-cid='{on_b['id']}']")
        expect(box).to_have_count(1)
        assert "top: 50%" in box.get_attribute("style")
        quote = page.locator(f".comment-card[data-cid='{on_b['id']}'] .quote")
        expect(quote).to_contain_text("S1・")
        expect(quote.locator(".rev-note")).to_have_text("第1稿のS2への指摘")

        # 消えたスライドのコメントは、灰色のスライドに残る
        show(page, "r0s3")
        expect(page.locator(f".comment-card[data-cid='{on_c['id']}'] .quote")
               ).to_contain_text("S3（削除）")
        expect(ghost.locator(".slide-tags .el-tag")).to_have_count(1)

        # 作り直されたスライド: コメントは残すが枠は出さない
        show(page, "2")
        expect(card(page, "2").locator(".el-box.cmt")).to_have_count(0)
        tag = card(page, "2").locator(".slide-tags .el-tag.lost")
        expect(tag).to_have_count(1)
        assert "作り直された" in tag.get_attribute("title")
        expect(page.locator(f".comment-card[data-cid='{on_a['id']}'] .rev-note")
               ).to_have_text("第1稿のS1への指摘・作り直されたため枠なし")
        # 枠の無いコメントの番号を押すと、カードが開く
        tag.click()
        expect(page.locator(f".comment-card[data-cid='{on_a['id']}']")).to_have_class(
            "comment-card active")
        assert page.errors == []
    finally:
        context.close()


def test_comment_on_deleted_slide(browser, web_port):
    s = session_with([A, B, C])
    sid = s["id"]
    add_revision(sid, [A, B])
    context, page = open_page(browser, web_port, sid)
    try:
        ghost = card(page, "r0s3")
        show(page, "r0s3")
        ghost.locator(".slide-cmt").click()
        expect(page.locator("#draft-quote")).to_contain_text("S3（削除）・スライド全体")
        page.fill("#draft-text", "消してよい")
        page.click("#draft-submit")
        expect(page.locator("#comment-draft")).to_be_hidden()
        c = storage.load_session(sid)["comments"][-1]
        assert (c["slide"], c["deck_revision"], c["revision"]) == (3, 0, 1)
        expect(page.locator(".comment-card .quote")).to_contain_text("S3（削除）")
        expect(ghost.locator(".slide-tags .el-tag")).to_have_count(1)
        # 消えたスライドの要素にも付けられる（最後にあった稿の要素の位置で）
        lay = ghost.locator(".slide-layer").bounding_box()
        page.mouse.click(lay["x"] + lay["width"] * 0.5, lay["y"] + lay["height"] * 0.4)
        expect(page.locator("#draft-quote")).to_contain_text(
            "S3（削除）・テキスト: 次の一手は値上げの検討")
        page.fill("#draft-text", "この文は残したい")
        page.click("#draft-submit")
        expect(page.locator("#comment-draft")).to_be_hidden()
        c = storage.load_session(sid)["comments"][-1]
        assert c["deck_revision"] == 0 and c["element"]["id"] == "e1"
        expect(ghost.locator(".el-box.cmt")).to_have_count(1)
        # 再読み込みしても同じ場所に出る
        page.reload()
        page.wait_for_selector(".slide-card .slide-layer")
        expect(card(page, "r0s3").locator(".el-box.cmt")).to_have_count(1)
        assert page.errors == []
    finally:
        context.close()


def test_hidden_slide_is_grayed_out(browser, web_port):
    s = session_with([A, B], [A, slide("売上の推移", *B["elements"], hidden=True)])
    context, page = open_page(browser, web_port, s["id"])
    try:
        hidden = card(page, "2")
        expect(hidden).to_have_class("slide-card is-hidden")
        expect(hidden.locator(".slide-flag")).to_have_text("非表示")
        assert "grayscale(1)" in hidden.locator(".slide-box img").evaluate(
            "i => getComputedStyle(i).filter")
        # 非表示のスライドにもコメントできる
        show(page, "2")
        hidden.locator(".slide-cmt").click()
        page.fill("#draft-text", "非表示にした理由は？")
        page.click("#draft-submit")
        expect(page.locator("#comment-draft")).to_be_hidden()
        c = storage.load_session(s["id"])["comments"][-1]
        assert c["slide"] == 2 and "deck_revision" not in c
    finally:
        context.close()
