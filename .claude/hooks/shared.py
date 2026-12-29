"""守門員（guard.py）和測試鎖（test_lock.py）共用的部分：看懂指令會改到哪些檔案、讀寫有檢查碼的紀錄、
認出使用者自己打的關鍵字。

看指令的原則：整個指令都在「純查看名單」上就放行；提到要保護的檔案、又不在名單上，一律問人，
看得出會改到要保護的檔案就擋下。名單要短，沒列到的寫法不用一個一個補。
提到的檔名藏在另一支程式裡，事前看不出來，那種靠守門員比對檔案內容來擋。
"""
import fnmatch
import glob
import hashlib
import json
import os
import re
import shlex
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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
# 後面接著一小段程式的選項：python -c、node -e、perl -ne……
PYTHON_CODE = re.compile(r"^-[A-Za-z]*c$")
OTHER_CODE = re.compile(r"^(-[A-Za-z0-9]*[eEp]|--eval|--print)$")
INTERPRETER_OPTIONS_WITH_VALUE = {"-X", "-W", "-r", "--require"}
# 直接改檔案的選項（-i 可以和其他選項黏在一起：sed -Ei、perl -0pi）
SED_IN_PLACE = re.compile(r"^(-[nErsuz]*i|--in-place)")
PERL_IN_PLACE = re.compile(r"^-[0-9acdlnpstTuUvwWX]*i")
SED_WRITES = re.compile(r"(?:^|[\s;{}!$\d]|/[gpiIeEmM\d]*)[wW]\s+([^\s;}]+)")          # sed 的 w 檔名
# 檢查工具：只讀專案，除非叫它自動修正，或把結果檔指到規格、關卡
CHECKERS = {"pytest", "ruff", "mutmut", "bandit", "pip-audit", "zizmor", "gitleaks", "semgrep", "biome", "eslint",
            "coverage", "mypy", "tsc"}
FIX_OPTIONS = {"--fix", "--write", "--apply", "--apply-unsafe", "--fix-only", "--autofix", "--unsafe"}
OUT_OPTIONS = {"-o", "--out", "--output", "--report-path", "--json-output", "--junitxml", "--cucumberjson",
               "--basetemp", "--output-file"}
SAFE_SCRIPTS = re.compile(r"(^|/)tools/(spec_mutation|report|eol_check|security|check_env)\.py$|^(\./)?verify\.py$")
FIXED_CHECKS = re.compile(r"^(\./)?tools/(spec_mutation|report|eol_check|check_env)\.py$")
HOOK_SCRIPTS = re.compile(r"(^|/)\.claude/hooks/")
XARGS_OPTIONS_WITH_VALUE = {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--arg-file", "--delimiter",
                            "--max-args", "--max-procs", "--replace", "--max-lines", "--eof", "-j", "--jobs"}
GIT_DANGER = {"apply", "am", "clean", "restore", "stash", "reset", "checkout", "switch", "read-tree", "revert",
              "cherry-pick", "checkout-index"}
GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--work-tree", "--git-dir", "--namespace", "--exec-path", "--config-env"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>", "<>"}
NOWHERE = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "$null", "nul"}
UV_OPTIONS_WITH_VALUE = {"--group", "--directory", "--project", "--with", "--python", "-p", "--extra", "--package",
                         "--env-file", "--only-group", "--with-requirements", "--from", "--no-group"}
PATH_IN_CODE = re.compile(r"[^\s'\"`+,;:()\[\]{}<>|&=]*/[^\s'\"`+,;:()\[\]{}<>|&=]*")
# 寫在指令裡的一小段程式，有沒有會改檔案的寫法
CODE_WRITES = re.compile(
    r"(?<!stdout\.)(?<!stderr\.)\bwrite\(|write_(text|bytes)|writefile|appendfile|createwritestream|"
    r"\bopen\((?:[^()]|\([^()]*\))*,\s*(mode\s*=\s*)?['\"][rbtu]*[wax+][rwaxbtu+]*['\"]|"
    r"\.open\(\s*(mode\s*=\s*)?['\"][rbtu]*[wax+][rwaxbtu+]*['\"]|"
    r"\bshutil\b|\bsubprocess\b|child_process|execsync|"
    r"\bos\.(system|popen|remove|unlink|rename|replace|rmdir|truncate|chmod|exec|spawn|startfile)|"
    r"\.(unlink|rename|touch|truncate|rmtree|rmdir|chmod|symlink_to|hardlink_to)\(|\.replace\([^,()]*\)|"
    r"\bexec\(|\beval\(|__import__|\bimportlib\b|\brunpy\b|(rm|rename|copyfile|unlink)sync|copyfile|"
    r"::(write|append|delete|copy|move|replace|create|open)", re.I)
# 一小段程式裡，確定只是讀取、計算、印出來的呼叫。提到關卡時，只要用到別的呼叫就問人。
READ_CALLS = set("""
    print open read readline readlines read_text read_bytes load loads dumps len sorted set list dict tuple str
    int float bool bytes range enumerate zip map filter any all sum min max abs round repr type isinstance hasattr
    next reversed ord chr hex path purepath purewindowspath pureposixpath exists is_file is_dir iterdir glob rglob
    walk listdir stat resolve absolute relative_to as_posix with_suffix with_name joinpath join split rsplit
    splitlines strip lstrip rstrip startswith endswith lower upper title format find rfind index count replace
    encode decode get items keys values append extend add update pop sort insert setdefault search match fullmatch
    findall finditer compile sub subn escape group groups counter most_common defaultdict parse fromstring getroot
    iter hexdigest digest sha256 sha1 md5 partition rpartition removeprefix removesuffix isdigit isalpha isspace
    casefold ljust rjust center zfill exit reconfigure stringio bytesio getvalue date datetime now today strftime
    isoformat fromisoformat log error require readfilesync stringify foreach reduce tolowercase touppercase
    includes test slice some every concat tostring if elif for while return and or not in is lambda assert yield
    else print_function home cwd getcwd expanduser flush islice chain product safe_load literal_eval unescape
    indent dedent splitext basename dirname time is_absolute
""".split())
WRITE_CALLS = set("write writelines write_text write_bytes mkdir makedirs unlink remove rename touch dump".split())
CALL = re.compile(r"([A-Za-z_]\w*)\s*\(")
LITERAL = re.compile(r"(?<![fF])(\"\"\".*?\"\"\"|'''.*?'''|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')", re.S)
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
    unsure: bool = False                     # 除了 hits，有沒有看不出來的檔案或動作（變數、不認得的程式）
    restoring: bool = False
    carries: bool = False                    # 有沒有夾帶執行別的指令
    sender: bool = False                     # AI 想替使用者送出關鍵字，或用指令另開一個 Claude 對話
    moved: bool = False                      # 有沒有整理過程式名稱前面的轉向和 return

    def guards_gates(self) -> bool:
        return self.looks(".claude/hooks/x")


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


# 引號裡、或前面有反斜線的 ( ) ; & | < > 只是普通的字，不是分段或寫入檔案：先換成別的字，切完再換回來
MASK = {ord(ch): chr(0xE000 + i) for i, ch in enumerate("();&|<>")}
UNMASK = {ord(new): chr(old) for old, new in MASK.items()}


def mask(text: str) -> str:
    out, quote, i = [], "", 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'" and i + 1 < len(text):
            following = text[i + 1].translate(MASK)
            out.append(following if following != text[i + 1] and not quote else ch + following)
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
            ch = ch.translate(MASK)
        elif ch in "'\"":
            quote = ch
        out.append(ch)
        i += 1
    return "".join(out)


def unmask(words: list[str]) -> list[str]:
    return [w.translate(UNMASK) for w in words]


def segments(text: str) -> list[list[str]] | None:
    """把指令切成一段一段（用 ; && || | 隔開）；切不開（例如引號沒有配對）就回傳 None。"""
    pieces = split(text)
    return None if pieces is None else [part for _, part in pieces if part]


def is_redirect(token: str) -> bool:
    return token in REDIRECTS or token == ">&" or (token != "" and set(token) <= set("<>&"))


READING = {"as_written": False}              # 現在是不是照原本的順序讀


@contextmanager
def as_written() -> Iterator[None]:
    """這裡面的判斷都照原本的順序讀，不整理程式名稱前面的轉向和 return。"""
    before, READING["as_written"] = READING["as_written"], True
    try:
        yield
    finally:
        READING["as_written"] = before


def program_first(tokens: list[str], powershell: bool) -> list[str]:
    """寫在程式名稱前面的轉向（2>/dev/null git push）搬到最後面；PowerShell 的 return 拿掉。

    PowerShell 的 return 後面是真的會執行的指令。不這樣做的話，2 和 return 會被當成程式名稱，真正執行的指令就沒人看。
    """
    head, moved, rest = [], [], [] if READING["as_written"] else tokens
    while rest:
        number = rest[0].isdigit() and is_redirect("".join(rest[1:2]))                # 2> 的 2
        if number or is_redirect(rest[0]):
            # 沒寫數字的補上：不然搬到後面會把前一個字（gh pr merge 3 的 3）當成轉向的數字
            moved += rest[:3] if number else ["0" if rest[0][0] == "<" else "1", *rest[:2]]
            rest = rest[2 + number:]
        elif powershell and rest[0].lower() == "return" and len(rest) > 1:
            rest = rest[1:]
        elif rest[0] == "timeout" and len(rest) > 2:
            head, rest = head + rest[:2], rest[2:]
        elif command_part(rest[:1]):         # 不是環境變數，也不是骨架字：這就是程式名稱
            break
        else:
            head, rest = [*head, rest[0]], rest[1:]
    return head + rest + moved if rest else tokens


def split(text: str) -> list[tuple[str, list[str]]] | None:
    """同上，另外留著每一段前面的符號（看得出括號和 &&）；最後一個是結尾的符號和空的一段。"""
    lexer = shlex.shlex(mask(text), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""                    # 註解已經先拿掉；這裡再認 # 會把後面的指令一起丟掉
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    pieces, current, before = [], [], ""
    for token in tokens:
        # 連在一起的符號（例如 "); "、"<("）也是分段：不然 `$(ls x); rm …` 會跟前面的 ls 黏成同一段
        if token not in REDIRECTS and (token in SEPARATORS or (
                set(token) <= set("();&|<>") and any(ch in token for ch in "();|"))):
            if current:
                pieces.append((before, current))
                current, before = [], ""
            before += token
        else:
            current.append(token)
    if current:
        pieces.append((before, current))
        before = ""
    return [*pieces, (before, [])]


def redirects(tokens: list[str]) -> tuple[list[str], list[str], list[str]]:
    """拆成（指令和參數, 輸出寫到哪些檔案, 從哪裡讀進來）。"""
    args, outs, ins, i = [], [], [], 0
    while i < len(tokens):
        token, nxt = tokens[i], tokens[i + 1] if i + 1 < len(tokens) else ""
        if is_redirect(token):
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
    return unmask(args), unmask(outs), unmask(ins)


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
    word = re.sub(r"\{(\w)\.\.(\w)\}", r"[\1-\2]", expand_known(word, cwd))     # {a..c} 就是 a、b、c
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
        scope.unsure = True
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
    if name in ("ls", "tree", "dir", "get-childitem", "gci", "get-item", "gi"):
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


def strange_calls(code: str, known: set[str]) -> bool:
    """一小段程式裡，有沒有不認得的呼叫（字串裡的字不算，程式自己定義的函式也不算）。"""
    code = LITERAL.sub("''", code)
    own = {name.lower() for name in re.findall(r"\b(?:def|function)\s+(\w+)", code)}
    return bool({name.lower() for name in CALL.findall(code)} - known - own)


def judge_code(code: str, cwd: Path, scope: Scope, given: list[str]) -> int:
    """寫在指令裡的一小段程式（python -c "…"、python - <<EOF）：提到要保護的檔案、又有會改檔案的寫法就擋。
    given 是接在程式後面的字（檔名可能從那裡傳進去）。"""
    mentions = bool(scope.mention.search(norm(code)))
    for word in given:
        if not word.startswith("-") and (touch(word, cwd, scope) in (ASK, BLOCK) or scope.mention.search(norm(word))):
            mentions = True
    for word in PATH_IN_CODE.findall(code) + re.findall(r"['\"]([\w.-]+)['\"]", code):
        if word.strip("/.") and touch(word, cwd, scope) == BLOCK:     # 程式裡單獨的 / 多半是除號，不是根目錄
            mentions = True
    return BLOCK if mentions and CODE_WRITES.search(code) else OK


def another_claude(tokens: list[str], scope: Scope) -> int:
    """不認得的程式：是不是另開一個 Claude。其他的由最後的「不在名單上就問」處理。"""
    if scope.guards_gates() and any(program(t) == "claude" for t in tokens if t):
        scope.sender = True
        return BLOCK
    return OK


def in_place(name: str, rest: list[str]) -> bool:
    """sed、perl、ruby 有沒有叫它直接改檔案。"""
    pattern = SED_IN_PLACE if name == "sed" else PERL_IN_PLACE
    return name in ("sed", "perl", "ruby") and any(pattern.match(a) for a in rest)


def also_writes(name: str, rest: list[str]) -> list[str]:
    """平常只是查看的指令，用某些寫法會寫檔：回傳寫到哪些檔案。"""
    if name == "sed":
        return [f for a in rest for f in SED_WRITES.findall(a)]
    if name == "sort":
        found = [re.match(r"^-[bdfghinrsuVmzcCM]*o(.*)$", a) for a in rest]
        return [m.group(1) or next(iter(rest[i + 1:]), "") for i, m in enumerate(found) if m] + [
            a.split("=", 1)[1] if "=" in a else next(iter(rest[i + 1:]), "")
            for i, a in enumerate(rest) if a.startswith("--output")]
    if name == "tree":
        return [rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "-o"]
    if name in ("uniq", "xxd"):              # 第二個檔名是輸出
        values = {"-f", "-s", "-w"} if name == "uniq" else {"-l", "-s", "-c", "-g", "-o", "-n", "-R"}
        words = [a for i, a in enumerate(rest) if not a.startswith("-") and not (i and rest[i - 1] in values)]
        return words[1:2]
    return []


def downloads(name: str, rest: list[str], cwd: Path, scope: Scope) -> int:
    """curl、wget 會存成哪個檔案（-o 可以和其他選項黏在一起：curl -sSLo 檔名）。"""
    flags, out = ("[sSLfkgGiIjlnNpqRvVOJ#0-9]*", "o") if name == "curl" else ("[qcNSxdvbkKpmrHLE]*", "oO")
    short = re.compile(rf"^-({flags})(?:([{out}])(.*))?$")
    saved, words, by_url, i = [], [], name == "wget", 0
    while i < len(rest):
        arg, nxt = rest[i], rest[i + 1] if i + 1 < len(rest) else ""
        found = short.match(arg)
        if arg in ("--output", "--output-document", "--output-file", "--output-dir", "--directory-prefix", "-P"):
            saved.append(nxt)
            i += 1
        elif found:
            by_url = (by_url or "O" in found.group(1) and name == "curl") and found.group(2) != "O"
            if found.group(2):
                saved.append(found.group(3) or nxt)
                i += 0 if found.group(3) else 1
        elif arg.startswith("--remote-name"):
            by_url = True
        elif not arg.startswith("-"):
            words.append(arg)
        i += 1
    if by_url:                               # 用網址最後一段當檔名
        saved += [re.split(r"[?#]", w)[0].rsplit("/", 1)[-1] for w in words]
    return max([touch(s, cwd, scope) for s in saved], default=OK)


def carries_keyword(name: str, rest: list[str], data: list[str]) -> bool:
    """把使用者的關鍵字交給別的程式（可能會送進對話裡）？只是查詢、寫進檔案或提交訊息的不算。"""
    if not any(KEYWORD.search(t) for t in [*rest, *data]):
        return False
    if (name in LOOK | WRITERS | COPIERS | CHECKERS | SHELLS or name.startswith("$") or name in (
            "git", "gh", "sed", "awk", "gawk", "sort", "find", "mkdir", "md",
            "xargs", "parallel", "uv", "uvx", "npx", "bunx", "eval", "iex", "invoke-expression")):   # 這排會再看裡面
        return False
    if INTERPRETER.match(name):
        code_option = PYTHON_CODE if name.startswith("py") else OTHER_CODE
        codes = data + [a for i, a in enumerate(rest) if i and code_option.match(rest[i - 1])]
        plain = [a for i, a in enumerate(rest) if not (i and code_option.match(rest[i - 1]))]
        return any(KEYWORD.search(a) for a in plain) or any(
            KEYWORD.search(c) and strange_calls(c, READ_CALLS | WRITE_CALLS) for c in codes)
    return True


def outputs(args: list[str], cwd: Path, scope: Scope) -> int:
    """檢查工具的結果檔寫到哪裡。"""
    values = option_values(args) + [args[i + 1] for i, a in enumerate(args[:-1]) if a in OUT_OPTIONS]
    return max([touch(v, cwd, scope) for v in values], default=OK)


def judge_git(tokens: list[str], cwd: Path, scope: Scope) -> int:
    sub, args = git_parts(tokens)
    if "-C" in tokens[:-1] and tokens.index("-C") < len(tokens) - len(args) - 1:
        cwd = to_path(tokens[tokens.index("-C") + 1], cwd)
    values = option_values(args) + [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--output"]
    level = max([touch(v, cwd, scope) for v in values if not v.startswith("refs/")], default=OK) \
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
    scope.whole = True
    return ASK


def judge_uv(args: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str]) -> int:
    args = after_options(args, UV_OPTIONS_WITH_VALUE)
    sub, rest = (args[0], args[1:]) if args else ("", [])
    if sub == "tool":
        rest = after_options(rest, UV_OPTIONS_WITH_VALUE)
    if sub == "run" or (sub == "tool" and rest[:1] in (["run"], ["uvx"])):
        rest = rest if sub == "run" else rest[1:]
        for option in ("--directory", "--project"):
            if option in rest[:-1]:
                cwd = to_path(rest[rest.index(option) + 1], cwd)
        inner = after_options(rest, UV_OPTIONS_WITH_VALUE)
        if inner and inner[0].endswith(".py") or inner[:1] == ["-"]:
            inner = ["python", *inner]
        return judge_program(inner, cwd, scope, bodies, ins) if inner else OK
    inside = relative(cwd, scope.project) is not None and scope.looks("uv.lock")
    if {"--help", "-h", "--dry-run", "--check"} & set(rest) and sub != "tool":
        return OK
    loose = sub == "sync" and not {"--locked", "--frozen"} & set(rest)
    if loose or sub in ("add", "remove", "init", "version", "lock"):
        return BLOCK if inside else OK
    return max(outputs(rest, cwd, scope), another_claude(args, scope))


def judge_npm(args: list[str], cwd: Path, scope: Scope) -> int:
    words = [a for a in args if not a.startswith("-")]
    sub = words[0] if words else ""
    changes = sub in ("install", "i", "add", "uninstall", "remove", "rm", "un", "update", "up", "upgrade", "dedupe",
                      "prune", "init", "pkg", "version", "shrinkwrap", "link") or (sub == "audit" and "fix" in words)
    if changes and relative(cwd, scope.project) is not None and scope.looks("package.json"):
        return BLOCK
    return another_claude(args, scope)


def judge_program(args: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str]) -> int:
    """一個程式和它的參數（輸出導向已經拆掉）。"""
    if not args:
        return OK
    name, rest = program(args[0]), args[1:]
    if runs_hook(args[0], cwd, scope):
        return BLOCK
    data = [bodies[int(i[3:])][0] for i in ins if re.fullmatch(r"@內文\d+", i)]
    if view_part([name, *rest]):
        return OK
    if scope.guards_gates() and must_match(args) and not outside(cwd, scope.project):
        return max(ASK, judge_known(args, cwd, scope, bodies, ins, data))
    return judge_known(args, cwd, scope, bodies, ins, data)


def must_match(args: list[str]) -> bool:
    """提交和專案固定的檢查：要完整符合名單才放行，不管有沒有提到關卡（--no-verify、--fix、-p 外掛都會問人）。"""
    name = program(args[0])
    if name == "uv":
        inner = after_options(after_options(args[1:], UV_OPTIONS_WITH_VALUE)[1:], UV_OPTIONS_WITH_VALUE)
        return bool(inner) and must_match(inner)
    if INTERPRETER.match(name):
        return args[1:3] == ["-m", "pytest"] or any(FIXED_CHECKS.search(norm(a)) for a in args[1:])
    return name in ("pytest", "ruff") or (name == "git" and git_parts(args)[0] in ("add", "commit"))


def judge_known(args: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str], data: list[str]) -> int:
    """不在名單上的程式：看它會改到哪些檔案。"""
    name, rest = program(args[0]), args[1:]
    another = name == "claude" or (name in ("npx", "bunx") and any("claude-code" in a for a in rest))
    if scope.guards_gates() and (another or carries_keyword(name, rest, data)):
        scope.sender = True
        return BLOCK
    if args[0].startswith("$"):                # PowerShell 的變數：$x = 指令；$_.Name -like … 只是比較
        return judge_program(rest[1:], cwd, scope, bodies, ins) if rest[:1] == ["="] and len(rest) > 2 else OK
    if in_place(name, rest):
        return written(rest, cwd, scope)
    files = also_writes(name, rest)
    if files:
        return written(files, cwd, scope)
    if name in LOOK or name in ("mkdir", "md", "gh", "sed", "sort", "awk", "gawk"):
        return OK
    if name == "git":
        return judge_git(args, cwd, scope)
    if name in SHELLS or name in ("eval", "iex", "invoke-expression"):
        at = next((i for i, a in enumerate(rest) if re.match(r"^(-[a-z]*c|-command|//?[ck])$", a, re.I)), None)
        if name not in SHELLS:
            at = -1
        if at is not None:
            inner = " ".join(rest[at + 1:]) if name not in ("bash", "sh", "zsh", "dash") else "".join(rest[at + 1:][:1])
            return read_command(inner, "PowerShell" if name in ("pwsh", "powershell", "iex", "invoke-expression")
                              else "Bash", cwd, scope)
        if data:
            return max(read_command(d, "Bash", cwd, scope) for d in data)
        return another_claude(args, scope) if any(not a.startswith("-") for a in rest) else LOOSE
    if INTERPRETER.match(name):
        return judge_interpreter(name, rest, cwd, scope, bodies, ins, data)
    if name in ("curl", "wget"):
        return downloads(name, rest, cwd, scope)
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
        reads = inner and program(inner[0]) in ("sed", "perl") and not in_place(program(inner[0]), inner[1:])
        if not changes or reads:
            return level
        scope.unsure = True                  # 除了寫出來的，還有接過來的檔名
        return max(level, LOOSE)
    if name in WRITERS:
        return written(rest, cwd, scope)
    if name in COPIERS:
        return copied(name, rest, cwd, scope)
    return another_claude(args, scope)


def runs_hook(word: str, cwd: Path, scope: Scope) -> bool:
    """執行守門員或測試鎖：只有 Claude Code 可以叫它們；AI 自己叫，等於可以假裝成使用者。"""
    if not scope.looks(".claude/hooks/x") or not word.endswith(".py"):
        return False
    return bool(HOOK_SCRIPTS.search(norm(to_path(expand_known(word, cwd), cwd).as_posix())))


def judge_interpreter(name: str, rest: list[str], cwd: Path, scope: Scope, bodies: list, ins: list[str],
                      data: list[str]) -> int:
    code_option = PYTHON_CODE if name.startswith("py") else OTHER_CODE
    i = 0
    while i < len(rest) and rest[i].startswith("-") and rest[i] != "-":
        if judge_code(rest[i], cwd, scope, rest[i + 1:]) == BLOCK:      # 程式可以黏在選項後面：-c程式
            return BLOCK
        if rest[i] == "-m" and i + 1 < len(rest):
            if any(runs_hook(a, cwd, scope) for a in rest):
                return BLOCK
            return judge_program(rest[i + 1:], cwd, scope, bodies, ins)
        if code_option.match(rest[i]) and i + 1 < len(rest):
            return judge_code(rest[i + 1], cwd, scope, rest[i + 2:])
        i += 2 if rest[i] in INTERPRETER_OPTIONS_WITH_VALUE else 1
    script = rest[i] if i < len(rest) else "-"
    if script == "-":
        return max(judge_code(d, cwd, scope, rest[i + 1:]) for d in data) if data else LOOSE
    if runs_hook(script, cwd, scope):
        return BLOCK
    if SAFE_SCRIPTS.search(norm(script)):
        return outputs(rest[i + 1:], cwd, scope)
    return another_claude(rest[i:], scope)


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


def judge_text(cmd: str, shell: str, cwd: Path, scope: Scope) -> int:
    """完整符合純查看名單才放行；其他的，舊版會問、或夾帶執行別的指令，至少問人。"""
    if only_looks(cmd, shell):
        return OK
    level = read_command(cmd, shell, cwd, scope)
    if scope.moved:                          # 整理過的和照原樣讀的都看，取比較嚴的：整理只會變嚴，不會變鬆
        with as_written():
            level = max(level, read_command(cmd, shell, cwd, scope))
    asks = old_asks(cmd, shell, cwd, scope)
    carries = scope.carries or (scope.guards_gates() and RUNS_INSIDE[shell == "PowerShell"].search(cmd))
    return max(level, ASK) if asks or carries else level


# 夾帶執行別的指令的寫法（守門員才看）：括號裡的指令、把字串當指令、在別的程式裡叫程式
CARRIERS = {"eval", "source", ".", "trap", "alias", "xargs", "parallel", "iex", "invoke-expression", "icm",
            "invoke-command", "start-process", "saps", "start-job"}
LAUNCHERS = {"uv", "uvx", "npx", "bunx", "env", "command", "builtin", "nohup", "nice", "sudo", "winpty", "stdbuf"}
RUNS_INSIDE = {False: re.compile(r"\$\(|`|[<>]\("), True: re.compile(r"\$\(|&\s*[$({]|scriptblock|::start\(", re.I)}
CODE_RUNS = re.compile(r"\bsystem\s*\(|subprocess|popen|child_process|\b(exec|eval|spawn)\w*\s*\(|\|\s*getline")


def carries_command(args: list[str], fed: list[str], piped: bool, powershell: bool) -> bool:
    """這一段會不會執行夾帶的別的指令。fed：用 < 或 << 餵進來的內容；piped：前一段用 | 接過來。"""
    name, rest = program(args[0]), args[1:]
    if name in LAUNCHERS:                    # uv run bash -c …、env eval …：看後面每一個字是不是夾帶的程式
        return any(carries_command(rest[i:], fed, piped, powershell) for i, a in enumerate(rest) if a not in (".", ""))
    if name == "find":
        return any(a.startswith(("-exec", "-ok")) for a in rest)
    if name == "printf":
        return any(a.startswith("-") for a in rest)
    if name in SHELLS:
        return bool(fed) or piped or any(re.match(r"^(-[a-z]*c|-command|-e\w*|//?[ck])$", a, re.I) for a in rest)
    if name == "git":                        # 設定可以指定要執行的程式：-c alias.x='!…'、-c core.pager=…
        options = rest[:len(rest) - len(git_parts(args)[1]) - 1]
        return any(a.startswith(("--exec-path=", "--config-env")) or (
            a == "-c" and options[i + 1:i + 2] != ["core.quotepath=false"]) for i, a in enumerate(options))
    if INTERPRETER.match(name) or name in ("awk", "gawk"):
        return any(CODE_RUNS.search(a) for a in [*rest, *fed])
    return name in CARRIERS or (args[0].startswith("$") and not powershell)


def read_command(cmd: str, shell: str, cwd: Path, scope: Scope, depth: int = 0) -> int:
    """整個指令：每一段都看，回傳最嚴重的那一段。"""
    powershell = shell == "PowerShell"
    text, bodies = flatten(cmd, powershell)
    if powershell:
        text = text.replace("\\", "/")
    pieces = split(text)
    if pieces is None or depth > 5:          # 切不開：提到要保護的檔案，有會改檔案的字就擋、沒有就問
        if not scope.mention.search(norm(cmd)):
            return OK
        return BLOCK if WRITE_WORDS.search(cmd) else ASK
    written, pieces = pieces, [(sign, program_first(part, powershell)) for sign, part in pieces]
    scope.moved = scope.moved or pieces != written
    known = simple_variables([part for _, part in pieces if part])
    # spots：現在可能在哪些資料夾（cd 可能失敗、也可能只在括號或管線裡有效，不確定就兩邊都看）
    spots, lost, level, outer, made, backup = [cwd], False, OK, [], set(), []
    seen: list[tuple[list[str], list[Path]]] = []
    carrying = False                         # 前一段印出使用者的關鍵字，用 | 接給這一段
    for n, (sign, part) in enumerate(pieces):
        for ch in sign if not powershell else "":
            if ch == "(":
                outer.append((spots, lost))
            elif ch == ")" and outer:        # 括號裡換資料夾，出了括號就不算
                spots, lost = outer.pop()
        if backup and not sign.startswith("&&"):
            spots, backup = [*spots, *backup], []
        if not part:
            continue
        part = part if part[1:2] == ["="] else [fill(word, known) for word in part]
        seen.append((part, spots))
        args, outs, ins = redirects(command_part(part))
        carrying = carrying and sign == "|"
        if carrying and scope.guards_gates() and args and receiver(args) not in LOOK | WRITERS | {
                "sort", "sed", "awk", "python", "python3", "py", "node", "uv", "git", "gh"}:
            scope.sender = True
        carrying = carrying or any(KEYWORD.search(a) for a in args)
        now = BLOCK if scope.sender else OK
        for here in spots:
            now = max([now, *[touch(o, here, scope) for o in outs], judge_program(args, here, scope, bodies, ins)])
        given = {w.split("=", 1)[0] for w in part[:len(part) - len(command_part(part))] if "=" in w}
        # 前面放環境變數可能指定要執行的程式（GIT_PAGER、PYTEST_ADDOPTS）；或夾帶別的指令
        fed = [bodies[int(i[3:])][0] if re.fullmatch(r"@內文\d+", i) else i for i in ins]
        if scope.guards_gates() and args and (carries_command(args, fed, sign == "|", powershell) or (
                given - QUIET_SETTINGS and (program(args[0]) == "git" or must_match(args)))):
            scope.carries = True
        # 不在名單上：它的每個字都看看是不是要保護的檔案
        if args and (outs or not view_part([program(args[0]), *args[1:]], powershell)):
            if any([touch(w, here, scope) >= ASK for here in spots for w in words_in(part)]):
                now = max(now, ASK)
        if lost and now == OK and (outs or (args and program(args[0]) in WRITERS | COPIERS)):
            now = LOOSE                      # 不知道現在在哪個資料夾
        level, scope.unsure = max(level, now), scope.unsure or now in (LOOSE, ASK)
        if args and program(args[0]) in ("mkdir", "md"):
            made |= {to_path(expand_known(a, here), here) for a in args[1:] for here in spots}
        if len(args) > 1 and program(args[0]) in ("cd", "pushd", "set-location", "sl"):
            here, goal = spots[0], expand_known(args[-1], spots[0])
            special = SPECIAL.search(goal)
            if special and "/" in goal[:special.start()]:      # cd C:/暫存/$d：至少知道在哪個資料夾底下
                here = to_path(goal[:special.start()].rsplit("/", 1)[0], here) / "某個資料夾"
                lost, spots = not outside(here, scope.project), [here]
            elif special or goal == "-":
                lost = True
            else:
                here, lost, following = to_path(goal, here), False, pieces[n + 1][0]
                exists = here.is_dir() or here in made
                if following.startswith("&&") or (exists and following[:1] not in ("|", "&")):
                    backup = [] if exists else spots
                    spots = [here]
                else:                        # 資料夾不存在（cd 會失敗），或在管線裡（換了也不算）
                    spots = [here, *spots]
    if re.search(r"::(write|append|delete|copy|move|replace)", text, re.I) and scope.mention.search(norm(text)):
        return BLOCK                         # PowerShell 直接呼叫 .NET 改檔案
    inner = substitutions(text) if not powershell else []
    inner += [s for body, runs in bodies if runs for s in substitutions(body)]
    for piece in inner:
        level = max(level, read_command(piece, shell, cwd, scope, depth + 1))
    # 檔名從前一段接過來（| 、迴圈、$( )）：看前面列出過哪些檔案
    chained = level == LOOSE or re.search(r"\||\$\(|`|<\(|\bfor", text)
    listing = chained and any([listed(p, here, scope) for p, places in seen for here in places])
    known_file = listing or scope.mention.search(norm(cmd)) or scope.mention.search(norm(text))
    if level == LOOSE:                       # 看不出改哪個檔案：指令裡提到，或前面列出過要保護的檔案，就擋
        return BLOCK if known_file else OK
    return max(level, ASK) if known_file else level      # 不在純查看名單上：至少問人


QUIET_SETTINGS = {"PYTHONUTF8", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE"}


def receiver(args: list[str]) -> str:
    """真正收到前一段內容的程式（xargs 後面那個）。"""
    inner = after_options(args[1:], XARGS_OPTIONS_WITH_VALUE) if program(args[0]) in ("xargs", "parallel") else args
    return program(inner[0]) if inner else ""


def words_in(part: list[str]) -> list[str]:
    """一段指令裡像檔名的字：參數、選項或環境變數的內容、夾帶的程式裡的路徑。"""
    found = []
    for word in unmask(part):
        plain = not re.search(r"[\s'\"();]", word)
        found += [word.split("=", 1)[-1]] if plain else PATH_IN_CODE.findall(word)
    return [w for w in found if w.strip("/.-") or w in (".", "..")]


# ---- 純查看名單：整個指令都在名單上才放行；提到要保護的檔案、又不在名單上，一律問人 ----
# 程式 → （單獨的字母, 後面要接內容的字母, 完整的名稱）。會寫檔、會執行別的程式的選項不可以加進來。
DIFF = ("pswz0123456789", "nUSGL", "stat shortstat numstat name-only name-status oneline graph all cached staged "
        "format pretty no-color word-diff since until author grep follow no-patch reverse merges no-merges "
        "first-parent diff-filter date abbrev-commit")
GREP = ("nrRiEFPowlLcvhHqs", "eABCm", "include exclude exclude-dir")
VIEW = {name: rule for names, rule in {
    "cat": ("nA", "", ""), "head tail": ("0123456789", "nc", ""), "wc": ("lwcm", "", ""), "grep": GREP,
    "ls": ("lahARrtdS1", "", ""), "diff": ("urqNw", "", ""), "sort": ("unrV", "kt", ""), "uniq": ("cdu", "", ""),
    "cut": ("", "dfc", ""), "tr": ("dsc", "", ""), "sed": ("nE", "", ""), "cd pwd which sha256sum": ("", "", ""),
    "jq": ("rc", "", ""), "cmp": ("s", "", ""),
}.items() for name in names.split()}
FIND = {"-name", "-iname", "-path", "-type", "-maxdepth", "-not", "-o"}
GIT = {
    "status": ("sb", "", "short branch porcelain"), "diff": DIFF, "log": DIFF, "show": DIFF, "blame": ("sw", "L", ""),
    "grep": GREP, "ls-files": ("sco", "", "others exclude-standard cached"), "ls-tree": ("r", "", "name-only"),
    "rev-parse": ("", "", "short abbrev-ref show-toplevel verify"), "check-ignore": ("vq", "", ""),
    "merge-base": ("", "", ""), "cat-file": ("pte", "", ""), "branch": ("arv", "", "show-current list"),
    "remote": ("v", "", ""),
    # 不是查看，但每次提交都要用；沒有列出的選項（例如 --no-verify）照樣問人
    "add": ("Au", "", ""), "commit": ("qa", "mF", "amend no-edit"),
}
GH = {"pr view", "pr list", "pr checks", "pr diff", "run view", "run list", "issue view", "issue list"}
GH_OPTIONS = ("", "LRq", "json jq limit repo log log-failed branch state")
# 專案自己的檢查：結果檔只能是 CLAUDE.md〈指令〉裡寫的那幾個
PYTEST = ("qvx", "k", "cov no-cov lf tb no-header")
PYTEST_OUT = {"--cov-report=term", "--cov-report=json:coverage.json", "--cucumberjson=report.json",
              "--junitxml=report.xml"}
REPORT = ("", "", "junit mutation coverage-json spec-mutation security changed-since")
VERSION = re.compile(r"(python3?|py( -\d(\.\d+)?)?|node|npm|uv|git|gh|claude|pytest|ruff) --(version|help)|node -v")
SED_PRINT = re.compile(r"((\d+|\$|/[^/\\]+/)(,(\d+|\$|/[^/\\]+/))?p(;|$))+")
POWERSHELL = {
    "get-content": "path literalpath raw encoding totalcount tail head", "test-path": "path literalpath",
    "get-childitem": "path literalpath recurse filter file directory name force", "get-item": "path literalpath",
    "select-string": "path literalpath pattern simplematch context casesensitive encoding",
    "select-object": "first last skip expandproperty property", "measure-object": "line word character",
    "sort-object": "property unique descending", "set-location": "path literalpath", "get-location": "",
}
QUIET = re.compile(r"(2>&1|[12&]?> ?/dev/null)(?=[ \n;|&]|$)")
QUOTED_HEREDOC = re.compile(r"<<(['\"])([A-Za-z]+)\1 *\n([^\n]*\n)*?\2(?=\n|$)")
# 名單只收這些字：一般英數字、中文和中文標點、普通空白和換行、下面列出的符號（引號裡面也一樣）。
# $、反引號、反斜線、大括號、特殊空白都不在裡面：Bash 和 PowerShell 對它們的解讀不同，容易夾帶東西。
SAFE_SYMBOLS = "-_./:,=+@%~^*?[]()<>|&;'\"#"     # # 只有在引號裡才收，引號外面是註解
SAFE = re.compile(r"[A-Za-z0-9 \n\u3400-\u4dbf\u4e00-\u9fff"
                  r"、。，：；！？（）「」『』《》〈〉" + re.escape(SAFE_SYMBOLS) + "]*")


def plain_words(cmd: str, powershell: bool) -> list[list[str]] | None:
    """把指令拆成一段一段的字。只認得最單純的寫法：有安全符號以外的字、括號、寫入檔案、放到背景，就回傳 None。"""
    parts: list[list[str]] = [[]]
    word, i = None, 0
    if not SAFE.fullmatch(cmd) or (powershell and re.search("\"\"|''", cmd)):    # PowerShell 的 "" 是一個引號
        return None
    cmd += "\n"
    while i < len(cmd):
        ch = cmd[i]
        quiet = QUIET.match(cmd, i) if word is None and not powershell else None
        if quiet:
            i = quiet.end()
        elif ch in " \n;|&":
            if word is not None:
                parts[-1].append(word)
                word = None
            two = cmd[i:i + 2] in ("&&", "||")
            if ch == "&" and not two:
                return None
            if ch in "\n;|&" and parts[-1]:
                parts.append([])
            i += 2 if two else 1
        elif ch in "'\"":
            end = cmd.find(ch, i + 1)
            text = cmd[i + 1:end]
            if end < 0 or (powershell and '"' in text):
                return None
            word, i = (word or "") + text, end + 1
        elif not powershell and (body := QUOTED_HEREDOC.match(cmd, i)):
            i = body.end()                   # <<'EOF' 的內文只是文字，交給名單上的程式讀
        elif ch in "()<>#" or (powershell and ch in "@[]") or (word is None and ch in "*?["):
            return None
        else:
            word, i = (word or "") + ch, i + 1
    return [p for p in parts if p]


def only_listed(words: list[str], rule: tuple[str, str, str]) -> bool:
    """每個選項都在名單上。選項後面接的內容不跳過：它自己如果是減號開頭，也要在名單上。"""
    flags, valued, names = rule
    for word in words:
        if word.startswith("--"):
            if word != "--" and word[2:].split("=", 1)[0] not in names.split():
                return False
        elif word.startswith("-") and len(word) > 1:
            rest = word[1:].lstrip(flags) if flags else word[1:]
            if rest and rest[0] not in valued:
                return False
    return True


def view_part(words: list[str], powershell: bool = False) -> bool:
    """這一段是不是名單上的寫法。"""
    name, rest = words[0], words[1:]
    names = [w for w in rest if not w.startswith("-")]
    if not all(SAFE.fullmatch(w) for w in words):
        return False
    if VERSION.fullmatch(" ".join(words)):
        return True
    if name == "git":
        while rest[:1] and rest[0].startswith("-"):
            if rest[0] == "--no-pager":
                rest = rest[1:]
            elif rest[0] == "-C" or rest[:2] == ["-c", "core.quotepath=false"]:
                rest = rest[2:]
            else:
                return False
        if not rest or rest[0] not in GIT or (rest[0] in ("branch", "remote") and len(rest) > 1 and not all(
                w.startswith("-") for w in rest[1:])):
            return False
        return only_listed(rest[1:], GIT[rest[0]])
    if name == "gh":
        return " ".join(rest[:2]) in GH and only_listed(rest[2:], GH_OPTIONS)
    if name == "uv" and rest[:1] == ["run"]:
        rest = rest[1:]
        while rest and rest[0].startswith("-"):
            if rest[0] in ("--group", "--only-group") and re.fullmatch(r"\w+", "".join(rest[1:2])):
                rest = rest[2:]
            elif rest[0] in ("--no-sync", "--no-project", "--quiet"):
                rest = rest[1:]
            else:
                return False
        return bool(rest) and rest[0] in ("pytest", "ruff", "python") and view_part(rest)
    if name == "ruff":
        return rest[:1] == ["check"] and only_listed(rest, ("", "", "output-format"))
    if name == "python" and rest[:2] == ["-m", "pytest"]:
        name, rest, names = "pytest", rest[2:], names[1:]
    if name == "pytest":
        paths = [w for i, w in enumerate(rest) if w in names and rest[max(i - 1, 0)] != "-k"]
        return "--" not in rest and all(re.match(r"tests(/|$)", w) and ".." not in w for w in paths) and only_listed(
            [w for w in rest if w not in PYTEST_OUT], PYTEST)
    if name == "python":
        return rest in (["tools/eol_check.py"], ["tools/check_env.py"], ["tools/spec_mutation.py"],
                        ["tools/spec_mutation.py", "--out", "spec-mutation.json"]) or (
            rest[:1] == ["tools/report.py"] and only_listed(rest[1:], REPORT))
    if powershell:
        options = POWERSHELL.get(name.lower())
        return options is not None and all(w[1:].lower() in options.split() for w in rest if w.startswith("-"))
    if name in ("echo", "printf"):
        return name == "echo" or not any(w.startswith("-") for w in rest)
    if name == "find":
        return all(w in FIND for w in rest if w.startswith("-"))
    if name == "uniq" and names:             # 第二個檔名是輸出
        return False
    if name == "sed" and not ("-n" in rest and names and SED_PRINT.fullmatch(names[0])):
        return False
    return name in VIEW and only_listed(rest, VIEW[name])


def only_looks(cmd: str, shell: str) -> bool:
    """整個指令的每一段都在純查看名單上。關卡被改動、還沒有人同意時，也只放行這些。"""
    powershell = shell == "PowerShell"
    parts = plain_words(cmd, powershell)
    if parts is None or not all(view_part(p, powershell) for p in parts):
        return False
    # 換了資料夾，python tools/… 就不一定是這個專案的程式
    moved = any(p[0].lower() in ("cd", "set-location") for p in parts)
    return not (moved and any({"python", "pytest"} & set(p) for p in parts))


# ---- 底線：main 舊版的判斷，原樣保留（名稱前面加 old_），不要改 ----
# 舊版會問人或擋下的，新版至少要問人；唯一的例外是完整符合純查看名單的指令（only_looks）。

OLD_READ_ONLY = {
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ls", "wc", "diff", "cmp", "stat",
    "file", "echo", "printf", "pwd", "which", "true", "test", "[", "uniq", "cut", "tr", "jq", "nl", "md5sum",
    "sha256sum", "realpath", "basename", "dirname", "tree", "cd", "read",
}
OLD_SHELL_WORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}
OLD_GIT_SAFE = {"status", "diff", "log", "show", "blame", "ls-files", "grep", "rev-parse", "add", "commit", "push",
            "fetch", "remote", "shortlog", "describe"}
OLD_UV_OPTIONS_WITH_VALUE = {"--group", "--directory", "--project", "--with", "--python", "-p", "--extra", "--package",
                         "--env-file", "--only-group"}
OLD_INLINE_CODE = {"python": "-c", "python3": "-c", "py": "-c", "node": "-e", "perl": "-e", "ruby": "-e", "bash": "-c",
               "sh": "-c", "zsh": "-c", "pwsh": "-Command", "powershell": "-Command"}
OLD_MENTION = re.compile(
    r"\.feature|ux/|\.github|\.claude|pyproject\.toml|report\.py|spec_mutation\.py|eol_check\.py|guard\.py|"
    r"settings(\.local)?\.json|claude\.md|"
    r"ux設計|網站規格|題庫\.json|\.githooks|security\.py|security-accept|\.gitleaks|\.semgrepignore|zizmor\.ya?ml|"
    + r"\.coveragerc|\.?pytest\.ini|setup\.cfg|tox\.ini|conftest\.py"
)
OLD_WRITE_OP = re.compile(
    r"(\bsed\s+(-\w+\s+)*-\w*i|\bperl\s+-\w*i|\btee\b|\brm\b|\brmdir\b|\bmv\b|\bcp\b|\binstall\b|\btruncate\b"
    r"|\btouch\b|\bdd\b|\battrib\b|\bchmod\b|\bchown\b|\bicacls\b|\bln\b|\bunlink\b"
    r"|\bgit\s+(checkout|restore|rm|mv|apply|stash|reset)\b"
    r"|set-content|add-content|out-file|remove-item|move-item|copy-item|new-item|rename-item|clear-content"
    r"|\bdel\b|\berase\b|\bren\b|\bxcopy\b|\brobocopy\b"
    r"|write_text|write_bytes|\bopen\([^)]*['\"][wax+]|shutil\.|os\.(remove|unlink|rename|replace)"
    r"|\.unlink\(|\.rename\(|\.replace\()",
    re.I,
)
OLD_REDIRECT = re.compile(r"(?<![0-9&<])>>?\s*(?!&)[\"']?([^\s\"'&|;]+)")


def old_segments(cmd: str) -> list[list[str]] | None:
    """把指令切成一段一段（用 ; && || | 隔開）；切不開（例如引號沒有配對）就回傳 None。"""
    lexer = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    parts, current = [], []
    for token in tokens:
        # 連在一起的符號（例如 "); "、"<("）也是分段：不然 `$(ls x); rm …` 會跟前面的 ls 黏成同一段
        if token in SEPARATORS or (set(token) <= set("();&|<>") and any(ch in token for ch in "();|")):
            if current:
                parts.append(current)
            current = []
        else:
            current.append(token)
    if current:
        parts.append(current)
    return parts


def old_writes_somewhere(tokens: list[str]) -> bool:
    """有沒有把輸出導到檔案（導到 /dev/null 或 2>&1 不算）。"""
    for i, token in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token in REDIRECTS and nxt != "/dev/null":
            return True
        if token == ">&" and not nxt.isdigit():
            return True
    return False


def old_command_part(tokens: list[str]) -> list[str]:
    """拿掉開頭的環境變數（X=1）和迴圈、條件的骨架字（do、done、while……），留下實際執行的指令。"""
    while tokens and (tokens[0] in OLD_SHELL_WORDS or tokens[0] in SHELL_ENDS
                      or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])):
        tokens = tokens[1:]
    return tokens


def old_pytest_safe(args: list[str], cwd: Path, protected: set[str], project: Path) -> bool:
    """跑測試是安全的，除非把結果檔或暫存資料夾指到規格或關卡上。"""
    return not any(old_hits_for(v, cwd, protected, project) for v in option_values(args))


def old_spec_mutation_safe(args: list[str], cwd: Path, protected: set[str], project: Path) -> bool:
    """跑規格變異測試是安全的（只在 spec-mutants/ 底下的複本裡改），除非結果檔（--out）或專案資料夾指到規格或關卡上。
    --out X 和 --out=X 兩種寫法都要看；不是選項的字一律當成路徑檢查。"""
    values = [a.split("=", 1)[1] if a.startswith("-") else a for a in args if not a.startswith("-") or "=" in a]
    return not any(old_hits_for(v, cwd, protected, project) for v in values)


def old_report_safe(args: list[str], cwd: Path, protected: set[str], project: Path) -> bool:
    """跑中文報表是安全的（只讀結果檔），除非 --out 把報表寫到規格或關卡上。--out X 和 --out=X 兩種寫法都要看。"""
    outs = [a.split("=", 1)[1] for a in args if a.startswith("--out=")]
    outs += [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--out"]
    if args and args[-1] == "--out":
        return False
    return not any(old_hits_for(v, cwd, protected, project) for v in outs)


def old_read_only(tokens: list[str], cwd: Path = Path("."), protected: frozenset | set = frozenset(),
              project: Path = Path(".")) -> bool:
    """這一段確定不會改檔案嗎？不確定就回傳 False。"""
    tokens = old_command_part(tokens)
    if not tokens:
        return True
    if old_writes_somewhere(tokens):
        return False
    name = os.path.basename(tokens[0])
    args = tokens[1:]
    if name in OLD_READ_ONLY or name == "for" or tokens[0] in ("<", "<<", "<<<"):   # for 那一行只是列出要跑哪些
        return True
    if name in ("xargs", "parallel"):        # 看 xargs 實際要執行的指令：只是看就放行，會改檔案就不是
        inner = after_options(args, XARGS_OPTIONS_WITH_VALUE)
        if name == "parallel" and ":::" in inner:
            inner = inner[:inner.index(":::")]
        return old_read_only(inner, cwd, protected, project)
    if name == "pytest":
        return old_pytest_safe(args, cwd, protected, project)
    if name == "sed":
        return not any(a.startswith("-i") or a.startswith("--in-place") for a in args)
    if name == "find":
        return not any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf") for a in args)
    if name == "ruff":
        return bool(args) and args[0] == "check" and "--fix" not in args
    if name == "mutmut":
        return bool(args) and args[0] in ("run", "results", "show", "export-cicd-stats")
    if name in ("python", "python3"):
        rest = [a for a in args if a not in ("-B", "-I", "-u")]
        if rest[:2] == ["-m", "pytest"]:
            return old_pytest_safe(rest[2:], cwd, protected, project)
        if rest and norm(rest[0]).endswith("tools/spec_mutation.py"):
            return old_spec_mutation_safe(rest[1:], cwd, protected, project)
        if rest and norm(rest[0]).endswith("tools/report.py"):
            return old_report_safe(rest[1:], cwd, protected, project)
        return bool(rest) and norm(rest[0]).endswith("tools/eol_check.py")     # 換行檢查只讀不改
    if name == "uv":
        if not args or args[0] != "run":
            return False
        i, inner = 1, cwd
        while i < len(args) and args[i].startswith("-"):
            if args[i] in ("--directory", "--project") and i + 1 < len(args):
                inner = cwd / args[i + 1]
            i += 2 if args[i] in OLD_UV_OPTIONS_WITH_VALUE else 1
        return old_read_only(args[i:], inner, protected, project) if i < len(args) else False
    if name == "git":
        sub, rest = git_parts(tokens)
        if sub in OLD_GIT_SAFE:
            return True
        if sub in ("switch", "checkout"):    # 只有「開新分支」：git switch -c 名稱 / git checkout -b 名稱
            return len(rest) == 2 and rest[0] in ("-c", "-C", "-b", "-B", "--create")
        if sub == "branch":
            return not any(a in ("-d", "-D", "-m", "-M", "--delete", "--move") for a in rest)
        return False
    return False


def old_hits_for(word: str, cwd: Path, protected: set[str], project: Path) -> list[str]:
    """指令裡的一個字會碰到哪些規格或關卡檔案（萬用字元、變數、拆開的檔名都算進去）。"""
    if not word or word == "/dev/null":
        return []
    word = expand_known(word, cwd)
    special = re.search(r"[$`{]", word)
    if special:                              # 有變數、看不出完整檔名：看它寫出的資料夾裡有沒有規格或關卡
        prefix = word[:special.start()]
        if "/" not in prefix:                # 只有 "$f"：看不出在哪個資料夾，交給「列出檔名的那一段」判斷
            return []
        folder = relative(cwd / prefix.rsplit("/", 1)[0], project)
        return sorted(p for p in protected if folder is not None and posix_parent(p).lower() == folder.lower())
    if any(ch in word for ch in "*?["):
        found = []
        for match in glob.glob(str(cwd / word), recursive=True):
            rel = relative(Path(match), project)
            if rel is not None:
                found += covers(rel, protected)
            elif contains_project(Path(match), project):   # 例如 /* 或 ../../* 包住了整個專案
                found += sorted(protected)
        return sorted(set(found))
    target = cwd / word
    rel = relative(target, project)
    if rel is None:                          # 在專案外面：只有專案的上層資料夾才會動到規格或關卡
        return sorted(protected) if contains_project(target, project) else []
    # 不要求檔案存在：大小寫不同的寫法在分大小寫的電腦上找不到，在 Windows、macOS 上卻是同一個檔案
    return covers(rel, protected)


def old_hits_in_code(code: str, cwd: Path, protected: set[str], project: Path) -> list[str]:
    """寫在指令裡的一小段程式（python -c "…"）提到的路徑；檔名可能被拆開，所以只要資料夾裡有規格或關卡就算。"""
    found = []
    for word in PATH_IN_CODE.findall(code):
        if not word.strip("/"):              # 程式裡單獨的 / 多半是除號，不是根目錄
            continue
        hits = old_hits_for(word, cwd, protected, project)
        if not hits and not (cwd / word).exists():
            folder = relative((cwd / word).parent, project)
            hits = [p for p in protected
                    if folder is not None and posix_parent(p).lower() == folder.lower()]
        found += hits
    return found


def old_find_hits(args: list[str], cwd: Path, protected: set[str], project: Path) -> list[str]:
    """find 會找到哪些規格或關卡：有 -name 篩選時，只算名稱對得上的（例如 -name '*.pyc' 碰不到規格）。"""
    roots = []
    for arg in args:
        if arg.startswith("-") or arg in ("(", "!"):
            break
        roots.append(arg)
    found = [h for root in roots or ["."] for h in old_hits_for(root, cwd, protected, project)]
    names = [(args[i + 1], args[i] == "-iname") for i, a in enumerate(args[:-1]) if a in ("-name", "-iname")]
    if names:
        def matches(path: str) -> bool:
            return any(fnmatch.fnmatchcase(part.lower() if nocase else part, pattern.lower() if nocase else pattern)
                       for part in path.split("/") for pattern, nocase in names)
        found = [h for h in found if matches(h)]
    return found


def old_listed(tokens: list[str], cwd: Path, protected: set[str], project: Path) -> list[str]:
    """「列出檔名」的指令（ls、find、git ls-files、printf、grep -l、for … in）列到哪些規格或關卡。"""
    tokens = old_command_part(tokens)
    if not tokens:
        return []
    name, args = os.path.basename(tokens[0]), tokens[1:]
    words = [a for a in args if not a.startswith("-")]
    if name == "find":
        return old_find_hits(args, cwd, protected, project)
    if name in ("ls", "tree", "dir"):
        words = words or ["."]
    elif name == "for":
        words = args[args.index("in") + 1:] if "in" in args else []
    elif name in ("grep", "egrep", "fgrep", "rg"):
        if not any(a in ("-e", "-f") or a.startswith("--regexp") for a in args):
            words = words[1:]               # 第一個是要找的字，不是檔名
        recursive = name == "rg" or any(re.match(r"^-[a-zA-Z]*[rR]", a) or a == "--recursive" for a in args)
        words = words or (["."] if recursive else [])
    elif name == "git" and git_parts(tokens)[0] in ("ls-files", "ls-tree", "grep"):
        sub, rest = git_parts(tokens)
        words = [a for a in rest if not a.startswith("-")]
        if sub == "ls-tree" and words:
            words = words[1:]
        words = words or (["."] if sub == "ls-files" else [])
    elif name not in ("printf", "echo"):
        return []
    return [h for w in words for h in old_hits_for(w, cwd, protected, project)]


def old_hits_in_segment(tokens: list[str], cwd: Path, protected: set[str], project: Path) -> list[str]:
    tokens = old_command_part(tokens)
    if tokens and os.path.basename(tokens[0]) == "find":
        return old_find_hits(tokens[1:], cwd, protected, project)
    found = []
    name = os.path.basename(tokens[0]).lower() if tokens else ""
    for i, token in enumerate(tokens[1:], start=1):
        if OLD_INLINE_CODE.get(name) == tokens[i - 1]:
            found += old_hits_in_code(token, cwd, protected, project)
        elif token.startswith("-"):
            found += [h for v in option_values([token]) for h in old_hits_for(v, cwd, protected, project)]
        else:
            found += old_hits_for(token.split("=", 1)[1] if re.match(r"^[A-Za-z_]\w*=", token) else token,
                              cwd, protected, project)
    return found


def old_asks(cmd: str, shell: str, cwd: Path, scope: Scope) -> bool:
    """舊守門員會不會問人。測試鎖也用同一套（把 tests/ 當成要保護的檔案），另外加上舊測試鎖擋下的條件。"""
    gates, files, project = scope.guards_gates(), scope.files, scope.project
    mentions = scope.mention.search(norm(cmd)) or (gates and OLD_MENTION.search(norm(cmd)))
    if scope.looks("tests/x") and (OLD_WRITE_OP.search(cmd) and mentions or any(
            scope.mention.search(" " + t) or touch(t, cwd, scope) == BLOCK for t in OLD_REDIRECT.findall(cmd))):
        return True
    parts = None if shell == "PowerShell" else old_segments(cmd)
    if parts is None:                        # PowerShell 或切不開的指令：提到規格或關卡就問
        return bool(mentions)
    here, unsafe, hits, places = cwd, False, [], []
    for part in parts:
        places.append(here)
        if gates and program(part[0]) == "git" and git_is_dangerous(part, here):
            return True
        if old_read_only(part, here, files, project):
            if part[0] == "cd" and len(part) > 1:
                here = here / part[1]
            continue
        unsafe = True
        hits += old_hits_in_segment(part, here, files, project)
    chained = re.search(r"\||\$\(|`|<\(", cmd) or any(old_command_part(p)[:1] == ["for"] for p in parts)
    if unsafe and chained:
        hits += [h for part, place in zip(parts, places, strict=True) for h in old_listed(part, place, files, project)]
    scope.hits += hits
    return bool(hits or (mentions and (unsafe or "$(" in cmd or "`" in cmd)))


# ---- 測試（tests/）：守門員和測試鎖都用這一份 ----

# 指令裡提到 tests 資料夾（tests/x、tests\x，或單獨的 tests）
TESTS = re.compile(r"(^|[^\w.-])tests([/\\]|\s|$|[\"'])")


def tests_scope(project: Path) -> Scope:
    files = {p.relative_to(project).as_posix() for p in (project / "tests").rglob("*")
             if p.is_file() and "__pycache__" not in p.parts}
    return Scope(project, files, lambda p: p.lower().startswith("tests/"), TESTS)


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
KEYWORD = re.compile("|".join((AGREE, RESTORE, UNLOCK_TESTS)))
# 貼上的內容不算使用者自己打的字
PASTED = re.compile(r"<pasted_content\b[^>]*>.*?(</pasted_content\b[^>]*>|\Z)", re.S)
# 「#解鎖測試 檔名 #還原關卡」：中間只有檔名、後面沒有別的字，另一個關鍵字才算；夾在句子裡的不算
GAP = r"[\s,，、。；;]"
TEST_NAME = r"[「『'\"`]*(?:(?:\./)?tests[/\\][^\s,，、。；;#]+|[A-Za-z_][^\s/\\,，、。；;#]*)\.[A-Za-z0-9]+[」』'\"`]*"
NAMES_THEN_KEYWORD = re.compile(
    rf"((?:(?:{TEST_NAME}|和|與|及|跟){GAP}+)+)((?:(?:{AGREE}|{RESTORE}){GAP}*)+)")


def keywords(prompt: str) -> tuple[set[str], str]:
    """使用者自己打在訊息最開頭的關鍵字（可以連續打幾個），和後面剩下的字。貼上的、句子中間提到的都不算。"""
    text, found = PASTED.sub("\n", prompt).lstrip(), set()       # 換成換行：不可以讓前後的字接成關鍵字
    while True:
        word = next((k for k in (AGREE, RESTORE, UNLOCK_TESTS) if text.startswith(k)), None)
        after = text[len(word):] if word else ""
        if word is None or (word != UNLOCK_TESTS and re.match(r"[\w？?]", after)):     # 「#同意關卡嗎？」不算同意
            behind = NAMES_THEN_KEYWORD.fullmatch(text) if UNLOCK_TESTS in found else None
            return (found | set(KEYWORD.findall(behind[2])), behind[1]) if behind else (found, text)
        found.add(word)
        text = after.lstrip(" \t\r\n，,。、；;")


# ---- 回答 Claude Code ----

def pre(level: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": level,
                                   "permissionDecisionReason": reason}}


def tell(event: str, message: str, context: str) -> dict:
    return {"systemMessage": message, "hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}
