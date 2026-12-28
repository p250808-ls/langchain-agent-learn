"""site/js/rules.js 的細節（單元測試，由 AI 維護）：規格沒有逐一列出的情況。變異測試用。"""
import json

import pytest
from rules import Rules

pytestmark = pytest.mark.rules


@pytest.fixture
def rules():
    found = Rules()
    yield found
    found.close()


def quiz(*misses, solved=()):
    return [{"solved": number in solved, "misses": count} for number, count in enumerate(misses, 1)]


def test_第一次來的進度(rules):
    assert rules.state == {"version": 1, "model": "Claude", "last": None, "at": {}, "quiz": {}, "done": []}


@pytest.mark.parametrize("text", ["", "看不懂", "{}", json.dumps({"version": 0, "model": "DeepSeek"})])
def test_看不懂或舊格式的進度_當作第一次來(rules, text):
    assert rules.ask("load", text) == rules.state


def test_換模型只改模型_其他進度都留著(rules):
    before = rules.ask("visit", rules.state, 6, "step", 3)
    assert rules.ask("chooseModel", before, "DeepSeek") == before | {"model": "DeepSeek"}


def test_停在另一章時_原本那一章停在哪裡還記得(rules):
    state = rules.ask("visit", rules.ask("visit", rules.state, 6, "step", 3), 7, "quiz", 2)
    assert state["last"] == 7
    assert state["at"] == {"6": {"part": "step", "number": 3, "step": 3}, "7": {"part": "quiz", "number": 2, "step": 1}}


def test_教材停在哪一步_做測驗後還記得_沒看過就是第一步(rules):
    assert rules.ask("lastStep", rules.state, 6) == 1
    state = rules.ask("visit", rules.ask("visit", rules.state, 6, "step", 3), 6, "quiz", 2)
    assert rules.ask("lastStep", state, 6) == 3
    assert rules.ask("lastStep", state, 7) == 1


def test_還沒選方法就試_進度不變(rules):
    assert rules.ask("tryOption", rules.state, 6, 5, 0, None, 1) == {"state": rules.state, "result": "pick"}


def test_同一題答錯兩次就記兩次_其他題和其他章不變(rules):
    state = rules.state | {"quiz": {"7": quiz(0, 1, 0, 0, 0)}}
    for _ in range(2):
        out = rules.ask("tryOption", state, 6, 5, 1, 0, 3)
        state = out["state"]
        assert out["result"] == "no"
    assert state["quiz"] == {"6": quiz(0, 2, 0, 0, 0), "7": quiz(0, 1, 0, 0, 0)}


def test_五題都解決才算完成這一章_而且只記一次(rules):
    state = rules.state | {"done": [2]}
    for index in range(5):
        assert state["done"] == [2]
        state = rules.ask("tryOption", state, 6, 5, index, 1, 1)["state"]
    assert state["done"] == [2, 6]
    assert rules.ask("tryOption", state, 6, 5, 0, 1, 1)["state"]["done"] == [2, 6]


def test_下一題先往後找_找到最後再從頭找(rules):
    assert rules.ask("nextQuestion", quiz(0, 0, 0, 0, 0, solved=[3]), 1) == 3
    assert rules.ask("nextQuestion", quiz(0, 0, 0, 0, 0, solved=[3, 4, 5]), 2) == 0
    assert rules.ask("nextQuestion", quiz(0, 0, 0, 0, 0, solved=[1, 2, 3, 4, 5]), 4) is None


def test_一次就解決的題數_不算答錯過和還沒解決的(rules):
    assert rules.ask("summary", quiz(0, 2, 0, 0, 0, solved=[1, 2])) == {"solved": 2, "first": 1, "again": True}
    assert rules.ask("summary", quiz(0, 0, solved=[1, 2])) == {"solved": 2, "first": 2, "again": False}


def test_重做只清掉這一章(rules):
    state = rules.state | {"quiz": {"6": quiz(1, solved=[1]), "7": quiz(2)}, "done": [6]}
    assert rules.ask("redo", state, 6) == rules.state | {"quiz": {"7": quiz(2)}, "done": [6]}


def test_首頁按鈕和一章的狀態(rules):
    assert rules.ask("homeButton", rules.state) == {"key": "start"}
    state = rules.ask("visit", rules.state, 6, "quiz", 2) | {"done": [3]}
    assert rules.ask("homeButton", state) == {"key": "quiz", "chapter": 6, "number": 2}
    assert [rules.ask("chapterStatus", state, n) for n in (3, 6, 7)] == [
        {"key": "done"}, {"key": "quiz", "number": 2}, {"key": "new"}]
