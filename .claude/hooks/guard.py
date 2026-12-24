"""Claude Code 的守門員：AI 要動「規格」或「關卡」時，一定先停下來問人；動到了，事後也一定告訴人。

規格（*.feature、ux/ 底下的設計檔）是人寫的合約；關卡（CI 設定、覆蓋率門檻、測試設定、中文報表、CLAUDE.md、
這個守門員本身）是防止改 A 壞 B 的機制。AI 如果可以自己改這兩種檔案，就能「改測試讓測試通過」。

兩道防線：
- 事前（PreToolUse）：
  - 用檔案工具改到規格或關卡 → 跳視窗問人。
  - 指令只要提到規格或關卡，除非確定只是看檔案、跑測試、提交（白名單），一律跳視窗問人。
    能改檔案的指令寫法太多，用「哪些一定安全」來判斷，比列出「哪些會改檔案」可靠。
  - 沒寫出檔名，但會動到放著規格或關卡的資料夾（rm -rf specs、萬用字元、cd 進去再改、把檔名拆開寫），一樣先問人。
  - 一次改掉整個資料夾的 git 指令（reset --hard、stash、restore、revert……）不管有沒有提到檔名，都先問人。
  - 合併 PR 由人決定：AI 要合併，先問人。
  - 兩個動作之間規格或關卡被改了（背景指令、失敗的指令、人自己改的），下一個動作開始前先問人。
- 事後（PostToolUse）：每個動作做完，比對規格和關卡檔案的內容；有新增、修改、刪除，就提醒人、也告訴 AI。
  不管 AI 用什麼方法改（例如先寫一支程式再執行），都看得到。

守門員自己出狀況（看不懂收到的資料、程式出錯）時，一律當成「要問人」，不可以當作沒事放行；
連 Python 都跑不起來（例如沒裝 uv）時，由 settings.json 的指令以結束碼 2 擋下。
Claude Code 會把要執行的動作用 JSON 從標準輸入傳進來。
"""
import fnmatch
import glob
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

# ---- 哪些檔案是規格或關卡（路徑一律先轉小寫、反斜線換成 /）----
# 規格和設計：.feature、ux/ 底下的設計檔，
# 加上這個專案的設計文件（docs/UX設計.md、docs/網站規格.md、docs/ux/、docs/題庫.json）
SPEC = re.compile(
    r"(\.feature$|(^|/)ux/.+\.json$|(^|/)docs/(ux設計\.md$|網站規格\.md$|ux/|題庫\.json$))"
)
TEST_CONFIG = r"\.coveragerc|\.?pytest\.ini|setup\.cfg|tox\.ini|conftest\.py"
# 資安檢查的設定檔：提交前的檢查、整理結果的程式、各工具的排除設定
SECURITY_CONFIG = (r"\.githooks/|tools/security\.py$|security-accept\.toml$|\.gitleaks\.toml$|\.gitleaksignore$|"
                   r"\.semgrepignore$|zizmor\.ya?ml$")
GATES = re.compile(
    r"(^|/)(\.github/workflows/|\.claude/|pyproject\.toml$|tools/report\.py$|tools/spec_mutation\.py$|"
    r"tools/eol_check\.py$|claude\.md$|" + SECURITY_CONFIG + r"|(" + TEST_CONFIG + r")$)"
)
# 指令裡提到這些字，就當成「可能動到規格或關卡」
MENTION = re.compile(
    r"\.feature|ux/|\.github|\.claude|pyproject\.toml|report\.py|spec_mutation\.py|eol_check\.py|guard\.py|"
    r"settings(\.local)?\.json|claude\.md|"
    r"ux設計|網站規格|題庫\.json|\.githooks|security\.py|security-accept|\.gitleaks|\.semgrepignore|zizmor\.ya?ml|"
    + TEST_CONFIG
)

# ---- 確定只是看檔案、跑測試、提交的指令（白名單）----
READ_ONLY = {
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ls", "wc", "diff", "cmp", "stat",
    "file", "echo", "printf", "pwd", "which", "true", "test", "[", "uniq", "cut", "tr", "jq", "nl", "md5sum",
    "sha256sum", "realpath", "basename", "dirname", "tree", "cd", "read",
}
# 迴圈、條件的骨架字：本身不會改檔案，要看後面實際執行的指令
SHELL_WORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}
SHELL_ENDS = {"done", "fi", "esac", "}"}
XARGS_OPTIONS_WITH_VALUE = {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--arg-file", "--delimiter",
                            "--max-args", "--max-procs", "--replace", "--max-lines", "--eof", "-j", "--jobs"}
GIT_SAFE = {"status", "diff", "log", "show", "blame", "ls-files", "grep", "rev-parse", "add", "commit", "push",
            "fetch", "remote", "shortlog", "describe"}
GIT_DANGER = {"apply", "am", "clean", "restore", "stash", "reset", "checkout", "switch", "read-tree", "revert",
              "cherry-pick"}
GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--work-tree", "--git-dir", "--namespace", "--exec-path", "--config-env"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
UV_OPTIONS_WITH_VALUE = {"--group", "--directory", "--project", "--with", "--python", "-p", "--extra", "--package",
                         "--env-file", "--only-group"}
INLINE_CODE = {"python": "-c", "python3": "-c", "py": "-c", "node": "-e", "perl": "-e", "ruby": "-e", "bash": "-c",
               "sh": "-c", "zsh": "-c", "pwsh": "-Command", "powershell": "-Command"}
PATH_IN_CODE = re.compile(r"[^\s'\"`+,;:()\[\]{}<>|&=]*/[^\s'\"`+,;:()\[\]{}<>|&=]*")


def norm(path: str) -> str:
    return path.replace("\\", "/").lower()


def is_protected(path: str) -> bool:
    p = norm(path)
    return bool(SPEC.search(p) or GATES.search(p))


def reason_for(path: str) -> str | None:
    p = norm(path)
    if SPEC.search(p):
        return (f"AI 想修改規格或設計檔 {path}。規格和設計只能由你決定：請先看 AI 說明要改什麼、為什麼。"
                "如果只是為了讓測試通過而改規格，請拒絕。")
    if GATES.search(p):
        return (f"AI 想修改給 AI 的規則或自動檢查的設定 {path}（例如 CLAUDE.md、測試關卡、覆蓋率門檻、測試設定）。"
                "這會影響「改 A 壞 B」的防線，請確認 AI 的理由再同意。")
    return None


def segments(cmd: str) -> list[list[str]] | None:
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


def writes_somewhere(tokens: list[str]) -> bool:
    """有沒有把輸出導到檔案（導到 /dev/null 或 2>&1 不算）。"""
    for i, token in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token in REDIRECTS and nxt != "/dev/null":
            return True
        if token == ">&" and not nxt.isdigit():
            return True
    return False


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


def command_part(tokens: list[str]) -> list[str]:
    """拿掉開頭的環境變數（X=1）和迴圈、條件的骨架字（do、done、while……），留下實際執行的指令。"""
    while tokens and (tokens[0] in SHELL_WORDS or tokens[0] in SHELL_ENDS
                      or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])):
        tokens = tokens[1:]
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


def pytest_safe(args: list[str], cwd: Path, protected: set[str], project: Path) -> bool:
    """跑測試是安全的，除非把結果檔或暫存資料夾指到規格或關卡上。"""
    return not any(hits_for(v, cwd, protected, project) for v in option_values(args))


def spec_mutation_safe(args: list[str], cwd: Path, protected: set[str], project: Path) -> bool:
    """跑規格變異測試是安全的（只在 spec-mutants/ 底下的複本裡改），除非結果檔（--out）或專案資料夾指到規格或關卡上。
    --out X 和 --out=X 兩種寫法都要看；不是選項的字一律當成路徑檢查。"""
    values = [a.split("=", 1)[1] if a.startswith("-") else a for a in args if not a.startswith("-") or "=" in a]
    return not any(is_protected(v) or hits_for(v, cwd, protected, project) for v in values)


def report_safe(args: list[str], cwd: Path, protected: set[str], project: Path) -> bool:
    """跑中文報表是安全的（只讀結果檔），除非 --out 把報表寫到規格或關卡上。--out X 和 --out=X 兩種寫法都要看。"""
    outs = [a.split("=", 1)[1] for a in args if a.startswith("--out=")]
    outs += [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--out"]
    if args and args[-1] == "--out":
        return False
    return not any(is_protected(v) or hits_for(v, cwd, protected, project) for v in outs)


def read_only(tokens: list[str], cwd: Path = Path("."), protected: frozenset | set = frozenset(),
              project: Path = Path(".")) -> bool:
    """這一段確定不會改檔案嗎？不確定就回傳 False。"""
    tokens = command_part(tokens)
    if not tokens:
        return True
    if writes_somewhere(tokens):
        return False
    name = os.path.basename(tokens[0])
    args = tokens[1:]
    if name in READ_ONLY or name == "for" or tokens[0] in ("<", "<<", "<<<"):   # for 那一行只是列出要跑哪些
        return True
    if name in ("xargs", "parallel"):        # 看 xargs 實際要執行的指令：只是看就放行，會改檔案就不是
        inner = after_options(args, XARGS_OPTIONS_WITH_VALUE)
        if name == "parallel" and ":::" in inner:
            inner = inner[:inner.index(":::")]
        return read_only(inner, cwd, protected, project)
    if name == "pytest":
        return pytest_safe(args, cwd, protected, project)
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
            return pytest_safe(rest[2:], cwd, protected, project)
        if rest and norm(rest[0]).endswith("tools/spec_mutation.py"):
            return spec_mutation_safe(rest[1:], cwd, protected, project)
        if rest and norm(rest[0]).endswith("tools/report.py"):
            return report_safe(rest[1:], cwd, protected, project)
        return bool(rest) and norm(rest[0]).endswith("tools/eol_check.py")     # 換行檢查只讀不改
    if name == "uv":
        if not args or args[0] != "run":
            return False
        i, inner = 1, cwd
        while i < len(args) and args[i].startswith("-"):
            if args[i] in ("--directory", "--project") and i + 1 < len(args):
                inner = cwd / args[i + 1]
            i += 2 if args[i] in UV_OPTIONS_WITH_VALUE else 1
        return read_only(args[i:], inner, protected, project) if i < len(args) else False
    if name == "git":
        sub, rest = git_parts(tokens)
        if sub in GIT_SAFE:
            return True
        if sub in ("switch", "checkout"):    # 只有「開新分支」：git switch -c 名稱 / git checkout -b 名稱
            return len(rest) == 2 and rest[0] in ("-c", "-C", "-b", "-B", "--create")
        if sub == "branch":
            return not any(a in ("-d", "-D", "-m", "-M", "--delete", "--move") for a in rest)
        return False
    return False


SHOWN_LENGTH = 300


def shown(cmd: str) -> str:
    """確認說明裡的指令：太長就截斷，並且明講後面還有，不可以讓人以為看到的就是全部。"""
    if len(cmd) <= SHOWN_LENGTH:
        return cmd
    rest = len(cmd) - SHOWN_LENGTH
    return cmd[:SHOWN_LENGTH] + f"……\n（指令太長，後面還有 {rest} 個字沒顯示，請看確認視窗裡的完整指令）"


def mentioned(cmd: str) -> list[str]:
    """指令裡提到規格或關卡的字（不管在指令的哪個位置），讓藏在後面的也看得到。"""
    words = re.split(r"[\s\"'<>|;&()=]+", cmd)
    return list(dict.fromkeys(w for w in words if MENTION.search(norm(w))))


def relative(path: Path, project: Path) -> str | None:
    """專案裡的路徑（用 / 分隔）；不在專案裡就回傳 None。"""
    try:
        return Path(os.path.normpath(path)).relative_to(Path(os.path.normpath(project))).as_posix()
    except ValueError:
        return None


def covers(rel: str, protected: set[str]) -> list[str]:
    """這個路徑本身是規格或關卡，或是放著規格、關卡的資料夾，就回傳它涵蓋的檔案。"""
    if rel in ("", "."):
        return sorted(protected)
    rel = rel.lower()                        # Windows、macOS 的檔名不分大小寫：.CLAUDE 就是 .claude
    return sorted(p for p in protected if p.lower() == rel or p.lower().startswith(rel + "/"))


KNOWN_VARS = re.compile(r"\$\{?(PWD|HOME)\}?(?![A-Za-z0-9_])")


def expand_known(word: str, cwd: Path) -> str:
    """看得出意思的變數先換成真的路徑：$PWD 是目前資料夾、$HOME 和開頭的 ~ 是使用者資料夾。"""
    home = os.path.expanduser("~")
    word = KNOWN_VARS.sub(lambda m: str(cwd) if m.group(1) == "PWD" else home, word)
    return home + word[1:] if word == "~" or word.startswith("~/") else word


def contains_project(target: Path, project: Path) -> bool:
    """這個路徑是專案的上層資料夾（例如 ..、/）：刪掉或清空它，專案裡的規格和關卡全部都會被動到。"""
    try:
        Path(os.path.normpath(project)).relative_to(Path(os.path.normpath(target)))
        return True
    except ValueError:
        return False


def hits_for(word: str, cwd: Path, protected: set[str], project: Path) -> list[str]:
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


def posix_parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def hits_in_code(code: str, cwd: Path, protected: set[str], project: Path) -> list[str]:
    """寫在指令裡的一小段程式（python -c "…"）提到的路徑；檔名可能被拆開，所以只要資料夾裡有規格或關卡就算。"""
    found = []
    for word in PATH_IN_CODE.findall(code):
        if not word.strip("/"):              # 程式裡單獨的 / 多半是除號，不是根目錄
            continue
        hits = hits_for(word, cwd, protected, project)
        if not hits and not (cwd / word).exists():
            folder = relative((cwd / word).parent, project)
            hits = [p for p in protected
                    if folder is not None and posix_parent(p).lower() == folder.lower()]
        found += hits
    return found


def find_hits(args: list[str], cwd: Path, protected: set[str], project: Path) -> list[str]:
    """find 會找到哪些規格或關卡：有 -name 篩選時，只算名稱對得上的（例如 -name '*.pyc' 碰不到規格）。"""
    roots = []
    for arg in args:
        if arg.startswith("-") or arg in ("(", "!"):
            break
        roots.append(arg)
    found = [h for root in roots or ["."] for h in hits_for(root, cwd, protected, project)]
    names = [(args[i + 1], args[i] == "-iname") for i, a in enumerate(args[:-1]) if a in ("-name", "-iname")]
    if names:
        def matches(path: str) -> bool:
            return any(fnmatch.fnmatchcase(part.lower() if nocase else part, pattern.lower() if nocase else pattern)
                       for part in path.split("/") for pattern, nocase in names)
        found = [h for h in found if matches(h)]
    return found


def listed(tokens: list[str], cwd: Path, protected: set[str], project: Path) -> list[str]:
    """「列出檔名」的指令（ls、find、git ls-files、printf、grep -l、for … in）列到哪些規格或關卡。"""
    tokens = command_part(tokens)
    if not tokens:
        return []
    name, args = os.path.basename(tokens[0]), tokens[1:]
    words = [a for a in args if not a.startswith("-")]
    if name == "find":
        return find_hits(args, cwd, protected, project)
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
    return [h for w in words for h in hits_for(w, cwd, protected, project)]


def hits_in_segment(tokens: list[str], cwd: Path, protected: set[str], project: Path) -> list[str]:
    tokens = command_part(tokens)
    if tokens and os.path.basename(tokens[0]) == "find":
        return find_hits(tokens[1:], cwd, protected, project)
    found = []
    name = os.path.basename(tokens[0]).lower() if tokens else ""
    for i, token in enumerate(tokens[1:], start=1):
        if INLINE_CODE.get(name) == tokens[i - 1]:
            found += hits_in_code(token, cwd, protected, project)
        elif token.startswith("-"):
            found += [h for v in option_values([token]) for h in hits_for(v, cwd, protected, project)]
        else:
            found += hits_for(token.split("=", 1)[1] if re.match(r"^[A-Za-z_]\w*=", token) else token,
                              cwd, protected, project)
    return found


def merges_pr(tokens: list[str]) -> bool:
    name = os.path.basename(tokens[0]) if tokens else ""
    if name != "gh":
        return False
    if tokens[1:3] == ["pr", "merge"]:
        return True
    return len(tokens) > 1 and tokens[1] == "api" and any(re.search(r"/pulls/\d+/merge$|/merges$", t) for t in tokens)


def reason_for_command(cmd: str, shell: str, cwd: Path | None = None, protected: set[str] | None = None,
                       project: Path | None = None) -> str | None:
    cwd = cwd or Path.cwd()
    project = project or cwd
    protected = protected or set()
    parts = None if shell == "PowerShell" else segments(cmd)
    if parts is None:                        # PowerShell 或切不開的指令：提到規格或關卡就問
        if not MENTION.search(norm(cmd)):
            return None
        return ("AI 想用指令改動規格或自動檢查的設定：\n" + shown(cmd) +
                "\n指令提到：" + "、".join(mentioned(cmd)) + "\n請確認 AI 的理由再同意。")
    here, unsafe, hits, places = cwd, False, [], []
    for part in parts:
        places.append(here)
        if merges_pr(part):
            return "AI 想合併 PR：\n" + shown(cmd) + "\n合併由你決定：請先看過 PR 的場景和中文報表再同意。"
        if os.path.basename(part[0]) == "git" and git_is_dangerous(part, here):
            return ("AI 想執行會一次改掉整個資料夾的 git 指令：\n" + shown(cmd) +
                    "\n這可能把規格或關卡改回舊的版本，請確認 AI 的理由再同意。")
        if read_only(part, here, protected, project):
            if part[0] == "cd" and len(part) > 1:
                here = here / part[1]
            continue
        unsafe = True
        hits += hits_in_segment(part, here, protected, project)
    # 先列出檔名、再交給別人改（ls … | xargs rm、for f in $(ls …)、find … | while read）：
    # 檔名不會出現在改檔案的那一段，所以看「列出檔名」的那一段列到哪裡
    chained = re.search(r"\||\$\(|`|<\(", cmd) or any(command_part(p)[:1] == ["for"] for p in parts)
    if unsafe and chained:
        hits += [h for part, place in zip(parts, places, strict=True) for h in listed(part, place, protected, project)]
    if MENTION.search(norm(cmd)) and (unsafe or "$(" in cmd or "`" in cmd):
        return ("AI 想用指令改動規格或自動檢查的設定：\n" + shown(cmd) +
                "\n指令提到：" + "、".join(mentioned(cmd)) + "\n請確認 AI 的理由再同意。")
    if hits:
        listing = "、".join(list(dict.fromkeys(hits))[:10]) + ("……" if len(set(hits)) > 10 else "")
        return ("AI 想執行的指令沒有寫出檔名，但會動到放著規格或關卡的地方：\n" + shown(cmd) +
                "\n可能動到：" + listing + "\n請確認 AI 的理由再同意。")
    return None


def decide(event: dict, project: Path | None = None, protected: set[str] | None = None) -> str | None:
    """回傳要問人的理由；None 代表放行。"""
    tool, data = event.get("tool_name", ""), event.get("tool_input", {}) or {}
    if tool in ("Bash", "PowerShell"):
        cwd = Path(event.get("cwd") or project or os.getcwd())
        return reason_for_command(data.get("command", ""), tool, cwd, protected, project or cwd)
    return reason_for(data.get("file_path") or data.get("notebook_path") or "")


# ---- 事後檢查：記下動作前規格和關卡檔案的內容，動作後比對 ----
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "mutants", "spec-mutants", "__pycache__", ".pytest_cache",
             ".ruff_cache", ".mypy_cache", ".hypothesis"}


def snapshot(project: Path) -> dict[str, str]:
    found = {}
    for folder, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            path = Path(folder) / name
            rel = path.relative_to(project).as_posix()
            if is_protected(rel):
                try:
                    found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
                except OSError:
                    found[rel] = "讀不到"
    return found


def state_file(project: Path) -> Path:
    """記錄放在系統暫存資料夾，不會出現在專案裡。"""
    key = hashlib.sha256(str(project.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / "claude-guard" / f"{key}.json"


def save_state(project: Path, state: dict[str, str]) -> None:
    path = state_file(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def load_state(project: Path) -> dict[str, str] | None:
    path = state_file(project)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def changes(before: dict[str, str] | None, now: dict[str, str]) -> str:
    """兩份紀錄之間，規格和關卡檔案新增、修改、刪除了哪些（一行一個）。"""
    if before is None:
        return ""
    lines = [f"- 新增了：{p}" for p in sorted(now.keys() - before.keys())]
    lines += [f"- 改了：{p}" for p in sorted(now.keys() & before.keys()) if now[p] != before[p]]
    lines += [f"- 刪掉了：{p}" for p in sorted(before.keys() - now.keys())]
    return "\n".join(lines)


def after(project: Path) -> dict | None:
    now = snapshot(project)
    listing = changes(load_state(project), now)
    save_state(project, now)
    if not listing:
        return None
    return {
        "systemMessage": "⚠️ 守門員事後檢查：剛才這個動作動到了規格或自動關卡的檔案：\n" + listing
                         + "\n要不要還原？是你同意的修改就不用理會；不是的話，請跟 AI 說「還原」。",
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": "剛才的動作動到了規格或自動關卡的檔案：\n" + listing
                                 + "\n請停下來用白話告訴使用者改了什麼、為什麼，並問使用者要不要還原；"
                                   "使用者沒有同意的修改要還原。",
        },
    }


def between(listing: str) -> str:
    """兩個動作之間被改了：只說事實，不要說成 AI 做錯事（也可能是使用者自己改的）。"""
    return ("這些檔案在上一個動作之後被改了（可能是你自己改的）：\n" + listing +
            "\n是你知道的修改就按同意繼續；不知道是誰改的，可以先拒絕，請 AI 說明或還原。")


def project_dir(event: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())


def confused(error: Exception) -> str:
    return (f"守門員看不懂這個動作（{type(error).__name__}），為了安全先停下來問你。"
            "請看 AI 要做什麼；不確定就拒絕。")


def main() -> None:
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))   # Windows 也用 UTF-8 讀
        if not isinstance(event, dict):
            raise TypeError("收到的不是一個動作")
    except Exception as error:  # noqa: BLE001 — 看不懂就問人
        event, reason = None, confused(error)
    if event is not None and event.get("hook_event_name") == "PostToolUse":
        result = after(project_dir(event))
        if result:
            print(json.dumps(result))
        return
    if event is not None:
        try:
            project = project_dir(event)
            now = snapshot(project)
            listing = changes(load_state(project), now)
            save_state(project, now)
            reason = decide(event, project, set(now))
            if listing:                      # 上一個動作之後（背景指令、失敗的指令、人自己）改了規格或關卡
                reason = between(listing) + ("\n\n" + reason if reason else
                                             "\nAI 這次要做的動作本身不用確認，問你只是因為上面這些修改。")
        except Exception as error:  # noqa: BLE001 — 守門員出任何錯都不可以放行
            reason = confused(error)
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }}))                                   # 中文轉成跳脫字元，Windows 終端機也不會亂碼


if __name__ == "__main__":
    main()
