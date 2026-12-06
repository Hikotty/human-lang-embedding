"""スライドの描画を別プロセスで実行する。

描画（LibreOffice・Chromium の起動）は重く、固まることもあるので、MCP サーバーの
プロセスの中では行わない。`python -m hle_mcp.deck_render` を子プロセスとして
起動し、時間で打ち切れるようにする（Playwright の同期 API は asyncio の
ループの中では使えない、という制約もこれで避ける）。

親（run）は一時の置き場を作って子に渡し、子（main）はそこへ画像と deck.json を
書いて、結果を標準出力の最後の1行に JSON で返す。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import deck
from .deck import DeckError

# 子プロセス全体を待つ秒数（LibreOffice の待ち時間より長くする）
PROCESS_TIMEOUT = float(os.environ.get("HLE_RENDER_TIMEOUT", "300")) + 120


def render(src: Path, out_dir: Path, kind: str, selector: str = "") -> dict[str, Any]:
    """このプロセスの中で描画して、deck.json を書く（子プロセスの本体）。"""
    if kind == "pptx":
        from . import deck_pptx

        result = deck_pptx.render(src, out_dir)
    elif kind == "html":
        from . import deck_html

        result = deck_html.render(src, out_dir, selector)
    else:
        raise DeckError(f"スライドとして描画できない種類です: {kind}")
    deck.write_deck(out_dir, result)
    return result


def run(src: Path, kind: str, selector: str = "") -> tuple[Path, dict[str, Any]]:
    """子プロセスで描画し、(一時の置き場, deck.json の中身) を返す。

    置き場は呼び出し側が deck.install でセッションへ移す（使わないなら
    deck.discard で消す）。失敗したら置き場を消して DeckError を投げる。
    """
    staging = deck.new_staging_dir()
    cmd = [sys.executable, "-m", "hle_mcp.deck_render",
           "--src", str(src), "--out", str(staging), "--kind", kind]
    if selector:
        cmd += ["--selector", selector]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=PROCESS_TIMEOUT, check=False,
            stdin=subprocess.DEVNULL)
        lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
        try:
            result = json.loads(lines[-1]) if lines else {}
        except ValueError:
            result = {}
        if not result.get("ok"):
            detail = result.get("error") or (
                proc.stderr.decode("utf-8", "replace").strip()[-400:]
                or f"描画のプロセスが終了コード {proc.returncode} で終わりました")
            raise DeckError(f"スライドを描画できませんでした: {detail}")
        return staging, deck.read_deck(staging)
    except subprocess.TimeoutExpired:
        deck.discard(staging)
        raise DeckError(
            f"スライドの描画が {PROCESS_TIMEOUT:g} 秒で終わりませんでした") from None
    except KeyError as e:
        deck.discard(staging)
        raise DeckError(f"スライドを描画できませんでした: {e}") from e
    except DeckError:
        deck.discard(staging)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="スライドをスナップショットにする")
    parser.add_argument("--src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--kind", required=True, choices=deck.DECK_KINDS)
    parser.add_argument("--selector", default="")
    args = parser.parse_args(argv)
    try:
        result = render(Path(args.src), Path(args.out), args.kind, args.selector)
    except DeckError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    except Exception as e:  # noqa: BLE001
        print(json.dumps(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "slides": len(result["slides"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
