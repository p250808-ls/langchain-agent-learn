"""app/ 的細節，和 site/ 是不是最新的（單元測試，由 AI 維護）：規格沒有逐一列出的情況。"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.__main__ import main
from app.content import ContentError, build, cells, longest_answers, read_sources
from app.pages import SCREEN, render, script_text

ROOT = Path(__file__).resolve().parents[1]


def generated(site):
    """site/ 裡由程式產生的檔案：全部網頁和 js/text.js。樣式、圖片和其他程式是另外寫的，不比對。"""
    files = [*site.rglob("*.html"), site / "js/text.js"]
    return {path.relative_to(site).as_posix(): path.read_bytes() for path in files}


def test_網站檔案都是用最新內容產生的(tmp_path):
    for folder in ("docs", "examples"):
        shutil.copytree(ROOT / folder, tmp_path / folder, ignore=shutil.ignore_patterns("ux"))
    main(tmp_path)
    fresh, current = generated(tmp_path / "site"), generated(ROOT / "site")
    assert sorted(current) == sorted(fresh)    # 少了網頁，或留著已經不用的網頁
    old = [path for path in fresh if current[path] != fresh[path]]
    assert old == [], "這些檔案不是最新的，請執行：uv run --no-project python -m app"


@pytest.fixture
def sources():
    return read_sources(ROOT)


@pytest.mark.parametrize("chapter", ["ch03", "ch04", "ch05", "ch06", "ch07"])
def test_每一格程式接回去和檔案完全相同(sources, chapter):
    text = sources.examples[f"examples/{chapter}.py"]
    assert "\n\n".join(f"# %% {name}\n{code}" for name, code in cells(text).items()) + "\n" == text


def test_程式步驟拿到自己那一格_閱讀步驟沒有程式(sources):
    code = build(sources).code["Claude"]
    assert code[4, 2] == cells(sources.examples["examples/ch04.py"])["加上系統角色"]
    assert code[1, 1] is None


@pytest.mark.parametrize("why", ["", "  ", None])
def test_說明是空白也算沒有說明(sources, why):
    sources.quiz["chapters"][0]["questions"][0]["options"][0]["why"] = why
    with pytest.raises(ContentError, match="^題目 1-1 的第 1 個方法沒有說明$"):
        build(sources)


def test_正確答案不能在第一個方法之前(sources):
    sources.quiz["chapters"][0]["questions"][0]["answer"] = -1
    with pytest.raises(ContentError, match="^題目 1-1 的正確答案是第 0 個方法，但只有 4 個方法$"):
        build(sources)


def test_綜合測驗的正確答案也要檢查(sources):
    sources.quiz["final"][0]["decisions"][0]["answer"] = 3
    with pytest.raises(ContentError, match="^綜合測驗 F1 的決定 1 的正確答案是第 4 個方法，但只有 3 個方法$"):
        build(sources)


def test_踩坑筆記欄位空白也算少了(sources):
    sources.notes = sources.notes.replace("- 日期：2026-12-23\n", "- 日期： \n")
    with pytest.raises(ContentError, match="^踩坑筆記第 1 則少了「日期」$"):
        build(sources)


def test_數出正確答案最長的題目_一樣長也算():
    def question(answer, *texts):
        return {"answer": answer, "options": [{"text": t} for t in texts]}

    quiz = {"chapters": [
        {"questions": [question(0, "很長的答案", "短"), question(1, "很長的答案", "短")]},
        {"questions": [question(1, "一樣長", "也三字")]},
    ]}
    assert longest_answers(quiz) == 2


# ── 產生網頁 ──

def add_tables(sources, tables):
    """在第 6 章的「常見錯誤」前面多放幾張表。"""
    before, chapter = sources.lessons.split("## 第 6 章", 1)
    sources.lessons = before + "## 第 6 章" + chapter.replace("### 常見錯誤\n", tables + "### 常見錯誤\n", 1)


def test_一章有兩張對照表時_一張接著一張(sources):
    add_tables(sources, "### 甲表\n| 欄 |\n|---|\n| 一 |\n\n### 乙表\n| 欄 |\n|---|\n| 二 |\n\n")
    page = render(sources)["ch6/index.html"]
    between = page[page.index("<h3>甲表</h3>"):page.index("<h3>乙表</h3>")]
    assert between.endswith('</tbody></table>\n</div>\n<div class="compare">')


def test_表格有一列少一格就停下來(sources):
    add_tables(sources, "### 甲表\n| 欄一 | 欄二 |\n|---|---|\n| 只有一格 |\n\n")
    with pytest.raises(ValueError, match="shorter"):
        render(sources)


def test_章節測驗不是四個方法就停下來(sources):
    question = sources.quiz["chapters"][5]["questions"][0]
    question.update(options=question["options"][:3], answer=0)
    with pytest.raises(ValueError, match="shorter"):
        render(sources)


def test_畫面文字有特殊符號時_瀏覽器讀出來和原文相同(monkeypatch):
    """用 Node 實際讀一次 js/text.js 的內容，和瀏覽器的讀法一樣。"""
    text = "雙引號\"、單引號'、反斜線\\、換行\n都在"
    monkeypatch.setitem(SCREEN, "special", text)
    script = script_text()
    done = subprocess.run(["node", "--input-type=module"], input=script + "console.log(JSON.stringify(TEXT));",
                          capture_output=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == SCREEN
    assert "反斜線" in script    # 中文直接看得到，不是 \uXXXX
