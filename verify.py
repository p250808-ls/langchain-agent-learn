"""不用金鑰，檢查每一章的範例程式都能執行（連到自己電腦上的模擬伺服器，不是真的 AI）。"""

import contextlib
import io
import os
import re
import sys
import threading
from pathlib import Path

import mock_server

ROOT = Path(__file__).parent
CHAPTERS = {"ch03": 2, "ch04": 3, "ch05": 3, "ch06": 3, "ch07": 3}  # 每章有幾格程式


def cells(text):
    """用「# %% 名稱」把檔案切成一格一格。"""
    parts = re.split(r"^# %% (.+)\n", text, flags=re.MULTILINE)
    return list(zip(parts[1::2], parts[2::2], strict=True))


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows 導出輸出時預設不是 UTF-8，印不出 ✓、✗
        sys.stdout.reconfigure(encoding="utf-8")
    os.chdir(ROOT)
    server = mock_server.start()
    url = f"http://127.0.0.1:{server.server_port}"
    os.environ.update(
        NO_PROXY="127.0.0.1",
        ANTHROPIC_API_KEY="test",
        ANTHROPIC_BASE_URL=url,
        DEEPSEEK_API_KEY="test",
        DEEPSEEK_BASE_URL=url,
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    bad = total = 0
    for name in ("claude", "deepseek"):
        setup = (ROOT / f"examples/model_{name}.py").read_text(encoding="utf-8")
        for chapter, count in CHAPTERS.items():
            space = {}
            exec(setup, space)  # nosec B102：只執行專案自己的範例檔
            found = cells((ROOT / f"examples/{chapter}.py").read_text(encoding="utf-8"))
            if len(found) != count:
                print(f"✗ {chapter} 應該有 {count} 格，實際有 {len(found)} 格")
                bad += 1
            for title, code in found:
                total += 1
                out = io.StringIO()
                try:
                    with contextlib.redirect_stdout(out):
                        exec(code, space)  # nosec B102：只執行專案自己的範例檔
                    if title != "建立 Agent" and not out.getvalue().strip():
                        raise RuntimeError("沒有印出任何內容")
                    if "'type':" in out.getvalue():
                        raise RuntimeError("印出的是原始資料，不是文字")
                    print(f"✓ {name:8} {chapter} {title}")
                except Exception as error:
                    bad += 1
                    print(
                        f"✗ {name:8} {chapter} {title}：{type(error).__name__}: {error}"
                    )
    server.shutdown()
    print(f"\n共 {total} 格，{bad} 個問題")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
