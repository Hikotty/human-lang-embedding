"""稿をまたいだスライドの対応付け（スライドレビュー）。

AI が修正稿を出すと、スライドが消えたり、並びが変わったり、作り直されたり
する。前の稿に付けたコメントを、前の稿のスライド番号と位置のまま今の稿に
重ねると、別のスライドの別の場所を指してしまう。そこで稿ごとのスナップ
ショット（deck.json）を比べて

- スライドの対応（前の稿の n 枚目 → 今の稿の m 枚目、または消えた）
- 要素の対応（図形・文字の行・セル。文字と種類と id で探す）

を求め、コメントを今の稿の位置へ移す。移せない（作り直されて枠が意味を
なさない）ときは位置を捨て、スライドへのコメントとして扱う。消えたスライドは
最後にあった稿の画像のまま「消えたスライド」として並べ続ける。

スライドの対応は、文字（見出しと葉の要素の文字の 2 文字組の集合の重なり）、
並び（要素の種類と箱を丸めた集合の重なり）、pptx の sldId（並べ替えても
変わらない）から点数を付け、高い組から貪欲に決める。稿の切り替わり 1 回分の
結果は data/decks/<ID>/r<稿>/from-prev.json に置き、次からはそれを読む。

このモジュールは常駐Webサーバーからも読み込むので、標準ライブラリだけを使う。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import deck as _deck

MAP_VERSION = 2
# これより低い点数の組は、別のスライドとみなす
SLIDE_MATCH_MIN = 0.4
# 要素の対応に要る点数
ELEMENT_MATCH_MIN = 0.6
# 囲んだ範囲を移すとき、中の要素の動きのばらつきがこれを超えたら作り直しとみなす
REGION_SPREAD_MAX = 0.04
# 文字の無い範囲を同じ位置に残すのは、スライドがほぼ同じときだけ
REGION_SAME_SLIDE_MIN = 0.85


# ---------- 比べるための材料 ----------
def _norm(text: Any) -> str:
    return " ".join(str(text or "").split())


def _bigrams(text: str) -> set[str]:
    t = text.replace(" ", "")
    if len(t) < 2:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _jaccard(a: set, b: set) -> float | None:
    if not a and not b:
        return None
    return len(a & b) / len(a | b)


def _parents(slide: dict[str, Any]) -> set[str]:
    return {e.get("parent") for e in slide.get("elements") or [] if e.get("parent")}


def _leaves(slide: dict[str, Any]) -> list[dict[str, Any]]:
    """子を持たない要素（図形の中の行、表の中のセルなど、文字のいちばん細かい単位）。"""
    parents = _parents(slide)
    return [e for e in slide.get("elements") or [] if e.get("id") not in parents]


def _box(el: dict[str, Any]) -> list[float] | None:
    b = el.get("box")
    if isinstance(b, list) and len(b) == 4 and all(
            isinstance(v, (int, float)) for v in b):
        return [float(v) for v in b]
    return None


class _SlideInfo:
    """スライド1枚の比べるための材料（文字の 2 文字組と、並びの署名）。"""

    def __init__(self, slide: dict[str, Any]) -> None:
        texts = [_norm(slide.get("title"))]
        texts += [_norm(e.get("text")) for e in _leaves(slide)]
        self.text = "\n".join(t for t in texts if t)
        self.grams = _bigrams(self.text)
        layout = set()
        for e in slide.get("elements") or []:
            b = _box(e)
            if b is None or e.get("kind") == "line" or e.get("parent"):
                continue
            layout.add((e.get("kind"),) + tuple(round(v * 25) for v in b))
        self.layout = layout
        self.slide_id = slide.get("slide_id")
        self.title = _norm(slide.get("title"))


def slide_score(a: _SlideInfo, b: _SlideInfo) -> float:
    """2 枚のスライドが同じスライドである見込み（大きいほど同じ。最大 1.6）。

    見出しが同じなら、中身を作り直していても同じスライドとみなせるよう大きく
    足す。sldId が同じなら少し足す（並べ替えても変わらないが、作り直した
    ファイルでは別のスライドに同じ番号が振られることがある）。
    """
    t = _jaccard(a.grams, b.grams)
    lay = _jaccard(a.layout, b.layout)
    if t is None and lay is None:
        score = 0.0
    elif t is None:
        score = lay or 0.0
    elif lay is None:
        score = t
    else:
        score = 0.75 * t + 0.25 * lay
    if a.title and a.title == b.title:
        score += 0.4
    if a.slide_id is not None and a.slide_id == b.slide_id:
        score += 0.2
    return score


# ---------- スライドの対応 ----------
def _has_content(deck: dict[str, Any]) -> bool:
    return any(s.get("elements") or _norm(s.get("title")) for s in deck["slides"])


def compute_slide_map(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """前の稿のスナップショット old から今の稿 new へのスライドの対応を求める。

    返す形: {"version", "slides": {"<前の番号>": 今の番号 | None},
             "scores": {"<前の番号>": 点数}}。None は消えたスライド。
    """
    olds = old["slides"]
    news = new["slides"]
    mapping: dict[str, int | None] = {str(s["number"]): None for s in olds}
    scores: dict[str, float] = {}
    if not _has_content(old) and not _has_content(new):
        # 要素も文字も無い（位置を読めなかった）稿どうしは、番号で対応させる
        numbers = {s["number"] for s in news}
        for s in olds:
            if s["number"] in numbers:
                mapping[str(s["number"])] = s["number"]
                scores[str(s["number"])] = 1.0
        return {"version": MAP_VERSION, "slides": mapping, "scores": scores}
    infos_old = [_SlideInfo(s) for s in olds]
    infos_new = [_SlideInfo(s) for s in news]
    pairs = []
    for i, a in enumerate(infos_old):
        for j, b in enumerate(infos_new):
            sc = slide_score(a, b)
            if sc < SLIDE_MATCH_MIN:
                continue
            # 同じ点数なら、並びの上の位置が近い組を先に（同じ見出しの量産スライド）
            pos = abs(i / max(len(olds), 1) - j / max(len(news), 1))
            pairs.append((-sc, pos, i, j, sc))
    pairs.sort()
    used_old: set[int] = set()
    used_new: set[int] = set()
    for _neg, _pos, i, j, sc in pairs:
        if i in used_old or j in used_new:
            continue
        used_old.add(i)
        used_new.add(j)
        mapping[str(olds[i]["number"])] = news[j]["number"]
        scores[str(olds[i]["number"])] = round(sc, 4)
    # 前後のスライドが対応しているのに、間の 1 枚どうしだけが対応しないときは、
    # 同じ場所のスライドを作り直したものとみなす（点数は 0 で、位置は移さない）。
    # 端のスライドは、内側の隣が対応していて、両方の稿で端にあるときに限る
    pair_of = dict(zip(*_pairs(mapping, olds, news)))
    last_old, last_new = len(olds) - 1, len(news) - 1
    for i in range(len(olds)):
        if i in pair_of:
            continue
        if i > 0 and i - 1 in pair_of:
            j = pair_of[i - 1] + 1
        elif i == 0:
            j = 0
        else:
            continue
        if j > last_new or j in pair_of.values():
            continue
        before_ok = (i == 0 and j == 0) or pair_of.get(i - 1) == j - 1
        after_ok = (i == last_old and j == last_new) or pair_of.get(i + 1) == j + 1
        has_neighbor = pair_of.get(i - 1) == j - 1 or pair_of.get(i + 1) == j + 1
        if not (before_ok and after_ok and has_neighbor):
            continue
        pair_of[i] = j
        mapping[str(olds[i]["number"])] = news[j]["number"]
        scores[str(olds[i]["number"])] = 0.0
    return {"version": MAP_VERSION, "slides": mapping, "scores": scores}


def _pairs(mapping: dict[str, int | None], olds: list, news: list) -> tuple[list, list]:
    """対応を、並びの位置（0 から）の組にする。"""
    index_new = {s["number"]: j for j, s in enumerate(news)}
    left, right = [], []
    for i, s in enumerate(olds):
        to = mapping.get(str(s["number"]))
        if to is not None:
            left.append(i)
            right.append(index_new[to])
    return left, right


def _map_path(session_id: str, revision: int) -> Path:
    return _deck.deck_dir(session_id, revision) / "from-prev.json"


def transition_map(session_id: str, revision: int,
                   decks: dict[int, dict[str, Any] | None]) -> dict[str, Any]:
    """稿 revision - 1 から revision へのスライドの対応（保存してあればそれを読む）。

    どちらかのスナップショットが無ければ、番号で対応させる（保存しない）。
    """
    old = decks.get(revision - 1)
    new = decks.get(revision)
    if old is None or new is None:
        numbers = {s["number"] for s in (new or {}).get("slides", [])}
        return {"version": MAP_VERSION, "scores": {}, "slides": {
            str(s["number"]): (s["number"] if s["number"] in numbers else None)
            for s in (old or {}).get("slides", [])}}
    path = _map_path(session_id, revision)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict) and saved.get("version") == MAP_VERSION and \
                isinstance(saved.get("slides"), dict):
            return saved
    except (OSError, ValueError):
        pass
    result = compute_slide_map(old, new)
    tmp = path.with_name(f".from-prev-{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)
    return result


# ---------- 要素の対応 ----------
def _identity(el: dict[str, Any]) -> Any:
    """稿をまたいでも同じになりうる要素の名札（pptx の図形 id、HTML のセレクタ）。"""
    return el.get("shape_id") if el.get("shape_id") is not None else el.get("selector")


def _iou(a: list[float], b: list[float]) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _center_gap(a: list[float], b: list[float]) -> float:
    return abs(a[0] + a[2] / 2 - b[0] - b[2] / 2) + abs(a[1] + a[3] / 2 - b[1] - b[3] / 2)


def match_element(el: dict[str, Any], slide: dict[str, Any]) -> dict[str, Any] | None:
    """前の稿の要素 el に当たる要素を、今の稿のスライド slide から探す。

    同じ種類の要素のうち、文字が同じ（か近い）もの、文字が無ければ同じ名札か
    同じ場所にあるものを選ぶ。見つからなければ None（作り直されたとみなす）。
    """
    box = _box(el)
    text = _norm(el.get("text"))
    grams = _bigrams(text)
    ident = _identity(el)
    best = None
    best_score = 0.0
    for cand in slide.get("elements") or []:
        if cand.get("kind") != el.get("kind"):
            continue
        cbox = _box(cand)
        ctext = _norm(cand.get("text"))
        same_ident = ident is not None and _identity(cand) == ident
        if text or ctext:
            if text == ctext:
                sc = 1.0
            elif text and ctext:
                sc = _jaccard(grams, _bigrams(ctext)) or 0.0
            else:
                sc = 0.0
            if same_ident:
                sc += 0.15
        elif same_ident:
            sc = 0.95
        elif box is not None and cbox is not None:
            sc = _iou(box, cbox)
        else:
            sc = 0.0
        if box is not None and cbox is not None:
            sc -= 0.05 * _center_gap(box, cbox)  # 同点なら近い方を
        if sc > best_score:
            best, best_score = cand, sc
    return best if best_score >= ELEMENT_MATCH_MIN else None


def move_region(box: list[float], old: dict[str, Any], new: dict[str, Any],
                score: float) -> list[float] | None:
    """囲んだ範囲 box を、前の稿のスライド old から今の稿 new へ移す。

    範囲に掛かる文字の要素を今の稿で探し、それらの動きがそろっていれば同じだけ
    動かす。見つからない要素があるか、動きがばらばらなら作り直しとみなして None。
    文字の無い範囲は、スライドがほぼ同じ（score が高い）ときだけ同じ位置に残す。
    """
    deltas = []
    for el in _leaves(old):
        b = _box(el)
        if b is None or not _norm(el.get("text")) or not _deck.boxes_intersect(b, box):
            continue
        m = match_element(el, new)
        mb = _box(m) if m else None
        if mb is None:
            return None
        deltas.append((mb[0] - b[0], mb[1] - b[1]))
    if not deltas:
        return list(box) if score >= REGION_SAME_SLIDE_MIN else None
    dx = [d[0] for d in deltas]
    dy = [d[1] for d in deltas]
    if max(dx) - min(dx) > REGION_SPREAD_MAX or max(dy) - min(dy) > REGION_SPREAD_MAX:
        return None
    mx, my = sum(dx) / len(dx), sum(dy) / len(dy)
    x = min(max(box[0] + mx, 0.0), 1.0 - box[2])
    y = min(max(box[1] + my, 0.0), 1.0 - box[3])
    return [round(x, 5), round(y, 5), box[2], box[3]]


# ---------- セッション全体 ----------
class DeckHistory:
    """セッションの全稿のスナップショットと、稿の切り替わりごとの対応。"""

    def __init__(self, session: dict[str, Any]) -> None:
        self.sid = session["id"]
        self.current = session["revisions"][-1]["index"]
        self.decks: dict[int, dict[str, Any] | None] = {}
        for rev in session["revisions"]:
            try:
                self.decks[rev["index"]] = _deck.load_deck(self.sid, rev["index"])
            except KeyError:
                self.decks[rev["index"]] = None
        self.maps = {r: transition_map(self.sid, r, self.decks)
                     for r in range(1, self.current + 1)}

    def slide(self, revision: int, number: int) -> dict[str, Any] | None:
        d = self.decks.get(revision)
        if not d:
            return None
        return next((s for s in d["slides"] if s.get("number") == number), None)

    def forward(self, revision: int, number: int) -> tuple[int, int | None]:
        """稿 revision の number 枚目が、今の稿で何枚目かを (今の稿, 番号) で返す。

        途中で消えていれば (最後にあった稿, None) を返す。
        """
        n: int | None = number
        for r in range(revision, self.current):
            to = self.maps[r + 1]["slides"].get(str(n))
            if to is None:
                return r, None
            n = to
        return self.current, n

    def ghosts(self) -> list[dict[str, Any]]:
        """消えたスライド（最後にあった稿の画像で並べ続ける）。

        after は今の稿で直前に来るスライドの番号（0 は先頭より前）。消えた
        スライドより前にあったスライドのうち、今の稿まで残ったものの後ろに置く。
        """
        out = []
        for r in range(0, self.current):
            d = self.decks.get(r)
            if not d:
                continue
            m = self.maps[r + 1]["slides"]
            for i, s in enumerate(d["slides"]):
                if m.get(str(s["number"])) is not None:
                    continue
                after = 0
                for prev in reversed(d["slides"][:i]):
                    _last, now = self.forward(r, prev["number"])
                    if now is not None:
                        after = now
                        break
                g = {k: s[k] for k in ("number", "image", "width", "height", "size",
                                       "title", "hidden", "elements") if k in s}
                g.update({"key": ghost_key(r, s["number"]), "ghost": True,
                          "revision": r, "after": after})
                out.append(g)
        return out

    def place(self, comment: dict[str, Any]) -> dict[str, Any] | None:
        """前の稿に付けたコメントの、今の稿での置き場所（今の稿のものは None）。

        返す形: {"key": 今の稿のスライドの番号（文字列）か消えたスライドの鍵,
                 "slide": その番号, "revision": そのスライドの稿,
                 "box": [x, y, 幅, 高さ] | None, "rot": 回転,
                 "element_id": 今の要素の id（要素コメントで見つかったとき）,
                 "lost": 位置を移せなかった（枠は出さない）, "moved": 番号が変わった}
        """
        r = comment.get("deck_revision", comment.get("revision"))
        n = comment.get("slide")
        if not isinstance(r, int) or not isinstance(n, int) or r >= self.current:
            return None
        target = comment.get("target")
        el: dict[str, Any] | None = None
        box: list[float] | None = None
        rot = 0
        if target == "element":
            view = comment.get("element") or {}
            s = self.slide(r, n)
            el = next((e for e in (s or {}).get("elements", [])
                       if e.get("id") == view.get("id")), None) or dict(view)
            box = _box(el)
            rot = el.get("rot") or 0
        elif target == "region":
            reg = comment.get("region") or {}
            try:
                box = [float(reg[k]) for k in ("x", "y", "width", "height")]
            except (KeyError, TypeError, ValueError):
                box = None
        lost = box is None and target in ("element", "region")
        start = n
        for k in range(r, self.current):
            to = self.maps[k + 1]["slides"].get(str(n))
            if to is None:
                return self._result(ghost_key(k, n), n, k, box, rot, el, lost,
                                    moved=n != start)
            old_s, new_s = self.slide(k, n), self.slide(k + 1, to)
            if not lost and old_s is not None and new_s is not None:
                score = self.maps[k + 1].get("scores", {}).get(str(n), 0.0)
                if el is not None:
                    el = match_element(el, new_s)
                    box = _box(el) if el else None
                    rot = (el or {}).get("rot") or 0
                elif box is not None:
                    box = move_region(box, old_s, new_s, score)
                lost = box is None and target in ("element", "region")
            n = to
        return self._result(str(n), n, self.current, box, rot, el, lost,
                            moved=n != start)

    @staticmethod
    def _result(key: str, number: int, revision: int, box: list[float] | None,
                rot: Any, el: dict[str, Any] | None, lost: bool,
                moved: bool) -> dict[str, Any]:
        out: dict[str, Any] = {"key": key, "slide": number, "revision": revision,
                               "box": None if lost else box, "rot": rot or 0,
                               "lost": lost, "moved": moved}
        if el is not None and not lost and el.get("id"):
            out["element_id"] = el["id"]
        return out

    def placements(self, comments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out = {}
        for c in comments:
            p = self.place(c)
            if p is not None:
                out[c["id"]] = p
        return out


def ghost_key(revision: int, number: int) -> str:
    return f"r{revision}s{number}"
