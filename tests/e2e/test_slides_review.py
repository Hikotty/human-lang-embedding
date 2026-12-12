"""スライドレビューの画面のE2Eテスト。

描画済みのスナップショット（tests/slides_util.py の手で作った絵）を実ブラウザで
開き、要素のクリック・ドラッグでの囲み・スライド全体へのコメントが保存される
こと、切り抜きの画素が表示と一致すること、枠とカードが連動することを確かめる。
"""

from __future__ import annotations

import io

import pytest
from playwright.sync_api import expect

from hle_mcp import storage
from tests.conftest import make_png
from tests.slides_util import GREEN, RED, add_slides_revision, slides_session


@pytest.fixture()
def open_slides(browser, web_port):
    contexts = []

    def _open(session=None, width: int = 1500, height: int = 900, **deck_args):
        session = session or slides_session(**deck_args)
        context = browser.new_context(viewport={"width": width, "height": height})
        contexts.append(context)
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"http://127.0.0.1:{web_port}/session/{session['id']}")
        page.wait_for_selector(".slide-card .slide-layer")
        page.errors = errors  # type: ignore[attr-defined]
        return page, session["id"]

    yield _open
    for c in contexts:
        c.close()


def at(page, slide: int, fx: float, fy: float) -> tuple[float, float]:
    """スライドの上の割合 (fx, fy) を、画面の座標にする。"""
    box = page.locator(
        f".slide-card[data-slide='{slide}'] .slide-layer").bounding_box()
    return box["x"] + box["width"] * fx, box["y"] + box["height"] * fy


def click(page, slide: int, fx: float, fy: float) -> None:
    page.mouse.click(*at(page, slide, fx, fy))


def drag(page, slide: int, fx0: float, fy0: float, fx1: float, fy1: float) -> None:
    x0, y0 = at(page, slide, fx0, fy0)
    x1, y1 = at(page, slide, fx1, fy1)
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move((x0 + x1) / 2, (y0 + y1) / 2, steps=3)
    page.mouse.move(x1, y1, steps=3)
    page.mouse.up()


def submit(page, text: str) -> None:
    page.fill("#draft-text", text)
    page.click("#draft-submit")
    expect(page.locator("#comment-draft")).to_be_hidden()


def pixels(session_id: str, name: str):
    from PIL import Image

    data = storage.get_image_path(session_id, name).read_bytes()
    return Image.open(io.BytesIO(data)).convert("RGB")


def test_page_lists_slides_thumbnails_and_render_notes(open_slides):
    page, _ = open_slides(
        warnings=["フォントが置き換わっています"],
        slide_title='<img src=x onerror="window.__xss=1">見出し')
    expect(page.locator(".slide-card")).to_have_count(2)
    expect(page.locator(".thumb")).to_have_count(2)
    expect(page.locator("#doc-meta")).to_contain_text("スライド・PPTX")
    expect(page.locator("#doc-meta")).to_contain_text("2枚")
    expect(page.locator(".deck-note")).to_have_text("フォントが置き換わっています")
    # スライドから来た文字は、文字として表示する（要素にならない）
    expect(page.locator(".slide-card[data-slide='1'] .slide-title")).to_have_text(
        '<img src=x onerror="window.__xss=1">見出し')
    assert page.evaluate("window.__xss") is None
    img = page.locator(".slide-card[data-slide='1'] .slide-box img")
    expect(img).to_have_js_property("naturalWidth", 640)
    assert page.errors == []


def test_hover_outlines_the_smallest_element_under_the_pointer(open_slides):
    page, _ = open_slides()
    page.mouse.move(*at(page, 1, 0.1, 0.3))      # 赤い図形の中の1行目
    chip = page.locator(".slide-card[data-slide='1'] .el-box.hover .el-chip")
    expect(chip).to_have_text("行: 一行目の文")
    page.mouse.move(*at(page, 1, 0.4, 0.5))      # 同じ図形の、行の無い所
    expect(chip).to_have_text("テキスト: 一行目の文 二行目の文")
    page.mouse.move(*at(page, 1, 0.7, 0.4))      # 画像
    expect(chip).to_have_text("画像: グラフの画像")
    page.mouse.move(*at(page, 1, 0.35, 0.7))     # 表の右のセル
    expect(chip).to_have_text("セル: 100")
    page.mouse.move(*at(page, 1, 0.95, 0.95))    # 何も無い所
    expect(page.locator(".el-box.hover")).to_have_count(0)


def test_click_on_element_saves_comment_with_matching_crop(open_slides):
    page, sid = open_slides()
    click(page, 1, 0.1, 0.3)
    expect(page.locator("#draft-quote")).to_contain_text("S1・行: 一行目の文")
    expect(page.locator("#draft-quote img")).to_have_js_property("complete", True)
    expect(page.locator(".slide-card[data-slide='1'] .el-box.draft")).to_have_count(1)
    submit(page, "行を短くする")
    card = page.locator(".comment-card")
    expect(card).to_have_count(1)
    expect(card.locator(".quote")).to_contain_text("C1: S1・一行目の文")
    expect(card).to_have_class("comment-card active")
    box = page.locator(".slide-card[data-slide='1'] .el-box.cmt")
    expect(box).to_have_count(1)
    expect(box.locator(".el-tag")).to_have_text("C1")
    expect(page.locator(".thumb[data-slide='1'] .thumb-count")).to_have_text("1")
    (c,) = storage.load_session(sid)["comments"]
    assert c["target"] == "element" and c["slide"] == 1 and c["text"] == "行を短くする"
    assert c["element"]["id"] == "t1" and c["element"]["parent"]["id"] == "e2"
    # 切り抜きは、行の箱に少し余白を足したもの。行は赤い図形の中にある
    shot = pixels(sid, c["image"])
    assert list(shot.size) == c["screenshot_size"]
    assert 128 <= shot.width <= 160 and 21 <= shot.height <= 40
    assert shot.getpixel((shot.width // 2, shot.height // 2)) == RED
    assert page.errors == []


def test_clicking_the_same_spot_again_moves_to_the_enclosing_element(open_slides):
    page, sid = open_slides()
    click(page, 1, 0.1, 0.3)
    expect(page.locator("#draft-quote")).to_contain_text("S1・行: 一行目の文")
    page.fill("#draft-text", "書きかけ")
    click(page, 1, 0.1, 0.3)
    expect(page.locator("#draft-quote")).to_contain_text("S1・テキスト: 一行目の文 二行目の文")
    # 選び直しても、書いた文は残る
    expect(page.locator("#draft-text")).to_have_value("書きかけ")
    click(page, 1, 0.1, 0.3)
    expect(page.locator("#draft-quote")).to_contain_text("S1・行: 一行目の文")
    click(page, 1, 0.1, 0.3)
    page.click("#draft-submit")
    expect(page.locator(".comment-card")).to_have_count(1)
    (c,) = storage.load_session(sid)["comments"]
    assert c["element"]["id"] == "e2" and c["text"] == "書きかけ"


def test_drag_saves_region_comment_with_the_pixels_on_screen(open_slides):
    page, sid = open_slides()
    drag(page, 1, 0.6, 0.3, 0.8, 0.5)   # 緑の画像の内側
    expect(page.locator("#draft-quote")).to_contain_text("S1・囲んだ範囲")
    expect(page.locator(".el-box.draft.region")).to_have_count(1)
    page.check("input[name='draft-tag'][value='question']")
    submit(page, "この図は何？")
    expect(page.locator(".el-box.cmt.region")).to_have_count(1)
    (c,) = storage.load_session(sid)["comments"]
    assert c["target"] == "region" and c["tag"] == "question" and c["slide"] == 1
    r = c["region"]
    assert abs(r["x"] - 0.6) < 0.01 and abs(r["y"] - 0.3) < 0.01
    assert abs(r["width"] - 0.2) < 0.01 and abs(r["height"] - 0.2) < 0.01
    shot = pixels(sid, c["image"])
    assert abs(shot.width - 128) <= 3 and abs(shot.height - 72) <= 3
    for xy in ((2, 2), (shot.width // 2, shot.height // 2),
               (shot.width - 3, shot.height - 3)):
        assert shot.getpixel(xy) == GREEN, xy
    # 文字を持つ要素に掛かる範囲は、その文字を控える
    drag(page, 1, 0.06, 0.26, 0.3, 0.44)
    submit(page, "行間が狭い")
    texts = storage.load_session(sid)["comments"][1]["texts"]
    assert texts == ["一行目の文", "二行目の文"]


def test_tiny_drag_is_a_click_and_escape_cancels(open_slides):
    page, sid = open_slides()
    x, y = at(page, 1, 0.7, 0.4)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 3, y + 2)
    page.mouse.up()
    expect(page.locator("#draft-quote")).to_contain_text("S1・画像: グラフの画像")
    page.keyboard.press("Escape")
    expect(page.locator("#comment-draft")).to_be_hidden()
    expect(page.locator(".el-box.draft")).to_have_count(0)
    # 囲んでいる途中の Esc は、囲みを取り消す
    x0, y0 = at(page, 1, 0.1, 0.1)
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x0 + 200, y0 + 100, steps=3)
    expect(page.locator(".el-box.draft.region")).to_have_count(1)
    page.keyboard.press("Escape")
    page.mouse.up()
    expect(page.locator(".el-box.draft")).to_have_count(0)
    expect(page.locator("#comment-draft")).to_be_hidden()
    # 何も無い所のクリックは、下書きを閉じる
    click(page, 1, 0.7, 0.4)
    expect(page.locator("#comment-draft")).to_be_visible()
    click(page, 1, 0.95, 0.95)
    expect(page.locator("#comment-draft")).to_be_hidden()
    assert storage.load_session(sid)["comments"] == []


def test_slide_button_comments_on_the_whole_slide(open_slides):
    page, sid = open_slides()
    page.click(".slide-card[data-slide='2'] .slide-cmt")
    expect(page.locator("#draft-quote")).to_contain_text("S2・スライド全体: 2枚目の見出し")
    expect(page.locator(".slide-card[data-slide='2']")).to_have_class("slide-card draft")
    submit(page, "このスライドは削る")
    expect(page.locator(".slide-card[data-slide='2'] .slide-tags .el-tag")).to_have_text("C1")
    expect(page.locator(".slide-card[data-slide='2']")).to_have_class("slide-card active")
    expect(page.locator(".comment-card .quote")).to_contain_text("C1: S2・スライド全体")
    (c,) = storage.load_session(sid)["comments"]
    assert c["target"] == "slide" and c["slide"] == 2 and "image" not in c


def test_rotated_element_is_hit_where_it_is_drawn(open_slides):
    page, _ = open_slides()
    # 矢印（e7）は 90 度回っている。回した後の縦長の範囲の中で、回す前の箱の外を押す
    click(page, 1, 0.8, 0.62)
    expect(page.locator("#draft-quote")).to_contain_text("S1・図形: Arrow 11")
    box = page.locator(".el-box.draft")
    assert "rotate(90deg)" in box.get_attribute("style")
    page.keyboard.press("Escape")
    # 回す前の箱の中でも、回した後の範囲の外なら当たらない
    click(page, 1, 0.72, 0.75)
    expect(page.locator("#comment-draft")).to_be_hidden()


def test_commented_element_opens_its_comment_first(open_slides):
    session = slides_session()
    c = storage.add_slide_comment(
        session["id"], "element", 1, "差し替える", element_id="e3")
    storage.add_slide_comment(session["id"], "slide", 2, "二枚目")
    page, sid = open_slides(session)
    # 一覧には今見ているスライド（1 枚目）のコメントだけが出る
    expect(page.locator(".comment-card")).to_have_count(1)
    click(page, 1, 0.7, 0.4)
    expect(page.locator(f".comment-card[data-cid='{c['id']}']")).to_have_class(
        "comment-card active")
    expect(page.locator("#comment-draft")).to_be_hidden()
    expect(page.locator(".el-box.cmt.active")).to_have_count(1)
    # 開いているコメントの要素をもう一度押すと、新しいコメントを書ける
    click(page, 1, 0.7, 0.4)
    expect(page.locator("#draft-quote")).to_contain_text("S1・画像: グラフの画像")
    page.keyboard.press("Escape")
    # 枠の番号を押してもコメントが開く（一覧はそのスライドのものに替わる）
    page.locator(".slide-card[data-slide='2'] .slide-tags .el-tag").click()
    expect(page.locator(".comment-card.active .quote")).to_contain_text("S2")
    expect(page.locator(".comment-card")).to_have_count(1)
    # 1 枚目に戻ると一覧も戻り、カードを押すとそのスライドの枠へ移る
    page.locator(".thumb[data-slide='1']").click()
    expect(page.locator(f".comment-card[data-cid='{c['id']}']")).to_be_visible()
    page.locator(f".comment-card[data-cid='{c['id']}'] .quote").click()
    expect(page.locator(".slide-card[data-slide='1'] .el-box.cmt.active")).to_be_in_viewport()


def test_filter_and_resolve_hide_boxes_and_counts(open_slides):
    session = slides_session()
    sid = session["id"]
    human = storage.add_slide_comment(sid, "element", 1, "人間", element_id="e3")
    storage.add_slide_comment(sid, "element", 1, "AI", element_id="t1", author="ai")
    page, _ = open_slides(session)
    boxes = page.locator(".slide-card[data-slide='1'] .el-box.cmt")
    count = page.locator(".thumb[data-slide='1'] .thumb-count")
    expect(boxes).to_have_count(2)
    expect(count).to_have_text("2")
    page.check("input[name='comment-filter'][value='ai']", force=True)
    expect(boxes).to_have_count(1)
    expect(boxes.locator(".el-tag")).to_have_text("C2")
    expect(count).to_have_text("1")
    page.check("input[name='comment-filter'][value='all']", force=True)
    card = page.locator(f".comment-card[data-cid='{human['id']}']")
    card.hover()
    card.locator("button[data-resolve]").click()
    expect(boxes).to_have_count(1)
    expect(count).to_have_text("1")
    assert storage.is_resolved(storage.load_session(sid)["comments"][0])


def test_new_revision_reloads_and_marks_old_comments(open_slides):
    session = slides_session()
    sid = session["id"]
    storage.add_slide_comment(sid, "element", 1, "前の稿", element_id="e3")
    storage.add_slide_comment(
        sid, "region", 2, "前の稿の範囲", screenshot=make_png(20, 10),
        region={"x": 0.2, "y": 0.5, "width": 0.3, "height": 0.3})
    page, _ = open_slides(session)
    expect(page.locator("#doc-meta")).to_contain_text("第1稿")
    add_slides_revision(sid, slides=1)
    # 新しい稿が出たら、画面は自分で読み直す
    expect(page.locator("#doc-meta")).to_contain_text("第2稿", timeout=10000)
    # 消えた 2 枚目は、第1稿の画像のまま灰色で並ぶ
    expect(page.locator(".slide-card")).to_have_count(2)
    ghost = page.locator(".slide-card[data-slide='r0s2']")
    expect(ghost).to_have_class("slide-card ghost")
    expect(ghost.locator(".slide-flag")).to_have_text("削除")
    stale = page.locator(".slide-card[data-slide='1'] .el-box.cmt.stale")
    expect(stale).to_have_count(1)
    expect(stale.locator(".el-tag")).to_have_text("C1・第1稿")
    expect(page.locator(".cmt-group[data-group='past'] .comment-card")).to_have_count(1)
    # 消えたスライドへ移ると、一覧もそのスライドのコメントになる
    page.locator(".thumb[data-slide='r0s2']").click()
    expect(page.locator(".comment-card .quote")).to_contain_text("S2（削除）")
    expect(ghost.locator(".el-box.cmt.stale")).to_have_count(1)
    # 今の稿へのコメントは、ふつうの枠になる
    page.locator(".thumb[data-slide='1']").click()
    expect(page.locator("#comments-slide .slide-no")).to_have_text("1")
    click(page, 1, 0.1, 0.3)
    submit(page, "今の稿")
    expect(page.locator(".el-box.cmt:not(.stale)")).to_have_count(1)
    assert storage.load_session(sid)["comments"][-1]["revision"] == 1


def test_ai_reply_appears_without_reload(open_slides):
    session = slides_session()
    c = storage.add_slide_comment(session["id"], "slide", 1, "質問です", tag="question")
    page, sid = open_slides(session)
    storage.add_reply(sid, c["id"], "AIの答え", author="ai")
    expect(page.locator(".comment-card .reply .body")).to_have_text(
        "AIの答え", timeout=10000)
    page.click("#btn-complete")
    expect(page.locator("#doc-meta")).to_contain_text("校正完了")
    assert storage.load_session(sid)["status"] == "reviewed"
