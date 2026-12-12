"""スライドレビュー（mode="slides"）の「デッキのスナップショット」を扱う。

スライド（.pptx）と HTML のスライドは、レビューを始めるときに1回だけ
本物の描画エンジン（LibreOffice / Chromium）で描き、1枚ごとの画像と、
要素の位置の一覧（deck.json）にして保存する。レビュー画面は画像の上に
要素の枠を重ねるだけで、対象のファイルを自分で描かない。こうすると

- どんなスライドでも、描画エンジンが描いたとおりに必ず表示できる
- AI に渡す範囲のスクリーンショットは、その画像の切り抜きなので表示と一致する
- HTML のスライドのスクリプトは、レビュー画面のブラウザでは一切動かない

保存先は data/decks/<セッションID>/r<稿の番号>/ で、中身は
deck.json と slide-001.png …。このモジュールは常駐Webサーバーからも
読み込むので、標準ライブラリ以外には依存しない（描画は deck_render.py が
別プロセスで行う）。

deck.json の形:
    {
      "kind": "pptx" | "html",
      "renderer": 描画に使ったエンジンの名前と版,
      "source": 入力ファイルの絶対パス,
      "warnings": [人間と AI に伝える注意],
      "slides": [
        {
          "number": 1 からの番号,
          "image": "slide-001.png", "width": 画像の幅px, "height": 画像の高さpx,
          "size": {"width": .., "height": .., "unit": "emu" | "px"},
          "title": 見出し, "hidden": 非表示スライドか（pptx）,
          "slide_id": pptx の sldId の id（並べ替えても変わらない。無いこともある）,
          "elements": [
            {"id": "e1", "kind": 種類, "text": 文字, "box": [x, y, 幅, 高さ],
             "rot": 回転（度。無ければ 0）, "parent": 親の要素の id, …}
          ]
        }
      ]
    }
box はスライドに対する割合（0〜1。左上が原点）。回転のある要素の box は
回す前の箱で、中心のまわりに rot 度だけ時計回りに回して重ねる。
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import zlib
from pathlib import Path
from typing import Any

from . import versioning

# スライドの画像の長辺（px）。AI が画像として読むことがあるので、
# 2000px を下回るようにする（storage.REGION_SHOT_MAX_EDGE の説明と同じ理由）
SLIDE_IMAGE_EDGE = 1920
# 1枚のスライドが持てる要素の上限（HTML は DOM が大きいことがある）
MAX_ELEMENTS = 2500
# 要素1つが持つ文字の上限（deck.json を大きくしすぎない）
ELEMENT_TEXT_MAX = 2000
DECK_KINDS = ("pptx", "html")
PPTX_EXTS = {".pptx", ".pptm", ".ppsx", ".potx"}
HTML_EXTS = {".html", ".htm"}

_ID_PATTERN = r"[A-Za-z0-9_-]{1,64}"
_SLIDE_FILE = re.compile(r"slide-\d{3,5}\.png")
_ELEMENT_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")


class DeckError(ValueError):
    """スライドを描画・保存できなかった（人間と AI に見せるメッセージを持つ）。"""


def decks_dir() -> Path:
    d = versioning.data_dir() / "decks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def session_dir(session_id: str) -> Path:
    if not re.fullmatch(_ID_PATTERN, str(session_id)):
        raise KeyError(f"不正なセッションID: {session_id!r}")
    return decks_dir() / session_id


def deck_dir(session_id: str, revision: int) -> Path:
    """稿ごとのスナップショットの置き場（まだ無くてもよい）。"""
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise KeyError(f"不正なリビジョン番号: {revision!r}")
    return session_dir(session_id) / f"r{revision}"


def slide_file_name(number: int) -> str:
    return f"slide-{number:03d}.png"


def new_staging_dir() -> Path:
    """描画の結果を書き出す一時の置き場を作る。

    描画が終わってから install で稿の置き場へ移す。途中で失敗しても、
    セッションに半端なスナップショットが残らない。
    """
    import uuid

    d = decks_dir() / f".staging-{uuid.uuid4().hex}"
    d.mkdir(parents=True)
    return d


def install(staging: Path, session_id: str, revision: int) -> Path:
    """描画済みの一時の置き場を、その稿のスナップショットとして置く。"""
    dest = deck_dir(session_id, revision)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    staging.replace(dest)
    return dest


def discard(staging: Path) -> None:
    shutil.rmtree(staging, ignore_errors=True)


def write_deck(directory: Path, deck: dict[str, Any]) -> None:
    (directory / "deck.json").write_text(
        json.dumps(deck, ensure_ascii=False), encoding="utf-8")


def read_deck(directory: Path) -> dict[str, Any]:
    try:
        deck = json.loads((directory / "deck.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyError("スライドのスナップショットが見つかりません") from None
    if not isinstance(deck, dict) or not isinstance(deck.get("slides"), list):
        raise KeyError("スライドのスナップショットが壊れています")
    return deck


def load_deck(session_id: str, revision: int) -> dict[str, Any]:
    """稿のスナップショット（deck.json）を返す。無ければ KeyError。"""
    return read_deck(deck_dir(session_id, revision))


def slide_image_path(session_id: str, revision: int, name: str) -> Path:
    """スライドの画像のパスを返す（名前は slide-NNN.png だけを受け付ける）。"""
    if not _SLIDE_FILE.fullmatch(str(name)):
        raise KeyError(f"ファイルが見つかりません: {name}")
    path = deck_dir(session_id, revision) / name
    if not path.is_file():
        raise KeyError(f"ファイルが見つかりません: {name}")
    return path


def find_slide(deck: dict[str, Any], number: Any) -> dict[str, Any]:
    """番号（1 から）でスライドを探す。無ければ ValueError。"""
    if isinstance(number, bool) or not isinstance(number, int):
        raise ValueError("slide にはスライドの番号（1 からの整数）を指定してください")
    for s in deck["slides"]:
        if s.get("number") == number:
            return s
    raise ValueError(
        f"スライド {number} はありません（全 {len(deck['slides'])} 枚）")


def find_element(slide: dict[str, Any], element_id: Any) -> dict[str, Any]:
    if not isinstance(element_id, str) or not _ELEMENT_ID.fullmatch(element_id):
        raise ValueError(f"不正な要素のID: {element_id!r}")
    for el in slide.get("elements", []):
        if el.get("id") == element_id:
            return el
    raise ValueError(
        f"スライド {slide.get('number')} に要素 {element_id} はありません")


# 要素について AI に渡す項目（box と id のほかに、ソースの中で探す手がかり）
_VIEW_KEYS = (
    "id", "kind", "name", "text", "box", "rot",
    # pptx: 図形の id と名前（python-pptx の shape.shape_id / shape.name）、
    # プレースホルダーの種類、表のセルの行と列（0 から）
    "shape_id", "placeholder", "alt", "row", "col",
    # html: 要素を指す CSS セレクタ、タグ名、開始タグ
    "selector", "tag", "html",
)
_VIEW_TEXT_MAX = 600


def element_view(slide: dict[str, Any], el: dict[str, Any]) -> dict[str, Any]:
    """要素1つを、コメントに保存して AI に渡す形にする。

    親（その要素を含む図形・表など）があれば、その名前と id も添える。
    pptx の文字の行は図形ではないので、どの図形の中の行かを AI が
    たどれるようにするため。
    """
    view: dict[str, Any] = {}
    for key in _VIEW_KEYS:
        if el.get(key) not in (None, "", []):
            view[key] = el[key]
    if isinstance(view.get("text"), str) and len(view["text"]) > _VIEW_TEXT_MAX:
        view["text"] = view["text"][:_VIEW_TEXT_MAX - 1] + "…"
    parent_id = el.get("parent")
    if parent_id:
        parent = next(
            (p for p in slide.get("elements", []) if p.get("id") == parent_id),
            None)
        if parent is not None:
            pv: dict[str, Any] = {}
            for key in ("id", "kind", "name", "shape_id", "placeholder",
                        "selector", "row", "col"):
                if parent.get(key) not in (None, "", []):
                    pv[key] = parent[key]
            view["parent"] = pv
    return view


def element_label(el: dict[str, Any], limit: int = 120) -> str:
    """要素の見出し（コメントのカードに出す短い名前）。"""
    text = " ".join(str(el.get("text") or "").split())
    # 文字が無ければ、代替テキスト（人間が付けた説明）、図形の名前の順に使う
    label = text or str(el.get("alt") or el.get("name") or el.get("tag")
                        or el.get("kind") or "要素")
    return label if len(label) <= limit else label[: limit - 1] + "…"


def boxes_intersect(a: list[float], b: list[float]) -> bool:
    return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
            and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


def region_texts(slide: dict[str, Any], box: list[float]) -> list[str]:
    """囲んだ範囲に掛かる要素の文字（AI がソースを探す手がかり）を返す。

    子を持つ要素（図形の中の行、表の中のセルなど）は、子の文字だけを使う。
    親の文字には範囲の外の行も入っているため。
    """
    elements = slide.get("elements", [])
    parents = {el.get("parent") for el in elements if el.get("parent")}
    out: list[str] = []
    seen: set[str] = set()
    for el in elements:
        text = " ".join(str(el.get("text") or "").split())
        if not text or el.get("id") in parents or text in seen:
            continue
        box_el = el.get("box")
        if not isinstance(box_el, list) or len(box_el) != 4:
            continue
        if not boxes_intersect(box_el, box):
            continue
        seen.add(text)
        out.append(text)
    return out


def write_png(path: Path, width: int, height: int, rgb: bytes,
              stride: int | None = None) -> None:
    """8bit RGB の画素列を PNG に書き出す（Pillow に依存しないため自前で書く）。

    stride は1行のバイト数（行末に詰め物があるとき。既定は width * 3）。
    """
    row_len = width * 3
    stride = stride or row_len
    view = memoryview(rgb)
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # フィルタなし
        start = y * stride
        raw += view[start:start + row_len]

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b""))


def summary(deck: dict[str, Any]) -> dict[str, Any]:
    """セッションのリビジョンに持たせる、スナップショットの要約。"""
    return {
        "kind": deck.get("kind", ""),
        "renderer": deck.get("renderer", ""),
        "slide_count": len(deck.get("slides", [])),
        "warnings": list(deck.get("warnings", [])),
    }


def detect_kind(path: Path) -> str | None:
    """拡張子から、スライドとして描画できる種類を返す（できなければ None）。"""
    ext = path.suffix.lower()
    if ext in PPTX_EXTS:
        return "pptx"
    if ext in HTML_EXTS:
        return "html"
    return None
