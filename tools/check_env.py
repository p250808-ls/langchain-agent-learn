"""環境檢查：守門員和自動檢查需要的程式（uv、git）有沒有裝好，Python 套件要怎麼安全地裝。

套用起手包時執行（還沒有 uv 時，可以先用電腦上的 Python 直接跑）：

    python tools/check_env.py

這個程式**只檢查、只列出建議，不會自己安裝任何東西**：缺了什麼，由 AI 列給使用者，使用者同意才裝。
安裝來源只用安全的地方：
- uv、git：Windows 用 winget（微軟官方的套件庫）；Mac、Linux 看官方的安裝說明。
- Python 套件：只從 PyPI 下載，照 uv.lock 記的指紋（雜湊）核對，對不上就不裝（uv sync --locked）。

都裝好了結束碼是 0；缺了東西結束碼是 1。
"""

from __future__ import annotations

import shutil
import sys

# 需要的程式：名稱、用途、Windows 的安裝指令（winget）、其他系統的官方安裝說明
NEEDED = [
    ("uv", "執行守門員、測試和中文報表",
     "winget install --id astral-sh.uv -e --source winget",
     "https://docs.astral.sh/uv/getting-started/installation/"),
    ("git", "版本控制、比對這次改了哪些檔案",
     "winget install --id Git.Git -e --source winget",
     "https://git-scm.com/downloads"),
]
# Python 套件：照 uv.lock 的版本和指紋安裝；lock 檔跟專案設定對不上時停下來，不會順便更新成別的版本
PYTHON_PACKAGES = "uv sync --locked"


def missing() -> list[tuple[str, str, str, str]]:
    return [item for item in NEEDED if shutil.which(item[0]) is None]


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):     # Windows 導出輸出時預設不是 UTF-8，印不出 ✅、❌
        sys.stdout.reconfigure(encoding="utf-8")
    lacking = missing()
    if not lacking:
        print("✅ 環境檢查通過：uv、git 都裝好了")
    else:
        print(f"❌ 環境檢查沒通過：缺少 {'、'.join(name for name, *_ in lacking)}")
        print("這個檢查不會自己安裝。請把下面的清單給使用者看，使用者同意才裝：")
        for name, purpose, winget, docs in lacking:
            print(f"- {name}（{purpose}）")
            print(f"  安裝指令（Windows，來源是微軟官方的 winget）：{winget}")
            print(f"  Mac、Linux：照官方安裝說明 {docs}")
        print("裝好以後，關掉再重開終端機（和 Claude Code），再跑一次這個檢查。")
    print(f"Python 套件：{PYTHON_PACKAGES}（只從 PyPI 下載，照 uv.lock 記的指紋核對，對不上就不裝）")
    return 0 if not lacking else 1


if __name__ == "__main__":
    sys.exit(main())
