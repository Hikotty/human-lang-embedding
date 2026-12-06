"""スライドの描画（deck_render）を、本物の描画エンジンで確かめるテスト。

HTML はヘッドレスの Chromium（Playwright）で、pptx は LibreOffice で描く。
描画は子プロセスで行う（MCP ツールと同じ経路）。要素の箱が、描かれた絵の
その場所を指していること（箱の中心の画素が要素の色であること）まで見る。
LibreOffice が無い環境では pptx のテストは飛ばす。
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from hle_mcp import deck, deck_pptx, deck_render
from tests.conftest import make_png


def _pixel(directory: Path, slide: dict, fx: float, fy: float) -> tuple:
    from PIL import Image

    im = Image.open(io.BytesIO((directory / slide["image"]).read_bytes())).convert("RGB")
    return im.getpixel((int(fx * im.width), int(fy * im.height)))


def _center(el: dict) -> tuple[float, float]:
    x, y, w, h = el["box"]
    return x + w / 2, y + h / 2


def _close(a: tuple, b: tuple, tol: int = 12) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


@pytest.fixture()
def run(tmp_path):
    """HTML（か pptx）を描画して、(置き場, deck.json の中身) を返す。"""
    stagings = []

    def _run(src: Path, kind: str = "html", selector: str = ""):
        staging, snapshot = deck_render.run(src, kind, selector)
        stagings.append(staging)
        return staging, snapshot

    yield _run
    for s in stagings:
        deck.discard(s)


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


FLOW_DECK = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="deck.css">
<style>body{margin:0;font-family:sans-serif}
.slide{width:1280px;height:720px;position:relative;overflow:hidden;background:#fff}
.red{position:absolute;left:640px;top:360px;width:320px;height:180px;background:rgb(200,30,30)}
</style></head><body>
<section class="slide" id="s1"><h2>一枚目の見出し</h2>
<p id="lead">最初の<b>大事な</b>文です。</p>
<div class="red" id="box"></div><img id="pic" src="pic.png" alt="絵" width="100" height="50"></section>
<section class="slide"><h2>二枚目の見出し</h2><ul><li>項目A</li><li id="js"></li></ul>
<table><tr><td>東京</td><td>100</td></tr></table></section>
<section class="slide"><h2>三枚目の見出し</h2><span style="display:none">見えない文字</span></section>
<script>document.getElementById('js').textContent = 'スクリプトが書いた項目';</script>
</body></html>"""


def test_html_slides_in_flow_are_captured_one_by_one(tmp_path, run):
    (tmp_path / "deck.css").write_text("h2{color:rgb(0,0,255);margin:40px}", "utf-8")
    (tmp_path / "pic.png").write_bytes(make_png(4, 2, (0, 150, 0)))
    staging, snap = run(_write(tmp_path, "deck.html", FLOW_DECK))
    assert snap["kind"] == "html" and snap["layout"] == "blocks"
    assert snap["slide_selector"] == ".slide" and snap["warnings"] == []
    assert snap["renderer"].startswith("Chromium ")
    assert [s["title"] for s in snap["slides"]] == [
        "一枚目の見出し", "二枚目の見出し", "三枚目の見出し"]
    s1, s2, s3 = snap["slides"]
    # 1280x720 のスライドは、長辺 1920px の画像になる
    assert (s1["width"], s1["height"]) == (1920, 1080)
    assert s1["size"] == {"width": 1280, "height": 720, "unit": "px"}
    by_sel = {e["selector"]: e for e in s1["elements"]}
    box = by_sel["#box"]
    assert box["kind"] == "box" and box["box"] == [0.5, 0.5, 0.25, 0.25]
    assert _close(_pixel(staging, s1, *_center(box)), (200, 30, 30))
    # 相対パスの CSS と画像も読み込まれている
    pic = by_sel["#pic"]
    assert pic["kind"] == "image" and pic["alt"] == "絵" and pic["name"] == "pic.png"
    assert _close(_pixel(staging, s1, *_center(pic)), (0, 150, 0))
    lead = by_sel["#lead"]
    assert lead["kind"] == "text" and lead["text"] == "最初の大事な文です。"
    assert lead["html"] == '<p id="lead">'
    bold = by_sel["#lead > b:nth-of-type(1)"]
    assert bold["text"] == "大事な" and bold["parent"] == lead["id"]
    # スクリプトが動いた後の DOM を読む。表のセルは cell、見えない要素は入らない
    texts2 = {e["text"]: e for e in s2["elements"] if e.get("text")}
    assert "スクリプトが書いた項目" in texts2
    assert texts2["東京"]["kind"] == "cell" and texts2["東京"]["tag"] == "td"
    assert all("見えない文字" not in (e.get("text") or "") for e in s3["elements"])
    # 要素の箱はスライドの中の割合
    for s in snap["slides"]:
        for e in s["elements"]:
            x, y, w, h = e["box"]
            assert 0 <= x <= 1 and 0 <= y <= 1 and x + w <= 1.0001 and y + h <= 1.0001


STACKED_DECK = """<!doctype html><html><head><meta charset="utf-8">
<style>body{margin:0;background:#222;font-family:sans-serif}
#nav{height:60px;color:#fff}
.slide{display:none;width:800px;height:450px;margin:0 auto;background:#fff}
.slide.on{display:block}
.mark{width:200px;height:100px;margin:50px}
</style></head><body><div id="nav">ナビゲーション</div>
<div class="slide on"><h1>A のスライド</h1><div class="mark" style="background:rgb(200,30,30)"></div></div>
<div class="slide"><h1>B のスライド</h1><div class="mark" style="background:rgb(0,150,0)"></div></div>
<div class="slide"><h1>C のスライド</h1><div class="mark" style="background:rgb(30,60,200)"></div></div>
<script>
let i = 0; const all = document.querySelectorAll('.slide');
document.addEventListener('keydown', (e) => {
  if (e.key !== 'ArrowRight') return;
  all[i].classList.remove('on'); i = (i + 1) % all.length; all[i].classList.add('on');
});
</script></body></html>"""


def test_one_at_a_time_deck_is_stepped_through_with_keys(tmp_path, run):
    staging, snap = run(_write(tmp_path, "stacked.html", STACKED_DECK))
    assert snap["layout"] == "steps"
    # 最後の次は最初に戻るデッキ。同じ画面に戻ったら止まる
    assert [s["title"] for s in snap["slides"]] == [
        "A のスライド", "B のスライド", "C のスライド"]
    s2 = snap["slides"][1]
    assert (s2["width"], s2["height"]) == (1920, 1080)  # 画面（1280x720）ごと撮る
    texts = [e.get("text") for e in s2["elements"]]
    assert "ナビゲーション" in texts and "B のスライド" in texts
    assert "A のスライド" not in texts and "C のスライド" not in texts
    mark = next(e for e in s2["elements"] if e["selector"].endswith("div:nth-of-type(1)")
                and e["kind"] == "box")
    assert _close(_pixel(staging, s2, *_center(mark)), (0, 150, 0))


def test_slide_selector_crops_to_the_visible_slide(tmp_path, run):
    staging, snap = run(_write(tmp_path, "stacked.html", STACKED_DECK), selector=".slide")
    assert snap["layout"] == "steps" and snap["slide_selector"] == ".slide"
    assert len(snap["slides"]) == 3
    s3 = snap["slides"][2]
    assert s3["size"] == {"width": 800, "height": 450, "unit": "px"}
    assert (s3["width"], s3["height"]) == (1920, 1080)
    texts = [e.get("text") for e in s3["elements"]]
    assert "C のスライド" in texts and "ナビゲーション" not in texts
    mark = next(e for e in s3["elements"] if e["kind"] == "box")
    # 800x450 のスライドの中の、余白 50px・200x100 の箱
    assert mark["box"][2:] == [0.25, 0.22222]
    assert _close(_pixel(staging, s3, *_center(mark)), (30, 60, 200))
    with pytest.raises(deck.DeckError, match="slide_selector"):
        run(_write(tmp_path, "stacked.html", STACKED_DECK), selector="div[")


REVEAL_LIKE = """<!doctype html><html><head><meta charset="utf-8">
<style>body{margin:0}section{display:none;height:100vh}section.present{display:block}</style>
</head><body><div class="reveal"><div class="slides">
<section class="present"><h2>表紙</h2></section><section><h2>本論</h2></section>
<section><h2>まとめ</h2></section></div></div>
<script>
(function () {
  const all = Array.from(document.querySelectorAll('.slides > section'));
  let h = 0; const calls = [];
  const show = () => all.forEach((s, i) => s.classList.toggle('present', i === h));
  window.Reveal = {
    configure: (o) => { calls.push(o); document.title = 'fragments=' + o.fragments; },
    slide: (n) => { h = n; show(); },
    getIndices: () => ({h: h, v: 0, f: undefined}),
    isLastSlide: () => h === all.length - 1,
    next: () => { if (h < all.length - 1) { h++; show(); } },
  };
  // キーでは進まない（API を使っていることを確かめる）
})();
</script></body></html>"""


def test_reveal_decks_advance_through_the_api(tmp_path, run):
    _, snap = run(_write(tmp_path, "reveal.html", REVEAL_LIKE))
    assert snap["layout"] == "steps"
    assert [s["title"] for s in snap["slides"]] == ["表紙", "本論", "まとめ"]


def test_page_without_slides_is_captured_whole_with_a_note(tmp_path, run):
    body = "".join(f"<p>段落 {i} の文章です。</p>" for i in range(60))
    _, snap = run(_write(
        tmp_path, "article.html",
        f"<!doctype html><html><body style='margin:0'><h1>長い記事</h1>{body}</body></html>"))
    assert snap["layout"] == "page" and len(snap["slides"]) == 1
    assert "slide_selector" in snap["warnings"][0]
    s = snap["slides"][0]
    assert s["size"]["height"] > 720 and s["title"] == "長い記事"
    assert any(e.get("text") == "段落 59 の文章です。" for e in s["elements"])
    # 1画面に収まるページは、そのまま1枚（注意は付かない）
    _, single = run(_write(
        tmp_path, "single.html", "<html><body><h1>一枚だけ</h1></body></html>"))
    assert len(single["slides"]) == 1 and single["warnings"] == []


def test_render_failure_is_reported_and_leaves_nothing_behind(tmp_path):
    with pytest.raises(deck.DeckError, match="描画できませんでした"):
        deck_render.run(tmp_path / "missing.html", "html")
    assert not list(deck.decks_dir().glob(".staging-*"))


# ---------- pptx（LibreOffice が要る） ----------

def _soffice_available() -> bool:
    try:
        deck_pptx.find_soffice()
        return True
    except deck.DeckError:
        return False


needs_soffice = pytest.mark.skipif(
    not _soffice_available(), reason="LibreOffice（soffice）が無い")


@needs_soffice
def test_pptx_is_rendered_and_boxes_match_the_picture(tmp_path, run):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(10), Inches(5)
    s1 = prs.slides.add_slide(prs.slide_layouts[6])
    red = s1.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(6), Inches(1), Inches(2), Inches(1))
    red.fill.solid()
    red.fill.fore_color.rgb = RGBColor(200, 30, 30)
    red.line.fill.background()
    tb = s1.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(2))
    tb.text_frame.text = "First line\nSecond line"
    for p in tb.text_frame.paragraphs:
        p.runs[0].font.size = Pt(24)
    group = s1.shapes.add_group_shape()
    green = group.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(1), Inches(1), Inches(1), Inches(1))
    green.fill.solid()
    green.fill.fore_color.rgb = RGBColor(0, 150, 0)
    green.line.fill.background()
    group.left, group.top = Inches(6), Inches(3)
    group.width, group.height = Inches(3), Inches(1.5)
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    s2._element.set("show", "0")
    s2.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Hidden"
    path = tmp_path / "日本語の名前.pptx"
    prs.save(str(path))

    staging, snap = run(path, kind="pptx")
    assert snap["kind"] == "pptx" and "LibreOffice" in snap["renderer"]
    # 非表示スライドも描く（スライドの番号を pptx の並びと揃える）
    assert [(s["number"], s["hidden"]) for s in snap["slides"]] == [(1, False), (2, True)]
    s1d = snap["slides"][0]
    assert (s1d["width"], s1d["height"]) == (1920, 960)
    assert s1d["size"] == {"width": 9144000, "height": 4572000, "unit": "emu"}
    shapes = [e for e in s1d["elements"] if e["kind"] == "shape"]
    # 図形の箱の中心は、描かれた図形の色（グループで伸ばした子も）
    assert _close(_pixel(staging, s1d, *_center(shapes[0])), (200, 30, 30))
    child = next(e for e in shapes if e.get("parent"))
    assert child["box"] == [0.6, 0.6, 0.3, 0.3]
    assert _close(_pixel(staging, s1d, *_center(child)), (0, 150, 0))
    # 描画した文字の行が、図形の子の要素になる
    text = next(e for e in s1d["elements"] if e["kind"] == "text")
    lines = [e for e in s1d["elements"] if e["kind"] == "line"]
    assert [e["text"] for e in lines] == ["First line", "Second line"]
    assert all(e["parent"] == text["id"] for e in lines)
    tx, ty, tw, th = text["box"]
    for e in lines:
        cx, cy = _center(e)
        assert tx <= cx <= tx + tw and ty <= cy <= ty + th
    assert lines[0]["box"][1] < lines[1]["box"][1]
    assert snap["slides"][1]["title"] == "Hidden"
