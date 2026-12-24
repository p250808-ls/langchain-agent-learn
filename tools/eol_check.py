"""換行檢查：專案要有 .gitattributes、預設換行是 LF，而且文字檔裡沒有不該有的 CRLF。

在專案裡任何一個資料夾執行都可以（會找到 git 的最上層），本機和 CI 用同一個指令：

    uv run --no-project python tools/eol_check.py

沒問題時結束碼是 0；有問題時印出原因，結束碼是 1（CI 會亮紅燈）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# 用來問 git「一個新的文字檔預設會用什麼換行」的假檔名（不會真的建立）
PROBE = "__eol_probe__.txt"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    # git 印出的檔名是 UTF-8（core.quotepath=false 時中文檔名不跳脫）：用 UTF-8 讀，Windows 才讀得懂
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, capture_output=True,
                          encoding="utf-8")


def problems(folder: Path) -> list[str]:
    """回傳所有問題（白話）；空的代表沒問題。"""
    done = _git(folder, "rev-parse", "--show-toplevel")
    if done.returncode != 0:
        return [f"{folder} 不是 git 專案，沒辦法檢查換行"]
    root = Path(done.stdout.strip())
    if not (root / ".gitattributes").is_file():
        return ["缺少 .gitattributes：請在專案最上層加上「* text=auto eol=lf」，換行才會在每台電腦都一樣"]

    found = []
    # 只看專案自己的 .gitattributes：這台電腦個人的全域設定（core.attributesFile）別台電腦沒有，不能算
    own = ("-c", f"core.attributesFile={root / '.git' / 'no-personal-attributes'}")
    eol = _git(root, *own, "check-attr", "eol", "--", PROBE).stdout.strip()
    if not eol.endswith(": eol: lf"):
        found.append("預設換行不是 LF：.gitattributes 要有一行「* text=auto eol=lf」")
    # 已提交的（i/）和工作區裡的（w/）都看；還沒提交、也沒被忽略的新檔案一起列進來
    listing = _git(root, *own, "ls-files", "--eol", "--cached", "--others", "--exclude-standard")
    for line in listing.stdout.splitlines():
        info, _, path = line.partition("\t")
        index, work, attr = (info.split(None, 2) + ["", "", ""])[:3]
        if "eol=crlf" in attr:          # .gitattributes 指定要用 CRLF 的檔案（例如 .bat、.cmd）
            continue
        if index in ("i/crlf", "i/mixed") or work in ("w/crlf", "w/mixed"):
            found.append(f"{path} 用了 CRLF：請把換行改成 LF")
    return found


def main(argv: list[str] | None = None) -> int:
    # Windows 把輸出導到檔案或 CI 時預設不是 UTF-8，印不出 ✅、❌：一律用 UTF-8
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:] if argv is None else argv
    folder = Path(args[0]) if args else Path.cwd()
    found = problems(folder)
    if not found:
        print("✅ 換行檢查通過：有 .gitattributes、預設換行是 LF，沒有不該有的 CRLF")
        return 0
    print(f"❌ 換行檢查沒通過（{len(found)} 個問題）：")
    for p in found:
        print(f"- {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
