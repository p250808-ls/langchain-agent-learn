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
算同意的只有：這一輪解鎖時寫出的檔案、解鎖那一輪在視窗同意的檔案、看過清單以後打的「#解鎖測試」（後面不寫檔名）。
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


def first_state(project: Path, now: dict[str, str]) -> dict:
    """還沒有紀錄：第一次使用就記下現在的樣子；只有舊版測試鎖留下的內容，就從那一份開始比對。"""
    old, texts = load_baseline(project), tests_now(project)
    if old is None:
        save_baseline(project, texts)
        old = texts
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


def review(project: Path, done: str = "") -> Status:
    """比對現在的內容和同意過的版本。done 是剛做完的動作編號：使用者在視窗同意它改的檔案，算同意過。"""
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
        state = {**first_state(project, now), "head": head, "steps": steps}
    status, before = Status(now, state), dict(state["current"])
    agreed = state.get("waiting", {}).pop(done, []) if done else []
    free = (unlocked_files(project) or set()) | {name.lower() for name in agreed}
    changed = differences(before, now)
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
            moved_baseline(project, others)
            listing = short_list([name if name in now else f"{name}（這個分支沒有）" for name in others])
            status.notice = f"ℹ️ 切換或合併了分支，這些測試檔跟著變；都是你同意過的版本，已放行：{listing}。"
    if shared.seal(state) != loaded:
        shared.save_record(state_file(project), state)
    return status


def moved_baseline(project: Path, files: list[str]) -> None:
    """切換分支帶來的內容不是這一輪改的，不要算進這一輪的 diff。"""
    texts, now = load_baseline(project) or {}, tests_now(project)
    kept = {name: text for name, text in texts.items() if name not in files}
    save_baseline(project, kept | {name: now[name] for name in files if name in now})


def warn(project: Path, status: Status) -> str:
    """告訴使用者哪裡不對、怎麼辦，並記下「使用者看到的是哪一個版本」：之後又被改掉的話，剛才的同意不算數。"""
    shown = shared.seal(status.now)
    if status.state.get("shown") != shown:
        status.state["shown"] = shown
        shared.save_record(state_file(project), status.state)
    back = f"- 不要這些修改 → {KEYWORD} {' '.join(status.files[:10])}（這一輪開放 AI 把它改回來）"
    if len(status.files) > 10:
        back = f"- 不要這些修改 → {KEYWORD} 檔名（把要改回來的檔案都寫出來，這一輪開放 AI 改）"
    if status.state.get("lost"):             # 不知道原本是什麼內容，只能請使用者看過再決定
        back = "- 不確定內容對不對 → 請 AI 用 git 比對給你看"
    return (status.problem + "\n怎麼辦（請使用者自己打在訊息最開頭，貼上的不算）：\n" + back + "\n"
            f"- 內容沒問題 → {KEYWORD}（後面不要寫檔名），會記住現在的內容\n"
            "- 不知道是誰改的 → 直接問 AI；AI 現在還是可以查看檔案，"
            "上次鎖回時的內容在 .claude/test-lock/baseline.json。")


def agree(project: Path, status: Status) -> str:
    """使用者打了「#解鎖測試」、沒有寫檔名：看過的就是現在這些內容，才算同意。回傳給使用者的通知。"""
    shown = status.state.get("shown")
    if shown != shared.seal(status.now):
        return ("⚠️ 你看到清單以後，測試檔又被改了，所以剛才的同意先不算數。" if shown else
                "⚠️ 下面的修改你還沒看過，所以這次解鎖不算同意這些修改。")
    if status.state.pop("lost", False):
        status.state.update(current=dict(status.now), versions={n: [v] for n, v in status.now.items()})
    accept(status.state, status.now, status.files)
    status.state.update(head=head_of(project), steps=len(head_steps(project)), shown="")
    shared.save_record(state_file(project), status.state)
    return "✅ 已記住你同意的測試檔內容。這次同意的是：\n" + (status.problem.partition("\n")[2] or "- 目前的全部內容")


def forget_waiting(project: Path, status: Status) -> None:
    """視窗的同意只算這一輪。"""
    if status.state.get("waiting"):
        status.state["waiting"] = {}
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


def risky_rules(project: Path) -> list[str]:
    try:
        settings = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    allow = (settings.get("permissions") or {}).get("allow") or []
    return [r for r in allow if isinstance(r, str) and re.match(r"(Bash|PowerShell)\(", r) and SCRIPT.search(r)]


def on_prompt(event: dict, project: Path) -> dict | None:
    notes, context = [], []
    status = review(project)
    if (state_dir(project) / "unlocked").exists():          # 上一輪沒有正常結束（例如被中斷）：先鎖回
        notes.append(relock(project, status, "上一輪結束時沒有鎖回，這一則訊息開始時補鎖"))
    forget_waiting(project, status)
    found, rest = shared.keywords(event.get("prompt") or "")
    if KEYWORD in found:
        files = named_files(rest, project)
        if status.problem and not files:
            notes.append(agree(project, status))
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
    notice, status = status.notice, review(project)          # 解鎖或同意以後再看一次
    if status.problem:
        notes.append("⛔ 測試鎖：" + warn(project, status))
        context.append("測試檔有沒經過使用者同意的內容，修改會被擋住，不要繞過。\n" + notes[-1])
    elif notice:
        notes.append(notice)
    return shared.tell("UserPromptSubmit", "\n\n".join(notes), "\n".join(context)) if notes else None


# ---- 這一輪結束 ----

def relock(project: Path, status: Status, note: str = "") -> str:
    """鎖回，存下這一輪改了什麼。沒經過同意的修改（status.files）不記，繼續停著。"""
    before, now = load_baseline(project) or {}, tests_now(project)
    now = {name: text for name, text in now.items() if name not in status.files}
    now |= {name: before[name] for name in status.files if name in before}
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
    return f"🔒 已自動鎖回 tests/。{note}\n{summary}\n改了什麼存在 {saved.relative_to(project).as_posix()}"


def on_stop(project: Path) -> dict | None:
    status, notes = review(project), []
    if (state_dir(project) / "unlocked").exists():
        notes.append(relock(project, status))
    forget_waiting(project, status)
    if status.problem:                       # 沒處理之前，每一輪結束都會再提醒
        notes.append("⛔ 測試鎖：" + warn(project, status))
    elif status.notice:
        notes.append(status.notice)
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
