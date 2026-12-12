"""稿をまたいだスライドとコメントの対応付け（deck_map）のテスト。"""

from __future__ import annotations

import json

import pytest

from hle_mcp import deck, deck_map, feedback, storage
from tests.deck_history_util import add_revision, el, session_with, slide

# 3 枚の稿: 表紙、売上（図形と文字）、まとめ
A = slide("表紙", el("e1", "2026年度の計画", (0.1, 0.4, 0.8, 0.2)))
B = slide("売上の推移",
          el("e1", "売上の推移", (0.05, 0.05, 0.6, 0.1)),
          el("e2", "東京は前年より 12% 伸びた", (0.05, 0.3, 0.5, 0.1)),
          el("e3", "", (0.6, 0.3, 0.3, 0.4), kind="picture", shape_id=8))
C = slide("まとめ", el("e1", "次の一手は値上げの検討", (0.1, 0.3, 0.8, 0.2)))


def b_moved_down(dy=0.2):
    """B と同じ中身で、本文と画像を下へずらしたもの。"""
    return slide("売上の推移",
                 el("e1", "売上の推移", (0.05, 0.05, 0.6, 0.1)),
                 el("e7", "東京は前年より 12% 伸びた", (0.05, 0.3 + dy, 0.5, 0.1)),
                 el("e8", "", (0.6, 0.3 + dy, 0.3, 0.4), kind="picture", shape_id=8))


# ---------- スライドの対応 ----------

def test_reordered_and_deleted_slides_are_mapped():
    m = deck_map.compute_slide_map({"slides": _numbered([A, B, C])},
                                   {"slides": _numbered([B, A])})
    assert m["slides"] == {"1": 2, "2": 1, "3": None}


def test_edited_text_still_maps_but_other_slide_does_not():
    edited = slide("売上の推移（改訂）",
                   el("e1", "売上の推移（改訂）", (0.05, 0.05, 0.6, 0.1)),
                   el("e2", "東京は前年より 12% 伸びた", (0.05, 0.3, 0.5, 0.1)))
    other = slide("採用計画", el("e1", "エンジニアを 5 人採用する", (0.1, 0.3, 0.8, 0.2)))
    m = deck_map.compute_slide_map({"slides": _numbered([B])},
                                   {"slides": _numbered([other, edited])})
    assert m["slides"] == {"1": 2}
    m = deck_map.compute_slide_map({"slides": _numbered([B])},
                                   {"slides": _numbered([other])})
    assert m["slides"] == {"1": None}


def test_same_title_slides_keep_their_order():
    """見出しだけの同じスライドが並ぶときは、並びの近い組を選ぶ。"""
    s1 = slide("演習", el("e1", "演習"))
    m = deck_map.compute_slide_map({"slides": _numbered([A, s1, s1])},
                                   {"slides": _numbered([s1, s1])})
    assert m["slides"] == {"1": None, "2": 1, "3": 2}


def test_slide_rebuilt_in_place_maps_with_zero_score():
    """前後が対応していて間の 1 枚だけ別物なら、作り直しとみなす（位置は移さない）。"""
    other = slide("採用計画", el("e1", "エンジニアを 5 人採用する", (0.1, 0.3, 0.8, 0.2)))
    m = deck_map.compute_slide_map({"slides": _numbered([A, B, C])},
                                   {"slides": _numbered([A, other, C])})
    assert m["slides"] == {"1": 1, "2": 2, "3": 3}
    assert m["scores"]["2"] == 0.0
    # 末尾の 1 枚が別物になったときも同じ
    m = deck_map.compute_slide_map({"slides": _numbered([A, B])},
                                   {"slides": _numbered([A, other])})
    assert m["slides"] == {"1": 1, "2": 2}
    s = session_with([A, B, C])
    c = storage.add_slide_comment(s["id"], "element", 2, "根拠は？", element_id="e2")
    add_revision(s["id"], [A, other, C])
    p = deck_map.DeckHistory(storage.load_session(s["id"])).place(c)
    assert (p["key"], p["lost"], p["box"]) == ("2", True, None)


def test_slide_id_breaks_ties():
    s1 = slide("演習", el("e1", "演習"), slide_id=300)
    s2 = slide("演習", el("e1", "演習"), slide_id=301)
    m = deck_map.compute_slide_map({"slides": _numbered([s1, s2])},
                                   {"slides": _numbered([s2, s1])})
    assert m["slides"] == {"1": 2, "2": 1}


def test_decks_without_elements_map_by_number():
    empty = slide("")
    m = deck_map.compute_slide_map({"slides": _numbered([empty, empty, empty])},
                                   {"slides": _numbered([empty, empty])})
    assert m["slides"] == {"1": 1, "2": 2, "3": None}


# ---------- 要素と範囲 ----------

def test_match_element_by_text_kind_and_identity():
    new = _numbered([b_moved_down()])[0]
    assert deck_map.match_element(B["elements"][1], new)["id"] == "e7"
    # 文字の無い画像は、図形の id で
    assert deck_map.match_element(B["elements"][2], new)["id"] == "e8"
    # 種類が違えば対応させない
    assert deck_map.match_element(dict(B["elements"][1], kind="cell"), new) is None
    # 文字が消えていれば作り直し
    gone = slide("売上の推移", el("e1", "売上の推移", (0.05, 0.05, 0.6, 0.1)))
    assert deck_map.match_element(B["elements"][1], _numbered([gone])[0]) is None


def test_move_region_follows_text_or_gives_up():
    old, new = _numbered([B])[0], _numbered([b_moved_down(0.2)])[0]
    region = [0.04, 0.28, 0.4, 0.12]   # 本文の行に掛かる
    assert deck_map.move_region(region, old, new, 0.9) == pytest.approx(
        [0.04, 0.48, 0.4, 0.12])
    # 範囲の中の文字が別々の向きに動いたら、作り直しとみなす
    split = slide("売上の推移",
                  el("e1", "売上の推移", (0.05, 0.6, 0.6, 0.1)),
                  el("e2", "東京は前年より 12% 伸びた", (0.05, 0.3, 0.5, 0.1)))
    assert deck_map.move_region([0.0, 0.0, 0.7, 0.45], old,
                                _numbered([split])[0], 0.9) is None
    # 文字の無い範囲は、スライドがほぼ同じときだけ同じ位置に残す
    blank = [0.62, 0.32, 0.1, 0.1]
    assert deck_map.move_region(blank, old, new, 0.95) == blank
    assert deck_map.move_region(blank, old, new, 0.5) is None


# ---------- セッション全体 ----------

def test_placements_follow_moves_deletes_and_rebuilds():
    s = session_with([A, B, C])
    sid = s["id"]
    on_text = storage.add_slide_comment(sid, "element", 2, "数字の根拠は？", element_id="e2")
    on_pic = storage.add_slide_comment(sid, "element", 2, "画像を差し替え", element_id="e3")
    on_c = storage.add_slide_comment(sid, "slide", 3, "まとめが弱い")
    rebuilt_a = slide("表紙", el("e5", "新しい表紙の文", (0.5, 0.7, 0.4, 0.1)))
    on_a = storage.add_slide_comment(sid, "region", 1, "ここ", region={
        "x": 0.1, "y": 0.4, "width": 0.5, "height": 0.2},
        screenshot=_png())
    add_revision(sid, [b_moved_down(), rebuilt_a])
    s = storage.load_session(sid)
    h = deck_map.DeckHistory(s)
    p = h.placements(s["comments"])
    assert p[on_text["id"]] == {
        "key": "1", "slide": 1, "revision": 1, "box": [0.05, 0.5, 0.5, 0.1],
        "rot": 0, "lost": False, "moved": True, "element_id": "e7"}
    assert p[on_pic["id"]]["element_id"] == "e8"
    assert p[on_c["id"]]["key"] == "r0s3" and p[on_c["id"]]["revision"] == 0
    # 作り直された表紙の範囲は、位置を移せない（枠を出さない）
    assert p[on_a["id"]]["key"] == "2" and p[on_a["id"]]["lost"] is True
    assert p[on_a["id"]]["box"] is None
    # 消えたスライドは、直前にあったスライド（B）の今の位置の後ろに並ぶ
    ghosts = h.ghosts()
    assert [(g["key"], g["after"], g["title"]) for g in ghosts] == [("r0s3", 1, "まとめ")]
    # 対応は稿の置き場に保存し、次からはそれを読む
    saved = json.loads((deck.deck_dir(sid, 1) / "from-prev.json").read_text())
    assert saved["slides"] == {"1": 2, "2": 1, "3": None}


def test_placements_chain_over_revisions_and_ghosts_stay():
    s = session_with([A, B, C], [B, A, C], [C, B])
    c = storage.load_session(s["id"])
    h = deck_map.DeckHistory(c)
    assert h.forward(0, 2) == (2, 2)     # B: 2 → 1 → 2
    assert h.forward(0, 1) == (1, None)  # A: 1 → 2 → 消えた
    assert [g["key"] for g in h.ghosts()] == ["r1s2"]
    assert h.ghosts()[0]["after"] == 2   # 第2稿で A の前にあった B の後ろ


def test_comment_on_ghost_slide():
    s = session_with([A, B, C], [A, B])
    sid = s["id"]
    c = storage.add_slide_comment(sid, "element", 3, "消したのは良い", element_id="e1",
                                  deck_revision=0)
    assert c["deck_revision"] == 0 and c["slide"] == 3 and c["revision"] == 1
    assert c["quote"] == "次の一手は値上げの検討"
    h = deck_map.DeckHistory(storage.load_session(sid))
    assert h.place(c)["key"] == "r0s3"
    # 消えていないスライドや、今の稿の番号は受け付けない
    with pytest.raises(ValueError, match="消えたスライドではありません"):
        storage.add_slide_comment(sid, "slide", 1, "x", deck_revision=0)
    with pytest.raises(ValueError, match="不正な稿の番号"):
        storage.add_slide_comment(sid, "slide", 3, "x", deck_revision=1)


def test_feedback_tells_where_comments_are_now():
    s = session_with([A, B, C])
    sid = s["id"]
    moved = storage.add_slide_comment(sid, "element", 2, "根拠は？", element_id="e2")
    gone = storage.add_slide_comment(sid, "slide", 3, "まとめが弱い")
    add_revision(sid, [b_moved_down(), A])
    ghost = storage.add_slide_comment(sid, "slide", 3, "消してよい", deck_revision=0)
    fb = feedback.build_feedback(storage.load_session(sid))
    views = {v["id"]: v for v in fb["comments"]}
    assert views[moved["id"]]["slide"] == 2
    assert views[moved["id"]]["now"]["slide"] == 1
    assert views[moved["id"]]["now"]["element"]["id"] == "e7"
    assert views[moved["id"]]["slide_image"].endswith("/r1/slide-001.png")
    assert views[gone["id"]]["now"] == {"deleted": True, "last_revision": 0, "slide": 3}
    assert views[gone["id"]]["slide_image"].endswith("/r0/slide-003.png")
    assert views[ghost["id"]]["deck_revision"] == 0
    assert views[ghost["id"]]["now"]["deleted"] is True
    assert "now.deleted" in fb["note"]


def test_deck_api_returns_ghosts_and_placements(web_port):
    import urllib.request

    s = session_with([A, B, C])
    c = storage.add_slide_comment(s["id"], "slide", 3, "まとめが弱い")
    add_revision(s["id"], [B, A])
    with urllib.request.urlopen(
            f"http://127.0.0.1:{web_port}/api/sessions/{s['id']}/deck") as r:
        data = json.loads(r.read())
    assert [g["key"] for g in data["ghosts"]] == ["r0s3"]
    assert data["ghosts"][0]["revision"] == 0
    assert data["placements"][c["id"]]["key"] == "r0s3"
    # 消えたスライドの画像は、最後にあった稿の置き場から返る
    with urllib.request.urlopen(
            f"http://127.0.0.1:{web_port}/api/sessions/{s['id']}/deck/0/slide-003.png") as r:
        assert r.status == 200


def test_submit_result_lists_moved_and_deleted_slides():
    from hle_mcp import server

    s = session_with([A, B, C], [B, A])
    assert server._slide_changes(storage.load_session(s["id"])) == {
        "moved": {"1": 2, "2": 1}, "deleted": [3]}
    one = session_with([A])
    assert server._slide_changes(storage.load_session(one["id"])) is None


def _numbered(slides):
    return [dict(s, number=i) for i, s in enumerate(slides, start=1)]


def _png():
    from tests.conftest import make_png
    return make_png(40, 20)
