"""スライドレビューのテスト用の部品。

描画エンジン（LibreOffice・Chromium）を使わずに、手で作ったスナップショット
（画像と要素の位置）でセッションを作る。画像は色分けした矩形だけの単純な絵で、
切り抜きの画素を確かめられるようにしてある。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hle_mcp import deck, storage

W, H = 640, 360
BG = (20, 24, 40)
RED = (200, 30, 30)
GREEN = (0, 150, 0)
BLUE = (30, 60, 200)


def paint(width: int, height: int, rects: list[tuple[float, float, float, float, tuple]],
          bg: tuple = BG) -> bytes:
    """背景色の上に、割合で指定した矩形を塗った RGB の画素列を作る。"""
    rows = [bytearray(bytes(bg) * width) for _ in range(height)]
    for x, y, w, h, color in rects:
        x0, x1 = round(x * width), round((x + w) * width)
        for row in rows[round(y * height):round((y + h) * height)]:
            row[x0 * 3:x1 * 3] = bytes(color) * (x1 - x0)
    return b"".join(bytes(r) for r in rows)


# スライド1: 赤い図形（文字2行を持つ）、緑の画像、表（セル2つ）、回転した図形
SLIDE1_ELEMENTS: list[dict[str, Any]] = [
    {"id": "e1", "kind": "text", "name": "Title 1", "shape_id": 2,
     "placeholder": "title", "text": "売上の推移", "box": [0.05, 0.05, 0.6, 0.12]},
    {"id": "e2", "kind": "text", "name": "TextBox 5", "shape_id": 6,
     "text": "一行目の文\n二行目の文", "box": [0.05, 0.25, 0.4, 0.3]},
    {"id": "e3", "kind": "picture", "name": "Picture 7", "shape_id": 8,
     "alt": "グラフの画像", "box": [0.55, 0.25, 0.3, 0.3]},
    {"id": "e4", "kind": "table", "name": "Table 9", "shape_id": 10,
     "text": "東京 | 100", "box": [0.05, 0.65, 0.5, 0.2]},
    {"id": "e5", "kind": "cell", "text": "東京", "row": 0, "col": 0,
     "parent": "e4", "box": [0.05, 0.65, 0.25, 0.2]},
    {"id": "e6", "kind": "cell", "text": "100", "row": 0, "col": 1,
     "parent": "e4", "box": [0.3, 0.65, 0.25, 0.2]},
    {"id": "e7", "kind": "shape", "name": "Arrow 11", "shape_id": 12,
     "box": [0.7, 0.7, 0.2, 0.1], "rot": 90},
    {"id": "t1", "kind": "line", "text": "一行目の文", "parent": "e2",
     "box": [0.07, 0.28, 0.2, 0.06]},
    {"id": "t2", "kind": "line", "text": "二行目の文", "parent": "e2",
     "box": [0.07, 0.36, 0.2, 0.06]},
]
SLIDE1_RECTS = [
    (0.05, 0.25, 0.4, 0.3, RED),
    (0.55, 0.25, 0.3, 0.3, GREEN),
    (0.05, 0.65, 0.5, 0.2, BLUE),
]


def make_deck(directory: Path, kind: str = "pptx", slides: int = 2,
              warnings: list[str] | None = None,
              slide_title: str = "売上の推移") -> dict[str, Any]:
    """directory に画像と deck.json を書き、その中身を返す。"""
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for n in range(1, slides + 1):
        name = deck.slide_file_name(n)
        rects = SLIDE1_RECTS if n == 1 else [(0.1, 0.1, 0.8, 0.2, GREEN)]
        deck.write_png(directory / name, W, H, paint(W, H, rects))
        elements = [dict(e) for e in SLIDE1_ELEMENTS] if n == 1 else [
            {"id": "e1", "kind": "text", "name": "Title 1", "shape_id": 2,
             "text": f"{n}枚目の見出し", "box": [0.1, 0.1, 0.8, 0.2]},
        ]
        out.append({
            "number": n, "image": name, "width": W, "height": H,
            "size": {"width": 12192000, "height": 6858000, "unit": "emu"},
            "title": slide_title if n == 1 else f"{n}枚目の見出し",
            "hidden": False, "elements": elements,
        })
    snapshot = {
        "kind": kind, "renderer": "テスト用の描画", "source": "/ws/deck.pptx",
        "warnings": warnings or [], "slides": out,
    }
    deck.write_deck(directory, snapshot)
    return snapshot


def slides_session(title: str = "スライドレビュー", **deck_args: Any) -> dict[str, Any]:
    """手で作ったスナップショットを持つスライドレビューのセッションを作る。"""
    staging = deck.new_staging_dir()
    snapshot = make_deck(staging, **deck_args)
    session = storage.create_session(
        "", title, "/ws", mode="slides", source_path="/ws/deck.pptx",
        deck_summary=deck.summary(snapshot))
    deck.install(staging, session["id"], 0)
    return session


def add_slides_revision(session_id: str, **deck_args: Any) -> dict[str, Any]:
    """新しい稿（描画し直したスナップショット）を足す。"""
    staging = deck.new_staging_dir()
    snapshot = make_deck(staging, **deck_args)
    index = len(storage.load_session(session_id)["revisions"])
    deck.install(staging, session_id, index)
    return storage.add_revision(
        session_id, "", source_path="/ws/deck-v2.pptx",
        deck_summary=deck.summary(snapshot))
