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
# 後面接著一小段程式的選項：python -c、node -e、perl -ne……
PYTHON_CODE = re.compile(r"^-[A-Za-z]*c$")
OTHER_CODE = re.compile(r"^(-[A-Za-z0-9]*[eEp]|--eval|--print)$")
INTERPRETER_OPTIONS_WITH_VALUE = {"-X", "-W", "-r", "--require"}
# 直接改檔案的選項（-i 可以和其他選項黏在一起：sed -Ei、perl -0pi）
SED_IN_PLACE = re.compile(r"^(-[nErsuz]*i|--in-place)")
PERL_IN_PLACE = re.compile(r"^-[0-9acdlnpstTuUvwWX]*i")
SED_WRITES = re.compile(r"(?:^|[\s;{}!$\d]|/[gpiIeEmM\d]*)[wW]\s+([^\s;}]+)")          # sed 的 w 檔名
SED_RUNS = re.compile(r"/[gpiImM\d]*e\s*(?:$|[;}\n])|^\s*e\s")                          # sed 的 e：執行指令
AWK_WRITES = re.compile(r">(?!=?\s*\d)|system|\|\s*[\"&]|\"\s*\|")
VERSION_OPTIONS = {"--version", "-V", "--help", "-h"}          # 沒有 -v：很多程式的 -v 是「顯示詳細結果」
HAS_VERSION = {"claude", "uv", "uvx", "npm", "npx", "git", "gh", "gitleaks", "ruff", "pytest", "pnpm", "yarn"}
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
            "fetch", "remote", "shortlog", "describe", "check-ignore", "check-attr", "merge-base", "cat-file",
            "rev-list", "ls-remote", "for-each-ref", "name-rev", "version"}
GIT_BRANCH_LOOK = {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--list", "--show-current"}
# 平常會用、不會自己指定要改哪個檔案的 git 指令；其他的（別名、少見的指令）提到關卡就問人
GIT_USUAL = {"push", "pull", "merge", "branch", "tag", "switch", "rebase", "worktree", "config", "init", "clone",
             "stash", "reset", "checkout", "format-patch", "archive"}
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
OPEN_UNSURE = re.compile(r"\bopen\((?:[^(),]|\([^()]*\))*,(?!\s*(?:encoding|errors|newline|buffering|mode|['\"]))")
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
    sender: bool = False                     # AI 想替使用者送出關鍵字，或用指令另開一個 Claude 對話
    unsure: bool = False                     # 檔名從上一個指令接過來，交給不認得的程式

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
    return unmask(args), unmask(outs), unmask(ins)


def command_part(tokens: list[str]) -> list[str]:
    """拿掉開頭的環境變數（X=1）和迴圈、條件的骨架字（do、done、while……），留下實際執行的指令。"""
    while tokens and (tokens[0] in SHELL_WORDS or tokens[0] in SHELL_ENDS
                      or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])):
        tokens = tokens[1:]
    if len(tokens) > 2 and tokens[0] == "timeout":
        return command_part(tokens[2:])
    return tokens


# 這些環境變數的內容會被當成程式執行：GIT_PAGER='rm 檔名' git log 真的會執行 rm
RUNS_PROGRAM = re.compile(
    r"^(GIT_(EXTERNAL_DIFF|PAGER|EDITOR|SEQUENCE_EDITOR|SSH|SSH_COMMAND|ASKPASS|PROXY_COMMAND|EXEC_PATH|CONFIG\w*)|"
    r"(GH_|MAN)?PAGER|(GH_)?(EDITOR|BROWSER)|VISUAL|SSH_ASKPASS|LESSOPEN|LESSCLOSE|BASH_ENV|ENV|PROMPT_COMMAND|"
    r"LD_PRELOAD)$")
# PowerShell 的「| % 名稱」：只是讀出這些資料；其他名稱（Delete、MoveTo……）可能是動作
PROPERTIES = set("""name fullname basename extension directory directoryname length count line linenumber path
    filename pattern matches value key id mode lastwritetime creationtime exists parent root tostring trim split
    tolower toupper replace substring""".split())


def variables(part: list[str]) -> list[tuple[str, str]]:
    """指令前面、export、env 或 PowerShell 的 $env: 設定的環境變數：（名稱, 內容）。"""
    words, found = unmask(part), []
    given = re.match(r"^\$env:(\w+)\s*=\s*(.*)$", " ".join(words), re.S | re.I)
    if given:
        return [(given.group(1).upper(), given.group(2))]
    for word in words:
        pair = re.match(r"^([A-Za-z_]\w*)=(.*)$", word, re.S)
        if pair:
            found.append((pair.group(1), pair.group(2)))
        elif word not in SHELL_WORDS | SHELL_ENDS | {"export", "declare"} and not word.startswith("-"):
            break
    return found


def runs_program(name: str, value: str) -> bool:
    """這個環境變數會叫別的程式執行嗎？內容是空的、數字，或只是查看的程式（cat、less）不算。"""
    return bool(RUNS_PROGRAM.match(name)) and not (
        not value or value.isdigit() or value.lower() in NOWHERE or only_looks(value, "Bash"))


# 提到關卡時，只有這裡列出的選項算「確定只是查看」；沒列到的一律問人，所以新的寫法不用一個一個補。
# 程式 → （單獨的字母, 後面要接內容的字母, 完整的名稱）。會執行別的程式或寫檔的選項故意不列，例如 git grep -O、rg --pre
READ_OPTIONS = {name: (flags, valued, set(words.split())) for names, flags, valued, words in [
    ("cat head tail less more nl wc tac rev cut tr uniq paste column comm cmp diff file stat ls dir tree md5sum "
     "sha1sum sha256sum realpath basename dirname which type uname whoami hostname xxd od jq date mkdir md pwd cygpath",
     "aAbBdDeEFghHiIklLmMNpPqQrRsStTuUvVwWxXyzZ1", "ncfd", """lines bytes count number help version color colour all
     almost-all human-readable time-style sort reverse recursive directory classify full-time follow words chars
     max-line-length check status quiet silent brief unified side-by-side width ignore-case ignore-all-space
     ignore-space-change ignore-blank-lines strip-trailing-cr text label exclude new-file no-dereference dereference
     delimiter fields characters complement only-delimited output-delimiter repeated unique delete squeeze-repeats
     format printf null zero-terminated group-directories-first relative-to canonicalize-existing raw-output
     compact-output arg argjson slurp null-input tab indent exit-status join-output date utc iso-8601 mime-type table
     parents mode show-all show-ends show-tabs"""),
    ("grep egrep fgrep rg", "abcEFGhHiIlLnNopPqrRsSTuUvVwxyzZ0", "eABCmfgtTdDMj", """include exclude exclude-dir
     exclude-from color colour count ignore-case line-number no-line-number files-with-matches files-without-match
     only-matching quiet silent recursive regexp file fixed-strings extended-regexp perl-regexp word-regexp
     line-regexp invert-match no-filename with-filename no-messages max-count context after-context before-context
     text binary-files null glob iglob type type-not hidden no-ignore files heading no-heading multiline
     multiline-dotall pcre2 replace smart-case case-sensitive sort max-depth max-columns json stats follow vimgrep
     column trim help version"""),
    ("sort", "bcCdfghiMmnrRsuVz", "kotST", """output key field-separator unique reverse numeric-sort
     general-numeric-sort human-numeric-sort version-sort ignore-case check stable zero-terminated random-sort
     month-sort"""),
    ("sed", "nErsuz", "el", "expression quiet silent regexp-extended separate null-data posix debug help version"),
    ("awk gawk", "", "Fv", "field-separator assign version help"),
    ("cp mv", "abdfiHLnpPrRTuvx", "tS", """archive recursive force interactive no-clobber preserve no-preserve parents
     update verbose target-directory no-target-directory backup suffix dereference no-dereference one-file-system
     strip-trailing-slashes help version"""),
    ("rsync", "avzrnhtplgoDuPcmqRHAXxi", "", """archive verbose dry-run delete exclude include progress stats checksum
     recursive update human-readable itemize-changes help version"""),
    ("xargs", "0rtpx", "InPLdEsaj", """null no-run-if-empty verbose arg-file delimiter max-args max-procs replace
     max-lines eof jobs"""),
    ("uv", "qvnU", "p", """group directory project with python extra package only-group with-requirements from
     no-group no-sync no-project isolated quiet verbose locked frozen all-groups all-extras no-dev dev only-dev exact
     offline no-cache no-progress no-config active version help"""),
    ("git-global", "pPv", "Cc", """no-pager paginate git-dir work-tree no-optional-locks literal-pathspecs version
     help"""),
    ("git", "abBcCdDEfFGhiIlLMnNpPqrRsStTuUvwWzZ01", "emAFGLS", """stat shortstat numstat name-only name-status
     oneline graph decorate no-decorate all branches tags remotes format pretty abbrev abbrev-commit no-abbrev-commit
     patch no-patch patch-with-stat raw color no-color word-diff word-diff-regex color-words color-moved cached staged
     unified function-context ignore-all-space ignore-space-change ignore-space-at-eol ignore-blank-lines
     ignore-cr-at-eol diff-algorithm diff-filter find-renames find-copies no-renames exit-code quiet check full-index
     binary text relative no-relative merge-base no-index no-ext-diff no-textconv textconv first-parent merges
     no-merges reverse follow since until after before author committer grep all-match invert-grep max-count skip date
     date-order author-date-order topo-order left-right left-only right-only cherry-pick cherry-mark boundary
     show-signature walk-reflogs reflog not glob porcelain short long branch show-stash untracked-files ignored
     ahead-behind no-ahead-behind renames others modified deleted exclude exclude-standard exclude-from stage
     error-unmatch full-name full-tree recurse-submodules name-object count line-number files-with-matches
     files-without-match ignore-case word-regexp invert-match extended-regexp basic-regexp fixed-strings perl-regexp
     only-matching heading break show-function context after-context before-context and or max-depth untracked
     no-recursive recursive verify show-toplevel git-dir git-common-dir show-prefix abbrev-ref is-ancestor batch sort
     contains no-contains merged no-merged show-current list heads get-url dirty match exact-match verbose message
     file amend no-edit allow-empty all-files update intent-to-add force dry-run signoff author-date only include
     cleanup fixup squash reset-author no-verify prune depth tags no-tags jobs set-upstream set-upstream-to
     unset-upstream force-with-lease delete move copy ff ff-only no-ff abort continue skip-current onto autostash
     no-autostash rebase no-rebase root create force-create orphan track no-track detach guess no-guess
     discard-changes merge conflict ours theirs hard soft keep annotate get get-all get-regexp show-origin show-scope
     global local system unset unset-all add name-only null path include-untracked no-commit commit log no-log no-stat
     single-branch no-checkout lock reason help version source refs prefix remote push fetch"""),
    ("gh", "adfhilqstw", "tbBHFRLSNmcjoXPrpuneJD", """title body body-file base head draft fill fill-first
     fill-verbose label assignee reviewer milestone project json jq web comments limit state author search repo watch
     required interval fail-fast name-only patch color log log-failed exit-status job verbose workflow branch event
     commit user status created failed name dir pattern squash merge rebase delete-branch auto admin subject
     match-head-commit add-label remove-label add-reviewer remove-reviewer method field raw-field header input
     paginate slurp silent include cache comment approve request-changes attempt all public private source remote push
     visibility description order sort reason notes-file target latest prerelease help version"""),
    (" ".join(CHECKERS), "aAdfhilLqrRsSvVxXwCB", "knmcotWpje", """cov cov-report cov-branch no-cov cov-config
     cov-fail-under cucumberjson junitxml tb maxfail lf ff last-failed failed-first collect-only durations import-mode
     strict-markers strict-config no-header no-summary capture showlocals verbose quiet basetemp rootdir deselect
     ignore ignore-glob setup-show exitfirst stepwise disable-warnings color cache-clear fix write apply apply-unsafe
     fix-only autofix unsafe unsafe-fixes check diff select extend-select extend-ignore output-format output-file
     output out json-output line-length target-version preview show-files show-settings no-cache config exclude
     extend-exclude statistics watch exit-zero stdin-filename redact no-banner log-opts report-format report-path
     source baseline-path log-level exit-code no-git staged format msg-template min-severity min-confidence persona
     offline no-online-audits severity severity-level confidence-level recursive requirement no-deps disable-pip
     strict ignore-vuln metrics json error timeout jobs max-children include omit branch show-missing skip-covered
     fail-under html xml no-emit noEmit pretty version help"""),
] for name in names.split()}
# 參數只是文字的指令：-什麼都不會變成選項
TEXT_ONLY = set("""echo printf test [ [[ true false : cd pushd popd read export unset set seq sleep for select break
    continue return shift exit wait write-output write-host""".split())
POWERSHELL_LOOK = {n for n in LOOK if "-" in n} | {"gc", "sls", "gci", "gi", "ft", "fl", "where", "?", "%", "foreach",
                                                   "copy-item", "cpi", "copy", "move-item", "mi", "move"}
POWERSHELL_OPTIONS = set("""path literalpath raw encoding totalcount tail head first last skip wait readcount
    delimiter recurse filter include exclude depth name file directory hidden force pattern simplematch casesensitive
    context allmatches list notmatch quiet property expandproperty unique index descending ascending line word
    character sum average maximum minimum inputobject membername autosize wrap groupby hidetableheaders width compress
    asarray ashashtable header algorithm referenceobject differenceobject includeequal excludedifferent passthru
    syncwindow leaf parent extension leafbase childpath resolve pathtype erroraction outvariable ea format uformat
    date seconds milliseconds id all syntax destination container confirm whatif erroractionpreference like notlike
    match eq ne gt lt ge le in notin contains notcontains is isnot not and or replace split join f ceq cne clike
    cmatch creplace imatch ireplace isplit csplit stream""".split())
GH_USUAL = set("""pr issue run repo api release auth workflow search label browse status secret variable gist ruleset
    cache project org""".split())
FIND_OPTIONS = set("""name iname path ipath wholename regex iregex type maxdepth mindepth newer mtime mmin ctime cmin
    atime amin size empty perm user group print print0 printf ls quit prune not o or a and true false follow depth
    xdev mount regextype readable writable executable samefile links inum delete fprint fprintf fls exec execdir ok
    okdir L H P""".split())
# PowerShell 檔案或文字後面接的動作（.Split(…)），確定只是讀取或計算的
READ_METHODS = PROPERTIES | set("""foreach where startswith endswith contains indexof lastindexof trimstart trimend
    insert remove padleft padright gettype equals tochararray getenumerator adddays tolocaltime touniversaltime match
    join format compareto readtoend readline close dispose add toarray""".split())


def unlisted(name: str, words: list[str]) -> bool:
    """有沒有名單上沒有的選項。"""
    flags, valued, long = READ_OPTIONS.get(name, ("", "", set()))
    i = 0
    while i < len(words):
        word, bare = words[i], words[i].lstrip("-")
        i += 1
        if word == "--":
            return False
        if not word.startswith("-") or not bare or bare[0].isdigit():
            continue
        plain = re.split(r"[=:]", bare)[0].lower()
        if name in POWERSHELL_LOOK:          # PowerShell 的選項可以只寫開頭幾個字
            if not any(known.startswith(plain) for known in POWERSHELL_OPTIONS):
                return True
        elif word.startswith("--"):
            if bare.split("=", 1)[0] not in long:
                return True
        elif not (len(plain) > 3 and plain in POWERSHELL_OPTIONS and not name.startswith("git")):
            for at, letter in enumerate(bare):
                if letter in valued:         # 後面整段都是它的內容；沒有接著寫，就是下一個字
                    i += at == len(bare) - 1
                    break
                if letter not in flags and not letter.isdigit():
                    return True
    return False


def not_surely_reading(args: list[str]) -> bool:
    """平常只是查看或複製的指令，用了名單上沒有的選項或動作。其他程式不在這裡判斷。"""
    if not args or version_only(program(args[0]), args[1:]):
        return False
    name, rest = program(args[0]), args[1:]
    if name in ("uv", "uvx", "xargs"):       # 前面是它自己的選項，後面是真正執行的指令
        after = after_options(rest, XARGS_OPTIONS_WITH_VALUE if name == "xargs" else UV_OPTIONS_WITH_VALUE)
        own = rest[:len(rest) - len(after)]
        if name == "uv":
            inner = after_options(after[1:], UV_OPTIONS_WITH_VALUE) if after[:1] == ["run"] else []
            own += after[1:len(after) - len(inner)] if after[:1] == ["run"] else []
            after = inner
        return unlisted("xargs" if name == "xargs" else "uv", own) or not_surely_reading(after)
    if INTERPRETER.match(name) and rest[:1] == ["-m"]:
        return not_surely_reading(rest[1:])
    if name == "git":
        sub, more = git_parts(args)
        own = args[1:len(args) - len(more) - bool(sub)]
        if sub == "ls-files":                # -o 在這裡是列出還沒提交的檔案；在其他指令是寫檔
            more = [a if a.startswith("--") else a.replace("o", "") if a.startswith("-") else a for a in more]
        return unlisted("git-global", own) or (
            sub in GIT_LOOK | GIT_USUAL and unlisted("git", more))
    if name == "gh":
        return bool(rest) and (rest[0] not in GH_USUAL or unlisted("gh", rest))
    if name == "find":
        own, inner = [], None
        for arg in rest:                     # -exec 到 ; 或 + 之間，是另外要執行的指令
            if inner is None:
                own.append(arg)
                inner = [] if arg in ("-exec", "-execdir", "-ok", "-okdir") else None
            elif arg not in (";", "+"):
                inner.append(arg)
            elif not_surely_reading(inner):
                return True
            else:
                inner = None
        return any(a.startswith("-") and not a[1:2].isdigit() and a[1:] not in FIND_OPTIONS for a in own) or (
            not_surely_reading(inner or []))
    if name in ("%", "foreach-object", "foreach"):      # 「| % Delete」：直接叫每個檔案做一個動作
        words = [a for a in rest if not a.startswith("-") and not a.isdigit()]
        if words and words[0].lower() not in PROPERTIES:
            return True
    if name == "sed":                        # -i 直接改檔案，另外判斷
        rest = [a for a in rest if not SED_IN_PLACE.match(a)]
    return name not in TEXT_ONLY and (name in READ_OPTIONS or name in LOOK | POWERSHELL_LOOK) and unlisted(name, rest)


def strange_method(text: str) -> bool:
    """PowerShell 檔案自己的動作：(Get-Item 檔案).Delete()、.ForEach('Delete')。只認得讀取和計算的。"""
    if re.search(r"\.(delete|moveto|copyto|appendtext|createtext|openwrite|create|open)\(", text, re.I):
        return True
    each = re.findall(r"\.foreach\(\s*([^\s;),]+)", text, re.I)
    calls = re.findall(r"\.\s*(''|[$\w]+)\s*\(", LITERAL.sub("''", text))
    return any(e.strip("'\"").lower() not in PROPERTIES for e in each) or any(
        c.lower() not in READ_METHODS for c in calls)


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


def git_settings(tokens: list[str]) -> list[str]:
    """git -c 名稱=值 的設定：可以叫 git 執行別的程式（別名、分頁程式）。只調整顯示方式的不算。"""
    options = tokens[1:len(tokens) - len(git_parts(tokens)[1])]
    return [options[i + 1] for i, a in enumerate(options[:-1])
            if a == "-c" and not options[i + 1].startswith(("core.quotepath=", "color."))]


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
    if name == "ln" and words:               # 幫檔案取第二個名字：之後改新名字，原本的檔案也會變
        level = min(ASK, written(words, cwd, scope))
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


def judge_code(code: str, cwd: Path, scope: Scope, given: list[str], name: str) -> int:
    """寫在指令裡的一小段程式（python -c "…"、python - <<EOF）：提到要保護的檔案、又有會改檔案的寫法就擋；
    不能確定只是讀取就問人。given 是接在程式後面的字（檔名可能從那裡傳進去）。"""
    mentions = bool(scope.mention.search(norm(code)))
    for word in given:
        if not word.startswith("-") and (touch(word, cwd, scope) in (ASK, BLOCK) or scope.mention.search(norm(word))):
            mentions = True
    for word in PATH_IN_CODE.findall(code) + re.findall(r"['\"]([\w.-]+)['\"]", code):
        if word.strip("/.") and touch(word, cwd, scope) == BLOCK:     # 程式裡單獨的 / 多半是除號，不是根目錄
            mentions = True
    if not mentions:
        return OK
    if CODE_WRITES.search(code):
        return BLOCK
    unsure = name in ("perl", "ruby") or OPEN_UNSURE.search(code) or strange_calls(code, READ_CALLS)
    return ASK if unsure else OK


def unknown(tokens: list[str], cwd: Path, scope: Scope) -> int:
    """不認得的程式：指令裡提到要保護的檔案就問人。"""
    if scope.guards_gates() and any(program(t) == "claude" for t in tokens if t):
        scope.sender = True
        return BLOCK
    level = ASK if tokens and scope.mention.search(norm(tokens[0])) else OK
    for word in [t for t in tokens[1:] if not t.startswith("-")] + option_values(tokens):
        if touch(word, cwd, scope) in (ASK, BLOCK) or scope.mention.search(norm(word)):
            level = ASK
    return level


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
    level = max([touch(s, cwd, scope) for s in saved], default=OK)
    return max(level, unknown(["", *[w for w in words if "://" not in w], *[a for a in rest if "=" in a[:30]
                                                                          and a.startswith("--")]], cwd, scope))


def version_only(name: str, rest: list[str]) -> bool:
    """整個指令只有「程式＋一個看版本或看說明的選項」（claude --version）。多了別的就照一般規則判斷：
    python "-c程式" -h 會真的執行那段程式。例外只有兩種完整的寫法：py -3.12 --version 和 node -v。"""
    if name == "py" and len(rest) == 2 and re.fullmatch(r"-\d+(\.\d+)?", rest[0]) and rest[1] == "--version":
        return True
    if name == "node" and rest == ["-v"]:
        return True
    return len(rest) == 1 and rest[0] in VERSION_OPTIONS and (name in HAS_VERSION or bool(INTERPRETER.match(name)))


def awk_reads(rest: list[str]) -> bool:
    return not any(a.startswith(("-i", "-f", "--include", "--file")) or AWK_WRITES.search(a) for a in rest)


def gh_api_reads(rest: list[str]) -> bool:
    """gh api 只是查詢（沒有指定別的動作、沒有送出內容）。"""
    return not any(re.match(r"^(-X|--method|-f|-F|--field|--raw-field|--input)", a) for a in rest)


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
    level = max(level, unknown(["", *git_settings(tokens)], cwd, scope))
    if sub == "config" and len([a for a in args if not a.startswith("-")]) > 1:      # 存下設定，裡面可以放指令
        level = max(level, unknown(args, cwd, scope))
    if sub in ("rm", "mv"):
        return written(args, cwd, scope)
    if not git_is_dangerous(tokens, cwd):
        return level if sub in GIT_LOOK | GIT_USUAL or not sub else max(level, unknown(args, cwd, scope))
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
    if version_only(name, rest):
        return OK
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
    if name in LOOK or name in ("mkdir", "md"):
        return OK
    if name == "git":
        return judge_git(args, cwd, scope)
    if name == "gh":
        changes = GH_LOCAL & set(rest[:3]) or (rest[:1] == ["api"] and not gh_api_reads(rest))
        return unknown(args, cwd, scope) if changes else OK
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
    if name == "sed":
        return unknown(args, cwd, scope) if any(SED_RUNS.search(a) for a in rest) else OK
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
        if inner and not changes and not part_only_looks(inner):
            scope.unsure = True              # 不認得的程式：前面列出過要保護的檔案，就問人
        return max(level, LOOSE) if changes and not reads else level
    if name in WRITERS:
        return written(rest, cwd, scope)
    if name in COPIERS:
        return copied(name, rest, cwd, scope)
    if name == "sort" or (name in ("awk", "gawk") and awk_reads(rest)):
        return OK
    return unknown(args, cwd, scope)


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
        if rest[i] == "-m" and i + 1 < len(rest):
            if any(runs_hook(a, cwd, scope) for a in rest):
                return BLOCK
            return judge_program(rest[i + 1:], cwd, scope, bodies, ins)
        if code_option.match(rest[i]) and i + 1 < len(rest):
            return judge_code(rest[i + 1], cwd, scope, rest[i + 2:], name)
        i += 2 if rest[i] in INTERPRETER_OPTIONS_WITH_VALUE else 1
    script = rest[i] if i < len(rest) else "-"
    if script == "-":
        return max(judge_code(d, cwd, scope, rest[i + 1:], name) for d in data) if data else LOOSE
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
    pieces = split(text)
    if pieces is None or depth > 5:          # 切不開：提到要保護的檔案，有會改檔案的字就擋、沒有就問
        if not scope.mention.search(norm(cmd)):
            return OK
        return BLOCK if WRITE_WORDS.search(cmd) else ASK
    known = simple_variables([part for _, part in pieces if part])
    # spots：現在可能在哪些資料夾（cd 可能失敗、也可能只在括號或管線裡有效，不確定就兩邊都看）
    spots, lost, level, listing, outer, made, backup = [cwd], False, OK, False, [], set(), []
    seen: list[tuple[list[str], list[Path]]] = []
    loops: set[str] = set()                  # 迴圈的變數：檔名一個一個放進來
    carrying = False                         # 前一段印出使用者的關鍵字，用 | 接給這一段
    exported = False                         # 檔名放進環境變數：後面的程式都讀得到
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
        if carrying and scope.guards_gates() and args and not (part_only_looks(part) or program(args[0]) in (
                WRITERS | {"python", "python3", "py", "node", "uv", "git", "gh"})):
            scope.sender = True
        carrying = carrying or any(KEYWORD.search(a) for a in args)
        now = BLOCK if scope.sender else OK
        for here in spots:
            now = max([now, *[touch(o, here, scope) for o in outs], judge_program(args, here, scope, bodies, ins)])
        for name, value in variables(part):
            if runs_program(name, value):    # 真的會執行：照指令檢查，看不出來也要問人
                now = max(now, judge_text(value, "Bash", spots[0], scope, depth + 1),
                          ASK if scope.guards_gates() else OK)
            elif scope.mention.search(norm(value)) and not part_only_looks(part):
                now = max(now, ASK)          # 檔名放在前面的設定裡，交給後面的程式
        if exported and args and not part_only_looks(part):
            now = max(now, ASK)
        exported = exported or (part[0] in ("export", "declare") or part[0].lower().startswith("$env:")) and any(
            scope.mention.search(norm(value)) for _, value in variables(part))
        if not_surely_reading(args):
            scope.unsure = True
            near = [touch(a, h, scope) for a in args[1:] if not a.startswith("-") for h in spots]
            now = max(now, ASK if scope.mention.search(norm(text)) or max(near, default=OK) >= ASK else OK)
        if lost and now == OK and (outs or (args and program(args[0]) in WRITERS | COPIERS)):
            now = LOOSE                      # 不知道現在在哪個資料夾
        level = max(level, now)
        if args and program(args[0]) in ("for", "foreach", "read"):
            if program(args[0]) == "read" or ("/" not in args and any([listed(part, h, scope) for h in spots])):
                loops |= {a.lstrip("$") for a in args[1:]}
        elif (args and not part_only_looks(part)
              and program(args[0]) not in WRITERS | COPIERS | {"mkdir", "md", "curl", "wget", "gh"}
              and any(v in loops for a in args for v in re.findall(r"\$\{?(\w+)", a))):
            scope.unsure = True              # 迴圈把檔名交給不認得的程式：列出過要保護的檔案，就問人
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
    if powershell and scope.mention.search(norm(text)) and strange_method(text):
        level = max(level, ASK)
    inner = substitutions(text) if not powershell else []
    inner += [s for body, runs in bodies if runs for s in substitutions(body)]
    for piece in inner:
        level = max(level, judge_text(piece, shell, cwd, scope, depth + 1))
    if level == LOOSE or (scope.unsure and level == OK):
        listing = any([listed(p, here, scope) for p, places in seen for here in places])
    if level == LOOSE:                       # 看不出改哪個檔案：指令裡提到，或前面列出過要保護的檔案，就擋
        return BLOCK if listing or scope.mention.search(norm(text)) else OK
    return ASK if listing and level == OK else level


def only_looks(cmd: str, shell: str) -> bool:
    """這個指令只是看檔案、跑測試、存進本機的提交？（關卡被改動、還沒有人同意時，只放行這些）"""
    text, bodies = flatten(cmd, shell == "PowerShell")
    parts = segments(text.replace("\\", "/") if shell == "PowerShell" else text)
    if parts is None or substitutions(text) or any(runs and substitutions(b) for b, runs in bodies):
        return False
    return all(part_only_looks(p) for p in parts)


def part_only_looks(part: list[str]) -> bool:
    args, outs, _ = redirects(command_part(part))
    if outs or not_surely_reading(args) or any(runs_program(*pair) for pair in variables(part)):
        return False
    if not args:
        return True
    name, rest = program(args[0]), args[1:]
    if version_only(name, rest):
        return True
    if in_place(name, rest) or also_writes(name, rest):
        return False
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
        if git_settings(args) or any(a.startswith("--output") for a in more):
            return False
        return sub in GIT_LOOK or (sub == "branch" and all(a in GIT_BRANCH_LOOK for a in more))
    if name == "gh":
        return len(rest) > 1 and (rest[1] in GH_LOOK or (rest[0] == "api" and gh_api_reads(rest)))
    if name in CHECKERS:
        return not FIX_OPTIONS & set(rest) and rest[:1] != ["format"]
    if name == "sed":
        return not any(SED_RUNS.search(a) for a in rest)
    if name in ("awk", "gawk"):
        return awk_reads(rest)
    if name == "find":
        return not any(a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")) for a in rest)
    if name == "xargs":
        return part_only_looks(after_options(rest, XARGS_OPTIONS_WITH_VALUE))
    return name in LOOK or name == "sort"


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


def keywords(prompt: str) -> tuple[set[str], str]:
    """使用者自己打在訊息最開頭的關鍵字（可以連續打幾個），和後面剩下的字。貼上的、句子中間提到的都不算。"""
    text, found = PASTED.sub("\n", prompt).lstrip(), set()       # 換成換行：不可以讓前後的字接成關鍵字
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
