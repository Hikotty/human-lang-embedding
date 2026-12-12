"""スライドレビューで、右の一覧が画面のスライドに合わせて入れ替わる E2E テスト。"""

from __future__ import annotations

from playwright.sync_api import expect

from hle_mcp import storage
from tests.slides_util import slides_session


def open_page(browser, web_port, sid):
    context = browser.new_context(viewport={"width": 1500, "height": 900})
    page = context.new_page()
    page.goto(f"http://127.0.0.1:{web_port}/session/{sid}")
    page.wait_for_selector(".slide-card .slide-layer")
    return context, page


def scroll_to(page, n: int) -> None:
    """フォーカスを動かさずに、スライド n を画面の中央へスクロールする。"""
    page.evaluate(
        """(n) => {
            const stage = document.getElementById('stage');
            const card = document.querySelector('.slide-card[data-slide="' + n + '"]');
            stage.scrollTop += card.getBoundingClientRect().top -
              stage.getBoundingClientRect().top - 10;
        }""", n)


def bodies(page):
    return page.locator("#comment-list .comment-card .body")


def test_list_follows_the_slide_on_screen(browser, web_port):
    s = slides_session(slides=3)
    for n in (1, 2, 3):
        storage.add_slide_comment(s["id"], "slide", n, f"{n}枚目への指摘")
    storage.add_slide_comment(s["id"], "slide", 3, "3枚目への2つ目")
    context, page = open_page(browser, web_port, s["id"])
    try:
        expect(bodies(page)).to_have_text(["1枚目への指摘"])
        expect(page.locator("#comments-slide .slide-no")).to_have_text("1")
        scroll_to(page, 3)
        expect(bodies(page)).to_have_text(["3枚目への指摘", "3枚目への2つ目"])
        expect(page.locator("#comments-slide .slide-no")).to_have_text("3")
        expect(page.locator("#comments-slide .slide-title")).to_have_text("3枚目の見出し")
        # 番号は全体の通し番号のまま
        expect(page.locator(".comment-card .quote").first).to_contain_text("C3")
        # 左の一覧で選んでも替わる
        page.locator(".thumb[data-slide='2']").click()
        expect(bodies(page)).to_have_text(["2枚目への指摘"])
    finally:
        context.close()


def test_empty_slide_says_so(browser, web_port):
    s = slides_session(slides=2)
    storage.add_slide_comment(s["id"], "slide", 1, "1枚目への指摘")
    context, page = open_page(browser, web_port, s["id"])
    try:
        scroll_to(page, 2)
        expect(page.locator("#comment-list .empty-note")).to_have_text(
            "このスライドにコメントはありません。")
    finally:
        context.close()


def test_swap_waits_while_writing_a_reply(browser, web_port):
    s = slides_session(slides=2)
    storage.add_slide_comment(s["id"], "slide", 1, "1枚目への指摘")
    storage.add_slide_comment(s["id"], "slide", 2, "2枚目への指摘")
    context, page = open_page(browser, web_port, s["id"])
    try:
        ta = page.locator("textarea[data-reply]")
        ta.fill("書きかけの返信")
        scroll_to(page, 2)
        page.wait_for_timeout(300)
        # 書きかけの返信を消さないよう、入れ替えを見送る
        expect(bodies(page)).to_have_text(["1枚目への指摘"])
        expect(ta).to_have_value("書きかけの返信")
        # 欄を離れたら、今のスライドの一覧に替える
        page.locator("#sidebar h2").click()
        expect(bodies(page)).to_have_text(["2枚目への指摘"])
    finally:
        context.close()


def test_new_comment_shows_its_slide(browser, web_port):
    s = slides_session(slides=2)
    storage.add_slide_comment(s["id"], "slide", 1, "1枚目への指摘")
    context, page = open_page(browser, web_port, s["id"])
    try:
        page.locator(".slide-card[data-slide='2'] .slide-cmt").click()
        page.fill("#draft-text", "2枚目に付けた")
        page.click("#draft-submit")
        expect(page.locator("#comment-draft")).to_be_hidden()
        expect(bodies(page)).to_have_text(["2枚目に付けた"])
        expect(page.locator("#comments-slide .slide-no")).to_have_text("2")
    finally:
        context.close()
