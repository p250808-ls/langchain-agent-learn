"""把 docs/教材.md 裡一章的文字，整理成產生網頁要用的樣子（由 AI 維護）。"""
import re
from dataclasses import dataclass

from app.content import CHAPTER

GOAL = re.compile(r"^目標：(.+)$", re.M)
STEP = re.compile(r"^### 步驟 \d+：([^\n]+)\n(.*?)(?=^##|\Z)", re.M | re.S)
FIELD = re.compile(r"^- ([^：\n]+)：(.+)$", re.M)
TABLE = re.compile(r"^### ([^\n]+)\n((?:\|[^\n]*\n)+)", re.M)
ERRORS = "常見錯誤"


@dataclass
class Step:
    name: str
    fields: dict[str, str]    # 欄位名稱 → 內容，例如「為什麼」


@dataclass
class Lesson:
    name: str
    goal: str
    steps: list[Step]
    tables: dict[str, list[list[str]]]    # 表格名稱 → 每一列的格子，第一列是欄名


def read_lessons(text: str) -> dict[int, Lesson]:
    return {int(number): Lesson(
        name=name,
        goal=GOAL.search(body)[1],
        steps=[Step(title, dict(FIELD.findall(step))) for title, step in STEP.findall(body)],
        tables={title: _rows(table) for title, table in TABLE.findall(body)},
    ) for number, name, body in CHAPTER.findall(text)}


def _rows(table: str) -> list[list[str]]:
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in table.splitlines()]
    return rows[:1] + rows[2:]    # 第二列是 Markdown 的分隔線
