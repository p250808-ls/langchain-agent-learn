"""規格變異測試：故意把規格「」裡的預期值改掉，看測試會不會變紅。

用法：
    python tools/spec_mutation.py [--project 專案資料夾] [--out spec-mutation.json] [--jobs N]

做法：
1. 找出測試要跑的規格（pyproject.toml 的 testpaths 底下，用 scenarios("…feature") 接上的規格；
   scenarios("../specs") 這種接上整個資料夾的，資料夾裡的規格都算）。
2. 每個場景裡，「那麼」以後的句子（包括接著寫的「而且」「並且」「但是」）裡的預期值：
   - 「」裡的值：改掉它（數字加 1，文字前面加「✗」；固定的結論改成相反的說法）。
   - 「」外面的數字：加 1（例如「支出 120 元」改成「支出 121 元」）。
   - 「」外面固定的結論：改成相反的說法（放行 ↔ 要求確認、可以合併 ↔ 不能合併）。
   - 門檻句（「低於 5%」「至少 95%」）：加 1 只是放寬，本來就會通過，改成不可能達到的值：
     低於／少於／小於／未滿 → 0；不超過／以下／最多 → -1；至少／高於／以上 → 達不到的大數字
     （數字和以下／以上中間可以夾著單位，例如「100 元以下」）。
     改了以後步驟報錯或對不上（例如不接受負數），不算抓到：改用步驟接受、但比原本更嚴的值再試。
     比對沒過算抓到；一路試到步驟接受的最嚴的值都照樣通過，代表步驟沒有比對門檻，算沒抓到。
     找不到更嚴、步驟又接受的值，才列為沒辦法檢查。
   - 「那麼」句底下的表格（例如「那麼 轉給 Claude 的對話是」接著一張表）：第一列是欄名（句型固定的字），
     不改；之後每一格都是預期值，各改一次。「假設」「當」底下的表格是輸入，不改。
   - 場景大綱的欄位（例如 <金額>、「<回覆>」）：例子表格每一列的那一格各改一次。
     這一欄在「假設」「當」裡也用到時，表格不動（改了等於連前提一起改），改成只把「那麼」句裡的 <欄位>
     換成改過的值，輸入不動。
     <…> 裡的名字不是例子表格的欄名時（例如代號 <身分證_1>），它只是一般文字，照樣改。
   - 否定句（「」前面緊接著「沒有」「不」等字，例如「報表沒有寫「X」」）：把 X 改掉本來就還會通過，
     不改，列為沒辦法檢查。
3. 每改一個值，就只跑那一個場景一次：變紅算「抓到」，照樣通過算「沒抓到」。
   先不改任何值跑一次那個場景，本來就不會過的話，裡面的值列為沒辦法檢查（不然每個都會被誤算成抓到）。
   改了以後句子對不上任何步驟（改到的是句型固定的字），不算抓到，列為沒辦法檢查。
4. 真的沒辦法改的句子一律列進「沒辦法檢查」，不悄悄跳過；另外算出「那麼」句一共幾句、其中幾句有被檢查
   （至少改了一個值、改的值全部抓到，而且句子裡沒有改不了的值）。

跑的時候把專案複製到 spec-mutants/ 底下（跟 mutmut 的 mutants/ 一樣），不會動到原本的檔案；跑完就刪掉。
結果寫成 JSON：{"total": 改掉幾個, "killed": 抓到幾個, "survived": [沒抓到的值],
              "unchecked": [沒被檢查的「那麼」句和原因], "fixed": [句型固定的字（改了只會對不上步驟）],
              "then_total": 「那麼」句幾句, "then_checked": 其中幾句有被檢查}
專案裡還沒有任何規格檔時，另外加上 "no_specs": true（報表會寫「還沒有規格可以檢查」）。
"""
import argparse
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 繁中 Gherkin 的關鍵字：假設／假如／假定（前提）、當（動作）、那麼（預期）、而且／並且／同時、但是（接著寫）
STEP = re.compile(r"^\s*(假設|假如|假定|當|那麼|而且|並且|同時|但是)\s+(.*?)\s*$")
GIVEN_WHEN = ("假設", "假如", "假定", "當")
SCENARIO = re.compile(r"^\s*(場景|場景大綱|背景|劇本|劇本大綱)\s*:")
EXAMPLES = re.compile(r"^\s*例子\s*:")
# 否定：「」前面有完整的否定詞（沒有、不是、不會、沒、不、無、未），中間最多隔 3 個字，例如「沒有寫「」「回覆不是「」。
# 「沒抓到的句子有「」這種，「沒」離「」很遠、不是在否定「」裡的值，不算。
# 否定詞是另一個詞的一部分時也不算（例如「不只」「無論」；「類別」的「別」本來就不是否定詞）
NEGATION = re.compile(r"沒有|不是|不會|沒|不|無|未")
NOT_NEGATION = ("不只", "不僅", "不但", "無論", "未來")
COLUMN = re.compile(r"<([^<>]+)>")
NUMBER = re.compile(r"\d+")
# 固定的結論和它相反的說法
OPPOSITE = {"放行": "要求確認", "要求確認": "放行", "可以合併": "不能合併", "不能合併": "可以合併"}
OPPOSITE_WORDS = re.compile("|".join(sorted(OPPOSITE, key=len, reverse=True)))
# 門檻句：「低於 5%」改成「低於 6%」只是放寬，本來就會通過。依方向改成不可能達到的值：
# 低於／少於／小於／未滿 → 0；不超過／以下／最多 → -1；
# 至少／高於／以上（和意思一樣的超過、不低於、不少於）→ 達不到的大數字。
# 步驟不接受這個值（報錯）時，再找步驟接受、但比原本更嚴的值試（見 tighter）
IMPOSSIBLE = "999999999"
LIMIT_VALUE = {"低於": "0", "少於": "0", "小於": "0", "未滿": "0", "不超過": "-1", "以下": "-1", "最多": "-1",
               "至少": IMPOSSIBLE, "高於": IMPOSSIBLE, "以上": IMPOSSIBLE, "超過": IMPOSSIBLE,
               "不低於": IMPOSSIBLE, "不少於": IMPOSSIBLE}
_VALUE = r"-?\d+(?:\.\d+)?|<[^<>]+>"
# 數字和以下／以上中間可以夾著單位（「100 元以下」「3 天以上」「95% 以上」）
LIMIT = re.compile(r"(?P<before>不超過|不低於|不少於|低於|少於|小於|未滿|最多|至少|高於|超過)\s*(?P<n>" + _VALUE + r")"
                   r"|(?P<n2>" + _VALUE + r")\s*(?:%|[^\W\d_]{1,3})?\s*(?P<after>以下|以上)")
SKIP = {".venv", "mutants", "spec-mutants", "e2e", "__pycache__", ".pytest_cache", "htmlcov", ".git",
        "node_modules", "test-results"}


def quotes(text: str) -> list[tuple[int, int]]:
    """最外層的「」：回傳每一段裡面文字的（開始, 結束）位置。裡面可以再有「」。"""
    spans, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch == "「":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == "」" and depth:
            depth -= 1
            if depth == 0:
                spans.append((start, i))
    return spans


def double_quotes(text: str) -> list[tuple[int, int]]:
    """英文雙引號 "…"：回傳每一段裡面文字的（開始, 結束）位置。「」裡的 " 是文字，不算。"""
    spans, depth, start = [], 0, None
    for i, ch in enumerate(text):
        if start is None and ch == "「":
            depth += 1
        elif start is None and ch == "」" and depth:
            depth -= 1
        elif ch == '"' and depth == 0:
            if start is None:
                start = i + 1
            else:
                spans.append((start, i))
                start = None
    return spans


def values(line: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """（句子裡所有引號的外框，要改的值的（開始, 結束））。
    「」裡的值照舊整段改；"…" 裡沒有「」就整段改，有「」就只改「」裡的值（例如訊息
    "不允許從「已付款」改為「已出貨」" 改「已付款」和「已出貨」），這時「」前面的「不」是訊息的字，不算否定。"""
    dq = double_quotes(line)
    masked = list(line)
    for a, b in dq:
        masked[a:b] = " " * (b - a)
    corner = quotes("".join(masked))
    found = list(corner)
    for a, b in dq:
        inner = quotes(line[a:b])
        found += [(a + x, a + y) for x, y in inner] if inner else [(a, b)]
    return sorted(corner + dq), sorted(found)


def negated(before: str) -> bool:
    """「」前面這段文字，是不是在否定「」裡的值。"""
    for m in NEGATION.finditer(before):
        rest = before[m.end():]
        if len(rest) <= 3 and not re.search(r"[「」，。、；]", rest) and not before.startswith(NOT_NEGATION, m.start()):
            return True
    return False


def mutate(value: str) -> str:
    """固定的結論改成相反的說法；數字加 1；都不是就在前面加「✗」。"""
    if value in OPPOSITE:
        return OPPOSITE[value]
    m = NUMBER.search(value)
    if m:
        return value[:m.start()] + str(int(m[0]) + 1) + value[m.end():]
    return "✗" + value


def cells(row: str) -> list[tuple[int, int]]:
    """表格一列裡每一格文字的（開始, 結束）位置；「\\|」是格子裡的 |，不是分隔線。"""
    bars = [i for i, ch in enumerate(row) if ch == "|" and (i == 0 or row[i - 1] != "\\")]
    spans = []
    for a, b in zip(bars, bars[1:], strict=False):
        text = row[a + 1:b]
        lead = len(text) - len(text.lstrip())
        spans.append((a + 1 + lead, a + 1 + len(text.rstrip())))
    return spans


def blocks(lines: list[str]) -> tuple[list[str], list[tuple[int, int]]]:
    """（場景前面的共同部分，每個場景的（開始行, 結束行））；背景算共同部分。"""
    starts = [i for i, line in enumerate(lines) if SCENARIO.match(line) and not line.strip().startswith("背景")]
    if not starts:
        return lines, []

    def before_tags(i: int) -> int:
        """下一個場景上面的標籤（例如 @attack）屬於下一個場景，不能留在這個場景的結尾（單獨跑時規格會不合法）。"""
        while i > 0 and lines[i - 1].strip().startswith("@"):
            i -= 1
        return i
    ends = [before_tags(i) for i in starts[1:]] + [len(lines)]
    return lines[:before_tags(starts[0])], list(zip(starts, ends, strict=True))


def _outside(line: str, start: int, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """句子裡「」外面的各段（開始, 結束）位置。"""
    parts, last = [], start
    for a, b in spans:
        parts.append((last, a - 1))
        last = b + 1
    return parts + [(last, len(line))]


def examples_table(lines: list[str], start: int, end: int) -> tuple[list[str] | None, list[int]]:
    """場景大綱的例子表格：（欄名，每一列資料的行號）。"""
    header, rows, in_examples = None, [], False
    for i in range(start, end):
        if EXAMPLES.match(lines[i]):
            in_examples, header = True, None
        elif in_examples and lines[i].strip().startswith("|"):
            if header is None:
                header = [lines[i][a:b] for a, b in cells(lines[i])]
            else:
                rows.append(i)
    return header, rows


def candidates(path: str, lines: list[str], start: int, end: int) -> tuple[list[dict], list[dict], list[dict]]:
    """一個場景裡（要改的值，沒辦法檢查的句子，所有的「那麼」句）。"""
    todo, cannot, sentences = [], [], []
    phase, in_examples = None, False
    then_step: tuple[dict, list] | None = None     # 目前這句「那麼」句（它底下的表格格子也是預期值）
    table_header = False                           # 下一列表格是不是這句的欄名（句型固定的字，不改）
    setup_columns: set[str] = set()
    then_columns: dict[str, list[tuple[dict, int, int, int]]] = {}   # 欄位：[(句子, 行, 開始, 結束)]
    # 只有場景大綱、而且名字是例子表格欄名的 <…> 才是欄位；其他 <…>（例如代號 <身分證_1>）只是一般文字
    header, rows = examples_table(lines, start, end) if "大綱" in lines[start] else (None, [])
    columns = set(header or [])

    def add(where: dict, r: int, a: int, b: int, keys: list, word: str | None = None) -> None:
        """word：門檻的字（例如「低於」），有的話改成不可能達到的值，不是加 1。"""
        value = lines[r][a:b]
        todo.append({**where, "edit": (r, a, b), "value": value, "keys": keys, "limit": bool(word),
                     "new": LIMIT_VALUE[word] if word else mutate(value)})

    def add_value(where: dict, r: int, a: int, b: int, keys: list) -> None:
        """「」裡或表格格子裡的值：裡面有例子表格的欄位，就改例子表格；沒有就整段當一般文字改。"""
        found = [p for p in COLUMN.finditer(lines[r][a:b]) if p[1] in columns]
        if found:
            p = found[0]
            then_columns.setdefault(p[1], []).append((where, r, a + p.start(), a + p.end(), None))
        else:
            add(where, r, a, b, keys)

    for i in range(start, end):
        line = lines[i]
        if EXAMPLES.match(line):
            in_examples = True
            continue
        if line.strip().startswith("|"):
            # 「那麼」句底下的表格：第一列是欄名，之後每一格都是預期值
            if not in_examples and then_step:
                if table_header:
                    table_header = False
                else:
                    for a, b in cells(line):
                        add_value(*then_step[:1], i, a, b, then_step[1])
            continue
        m = STEP.match(line)
        if not m:
            continue
        if m[1] in GIVEN_WHEN:
            phase = "setup"
        elif m[1] == "那麼":
            phase = "then"
        table_header = True
        if phase != "then":
            setup_columns |= set(COLUMN.findall(line)) & columns
            then_step = None
            continue
        where = {"file": path, "line": i + 1, "text": f"{m[1]} {m[2]}"}
        key = [(path, i + 1)]
        then_step = (where, key)
        sentences.append(where)
        spans, found = values(line)
        # 否定看的是整個引號外框前面的字；"…" 被否定時，裡面的「」也一起不改
        negative = [(a, b) for a, b in spans if negated(line[:a - 1])]
        if negative:
            cannot.append({**where, "reason": "否定句：把預期值改掉本來就還會通過"})
        for a, b in found:
            if any(x <= a and b <= y for x, y in negative):
                continue
            add_value(where, i, a, b, key)
        for a, b in _outside(line, m.start(2), spans):
            segment = line[a:b]
            limits = {}                                  # 門檻的值：（開始, 結束）→ 門檻的字
            for hit in LIMIT.finditer(segment):
                group = "n" if hit["n"] else "n2"
                limits[(hit.start(group), hit.end(group))] = hit["before"] or hit["after"]
            column_hits = [p for p in COLUMN.finditer(segment) if p[1] in columns]
            placeholders = [(p.start(), p.end()) for p in column_hits]
            for p in column_hits:
                word = limits.get((p.start(), p.end()))
                then_columns.setdefault(p[1], []).append((where, i, a + p.start(), a + p.end(), word))
            for (s, e), word in limits.items():
                if (s, e) not in placeholders:
                    add(where, i, a + s, a + e, key, word)
            taken = placeholders + list(limits)
            for hit in [*NUMBER.finditer(segment), *OPPOSITE_WORDS.finditer(segment)]:
                if not any(s <= hit.start() < e for s, e in taken):
                    add(where, i, a + hit.start(), a + hit.end(), key)
    for name, places in then_columns.items():
        wheres = [w for w, *_ in places]
        col = header.index(name)
        for r in rows:
            cell = lines[r][slice(*cells(lines[r])[col])]
            if name in setup_columns:
                # 這一欄也是輸入：表格不動，只把「那麼」句裡的 <欄位> 換成改過的值
                for where, i, a, b, word in places:
                    todo.append({**where, "edit": (i, a, b), "value": cell, "limit": bool(word),
                                 "new": LIMIT_VALUE[word] if word else mutate(cell),
                                 "keys": [(where["file"], where["line"])]})
            else:
                add(wheres[0], r, *cells(lines[r])[col], [(w["file"], w["line"]) for w in wheres], places[0][4])
    return todo, cannot, sentences


# 收集測試時，問 pytest-bdd 每個測試接上了哪一份規格的哪一個場景（不跑測試，也不猜寫法）
PROBE = '''import json, os
from pytest_bdd.scenario import scenario_wrapper_template_registry as registry


def pytest_collection_finish(session):
    found = []
    for item in session.items:
        template = registry.get(getattr(item, "obj", None))
        if template is not None:
            found.append({"feature": template.feature.filename, "scenario": template.name, "test": str(item.path)})
    with open(os.environ["SPEC_MUTATION_PROBE"], "w", encoding="utf-8") as out:
        json.dump(found, out)
'''


def bound_features(project: Path) -> dict[Path, dict]:
    """{規格檔: {"test": 接上它的測試檔, "scenarios": {接上的場景名稱}}}：照 pytest 實際收集到的，
    scenarios("a.feature", "b.feature")、scenarios("資料夾")、@scenario 都算。問不到就出錯（報表會寫「沒跑完」）。"""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "_spec_mutation_probe.py").write_text(PROBE, encoding="utf-8")
        out = Path(tmp) / "found.json"
        # 子程式一律用 UTF-8 印、這裡也用 UTF-8 讀：Windows 預設編碼（例如 cp950）讀不懂中文時，輸出會變成 None
        env = {**os.environ, "SPEC_MUTATION_PROBE": str(out), "PYTHONUTF8": "1",
               "PYTHONPATH": os.pathsep.join(filter(None, [tmp, os.environ.get("PYTHONPATH")]))}
        command = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                   "-p", "_spec_mutation_probe"]
        subprocess.run(command, cwd=project, capture_output=True, text=True, encoding="utf-8", env=env, timeout=600)
        if not out.is_file():
            raise RuntimeError("問不到 pytest 接上了哪些規格（收集測試失敗）")
        found: dict[Path, dict] = {}
        for row in json.loads(out.read_text(encoding="utf-8")):
            entry = found.setdefault(Path(row["feature"]).resolve(), {"test": Path(row["test"]), "scenarios": set()})
            entry["scenarios"].add(row["scenario"])
        return found


def has_specs(project: Path) -> bool:
    """專案裡有沒有任何規格檔（.feature），略過虛擬環境、暫存資料夾這些不是專案自己的檔案。"""
    for _folder, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP]
        if any(f.endswith(".feature") for f in files):
            return True
    return False


def run_one(copy: Path, feature: Path, test: Path, text: str) -> str:
    """在複本裡把規格換成 text，跑接上它的測試檔。
    回傳 "passed"（通過）、"failed"（比對沒過，變紅）、"error"（變紅，但不是比對沒過，例如步驟看到不合法的值就報錯）
    或 "no_step"（改了以後句子對不上任何步驟：「」裡是句型固定的字，不是預期值，這種變紅不算抓到）。"""
    target = copy / feature
    original = target.read_text(encoding="utf-8")
    target.write_text(text, encoding="utf-8")
    try:
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-rf", "-p", "no:cacheprovider", str(test)],
                              cwd=copy, capture_output=True, text=True, encoding="utf-8", timeout=300,
                              # 失敗摘要不要截斷（場景名稱很長時）；中文輸出一律用 UTF-8 印、用 UTF-8 讀
                              env={**os.environ, "COLUMNS": "100000", "PYTHONUTF8": "1"})
        if done.returncode == 0:
            return "passed"
        if "StepDefinitionNotFoundError" in done.stdout:
            return "no_step"
        failed = [line for line in done.stdout.splitlines() if line.startswith("FAILED ")]
        return "failed" if any(" - AssertionError" in x or " - assert " in x for x in failed) else "error"
    except subprocess.TimeoutExpired:
        return "failed"
    finally:
        target.write_text(original, encoding="utf-8")


def tighter(run, original: str, rejected: str) -> tuple[str, str]:
    """門檻改成不可能的值（rejected）以後步驟報錯：步驟不接受這個值，不代表有比對門檻。
    在原本的門檻和 rejected 之間，找步驟接受、但比原本更嚴的整數再試（每次取中間）：
    比對沒過（failed）→ 步驟有比對門檻；一路試到步驟接受的最嚴的值都照樣通過（passed）→ 步驟沒有比對門檻。
    回傳（結果, 最後試的值）；找不到更嚴、步驟又接受的值，回傳（"error", rejected）。"""
    try:
        ok, bad = float(original), float(rejected)
    except ValueError:
        return "error", rejected
    tried = None
    for _ in range(64):
        c = math.floor((ok + bad) / 2) if bad > ok else math.ceil((ok + bad) / 2)
        if not min(ok, bad) < c < max(ok, bad):
            break
        status = run(str(c))
        if status == "failed":
            return "failed", str(c)
        if status == "passed":
            ok, tried = c, str(c)
        else:
            bad = c
    return ("passed", tried) if tried else ("error", rejected)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--out", default="spec-mutation.json")
    ap.add_argument("--jobs", type=int, default=min(os.cpu_count() or 1, 8))
    args = ap.parse_args(argv)
    project = Path(args.project).resolve()

    # 先整理出要跑的工作：每個場景單獨成一份規格（共同部分＋這個場景），先不改跑一次，再每個值改一次
    jobs, cannot, sentences = [], [], []
    bound = bound_features(project)
    for feature, entry in sorted(bound.items()):
        rel, test = feature.relative_to(project), entry["test"]
        lines = feature.read_text(encoding="utf-8").splitlines()
        common, scenes = blocks(lines)
        for start, end in scenes:
            if SCENARIO.sub("", lines[start], count=1).strip() not in entry["scenarios"]:
                continue                       # 這個場景沒有接上任何測試（例如 @scenario 只接了別的場景）
            todo, skipped, said = candidates(rel.as_posix(), lines, start, end)
            cannot += skipped
            sentences += said
            if todo:
                jobs.append({"feature": rel, "test": test.relative_to(project), "common": common,
                             "lines": lines, "start": start, "end": end, "todo": todo})

    def source(job: dict, item: dict | None) -> str:
        lines = list(job["lines"])
        if item:
            r, a, b = item["edit"]
            lines[r] = lines[r][:a] + item["new"] + lines[r][b:]
        return "\n".join(job["common"] + lines[job["start"]:job["end"]]) + "\n"

    work = project / "spec-mutants"
    shutil.rmtree(work, ignore_errors=True)
    copies: queue.Queue = queue.Queue()
    jobs_n = max(1, args.jobs)
    for n in range(jobs_n):
        dest = work / f"w{n}"
        shutil.copytree(project, dest, ignore=lambda _d, names: [x for x in names if x in SKIP])
        copies.put(dest)

    def task(job: dict, edit) -> str:
        copy = copies.get()
        try:
            return run_one(copy, job["feature"], job["test"], source(job, edit))
        finally:
            copies.put(copy)

    try:
        with ThreadPoolExecutor(max_workers=jobs_n) as pool:
            baseline = list(pool.map(lambda job: task(job, None), jobs))
            runnable = []
            for job, ok in zip(jobs, baseline, strict=True):
                if ok == "passed":
                    runnable += [(job, item) for item in job["todo"]]
                else:
                    cannot += [{k: item[k] for k in ("file", "line", "text")}
                               | {"reason": "單獨跑這個場景本來就不會過，沒辦法比較"} for item in job["todo"]]
            results = list(pool.map(lambda pair: task(pair[0], pair[1]), runnable))
            # 門檻改成不可能的值以後步驟報錯或對不上：改用步驟接受、但更嚴的值再試（見 tighter）
            retry = [n for n, ((_j, item), st) in enumerate(zip(runnable, results, strict=True))
                     if item.get("limit") and st in ("error", "no_step")]

            def narrow(n: int) -> tuple[str, str]:
                job, item = runnable[n]
                return tighter(lambda v: task(job, {**item, "new": v}), item["value"], item["new"])
            for n, (status, value) in zip(retry, pool.map(narrow, retry), strict=True):
                if status != "error":
                    results[n] = status
                    runnable[n] = (runnable[n][0], {**runnable[n][1], "new": value})
    finally:
        shutil.rmtree(work, ignore_errors=True)

    survived, fixed, killed, total = [], [], 0, 0
    outcome: dict[tuple, set] = {}
    for (_job, item), status in zip(runnable, results, strict=True):
        if item.get("limit") and status in ("error", "no_step"):
            # 門檻改成不可能的值以後，步驟報錯或對不上（例如步驟不接受負數）：不是比對沒過，不能算抓到
            cannot.append({k: item[k] for k in ("file", "line", "text")}
                          | {"reason": f"門檻改成「{item['new']}」以後步驟出錯或對不上，不是比對沒過，沒辦法判斷"})
            continue
        if status == "error":
            # 值改掉以後步驟報錯（例如把「✗餐飲」轉成固定選項時轉不過去）：不是比對沒過，不能算抓到
            cannot.append({k: item[k] for k in ("file", "line", "text")}
                          | {"reason": f"「{item['value']}」改成「{item['new']}」以後步驟出錯，"
                                       "不是比對沒過，沒辦法判斷"})
            continue
        for key in item["keys"]:
            outcome.setdefault(key, set()).add(status)
        if status == "no_step":
            fixed.append({k: item[k] for k in ("file", "line", "text", "value")})
            continue
        total += 1
        if status == "passed":
            survived.append({k: item[k] for k in ("file", "line", "text", "value")} | {"changed_to": item["new"]})
        else:
            killed += 1
    # 有被檢查：至少改了一個值，改的全部抓到，而且句子裡沒有改不了的值（句型固定的字不是預期值，不算）
    reasons: dict[tuple, str] = {}
    for item in cannot:
        reasons.setdefault((item["file"], item["line"]), item["reason"])
    missed = {(s["file"], s["line"]) for s in survived}
    unchecked = []
    for s in sentences:
        key = (s["file"], s["line"])
        seen = outcome.get(key, set())
        if "failed" in seen and key not in missed and key not in reasons:
            continue
        reason = (reasons.get(key) or ("有值改掉以後測試照樣通過" if key in missed else "")
                  or ("只有句型固定的字，沒有預期值" if "no_step" in seen else "句子裡沒有可以改的值"))
        unchecked.append({**s, "reason": reason})
    result = {"total": total, "killed": killed, "survived": survived, "unchecked": unchecked, "fixed": fixed,
              "then_total": len(sentences), "then_checked": len(sentences) - len(unchecked),
              "features": sorted(f.relative_to(project).as_posix() for f in bound)}
    if not has_specs(project):
        # 新專案還沒寫規格：不是工具出錯。有規格卻一個值都沒改到，報表會當成出問題擋下
        result["no_specs"] = True
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"規格預期值：改掉 {total} 個，抓到 {killed} 個；「那麼」句共 {len(sentences)} 句，"
          f"其中 {len(sentences) - len(unchecked)} 句有被檢查")
    print(f"那麼句沒被檢查：{len(unchecked)} 句")
    print(f"句型固定的字：{len(fixed)} 處")
    return 0


if __name__ == "__main__":
    sys.exit(main())
