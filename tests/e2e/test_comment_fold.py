"""長いコメントの折りたたみの E2E テスト（校正画面・HTMLレビュー・スライドレビュー・管理画面）。"""

from __future__ import annotations

from playwright.sync_api import expect

from hle_mcp import storage
from tests.slides_util import slides_session

LONG = "長い指摘の本文です。" * 6   # 60 字
SHORT = "短い指摘"


def open_page(browser, web_port, sid, ready):
    context = browser.new_context()
    page = context.new_page()
    page.goto(f"http://127.0.0.1:{web_port}/session/{sid}")
    page.wait_for_selector(ready)
    return context, page


def check_fold(page, cid_long: str, reply_long: str):
    """長い本文は先頭だけ、短い本文はそのまま。開閉と描き直しで状態が残る。"""
    card = page.locator(f'.comment-card[data-cid="{cid_long}"]')
    body = card.locator(".body").first
    expect(body).to_have_text(LONG[:20] + "…")
    toggle = card.locator(f'button[data-fold-toggle="{cid_long}"]')
    expect(toggle).to_have_attribute("aria-label", "全文を表示")
    toggle.click()
    expect(body).to_have_text(LONG)
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(toggle).to_have_attribute("aria-label", "折りたたむ")
    # 返信も同じ文字数で折りたたむ（コメントとは別に開閉する）
    reply_body = card.locator(".reply .body")
    expect(reply_body).to_have_text(reply_long[:20] + "…")
    # 短いコメントには開閉のボタンを付けない
    short = page.locator(".comment-card").filter(has_text=SHORT)
    expect(short.locator(".body")).to_have_text(SHORT)
    expect(short.locator("button[data-fold-toggle]")).to_have_count(0)
    return card, body, toggle


def test_md_review_folds_long_comments(browser, web_port):
    storage.save_settings({"fold_chars": 20})
    s = storage.create_session("これは本文です。\n二段落目です。", "折りたたみ", "/tmp/e2e")
    long_c = storage.add_comment(s["id"], "本文", LONG)
    storage.add_reply(s["id"], long_c["id"], "AIの長い返信です。" * 5, "ai")
    storage.add_comment(s["id"], "二段落", SHORT)
    context, page = open_page(browser, web_port, s["id"], ".comment-card")
    try:
        card, body, toggle = check_fold(page, long_c["id"], "AIの長い返信です。" * 5)
        # 返信を送って一覧が描き直されても、開いた本文は開いたまま
        ta = card.locator("textarea[data-reply]")
        ta.fill("了解")
        ta.press("Enter")
        expect(card.locator(".reply")).to_have_count(2)
        expect(page.locator(f'.comment-card[data-cid="{long_c["id"]}"] .body').first
               ).to_have_text(LONG)
    finally:
        context.close()


def test_html_review_folds_long_comments(browser, web_port):
    storage.save_settings({"fold_chars": 20})
    s = storage.create_session(
        "<html><body><p id='lead'>見出しの文です</p></body></html>", "HTML",
        "/tmp/e2e", mode="html", source_path="/tmp/e2e/a.html")
    long_c = storage.add_comment(s["id"], "見出し", LONG)
    storage.add_reply(s["id"], long_c["id"], "AIの長い返信です。" * 5, "ai")
    storage.add_comment(s["id"], "文です", SHORT)
    context, page = open_page(browser, web_port, s["id"], ".comment-card")
    try:
        check_fold(page, long_c["id"], "AIの長い返信です。" * 5)
    finally:
        context.close()


def test_slides_review_folds_long_comments(browser, web_port):
    storage.save_settings({"fold_chars": 20})
    s = slides_session()
    long_c = storage.add_slide_comment(s["id"], "slide", 1, LONG)
    storage.add_reply(s["id"], long_c["id"], "AIの長い返信です。" * 5, "ai")
    storage.add_slide_comment(s["id"], "slide", 1, SHORT)
    context, page = open_page(browser, web_port, s["id"], ".comment-card")
    try:
        check_fold(page, long_c["id"], "AIの長い返信です。" * 5)
    finally:
        context.close()


def test_zero_disables_folding(browser, web_port):
    storage.save_settings({"fold_chars": 0})
    s = storage.create_session("本文です。", "折りたたまない", "/tmp/e2e")
    storage.add_comment(s["id"], "本文", LONG)
    context, page = open_page(browser, web_port, s["id"], ".comment-card")
    try:
        expect(page.locator(".comment-card .body")).to_have_text(LONG)
        expect(page.locator("button[data-fold-toggle]")).to_have_count(0)
    finally:
        context.close()


def test_admin_sets_fold_chars(browser, web_port):
    context = browser.new_context()
    page = context.new_page()
    try:
        page.goto(f"http://127.0.0.1:{web_port}/admin")
        field = page.locator("#fold-chars")
        expect(field).to_have_value("100")
        assert "0 で折りたたまない" in page.locator(".fold-setting").get_attribute("title")
        field.fill("30")
        field.press("Enter")
        field.blur()
        page.wait_for_function("() => document.documentElement.dataset.foldChars === '30'")
        assert storage.load_settings()["fold_chars"] == 30
        # 範囲の外は保存せず、元の値に戻す
        page.on("dialog", lambda d: d.accept())
        field.fill("-3")
        field.blur()
        expect(field).to_have_value("30")
        assert storage.load_settings()["fold_chars"] == 30
        # 次に開いた画面に効く
        s = storage.create_session("本文です。", "反映", "/tmp/e2e")
        storage.add_comment(s["id"], "本文", LONG)
        page.goto(f"http://127.0.0.1:{web_port}/session/{s['id']}")
        expect(page.locator(".comment-card .body")).to_have_text(LONG[:30] + "…")
    finally:
        context.close()
