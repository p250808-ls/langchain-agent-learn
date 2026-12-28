"""把教材、範例和題庫變成網頁（由 AI 維護）。只產生文字，不讀寫檔案；寫檔案由 app/__main__.py 做。

所有從教材和題庫來的文字都先經過 esc() 或 inline()，轉成安全的文字，不會被當成 HTML 執行。
"""
import re
from html import escape

from app.content import DEFAULT_MODEL, MODELS, Sources, build, cells
from app.lessons import ERRORS, Lesson, Step, read_lessons
from app.text import AUTHOR, CREDIT, HOME, LESSON, MISSING, NAV, NO_SCRIPT, QUIZ, SCREEN, SITE, WIP

READY = (6,)    # 已經做好的章；其他章先顯示「還在製作中」
NUMERALS = "一二三四五六七"
CODE_OPTION = re.compile(r"[\w.]+\(.*\)")    # 選項本身就是一行程式，例如 agent.invoke(…)


def render(sources: Sources) -> dict[str, str]:
    """檔案路徑（在 site/ 底下）→ 內容。內容有缺漏時，build 會停下來說明。"""
    site = build(sources)
    lessons = read_lessons(sources.lessons)
    files = {
        "index.html": home(lessons, sources.examples),
        "404.html": missing(),
        "final/index.html": wip(HOME["final"], "/final/"),
        "notes/index.html": wip(HOME["notes"], "/notes/"),
        "js/text.js": script_text(),
    }
    for number, lesson in lessons.items():
        path = f"ch{number}"
        if number in READY:
            code = {model: [site.code[model][number, n] for n in range(1, len(lesson.steps) + 1)] for model in MODELS}
            files[f"{path}/index.html"] = chapter(number, lesson, code)
            files[f"{path}/quiz/index.html"] = quiz(number, lesson, site.quiz["chapters"][number - 1]["questions"])
        else:
            files[f"{path}/index.html"] = wip(f"第 {number} 章：{lesson.name}", "/")
    return files


def script_text() -> str:
    """!r 會幫引號、反斜線、換行加上跳脫，JavaScript 讀出來和原文相同。"""
    words = "\n".join(f"  {key!r}: {text!r}," for key, text in SCREEN.items())
    return f"// 由 app/text.py 產生，不要直接改這個檔案。\nexport const TEXT = {{\n{words}\n}};\n"


# ── 共用的零件 ──

def esc(text: str) -> str:
    return escape(text)


def inline(text: str) -> str:
    """教材裡的 `程式` 和 **重點**，其他一律當成一般文字。"""
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc(text))
    return re.sub(r"`(.+?)`", r"<code>\1</code>", text)


def seal(text: str, kind: str) -> str:
    """印章是裝飾，旁邊一定有文字說明，所以報讀軟體不唸。"""
    return f'<span class="seal seal-{kind}" aria-hidden="true">{text}</span>'


def page(title: str, here: list[str], main: str, kind: str) -> str:
    """here：選單上要標成「目前位置」的網址；空的就都不標。"""
    links = "\n".join(
        f'<a href="{path}"{" class=\"here\"" if path in here else ""}>{name}</a>' for path, name in NAV)
    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="icon" href="/icon.svg">
<link rel="stylesheet" href="/site.css">
<script type="module" src="/js/app.js"></script>
</head>
<body>
<header class="header">
<div class="wrap">
<a class="brand" href="/">{seal("學", "logo")}{SITE}</a>
<nav aria-label="網站">
{links}
</nav>
</div>
</header>
<main class="wrap {kind}">
<noscript><p class="notice">{NO_SCRIPT}</p></noscript>
<p class="notice" id="no-save" role="status" hidden>{SCREEN["no_save"]}</p>
{main}
</main>
<footer>
<div class="sign">{AUTHOR} {seal("張", "sign")}</div>
{CREDIT}
</footer>
</body>
</html>
"""


# ── 首頁 ──

def home(lessons: dict[int, Lesson], examples: dict[str, str]) -> str:
    rows = "\n".join(f"""<a class="row" href="/ch{n}/" data-chapter="{n}">
<span class="row-number">{NUMERALS[n - 1]}</span>
<span class="row-name">{esc(lesson.name)}</span>
<span class="row-about">{esc(lesson.goal.removesuffix("。"))}</span>
<span class="status"><span class="status-seal" hidden>{seal("完", "done")}</span><span class="status-text">{
    SCREEN["status_new"]}</span></span>
</a>""" for n, lesson in lessons.items())
    return page(SITE, ["/"], f"""<div class="hero">
<div class="hero-text">
<h1>{HOME["title"]}</h1>
<p>{HOME["intro"]}</p>
<div class="actions"><a class="button main-button" id="start" href="/ch1/">{SCREEN["button_start"]}</a>
<span class="muted" id="start-note">{SCREEN["note_start"]}</span></div>
</div>
<div class="wave">
<p class="scroll">{HOME["scroll"]}</p>
<div class="demo">
{seal("學而<br>時習", "motto")}
<p>{HOME["demo"]}</p>
<pre>{esc(_demo(examples["examples/ch06.py"]))}</pre>
</div>
</div>
</div>
<div class="heading"><h2>{HOME["chapters"]}</h2><span class="muted">{HOME["chapters_note"]}</span></div>
<div class="rows">
{rows}
<a class="row row-final" href="/final/">
<span class="row-name">{HOME["final"]}</span>
<span class="row-about">{HOME["final_about"]}</span>
<span class="status">{HOME["final_status"]}</span>
</a>
</div>
<div class="notes">
<div><h2>{HOME["notes"]}</h2><p>{HOME["notes_about"]}</p></div>
<a class="button button-light" href="/notes/">{HOME["notes_link"]}</a>
</div>""", "home")


def _demo(example: str) -> str:
    """首頁示範的三行，直接從 examples/ch06.py 拿，不另外抄一份。"""
    found = cells(example)
    create = found["建立 Agent"].splitlines()[-1]
    ask = found["送出問題，取出回答"].splitlines()[-2:]
    return "\n".join([create, "", *ask])


# ── 教材 ──

def chapter(number: int, lesson: Lesson, code: dict[str, list[str]]) -> str:
    steps = "\n".join(
        f'<li><a href="#step-{n}">{n}<span>{esc(step.name)}</span></a></li>' for n, step in enumerate(lesson.steps, 1))
    others = "".join(_table(name, rows) for name, rows in lesson.tables.items() if name != ERRORS)
    sections = "\n".join(
        _step(number, n, step, {model: code[model][n - 1] for model in MODELS},
              others if n == len(lesson.steps) else "", n == len(lesson.steps))
        for n, step in enumerate(lesson.steps, 1))
    errors = lesson.tables[ERRORS]
    count = LESSON["errors_count"].format(count=len(errors) - 1)
    return page(f"第 {number} 章：{lesson.name}｜{SITE}", ["/"], f"""<div class="side">
<p class="muted">{LESSON["place"].format(chapter=number)}</p>
<h1>{seal(NUMERALS[number - 1], "chapter")}{esc(lesson.name)}</h1>
<nav aria-label="{LESSON["steps"]}">
<ol class="steps">
{steps}
</ol>
<a class="to-quiz" href="/ch{number}/quiz/">{LESSON["quiz"]}</a>
</nav>
</div>
<div class="lesson" data-lesson="{number}">
{sections}
<details class="errors">
<summary>{ERRORS}<span class="muted">{count}</span></summary>
{_grid(errors, "三欄")}
</details>
</div>""", "chapter")


def _step(chapter: int, number: int, step: Step, code: dict[str, str], extra: str, last: bool) -> str:
    fields = step.fields
    title = LESSON["step"].format(number=number, name=step.name)
    why = f"<p>{inline(fields['為什麼'])}</p>\n" if "為什麼" in fields else ""
    doing = {model: fields.get(f"在做什麼（{model}）", fields["在做什麼"]) for model in MODELS}
    pitfall = (f'<div class="pitfall"><h3>{LESSON["pitfall"]}</h3><p>{inline(fields["容易踩到的坑"])}</p></div>\n'
               if "容易踩到的坑" in fields else "")
    action = (f'<a class="button main-button" href="/ch{chapter}/quiz/">{LESSON["start_quiz"]}</a>' if last else
              f'<a class="button main-button" href="#step-{number + 1}">{LESSON["next"]}</a>')
    return f"""<section class="step" id="step-{number}"{"" if number == 1 else " hidden"}>
<h2 tabindex="-1">{esc(title)}</h2>
{why}{_models() if len(set(code.values())) > 1 else ""}<div class="code">
<div class="code-bar"><span class="file">{LESSON["file"]}</span><strong>{LESSON["cell"]}</strong>
<span class="copy-help" role="status"></span><button type="button" class="copy">{SCREEN["copy"]}</button></div>
{_by_model(code, lambda text: esc(text), "pre", ' tabindex="0"')}
</div>
<div class="facts">
<div><h3>{LESSON["doing"]}</h3>{_by_model(doing, inline, "p", ' class="doing"')}</div>
<div><h3>{LESSON["expect"]}</h3><p>{inline(fields["應該看到"])}</p></div>
</div>
{pitfall}{extra}<div class="actions">{action}
<a class="plain" href="/notes/">{LESSON["help"]}</a></div>
</section>"""


def _models() -> str:
    buttons = "".join(
        f'<button type="button" data-choose="{model}" '
        f'aria-pressed="{str(model == DEFAULT_MODEL).lower()}">{model}</button>'
        for model in MODELS)
    return f'<div class="models"><strong>{LESSON["models"]}</strong>{buttons}</div>\n'


def _by_model(texts: dict[str, str], show, tag: str, attributes: str) -> str:
    """兩種模型的內容一樣時只放一份；不一樣時各放一份，先顯示預設的模型。"""
    if len(set(texts.values())) == 1:
        return f"<{tag}{attributes}>{show(texts[DEFAULT_MODEL])}</{tag}>"
    return "\n".join(
        f'<{tag}{attributes} data-model="{model}"{"" if model == DEFAULT_MODEL else " hidden"}>{show(text)}</{tag}>'
        for model, text in texts.items())


def _table(name: str, rows: list[list[str]]) -> str:
    return f'<div class="compare"><h3>{esc(name)}</h3>\n{_grid(rows, "對照")}\n</div>\n'


def _grid(rows: list[list[str]], kind: str) -> str:
    """手機放不下三欄，會改成一筆一筆往下排，所以每一格都帶著自己的欄名。role 讓報讀軟體仍然知道這是表格。"""
    head, *body = rows
    columns = "".join(f'<th scope="col" role="columnheader">{inline(cell)}</th>' for cell in head)
    lines = "\n".join('<tr role="row">' + "".join(
        f'<th scope="row" role="rowheader">{inline(cell)}</th>' if not name else
        f'<td role="cell" data-label="{esc(name)}">{inline(cell)}</td>'
        for name, cell in zip(head, row, strict=True)) + "</tr>" for row in body)
    css = {"三欄": "grid", "對照": "grid grid-compare"}[kind]
    return (f'<table class="{css}" role="table"><thead role="rowgroup"><tr role="row">{columns}</tr></thead>\n'
            f'<tbody role="rowgroup">\n{lines}\n</tbody></table>')


# ── 測驗 ──

def quiz(number: int, lesson: Lesson, questions: list[dict]) -> str:
    tabs = "\n".join(
        f'<a href="#q{n}"><span class="unseen">第</span>{NUMERALS[n - 1]}<span class="unseen">題</span>'
        '<span class="mark"></span></a>' for n in range(1, len(questions) + 1))
    sections = "\n".join(_question(n, question) for n, question in enumerate(questions, 1))
    learned = "\n".join(f"<li>{esc(question['lesson'])}</li>" for question in questions)
    title = QUIZ["title"].format(chapter=number)
    return page(f"{title}｜{SITE}", ["/"], f"""<a class="plain" href="/ch{number}/">{
        esc(QUIZ["back"].format(chapter=number, name=lesson.name))}</a>
<nav class="tabs" aria-label="{QUIZ["tabs"]}">
{tabs}
</nav>
<div data-quiz="{number}">
{sections}
<section id="done" hidden>
<div class="passed">{seal("合格", "passed")}<h1 tabindex="-1">{SCREEN["all_solved"].format(chapter=number)}</h1></div>
<p id="done-count"></p>
<h2>{QUIZ["lessons"]}</h2>
<ol class="learned">
{learned}
</ol>
<div class="actions"><a class="button main-button" href="/final/">{QUIZ["final"]}</a>
<button type="button" class="button button-light" id="redo">{SCREEN["redo"]}</button></div>
</section>
</div>""", "quiz")


def _question(number: int, question: dict) -> str:
    code = f'<pre tabindex="0">{esc(question["code"])}</pre>\n' if "code" in question else ""
    options = "\n".join(_option(letter, option)
                        for letter, option in zip("ABCD", question["options"], strict=True))
    return f"""<section class="question" id="q{number}" data-answer="{question["answer"]}" hidden>
<p class="muted">{QUIZ["place"].format(number=number)}</p>
<h1 tabindex="-1">{esc(question["title"])}</h1>
<p>{esc(question["story"])}</p>
{code}<h2>{esc(question["ask"])}</h2>
<div class="options">
{options}
</div>
<div class="result" tabindex="-1" hidden>
<div class="verdict">{seal("解", "solved")}<strong></strong></div>
<p></p>
</div>
<div class="actions"><button type="button" class="button main-button">{SCREEN["try"]}</button>
<span class="muted hint" role="status">{SCREEN["pick"]}</span></div>
</section>"""


def _option(letter: str, option: dict) -> str:
    kind = ' class="is-code"' if CODE_OPTION.fullmatch(option["text"]) else ""
    return (f'<button type="button" class="option" aria-pressed="false" data-why="{esc(option["why"])}">'
            f'<span class="letter">{letter}</span><span{kind}>{esc(option["text"])}</span></button>')


# ── 還在製作中、找不到 ──

def wip(name: str, here: str) -> str:
    return page(f"{name}｜{SITE}", [here], f"""<p class="muted">{esc(name)}</p>
<h1>{WIP["title"]}</h1>
<p>{WIP["about"]}</p>
<div class="actions"><a class="button main-button" href="/ch6/">{WIP["open"]}</a>
<a class="plain" href="/">{WIP["home"]}</a></div>""", "simple")


def missing() -> str:
    return page(f"{MISSING['title']}｜{SITE}", [], f"""<h1>{MISSING["title"]}</h1>
<p>{MISSING["why"]}</p>
<p>{MISSING["how"]}</p>
<div class="actions"><a class="button main-button" href="/">{WIP["home"]}</a></div>""", "simple")
