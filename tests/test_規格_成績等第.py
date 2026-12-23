"""把 specs/成績等第.feature 接到程式上（步驟定義，由 AI 維護）。

步驟只負責把規格裡引號「」的字拿去比對；預期結果寫在規格裡，不寫死在這裡。
"""
import pytest
from pytest_bdd import parsers, scenarios, then, when

from app.grade import GradeError, to_grade

scenarios("../specs/成績等第.feature")


@pytest.fixture
def world():
    return {}


@when(parsers.re(r"輸入分數「(?P<text>.*)」"))
def _input(world, text):
    try:
        world["grade"] = to_grade(text)
    except GradeError as e:
        world["error"] = str(e)


@then(parsers.re(r"得到等第「(?P<grade>.+)」"))
def _grade(world, grade):
    assert world.get("error") is None, f"不該失敗，卻回覆「{world.get('error')}」"
    assert world["grade"] == grade


@then(parsers.re(r"回覆「(?P<message>.*)」"))
def _error(world, message):
    assert world.get("error") == message, f"應該回覆「{message}」，實際 {world}"
