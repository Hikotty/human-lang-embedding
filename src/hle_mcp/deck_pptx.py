"""PowerPoint のファイル（.pptx）をスライドのスナップショットにする。

描画は LibreOffice に任せる（pptx → PDF）。PDF を pdfium で1枚ずつの画像に
し、要素の位置は pptx の中の XML（図形の位置と大きさ）から読む。描画と
要素の位置を別々に取るので、要素を読めない図形があっても、画像は必ず出る
（その場合も、ドラッグで囲む範囲のコメントは使える）。

要素は次の3種類から作る。
- 図形・画像・表・グラフ・コネクタ・グループ（スライドの XML の図形ツリー）
- 表のセル（表の列幅と行の高さから位置を割り出す）
- 文字の行（描画した PDF の文字の位置。図形の中の1行ずつを選べるようにする）

このモジュールは deck_render.py から別プロセスで呼ばれる。
"""

from __future__ import annotations

import ctypes
import math
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from . import deck
from .deck import DeckError

# 描画（pptx → PDF）を待つ秒数。大きなデッキや初回起動は時間がかかる
RENDER_TIMEOUT = float(os.environ.get("HLE_RENDER_TIMEOUT", "300"))
# 非表示スライドも PDF に出す（スライドの番号を pptx と揃えるため）。画像は
# 劣化させない。JSON の指定は LibreOffice 7.4 以降で使える
_PDF_FILTER = (
    'pdf:impress_pdf_Export:{'
    '"ExportHiddenSlides":{"type":"boolean","value":"true"},'
    '"UseLosslessCompression":{"type":"boolean","value":"true"},'
    '"ReduceImageResolution":{"type":"boolean","value":"false"}}'
)
_DEFAULT_SLIDE_SIZE = (9144000, 6858000)  # 4:3（sldSz が無いとき）
_SOFFICE_PATHS = (
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "~/Applications/LibreOffice.app/Contents/MacOS/soffice",
    r"C:\Program Files\LibreOffice\program\soffice.exe",
)
_BULLET = re.compile(r"^[•‣◦▪■□●○◆◇▶►➤✓✔·\-–—]\s+(?=\S)")


# ---------- LibreOffice ----------
def find_soffice() -> str:
    """LibreOffice の実行ファイルを探す（環境変数 HLE_SOFFICE で指定できる）。"""
    env = os.environ.get("HLE_SOFFICE")
    if env:
        path = shutil.which(env) or (env if Path(env).expanduser().is_file() else None)
        if not path:
            raise DeckError(f"HLE_SOFFICE の指す LibreOffice が見つかりません: {env}")
        return str(Path(path).expanduser())
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for cand in _SOFFICE_PATHS:
        p = Path(cand).expanduser()
        if p.is_file():
            return str(p)
    raise DeckError(
        "pptx の描画には LibreOffice が要りますが、見つかりません。"
        "インストールしてください（macOS: brew install --cask libreoffice）。"
        "別の場所にある場合は環境変数 HLE_SOFFICE に soffice のパスを指定します。"
    )


def _convert(soffice: str, src: Path, outdir: Path, pdf_filter: str) -> Path | None:
    profile = outdir / "lo-profile"
    cmd = [
        soffice, f"-env:UserInstallation={profile.as_uri()}",
        "--headless", "--norestore", "--convert-to", pdf_filter,
        "--outdir", str(outdir), str(src),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=RENDER_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise DeckError(
            f"LibreOffice の描画が {RENDER_TIMEOUT:g} 秒で終わりませんでした"
            "（環境変数 HLE_RENDER_TIMEOUT で延ばせます）") from None
    except OSError as e:
        raise DeckError(f"LibreOffice を起動できません: {e}") from e
    pdf = outdir / (src.stem + ".pdf")
    if pdf.is_file() and pdf.stat().st_size > 0:
        return pdf
    _convert.last_error = (  # type: ignore[attr-defined]
        (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()[-400:])
    return None


def convert_to_pdf(src: Path, workdir: Path) -> Path:
    """pptx を LibreOffice で PDF にする。

    入力は英数字の名前でコピーしてから渡す（日本語のパスや、PowerPoint が
    開いている間の排他で失敗しないように）。JSON の出力指定を知らない古い
    LibreOffice では、指定なしでやり直す（非表示スライドは出ない）。
    """
    soffice = find_soffice()
    work = workdir / ("deck" + src.suffix.lower())
    shutil.copyfile(src, work)
    pdf = _convert(soffice, work, workdir, _PDF_FILTER) \
        or _convert(soffice, work, workdir, "pdf")
    if pdf is None:
        detail = getattr(_convert, "last_error", "")
        raise DeckError(
            "LibreOffice が pptx を PDF にできませんでした"
            + (f": {detail}" if detail else ""))
    return pdf


# ---------- pptx の XML ----------
def _ln(el: ET.Element) -> str:
    tag = el.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(el: ET.Element | None, name: str) -> ET.Element | None:
    if el is None:
        return None
    for c in el:
        if _ln(c) == name:
            return c
    return None


def _children(el: ET.Element | None, name: str) -> list[ET.Element]:
    return [] if el is None else [c for c in el if _ln(c) == name]


def _rel_id(el: ET.Element) -> str:
    """関係の id（r:id）を読む。名前空間の無い id 属性（スライドの通し番号）とは別物。"""
    for k, v in el.attrib.items():
        if k.startswith("{") and k.rsplit("}", 1)[-1] == "id":
            return v
    return ""


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


class _Package:
    """pptx（zip）の中の XML と、部品どうしの関係（.rels）を読む。"""

    def __init__(self, path: Path):
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as e:
            raise DeckError(f"pptx として開けません: {e}") from e
        self.names = set(self.zip.namelist())

    def xml(self, part: str) -> ET.Element | None:
        if part not in self.names:
            return None
        try:
            return ET.fromstring(self.zip.read(part))
        except ET.ParseError:
            return None

    def rels(self, part: str) -> list[tuple[str, str, str]]:
        """part から出ている関係を (id, 種類の末尾, 相手の部品) で返す。"""
        base = posixpath.dirname(part)
        root = self.xml(posixpath.join(base, "_rels", posixpath.basename(part) + ".rels"))
        out = []
        for r in _children(root, "Relationship"):
            if r.get("TargetMode") == "External":
                continue
            target = r.get("Target", "")
            target = target.lstrip("/") if target.startswith("/") \
                else posixpath.normpath(posixpath.join(base, target))
            out.append((r.get("Id", ""), r.get("Type", "").rsplit("/", 1)[-1], target))
        return out

    def rel_of_type(self, part: str, kind: str) -> str | None:
        return next((t for _, k, t in self.rels(part) if k == kind), None)


def _xfrm(el: ET.Element | None) -> dict[str, float] | None:
    """<a:xfrm>（位置・大きさ・回転・反転）を読む。"""
    if el is None:
        return None
    off, ext = _child(el, "off"), _child(el, "ext")
    if off is None or ext is None:
        return None
    out = {
        "x": float(_int(off.get("x"))), "y": float(_int(off.get("y"))),
        "w": float(_int(ext.get("cx"))), "h": float(_int(ext.get("cy"))),
        "rot": _int(el.get("rot")) / 60000.0,
        "flip_h": el.get("flipH") in ("1", "true"),
        "flip_v": el.get("flipV") in ("1", "true"),
    }
    ch_off, ch_ext = _child(el, "chOff"), _child(el, "chExt")
    if ch_off is not None and ch_ext is not None:
        out.update(
            chx=float(_int(ch_off.get("x"))), chy=float(_int(ch_off.get("y"))),
            chw=float(_int(ch_ext.get("cx"))), chh=float(_int(ch_ext.get("cy"))))
    return out


def _shape_xfrm(sp: ET.Element) -> dict[str, float] | None:
    kind = _ln(sp)
    if kind == "graphicFrame":
        return _xfrm(_child(sp, "xfrm"))
    pr = _child(sp, "grpSpPr" if kind == "grpSp" else "spPr")
    return _xfrm(_child(pr, "xfrm"))


def _nv(sp: ET.Element) -> tuple[ET.Element | None, ET.Element | None]:
    """図形の名前などを持つ cNvPr と、プレースホルダーの指定 ph を返す。"""
    for c in sp:
        if _ln(c).startswith("nv"):
            return _child(c, "cNvPr"), _child(_child(c, "nvPr"), "ph")
    return None, None


_MASTER_TYPE = {"ctrTitle": "title", "subTitle": "body", "obj": "body", None: "body"}


def _placeholders(root: ET.Element | None) -> list[dict[str, Any]]:
    """レイアウト／マスターのプレースホルダーの位置を集める。"""
    out: list[dict[str, Any]] = []
    tree = _child(_child(root, "cSld"), "spTree")
    for sp in ([] if tree is None else tree.iter()):
        if _ln(sp) not in ("sp", "pic", "graphicFrame"):
            continue
        _, ph = _nv(sp)
        if ph is None:
            continue
        out.append({"type": ph.get("type"), "idx": ph.get("idx"),
                    "xfrm": _shape_xfrm(sp)})
    return out


def _inherited_xfrm(ph: ET.Element, layout: list[dict[str, Any]],
                    master: list[dict[str, Any]]) -> dict[str, float] | None:
    """位置を持たないプレースホルダーの位置を、レイアウト→マスターの順に探す。

    レイアウトとは idx（無ければ種類）で、マスターとは種類で対応する
    （タイトル系は title、本文系は body に寄せる）。
    """
    ptype, idx = ph.get("type"), ph.get("idx")
    hit = None
    if idx is not None:
        hit = next((p for p in layout if p["idx"] == idx), None)
    if hit is None:
        hit = next((p for p in layout if p["type"] == ptype and ptype), None)
    if hit is not None and hit["xfrm"] is not None:
        return hit["xfrm"]
    mtype = _MASTER_TYPE.get(hit["type"] if hit else ptype,
                             hit["type"] if hit else ptype)
    m = next((p for p in master
              if _MASTER_TYPE.get(p["type"], p["type"]) == mtype), None)
    return m["xfrm"] if m else None


def _text_of(body: ET.Element | None) -> str:
    """<p:txBody> / <a:txBody> の文字を、段落を改行でつないで返す。"""
    paras: list[str] = []
    for p in _children(body, "p"):
        parts: list[str] = []
        for node in p:
            name = _ln(node)
            if name in ("r", "fld"):
                t = _child(node, "t")
                parts.append(t.text or "" if t is not None else "")
            elif name == "br":
                parts.append("\n")
        paras.append("".join(parts))
    return "\n".join(paras).strip()


# ---------- 図形ツリー → 要素 ----------
_DRAWABLE = ("sp", "pic", "graphicFrame", "grpSp", "cxnSp")


def _geom(x: dict[str, float]) -> dict[str, float]:
    return {"cx": x["x"] + x["w"] / 2, "cy": x["y"] + x["h"] / 2,
            "w": x["w"], "h": x["h"], "rot": x["rot"]}


def _through(group: dict[str, Any], g: dict[str, float]) -> dict[str, float]:
    """グループの子の座標系で書かれた位置 g を、グループの親の座標系へ写す。

    グループは、子の座標系の箱（chOff / chExt）を自分の箱へ伸び縮みさせ、
    反転し、自分の中心のまわりに回す。
    """
    gg = group["geom"]
    sx = gg["w"] / group["chw"] if group["chw"] else 1.0
    sy = gg["h"] / group["chh"] if group["chh"] else 1.0
    lx = (g["cx"] - (group["chx"] + group["chw"] / 2)) * sx
    ly = (g["cy"] - (group["chy"] + group["chh"] / 2)) * sy
    if group["flip_h"]:
        lx = -lx
    if group["flip_v"]:
        ly = -ly
    rad = math.radians(gg["rot"])
    cos, sin = math.cos(rad), math.sin(rad)
    rot = -g["rot"] if group["flip_h"] != group["flip_v"] else g["rot"]
    return {"cx": gg["cx"] + lx * cos - ly * sin,
            "cy": gg["cy"] + lx * sin + ly * cos,
            "w": g["w"] * sx, "h": g["h"] * sy, "rot": rot + gg["rot"]}


class _SlideElements:
    """1枚のスライドの要素を、重なりの順（下から上）に集める。"""

    def __init__(self, width: float, height: float,
                 layout: list[dict[str, Any]], master: list[dict[str, Any]]):
        self.width, self.height = width, height
        self.layout, self.master = layout, master
        self.items: list[dict[str, Any]] = []
        self.title = ""

    def add(self, kind: str, geom: dict[str, float], chain: list[dict[str, Any]],
            parent: str | None, **fields: Any) -> dict[str, Any]:
        for group in reversed(chain):
            geom = _through(group, geom)
        rot = ((geom["rot"] + 180.0) % 360.0) - 180.0
        el: dict[str, Any] = {
            "id": f"e{len(self.items) + 1}", "kind": kind,
            "box": [
                round((geom["cx"] - geom["w"] / 2) / self.width, 5),
                round((geom["cy"] - geom["h"] / 2) / self.height, 5),
                round(geom["w"] / self.width, 5),
                round(geom["h"] / self.height, 5),
            ],
            "_abs": dict(geom, rot=rot),
        }
        if abs(rot) >= 0.01:
            el["rot"] = round(rot, 2)
        if parent:
            el["parent"] = parent
        for key, value in fields.items():
            if value not in (None, ""):
                el[key] = value[:deck.ELEMENT_TEXT_MAX] if isinstance(value, str) else value
        self.items.append(el)
        return el

    def walk(self, tree: ET.Element, chain: list[dict[str, Any]],
             parent: str | None) -> None:
        for node in tree:
            name = _ln(node)
            if name == "AlternateContent":
                # 新しい機能の図形（Choice）と、古いアプリ向けの代わりの絵（Fallback）。
                # 図形として読める方を使う
                choice, fallback = _child(node, "Choice"), _child(node, "Fallback")
                pick = choice if choice is not None and any(
                    _ln(c) in _DRAWABLE for c in choice) else fallback
                if pick is not None:
                    self.walk(pick, chain, parent)
                continue
            if name not in _DRAWABLE or len(self.items) >= deck.MAX_ELEMENTS:
                continue
            self._shape(node, name, chain, parent)

    def _shape(self, node: ET.Element, name: str, chain: list[dict[str, Any]],
               parent: str | None) -> None:
        nv, ph = _nv(node)
        if nv is not None and nv.get("hidden") in ("1", "true"):
            return
        x = _shape_xfrm(node)
        if x is None and ph is not None:
            x = _inherited_xfrm(ph, self.layout, self.master)
        common = {
            "name": nv.get("name") if nv is not None else None,
            "shape_id": _int(nv.get("id"), -1) if nv is not None else None,
            "alt": nv.get("descr") if nv is not None else None,
            "placeholder": (ph.get("type") or "body") if ph is not None else None,
        }
        if name == "grpSp":
            if x is None:
                self.walk(node, chain, parent)
                return
            el = self.add("group", _geom(x), chain, parent, **common)
            frame = {
                "geom": _geom(x), "flip_h": x["flip_h"], "flip_v": x["flip_v"],
                "chx": x.get("chx", x["x"]), "chy": x.get("chy", x["y"]),
                "chw": x.get("chw", x["w"]), "chh": x.get("chh", x["h"]),
            }
            self.walk(node, chain + [frame], el["id"])
            return
        if x is None:
            return  # 位置を決められない図形は要素にしない（画像には写っている）
        if name == "graphicFrame":
            self._graphic(node, x, chain, parent, common)
            return
        text = _text_of(_child(node, "txBody")) if name in ("sp", "cxnSp") else ""
        if name == "sp":
            if not text and ph is not None:
                return  # 空のプレースホルダーは描かれない
            kind = "text" if text else "shape"
        else:
            kind = "picture" if name == "pic" else "connector"
        if x["w"] <= 0 and x["h"] <= 0 and not text:
            return
        self.add(kind, _geom(x), chain, parent, text=text, **common)
        if text and ph is not None and ph.get("type") in ("title", "ctrTitle") \
                and not self.title:
            self.title = text.split("\n")[0]

    def _graphic(self, node: ET.Element, x: dict[str, float],
                 chain: list[dict[str, Any]], parent: str | None,
                 common: dict[str, Any]) -> None:
        data = _child(_child(node, "graphic"), "graphicData")
        tbl = _child(data, "tbl")
        if tbl is None:
            uri = (data.get("uri", "") if data is not None else "").rsplit("/", 1)[-1]
            kind = {"chart": "chart", "diagram": "diagram", "ole": "ole"}.get(uri, "graphic")
            self.add(kind, _geom(x), chain, parent, **common)
            return
        cols = [float(_int(c.get("w"))) for c in _children(_child(tbl, "tblGrid"), "gridCol")]
        trs = _children(tbl, "tr")
        rows = [float(_int(r.get("h"))) for r in trs]
        tw, th = sum(cols) or 1.0, sum(rows) or 1.0
        cells: list[tuple[int, int, str, dict[str, float]]] = []
        for ri, tr in enumerate(trs):
            # 結合されたセルも tc を1つずつ持つので、tc 1つが列1つに当たる
            for ci, tc in enumerate(_children(tr, "tc")):
                if ci >= len(cols) or tc.get("hMerge") or tc.get("vMerge"):
                    continue
                cspan = max(1, _int(tc.get("gridSpan"), 1))
                rspan = max(1, _int(tc.get("rowSpan"), 1))
                cells.append((ri, ci, _text_of(_child(tc, "txBody")), {
                    "x": x["x"] + sum(cols[:ci]) / tw * x["w"],
                    "y": x["y"] + sum(rows[:ri]) / th * x["h"],
                    "w": sum(cols[ci:ci + cspan]) / tw * x["w"],
                    "h": sum(rows[ri:ri + rspan]) / th * x["h"],
                    "rot": 0.0,
                }))
        lines: dict[int, list[str]] = {}
        for ri, _ci, text, _g in cells:
            lines.setdefault(ri, []).append(text.replace("\n", " "))
        table = self.add(
            "table", _geom(x), chain, parent,
            text="\n".join(" | ".join(v) for _, v in sorted(lines.items())), **common)
        for ri, ci, text, g in cells:
            if len(self.items) >= deck.MAX_ELEMENTS:
                break
            self.add("cell", _geom(g), chain, table["id"], text=text, row=ri, col=ci)


def _fonts_in(root: ET.Element | None) -> set[str]:
    """XML が名指ししているフォント（テーマの参照 +mj-lt などは除く）。"""
    out: set[str] = set()
    for el in ([] if root is None else root.iter()):
        if _ln(el) in ("latin", "ea"):
            face = el.get("typeface", "")
            if face and not face.startswith("+"):
                out.add(face)
    return out


def parse_pptx(src: Path) -> dict[str, Any]:
    """pptx の XML から、スライドの大きさ・順番・要素・指定フォントを読む。"""
    pkg = _Package(src)
    main = pkg.rel_of_type("", "officeDocument") or "ppt/presentation.xml"
    pres = pkg.xml(main)
    if pres is None:
        raise DeckError("pptx の中にプレゼンテーションの本体が見つかりません")
    size = _child(pres, "sldSz")
    width = float(_int(size.get("cx") if size is not None else None, _DEFAULT_SLIDE_SIZE[0]))
    height = float(_int(size.get("cy") if size is not None else None, _DEFAULT_SLIDE_SIZE[1]))
    rels = {rid: target for rid, _, target in pkg.rels(main)}
    fonts: set[str] = set()
    themes: set[str] = set()
    cache: dict[str, list[dict[str, Any]]] = {}

    def placeholders(part: str | None) -> list[dict[str, Any]]:
        if not part:
            return []
        if part not in cache:
            cache[part] = _placeholders(pkg.xml(part))
        return cache[part]

    slides: list[dict[str, Any]] = []
    for sld in _children(_child(pres, "sldIdLst"), "sldId"):
        part = rels.get(_rel_id(sld))
        root = pkg.xml(part) if part else None
        if root is None:
            continue
        layout = pkg.rel_of_type(part, "slideLayout")
        master = pkg.rel_of_type(layout, "slideMaster") if layout else None
        theme = pkg.rel_of_type(master, "theme") if master else None
        if theme:
            themes.add(theme)
        fonts |= _fonts_in(root)
        items = _SlideElements(width, height, placeholders(layout), placeholders(master))
        tree = _child(_child(root, "cSld"), "spTree")
        if tree is not None:
            items.walk(tree, [], None)
        # sldId の id はファイルの中でスライドごとに一意で、PowerPoint で並べ替えても
        # 変わらない（稿をまたいでスライドを対応付ける手がかりの1つ。deck_map.py）
        sid = sld.get("id")
        slides.append({
            "hidden": root.get("show") in ("0", "false"),
            "title": items.title, "elements": items.items,
            "slide_id": int(sid) if sid and sid.isdigit() else None,
        })
    for theme in themes:
        fonts |= _fonts_in(_child(_child(pkg.xml(theme), "themeElements"), "fontScheme"))
    return {"width": width, "height": height, "slides": slides, "fonts": fonts}


# ---------- PDF → 画像と文字の行 ----------
def _font_families(page: Any, raw: Any) -> set[str]:
    """そのページの文字が実際に使ったフォントの名前（取れなければ空）。"""
    out: set[str] = set()
    getter = getattr(raw, "FPDFFont_GetFamilyName", None)
    if getter is None:
        return out
    try:
        for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=4):
            font = raw.FPDFTextObj_GetFont(obj.raw)
            n = getter(font, None, 0)
            if n <= 1:
                continue
            buf = ctypes.create_string_buffer(n)
            getter(font, buf, n)
            out.add(buf.value.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001  フォント名は注意書きのためだけに使う
        return out
    return out


def rasterize(pdf_path: Path, out_dir: Path) -> dict[str, Any]:
    """PDF を1ページずつ PNG にし、ページごとの文字の矩形を返す。"""
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
    except ImportError as e:
        raise DeckError(
            f"pypdfium2 を読み込めません（uv sync を実行してください）: {e}") from e
    pdf = pdfium.PdfDocument(str(pdf_path))
    pages: list[dict[str, Any]] = []
    families: set[str] = set()
    try:
        producer = str(pdf.get_metadata_dict().get("Producer", ""))
        for i in range(len(pdf)):
            page = pdf[i]
            w, h = page.get_size()
            bitmap = page.render(
                scale=deck.SLIDE_IMAGE_EDGE / max(w, h), rev_byteorder=True)
            name = deck.slide_file_name(i + 1)
            if bitmap.n_channels != 3:
                raise DeckError("PDF の描画結果が RGB ではありません")
            deck.write_png(out_dir / name, bitmap.width, bitmap.height,
                           bitmap.buffer, bitmap.stride)
            textpage = page.get_textpage()
            rects: list[tuple[float, float, float, float, str]] = []
            for r in range(textpage.count_rects()):
                left, bottom, right, top = textpage.get_rect(r)
                text = textpage.get_text_bounded(left, bottom, right, top)
                if text.strip():
                    rects.append((left, bottom, right, top, text))
            families |= _font_families(page, raw)
            # 文字の矩形は (左, 上, 幅, 高さ, 文字) にして、スライドに対する割合で返す
            pages.append({
                "image": name, "width": bitmap.width, "height": bitmap.height,
                "rects": [(left / w, 1 - top / h, (right - left) / w,
                           (top - bottom) / h, text)
                          for left, bottom, right, top, text in rects],
            })
    finally:
        pdf.close()
    return {"pages": pages, "producer": producer, "families": families}


_LINE_PARENTS = ("text", "cell", "chart", "diagram", "graphic", "ole")


def _contains(el: dict[str, Any], x: float, y: float) -> bool:
    """点 (x, y)（EMU）が要素の箱の中か。回転した要素は、点の方を回し戻して調べる。"""
    g = el["_abs"]
    dx, dy = x - g["cx"], y - g["cy"]
    if g["rot"]:
        rad = math.radians(-g["rot"])
        dx, dy = (dx * math.cos(rad) - dy * math.sin(rad),
                  dx * math.sin(rad) + dy * math.cos(rad))
    return abs(dx) <= g["w"] / 2 and abs(dy) <= g["h"] / 2


def _norm(text: str) -> str:
    return "".join(text.split())


def attach_lines(elements: list[dict[str, Any]],
                 rects: list[tuple[float, float, float, float, str]],
                 width: float, height: float) -> None:
    """描画した文字を行にまとめ、その行を含む図形・セルの子の要素として足す。

    rects は pdfium が返す文字の矩形 (左, 上, 幅, 高さ, 文字) で、書体の切れ目や
    行頭の記号で分かれていて、文章の流れの順に並んでいる。同じ図形・セルの中で、
    直前の矩形と縦に半分以上重なり、その右端の近くから始まるものを、同じ行として
    つなぐ（図形ごとに分けるので、表の隣り合うセルの文字はつながらない）。

    図形の文字が1行だけで、行が図形の文字そのものなら足さない（図形を選べば
    足りる）。どの図形にも入らない行（レイアウトやマスターの文字、ページ番号など）
    は、親の無い要素として足す。
    """
    hosts = [el for el in elements if el["kind"] in _LINE_PARENTS]
    lines: list[dict[str, Any]] = []
    for x, y, w, h, text in rects:
        cx, cy = (x + w / 2) * width, (y + h / 2) * height
        inside = [el for el in hosts if _contains(el, cx, cy)]
        host = min(inside, key=lambda el: el["_abs"]["w"] * el["_abs"]["h"]) \
            if inside else None
        cur = lines[-1] if lines else None
        if cur is not None and cur["host"] is host:
            # 高さと隙間は、縦横の比が違う割合のままでは比べられないので EMU に直す
            top, bottom = cur["y"] * height, (cur["y"] + cur["h"]) * height
            overlap = min(bottom, (y + h) * height) - max(top, y * height)
            small = min(bottom - top, h * height)
            big = max(bottom - top, h * height)
            gap = (x - (cur["x"] + cur["w"])) * width
            if small > 0 and overlap >= small * 0.5 and -0.5 * big <= gap <= 2.5 * big:
                right = max(cur["x"] + cur["w"], x + w)
                low = max(cur["y"] + cur["h"], y + h)
                cur["y"] = min(cur["y"], y)
                cur["w"], cur["h"] = right - cur["x"], low - cur["y"]
                cur["text"] += text
                continue
        lines.append({"x": x, "y": y, "w": w, "h": h, "text": text, "host": host})
    n = 0
    for line in lines:
        if len(elements) >= deck.MAX_ELEMENTS:
            break
        text = _BULLET.sub("", " ".join(line["text"].split()))
        host = line["host"]
        if not text or (host is not None
                        and _norm(host.get("text", "")) == _norm(text)):
            continue
        if host is not None:
            # PDF から読んだ文字は、空白の入り方が pptx の文字と違うことがある。
            # 図形の文字の1行と同じなら、pptx の側の文字をそのまま使う
            # （AI がソースの中で探せるように）
            same = [src for src in str(host.get("text", "")).split("\n")
                    if _norm(_BULLET.sub("", src)) == _norm(text)]
            if same:
                text = same[0].strip()
        n += 1
        el: dict[str, Any] = {
            "id": f"t{n}", "kind": "line", "text": text[:deck.ELEMENT_TEXT_MAX],
            "box": [round(line[k], 5) for k in ("x", "y", "w", "h")],
        }
        if host is not None:
            el["parent"] = host["id"]
        elements.append(el)


def _font_warning(requested: set[str], used: set[str]) -> str:
    """指定されたフォントが描画に使われていなければ、その注意書きを返す。"""
    if not requested or not used:
        return ""

    def key(name: str) -> str:
        return re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]", "", name.lower())

    used_keys = [key(u) for u in used]
    missing = sorted(f for f in requested
                     if key(f) and not any(key(f) in u for u in used_keys))
    if not missing:
        return ""
    return (
        "指定フォント（" + "、".join(missing) + "）が描画に使われていません。"
        "このマシンに無いフォントは別のフォント（" + "、".join(sorted(used)[:6])
        + "）に置き換わるので、文字の幅や改行の位置が PowerPoint と違うことがあります。"
    )


def render(src: Path, out_dir: Path) -> dict[str, Any]:
    """pptx を描画して out_dir に画像を書き、deck.json の中身を返す。"""
    warnings: list[str] = []
    try:
        parsed: dict[str, Any] | None = parse_pptx(src)
    except DeckError:
        raise
    except Exception as e:  # noqa: BLE001  要素が読めなくても画像は出す
        parsed = None
        warnings.append(
            f"pptx の図形の位置を読めませんでした（{type(e).__name__}: {e}）。"
            "文字の行と、ドラッグで囲む範囲にはコメントできます。")
    with tempfile.TemporaryDirectory(prefix="hle-pptx-") as tmp:
        pdf = convert_to_pdf(src, Path(tmp))
        drawn = rasterize(pdf, out_dir)
    pages = drawn["pages"]
    if not pages:
        raise DeckError("スライドが1枚も描画されませんでした")
    slides_in = parsed["slides"] if parsed else []
    numbered = list(enumerate(slides_in, start=1))
    visible = [(n, s) for n, s in numbered if not s["hidden"]]
    if parsed and len(pages) == len(numbered):
        pairs = numbered
    elif parsed and len(pages) == len(visible):
        pairs = visible
        warnings.append(
            f"非表示スライド {len(numbered) - len(visible)} 枚は描画されていません"
            "（スライドの番号は pptx の並びのとおりです）。")
    else:
        if parsed:
            warnings.append(
                f"描画されたページ数（{len(pages)}）が pptx のスライド数"
                f"（{len(numbered)}）と合わないので、図形の位置は使っていません。")
        pairs = [(i, {"hidden": False, "title": "", "elements": []})
                 for i in range(1, len(pages) + 1)]
    width = parsed["width"] if parsed else float(pages[0]["width"])
    height = parsed["height"] if parsed else float(pages[0]["height"])
    slides = []
    for page, (number, info) in zip(pages, pairs):
        elements = info["elements"]
        attach_lines(elements, page["rects"], width, height)
        for el in elements:
            el.pop("_abs", None)
        title = info["title"] or next(
            (el["text"].split("\n")[0] for el in elements if el.get("text")), "")
        slides.append({
            "number": number, "image": page["image"],
            "width": page["width"], "height": page["height"],
            "size": {"width": int(width), "height": int(height),
                     "unit": "emu" if parsed else "px"},
            "title": title[:200], "hidden": bool(info["hidden"]),
            "elements": elements,
        })
        if info.get("slide_id") is not None:
            slides[-1]["slide_id"] = info["slide_id"]
    if parsed:
        note = _font_warning(parsed["fonts"], drawn["families"])
        if note:
            warnings.append(note)
    producer = drawn["producer"].split(" / ")[0].split(" (")[0] or "LibreOffice"
    return {
        "kind": "pptx", "renderer": producer + " + PDFium",
        "source": str(src), "warnings": warnings, "slides": slides,
    }
