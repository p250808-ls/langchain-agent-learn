"""測試鎖：tests/ 平常鎖住，使用者自己在訊息開頭打「#解鎖測試」才解鎖一輪。

解鎖時在後面寫出檔名（例如「#解鎖測試 tests/test_a.py」），只有這些檔案可以直接改，其他檔案每次都要問人；
沒寫檔名，就每個檔案都要問人。

Claude Code 在三個時間點呼叫這個檔案（事件從標準輸入送進來）：
  PreToolUse        AI 要改檔案、執行指令之前：沒解鎖就擋下改 tests/ 的動作；看不出會不會改到的指令，一律問人
  UserPromptSubmit  使用者送出訊息時：開頭是「#解鎖測試」就解鎖這一輪；另外檢查「一律允許」執行腳本的規則
  Stop              這一輪結束時：比對 tests/。有解鎖就鎖回、存下 diff；沒解鎖卻被改了就提醒

指令會不會改到 tests/，和守門員用同一套判斷（shared.py）。
事前的檢查只看得到指令文字（路徑藏在腳本裡就看不到），所以每一輪結束都要比對 tests/ 的內容。
紀錄放在 .claude/test-lock/（不提交；守門員不讓 AI 改這個資料夾）。
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import shared
from guard import MENTION, base_name, because, explain_command

KEYWORD = shared.UNLOCK_TESTS
HIDDEN = "還有看不出是哪一個的檔案"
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


def tests_now(project: Path) -> dict[str, str]:
    """tests/ 底下每個檔案的內容（路徑一律用正斜線）。"""
    found = {}
    tests = project / "tests"
    if tests.is_dir():
        for path in sorted(tests.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                found[path.relative_to(project).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
    return found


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


def answer(level: str, reason: str) -> None:
    print(json.dumps(shared.pre(level, reason)))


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


def before_tool(event: dict, project: Path) -> None:
    level, files = touched(event, project)
    if level < shared.ASK:
        return
    allowed = unlocked_files(project)
    names = "、".join(files[:10]) or "看不出是哪一個檔案"
    data, shell = event["tool_input"], shared.shell_of(event["tool_name"])
    folder = Path(data.get("cwd") or event.get("cwd") or project)
    if level == shared.ASK:                  # 解鎖時也一樣問：看不出會改哪些檔案，就不能算在解鎖的範圍裡
        gates = "，也可能改到規格或關卡" * bool(MENTION.search(shared.norm(data["command"])))
        why = [f"可能會改到測試{few(files)}{gates}"]
        answer("ask", explain_command(data["command"], shell or "", folder, project, set(), why)[0])
    elif allowed is None:
        answer("deny", f"這個動作會改到 tests/（{names}）。tests/ 已經鎖住。"
                       f"要改的話，請使用者在訊息開頭打「{KEYWORD} 檔名」解鎖這一輪。")
    elif not files or not {f.lower() for f in files} <= allowed:
        locked = few([f for f in files if f.lower() not in allowed]).strip() or "有些檔案"
        why = [f"{locked} 不在你解鎖的清單裡" if allowed else "你解鎖時沒有寫檔名，每個檔案都要問"]
        if shell:
            answer("ask", explain_command(data["command"], shell, folder, project, set(), why)[0])
        else:
            verb = "寫入" if "content" in data else "修改"
            answer("ask", f"🔴{verb}{few(files)}（專案的測試）" + because(why))


def few(files: list[str]) -> str:
    """只寫第一個檔名，其他寫「等 N 個」；還有看不出來的就寫「等檔案」。"""
    known = [f for f in files if f != HIDDEN]
    if not known:
        return ""
    more = " 等檔案" if HIDDEN in files else f" 等 {len(known)} 個" if len(known) > 1 else ""
    return f" {base_name(known[0])}{more}"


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


def on_prompt(event: dict, project: Path) -> None:
    notes, context = [], []
    if (state_dir(project) / "unlocked").exists():          # 上一輪沒有正常結束（例如被中斷）：先鎖回
        notes.append(relock(project, "上一輪結束時沒有鎖回，這一則訊息開始時補鎖"))
    found, rest = shared.keywords(event.get("prompt") or "")
    if KEYWORD in found:
        files = named_files(rest, project)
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
    if notes:
        print(json.dumps(shared.tell("UserPromptSubmit", "\n\n".join(notes), "\n".join(context))))


# ---- 這一輪結束 ----

def relock(project: Path, note: str = "") -> str:
    before, now = load_baseline(project) or {}, tests_now(project)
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


def on_stop(project: Path) -> None:
    if (state_dir(project) / "unlocked").exists():
        print(json.dumps({"systemMessage": relock(project)}))
        return
    before, now = load_baseline(project), tests_now(project)
    if before is None:                       # 第一次執行：記下 tests/ 目前的樣子
        save_baseline(project, now)
        return
    lines = changed_files(before, now)
    if lines:                                # 不更新紀錄：沒處理之前，每一輪結束都會再提醒
        print(json.dumps({"systemMessage": "⚠️ tests/ 沒有解鎖就被改了：\n" + "\n".join(lines) +
                          "\n請 AI 說明是怎麼改的，或請它還原。是你同意的修改，就在下一則訊息開頭打「"
                          + KEYWORD + "」，那一輪結束時會一併記下。"}))


def main() -> None:
    event: dict = {}
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        project = project_dir(event)
        name = event.get("hook_event_name")
        if name == "PreToolUse":
            before_tool(event, project)
        elif name == "UserPromptSubmit":
            on_prompt(event, project)
        elif name == "Stop":
            on_stop(project)
    except Exception as error:  # noqa: BLE001 — 測試鎖出任何錯，都不可以默默放行
        message = f"測試鎖看不懂這個動作（{type(error).__name__}），為了安全先擋下來。"
        if event.get("hook_event_name") == "PreToolUse" or not event:
            answer("deny", message)
        else:
            print(json.dumps({"systemMessage": "⚠️ " + message + "這一輪沒辦法確認 tests/ 有沒有被改。"}))


if __name__ == "__main__":
    main()
