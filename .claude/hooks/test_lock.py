"""測試鎖：tests/ 平常鎖住，使用者自己在訊息開頭打「#解鎖測試」才解鎖一輪。

Claude Code 在三個時間點呼叫這個檔案（事件從標準輸入送進來）：
  PreToolUse        AI 要改檔案、執行指令之前：沒解鎖就擋下改 tests/ 的動作
  UserPromptSubmit  使用者送出訊息時：開頭是「#解鎖測試」就解鎖這一輪；另外檢查「一律允許」執行腳本的規則
  Stop              這一輪結束時：比對 tests/。有解鎖就鎖回、存下 diff；沒解鎖卻被改了就提醒

事前的檢查只看得到指令文字（路徑藏在腳本裡就看不到），所以每一輪結束都要比對 tests/ 的內容。
紀錄放在 .claude/test-lock/（不提交；AI 要改 .claude/ 時守門員會先問人）。
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

KEYWORD = "#解鎖測試"
# 貼上的內容不算使用者自己打的字
PASTED = re.compile(r"<pasted_content\b[^>]*>.*?(</pasted_content\b[^>]*>|\Z)", re.S)
# 指令裡提到 tests 資料夾（tests/x、tests\x，或單獨的 tests）
MENTION = re.compile(r"(^|[^\w.-])tests([/\\]|\s|$|[\"'])")
WRITE_OP = re.compile(
    r"(\bsed\s+(-\w+\s+)*-\w*i|\bperl\s+-\w*i|\btee\b|\brm\b|\brmdir\b|\bmv\b|\bcp\b|\binstall\b|\btruncate\b"
    r"|\btouch\b|\bdd\b|\battrib\b|\bchmod\b|\bchown\b|\bicacls\b|\bln\b|\bunlink\b"
    r"|\bgit\s+(checkout|restore|rm|mv|apply|stash|reset)\b"
    r"|set-content|add-content|out-file|remove-item|move-item|copy-item|new-item|rename-item|clear-content"
    r"|\bdel\b|\berase\b|\bren\b|\bxcopy\b|\brobocopy\b"
    r"|write_text|write_bytes|\bopen\([^)]*['\"][wax+]|shutil\.|os\.(remove|unlink|rename|replace)"
    r"|\.unlink\(|\.rename\(|\.replace\()",
    re.I,
)
REDIRECT = re.compile(r"(?<![0-9&<])>>?\s*(?!&)[\"']?([^\s\"'&|;]+)")
# 「一律允許」的規則裡執行的是一個腳本檔：腳本內容可以隨時被改掉，執行時卻不會再問人
SCRIPT = re.compile(r"\.(py|js|mjs|cjs|ts|sh|bash|ps1|bat|cmd|rb|pl)\b", re.I)
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def project_dir(event: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())


def state_dir(project: Path) -> Path:
    return project / ".claude" / "test-lock"


def is_unlocked(project: Path) -> bool:
    return (state_dir(project) / "unlocked").exists()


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


def deny(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))


def inside_tests(path: str, cwd: Path, project: Path) -> bool:
    target = Path(path)
    if not target.is_absolute():
        target = cwd / target
    tests = (project / "tests").resolve()
    target = target.resolve()
    return target == tests or tests in target.parents


# ---- 事前 ----

def before_tool(event: dict, project: Path) -> None:
    if is_unlocked(project):
        return
    tool, data = event.get("tool_name", ""), event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or project)
    how = f"tests/ 已經鎖住。要改的話，請使用者在訊息開頭打「{KEYWORD}」解鎖這一輪。"
    if tool in EDIT_TOOLS:
        path = data.get("file_path") or data.get("notebook_path") or ""
        if path and inside_tests(path, cwd, project):
            deny(f"不可以修改 {path}：{how}")
        return
    if tool not in ("Bash", "PowerShell"):
        return
    cmd = data.get("command", "")
    targets = [t for t in REDIRECT.findall(cmd) if MENTION.search(" " + t) or inside_tests(t, cwd, project)]
    if targets or (MENTION.search(cmd) and WRITE_OP.search(cmd)):
        deny(f"指令會改到 tests/：{cmd[:200]}\n{how}")


# ---- 使用者送出訊息 ----

def risky_rules(project: Path) -> list[str]:
    try:
        settings = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    allow = (settings.get("permissions") or {}).get("allow") or []
    return [r for r in allow if isinstance(r, str) and re.match(r"(Bash|PowerShell)\(", r) and SCRIPT.search(r)]


def on_prompt(event: dict, project: Path) -> None:
    notes, context = [], []
    if is_unlocked(project):                 # 上一輪沒有正常結束（例如被中斷）：先鎖回
        notes.append(relock(project, "上一輪結束時沒有鎖回，這一則訊息開始時補鎖"))
    typed = PASTED.sub("", event.get("prompt") or "").lstrip()
    if typed.startswith(KEYWORD):
        state_dir(project).mkdir(parents=True, exist_ok=True)
        (state_dir(project) / "unlocked").write_text(datetime.now().isoformat(), encoding="utf-8")
        notes.append("🔓 已解鎖 tests/，只限這一輪；這一輪結束會自動鎖回，並存下這一輪改了什麼。")
        context.append(f"使用者已用 {KEYWORD} 解鎖 tests/，只限這一輪。修改測試前仍要說明理由。")
    rules = risky_rules(project)
    if rules:
        listing = "\n".join(f"- {r}" for r in rules)
        notes.append("⚠️ 個人設定（.claude/settings.local.json）裡有「一律允許」執行腳本的規則：\n" + listing +
                     "\n腳本的內容可以隨時被改掉，執行時不會再問你。建議把這幾條規則刪掉。")
        context.append("個人設定裡有「一律允許」執行腳本的規則，不可以拿來做需要使用者確認的事：\n" + listing)
    if notes:
        print(json.dumps({"systemMessage": "\n\n".join(notes),
                          "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": "\n".join(context)}}))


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
    if is_unlocked(project):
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
            deny(message)
        else:
            print(json.dumps({"systemMessage": "⚠️ " + message + "這一輪沒辦法確認 tests/ 有沒有被改。"}))


if __name__ == "__main__":
    main()
