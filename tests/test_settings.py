"""画面の設定（配色）の保存・API・画面への書き込みのテスト。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from hle_mcp import storage, webserver


def _request(port, path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})}
        if method == "POST" else (headers or {}))
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _settings(**changes):
    """既定の設定に changes を重ねたもの（設定全体と比べる）。"""
    return {**storage.DEFAULT_SETTINGS, **changes}


# ---------- 保存 ----------

def test_default_is_light_without_file():
    assert not storage.settings_path().exists()
    assert storage.load_settings() == _settings(theme="light")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_save_and_load_theme(theme):
    assert storage.save_settings({"theme": theme}) == _settings(theme=theme)
    assert storage.load_settings() == _settings(theme=theme)
    on_disk = json.loads(storage.settings_path().read_text(encoding="utf-8"))
    assert on_disk == _settings(theme=theme)
    # 一時ファイルを残さない（書き換えは置き換えで行う）
    assert not storage.settings_path().with_suffix(".tmp").exists()


@pytest.mark.parametrize("changes", [
    {"theme": "blue"}, {"theme": "system"}, {"theme": ""}, {"theme": None},
    {"theme": 1},
    {"font": "large"}, {}, "dark", None,
])
def test_invalid_settings_rejected(changes):
    storage.save_settings({"theme": "dark"})
    with pytest.raises(ValueError):
        storage.save_settings(changes)
    assert storage.load_settings() == _settings(theme="dark")  # 変わらない


@pytest.mark.parametrize("content", [
    "{壊れた", "[]", '"dark"', '{"theme": "neon"}', '{"theme": 3}', "",
    # 「OSに合わせる」があった頃の値。今はライトとして扱う
    '{"theme": "system"}',
])
def test_broken_settings_file_falls_back_to_default(content):
    """画面を配信するたびに読むので、壊れたファイルでも例外にしない。"""
    storage.settings_path().write_text(content, encoding="utf-8")
    assert storage.load_settings() == _settings(theme="light")
    # 壊れていても、保存すれば正しい内容で書き直せる
    assert storage.save_settings({"theme": "dark"}) == _settings(theme="dark")


# ---------- 画面への書き込み ----------

def test_with_theme_writes_attribute_once():
    page = b'<!doctype html>\n<html lang="ja">\n<body><p>&lt;html&gt;</p></body></html>'
    assert webserver.with_theme(page, "dark") == (
        b'<!doctype html>\n<html data-theme="dark" lang="ja">\n'
        b'<body><p>&lt;html&gt;</p></body></html>')
    # 知らない値は既定（ライト）にする。値は属性に直接入るので素通ししない
    assert b'data-theme="light"' in webserver.with_theme(page, '"><script>')


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_page_is_served_with_saved_theme(web_port, theme):
    storage.save_settings({"theme": theme})
    md = storage.create_session("本文", "md", "/tmp/x")
    html = storage.create_session("<html><body>x</body></html>", "html", "/tmp/x",
                                  mode="html", source_path="/tmp/x/a.html")
    for path in ("/", "/admin", f"/session/{md['id']}", f"/session/{html['id']}"):
        status, body = _request(web_port, path)
        assert status == 200
        assert (f'<html data-theme="{theme}" data-fold-chars="100" lang="ja">'
                .encode() in body), path
        assert b'<script src="/static/theme.js"></script>' in body, path


def test_reviewed_html_document_is_not_themed(web_port):
    """iframe に入れるレビュー対象のHTMLは、作者が書いたまま返す。"""
    storage.save_settings({"theme": "dark"})
    src = "<html><body><p>対象</p></body></html>"
    s = storage.create_session(src, "html", "/tmp/x", mode="html",
                               source_path="/tmp/x/a.html")
    status, body = _request(web_port, f"/api/sessions/{s['id']}/source")
    assert status == 200 and body.decode() == src


# ---------- API ----------

def test_settings_api_round_trip(web_port):
    status, body = _request(web_port, "/api/settings")
    assert status == 200 and json.loads(body) == _settings(theme="light")
    status, body = _request(web_port, "/api/settings", "POST", {"theme": "dark"},
                            {"Origin": f"http://127.0.0.1:{web_port}"})
    assert status == 200 and json.loads(body) == _settings(theme="dark")
    assert storage.load_settings() == _settings(theme="dark")
    status, body = _request(web_port, "/api/settings")
    assert json.loads(body) == _settings(theme="dark")


def test_settings_api_rejects_invalid_value(web_port):
    status, body = _request(web_port, "/api/settings", "POST", {"theme": "neon"})
    assert status == 400 and "配色" in json.loads(body)["error"]
    status, _ = _request(web_port, "/api/settings", "POST", {"size": "L"})
    assert status == 400
    assert storage.load_settings() == _settings(theme="light")


def test_settings_api_is_guarded(web_port):
    """書き込みは他の POST と同じく Origin と Content-Type で守られる。"""
    status, _ = _request(web_port, "/api/settings", "POST", {"theme": "dark"},
                         {"Origin": "https://evil.example"})
    assert status == 403
    status, _ = _request(web_port, "/api/settings", "POST", {"theme": "dark"},
                         {"Content-Type": "text/plain"})
    assert status == 403
    status, _ = _request(web_port, "/api/settings", headers={"Host": "evil.example"})
    assert status == 403
    assert storage.load_settings() == _settings(theme="light")


# ---------- コメントを折りたたむ文字数 ----------

def test_fold_chars_default_and_save():
    assert storage.load_settings()["fold_chars"] == 100
    assert storage.save_settings({"fold_chars": 0})["fold_chars"] == 0
    assert storage.save_settings({"fold_chars": 5000})["fold_chars"] == 5000
    # 片方だけ変えても、もう片方は残る
    assert storage.save_settings({"theme": "dark"}) == _settings(
        theme="dark", fold_chars=5000)


@pytest.mark.parametrize("value", [-1, 5001, 1.5, "100", None, True])
def test_fold_chars_rejects_invalid(value):
    storage.save_settings({"fold_chars": 40})
    with pytest.raises(ValueError, match="折りたたむ文字数"):
        storage.save_settings({"fold_chars": value})
    assert storage.load_settings()["fold_chars"] == 40


@pytest.mark.parametrize("content", ['{"fold_chars": -5}', '{"fold_chars": "x"}',
                                     '{"fold_chars": true}'])
def test_broken_fold_chars_falls_back(content):
    storage.settings_path().write_text(content, encoding="utf-8")
    assert storage.load_settings() == _settings()


def test_with_settings_writes_fold_chars():
    page = b'<!doctype html>\n<html lang="ja"><body></body></html>'
    out = webserver.with_settings(page, {"theme": "dark", "fold_chars": 30})
    assert out.startswith(
        b'<!doctype html>\n<html data-theme="dark" data-fold-chars="30" lang="ja">')
    # 知らない値は既定にする（属性に直接入るので素通ししない）
    out = webserver.with_settings(page, {"theme": "x", "fold_chars": '1"><script>'})
    assert b'data-theme="light" data-fold-chars="100"' in out
    assert b"<script>" not in out


def test_settings_api_saves_fold_chars(web_port):
    status, body = _request(web_port, "/api/settings", "POST", {"fold_chars": 40},
                            {"Origin": f"http://127.0.0.1:{web_port}"})
    assert status == 200 and json.loads(body) == _settings(fold_chars=40)
    status, body = _request(web_port, "/api/settings", "POST", {"fold_chars": -1})
    assert status == 400 and "折りたたむ文字数" in json.loads(body)["error"]
    status, body = _request(web_port, "/admin")
    assert b'data-fold-chars="40"' in body
