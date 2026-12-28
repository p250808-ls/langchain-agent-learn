"""網站的字體檔有沒有缺字、檔案和授權有沒有放齊（單元測試，由 AI 維護）。只讀 site/ 裡的檔案，不連網路。

缺字時重新執行 tools/fonts.py。目前每個字在原始字體裡都有，沒有例外。
以後遇到原始字體本來就沒有的字，要在這裡逐字列出並寫原因，不可以整批跳過。
"""
import re
import string
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont

SITE = Path(__file__).resolve().parents[1] / "site"
CODE_TAGS, CODE_CLASSES = {"pre", "code"}, {"file", "letter", "is-code"}    # site.css 裡用程式碼字體的地方


def without_comments(path):
    return re.sub(r"/\*.*?\*/|^\s*//[^\n]*", "", path.read_text(encoding="utf-8"), flags=re.S | re.M)


CSS = without_comments(SITE / "site.css")


class Words(HTMLParser):
    """網頁上的字（代碼會先還原），包含按下按鈕才顯示的說明，和手機表格的欄名；程式碼另外記一份。"""

    def __init__(self):
        super().__init__()
        self.all, self.code, self.depth = "", "", 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.all += "".join(attrs.get(name) or "" for name in ("data-why", "data-label"))
        if self.depth or tag in CODE_TAGS or CODE_CLASSES & set((attrs.get("class") or "").split()):
            self.depth += 1

    def handle_endtag(self, tag):
        self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        self.all += data
        if self.depth:
            self.code += data


def words():
    """（全部的字, 程式碼裡的字）"""
    everything, code = string.digits, ""    # 「第 6 章」這種數字是瀏覽器裡才填進去的
    for path in SITE.rglob("*.html"):
        page = Words()
        page.feed(path.read_text(encoding="utf-8"))
        page.close()
        everything, code = everything + page.all, code + page.code
    for path in [*SITE.glob("js/*.js"), SITE / "site.css"]:
        everything += without_comments(path)
    assert "，" in everything and "agent" in code, "沒有讀到網頁上的字"
    return {c for c in everything if c >= " "}, {c for c in code if c >= " "}


def is_chinese(character):
    """中文字和全形標點。程式碼裡的這些字用內文的 Noto Sans TC。"""
    return unicodedata.east_asian_width(character) in "WF"


def files_of(kind):
    """site.css 裡 --sans、--serif、--mono 的第一個字體，用到哪些字體檔。"""
    family = re.search(rf'--{kind}: "([^"]+)"', CSS).group(1)
    blocks = re.findall(r"@font-face \{(.*?)\}", CSS, re.S)
    found = [re.search(r'url\("/([^"]+)"\)', b).group(1) for b in blocks if f'font-family: "{family}"' in b]
    assert found, f"site.css 沒有載入 {family}"
    return found


def missing(file, needed):
    return "".join(sorted(needed - set(map(chr, TTFont(SITE / file).getBestCmap()))))


@pytest.mark.parametrize("kind", ["sans", "serif"])
def test_網站上的每個字_內文和標題的字體都有(kind):
    everything, _ = words()
    lost = {file: missing(file, everything) for file in files_of(kind)}
    assert not any(lost.values()), f"缺少這些字，請重新執行 tools/fonts.py：{lost}"


def test_程式碼裡的每個字_程式碼字體都有_中文除外():
    _, code = words()
    lost = {file: missing(file, {c for c in code if not is_chinese(c)}) for file in files_of("mono")}
    assert not any(lost.values()), f"缺少這些字，請重新執行 tools/fonts.py：{lost}"
    # 程式碼裡的中文用 Noto Sans TC；那個檔案有沒有缺字，由上一個測試檢查
    assert '"Noto Sans TC"' in re.search("--mono: (.*?);", CSS).group(1)


def test_樣式寫到的字體檔都在_沒有多也沒有連到外部():
    blocks = "".join(re.findall(r"@font-face \{(.*?)\}", CSS, re.S))
    written = re.findall(r"url\((.*?)\)", blocks)
    assert sorted(written) == sorted(f'"/fonts/{path.name}"' for path in SITE.glob("fonts/*.woff2")) != []


@pytest.mark.parametrize("name, owner", [
    ("OFL-Noto-Sans-TC.txt", "Adobe"), ("OFL-Noto-Serif-TC.txt", "Google"), ("OFL-Course-Mono.txt", "IBM")])
def test_三種字體的授權檔都在(name, owner):
    text = (SITE / "fonts" / name).read_text(encoding="utf-8")
    assert owner in text.splitlines()[0]
    assert "SIL OPEN FONT LICENSE Version 1.1" in text and "PERMISSION & CONDITIONS" in text


def test_程式碼字體已經改名_沒有用到保留的名稱():
    names = [str(record) for file in files_of("mono") for record in TTFont(SITE / file)["name"].names]
    assert names != []
    assert [text for text in [CSS, *files_of("mono"), *names] if "plex" in text.lower()] == []
