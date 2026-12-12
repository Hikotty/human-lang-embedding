"""本物の描画（LibreOffice・Chromium）で作った稿どうしで、スライドと要素を対応付けるテスト。

pptx は PowerPoint と同じように、1 つのファイルでスライドを並べ替え・削除し、
図形を動かした版を作る（sldId は変わらない）。HTML のスライドは、作り直した
ファイル（id も並びも変わる）で確かめる。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hle_mcp import deck, deck_map, deck_render
from tests.test_slides_render import needs_soffice


@pytest.fixture()
def render():
    stagings = []

    def _render(src: Path, kind: str):
        staging, snapshot = deck_render.run(src, kind, "")
        stagings.append(staging)
        return snapshot

    yield _render
    for s in stagings:
        deck.discard(s)


def _text_el(slide: dict, text: str) -> dict:
    return next(e for e in slide["elements"]
                if e.get("kind") != "line" and text in (e.get("text") or ""))


@needs_soffice
def test_pptx_reorder_delete_and_move(tmp_path, render):
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    for title, body in [("表紙", "2026年度の計画"), ("売上の推移", "東京は前年より 12% 伸びた"),
                        ("まとめ", "次の一手は値上げの検討")]:
        s = prs.slides.add_slide(prs.slide_layouts[5])
        s.shapes.title.text = title
        tb = s.shapes.add_textbox(Inches(1), Inches(2.5), Inches(8), Inches(1))
        tb.text_frame.text = body
        tb.text_frame.paragraphs[0].runs[0].font.size = Pt(28)
    v1 = tmp_path / "v1.pptx"
    prs.save(v1)

    prs = Presentation(v1)
    ids = prs.slides._sldIdLst
    items = list(ids)
    ids.remove(items[2])                      # まとめを消す
    ids.remove(items[1])
    ids.insert(0, items[1])                   # 売上を先頭へ
    sales = prs.slides[0]
    box = next(sh for sh in sales.shapes if sh.has_text_frame and "東京" in sh.text_frame.text)
    box.top = Inches(4.5)                     # 本文を下へ
    v2 = tmp_path / "v2.pptx"
    prs.save(v2)

    old, new = render(v1, "pptx"), render(v2, "pptx")
    assert [s["title"] for s in new["slides"]] == ["売上の推移", "表紙"]
    m = deck_map.compute_slide_map(old, new)
    assert m["slides"] == {"1": 2, "2": 1, "3": None}
    before = _text_el(old["slides"][1], "東京")
    after = deck_map.match_element(before, new["slides"][0])
    assert after is not None and "東京" in after["text"]
    assert after["box"][1] > before["box"][1] + 0.2
    # 描画した文字の行（kind=line）も、動いた先の行へ対応する
    line = next(e for e in old["slides"][1]["elements"]
                if e.get("kind") == "line" and e.get("parent") == before["id"])
    # sldId が残っている（並べ替えても変わらない）
    assert old["slides"][1]["slide_id"] == new["slides"][0]["slide_id"]
    moved = deck_map.match_element(line, new["slides"][0])
    assert moved is not None and moved["box"][1] > line["box"][1] + 0.2


HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
body{{margin:0;font-family:sans-serif}}
.slide{{width:1280px;height:720px;position:relative;background:#fff}}
.slide p{{position:absolute;left:80px;font-size:40px;margin:0}}
</style></head><body>{slides}</body></html>"""


def _html(tmp_path: Path, name: str, slides: list[tuple[str, str, int]]) -> Path:
    body = "".join(
        f'<section class="slide" id="s{i}"><h1>{t}</h1><p style="top:{top}px">{b}</p></section>'
        for i, (t, b, top) in enumerate(slides))
    p = tmp_path / name
    p.write_text(HTML.format(slides=body), encoding="utf-8")
    return p


def test_html_rebuilt_deck_is_mapped(tmp_path, render):
    v1 = _html(tmp_path, "v1.html", [("表紙", "2026年度の計画", 300),
                                     ("売上の推移", "東京は前年より 12% 伸びた", 300),
                                     ("まとめ", "次の一手は値上げの検討", 300)])
    v2 = _html(tmp_path, "v2.html", [("売上の推移", "東京は前年より 12% 伸びた", 500),
                                     ("表紙", "2026年度の計画", 300)])
    old, new = render(v1, "html"), render(v2, "html")
    m = deck_map.compute_slide_map(old, new)
    assert m["slides"] == {"1": 2, "2": 1, "3": None}
    before = _text_el(old["slides"][1], "東京")
    after = deck_map.match_element(before, new["slides"][0])
    assert after is not None and after["box"][1] > before["box"][1] + 0.2
