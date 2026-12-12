"""選択範囲のそばに出るコメント欄の E2E テスト（Playwright / Chromium）。"""

from __future__ import annotations

from playwright.sync_api import expect

from hle_mcp import feedback, storage

from .conftest import real_drag, select_in_editor

BOX = "#inline-comment"


def wait_saved(page):
    expect(page.locator("#save-state")).to_have_text("保存済み", timeout=5000)


def text_rect(page, para: int, start: int, end: int) -> dict:
    """段落のテキストの [start, end) の画面上の位置。"""
    return page.evaluate(
        """([i, s, e]) => {
            const node = document.querySelectorAll('#editor p')[i].firstChild;
            const r = document.createRange();
            r.setStart(node, s); r.setEnd(node, e);
            const b = r.getBoundingClientRect();
            return {left: b.left, right: b.right, top: b.top, bottom: b.bottom};
        }""",
        [para, start, end],
    )


def test_drag_selection_shows_box_without_taking_focus(review):
    page, sid = review
    b = text_rect(page, 0, 3, 5)  # 「AI」
    real_drag(page, b["left"] + 1, (b["top"] + b["bottom"]) / 2,
              b["right"] - 1, (b["top"] + b["bottom"]) / 2)
    box = page.locator(BOX)
    expect(box).to_be_visible()
    # 欄は範囲のすぐ下に出る
    bb = box.bounding_box()
    assert bb["y"] >= b["bottom"] - 1
    # 出すだけでフォーカスは本文のまま。範囲もまだ包まない
    assert page.evaluate("document.activeElement.id") == "editor"
    expect(page.locator("#editor span.cmt")).to_have_count(0)
    # 選んだまま Backspace で消せる（いつもの編集が効く）
    page.keyboard.press("Backspace")
    expect(page.locator("#editor del")).to_have_text("AI")
    expect(box).to_be_hidden()


def test_comment_from_box_with_enter(review):
    page, sid = review
    select_in_editor(page, 0, 3, 5)
    box = page.locator(BOX)
    expect(box).to_be_visible()
    page.locator("#inline-text").click()
    # 欄に触れた時点で範囲が下書きとして包まれる
    expect(page.locator("#editor span.cmt")).to_have_count(1)
    expect(page.locator("#editor span.cmt")).to_have_text("AI")
    page.keyboard.type("ここは言い換えたい")
    page.keyboard.press("Enter")
    expect(box).to_be_hidden()
    expect(page.locator(".comment-card")).to_have_count(1)
    expect(page.locator(".comment-card").first).to_contain_text("ここは言い換えたい")
    wait_saved(page)
    s = storage.load_session(sid)
    assert len(s["comments"]) == 1
    c = s["comments"][0]
    assert c["quote"] == "AI" and c["text"] == "ここは言い換えたい"
    assert c.get("tag") in (None, "issue")
    fb = feedback.build_feedback(s)
    assert fb["comments"][0]["quote"] == "AI"
    # 右上のボタンの下書き欄は使っていない
    expect(page.locator("#comment-draft")).to_be_hidden()


def test_question_tag_and_submit_button(review):
    page, sid = review
    select_in_editor(page, 1, 0, 4)  # 「二段落目」
    expect(page.locator(BOX)).to_be_visible()
    page.locator(BOX + " label.question").click()
    page.locator("#inline-text").fill("これは何の段落？")
    page.locator("#inline-submit").click()
    expect(page.locator(BOX)).to_be_hidden()
    wait_saved(page)
    c = storage.load_session(sid)["comments"][0]
    assert c["quote"] == "二段落目" and c["tag"] == "question"
    # 次に出すときは「指摘」に戻る
    select_in_editor(page, 0, 0, 2)
    expect(page.locator(BOX)).to_be_visible()
    expect(page.locator(BOX + " input[value=issue]")).to_be_checked()


def test_escape_cancels_draft(review):
    page, sid = review
    select_in_editor(page, 0, 3, 5)
    expect(page.locator(BOX)).to_be_visible()
    page.locator("#inline-text").click()
    expect(page.locator("#editor span.cmt")).to_have_count(1)
    page.keyboard.type("やめる")
    page.keyboard.press("Escape")
    expect(page.locator(BOX)).to_be_hidden()
    expect(page.locator("#editor span.cmt")).to_have_count(0)
    assert storage.load_session(sid)["comments"] == []


def test_typing_over_selection_still_replaces(review):
    page, sid = review
    select_in_editor(page, 0, 3, 5)
    expect(page.locator(BOX)).to_be_visible()
    page.keyboard.type("人間")
    expect(page.locator("#editor del")).to_have_text("AI")
    expect(page.locator("#editor ins")).to_have_text("人間")
    expect(page.locator(BOX)).to_be_hidden()
    wait_saved(page)
    fb = feedback.build_feedback(storage.load_session(sid))
    assert fb["result_text"].startswith("これは人間が書いた")


def test_collapsing_selection_hides_box(review):
    page, sid = review
    select_in_editor(page, 0, 3, 5)
    expect(page.locator(BOX)).to_be_visible()
    select_in_editor(page, 1, 2, 2)
    expect(page.locator(BOX)).to_be_hidden()


def test_leaving_empty_box_cancels(review):
    page, sid = review
    select_in_editor(page, 0, 3, 5)
    page.locator("#inline-text").click()
    expect(page.locator("#editor span.cmt")).to_have_count(1)
    b = text_rect(page, 0, 0, 1)
    page.mouse.click(b["left"] + 1, (b["top"] + b["bottom"]) / 2)
    expect(page.locator(BOX)).to_be_hidden()
    expect(page.locator("#editor span.cmt")).to_have_count(0)


def test_toolbar_button_still_works(review):
    page, sid = review
    select_in_editor(page, 0, 3, 5)
    expect(page.locator(BOX)).to_be_visible()
    page.locator("#btn-comment").click()
    expect(page.locator(BOX)).to_be_hidden()
    expect(page.locator("#comment-draft")).to_be_visible()
    page.locator("#draft-text").fill("ボタンから")
    page.locator("#draft-submit").click()
    expect(page.locator(".comment-card")).to_have_count(1)
    wait_saved(page)
    c = storage.load_session(sid)["comments"][0]
    assert c["quote"] == "AI" and c["text"] == "ボタンから"
