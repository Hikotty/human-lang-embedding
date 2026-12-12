"""ヘッダーに出す原稿の文字数の E2E テスト（Playwright / Chromium）。"""

from __future__ import annotations

from playwright.sync_api import expect

from hle_mcp import feedback, storage

from ..conftest import PNG_1PX
from .conftest import select_in_editor


def wait_saved(page):
    expect(page.locator("#save-state")).to_have_text("保存済み", timeout=5000)


def result_chars(sid: str) -> int:
    """get_feedback の result_text から改行を除いた文字数（画像の行は除く）。"""
    text = feedback.build_feedback(storage.load_session(sid))["result_text"]
    lines = [ln for ln in text.split("\n") if not ln.startswith("![")]
    return len("".join(lines))


def open_page(browser, web_port, sid):
    context = browser.new_context()
    page = context.new_page()
    page.goto(f"http://127.0.0.1:{web_port}/session/{sid}")
    page.wait_for_selector("#editor p")
    return context, page


def test_header_shows_char_count(review):
    page, sid = review
    # 「これはAIが書いた文章です。」14字 +「二段落目の文章です。」10字。改行は数えない
    expect(page.locator("#doc-chars")).to_have_text("24字")
    expect(page.locator("#doc-meta")).to_contain_text("第1稿")
    assert "削除した文字を除き" in page.locator("#doc-chars").get_attribute("title")


def test_count_follows_inserts_and_deletes(review):
    page, sid = review
    select_in_editor(page, 0, 14, 14)
    page.keyboard.type("追記")
    expect(page.locator("#doc-chars")).to_have_text("26字")
    select_in_editor(page, 0, 3, 5)  # 「AI」を削除（取り消し線で残る）
    page.keyboard.press("Backspace")
    expect(page.locator("#editor del")).to_have_text("AI")
    expect(page.locator("#doc-chars")).to_have_text("24字")
    wait_saved(page)
    assert result_chars(sid) == 24
    page.keyboard.press("Meta+z")
    expect(page.locator("#doc-chars")).to_have_text("26字")


def test_count_matches_result_text_after_reload(browser, web_port):
    body = "見出し😀です\n" + "あ" * 1500
    s = storage.create_session(body, "文字数", "/tmp/e2e")
    context, page = open_page(browser, web_port, s["id"])
    try:
        # 絵文字（サロゲートペア）は1字、桁区切りを付ける
        expect(page.locator("#doc-chars")).to_have_text("1,506字")
        select_in_editor(page, 0, 0, 0)
        page.keyboard.type("# ")
        expect(page.locator("#doc-chars")).to_have_text("1,508字")
        wait_saved(page)
        assert result_chars(s["id"]) == 1508
        page.reload()
        page.wait_for_selector("#editor p")
        expect(page.locator("#doc-chars")).to_have_text("1,508字")
    finally:
        context.close()


def test_media_paragraph_is_not_counted(browser, web_port):
    s = storage.create_session("画像の説明文です。", "画像の文字数", "/tmp/e2e")
    name = storage.save_image_bytes(s["id"], "zu1.png", PNG_1PX)
    storage.update_base_text(s["id"], f"画像の説明文です。\n![構成図]({name})")
    context, page = open_page(browser, web_port, s["id"])
    try:
        page.wait_for_selector("#editor .img-para")
        expect(page.locator("#doc-chars")).to_have_text("9字")
    finally:
        context.close()
