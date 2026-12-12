"""稿をまたいだスライドの対応付けのテスト用の部品（手で作った稿を積む）。"""

from __future__ import annotations

from typing import Any

from hle_mcp import deck, storage
from tests.slides_util import GREEN, H, RED, W, paint


def el(eid: str, text: str = "", box=(0.1, 0.1, 0.3, 0.1), kind: str = "text",
       **extra: Any) -> dict[str, Any]:
    return {"id": eid, "kind": kind, "text": text, "box": list(box), **extra}


def slide(title: str, *elements: dict[str, Any], slide_id: int | None = None,
          hidden: bool = False) -> dict[str, Any]:
    out = {"title": title, "elements": list(elements), "hidden": hidden}
    if slide_id is not None:
        out["slide_id"] = slide_id
    return out


def write(directory, slides: list[dict[str, Any]]) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for n, s in enumerate(slides, start=1):
        name = deck.slide_file_name(n)
        color = RED if n % 2 else GREEN
        deck.write_png(directory / name, W, H, paint(W, H, [(0.1, 0.1, 0.5, 0.3, color)]))
        item = {"number": n, "image": name, "width": W, "height": H,
                "size": {"width": 12192000, "height": 6858000, "unit": "emu"},
                "title": s["title"], "hidden": s.get("hidden", False),
                "elements": s["elements"]}
        if s.get("slide_id") is not None:
            item["slide_id"] = s["slide_id"]
        out.append(item)
    snapshot = {"kind": "pptx", "renderer": "テスト用の描画",
                "source": "/ws/deck.pptx", "warnings": [], "slides": out}
    deck.write_deck(directory, snapshot)
    return snapshot


def session_with(*revisions: list[dict[str, Any]]) -> dict[str, Any]:
    """稿ごとのスライドの並びを順に積んだセッションを作る（最後が今の稿）。"""
    staging = deck.new_staging_dir()
    snap = write(staging, revisions[0])
    s = storage.create_session("", "対応付け", "/ws", mode="slides",
                               source_path="/ws/deck.pptx",
                               deck_summary=deck.summary(snap))
    deck.install(staging, s["id"], 0)
    for slides in revisions[1:]:
        add_revision(s["id"], slides)
    return storage.load_session(s["id"])


def add_revision(session_id: str, slides: list[dict[str, Any]]) -> dict[str, Any]:
    staging = deck.new_staging_dir()
    snap = write(staging, slides)
    index = len(storage.load_session(session_id)["revisions"])
    deck.install(staging, session_id, index)
    return storage.add_revision(session_id, "", deck_summary=deck.summary(snap))
