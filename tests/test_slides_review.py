"""スライドレビュー（mode="slides"）の統合テスト。

スナップショットの保存、pptx の XML からの要素の読み取り、コメントの保存、
AI 向けのフィードバック、Web API、MCP ツールを確かめる。描画エンジンを
実際に動かすテストは tests/e2e/test_slides_render.py にある。
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request

import pytest

from hle_mcp import deck, deck_pptx, feedback, server, storage, webserver
from tests.conftest import make_png
from tests.slides_util import W, H, add_slides_revision, make_deck, slides_session


def _get_raw(port: int, path: str):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as res:
        return res.status, dict(res.headers), res.read()


def _post(port: int, path: str, body: dict):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as res:
        return res.status, json.loads(res.read().decode("utf-8"))


def _status(call):
    try:
        call()
        return None
    except urllib.error.HTTPError as e:
        return e.code


SHOT = make_png(40, 20)
SHOT_B64 = base64.b64encode(SHOT).decode()


# ---------- スナップショット ----------

def test_write_png_round_trips_size_and_handles_row_padding(tmp_path):
    # 1行 8 バイト（幅 2 の RGB 6 バイト + 詰め物 2 バイト）の画素列
    rows = bytes([255, 0, 0, 0, 255, 0, 9, 9]) * 3
    deck.write_png(tmp_path / "a.png", 2, 3, rows, stride=8)
    data = (tmp_path / "a.png").read_bytes()
    assert storage.png_size(data) == (2, 3)
    import zlib
    raw = zlib.decompress(data[data.index(b"IDAT") + 4:data.index(b"IEND") - 8])
    assert raw == (b"\x00" + bytes([255, 0, 0, 0, 255, 0])) * 3


def test_slide_image_path_accepts_only_slide_files():
    s = slides_session()
    assert deck.slide_image_path(s["id"], 0, "slide-001.png").is_file()
    for bad in ("deck.json", "../r0/slide-001.png", "slide-1.png", "slide-999.png"):
        with pytest.raises(KeyError):
            deck.slide_image_path(s["id"], 0, bad)
    with pytest.raises(KeyError):
        deck.slide_image_path("../x", 0, "slide-001.png")
    with pytest.raises(KeyError):
        deck.load_deck(s["id"], 5)


def test_element_view_carries_parent_and_trims_text():
    snapshot = deck.load_deck(slides_session()["id"], 0)
    slide = deck.find_slide(snapshot, 1)
    view = deck.element_view(slide, deck.find_element(slide, "t2"))
    assert view["kind"] == "line" and view["text"] == "二行目の文"
    assert view["parent"] == {
        "id": "e2", "kind": "text", "name": "TextBox 5", "shape_id": 6}
    cell = deck.element_view(slide, deck.find_element(slide, "e6"))
    assert (cell["row"], cell["col"]) == (0, 1)
    assert cell["parent"]["kind"] == "table"
    long_el = {"id": "e9", "kind": "text", "text": "あ" * 5000, "box": [0, 0, 1, 1]}
    assert len(deck.element_view(slide, long_el)["text"]) == 600
    with pytest.raises(ValueError):
        deck.find_element(slide, "e99")
    with pytest.raises(ValueError):
        deck.find_element(slide, "e1'] x")
    with pytest.raises(ValueError):
        deck.find_slide(snapshot, 9)
    with pytest.raises(ValueError):
        deck.find_slide(snapshot, "1")


def test_region_texts_use_children_instead_of_their_parents():
    slide = deck.find_slide(deck.load_deck(slides_session()["id"], 0), 1)
    # 赤い図形の上半分（一行目だけに掛かる）と、表の左のセル
    assert deck.region_texts(slide, [0.06, 0.26, 0.3, 0.09]) == ["一行目の文"]
    assert deck.region_texts(slide, [0.06, 0.66, 0.2, 0.1]) == ["東京"]
    assert deck.region_texts(slide, [0.9, 0.9, 0.05, 0.05]) == []


def test_detect_kind_by_extension(tmp_path):
    assert deck.detect_kind(tmp_path / "a.PPTX") == "pptx"
    assert deck.detect_kind(tmp_path / "a.htm") == "html"
    assert deck.detect_kind(tmp_path / "a.md") is None


# ---------- pptx の XML → 要素 ----------

@pytest.fixture()
def sample_pptx(tmp_path):
    """python-pptx で、いろいろな種類の図形を持つ pptx を作る。"""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(10), Inches(5)
    s1 = prs.slides.add_slide(prs.slide_layouts[5])  # タイトルのみ
    s1.shapes.title.text = "売上の推移"
    title = s1.shapes.title
    tb = s1.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    tb.text_frame.text = "一行目\n二行目"
    rot = s1.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(8), Inches(2), Inches(1), Inches(2))
    rot.rotation = 90
    frame = s1.shapes.add_table(2, 2, Inches(1), Inches(3.5), Inches(4), Inches(1))
    frame.table.cell(0, 0).text = "東京"
    frame.table.cell(1, 1).text = "100"
    png = tmp_path / "p.png"
    png.write_bytes(make_png(8, 8))
    pic = s1.shapes.add_picture(str(png), Inches(6), Inches(3.5), Inches(1), Inches(1))
    s1.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT, Inches(6), Inches(1), Inches(9), Inches(1))
    group = s1.shapes.add_group_shape()
    group.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(2), Inches(1), Inches(1), Inches(0.5))
    # グループを 2 倍に伸ばして動かす（子の座標系はそのまま）
    group.left, group.top = Inches(5), Inches(4)
    group.width, group.height = Inches(2), Inches(1)
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    s2._element.set("show", "0")
    path = tmp_path / "sample.pptx"
    prs.save(str(path))
    return path, {"title": title, "pic": pic, "prs": prs}


def _near(box, expected, tol=0.002):
    return all(abs(a - b) <= tol for a, b in zip(box, expected))


def test_parse_pptx_reads_shapes_tables_groups_and_hidden_slides(sample_pptx):
    path, made = sample_pptx
    parsed = deck_pptx.parse_pptx(path)
    assert (parsed["width"], parsed["height"]) == (9144000.0, 4572000.0)
    assert [s["hidden"] for s in parsed["slides"]] == [False, True]
    s1 = parsed["slides"][0]
    assert s1["title"] == "売上の推移"
    by_kind: dict[str, list] = {}
    for el in s1["elements"]:
        by_kind.setdefault(el["kind"], []).append(el)
    # タイトルは位置を持たないプレースホルダーで、レイアウトから引き継ぐ
    title = made["title"]
    w, h = made["prs"].slide_width, made["prs"].slide_height
    head = next(e for e in by_kind["text"] if e.get("placeholder") == "title")
    assert head["text"] == "売上の推移"
    assert _near(head["box"], [title.left / w, title.top / h,
                               title.width / w, title.height / h])
    body = next(e for e in by_kind["text"] if e["text"] == "一行目\n二行目")
    assert _near(body["box"], [0.1, 0.4, 0.4, 0.2])
    assert body["shape_id"] > 0 and body["name"]
    # 回転した図形は、回す前の箱と角度を持つ
    rotated = next(e for e in by_kind["shape"] if e.get("rot"))
    assert rotated["rot"] == 90 and _near(rotated["box"], [0.8, 0.4, 0.1, 0.4])
    # 表と、行・列を持つセル（表の箱を列幅・行の高さで割る）
    table = by_kind["table"][0]
    assert table["text"] == "東京 | \n | 100"
    cells = {(c["row"], c["col"]): c for c in by_kind["cell"]}
    assert len(cells) == 4 and all(c["parent"] == table["id"] for c in cells.values())
    assert cells[(0, 0)]["text"] == "東京" and cells[(1, 1)]["text"] == "100"
    assert _near(cells[(1, 1)]["box"], [0.3, 0.8, 0.2, 0.1])
    assert _near(by_kind["picture"][0]["box"], [0.6, 0.7, 0.1, 0.2])
    line = by_kind["connector"][0]
    assert _near(line["box"], [0.6, 0.2, 0.3, 0.0])
    # グループの子は、グループの伸び縮みと移動を通した位置になる
    group = by_kind["group"][0]
    assert _near(group["box"], [0.5, 0.8, 0.2, 0.2])
    child = next(e for e in s1["elements"] if e.get("parent") == group["id"])
    assert _near(child["box"], [0.5, 0.8, 0.2, 0.2])
    assert parsed["slides"][1]["elements"] == []


def test_group_rotation_moves_children_around_the_group_center():
    group = {
        "geom": {"cx": 100.0, "cy": 100.0, "w": 100.0, "h": 100.0, "rot": 90.0},
        "chx": 50.0, "chy": 50.0, "chw": 100.0, "chh": 100.0,
        "flip_h": False, "flip_v": False,
    }
    # グループの上辺の中央にある子は、90度回すと右辺の中央に来る
    g = deck_pptx._through(
        group, {"cx": 100.0, "cy": 60.0, "w": 20.0, "h": 10.0, "rot": 0.0})
    assert (round(g["cx"]), round(g["cy"]), g["rot"]) == (140, 100, 90.0)
    group["geom"]["rot"] = 0.0
    group["flip_h"] = True
    g = deck_pptx._through(
        group, {"cx": 60.0, "cy": 60.0, "w": 20.0, "h": 10.0, "rot": 30.0})
    assert (round(g["cx"]), round(g["cy"]), g["rot"]) == (140, 60, -30.0)


def test_parse_pptx_rejects_a_file_that_is_not_a_zip(tmp_path):
    bad = tmp_path / "bad.pptx"
    bad.write_bytes(b"not a zip")
    with pytest.raises(deck.DeckError):
        deck_pptx.parse_pptx(bad)


def _host(eid, kind, text, x, y, w, h, width=1000.0, height=1000.0):
    return {"id": eid, "kind": kind, "text": text, "box": [x, y, w, h],
            "_abs": {"cx": (x + w / 2) * width, "cy": (y + h / 2) * height,
                     "w": w * width, "h": h * height, "rot": 0.0}}


def test_attach_lines_merges_runs_per_shape_and_keeps_cells_apart():
    elements = [
        _host("e1", "text", "所属\nAWS ジャパン 本部", 0.0, 0.0, 0.5, 0.3),
        _host("e2", "cell", "東京", 0.0, 0.5, 0.2, 0.1),
        _host("e3", "cell", "大阪", 0.2, 0.5, 0.2, 0.1),
        _host("e4", "text", "一行だけ", 0.6, 0.0, 0.3, 0.1),
    ]
    rects = [
        (0.02, 0.02, 0.06, 0.04, "所属"),
        # 行頭の記号・書体の切れ目で分かれた1行
        (0.02, 0.115, 0.01, 0.01, "• "),
        (0.05, 0.10, 0.06, 0.04, "AWS "),
        (0.12, 0.10, 0.2, 0.04, "ジャパン  本部"),
        # 隣り合うセルの文字は、同じ高さで近くても別の行
        (0.15, 0.53, 0.04, 0.04, "東京"),
        (0.21, 0.53, 0.04, 0.04, "大阪"),
        (0.62, 0.03, 0.1, 0.04, "一行 だけ"),
        (0.9, 0.95, 0.02, 0.02, "7"),
    ]
    deck_pptx.attach_lines(elements, rects, 1000.0, 1000.0)
    lines = [e for e in elements if e["kind"] == "line"]
    assert [(e["text"], e.get("parent")) for e in lines] == [
        ("所属", "e1"),
        # 記号を除き、空白の入り方は pptx の側の文字に合わせる
        ("AWS ジャパン 本部", "e1"),
        # セルの文字そのものの行と、図形の文字が1行だけの行は足さない
        ("7", None),
    ]
    merged = lines[1]["box"]
    assert merged[0] == 0.02 and round(merged[0] + merged[2], 3) == 0.32


def test_font_warning_names_fonts_that_were_replaced():
    note = deck_pptx._font_warning(
        {"Amazon Ember", "Meiryo"}, {"Noto Sans", "NotoSansCJKjp-Regular"})
    assert "Amazon Ember" in note and "Meiryo" in note and "Noto Sans" in note
    assert deck_pptx._font_warning({"Noto Sans CJK JP"}, {"NotoSansCJKjp-Bold"}) == ""
    assert deck_pptx._font_warning(set(), {"Arial"}) == ""
    assert deck_pptx._font_warning({"Arial"}, set()) == ""


def test_find_soffice_reports_how_to_install(monkeypatch):
    monkeypatch.setenv("HLE_SOFFICE", "/nonexistent/soffice")
    with pytest.raises(deck.DeckError, match="HLE_SOFFICE"):
        deck_pptx.find_soffice()
    monkeypatch.delenv("HLE_SOFFICE")
    monkeypatch.setattr(deck_pptx.shutil, "which", lambda name: None)
    monkeypatch.setattr(deck_pptx, "_SOFFICE_PATHS", ())
    with pytest.raises(deck.DeckError, match="LibreOffice"):
        deck_pptx.find_soffice()


# ---------- storage ----------

def test_add_slide_comment_on_element_copies_it_from_the_snapshot():
    s = slides_session()
    c = storage.add_slide_comment(
        s["id"], "element", 1, "行を短く", element_id="t1", screenshot=SHOT)
    assert c["target"] == "element" and c["slide"] == 1 and c["revision"] == 0
    assert c["quote"] == "一行目の文"
    assert c["element"]["parent"]["shape_id"] == 6
    assert c["screenshot_size"] == [40, 20]
    assert storage.get_image_path(s["id"], c["image"]).read_bytes() == SHOT
    # 切り抜きは無くてもよい（AI が付けるとき）
    c2 = storage.add_slide_comment(
        s["id"], "element", 1, "色を変える", element_id="e7", author="ai")
    assert "image" not in c2 and c2["element"]["rot"] == 90
    assert c2["quote"] == "Arrow 11"


def test_add_slide_comment_on_region_and_slide():
    s = slides_session()
    region = {"x": 0.06, "y": 0.26, "width": 0.3, "height": 0.09}
    c = storage.add_slide_comment(
        s["id"], "region", 1, "ここが窮屈", region=region, screenshot=SHOT,
        tag="question")
    assert c["region"] == region and c["texts"] == ["一行目の文"]
    assert c["quote"] == "一行目の文" and c["tag"] == "question"
    whole = storage.add_slide_comment(s["id"], "slide", 2, "要らない")
    assert whole["target"] == "slide" and whole["quote"] == "2枚目の見出し"
    assert "image" not in whole and "tag" not in whole


@pytest.mark.parametrize("kwargs, message", [
    (dict(target="text", slide=1), "不正なコメント対象"),
    (dict(target="element", slide=1, element_id="zz"), "要素 zz"),
    (dict(target="element", slide=9, element_id="e1"), "スライド 9"),
    (dict(target="region", slide=1, region={"x": 0, "y": 0, "width": 1, "height": 1}),
     "screenshot"),
    (dict(target="region", slide=1, screenshot=SHOT,
          region={"x": 0.8, "y": 0, "width": 0.5, "height": 0.5}), "はみ出し"),
    (dict(target="region", slide=1, screenshot=SHOT,
          region={"x": 0, "y": 0, "width": 0, "height": 0.5}), "正の数"),
    (dict(target="slide", slide=1, screenshot=b"not png"), "PNG"),
    (dict(target="slide", slide=1, tag="praise"), "コメントタグ"),
])
def test_add_slide_comment_rejects_bad_input(kwargs, message):
    s = slides_session()
    with pytest.raises(ValueError, match=message):
        storage.add_slide_comment(s["id"], text="x", **kwargs)
    assert storage.load_session(s["id"])["comments"] == []
    assert storage.list_images(s["id"]) == []


def test_slide_comments_need_a_slides_session_and_text():
    md = storage.create_session("本文", "md")
    with pytest.raises(ValueError, match="スライドレビュー"):
        storage.add_slide_comment(md["id"], "slide", 1, "x")
    s = slides_session()
    with pytest.raises(ValueError, match="空"):
        storage.add_slide_comment(s["id"], "slide", 1, "  ")
    # 文字列へのコメント（md / html 用）は、スライドレビューでは受け付けない
    with pytest.raises(ValueError, match="スライドレビュー"):
        storage.add_comment(s["id"], "売上", "x")


def test_deleting_a_slide_comment_removes_its_screenshot():
    s = slides_session()
    c = storage.add_slide_comment(
        s["id"], "element", 1, "x", element_id="e3", screenshot=SHOT)
    assert storage.list_images(s["id"]) == [c["image"]]
    storage.delete_comment(s["id"], c["id"])
    assert storage.list_images(s["id"]) == []


def test_new_revision_keeps_old_comments_and_uses_the_new_snapshot():
    s = slides_session()
    old = storage.add_slide_comment(s["id"], "element", 1, "x", element_id="t1")
    after = add_slides_revision(s["id"], slides=3)
    assert after["revisions"][-1]["deck"]["slide_count"] == 3
    assert after["source_path"] == "/ws/deck-v2.pptx"
    new = storage.add_slide_comment(s["id"], "slide", 3, "追加分")
    assert (old["revision"], new["revision"]) == (0, 1)
    assert len(deck.load_deck(s["id"], 0)["slides"]) == 2


# ---------- feedback ----------

def test_slides_feedback_has_no_body_and_points_at_the_source():
    s = slides_session(warnings=["フォントが置き換わっています"])
    storage.add_slide_comment(
        s["id"], "element", 1, "行を短く", element_id="t1", screenshot=SHOT)
    storage.add_slide_comment(
        s["id"], "region", 1, "窮屈", screenshot=SHOT,
        region={"x": 0.5, "y": 0.2, "width": 0.4, "height": 0.4})
    done = storage.add_slide_comment(s["id"], "slide", 2, "済み")
    storage.set_comment_resolved(s["id"], done["id"], True, by="human")
    fb = feedback.build_feedback(storage.load_session(s["id"]))
    assert fb["mode"] == "slides" and fb["source_path"] == "/ws/deck.pptx"
    assert "result_text" not in fb and "annotated_text" not in fb
    assert fb["deck"]["kind"] == "pptx" and fb["deck"]["slide_count"] == 2
    assert fb["deck"]["warnings"] == ["フォントが置き換わっています"]
    assert fb["deck"]["slide_size"]["unit"] == "emu"
    assert "shape_id" in fb["note"] and "slide_image" in fb["note"]
    first, second = fb["comments"]
    assert (first["number"], first["slide"], first["target"]) == (1, 1, "element")
    assert first["element"]["text"] == "一行目の文"
    assert first["screenshot_size"] == [40, 20]
    assert first["slide_image"].endswith("/r0/slide-001.png")
    # 囲んだ範囲にあるのは画像だけ（文字を持つ要素は無い）
    assert second["target"] == "region" and second["texts"] == []
    assert second["region"]["width"] == 0.4
    assert [c["number"] for c in fb["resolved_comments"]] == [3]


def test_slides_feedback_note_explains_html_selectors():
    s = slides_session(kind="html")
    note = feedback.build_feedback(storage.load_session(s["id"]))["note"]
    assert "selector" in note and "python-pptx" not in note


def test_past_revision_comments_point_to_the_slide_now():
    """前の稿へのコメントは、今の稿で当たるスライドの番号と画像を持つ。"""
    s = slides_session()
    storage.add_slide_comment(s["id"], "slide", 1, "前の稿への指摘")
    add_slides_revision(s["id"])
    fb = feedback.build_feedback(storage.load_session(s["id"]))
    assert fb["revision_index"] == 1
    view = fb["comments"][0]
    assert view["revision"] == 0 and view["now"] == {"slide": 1}
    assert view["slide_image"].endswith("/r1/slide-001.png")


# ---------- Web API ----------

def test_session_page_and_deck_api(web_port):
    s = slides_session(warnings=["注意"])
    status, headers, body = _get_raw(web_port, f"/session/{s['id']}")
    assert status == 200 and b"slides-review.js" in body
    assert "frame-src" not in headers["Content-Security-Policy"]
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    _, _, raw = _get_raw(web_port, f"/api/sessions/{s['id']}/deck")
    snapshot = json.loads(raw)
    assert snapshot["revision"] == 0 and snapshot["warnings"] == ["注意"]
    assert [x["number"] for x in snapshot["slides"]] == [1, 2]
    status, headers, png = _get_raw(
        web_port, f"/api/sessions/{s['id']}/deck/0/slide-001.png")
    assert status == 200 and headers["Content-Type"] == "image/png"
    assert storage.png_size(png) == (W, H)
    for bad in (f"/api/sessions/{s['id']}/deck/0/deck.json",
                f"/api/sessions/{s['id']}/deck/0/slide-009.png",
                f"/api/sessions/{s['id']}/deck/3/slide-001.png",
                f"/api/sessions/{s['id']}/deck?rev=7"):
        assert _status(lambda: _get_raw(web_port, bad)) == 404, bad
    md = storage.create_session("本文", "md")
    assert _status(lambda: _get_raw(web_port, f"/api/sessions/{md['id']}/deck")) == 404


def test_deck_api_serves_past_revisions(web_port):
    s = slides_session()
    add_slides_revision(s["id"], slides=3)
    _, _, now = _get_raw(web_port, f"/api/sessions/{s['id']}/deck")
    _, _, before = _get_raw(web_port, f"/api/sessions/{s['id']}/deck?rev=0")
    assert len(json.loads(now)["slides"]) == 3 and json.loads(now)["revision"] == 1
    assert len(json.loads(before)["slides"]) == 2


def test_comment_api_for_slides(web_port):
    s = slides_session()
    base = f"/api/sessions/{s['id']}/comments"
    _, el = _post(web_port, base, {
        "id": "c-el", "target": "element", "slide": 1, "element_id": "e3",
        "text": "差し替える", "screenshot": SHOT_B64,
        # ブラウザが送ってきた要素の中身は使わない
        "element": {"text": "偽の文字"}, "quote": "偽の引用"})
    assert el["quote"] == "グラフの画像" and el["element"]["kind"] == "picture"
    _, region = _post(web_port, base, {
        "target": "region", "slide": 1, "text": "ここ", "tag": "question",
        "region": {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2},
        "screenshot": "data:image/png;base64," + SHOT_B64})
    assert region["tag"] == "question" and region["screenshot_size"] == [40, 20]
    _, whole = _post(web_port, base, {"target": "slide", "slide": 2, "text": "全体"})
    assert whole["target"] == "slide"
    status, _, shot = _get_raw(
        web_port, f"/api/sessions/{s['id']}/files/{el['image']}")
    assert status == 200 and shot == SHOT
    for body in ({"target": "element", "slide": 1, "element_id": "nope", "text": "x"},
                 {"target": "region", "slide": 1, "text": "x",
                  "region": {"x": 0, "y": 0, "width": 0.5, "height": 0.5}},
                 {"target": "text", "quote": "売上", "text": "x"},
                 {"target": "slide", "slide": "1", "text": "x"}):
        assert _status(lambda: _post(web_port, base, body)) == 400, body
    # 返信・解決・削除は、ほかのモードと同じ経路で動く
    _post(web_port, f"{base}/c-el/replies", {"text": "了解", "author": "human"})
    _post(web_port, f"{base}/c-el/resolve", {"resolved": True})
    _post(web_port, f"{base}/{whole['id']}/delete", {})
    saved = storage.load_session(s["id"])["comments"]
    assert [c["id"] for c in saved] == ["c-el", region["id"]]
    assert saved[0]["replies"][0]["text"] == "了解" and storage.is_resolved(saved[0])


def test_self_test_covers_a_slides_session():
    slides_session()
    webserver.self_test()
    src = (webserver.versioning.PKG_DIR / "webserver.py").read_text("utf-8")
    assert "/static/slides-review.js" in src and "/static/slides-review.css" in src


# ---------- MCP ツール ----------

@pytest.fixture()
def fake_renderer(monkeypatch):
    """描画エンジンの代わりに、手で作ったスナップショットを返す。"""
    calls: list[tuple[str, str, str]] = []

    def run(src, kind, selector=""):
        calls.append((str(src), kind, selector))
        staging = deck.new_staging_dir()
        return staging, make_deck(staging, kind=kind, warnings=["描画の注意"])

    monkeypatch.setattr(server.deck_render, "run", run)
    return calls


def _file(tmp_path, name, data=b"x"):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_open_review_renders_pptx_as_slides(tmp_path, fake_renderer):
    path = _file(tmp_path, "deck.pptx")
    out = json.loads(server.open_review(path, "デッキ"))
    assert out["mode"] == "slides" and out["kind"] == "pptx"
    assert out["slide_count"] == 2 and out["warnings"] == ["描画の注意"]
    assert fake_renderer == [(path, "pptx", "")]
    s = storage.load_session(out["session_id"])
    assert storage.session_mode(s) == "slides" and s["source_path"] == path
    assert s["revisions"][0]["deck"]["slide_count"] == 2
    assert len(storage.current_deck(s)["slides"]) == 2
    # 一時の置き場は残らない
    assert not list(deck.decks_dir().glob(".staging-*"))


def test_open_review_treats_html_as_slides_only_when_asked(tmp_path, fake_renderer):
    path = _file(tmp_path, "deck.html", b"<html><body><p>x</p></body></html>")
    plain = json.loads(server.open_review(path, "HTML"))
    assert plain["mode"] == "html" and fake_renderer == []
    as_slides = json.loads(server.open_review(path, "スライド", slides=True))
    assert as_slides["mode"] == "slides" and as_slides["kind"] == "html"
    with_selector = json.loads(
        server.open_review(path, "スライド", slide_selector=".slide"))
    assert with_selector["mode"] == "slides"
    assert [c[2] for c in fake_renderer] == ["", ".slide"]
    rev = storage.load_session(with_selector["session_id"])["revisions"][0]
    assert rev["deck"]["slide_selector_arg"] == ".slide"


def test_open_review_reports_render_failures_without_leaving_a_session(
        tmp_path, monkeypatch):
    def run(src, kind, selector=""):
        raise deck.DeckError("LibreOffice が見つかりません")

    monkeypatch.setattr(server.deck_render, "run", run)
    with pytest.raises(ValueError, match="LibreOffice"):
        server.open_review(_file(tmp_path, "deck.pptx"), "デッキ")
    assert storage.list_sessions() == []
    with pytest.raises(ValueError, match="見つかりません"):
        server.open_review(str(tmp_path / "missing.pptx"), "デッキ")


def test_submit_revision_renders_again_and_reuses_the_selector(tmp_path, fake_renderer):
    path = _file(tmp_path, "deck.html", b"<html></html>")
    sid = json.loads(server.open_review(
        path, "スライド", slide_selector=".slide"))["session_id"]
    path2 = _file(tmp_path, "deck2.html", b"<html></html>")
    out = json.loads(server.submit_revision(sid, path2))
    assert out["revision_index"] == 1 and out["mode"] == "slides"
    assert fake_renderer[-1] == (path2, "html", ".slide")
    s = storage.load_session(sid)
    assert s["source_path"] == path2 and len(s["revisions"]) == 2
    assert len(deck.load_deck(sid, 1)["slides"]) == 2
    with pytest.raises(ValueError, match="スライド"):
        server.submit_revision(sid, _file(tmp_path, "note.md", b"text"))


def test_get_feedback_attaches_slide_screenshots(tmp_path, fake_renderer):
    sid = json.loads(server.open_review(
        _file(tmp_path, "deck.pptx"), "デッキ"))["session_id"]
    storage.add_slide_comment(
        sid, "element", 1, "行を短く", element_id="t1", screenshot=SHOT)
    storage.add_slide_comment(sid, "slide", 2, "全体")
    out = server.get_feedback(sid)
    assert isinstance(out, list)
    fb = json.loads(out[0])
    assert fb["attached_screenshots"] == [
        {"number": 1, "id": fb["comments"][0]["id"]}]
    assert fb["comments"][0]["screenshot"].endswith(fb["comments"][0]["image"])
    assert "要素のスクリーンショット" in out[1] and out[2].data == SHOT
    assert isinstance(server.get_feedback(sid, include_screenshots=False), str)


def test_ai_add_comment_finds_the_smallest_element_with_the_quote(
        tmp_path, fake_renderer):
    sid = json.loads(server.open_review(
        _file(tmp_path, "deck.pptx"), "デッキ"))["session_id"]
    out = json.loads(server.add_comment(sid, "二行目", "ここは？", tag="question"))
    assert out["target"] == "element" and out["slide"] == 1 and out["anchored"]
    assert out["element"]["id"] == "t2"  # 図形（e2）ではなく、その中の行
    whole = json.loads(server.add_comment(sid, "", "全体に文字が小さい", slide=2))
    assert whole["target"] == "slide" and whole["slide"] == 2
    saved = storage.load_session(sid)["comments"]
    assert [c["author"] for c in saved] == ["ai", "ai"]
    assert saved[0]["tag"] == "question"
    with pytest.raises(ValueError, match="見つかりません"):
        server.add_comment(sid, "どこにも無い文", "x")
    with pytest.raises(ValueError, match="見つかりません"):
        server.add_comment(sid, "二行目", "x", slide=2)
    with pytest.raises(ValueError, match="quote"):
        server.add_comment(sid, "", "x")
    # 「見出し」は 2 枚目だけ、「の」は両方にある
    with pytest.raises(ValueError, match="複数のスライド"):
        server.add_comment(sid, "の", "x")


def test_get_review_shows_mode_and_deck_summary(tmp_path, fake_renderer):
    sid = json.loads(server.open_review(
        _file(tmp_path, "deck.pptx"), "デッキ"))["session_id"]
    review = json.loads(server.get_review(sid))
    assert review["mode"] == "slides"
    assert review["revisions"][0]["deck"]["kind"] == "pptx"
