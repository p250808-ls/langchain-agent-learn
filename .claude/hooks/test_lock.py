"""測試鎖：tests/ 平常鎖住，使用者自己在訊息開頭打「#解鎖測試」才解鎖一輪。

解鎖時在後面寫出檔名（例如「#解鎖測試 tests/test_a.py」），只有這些檔案可以直接改，其他檔案每次都要問人；
沒寫檔名，就每個檔案都要問人。

Claude Code 在這些時間點呼叫這個檔案（事件從標準輸入送進來）：
  PreToolUse          AI 要改檔案、執行指令之前：沒解鎖就擋下改 tests/ 的動作；看不出會不會改到的指令，一律問人
  PostToolUse         動作做完
  PostToolUseFailure  動作失敗（失敗的指令也可能已經改到檔案）
  UserPromptSubmit    使用者送出訊息時：開頭是「#解鎖測試」就解鎖這一輪；另外檢查「一律允許」執行腳本的規則
  Stop                這一輪結束時：有解鎖就鎖回、存下 diff

指令會不會改到 tests/，和守門員用同一套判斷（shared.py）。
事前的檢查只看得到指令文字（路徑藏在腳本裡就看不到），所以上面每個時間點都會比對 tests/ 的內容：
沒經過使用者同意就變了，後面的修改全部先停下來，只能查看。中途取消的動作沒有「做完」的通知，靠下一個動作開始前比對。
算同意的只有：這一輪解鎖時寫出的檔案、解鎖那一輪在視窗同意的檔案、看過清單以後打的「#解鎖測試」（後面沒有別的字）。
已經停下來時寫出檔名是要還原：那一輪結束時，不要的內容還在就繼續停著，AI 改成別的內容才算同意，並列出來。
切換分支、合併帶來的是同意過的版本 → 放行，顯示一行通知（判斷方式和守門員一樣）。

紀錄放在 .claude/test-lock/（不提交；守門員不讓 AI 改這個資料夾）：
state.json 是同意過的版本（指紋，有檢查碼），baseline.json 是上次鎖回時的完整內容（用來存 diff 和還原）。
"""
import difflib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import guard
import shared
from guard import (
    ABSENT,
    MENTION,
    base_name,
    because,
    committed,
    describe,
    differences,
    explain_command,
    fingerprint,
    head_of,
    head_steps,
    moved_by_git,
)
from guard import names as short_list

KEYWORD = shared.UNLOCK_TESTS
HIDDEN = "還有看不出是哪一個的檔案"
UNSEEN = "⚠️ 下面這份清單你還沒看過（可能是看過以後又被改了，或上次的清單沒有列完整），所以"
CACHES = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".hypothesis"}     # 跑測試產生的暫存檔，不比對
# 「一律允許」的規則裡執行的是一個腳本檔：腳本內容可以隨時被改掉，執行時卻不會再問人
SCRIPT = re.compile(r"\.(py|js|mjs|cjs|ts|sh|bash|ps1|bat|cmd|rb|pl)\b", re.I)


def project_dir(event: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())


def state_dir(project: Path) -> Path:
    return project / ".claude" / "test-lock"


def unlocked_files(project: Path) -> set[str] | None:
    """這一輪解鎖了哪些檔案；None 代表沒有解鎖。紀錄有檢查碼，自己放一個檔案不算解鎖。"""
    try:
        record = shared.load_record(state_dir(project) / "unlocked")
    except shared.BadRecord:
        return None
    return None if record is None else {f.lower() for f in record["files"]}


def test_files(project: Path) -> dict[str, Path]:
    """tests/ 底下有哪些檔案（路徑一律用正斜線），不含跑測試產生的暫存檔。"""
    found = []
    for folder, dirs, files in os.walk(project / "tests"):
        dirs[:] = [d for d in dirs if d not in CACHES]
        found += [Path(folder) / name for name in files if not name.endswith(".pyc")]
    return {path.relative_to(project).as_posix(): path for path in sorted(found)}


def tests_now(project: Path) -> dict[str, str]:
    """每個測試檔的內容。"""
    return {name: path.read_text(encoding="utf-8", errors="replace") for name, path in test_files(project).items()}


def load_baseline(project: Path) -> dict[str, str] | None:
    try:
        return json.loads((state_dir(project) / "baseline.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_baseline(project: Path, files: dict[str, str]) -> None:
    state_dir(project).mkdir(parents=True, exist_ok=True)
    (state_dir(project) / "baseline.json").write_text(json.dumps(files, ensure_ascii=False), encoding="utf-8")


def changed_files(before: dict[str, str], now: dict[str, str]) -> list[str]:
    lines = [f"- 新增了：{p}" for p in sorted(now.keys() - before.keys())]
    lines += [f"- 改了：{p}" for p in sorted(now.keys() & before.keys()) if now[p] != before[p]]
    lines += [f"- 刪掉了：{p}" for p in sorted(before.keys() - now.keys())]
    return lines


# ---- 比對：現在的測試檔，是不是使用者同意過的版本 ----

@dataclass
class Status:
    now: dict[str, str]                      # 每個測試檔現在的指紋
    state: dict
    files: list[str] = field(default_factory=list)       # 沒經過同意就變了的檔案
    problem: str = ""                        # 空的代表沒問題
    notice: str = ""


def state_file(project: Path) -> Path:
    return state_dir(project) / "state.json"


def prints_now(project: Path) -> dict[str, str]:
    found = {}
    for name, path in test_files(project).items():
        try:
            found[name] = fingerprint(path.read_bytes())
        except OSError:
            found[name] = "讀不到"
    return found


def first_state(project: Path, now: dict[str, str], write: bool = True) -> dict:
    """還沒有紀錄：第一次使用就記下現在的樣子；只有舊版測試鎖留下的內容，就從那一份開始比對。"""
    old, texts = load_baseline(project), tests_now(project)
    if old is None:
        old = texts
        if write:
            save_baseline(project, texts)
    current = {name: now[name] if texts.get(name) == text else fingerprint(text.encode("utf-8"))
               for name, text in old.items()}
    return {"current": current, "versions": {name: [version] for name, version in current.items()}}


def accept(state: dict, now: dict[str, str], files: list[str]) -> None:
    """這些檔案現在的內容算同意過。"""
    for name in files:
        seen = state["versions"].setdefault(name, [])
        old = state["current"].pop(name, ABSENT)
        seen += [version for version in dict.fromkeys((old, now.get(name, ABSENT))) if version not in seen]
        if name in now:
            state["current"][name] = now[name]


def review(project: Path, done: str = "", write: bool = True) -> Status:
    """比對現在的內容和同意過的版本。done 是剛做完的動作編號：使用者在視窗同意它改的檔案，算同意過。
    write=False：只看，不改紀錄（給守門員查測試檔有沒有停下來）。"""
    now, steps = prints_now(project), len(head_steps(project))
    try:
        state = shared.load_record(state_file(project)) or {}
    except shared.BadRecord:
        state = {"lost": True}
    loaded = shared.seal(state)
    if state.get("lost"):
        return Status(now, state, sorted(now), "測試鎖的紀錄被改過或壞掉了，所以沒辦法確認 tests/ 底下的"
                                               f" {len(now)} 個檔案是不是你同意過的版本。")
    head = head_of(project)
    if not state:
        state = {**first_state(project, now, write), "head": head, "steps": steps}
    status, before = Status(now, state), dict(state["current"])
    agreed = state.get("waiting", {}).pop(done, []) if done else []
    opened = unlocked_files(project)
    free = (opened or set()) | {name.lower() for name in agreed}
    undoing = state.get("restoring", {}) if opened is not None else {}      # 正在改回來的檔案：這一輪結束時才看結果
    changed = [name for name in differences(before, now) if name not in undoing]
    others = [name for name in changed if name.lower() not in free]
    known = all(now.get(name, ABSENT) in state["versions"].get(name, []) for name in others)
    if others and not (known and head and head != state["head"] and committed(project, others)
                       and moved_by_git(project, others, before, state["steps"])):
        accept(state, now, [name for name in changed if name not in others])
        status.files = others
        old, new = ({name: prints[name] for name in others if name in prints} for prints in (before, now))
        status.problem = "這些測試檔變了，而且沒有經過你同意：\n" + describe(old, new)
    else:
        accept(state, now, changed)
        state.update(head=head, steps=steps, shown="")
        if others:
            if write:
                moved_baseline(project, others)
            listing = short_list([name if name in now else f"{name}（這個分支沒有）" for name in others])
            status.notice = f"ℹ️ 切換或合併了分支，這些測試檔跟著變；都是你同意過的版本，已放行：{listing}。"
    if write and shared.seal(state) != loaded:
        shared.save_record(state_file(project), state)
    return status


def moved_baseline(project: Path, files: list[str]) -> None:
    """切換分支帶來的內容不是這一輪改的，不要算進這一輪的 diff。"""
    texts, now = load_baseline(project) or {}, tests_now(project)
    kept = {name: text for name, text in texts.items() if name not in files}
    save_baseline(project, kept | {name: now[name] for name in files if name in now})


def as_listed(status: Status) -> str:
    """使用者看到的清單：列出哪些檔案，和當時全部測試檔的內容。"""
    return shared.seal({"files": status.files, "now": status.now})


def warn(project: Path, status: Status) -> str:
    """告訴使用者哪裡不對、怎麼辦，並記下使用者看到的是哪一份清單：之後不一樣的話，剛才的同意不算數。"""
    shown = as_listed(status)
    if status.state.get("shown") != shown:
        status.state["shown"] = shown
        shared.save_record(state_file(project), status.state)
    try:
        gates = guard.review(project, write=False)
    except Exception:  # noqa: BLE001 — 看不出守門員有沒有停下來，也要照樣擋下，只是少說一邊
        gates = None
    lost = bool(status.state.get("lost"))
    if gates and gates.problem:
        return status.problem + "\n" + guard.how_both(status.files, bool(gates.state), not lost)
    # 每個檔案都要寫出來：這一行照抄就要有用
    back = f"- 不要這些修改，這一輪開放 AI 改回來 → 照打這一行：\n  {KEYWORD} {' '.join(status.files)}"
    if lost:                                 # 不知道原本是什麼內容，只能請使用者看過再決定
        back = "- 不確定內容對不對 → 請 AI 用 git 比對給你看"
    return (status.problem + "\n怎麼辦（請使用者自己打在訊息最開頭，貼上的不算）：\n" + back + "\n"
            f"- 內容沒問題，記住現在的內容 → 只打這一行，後面不要接別的字：\n  {KEYWORD}\n"
            "- 不知道是誰改的 → 直接問 AI；AI 現在還是可以查看檔案，"
            "上次鎖回時的內容在 .claude/test-lock/baseline.json。")


def agree(project: Path, status: Status) -> str:
    """使用者只打了「#解鎖測試」：最後看到的清單和現在完全一樣，才算同意。回傳給使用者的通知。"""
    if status.state.get("shown") != as_listed(status):
        return UNSEEN + "這次不算同意。"
    if status.state.pop("lost", False):
        status.state.update(current=dict(status.now), versions={n: [v] for n, v in status.now.items()})
    accept(status.state, status.now, status.files)
    status.state.update(head=head_of(project), steps=len(head_steps(project)), shown="")
    shared.save_record(state_file(project), status.state)
    return "✅ 已記住你同意的測試檔內容。這次同意的是：\n" + (status.problem.partition("\n")[2] or "- 目前的全部內容")


def back_up(project: Path, files: dict[str, str]) -> str:
    """還原以前，先把不要的內容原封不動備份一份（已經刪掉的沒有內容）。回傳放在哪裡；沒成功就是空的。"""
    folder = state_dir(project) / f"backup-{datetime.now():%Y%m%d-%H%M%S-%f}"
    try:
        folder.mkdir(parents=True)
        for name in [name for name, version in files.items() if version != ABSENT]:
            content, copy = (project / name).read_bytes(), folder / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(content)
            if copy.read_bytes() != content or fingerprint(content) != files[name]:
                return ""
    except OSError:
        return ""
    return folder.relative_to(project).as_posix()


def undo(project: Path, status: Status, files: list[str]) -> tuple[str, str] | None:
    """使用者要把這些檔案改回來：先備份，再記下不要的是哪個內容，這一輪結束時才看得出有沒有改掉。
    回傳（給使用者的說明, 給 AI 的說明）；備份沒成功是 None，不可以開始還原。"""
    wanted = {name.lower() for name in files}
    bad = {name: status.now.get(name, ABSENT) for name in status.files if name.lower() in wanted}
    if not bad:
        return "", ""
    folder = back_up(project, bad)
    if not folder:
        return None
    status.state["restoring"] = bad
    shared.save_record(state_file(project), status.state)
    saved = {name: fingerprint(text.encode("utf-8")) for name, text in (load_baseline(project) or {}).items()}
    lost = [name for name in bad if saved.get(name, ABSENT) != status.state["current"].get(name, ABSENT)]
    known = [name for name in bad if name not in lost]
    note = f"📦 還原以前，已經把現在的內容備份在 {folder}/（已經刪掉的檔案沒有內容可以備份）。"
    context = (f"使用者不要這些檔案現在的內容（已備份在 {folder}/）。"
               "規格或關卡也要改回來的話，先改規格和關卡，再改測試檔。")
    if known:
        context += ("\n請改回原本的內容（在 .claude/test-lock/baseline.json；那裡沒有的檔案就刪掉）："
                    + "、".join(known))
    if lost:
        note += "\n⚠️ 測試鎖沒有存到你同意的那一版，AI 會先問你，不會直接改或刪：" + "、".join(lost)
        context += ("\n測試鎖沒有存到使用者同意的那一版：" + "、".join(lost) + "。不要改、也不要刪，"
                    "先用白話告訴使用者，問要怎麼處理；使用者已經說清楚要改成什麼內容，才照著改。")
    return note, context


def undone(project: Path, status: Status) -> tuple[list[str], str]:
    """要改回來的檔案，這一輪結束時怎麼樣了：回傳（不要的內容還在的檔案, 給使用者的說明）。"""
    left, same, other = [], [], []
    for name, unwanted in status.state.pop("restoring", {}).items():
        version = status.now.get(name, ABSENT)
        agreed = status.state["current"].get(name, ABSENT)
        (same if version == agreed else left if version == unwanted else other).append(name)
    if not (left or same or other):
        return [], ""
    accept(status.state, status.now, other)
    shared.save_record(state_file(project), status.state)
    lines = [f"- {what}：{name}" for what, names in (
        ("⚠️ 還沒還原，你不要的內容還在，繼續停著", left), ("✅ 已改回原本的內容", same),
        ("⚠️ 沒有改回原本，AI 改成了別的內容（算你同意，請看一下）", other)) for name in names]
    return left, "\n你要還原的檔案：\n" + "\n".join(lines)


def forget_waiting(project: Path, status: Status) -> None:
    """視窗的同意、要還原哪些檔案，都只算這一輪。"""
    if status.state.get("waiting") or status.state.get("restoring"):
        status.state.update(waiting={}, restoring={})
        shared.save_record(state_file(project), status.state)


# ---- 事前 ----

def touched(event: dict, project: Path) -> tuple[int, list[str]]:
    """這個動作會不會改到 tests/（放行、問人、擋下），和可能改到的檔案。看不出是哪一個時是空的清單。"""
    tool, data = event.get("tool_name", ""), event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or project)
    scope = shared.tests_scope(project)
    if tool in shared.EDIT_TOOLS:
        path = data.get("file_path") or data.get("notebook_path") or ""
        rel = shared.relative(shared.to_path(path, cwd).resolve(), project.resolve()) if path else None
        return (shared.BLOCK, [rel]) if rel is not None and scope.looks(rel) else (shared.OK, [])
    shell = shared.shell_of(tool)
    if shell is None:
        return shared.OK, []
    level = shared.judge_text(data.get("command", ""), shell, Path(data.get("cwd") or cwd), scope)
    return level, list(dict.fromkeys(scope.hits)) + [HIDDEN] * scope.unsure


def before_tool(event: dict, project: Path) -> dict | None:
    status, shell = review(project), shared.shell_of(event.get("tool_name", ""))
    if status.problem and not (shell and shared.only_looks(event["tool_input"].get("command", ""), shell)):
        return shared.pre("deny", "修改先停下來。" + warn(project, status))
    result, promise = judge(event, project)
    if promise and event.get("permission_mode") not in ("bypassPermissions", "dontAsk"):     # 這兩種模式不會跳視窗
        status.state["waiting"] = {**status.state.get("waiting", {}), str(event.get("tool_use_id") or ""): promise}
        shared.save_record(state_file(project), status.state)
    return {**(result or {}), "systemMessage": status.notice} if status.notice else result


def judge(event: dict, project: Path) -> tuple[dict | None, list[str]]:
    """只看動作本身：回傳（要怎麼回答, 使用者在視窗同意以後，哪些檔案算同意過）。"""
    level, files = touched(event, project)
    if level < shared.ASK:
        return None, []
    allowed = unlocked_files(project)
    promise = [f for f in files if f != HIDDEN] if allowed is not None else []       # 沒解鎖時不算：視窗只說「可能」
    names = "、".join(files[:10]) or "看不出是哪一個檔案"
    data, shell = event["tool_input"], shared.shell_of(event["tool_name"])
    folder = Path(data.get("cwd") or event.get("cwd") or project)
    if level == shared.ASK:                  # 解鎖時也一樣問：看不出會改哪些檔案，就不能算在解鎖的範圍裡
        gates = "，也可能改到規格或關卡" * bool(MENTION.search(shared.norm(data["command"])))
        why = [f"可能會改到測試{few(files)}{gates}"]
        return shared.pre("ask", explain_command(data["command"], shell or "", folder, project, set(), why)), promise
    if allowed is None:
        return shared.pre("deny", f"這個動作會改到 tests/（{names}）。tests/ 已經鎖住。"
                                  f"要改的話，請使用者在訊息開頭打「{KEYWORD} 檔名」解鎖這一輪。"), []
    if files and {f.lower() for f in files} <= allowed:
        return None, []
    locked = few([f for f in files if f.lower() not in allowed]).strip() or "有些檔案"
    why = [f"{locked} 不在你解鎖的清單裡" if allowed else "你解鎖時沒有寫檔名，每個檔案都要問"]
    if shell:
        return shared.pre("ask", explain_command(data["command"], shell, folder, project, set(), why)), promise
    verb = "寫入" if "content" in data else "修改"
    return shared.pre("ask", f"🔴{verb}{few(files)}（專案的測試）" + because(why)), promise


def few(files: list[str]) -> str:
    """只寫第一個檔名，其他寫「等 N 個」；還有看不出來的就寫「等檔案」。"""
    known = [f for f in files if f != HIDDEN]
    if not known:
        return ""
    more = " 等檔案" if HIDDEN in files else f" 等 {len(known)} 個" if len(known) > 1 else ""
    return f" {base_name(known[0])}{more}"


# ---- 動作做完或失敗 ----

def after_tool(event: dict, project: Path) -> dict | None:
    status = review(project, str(event.get("tool_use_id") or ""))
    if status.problem:
        text = warn(project, status)
        return shared.tell(event["hook_event_name"], "⛔ 測試鎖：後面的修改先停下來。" + text,
                           text + "\n請停下來，用白話告訴使用者改了什麼、為什麼，等使用者回覆。不要想辦法繞過。")
    return {"systemMessage": status.notice} if status.notice else None


# ---- 使用者送出訊息 ----

def named_files(text: str, project: Path) -> list[str]:
    """使用者緊接在關鍵字後面寫出的測試檔：tests/ 開頭的路徑，或只寫檔名。資料夾不算，要寫出檔案。
    碰到第一個不是檔名的字就停：後面的句子可能是「不要動 tests/b.py」。"""
    known, found = tests_now(project), []
    words = [m for m in re.finditer(r"[^\s,，、。；;：「」『』()（）`'\"]+", text)]
    for found_word in words:
        word = found_word.group().replace("\\", "/").removeprefix("./")
        if word in ("和", "與", "及", "跟"):
            continue
        if not re.search(r"\.[A-Za-z0-9]+$", word) or ".." in word:
            if re.match(r"(不要|別|不可以?|不能)(動|改|碰)\s*($|[，。,.、；;!！])", text[found_word.start():]):
                return []                    # 「tests/b.py 不要動」：看不出要開放哪些，每個檔案都問
            break
        if word.startswith("tests/"):
            found.append(word)
        elif "/" not in word:
            found += [k for k in known if k.rsplit("/", 1)[-1] == word]
    return list(dict.fromkeys(found))


GAPS, QUOTES = " \t\r\n,，、。；;", "「」『』()（）`'\""
DONT = re.compile(r"(不要|別|不可以?|不能)(動|改|碰)\s*($|[，。,.、；;!！])")
NEW_TEST = re.compile(r"tests/[^\s,，、。；;「」『』()（）`'\"]+\.[A-Za-z0-9]+(?=$|[\s,，、。；;「」『』()（）`'\"])")


def names_to_undo(text: str, project: Path, stopped: list[str]) -> tuple[list[str], str]:
    """已經停下來時，關鍵字後面寫的檔名：回傳（檔名, 從哪裡開始看不懂）。
    先和停下來的檔案、現有的測試檔一個字一個字比對，所以檔名有空白、括號、沒有副檔名、已經刪掉都認得。"""
    text, found, meant = text.replace("\\", "/"), [], {}
    for path in dict.fromkeys([*stopped, *test_files(project)]):
        for typed in (path, path.rsplit("/", 1)[-1]):        # 完整的路徑，或只寫檔名
            meant.setdefault(typed, []).append(path)
    longest = sorted(meant, key=len, reverse=True)
    while text := text.lstrip(GAPS):
        word = ""
        for start in (text, text.lstrip(QUOTES).removeprefix("./")):         # 先照原樣看：檔名自己可能就是引號開頭
            new = NEW_TEST.match(start)
            word = next((name for name in longest if begins(start, name)), new[0] if new and ".." not in new[0] else "")
            if word:
                break
        if word:
            found += meant.get(word, [word])
            text = start[len(word):].lstrip(QUOTES)
        elif re.match(r"[和與及跟]\s", text):
            text = text[1:]
        else:                                # 「tests/b.py 不要動」：看不出要改回哪些，一個都不開放
            return [] if DONT.match(text) else list(dict.fromkeys(found)), text
    return list(dict.fromkeys(found)), ""


def begins(text: str, name: str) -> bool:
    return text.startswith(name) and (text[len(name):][:1] or " ") in GAPS + QUOTES


def risky_rules(project: Path) -> list[str]:
    try:
        settings = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    allow = (settings.get("permissions") or {}).get("allow") or []
    return [r for r in allow if isinstance(r, str) and re.match(r"(Bash|PowerShell)\(", r) and SCRIPT.search(r)]


def unlock_stopped(prompt: str, project: Path, status: Status) -> tuple[list[str] | None, str, str]:
    """已經停下來時打了「#解鎖測試」：只有單獨打、或和 #同意關卡 連著打才算同意；寫出檔名是要還原。
    回傳（解鎖哪些檔案，None 代表不解鎖, 給使用者的通知, 給 AI 的說明）。"""
    found, rest = shared.keywords(prompt)
    files, unread = names_to_undo(rest, project, status.files)
    unread = unread.split("\n", 1)[0][:40]
    if not files and not unread:
        extra = shared.RESTORE if shared.RESTORE in found else ""
        if not extra and not shared.PASTED.search(prompt):
            note = agree(project, status)
            return ([] if note.startswith("✅") else None), note, ""
        what = f"還有「{extra}」" if extra else "還有貼上的內容"
    else:
        what = f"的「{unread}」看不懂，不是測試檔的檔名"
    late = [k for k in (shared.AGREE, shared.RESTORE) if k in rest]
    order = (f"\n「{late[0]}」沒有算進去：請放在最前面，例如「{late[0]} {KEYWORD} 檔名」。" if late and unread else "")
    if status.state.get("lost"):
        return None, "⚠️ 這次不算同意，也沒有解鎖：測試鎖的紀錄壞了，不知道原本的內容，沒辦法只還原檔案。" + order, ""
    if not files:
        return None, f"⚠️ 這次不算同意，也沒有解鎖：關鍵字後面{what}。請照下面教的那一行打。" + order, ""
    if status.state.get("shown") != as_listed(status):       # 可能是使用者自己改的，不可以叫 AI 改回去
        return None, UNSEEN + "這次沒有解鎖。", ""
    told = undo(project, status, files)
    if told is None:
        return None, "⚠️ 備份沒有成功（檔案可能正被別的程式使用），所以沒有解鎖、也沒開始還原。請再打一次。", ""
    unknown = f"⚠️ 後面{what}，所以沒有算進去。{order}\n" if unread else ""
    return files, unknown + told[0], told[1]


def on_prompt(event: dict, project: Path) -> dict | None:
    notes, context = [], []
    status = review(project)
    notice = status.notice
    if (state_dir(project) / "unlocked").exists():          # 上一輪沒有正常結束（例如被中斷）：先鎖回
        notes.append(relock(project, status, "上一輪結束時沒有鎖回，這一則訊息開始時補鎖"))
        status = review(project)
    forget_waiting(project, status)
    found, rest = shared.keywords(event.get("prompt") or "")
    files = named_files(rest, project) if KEYWORD in found else None
    if status.problem and KEYWORD in found:
        files, note, advice = unlock_stopped(event["prompt"], project, status)
        notes += [note] if note else []
        context += [advice] if advice else []
    if files is not None:
        shared.save_record(state_dir(project) / "unlocked", {"files": files, "at": datetime.now().isoformat()})
        listing = "、".join(files) if files else "沒有寫檔名，所以每個測試檔要改之前都會問你"
        notes.append(f"🔓 已解鎖 tests/，只限這一輪：{listing}。其他測試檔要改之前會問你。"
                     "這一輪結束會自動鎖回，並存下這一輪改了什麼。")
        context.append(f"使用者已用 {KEYWORD} 解鎖，只限這一輪、只限這些檔案：{listing}。修改測試前仍要說明理由。")
    rules = risky_rules(project)
    if rules:
        listing = "\n".join(f"- {r}" for r in rules)
        notes.append("⚠️ 個人設定（.claude/settings.local.json）裡有「一律允許」執行腳本的規則：\n" + listing +
                     "\n腳本的內容可以隨時被改掉，執行時不會再問你。建議把這幾條規則刪掉。")
        context.append("個人設定裡有「一律允許」執行腳本的規則，不可以拿來做需要使用者確認的事：\n" + listing)
    status = review(project)                 # 解鎖或同意以後再看一次
    if status.problem:
        notes.append("⛔ 測試鎖：" + warn(project, status))
        context.append("測試檔有沒經過使用者同意的內容，修改會被擋住，不要繞過。\n" + notes[-1])
    elif notice:
        notes.append(notice)
    return shared.tell("UserPromptSubmit", "\n\n".join(notes), "\n".join(context)) if notes else None


# ---- 這一輪結束 ----

def relock(project: Path, status: Status, note: str = "") -> str:
    """鎖回，存下這一輪改了什麼。沒經過同意的修改、還沒還原的檔案不記，繼續停著。"""
    before, now = load_baseline(project) or {}, tests_now(project)
    left, result = undone(project, status)
    stays = [*status.files, *left]
    now = {name: text for name, text in now.items() if name not in stays}
    now |= {name: before[name] for name in stays if name in before}
    lines = changed_files(before, now)
    diff = []
    for name in sorted(before.keys() | now.keys()):
        diff += difflib.unified_diff(before.get(name, "").splitlines(keepends=True),
                                     now.get(name, "").splitlines(keepends=True), f"a/{name}", f"b/{name}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    saved = state_dir(project) / f"unlock-{stamp}.diff"
    saved.write_text("".join(diff), encoding="utf-8")
    save_baseline(project, now)
    (state_dir(project) / "unlocked").unlink()
    summary = ("這一輪改了：\n" + "\n".join(lines)) if lines else "這一輪沒有改 tests/。"
    summary = summary + result if lines or not result else result.strip()
    return f"🔒 已自動鎖回 tests/。{note}\n{summary}\n改了什麼存在 {saved.relative_to(project).as_posix()}"


def on_stop(project: Path) -> dict | None:
    status, notes = review(project), []
    notice = status.notice
    if (state_dir(project) / "unlocked").exists():
        notes.append(relock(project, status))
        status = review(project)             # 還沒還原的檔案，鎖回以後就會繼續停著
    forget_waiting(project, status)
    if status.problem:                       # 沒處理之前，每一輪結束都會再提醒
        notes.append("⛔ 測試鎖：" + warn(project, status))
    elif notice:
        notes.append(notice)
    return {"systemMessage": "\n\n".join(notes)} if notes else None


def main() -> None:
    event: dict = {}
    result = None
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        project = project_dir(event)
        name = event.get("hook_event_name")
        if name == "PreToolUse":
            result = before_tool(event, project)
        elif name in ("PostToolUse", "PostToolUseFailure"):
            result = after_tool(event, project)
        elif name == "UserPromptSubmit":
            result = on_prompt(event, project)
        elif name == "Stop":
            result = on_stop(project)
    except Exception as error:  # noqa: BLE001 — 測試鎖出任何錯，都不可以默默放行
        message = f"測試鎖看不懂這個動作（{type(error).__name__}），為了安全先擋下來。"
        if event.get("hook_event_name") == "PreToolUse" or not event:
            result = shared.pre("deny", message)
        else:
            result = {"systemMessage": "⚠️ " + message + "這一輪沒辦法確認 tests/ 有沒有被改。"}
    if result:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
