"""把 specs/教材與題庫.feature 接到程式上（步驟定義，由 AI 維護）。

讀的是真正的教材、範例和題庫；「假設」要弄壞內容時，只改記憶體裡讀進來的那一份，不動檔案。
步驟只負責把規格裡引號「」的字拿去比對；預期結果寫在規格裡，不寫死在這裡。
"""
import re
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from app.content import DEFAULT_MODEL, ContentError, build, longest_answers, read_sources

ROOT = Path(__file__).resolve().parents[1]

scenarios("../specs/教材與題庫.feature")


@pytest.fixture
def world():
    return {"sources": read_sources(ROOT), "model": DEFAULT_MODEL}


def _question(world, question_id):
    chapters = world["sources"].quiz["chapters"]
    return next(q for c in chapters for q in c["questions"] if q["id"] == question_id)


@given(parsers.re(r"選的模型是「(?P<model>.+)」"))
def _model(world, model):
    world["model"] = model


@given(parsers.re(r"題目「(?P<question_id>.+)」的第「(?P<number>\d+)」個方法沒有說明"))
def _no_why(world, question_id, number):
    del _question(world, question_id)["options"][int(number) - 1]["why"]


@given(parsers.re(r"綜合測驗「(?P<final_id>.+)」的決定「(?P<decision>\d+)」的第「(?P<number>\d+)」個方法沒有說明"))
def _no_final_why(world, final_id, decision, number):
    final = next(f for f in world["sources"].quiz["final"] if f["id"] == final_id)
    del final["decisions"][int(decision) - 1]["options"][int(number) - 1]["why"]


@given(parsers.re(r"題目「(?P<question_id>.+)」的正確答案是第「(?P<number>\d+)」個方法"))
def _wrong_answer(world, question_id, number):
    _question(world, question_id)["answer"] = int(number) - 1


@given(parsers.re(r"範例「(?P<path>.+)」沒有「(?P<cell>.+)」這一格"))
def _no_cell(world, path, cell):
    examples = world["sources"].examples
    examples[path] = examples[path].replace(f"# %% {cell}\n", "")


@given(parsers.re(r"踩坑筆記第「(?P<number>\d+)」則沒有「(?P<field>.+)」"))
def _no_field(world, number, field):
    guide, divider, notes = world["sources"].notes.partition("\n---\n")
    parts = notes.split("\n## ")  # 第 0 段是分隔線後面的空白，第 1 段開始才是筆記
    parts[int(number)] = re.sub(rf"^- {field}：.*\n", "", parts[int(number)], flags=re.M)
    world["sources"].notes = guide + divider + "\n## ".join(parts)


@when(parsers.re(r"讀取第「(?P<chapter>\d+)」章"))
def _read_chapter(world, chapter):
    world["chapter"] = build(world["sources"]).chapters[int(chapter)]


@when(parsers.re(r"讀取第「(?P<chapter>\d+)」章的步驟「(?P<step>\d+)」"))
def _read_step(world, chapter, step):
    world["code"] = build(world["sources"]).code[world["model"]][int(chapter), int(step)]


@when(parsers.re(r"讀取第「(?P<chapter>\d+)」章的測驗"))
def _read_quiz(world, chapter):
    chapters = build(world["sources"]).quiz["chapters"]
    world["questions"] = next(c["questions"] for c in chapters if c["chapter"] == int(chapter))


@when("讀取綜合測驗")
def _read_final(world):
    world["questions"] = build(world["sources"]).quiz["final"]


@when("檢查全部章節測驗")
def _check_lengths(world):
    world["longest"] = longest_answers(build(world["sources"]).quiz)


@when("產生網站")
def _build(world):
    try:
        build(world["sources"])
    except ContentError as e:
        world["error"] = str(e)


@then(parsers.re(r"章名是「(?P<name>.+)」"))
def _name(world, name):
    assert world["chapter"].name == name


@then(parsers.re(r"這一章有「(?P<count>\d+)」個步驟"))
def _steps(world, count):
    assert len(world["chapter"].steps) == int(count)


@then(parsers.re(r"程式碼和「(?P<path>.+)」完全相同"))
def _same_code(world, path):
    assert world["code"] == (ROOT / path).read_text(encoding="utf-8")


@then(parsers.re(r"程式碼最後一行是「(?P<line>.+)」"))
def _last_line(world, line):
    assert world["code"].split("\n")[-1] == line


@then(parsers.re(r"程式碼裡沒有「(?P<text>.+)」"))
def _not_in_code(world, text):
    assert text not in world["code"]


@then(parsers.re(r"有「(?P<count>\d+)」題"))
def _count(world, count):
    assert len(world["questions"]) == int(count)


@then(parsers.re(r"每題有「(?P<count>\d+)」個方法，每個方法都有說明"))
def _options(world, count):
    assert [len(q["options"]) for q in world["questions"]] == [int(count)] * len(world["questions"])
    assert all(o["why"].strip() for q in world["questions"] for o in q["options"])


@then(parsers.re(r"每題有「(?P<decisions>\d+)」個決定，每個決定有「(?P<options>\d+)」個方法"))
def _decisions(world, decisions, options):
    actual = [[len(d["options"]) for d in q["decisions"]] for q in world["questions"]]
    assert actual == [[int(options)] * int(decisions)] * len(world["questions"])


@then(parsers.re(r"正確答案剛好是最長選項的題目不超過「(?P<limit>-?\d+)」題"))
def _longest(world, limit):
    assert world["longest"] <= int(limit)


@then(parsers.re(r"停止並說明「(?P<message>.+)」"))
def _stopped(world, message):
    assert world.get("error") == message
