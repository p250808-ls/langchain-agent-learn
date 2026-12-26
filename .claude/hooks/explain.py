"""確認視窗的白話說明：🔴 或 🟡＋做什麼（位置）。只認常見、單純的寫法，優先說清楚危險的動作；其他的寧可說看不懂。

切指令用守門員現成的（shared.py）。這裡不決定放行、問人或擋下；出錯時 guard.explain_command() 改用固定文字，照樣問人。
"""
import os
import re
import sys
import tempfile
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path

import shared
from shared import after_options, program, relative, to_path

PROJECT, TEMP, OUTSIDE, SITE = "專案", "暫存資料夾", "專案外", "GitHub"
UNKNOWN = "看不出在哪裡"
# 說明的順序：越難挽回的越前面
RED_VERBS = ("合併 PR", "刪除", "丟掉沒提交的修改", "強制推送", "推送", "改 GitHub", "跳過提交前的檢查",
             "改提交前的檢查設定")
ORDER = (*RED_VERBS, "搬走", "修改", "寫入", "改寫提交紀錄", "併入目前的分支", "改 git 設定", "執行程式",
         "安裝套件", "收起或放回修改", "切換分支", "提交", "選進下次提交", "建立", "跑檢查", "抓取遠端紀錄")
NOT_CHANGING = {"執行程式", "跑檢查", "選進下次提交"}       # 位置在關卡或專案外，也不算改到那裡
RED, YELLOW, LIMIT = "🔴", "🟡", 60           # 視窗一次只看得到約 3 行，整段說明不超過 60 個字
HIDDEN = "$?"                                # 看不出來的內容：另一段指令的結果
Unclear = ValueError                         # 這一段不在認得的寫法裡


class File(str):
    """檔案的完整路徑。說明只顯示最後一段。"""


@dataclass
class Notes:
    done: dict[tuple[str, str], list[str]] = field(default_factory=dict)      # （動作, 在哪裡）→ 對象
    unclear: bool = False
    secret: bool = False
    deletes: int = 0                         # 已經說明的刪除有幾處
    delete_words: int = 0                    # 指令裡出現幾個刪除的字


@dataclass
class Spot:
    """執行到這裡時的狀態。"""
    project: Path
    notes: Notes
    gate: Callable[[str], str]               # 專案裡的這個路徑，是「規格」還是「關卡」；都不是就是空的
    cwd: Path | None                         # 看不出在哪個資料夾時是 None
    ps: bool
    fed: str | None = None                   # 用 << 餵進來的文字
    maybe: bool = False                      # 剛才的 cd 可能失敗，只有同一串 && 裡算數

    def say(self, verb: str, where: str, target: str = "") -> None:
        found = self.notes.done.setdefault((verb, where), [])
        if target and target not in found:
            found.append(target)

    def file(self, verb: str, words: list[str]) -> None:
        """會動到的檔案。看不出檔名時照樣說出動作，另外記下「有看不懂的部分」。"""
        for word in words or [HIDDEN]:
            if word.lower() not in shared.NOWHERE and not word.lower().startswith("env:"):     # 環境變數不是檔案
                self.say(verb, *self.locate(word))

    def delete(self, words: list[str]) -> None:
        self.notes.deletes += 1
        self.file("刪除", words)

    def locate(self, word: str) -> tuple[str, File]:
        """（在哪裡, 完整路徑）。"""
        word, tail = shared.expand_known(word, self.cwd or Path("?")), ""
        hidden = re.search(r"[$`]|@內文\d|\{.*\.\.", word)
        if hidden:
            self.notes.unclear = True
            word, tail = word[:hidden.start()].rpartition("/")[0], "/看不出檔名的檔案"
        if not word or (self.cwd is None and not (word.startswith("/") or Path(word).is_absolute())):
            self.notes.unclear = True
            return UNKNOWN, File("" if tail else word)
        path = Path(os.path.normpath(to_path(word, self.cwd or Path("/"))))
        shown, rel = path.as_posix(), relative(path, self.project)
        if rel is not None:
            kind = self.gate(rel) or ("測試" if re.match(r"tests(/|$)", rel) else "")
            return PROJECT + (f"的{kind}" if kind else ""), File(("整個專案" if rel == "." else rel) + tail)
        if shared.contains_project(path, self.project):
            return OUTSIDE + "，包含整個專案", File(shown + tail)
        temp = (relative(path, Path(tempfile.gettempdir()))
                or re.search(r"^(\w:)?/tmp(/|$)|/appdata/local/temp/", shown, re.I))
        return TEMP if temp else OUTSIDE, File(shown + tail)

    def here(self) -> str:
        where, _ = self.locate(".")
        return PROJECT if where.startswith(PROJECT + "的") else where


def parse(args: list[str], valued: str = "") -> tuple[dict[str, str], list[str]]:
    """拆成（選項 → 值, 其他的字）。valued 是後面要接值的選項；短選項可以黏在一起（-qnm 說明）。"""
    options, words, takes, args = {}, [], valued.split(), list(args)
    while args:
        word = args.pop(0)
        key, eq, value = word.partition("=")
        if word == "--":
            return options, words + args
        if word == "-" or not word.startswith("-"):
            words.append(word)
        elif word.startswith("--"):
            options[key] = value if eq or key not in takes else "".join(args[:1])
            del args[:not eq and key in takes]
        else:
            for n, letter in enumerate(word[1:], 2):
                options["-" + letter] = ""
                if "-" + letter in takes:
                    options["-" + letter] = word[n:] or (args.pop(0) if args else "")
                    break
    return options, words


def pick(options: dict[str, str], names: str) -> list[str]:
    return [options[n] for n in names.split() if n in options]


# 會刪除檔案的字。說明沒有列出來的，要另外提醒「可能會刪除檔案」
DELETE_WORDS = re.compile(
    r"(?<![\w.-])(rm|rmdir|unlink|shred|remove-item)(?=[\s\"'`;)]|$)|"                  # 指令
    r"(^|[;&|({]\s*)(del|erase|rd|ri)\s|"                                             # 太短的字，只看一句話的開頭
    r"(?<![\w-])--?(delete|clear|remove-source-files)(?![\w-])|"                      # 選項
    r"rmtree|unlink(sync)?\(|rmsync|rmdir\(|os\.remove\(|[.:]delete\(", re.I | re.M)   # 寫在指令裡的程式
SECRET_FILE = re.compile(
    r"(\.git-credentials|/\.claude/\.credentials\.json|/\.aws/credentials|/[._]netrc|/\.pypirc|/\.cred[^/]*\*|"
    r"/(\.config/gh|github cli)/hosts\.yml|/\.docker/config\.json|/\.ssh/id_[^./]+)$", re.I)
SECRET_VAR = re.compile(r"\$(env:)?\{?(GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN)\b")
NOT_READING = re.compile(r"ls|echo|printf|test|\[+|stat|find|rm|cd|wc|touch|mkdir|(test|write|remove)-.*|"
                         r"get-(child)?item")


def reads_secret(name: str, args: list[str]) -> bool:
    words = args[2:] if name in ("grep", "sed", "awk", "jq") else args[1:]        # 第一個字是要找的內容
    prints = name in ("echo", "printf", "printenv", "write-output", "write-host") or args[0].startswith("$")
    return (prints and any(SECRET_VAR.search("$" + a if name == "printenv" else a) for a in args)) or (
        not NOT_READING.fullmatch(name) and any(SECRET_FILE.search("/" + w) for w in words))


DELETES = {"rm", "rmdir", "unlink", "del", "erase", "rd", "ri", "remove-item"}
PS_NAMES = {"copy-item": "cp", "copy": "cp", "cpi": "cp", "move-item": "mv", "move": "mv", "mi": "mv", "md": "mkdir"}
PS_VALUED = ("-value", "-encoding", "-itemtype", "-erroraction", "-filter", "-include", "-exclude", "-inputobject")


def ps_words(args: list[str]) -> list[str]:
    """PowerShell 的參數整理成檔名；目的地放最後。"""
    pairs = [(before.lower(), w) for before, word in zip(["", *args], args, strict=False) for w in word.split(",")]
    pairs.sort(key=lambda pair: pair[0] in ("-destination", "-name"))
    return [w for before, w in pairs if w and not w.lower().startswith("-") and before not in PS_VALUED]


def change_files(name: str, args: list[str], spot: Spot) -> None:
    if spot.ps:
        options, words = {}, ps_words(args)
        if name not in DELETES | {"cp", "mv"}:
            words = ["/".join(words)] if name == "new-item" else words[:1]      # 後面的字是要寫的內容
    else:
        options, words = parse(args, {"touch": "-d -r -t", "truncate": "-s -r", "cp": "-t", "mv": "-t"}.get(name, ""))
    if name in DELETES:
        spot.delete(words)
    elif name in ("cp", "mv", "ln"):
        target = pick(options, "-t") or words[1:][-1:]
        spot.file("寫入", target)
        if name == "mv":
            spot.file("搬走", words if "-t" in options else words[:-1])
    elif name in ("chmod", "chown"):
        spot.file("修改", words[1:])
    elif name == "mkdir":
        spot.file("建立", words)
    elif spot.ps or name in ("tee", "touch", "truncate"):
        spot.file("寫入", words)
    else:                                    # dd、patch、rsync……：會改檔案，但看不出改哪裡
        spot.file("寫入", [])


SED_PART = re.compile(r"s([^\w\s\\])(?:\\.|(?!\1)[^\\])*\1(?:\\.|(?!\1)[^\\])*\1[gpI\d]*|/(?:\\.|[^/\\])*/I?")


def do_sed(args: list[str], spot: Spot) -> None:
    options, words = parse([re.sub(r"^(--in-place|-i).*", "-i", a) for a in args], "-e -f")
    scripts = pick(options, "-e") or [words.pop(0) if words else HIDDEN]
    if "-i" in options:
        spot.file("修改", words)
    if "-f" in options or not re.fullmatch(r"[\d$,!{};\s=pPdDnNgGhHxq]*", SED_PART.sub("", ";".join(scripts))):
        raise Unclear                        # sed 也有寫檔案、執行程式的寫法


def do_find(name: str, args: list[str], spot: Spot) -> None:
    found = ("." if not args or args[0].startswith(("-", "(")) else args[0]) + "/找到的檔案"
    if "-delete" in args:
        spot.delete([found])
    if "-exec" in args:
        inner = [w.replace("{}", found) for w in args[args.index("-exec") + 1:]]
        run(inner[:next((n for n, w in enumerate(inner) if w in (";", "+", "\\")), len(inner))], spot)
    if any(a.startswith(("-ok", "-fprint", "-fls", "-execdir")) for a in args) or args.count("-exec") > 1:
        raise Unclear


CHECKERS = {"pytest", "ruff", "mutmut", "bandit", "pip-audit", "zizmor", "gitleaks", "semgrep"}
OUTS = "--out --output -o --output-file --report-path --junitxml --cucumberjson"


def inline(code: str | None, language: str, spot: Spot) -> None:
    """寫在指令裡的一小段程式：看起來只有讀取、計算、印出來，才不提醒。"""
    code = re.sub(r"\bstd(out|err)\.write\(", "print(", code or "開檔(")
    imports = re.findall(r"\w+", " ".join(re.findall(r"(?:^|;)\s*(?:from|import)\s+(\w+(?:, *\w+)*)", code, re.M)))
    if (language != "Python" or shared.CODE_WRITES.search(code) or shared.strange_calls(code, shared.READ_CALLS)
            or set(imports) - sys.stdlib_module_names - {"yaml"}):
        spot.say("執行程式", "寫在指令裡", f"一段 {language} 程式")
        spot.notes.unclear = True


def do_interpreter(name: str, args: list[str], spot: Spot) -> None:
    """python、node、bash、pwsh……：執行一支程式檔，或寫在指令裡的一小段。"""
    while args and re.fullmatch(r"-[BIuXW]|-Xutf8|-3(\.\d+)?|-NoProfile", args[0]):
        args = args[2 if args[0] in ("-X", "-W") else 1:]
    first, inner = args[0] if args else "-", copy(spot)
    inner.ps = name in ("pwsh", "powershell")
    spot.file("寫入", pick(parse(args, "--out")[0], "--out") or ["/dev/null"])
    code = spot.fed if first == "-" else " ".join(args[1:] if inner.ps else args[1:2])
    if first == "-m" and "".join(args[1:2]) in CHECKERS:
        run(args[1:], spot)
    elif re.fullmatch(r"-|-[a-z]*[cep]|-command", first, re.I) and name in shared.SHELLS and code:
        read(code, inner)
    elif re.fullmatch(r"-|-[cep]", first):
        inline(code, "Python" if name.startswith("py") else name, spot)
    elif not first.startswith(("-", "/")) or "/" in first[1:]:
        spot.file("執行程式", [first])
    elif first not in ("--version", "-V"):
        raise Unclear


def do_check(name: str, args: list[str], spot: Spot) -> None:
    options, words = parse(args, OUTS + " -k -m -p -c -f -x --tb --rootdir --basetemp --config --format --select")
    if name == "pytest" and ({"-o", "--override-ini"} & set(options) or options.get("-p", "no:")[:3] != "no:"
                             or options.get("-c", "") not in ("", "pyproject.toml", "/dev/null")):
        raise Unclear                        # 會載入別的程式
    if shared.FIX_OPTIONS & set(options) or (words[:1] == ["format"] and not {"--check", "--diff"} & set(options)):
        spot.file("修改", words[1:] or ["."])
    paths = [w.split("::")[0] for w in words if re.search(r"[/.]", w)] or ["."]
    for path in paths:
        spot.say("跑檢查", re.split("，|的", spot.locate(path)[0])[0], name)
    spot.file("寫入", [*pick(options, OUTS), *re.findall(r"--cov-report=\w+:(\S+)", " ".join(args))] or ["/dev/null"])
    spot.file("刪除", [options.get("--basetemp", "/dev/null")])         # pytest 會先清空這個資料夾


UV_FLAGS = {"--no-project", "--isolated", "--quiet", "-q", "-v", "--no-sync", "--locked", "--frozen", "--all-groups"}


def do_uv(name: str, args: list[str], spot: Spot) -> None:
    sub, args = ("run", args) if name == "uvx" else ("".join(args[:1]), args[1:])
    if sub == "run":
        spot = copy(spot)
        while args and args[0].startswith("-") and args[0] != "-":
            option, value = args[0], "".join(args[1:2])
            if option in ("--with", "--from", "--with-requirements"):
                spot.say("安裝套件", "uv 的暫存區", value)
            elif option == "--directory":
                spot.cwd = to_path(value, spot.cwd or Path("?"))
            elif option not in UV_FLAGS | {"--group", "--only-group", "--python"}:
                spot.notes.unclear, option = True, "-v"          # 不認得的選項：先跳過，後面執行什麼還是要說
            args = args[1 if option in UV_FLAGS else 2:]
        run(["python", *args] if args and re.search(r"^-$|\.py$", args[0]) else args or [HIDDEN], spot)
    elif sub in ("lock", "export") or args[:1] == ["compile"]:
        spot.file("寫入", ["uv.lock"] if sub == "lock" else pick(parse(args, "-o")[0], "-o") or ["/dev/null"])
    elif (sub == "sync" or args[:1] == ["install"]) and not {"--dry-run", "--help"} & set(args):
        spot.say("安裝套件", spot.here())
    else:
        raise Unclear


GIT_READS = set("""status log show blame ls-files ls-tree ls-remote rev-parse check-ignore merge-base cat-file shortlog
describe rev-list for-each-ref show-ref diff grep version count-objects check-attr diff-tree""".split())
GIT_SAFE = re.compile(r"(core\.(quotepath|autocrlf|eol|safecrlf)|user\.(name|email)|color\.\w+)=")
GIT_ODD = re.compile(r"(^| )--(ou|ext-diff|textconv|upload|receive|exec|op)|^(\$|.* \$)(?!.* -- )|\{.*,")
GIT_FILES = {"add": "選進下次提交", "update-index": "選進下次提交", "rm": "刪除",
             "restore": "丟掉沒提交的修改", "checkout": "丟掉沒提交的修改"}
GIT_REPO = {**dict.fromkeys(("merge", "pull", "cherry-pick", "revert"), "併入目前的分支"), "commit": "提交",
            **dict.fromkeys(("switch", "checkout"), "切換分支"), **dict.fromkeys(("rebase", "reset"), "改寫提交紀錄"),
            "stash": "收起或放回修改", "fetch": "抓取遠端紀錄", "config": "改 git 設定"}
GIT_VALUED = "-m -F -b -B -c -C -s -X --message --file --source --author --depth"


def do_git(name: str, args: list[str], spot: Spot) -> None:
    spot = copy(spot)
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            spot.cwd = None if "$" in args[1] else to_path(args[1], spot.cwd or Path("?"))
        elif not (args[0] == "--no-pager" or args[0] == "-c" and GIT_SAFE.match("".join(args[1:2]))):
            raise Unclear
        args = args[1 if args[0] == "--no-pager" else 2:]
    sub, rest = args[0] if args else "", args[1:]
    if GIT_ODD.search(" ".join(rest)) or (sub == "grep" and re.search(r"(^| )-[^-efABCm ]*O", " ".join(rest))):
        spot.notes.unclear = True            # 可能會寫檔案、執行別的程式
    if sub in GIT_READS or (sub in ("stash", "worktree", "branch", "remote", "config") and (
            rest[:1] in (["list"], ["show"], ["--list"], ["-v"], ["--get"]) or (sub == "config" and len(rest) < 2))):
        return
    options, words = parse(rest, GIT_VALUED)
    here, named = spot.here(), " ".join(words)
    forced = {"-f", "--force", "--force-with-lease"} & set(options) or any(w.startswith("+") for w in words)
    gone = {"-d", "-D", "--delete"} & set(options)
    if sub in ("commit", "push") and ("--no-verify" in options or (sub == "commit" and "-n" in options)):
        spot.say("跳過提交前的檢查", here)
    if sub == "push":
        gone = gone or any(w.startswith(":") for w in words[1:])
        verb = "刪除" if gone else "強制推送" if forced else "推送"
        spot.notes.deletes += "--delete" in options
        spot.say(verb, "遠端", ("分支 " if gone else "") + (" ".join(words[1:]) or "目前的分支"))
    elif (sub == "reset" and "--hard" in options) or (sub in ("switch", "checkout") and forced):
        spot.say("丟掉沒提交的修改", here, "全部" + (f"，換到 {named}" if named else ""))
    elif sub == "clean" or (sub == "branch" and gone) or (sub == "stash" and words[:1] in (["drop"], ["clear"])):
        what = {"clean": "沒有加入 git 的檔案", "stash": "收起來的修改"}.get(sub, f"分支 {named}")
        spot.say("刪除", here, what)
        spot.notes.deletes += "--delete" in options
    elif sub in GIT_FILES and (sub != "checkout" or "--" in rest):
        verb = "選進下次提交" if "--staged" in options and "--worktree" not in options else GIT_FILES[sub]
        spot.notes.deletes += sub == "rm"
        spot.file(verb, rest[rest.index("--") + 1:] if "--" in rest else words or ["."])
    elif sub in ("clone", "worktree"):
        spot.file("刪除" if words[:1] == ["remove"] else "寫入", words[1:2] or ["."])
    elif sub == "branch" and (not words or not options):
        spot.say("建立", here, f"分支 {named}") if words else None
    elif sub == "credential":
        spot.notes.secret = True
    elif sub in GIT_REPO:
        new = pick(options, "-c -C -b -B") if sub in ("switch", "checkout") else []
        if sub == "checkout" and not new and spot.cwd and (len(words) != 1 or (spot.cwd / words[0]).exists()):
            raise Unclear                    # 看不出是分支還是檔案
        verb = "改寫提交紀錄" if "--amend" in options else GIT_REPO[sub]
        if sub == "config" and re.search(r"core\.hookspath", named, re.I):
            verb = "改提交前的檢查設定"
        spot.say(verb, here, " ".join(new or words[:{"config": 1, "commit": 0}.get(sub, 9)]))
        spot.notes.unclear |= sub == "config" and not re.match(r"core\.(hookspath|autocrlf)$|user\.", words[0], re.I)
    else:
        raise Unclear


GH_READS = re.compile(r"\w+ (view|list|checks|diff|status|watch|check|get)|search \w+")
GH_GROUPS = re.compile(r"(pr|issue|release|workflow|run|repo|label|secret|variable) \w+")
GH_VALUED = ("-R --repo -q --jq --json -t --title -b --body -F --body-file -B --base -H --head -L --limit -s --state "
             "-j --job --match-head-commit -X --method -f --field --raw-field --input --header")


def do_gh(name: str, args: list[str], spot: Spot) -> None:
    options, words = parse(args, GH_VALUED if args[:2] != ["auth", "status"] else "")
    sub, target = " ".join(words[:2]), " ".join(words[2:3])
    spot.notes.unclear |= "$" in target and not GH_READS.fullmatch(sub)
    where = SITE + "".join(f" 的 {short(r)}" for r in pick(options, "-R --repo"))
    if words[:1] == ["api"]:
        sends = pick(options, "-f -F --field --raw-field --input")
        method = "".join(pick(options, "-X --method")).upper() or ("POST" if sends else "GET")
        if method != "GET":
            spot.say("合併 PR" if re.search(r"/merges?$", sub) else "改 GitHub", SITE, f"{method} {sub[4:]}")
    elif sub == "auth token" or (sub == "auth status" and {"-t", "--show-token"} & set(options)):
        spot.notes.secret = True
    elif sub == "pr merge":
        more = "，並刪掉分支" if {"-d", "--delete-branch"} & set(options) else ""
        more += "，跳過規定" if "--admin" in options else "，檢查過了自動合併" if "--auto" in options else ""
        spot.say("合併 PR", where, (target or "目前分支的 PR") + more)
    elif not GH_READS.fullmatch(sub):
        if sub in ("pr checkout", "run download") or not GH_GROUPS.fullmatch(sub):
            raise Unclear
        what = {"pr create": "開 PR", "pr comment": f"在 PR {target} 留言"}.get(sub, f"{sub} {target}".strip())
        spot.say("刪除" if sub.endswith("delete") else "改 GitHub", where, what)


LOOKS = shared.LOOK - {"cd", "pushd", "popd", "date", "foreach", "foreach-object", "%"} | {"sort", "awk"}
AWK_ACTS = re.compile(r"system|getline|print[^;}]*[>|]|(^| )-[fi]")
PS_LOOKS = re.compile(r"(get|test|convertfrom|convertto|format|measure|select|sort|resolve|join|split|write)-\w+|"
                      r"try|catch|finally|elseif|in|sort|select|foreach|foreach-object|%")
METHOD = re.compile(r"[.:](delete|move|copy|create|kill|write|save|set|invoke|start|open|append|remove|exec)\w*$", re.I)
RISKY_ENV = re.compile(r"(?!PYTHON(UTF8|IOENCODING|DONTWRITEBYTECODE)=|GIT_(TERMINAL_PROMPT|OPTIONAL_LOCKS)=|GH_TOKEN=|"
                       r"PATH=\$PATH:)(PATH|HOME|IFS|ENV|\w*(PAGER|EDITOR)|(BASH|GIT|GH|PY|NODE|LD|UV|PIP|NPM)\w*)=")
HANDLERS = {"find": do_find, "git": do_git, "gh": do_gh, "uv": do_uv, "uvx": do_uv,
            **dict.fromkeys(CHECKERS, do_check)}


def run(args: list[str], spot: Spot) -> None:
    """一個程式和它的參數。"""
    if " " in args[0] and not args[0].lower().endswith(".exe"):
        args = [*args[0].split(), *args[1:]]             # 變數裡放了整個指令
    name, rest = program(args[0]), args[1:]
    name = PS_NAMES.get(name, name) if spot.ps else name
    spot.notes.secret |= reads_secret(name, args)
    if spot.ps and re.match(r"[$\-\[\]@\"',+\d]|\.(?!/)", args[0]):                 # 算式：$x.Name -like …
        spot.notes.unclear |= bool(METHOD.search(args[0]))
    elif "$" in args[0]:
        raise Unclear
    elif "/" in args[0] and not re.search(r"/\.venv/scripts/\w+(\.exe)?$|^/usr/bin/", "/" + shared.norm(args[0])):
        spot.file("執行程式", [args[0]])
    elif rest in (["--version"], ["-V"], ["version"], ["--help"]):
        return
    elif name in ("cd", "pushd", "set-location", "sl"):
        goal = shared.expand_known(next((a for a in rest if not a.startswith("-")), "~"), spot.cwd or Path("?"))
        known = "$" not in goal and (spot.cwd is not None or Path(goal).is_absolute())
        spot.cwd = to_path(goal, spot.cwd or Path("?")) if known else None
        spot.maybe = known and not spot.cwd.is_dir()
        spot.notes.unclear |= not known
    elif name == "sed":
        do_sed(rest, spot)
    elif name == "curl":
        options, _ = parse(rest, "-o -w -D")
        spot.file("寫入", [f for f in pick(options, "-o -D") if f != "-"] or ["/dev/null"])
        if set(options) - set("-s -S -L -f -I -o -w -D".split()):
            raise Unclear                    # 可能會把資料送出去，不細分
    elif shared.also_writes(name, rest):
        spot.file("寫入", shared.also_writes(name, rest))
    elif name in shared.WRITERS | shared.COPIERS | {"mkdir"}:
        change_files(name, rest, spot)
    elif name == "xargs":
        run([*after_options(rest, shared.XARGS_OPTIONS_WITH_VALUE), HIDDEN], spot)
    elif shared.INTERPRETER.match(name) or name in shared.SHELLS:
        do_interpreter(name, rest, spot)
    elif name in HANDLERS:
        HANDLERS[name](name, rest, spot)
    elif not (name in LOOKS or name == "date" and not rest[1:] or (spot.ps and PS_LOOKS.fullmatch(name))) or (
            name == "printf" and rest[:1] == ["-v"]) or (name == "awk" and AWK_ACTS.search(" ".join(rest))):
        raise Unclear


# 看不見、容易看錯，或 Bash 和 PowerShell 解讀不同的字；Bash 的函式定義
ODD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\xa0\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\ue000-\uf8ff\ufeff]"
                 "|\\\\\r|\r(?!\n)")
ODD_FOR = {False: re.compile(r"(^|[\s;])\w+\s*\(\)\s*\{|(^|[\s=])\$'"),
           True: re.compile("[\u2018-\u201e]|(^|\\s)[\u2013-\u2015]\\S|--%")}
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
NET_READS = re.compile(r"(read|exists|get|utf|ascii|min|max|round|join|combine|parse|now|isnull)", re.I)


def ps_text(found: re.Match) -> str:
    """PowerShell 引號裡的字，在一句話的開頭或等號後面時只是文字，不是要執行的程式。"""
    before = found.string[:found.start()].rstrip()[-1:]
    return ("echo " if before in ("", ";", "(", "|", "=") else "") + found.group()


def read(cmd: str, spot: Spot, depth: int = 0) -> None:
    """一整段指令：某一段看不懂就記下來，其他的照樣看。"""
    notes = spot.notes
    notes.unclear |= bool(ODD.search(cmd) or ODD_FOR[spot.ps].search(cmd))
    text, bodies = shared.flatten(cmd.replace("\r\n", "\n"), spot.ps)
    if spot.ps:
        text = re.sub(r"(\$[\w:]+) *=(?!=)", r"\1 = ", re.sub("`.", "_", text.replace("\\", "/")))
        text = QUOTED.sub(ps_text, text)
        notes.unclear |= any(not NET_READS.match(m) for m in re.findall(r"::(\w+)", text))
    text = text if spot.ps else re.sub(r"[<>]\(", "$(", text)
    inner = dict(enumerate(shared.substitutions(text)))
    for n, piece in inner.items():          # $( ) 和反引號裡的指令，執行到那一段時另外看
        text = text.replace(f"$({piece})", f"{HIDDEN}{n}").replace(f"`{piece}`", f"{HIDDEN}{n}")
    pieces = shared.split(text)
    if depth > 4 or pieces is None:
        notes.unclear = True
        return
    known = shared.simple_variables([part[:2] + part[2 + (part[2:3] == ["echo"]):] for _, part in pieces if part])
    outer = []
    for n, (sign, part) in enumerate(pieces):
        for ch in re.findall("[()]", sign):
            if ch == "(":
                outer.append(spot.cwd)
            elif outer:
                spot.cwd = outer.pop()
        if spot.maybe and not sign.startswith("&&"):
            spot.cwd, spot.maybe = None, False           # 資料夾可能不存在，不知道現在在哪裡
        words = " ".join(part)
        hidden = [inner.pop(int(i)) for i in re.findall(r"\$\?(\d+)", words) if int(i) in inner]
        for i in {int(i) for i in re.findall(r"@內文(\d+)", words)}:
            if i < len(bodies) and bodies[i][1]:
                hidden += shared.substitutions(bodies[i][0])
        for piece in hidden:
            if not re.fullmatch(r"\([\w\s$+*/%-]*\)", piece):            # $((1+2)) 只是算術
                read(piece, copy(spot), depth + 1)
        if part:
            piped = "|" in (sign[:1], pieces[n + 1][0]) and not spot.ps
            try:
                segment([part[0], *(shared.fill(w, known) for w in part[1:])] if part[1:2] == ["="] else
                        [shared.fill(w, known) for w in part], bodies, spot, piped)
            except Unclear:
                notes.unclear = True
    notes.unclear |= bool(inner)             # 有沒看到的，就不能說看懂了


def segment(part: list[str], bodies: list, spot: Spot, piped: bool) -> None:
    given = part[:len(part) - len(shared.command_part(part))]
    if spot.ps and part[1:2] == ["="]:       # $x = 指令
        given = [part[0].removeprefix("$env:") + "="] if part[0].startswith("$env:") else []
        part = part[2:]
    args, outs, ins = shared.redirects(shared.command_part(part))
    spot.file("寫入", outs or ["/dev/null"])
    given += args[1:] if args[:1] == ["export"] else []
    if any(RISKY_ENV.match(w) for w in given):
        spot.notes.unclear = True            # 環境變數不是檔案；但這幾種會換掉後面要執行的程式
    spot.notes.secret |= any(SECRET_FILE.search("/" + i) for i in ins)
    if args and args[0] not in ("for", "select", "}", "{", "1", "2"):
        inner = copy(spot)
        fed = [int(i[3:]) for i in ins if re.fullmatch(r"@內文\d+", i)]
        inner.fed = bodies[fed[0]][0] if fed and fed[0] < len(bodies) else None
        run(args, inner)
        if not piped:                        # 管線裡換資料夾不算
            spot.cwd, spot.maybe = inner.cwd, inner.maybe


def explain(cmd: str, shell: str, cwd: Path, project: Path, gate: Callable[[str], str]) -> Notes:
    notes = Notes(delete_words=len(DELETE_WORDS.findall(cmd)))
    read(cmd, Spot(project, notes, gate, cwd, shell == "PowerShell"))
    return notes


# ---- 寫成給人看的一行 ----

def short(target: str) -> str:
    """檔名只留最後一段，太長就留結尾。檔名是 AI 取的：說明用到的符號要換掉，不可以假裝成說明的其他部分。"""
    room = 40                                # 分支、專案名稱
    if isinstance(target, File):
        target, room = target.rstrip("/").rpartition("/")[2] or target, 24
    target = " ".join(re.sub("[｜；（）🔴🟡🟢]", "_", ODD.sub("", target)).split())
    return target if len(target) <= room else "…" + target[1 - room:]


def is_red(key: tuple[str, str]) -> bool:
    verb, where = key
    return verb in RED_VERBS or (verb not in NOT_CHANGING and where.startswith((PROJECT + "的", OUTSIDE, UNKNOWN)))


def item(notes: Notes, key: tuple[str, str], shown: int) -> str:
    """一個動作：做什麼 對象（位置）。shown 是最多列幾個名字。"""
    verb, where = key
    names = list(dict.fromkeys(short(t) for t in notes.done[key] if t))
    count = len(notes.done[key])
    text = "、".join(names[:shown]) + (f" 等 {count} 個" if count > shown > 0 else "")
    if verb == "改 GitHub":
        return f"{verb}（{text.strip()}{where.removeprefix(SITE).replace(' 的 ', '，')}）"
    return f"{verb} {text.strip()}".strip() + f"（{where}）"


def first_line(notes: Notes, room: int = LIMIT) -> str:
    """盡量放進 room 個字。危險的（🔴）全部要寫，放不下時可以超過；其他的放不下就寫「另外 N 件」。"""
    keys = sorted(notes.done, key=lambda key: ORDER.index(key[0]))
    red, rest = [k for k in keys if is_red(k)], [k for k in keys if not is_red(k)]
    head = ["會讀出你的登入憑證"] * notes.secret + ["可能會刪除檔案"] * (notes.delete_words > notes.deletes)
    if notes.unclear:
        head.append("有看不懂的部分" if keys or notes.secret else "看不懂，建議拒絕，請 AI 拆短")
    if not head and not keys:
        return YELLOW + "看起來只是查看"
    mark, fallback = RED if head or red else YELLOW, ""
    for shown in (2, 1, 0):
        must = head + [item(notes, k, max(shown, 1)) for k in red]
        extra = [item(notes, k, shown) for k in rest]
        for n in range(len(extra), -1 if must else 0, -1):
            text = mark + "；".join([*must, *extra[:n], *[f"另外 {len(extra) - n} 件"] * (n < len(extra))])
            if len(text) <= room:
                return text
        fallback = text if not must or not fallback else fallback        # 都放不下：🔴 用名字比較多的那一種
    return fallback
