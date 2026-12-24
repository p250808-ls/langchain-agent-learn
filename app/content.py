"""讀取教材、範例、題庫和踩坑筆記，檢查沒有缺漏後整理成網站內容（由 AI 維護）。

內容只有一份：教材在 docs/教材.md、程式碼在 examples/、題目在 docs/題庫.json、筆記在 docs/踩坑筆記.md。
有缺漏就停下來說明是哪裡，不會產生內容不完整的網站。
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODEL = "Claude"
MODELS = {"Claude": "examples/model_claude.py", "DeepSeek": "examples/model_deepseek.py"}
NOTE_FIELDS = ("分類", "日期", "地方", "看到什麼", "一開始以為", "怎麼查", "真正的原因", "怎麼修",
               "下次怎麼避免", "相關章節")

CHAPTER = re.compile(r"^## 第 (\d+) 章：([^\n]+)\n(.*?)(?=^## |\Z)", re.M | re.S)
STEP = re.compile(r"^### 步驟 (\d+)：[^\n]+\n(.*?)(?=^##|\Z)", re.M | re.S)
PROGRAM = re.compile(r"^- 程式：(.+)$", re.M)
CELL = re.compile(r"^# %% ([^\n]+)\n(.*?)\n*(?=^# %% |\Z)", re.M | re.S)   # 不含分格標記和格子之間的空行
NOTES = re.compile(r".*?\n---\n(.*)", re.S)                                 # 分隔線以前是寫法說明，不是筆記
NOTE = re.compile(r"^## [^\n]+\n(.*?)(?=^## |\Z)", re.M | re.S)
NOTE_FIELD = re.compile(r"^- ([^：\n]+)：[ \t]*\S", re.M)                    # 只算有寫內容的欄位


class ContentError(ValueError):
    """str(錯誤) 就是給使用者看的原因。"""


@dataclass
class Sources:
    lessons: str
    examples: dict[str, str]    # 檔案路徑 → 內容
    quiz: dict
    notes: str


@dataclass
class Chapter:
    name: str
    steps: dict[int, str | None]    # 步驟 → 教材「程式：」寫的內容，沒有程式就是 None


@dataclass
class Site:
    chapters: dict[int, Chapter]
    code: dict[str, dict[tuple[int, int], str | None]]    # 模型 →（章, 步驟）→ 程式碼
    quiz: dict


def _read(path: Path) -> str:
    return path.read_bytes().decode()    # decode() 固定用 UTF-8，不受電腦的預設編碼影響


def read_sources(root: Path) -> Sources:
    return Sources(
        lessons=_read(root / "docs/教材.md"),
        examples={f"examples/{path.name}": _read(path) for path in (root / "examples").glob("*.py")},
        quiz=json.loads(_read(root / "docs/題庫.json")),
        notes=_read(root / "docs/踩坑筆記.md"),
    )


def cells(text: str) -> dict[str, str]:
    """把範例檔切成一格一格：格名 → 程式碼。"""
    return dict(CELL.findall(text))


def build(sources: Sources) -> Site:
    chapters = _chapters(sources.lessons)
    code = {model: _code(chapters, sources.examples, model) for model in MODELS}
    _check_quiz(sources.quiz)
    _check_notes(sources.notes)
    return Site(chapters, code, sources.quiz)


def longest_answers(quiz: dict) -> int:
    """正確答案剛好是最長選項的章節測驗有幾題（一樣長也算）。"""
    count = 0
    for chapter in quiz["chapters"]:
        for question in chapter["questions"]:
            lengths = [len(option["text"]) for option in question["options"]]
            count += lengths[question["answer"]] == max(lengths)
    return count


def _chapters(lessons: str) -> dict[int, Chapter]:
    return {
        int(number): Chapter(name, {int(step): _program(body) for step, body in STEP.findall(chapter)})
        for number, name, chapter in CHAPTER.findall(lessons)
    }


def _program(step: str) -> str | None:
    found = PROGRAM.search(step)
    return found[1] if found else None


def _code(chapters: dict[int, Chapter], examples: dict[str, str], model: str) -> dict[tuple[int, int], str | None]:
    # 教材「程式：」的寫法 → 程式碼
    programs = {None: None, "model": examples[MODELS[model]]}
    for path, text in examples.items():
        programs |= {f"`{path}`「{name}」": code for name, code in cells(text).items()}
    result = {}
    for number, chapter in chapters.items():
        for step, program in chapter.steps.items():
            if program not in programs:
                raise ContentError(f"第 {number} 章步驟 {step} 找不到程式{program.rpartition('`')[2]}")
            result[number, step] = programs[program]
    return result


def _check_quiz(quiz: dict) -> None:
    for chapter in quiz["chapters"]:
        for question in chapter["questions"]:
            _check_options(f"題目 {question['id']}", question)
    for final in quiz["final"]:
        for number, decision in enumerate(final["decisions"], 1):
            _check_options(f"綜合測驗 {final['id']} 的決定 {number}", decision)


def _check_options(where: str, question: dict) -> None:
    options = question["options"]
    for number, option in enumerate(options, 1):
        if not (option.get("why") or "").strip():
            raise ContentError(f"{where} 的第 {number} 個方法沒有說明")
    answer = question["answer"] + 1    # 題庫從 0 開始數，畫面從 1 開始
    if not 1 <= answer <= len(options):
        raise ContentError(f"{where} 的正確答案是第 {answer} 個方法，但只有 {len(options)} 個方法")


def _check_notes(notes: str) -> None:
    for number, note in enumerate(NOTE.findall(NOTES.fullmatch(notes)[1]), 1):
        written = NOTE_FIELD.findall(note)
        for field in NOTE_FIELDS:
            if field not in written:
                raise ContentError(f"踩坑筆記第 {number} 則少了「{field}」")
