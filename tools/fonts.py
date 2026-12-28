"""把原始字體做成網站用的小字體檔，只留網站用到的字（由 AI 維護）。

網站的文字改了、tests/test_字體.py 說缺字時，重新執行：

    uv run --group dev python tools/fonts.py 原始字體的資料夾

原始字體不放進專案。照下面的 SOURCE 和 FONTS 下載，放成一樣的資料夾和檔名；內容和記下的 SHA-256 不同就停止。
"""
import hashlib
import re
import string
import sys
from html import unescape
from io import BytesIO
from pathlib import Path

from fontTools.subset import Options, Subsetter
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

SITE = Path(__file__).resolve().parents[1] / "site"
LIMIT = 600 * 1024    # 全部字體檔加起來的上限，太大手機會等很久
SOURCE = "https://raw.githubusercontent.com/google/fonts/d50d12f162efc7bde4ce60f64b03949c56c9f317/ofl/"

# 做好的檔案：（原始檔、SHA-256、字體名稱、樣式名稱、粗細範圍；None 是原本就只有一種粗細）
# 程式碼字體的授權不允許修改後還用 Plex 這個名字，所以改名成 Course Mono
FONTS = {
    "noto-sans-tc.woff2": (
        "notosanstc/NotoSansTC[wght].ttf", "864727d210d54f2537bbe23b3a839436c3992af72de9322af5270897246bd44f",
        "Noto Sans TC", "Regular", (400, 700)),
    "noto-serif-tc.woff2": (
        "notoseriftc/NotoSerifTC[wght].ttf", "0077e18f57c6908f4a000969880940bdb0dad057c0e8d98b49dc364c3d1b09c6",
        "Noto Serif TC", "Bold", (700, 900)),
    "course-mono-400.woff2": (
        "ibmplexmono/IBMPlexMono-Regular.ttf", "6a3412f058c7d8dfd9170c41e85ade48e5156ecb89356110ca57a0a27734af46",
        "Course Mono", "Regular", None),
    "course-mono-600.woff2": (
        "ibmplexmono/IBMPlexMono-SemiBold.ttf", "d3c38e55c78f5b0f28009fddba4834ec503278936a5986032424c9bd2d23aa46",
        "Course Mono", "SemiBold", None),
}
LICENSES = {
    "OFL-Noto-Sans-TC.txt": (
        "notosanstc/OFL.txt", "1c05c68c34f9708415aada51f17e1b0092d2cea709bf4a94cd38114f9e73d7d9"),
    "OFL-Noto-Serif-TC.txt": (
        "notoseriftc/OFL.txt", "5e0da210fb04058a8c0087985d2d456b931c2579811a49655721d3cf0c36b6d6"),
    "OFL-Course-Mono.txt": (
        "ibmplexmono/OFL.txt", "7e6b2818edbd8f6a01ae80641cc8f16a51080d08fb4e532be3a0b6f74adb07da"),
}

# 直排的字形（vert、vrt2）、字距、標點擠壓（橫排和直排各一組），和組合字
FEATURES = ["vert", "vrt2", "kern", "vkrn", "halt", "vhal", "chws", "vchw", "ccmp", "mark", "liga"]
COPYRIGHT, FAMILY, STYLE, UNIQUE, FULL, VERSION, POSTSCRIPT, LICENSE, LICENSE_URL = 0, 1, 2, 3, 4, 5, 6, 13, 14


def used_characters(site: Path) -> set[str]:
    """網頁、js/ 和 site.css 裡的字，不含註解。寧可多留幾個英文符號，也不要漏掉。"""
    text = string.digits    # 「第 6 章」這種數字是瀏覽器裡才填進去的
    for path in site.rglob("*.html"):
        text += unescape(path.read_text(encoding="utf-8"))
    for path in [*site.glob("js/*.js"), site / "site.css"]:
        text += re.sub(r"/\*.*?\*/|^\s*//[^\n]*", "", path.read_text(encoding="utf-8"), flags=re.S | re.M)
    return {c for c in text if c >= " "}


def read(folder: Path, name: str, sha256: str) -> bytes:
    path = folder / name
    if not path.is_file():
        sys.exit(f"找不到 {path}\n請從這裡下載：{SOURCE}{name}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        sys.exit(f"{path} 和記下的 SHA-256 不同，先不要使用")
    return data


def make(data: bytes, characters: set[str], family: str, style: str, weights: tuple[int, int] | None) -> bytes:
    font = TTFont(BytesIO(data), recalcTimestamp=False)
    options = Options(layout_features=FEATURES, name_IDs=[COPYRIGHT, VERSION, LICENSE, LICENSE_URL])
    options.drop_tables += ["meta"]    # 只寫支援哪些語言，瀏覽器用不到
    cut = Subsetter(options)
    cut.populate(text="".join(characters))
    cut.subset(font)
    if weights:    # 一定要先挑字、存檔、重新讀取，再縮粗細；順序反過來會出錯
        small = BytesIO()
        font.save(small)
        font = instantiateVariableFont(TTFont(small, recalcTimestamp=False), {"wght": weights})
    postscript = f"{family}-{style}".replace(" ", "")
    names = {FAMILY: family, STYLE: style, UNIQUE: postscript, FULL: f"{family} {style}", POSTSCRIPT: postscript}
    for number, name in names.items():
        font["name"].setName(name, number, 3, 1, 0x409)
    font.flavor = "woff2"
    out = BytesIO()
    font.save(out)
    return out.getvalue()


def main(folder: Path) -> None:
    characters = used_characters(SITE)
    files = {name: make(read(folder, source, sha256), characters, *settings)
             for name, (source, sha256, *settings) in FONTS.items()}
    total = sum(map(len, files.values()))
    if total > LIMIT:
        sys.exit(f"字體檔加起來 {total // 1024} KB，超過 {LIMIT // 1024} KB，沒有存檔")
    for name, (source, sha256) in LICENSES.items():    # 授權檔內容不改，只把換行統一成 LF
        files[name] = read(folder, source, sha256).replace(b"\r\n", b"\n")
    (SITE / "fonts").mkdir(exist_ok=True)
    for name, data in files.items():
        (SITE / "fonts" / name).write_bytes(data)
        print(f"{name}　{len(data) / 1024:.1f} KB")
    print(f"共 {len(characters)} 個字，字體檔加起來 {total / 1024:.1f} KB")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
