"""守門員（guard.py）和測試鎖（test_lock.py）共用的部分：看懂指令會改到哪些檔案、讀寫有檢查碼的紀錄、
認出使用者自己打的關鍵字。

看指令的原則：先看每一段是不是「確定只看不改」；會改檔案的，再看改到的檔案要不要保護。
指令寫法太多，一定有看不出來的（路徑藏在另一支程式裡），那種靠守門員比對檔案內容來擋。
"""
import fnmatch
import glob
import hashlib
import json
import os
import re
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# ---- 只看不改的指令 ----
LOOK = {
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ls", "wc", "diff", "cmp", "stat", "file",
    "echo", "printf", "pwd", "which", "true", "false", "test", "[", "[[", "uniq", "cut", "tr", "jq", "nl", "md5sum",
    "sha1sum", "sha256sum", "realpath", "basename", "dirname", "tree", "cd", "pushd", "popd", "read", "sleep", "date",
    "export", "unset", "set", "seq", "comm", "paste", "column", "rev", "tac", "exit", "wait", "cygpath", "uname",
    "whoami", "hostname", "xxd", "od", "type", "dir", ":", "for", "select", "break", "continue", "return", "shift",
    # PowerShell
    "get-content", "gc", "select-string", "sls", "get-childitem", "gci", "test-path", "get-item", "gi",
    "get-itemproperty", "get-filehash", "select-object", "sort-object", "measure-object", "group-object",
    "where-object", "where", "?", "foreach-object", "foreach", "%", "format-table", "ft", "format-list", "fl",
    "write-output", "write-host", "convertfrom-json", "convertto-json", "convertfrom-csv", "compare-object",
    "resolve-path", "split-path", "join-path", "get-location", "set-location", "sl", "out-string", "out-null",
    "out-host", "get-date", "get-command", "get-process", "start-sleep",
}
# 迴圈、條件的骨架字：本身不會改檔案，要看後面實際執行的指令
SHELL_WORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time", "command", "nohup", "sudo",
               "env", "exec", "builtin"}
SHELL_ENDS = {"done", "fi", "esac", "}"}
# 一定會改檔案的指令
WRITERS = {
    "rm", "rmdir", "tee", "truncate", "touch", "dd", "chmod", "chown", "icacls", "attrib", "unlink", "del", "erase",
    "ren", "shred", "patch", "sponge", "ed", "rd",
    "set-content", "sc", "add-content", "ac", "out-file", "remove-item", "ri", "new-item", "ni", "rename-item", "rni",
    "clear-content", "clc", "set-itemproperty", "sp", "tee-object",
}
COPIERS = {"cp", "mv", "install", "ln", "rsync", "scp", "xcopy", "robocopy", "copy", "move", "copy-item", "cpi",
           "move-item", "mi"}
MOVERS = {"mv", "move", "move-item", "mi"}
SHELLS = {"bash", "sh", "zsh", "dash", "pwsh", "powershell", "cmd"}
INTERPRETER = re.compile(r"^(python[\d.]*|py|node|deno|bun|perl|ruby)$")
CODE_OPTIONS = {"-c", "-e", "--eval", "-p", "--print", "-E"}
# 檢查工具：只讀專案，除非叫它自動修正，或把結果檔指到規格、關卡
CHECKERS = {"pytest", "ruff", "mutmut", "bandit", "pip-audit", "zizmor", "gitleaks", "semgrep", "biome", "eslint",
            "coverage", "mypy", "tsc"}
FIX_OPTIONS = {"--fix", "--write", "--apply", "--apply-unsafe", "--fix-only", "--autofix", "--unsafe"}
OUT_OPTIONS = {"-o", "--out", "--output", "--report-path", "--json-output", "--junitxml", "--cucumberjson",
               "--basetemp", "--output-file"}
SAFE_SCRIPTS = re.compile(r"(^|/)(tools/(spec_mutation|report|eol_check|security|check_env)|verify)\.py$")
HOOK_SCRIPTS = re.compile(r"(^|/)\.claude/hooks/")
XARGS_OPTIONS_WITH_VALUE = {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--arg-file", "--delimiter",
                            "--max-args", "--max-procs", "--replace", "--max-lines", "--eof", "-j", "--jobs"}
GIT_LOOK = {"status", "diff", "log", "show", "blame", "ls-files", "ls-tree", "grep", "rev-parse", "add", "commit",
            "fetch", "remote", "shortlog", "describe"}
GIT_DANGER = {"apply", "am", "clean", "restore", "stash", "reset", "checkout", "switch", "read-tree", "revert",
              "cherry-pick", "checkout-index"}
GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--work-tree", "--git-dir", "--namespace", "--exec-path", "--config-env"}
GH_LOOK = {"view", "list", "checks", "status", "diff", "watch"}
GH_LOCAL = {"checkout", "clone", "download"}          # 會把東西放進本機的 gh 指令
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>", "<>"}
NOWHERE = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "$null", "nul"}
UV_OPTIONS_WITH_VALUE = {"--group", "--directory", "--project", "--with", "--python", "-p", "--extra", "--package",
                         "--env-file", "--only-group", "--with-requirements", "--from", "--no-group"}
PATH_IN_CODE = re.compile(r"[^\s'\"`+,;:()\[\]{}<>|&=]*/[^\s'\"`+,;:()\[\]{}<>|&=]*")
# 寫在指令裡的一小段程式，有沒有會改檔案的寫法
CODE_WRITES = re.compile(
    r"(?<!stdout\.)(?<!stderr\.)\bwrite\(|write_(text|bytes)|writefile|appendfile|createwritestream|"
    r"\bopen\([^)]*,\s*(mode\s*=\s*)?['\"][^'\"]*[wax+]|\bshutil\b|\bsubprocess\b|child_process|execsync|"
    r"\bos\.(system|popen|remove|unlink|rename|replace|rmdir|truncate|chmod|exec|spawn|startfile)|"
    r"\.(unlink|rename|touch|truncate|rmtree|rmdir|chmod|symlink_to|hardlink_to)\(|\.replace\([^,()]*\)|"
    r"\bexec\(|\beval\(|__import__|\bimportlib\b|\brunpy\b|(rm|rename|copyfile|unlink)sync|copyfile|"
    r"::(write|append|delete|copy|move|replace|create|open)", re.I)
WRITE_WORDS = re.compile(
    r"\b(" + "|".join(sorted(re.escape(w) for w in (WRITERS | COPIERS) if len(w) > 2 or w in ("rm", "cp", "mv")))
    + r")\b|>|::(write|append|delete|copy|move|replace)", re.I)

OK, LOOSE, ASK, BLOCK = range(4)     # LOOSE：會改檔案，但看不出改哪一個（檔名在變數或上一個指令的結果裡）


def norm(path: str) -> str:
    return path.replace("\\", "/").lower()


@dataclass
class Scope:
    """在檢查哪一批檔案：守門員看規格和關卡，測試鎖看 tests/。"""
    project: Path
    files: set[str]                          # 目前存在、要保護的檔案（專案裡的相對路徑）
    looks: Callable[[str], bool]             # 這個路徑（可能還不存在）算不算要保護
    mention: re.Pattern
    hits: list[str] = field(default_factory=list)
    whole: bool = False                      # 有沒有「一次改掉整個資料夾」的 git 指令
    restoring: bool = False


# ---- 把指令拆開 ----

HEREDOC = re.compile(r"<<-?[ \t]*(['\"\\]?)([\w.-]+)\1?")
HERE_STRING = re.compile(r"@(['\"])\r?\n(.*?)\r?\n\1@", re.S)


def flatten(cmd: str, powershell: bool) -> tuple[str, list[tuple[str, bool]]]:
    """把好幾行的指令變成一行：拿掉註解，換行變成分號，另外收好 heredoc 的內文。
    回傳（指令, [(內文, 內文裡的 $( ) 會不會執行)]）；內文在指令裡用 @內文0 代替。"""
    bodies: list[tuple[str, bool]] = []

    def keep(text: str, runs: bool) -> str:
        bodies.append((text, runs))
        return f"@內文{len(bodies) - 1}"

    if powershell:
        cmd = HERE_STRING.sub(lambda m: keep(m.group(2), m.group(1) == '"'), cmd)
    out: list[str] = []
    waiting: list[tuple[str, bool, int]] = []
    quote, i = "", 0
    while i < len(cmd):
        ch = cmd[i]
        if quote:
            if ch == "\\" and quote == '"' and not powershell:
                out.append(cmd[i:i + 2])
                i += 2
                continue
            quote = "" if ch == quote else quote
            out.append(ch)
        elif ch in "'\"":
            quote = ch
            out.append(ch)
        elif ch == ("`" if powershell else "\\"):
            out.append(" " if cmd[i + 1:i + 2] == "\n" else cmd[i:i + 2])
            i += 2
            continue
        elif ch == "#" and (not out or out[-1][-1:] in tuple(" \t;&|()")):
            while i < len(cmd) and cmd[i] != "\n":
                i += 1
            continue
        elif cmd.startswith("<<<", i):
            out.append("<<<")
            i += 3
            continue
        elif (not powershell and (found := HEREDOC.match(cmd, i))
              and "".join(out).count("((") <= "".join(out).count("))")):     # $((1<<2)) 是算術，不是 heredoc
            bodies.append(("", False))
            waiting.append((found.group(2), not found.group(1), len(bodies) - 1))
            out.append(f" << @內文{len(bodies) - 1} ")
            i = found.end()
            continue
        elif ch == "\n":
            out.append(" ; ")
            i += 1
            for word, runs, number in waiting:
                lines = []
                while i < len(cmd):
                    end = cmd.find("\n", i)
                    end = len(cmd) if end < 0 else end
                    line, i = cmd[i:end], end + 1
                    if line.strip("\t\r") == word:
                        break
                    lines.append(line)
                bodies[number] = ("\n".join(lines), runs)
            waiting = []
            continue
        elif powershell and ch in "{}":
            out.append(" ; ")
        else:
            out.append(ch)
        i += 1
    return "".join(out), bodies


def substitutions(text: str) -> list[str]:
    """雙引號裡的 $(…) 和 `…` 也會真的執行：把裡面的指令拿出來另外檢查。單引號裡的不會執行。"""
    found, single, double, i = [], False, False, 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and not single:
            i += 2
            continue
        if ch == "'" and not double:
            single = not single
        elif ch == '"' and not single:
            double = not double
        elif not single and text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[j], 0)
                j += 1
            found.append(text[i + 2:j - 1] if not depth else text[i + 2:])
            i = j
            continue
        elif not single and ch == "`":
            end = text.find("`", i + 1)
            end = len(text) if end < 0 else end
            found.append(text[i + 1:end])
            i = end
        i += 1
    return found


def segments(text: str) -> list[list[str]] | None:
    """把指令切成一段一段（用 ; && || | 隔開）；切不開（例如引號沒有配對）就回傳 None。"""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""                    # 註解已經先拿掉；這裡再認 # 會把後面的指令一起丟掉
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    parts, current = [], []
    for token in tokens:
        # 連在一起的符號（例如 "); "、"<("）也是分段：不然 `$(ls x); rm …` 會跟前面的 ls 黏成同一段
        if token not in REDIRECTS and (token in SEPARATORS or (
                set(token) <= set("();&|<>") and any(ch in token for ch in "();|"))):
            if current:
                parts.append(current)
            current = []
        else:
            current.append(token)
    if current:
        parts.append(current)
    return parts


def redirects(tokens: list[str]) -> tuple[list[str], list[str], list[str]]:
    """拆成（指令和參數, 輸出寫到哪些檔案, 從哪裡讀進來）。"""
    args, outs, ins, i = [], [], [], 0
    while i < len(tokens):
        token, nxt = tokens[i], tokens[i + 1] if i + 1 < len(tokens) else ""
        if token in REDIRECTS or token == ">&" or (token and set(token) <= set("<>&")):
            if args and args[-1].isdigit() and len(args) > 1:            # 2> 的 2
                args.pop()
            if token.startswith("<") and token != "<>":
                ins.append(nxt)
            elif not (token == ">&" and (nxt.isdigit() or nxt == "-")) and nxt.lower() not in NOWHERE:
                outs.append(nxt)
            i += 2
        else:
            args.append(token)
            i += 1
    return args, outs, ins


def command_part(tokens: list[str]) -> list[str]:
    """拿掉開頭的環境變數（X=1）和迴圈、條件的骨架字（do、done、while……），留下實際執行的指令。"""
    while tokens and (tokens[0] in SHELL_WORDS or tokens[0] in SHELL_ENDS
                      or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])):
        tokens = tokens[1:]
    if len(tokens) > 2 and tokens[0] == "timeout":
        return command_part(tokens[2:])
    return tokens


def after_options(args: list[str], with_value: set[str]) -> list[str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in with_value else 1
    return args[i:]


def option_values(tokens: list[str]) -> list[str]:
    """選項後面接的路徑：--junitxml=X、--cov-report=json:X 的 X。"""
    values = []
    for token in tokens:
        if token.startswith("-") and "=" in token:
            value = token.split("=", 1)[1]
            values.append(re.sub(r"^(json|html|xml|lcov|annotate|markdown|markdown-append):", "", value))
    return values


def git_parts(tokens: list[str]) -> tuple[str, list[str]]:
    """git 後面的子指令和參數（跳過 -C 路徑、-c 設定這類全域選項）。"""
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        i += 2 if tokens[i] in GIT_OPTIONS_WITH_VALUE else 1     # --work-tree=. 這種寫法本身就是一個
    return (tokens[i], tokens[i + 1:]) if i < len(tokens) else ("", [])


def git_is_dangerous(tokens: list[str], cwd: Path) -> bool:
    sub, args = git_parts(tokens)
    if sub not in GIT_DANGER:
        return False
    force = any(a in ("-f", "--force", "--discard-changes") for a in args)
    if sub == "stash":
        return not args or args[0] not in ("list", "show")
    if sub == "reset":
        return "--hard" in args or "--merge" in args or "--keep" in args
    if sub == "switch":                      # 換分支是平常的事；強制換（丟掉沒存的修改）才問
        return force
    if sub == "checkout":                    # 換分支、開新分支放行；強制、或是把檔案或資料夾換成某個版本，要問
        named = [a for i, a in enumerate(args)
                 if not a.startswith("-") and not (i and args[i - 1] in ("-b", "-B", "--orphan"))]
        return force or "--" in args or "." in args or any((cwd / a).exists() for a in named)
    return True


# ---- 一個路徑會碰到哪些要保護的檔案 ----

KNOWN_VARS = re.compile(r"\$\{?(PWD|HOME)\}?(?![A-Za-z0-9_])")
SPECIAL = re.compile(r"[$`]|@內文\d")


def expand_known(word: str, cwd: Path) -> str:
    """看得出意思的變數先換成真的路徑：$PWD 是目前資料夾、$HOME 和開頭的 ~ 是使用者資料夾。"""
    home = os.path.expanduser("~")
    word = KNOWN_VARS.sub(lambda m: str(cwd) if m.group(1) == "PWD" else home, word)
    return home + word[1:] if word == "~" or word.startswith("~/") else word


def to_path(word: str, cwd: Path) -> Path:
    """Git Bash 的 /c/Users 就是 C:/Users。"""
    if os.name == "nt" and re.match(r"^/[A-Za-z](/|$)", word):
        word = f"{word[1]}:/{word[3:]}"
    return cwd / word


def relative(path: Path, project: Path) -> str | None:
    """專案裡的路徑（用 / 分隔）；不在專案裡就回傳 None。"""
    try:
        return Path(os.path.normpath(path)).relative_to(Path(os.path.normpath(project))).as_posix()
    except ValueError:
        return None


def covers(rel: str, files: set[str]) -> list[str]:
    """這個路徑本身要保護，或是放著要保護檔案的資料夾，就回傳它涵蓋的檔案。"""
    if rel in ("", "."):
        return sorted(files)
    rel = rel.lower()                        # Windows、macOS 的檔名不分大小寫：.CLAUDE 就是 .claude
    return sorted(p for p in files if p.lower() == rel or p.lower().startswith(rel + "/"))


def contains_project(target: Path, project: Path) -> bool:
    """這個路徑是專案的上層資料夾（例如 ..、/）：刪掉或清空它，專案裡的規格和關卡全部都會被動到。"""
    return relative(project, target) is not None


def outside(folder: Path, project: Path) -> bool:
    """這個資料夾在專案外面，而且不是專案的上層。"""
    return relative(folder, project) is None and not contains_project(folder, project)


def touch(word: str, cwd: Path, scope: Scope) -> int:
    """改這個路徑，會不會動到要保護的檔案？"""
    if not word or word.lower() in NOWHERE:
        return OK
    word = expand_known(word, cwd)
    choices = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", word)
    if choices:                              # {a,b}.md 就是 a.md 和 b.md
        return max(touch(word[:choices.start()] + one + word[choices.end():], cwd, scope)
                   for one in choices.group(1).split(","))
    special = SPECIAL.search(word)
    if special:                              # 有變數、看不出完整檔名：看它寫出的資料夾裡有沒有要保護的檔案
        prefix = word[:special.start()]
        start = to_path(prefix.rsplit("/", 1)[0], cwd) if "/" in prefix else None
        if start is not None and outside(start, scope.project):
            return OK
        folder = relative(start, scope.project) if start is not None else None
        near = [p for p in scope.files if folder is not None and posix_parent(p).lower() == folder.lower()]
        scope.hits += near
        return ASK if near else LOOSE
    targets = [to_path(word, cwd)]
    if any(ch in word for ch in "*?["):
        targets = [Path(p) for p in glob.glob(str(targets[0]), recursive=True, include_hidden=True)]
    level = OK
    for target in targets:
        rel = relative(target, scope.project)
        if rel is None:                      # 在專案外面：上層資料夾會動到全部；其他專案的規格或關卡，問人
            found = sorted(scope.files) if contains_project(target, scope.project) else []
            level = max(level, BLOCK if found else ASK if scope.looks(target.as_posix()) else OK)
        else:                                # 不要求檔案存在：新增一個關卡檔案也算
            found = covers(rel, scope.files) or ([rel] if scope.looks(rel) else [])
            level = max(level, BLOCK if found else OK)
        scope.hits += found
    return level


def posix_parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def listed(tokens: list[str], cwd: Path, scope: Scope) -> bool:
    """「列出檔名」的指令（ls、find、git ls-files、printf、grep -l、for … in）有沒有列到要保護的檔案。"""
    tokens = redirects(command_part(tokens))[0]
    if not tokens:
        return False
    name, args = program(tokens[0]), tokens[1:]
    words = [a for a in args if not a.startswith("-")]
    if name == "find":
        return find_touches(args, cwd, scope)
    if name in ("ls", "tree", "dir", "get-childitem", "gci"):
        words = words or ["."]
    elif name in ("for", "foreach"):
        words = args[args.index("in") + 1:] if "in" in args else []
    elif name in ("grep", "egrep", "fgrep", "rg"):
        words = words if any(a in ("-e", "-f") or a.startswith("--regexp") for a in args) else words[1:]
        words = words or ["."]
    elif name == "git" and git_parts(tokens)[0] in ("ls-files", "ls-tree", "grep"):
        words = [a for a in git_parts(tokens)[1] if not a.startswith("-")] or ["."]
    elif name not in ("printf", "echo"):
        return False
    return any([touch(w, cwd, scope) == BLOCK for w in words])


def find_touches(args: list[str], cwd: Path, scope: Scope) -> bool:
    """find 會找到要保護的檔案嗎？有 -name 篩選時，只算名稱對得上的（例如 -name '*.pyc' 碰不到規格）。"""
    roots = []
    for arg in args:
        if arg.startswith("-") or arg in ("(", "!"):
            break
        roots.append(arg)
    names = [(args[i + 1], a == "-iname") for i, a in enumerate(args[:-1]) if a in ("-name", "-iname")]
    probe = Scope(scope.project, scope.files, scope.looks, scope.mention)
    for root in roots or ["."]:
        touch(root, cwd, probe)
    found = [h for h in probe.hits if not names or any(
        fnmatch.fnmatchcase(part.lower() if nocase else part, pattern.lower() if nocase else pattern)
        for part in h.split("/") for pattern, nocase in names)]
    scope.hits += found
    return bool(found)


# ---- 判斷一段指令 ----

def program(word: str) -> str:
    return re.sub(r"\.(exe|cmd|bat)$", "", os.path.basename(norm(word)))


def written(words: list[str], cwd: Path, scope: Scope) -> int:
    """這些字都是會被改掉的路徑；一個都沒有，就是從上一個指令接過來的。"""
    named = [w for w in words if not w.startswith("-")] + option_values(words)
    level = OK if named else LOOSE
    for word in named:
        word = word.split("=", 1)[1] if re.match(r"^[A-Za-z_]\w*=", word) else word     # dd of=檔名
        level = max(level, touch(word, cwd, scope))
    return level


def copied(name: str, args: list[str], cwd: Path, scope: Scope) -> int:
    """複製、搬移：來源只有搬移時會變動，目的地一定會變動。"""
    words, dest, i = [], "", 0
    while i < len(args):
        if args[i].lower() in ("-t", "-destination") and i + 1 < len(args):
            dest, i = args[i + 1], i + 1
        elif args[i].startswith("--target-directory="):
            dest = args[i].split("=", 1)[1]
        elif not args[i].startswith("-"):
            words.append(args[i])
        i += 1
    if not dest and words:
        dest = words.pop()
    level = written(words, cwd, scope) if name in MOVERS else OK
    if not dest:
        return max(level, LOOSE)
    folder = dest.endswith("/") or (not SPECIAL.search(dest) and to_path(expand_known(dest, cwd), cwd).is_dir())
    if not folder or not words or name in ("rsync", "robocopy", "xcopy"):
        return max(level, touch(dest, cwd, scope))
    for word in words:                       # 放進資料夾：看放進去以後的檔名
        inside = word.rstrip("/").rsplit("/", 1)[-1]
        level = max(level, touch(dest.rstrip("/") + "/" + inside, cwd, scope))
    return level


def judge_code(code: str, cwd: Path, scope: Scope) -> int:
    """寫在指令裡的一小段程式（python -c "…"、python - <<EOF）：提到要保護的檔案、又有會改檔案的寫法就擋。"""
    mentions = bool(scope.mention.search(norm(code)))
    for word in PATH_IN_CODE.findall(code) + re.findall(r"['\"]([\w.-]+)['\"]", code):
        if word.strip("/.") and touch(word, cwd, scope) == BLOCK:     # 程式裡單獨的 / 多半是除號，不是根目錄
            mentions = True
    return BLOCK if mentions and CODE_WRITES.search(code) else OK


def unknown(tokens: list[str], cwd: Path, scope: Scope) -> int:
    """不認得的程式：指令裡提到要保護的檔案就問人。"""
    level = ASK if tokens and scope.mention.search(norm(tokens[0])) else OK
    for word in [t for t in tokens[1:] if not t.startswith("-")] + option_values(tokens):
        if touch(word, cwd, scope) in (ASK, BLOCK) or scope.mention.search(norm(word)):
            level = ASK
    return level


def outputs(args: list[str], cwd: Path, scope: Scope) -> int:
    """檢查工具的結果檔寫到哪裡。"""
    values = option_values(args) + [args[i + 1] for i, a in enumerate(args[:-1]) if a in OUT_OPTIONS]
    return max([touch(v, cwd, scope) for v in values], default=OK)


def judge_git(tokens: list[str], cwd: Path, scope: Scope) -> int:
    sub, args = git_parts(tokens)
    if "-C" in tokens[:-1] and tokens.index("-C") < len(tokens) - len(args) - 1:
        cwd = to_path(tokens[tokens.index("-C") + 1], cwd)
    level = max([touch(v, cwd, scope) for v in option_values(args) if not v.startswith("refs/")], default=OK) \
        if sub in ("diff", "log", "show", "format-patch", "archive") else OK
    if sub in ("rm", "mv"):
        return written(args, cwd, scope)
    if not git_is_dangerous(tokens, cwd):
        return level
    files = args[args.index("--") + 1:] if "--" in args else [a for a in args if not a.startswith("-")]
    if sub in ("restore", "checkout", "checkout-index", "clean") and files:
        hit = written(files, cwd, scope)
        if hit == BLOCK:
            return ASK if scope.restoring else BLOCK
        if hit == OK and not any(a in ("-f", "--force") for a in args):
            return OK
    scope.whole = True
    return ASK


def judge_uv(args: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str]) -> int:
    args = after_options(args, UV_OPTIONS_WITH_VALUE)
    sub, rest = (args[0], args[1:]) if args else ("", [])
    if sub == "run" or (sub == "tool" and rest[:1] == ["run"]):
        rest = rest if sub == "run" else rest[1:]
        for option in ("--directory", "--project"):
            if option in rest[:-1]:
                cwd = to_path(rest[rest.index(option) + 1], cwd)
        inner = after_options(rest, UV_OPTIONS_WITH_VALUE)
        if inner and inner[0].endswith(".py") or inner[:1] == ["-"]:
            inner = ["python", *inner]
        return judge_program(inner, cwd, scope, bodies, ins) if inner else OK
    inside = relative(cwd, scope.project) is not None and scope.looks("uv.lock")
    if {"--help", "-h", "--dry-run", "--check"} & set(rest):
        return OK
    loose = sub == "sync" and not {"--locked", "--frozen"} & set(rest)
    if loose or sub in ("add", "remove", "init", "version", "lock"):
        return BLOCK if inside else OK
    return max(outputs(rest, cwd, scope), unknown(args, cwd, scope) if sub not in ("export", "sync", "tree") else OK)


def judge_npm(args: list[str], cwd: Path, scope: Scope) -> int:
    words = [a for a in args if not a.startswith("-")]
    sub = words[0] if words else ""
    changes = sub in ("install", "i", "add", "uninstall", "remove", "rm", "un", "update", "up", "upgrade", "dedupe",
                      "prune", "init", "pkg", "version", "shrinkwrap", "link") or (sub == "audit" and "fix" in words)
    if changes and relative(cwd, scope.project) is not None and scope.looks("package.json"):
        return BLOCK
    return unknown(args, cwd, scope)


def judge_program(args: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str]) -> int:
    """一個程式和它的參數（輸出導向已經拆掉）。"""
    if not args:
        return OK
    name, rest = program(args[0]), args[1:]
    if runs_hook(args[0], cwd, scope):
        return BLOCK
    data = [bodies[int(i[3:])][0] for i in ins if re.fullmatch(r"@內文\d+", i)]
    if args[0].startswith("$"):                # PowerShell 的變數：$x = 指令；$_.Name -like … 只是比較
        return judge_program(rest[1:], cwd, scope, bodies, ins) if rest[:1] == ["="] and len(rest) > 2 else OK
    if name in LOOK or name in ("mkdir", "md"):
        return OK
    if name == "git":
        return judge_git(args, cwd, scope)
    if name == "gh":
        return unknown(args, cwd, scope) if GH_LOCAL & set(rest[:3]) else OK
    if name in SHELLS or name in ("eval", "iex", "invoke-expression"):
        at = next((i for i, a in enumerate(rest) if re.match(r"^(-[a-z]*c|-command|//?[ck])$", a, re.I)), None)
        if name not in SHELLS:
            at = -1
        if at is not None:
            inner = " ".join(rest[at + 1:]) if name not in ("bash", "sh", "zsh", "dash") else "".join(rest[at + 1:][:1])
            return judge_text(inner, "PowerShell" if name in ("pwsh", "powershell", "iex", "invoke-expression")
                              else "Bash", cwd, scope)
        if data:
            return max(judge_text(d, "Bash", cwd, scope) for d in data)
        return unknown(args, cwd, scope) if any(not a.startswith("-") for a in rest) else LOOSE
    if name in ("sed", "perl") and any(re.match(r"^(-[a-zA-Z]*i|--in-place)", a) for a in rest):
        return written(rest, cwd, scope)
    if name == "sed":
        return OK
    if INTERPRETER.match(name):
        return judge_interpreter(rest, cwd, scope, bodies, ins, data)
    if name in ("curl", "wget"):
        saved = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-o", "-O", "--output", "--output-document")]
        return max([touch(s, cwd, scope) for s in saved], default=OK)
    if name in ("uv", "uvx"):
        return judge_uv(rest if name == "uv" else ["tool", "run", *rest], cwd, scope, bodies, ins)
    if name in ("npx", "bunx"):
        return judge_program(after_options(rest, {"-p", "--package"}), cwd, scope, bodies, ins)
    if name in ("npm", "pnpm", "yarn"):
        return judge_npm(rest, cwd, scope)
    if name in CHECKERS:
        fixes = FIX_OPTIONS & set(rest) or (name == "ruff" and rest[:1] == ["format"]
                                            and not {"--check", "--diff"} & set(rest))
        return max(outputs(rest, cwd, scope), written(rest[1:] or ["."], cwd, scope) if fixes else OK)
    if name == "find":
        return judge_find(rest, cwd, scope, bodies)
    if name in ("xargs", "parallel"):        # 檔名來自上一個指令：看實際執行的是不是會改檔案的指令
        inner = after_options(rest, XARGS_OPTIONS_WITH_VALUE)
        level = judge_program(inner, cwd, scope, bodies, [])
        changes = inner and (program(inner[0]) in WRITERS | COPIERS | {"sed", "perl"} | SHELLS)
        reads = inner and program(inner[0]) in ("sed", "perl") and not any(a.startswith(("-i", "-pi")) for a in inner)
        return max(level, LOOSE) if changes and not reads else level
    if name in WRITERS:
        return written(rest, cwd, scope)
    if name in COPIERS:
        return copied(name, rest, cwd, scope)
    if name in ("awk", "gawk") and not any(a == "-i" or ">" in a or "system" in a for a in rest):
        return OK
    if name == "sort":
        return outputs(rest, cwd, scope)
    return unknown(args, cwd, scope)


def runs_hook(word: str, cwd: Path, scope: Scope) -> bool:
    """執行守門員或測試鎖：只有 Claude Code 可以叫它們；AI 自己叫，等於可以假裝成使用者。"""
    if not scope.looks(".claude/hooks/x") or not word.endswith(".py"):
        return False
    return bool(HOOK_SCRIPTS.search(norm(to_path(expand_known(word, cwd), cwd).as_posix())))


def judge_interpreter(rest: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str], data: list[str]) -> int:
    i = 0
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        if rest[i] in ("-V", "--version", "-v", "-h", "--help") and len(rest) == 1:
            return OK
        if rest[i] == "-m" and i + 1 < len(rest):
            if any(runs_hook(a, cwd, scope) for a in rest):
                return BLOCK
            return judge_program(rest[i + 1:], cwd, scope, bodies, ins)
        if rest[i] in CODE_OPTIONS and i + 1 < len(rest):
            return judge_code(rest[i + 1], cwd, scope)
        i += 1
    script = rest[i] if i < len(rest) else "-"
    if script == "-":
        return max(judge_code(d, cwd, scope) for d in data) if data else LOOSE
    if runs_hook(script, cwd, scope):
        return BLOCK
    if SAFE_SCRIPTS.search(norm(script)):
        return outputs(rest[i + 1:], cwd, scope)
    return unknown(rest[i:], cwd, scope)


def judge_find(args: list[str], cwd: Path, scope: Scope, bodies: list) -> int:
    level = OK
    for i, arg in enumerate(args):
        if arg in ("-exec", "-execdir", "-ok", "-okdir"):
            inner = [a for a in args[i + 1:] if a not in ("{}", "+", ";")]
            if inner and program(inner[0]) not in LOOK:
                level = LOOSE
        elif arg in ("-delete", "-fprint", "-fprintf", "-fls"):
            level = LOOSE
    return BLOCK if level and find_touches(args, cwd, scope) else level and OK


def simple_variables(parts: list[list[str]]) -> dict[str, str]:
    """指令裡直接寫出值、而且只設定過一次的變數（S=C:/暫存、$p = 'x'）：看得出它是哪個路徑。"""
    values: dict[str, list[str]] = {}
    for part in parts:
        words = part[1:] if part[0] in ("export", "set") else part
        if words[1:2] == ["="] and words[0].startswith("$"):
            words = [f"{words[0][1:]}={words[2] if len(words) == 3 else '$?'}"]
        for i, word in enumerate(words):
            found = re.match(r"^\$?([A-Za-z_]\w*)\+?=(.*)$", word, re.S)
            if not found:
                if word in ("for", "foreach", "read", "while") and i + 1 < len(words):
                    for name in words[i + 1:]:
                        values.setdefault(name.lstrip("$"), []).extend(["$?", "$?"])
                break
            values.setdefault(found.group(1), []).append(found.group(2))
    known: dict[str, str] = {}
    for name, given in values.items():
        value = fill(given[0], known)
        if len(given) == 1 and not SPECIAL.search(value):
            known[name] = value
    return known


def fill(word: str, known: dict[str, str]) -> str:
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: known.get(m.group(1) or m.group(2), m.group(0)), word)


def judge_text(cmd: str, shell: str, cwd: Path, scope: Scope, depth: int = 0) -> int:
    """整個指令：每一段都看，回傳最嚴重的那一段。"""
    powershell = shell == "PowerShell"
    text, bodies = flatten(cmd, powershell)
    if powershell:
        text = text.replace("\\", "/")
    parts = segments(text)
    if parts is None or depth > 5:           # 切不開：提到要保護的檔案，有會改檔案的字就擋、沒有就問
        if not scope.mention.search(norm(cmd)):
            return OK
        return BLOCK if WRITE_WORDS.search(cmd) else ASK
    here, lost, level, places = cwd, False, OK, []
    known = simple_variables(parts)
    parts = [p if p[1:2] == ["="] else [fill(word, known) for word in p] for p in parts]
    for part in parts:
        places.append(here)
        args, outs, ins = redirects(command_part(part))
        now = max([touch(o, here, scope) for o in outs], default=OK)
        now = max(now, judge_program(args, here, scope, bodies, ins))
        if lost and now == OK and (outs or (args and program(args[0]) in WRITERS | COPIERS)):
            now = LOOSE                      # 不知道現在在哪個資料夾
        level = max(level, now)
        if len(args) > 1 and program(args[0]) in ("cd", "pushd", "set-location", "sl"):
            goal = expand_known(args[-1], here)
            special = SPECIAL.search(goal)
            if special and "/" in goal[:special.start()]:      # cd C:/暫存/$d：至少知道在哪個資料夾底下
                here = to_path(goal[:special.start()].rsplit("/", 1)[0], here) / "某個資料夾"
                lost = not outside(here, scope.project)
            else:
                lost = bool(special) or goal == "-"
                here = here if lost else to_path(goal, here)
    if re.search(r"::(write|append|delete|copy|move|replace)", text, re.I) and scope.mention.search(norm(text)):
        return BLOCK                         # PowerShell 直接呼叫 .NET 改檔案
    inner = substitutions(text) if not powershell else []
    inner += [s for body, runs in bodies if runs for s in substitutions(body)]
    for piece in inner:
        level = max(level, judge_text(piece, shell, cwd, scope, depth + 1))
    if level == LOOSE:                       # 看不出改哪個檔案：指令裡提到，或前面列出過要保護的檔案，就擋
        named = scope.mention.search(norm(text))
        return BLOCK if named or any([listed(p, place, scope) for p, place in zip(parts, places, strict=True)]) else OK
    return level


def only_looks(cmd: str, shell: str) -> bool:
    """這個指令只是看檔案、跑測試、存進本機的提交？（關卡被改動、還沒有人同意時，只放行這些）"""
    text, bodies = flatten(cmd, shell == "PowerShell")
    parts = segments(text.replace("\\", "/") if shell == "PowerShell" else text)
    if parts is None or substitutions(text) or any(runs and substitutions(b) for b, runs in bodies):
        return False
    return all(part_only_looks(p) for p in parts)


def part_only_looks(part: list[str]) -> bool:
    args, outs, _ = redirects(command_part(part))
    if outs:
        return False
    if not args:
        return True
    name, rest = program(args[0]), args[1:]
    if name == "uv":
        rest = after_options(rest, UV_OPTIONS_WITH_VALUE)
        return rest[:1] == ["run"] and part_only_looks(after_options(rest[1:], UV_OPTIONS_WITH_VALUE) or ["?"])
    if INTERPRETER.match(name):
        rest = [a for a in rest if a not in ("-B", "-I", "-u")]
        if rest[:1] == ["-m"]:
            return part_only_looks(rest[1:])
        return bool(rest) and bool(SAFE_SCRIPTS.search(norm(rest[0])))
    if name == "git":
        sub, more = git_parts(args)
        return sub in GIT_LOOK or (sub == "branch" and all(a in ("-a", "-v", "-vv", "--list", "--show-current")
                                                           for a in more))
    if name == "gh":
        return len(rest) > 1 and rest[1] in GH_LOOK
    if name in CHECKERS:
        return not FIX_OPTIONS & set(rest) and rest[:1] != ["format"]
    if name == "sed":
        return not any(a.startswith(("-i", "--in-place")) for a in rest)
    if name == "find":
        return not any(a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")) for a in rest)
    if name == "xargs":
        return part_only_looks(after_options(rest, XARGS_OPTIONS_WITH_VALUE))
    return name in LOOK or (name == "sort" and "-o" not in rest)


# ---- 能改檔案、能執行指令的工具 ----

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def shell_of(tool: str) -> str | None:
    """能執行指令的工具，用的是哪一種寫法。"""
    if tool == "mcp__terminal__run_in_terminal":
        return "PowerShell" if os.name == "nt" else "Bash"
    return {"Bash": "Bash", "Monitor": "Bash", "PowerShell": "PowerShell"}.get(tool)


# ---- 有檢查碼的紀錄 ----

class BadRecord(Exception):
    """紀錄被改過，或讀不懂。"""


def seal(data: dict) -> str:
    text = "守門員|" + json.dumps(data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def patiently(action: Callable):
    """Windows 上另一個守門員剛好在讀寫時會失敗：等一下再試。"""
    for attempt in range(10):
        try:
            return action()
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05)
    return None


def save_record(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name == "guard":          # 這個資料夾自己說「不要提交」，不用改專案的 .gitignore
        (path.parent / ".gitignore").write_text("*\n", encoding="utf-8")
    temp = path.with_name(f"{path.name}.{os.getpid()}")
    temp.write_text(json.dumps({"data": data, "seal": seal(data)}, ensure_ascii=False), encoding="utf-8")
    patiently(lambda: os.replace(temp, path))


def load_record(path: Path) -> dict | None:
    """沒有紀錄回傳 None；內容和檢查碼對不起來就算壞掉。"""
    if not path.is_file():
        return None
    try:
        record = json.loads(patiently(lambda: path.read_text(encoding="utf-8")))
        if record["seal"] == seal(record["data"]):
            return record["data"]
    except (ValueError, KeyError, TypeError):
        pass
    raise BadRecord(path.name)


# ---- 使用者自己打的關鍵字 ----

AGREE, RESTORE, UNLOCK_TESTS = "#同意關卡", "#還原關卡", "#解鎖測試"
# 貼上的內容不算使用者自己打的字
PASTED = re.compile(r"<pasted_content\b[^>]*>.*?(</pasted_content\b[^>]*>|\Z)", re.S)


def keywords(prompt: str) -> tuple[set[str], str]:
    """使用者自己打在訊息最開頭的關鍵字（可以連續打幾個），和後面剩下的字。貼上的、句子中間提到的都不算。"""
    text, found = PASTED.sub("", prompt).lstrip(), set()
    while True:
        word = next((k for k in (AGREE, RESTORE, UNLOCK_TESTS) if text.startswith(k)), None)
        after = text[len(word):] if word else ""
        if word is None or (word != UNLOCK_TESTS and re.match(r"[\w？?]", after)):     # 「#同意關卡嗎？」不算同意
            return found, text
        found.add(word)
        text = after.lstrip(" \t\r\n，,。、；;")


# ---- 回答 Claude Code ----

def pre(level: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": level,
                                   "permissionDecisionReason": reason}}


def tell(event: str, message: str, context: str) -> dict:
    return {"systemMessage": message, "hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}
