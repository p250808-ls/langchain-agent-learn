"""確認視窗的白話說明：記號＋做什麼（位置）。只認常見、單純的寫法，其他的寧可說看不懂。

守門員（guard.py）決定要問人以後，才會把這支程式當成另一個程式執行，從標準輸出拿說明。
所以這裡不管怎麼壞（出錯、自己結束、卡住），都不影響放行、問人或擋下。

🔴 確定有危險動作，或看不懂但出現刪除、推送、合併、憑證的字
❓ 看不懂，也沒有上面那些字。每一段都要認出來，沒認出來就算看不懂
🟡 每一段都認得，而且是一般動作
"""
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path

import shared
from guard import SECRET_WHY, because, gate_kind
from shared import program, relative, to_path

PROJECT, TEMP, OUTSIDE, SITE = "專案", "暫存資料夾", "專案外", "GitHub"
WIDE, MAYBE = "專案，包含規格、關卡或測試", "專案，可能包含規格、關卡或測試"
# 說明的順序：越難挽回的越前面。前面這幾種是 🔴
RED_VERBS = ("合併 PR", "刪除", "丟掉沒提交的修改", "強制推送", "推送", "合併到目前的分支", "改 GitHub",
             "跳過提交前的檢查", "改提交前的檢查設定", "讓 git 不再檢查")
ORDER = (*RED_VERBS, "搬走", "修改", "寫入", "改寫提交紀錄", "撤銷提交", "併入目前的分支", "取消做到一半的",
         "改 git 設定", "執行程式", "安裝套件", "收起或放回修改", "切換分支", "提交", "從下次提交拿掉",
         "選進下次提交", "建立", "改環境變數", "跑檢查", "抓取遠端紀錄", "連到網路")
NOT_CHANGING = {"執行程式", "跑檢查", "選進下次提交", "從下次提交拿掉", "改環境變數"}     # 沒有改到那個位置
RED, YELLOW, UNSURE, LIMIT = "🔴", "🟡", "❓", 60      # 視窗一次只看得到約 3 行，盡量不超過 60 個字
HIDDEN = "$?"                                # 看不出來的內容：另一段指令的結果
NOTHING = ["/dev/null"]
Unclear = ValueError                         # 這一段不在認得的寫法裡


class File(str):
    """檔案的完整路徑。說明只顯示最後一段。"""


@dataclass
class Notes:
    secret: bool = False                     # 守門員已經判斷過：會讀出登入憑證
    done: dict[tuple[str, str], list[str]] = field(default_factory=dict)      # （動作, 在哪裡）→ 對象
    looks: list[str] = field(default_factory=list)       # 認得的查詢用了哪些程式；空字串是設定變數這類小事
    unclear: bool = False
    deletes: int = 0                         # 已經說明的刪除有幾處
    count: int = 0                           # 認出幾件事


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
    found: dict[str, tuple[str, File]] = field(default_factory=dict)          # find 找到的檔案

    def say(self, verb: str, where: str, target: str = "") -> None:
        if verb in NOT_CHANGING and where in (WIDE, MAYBE):
            where = PROJECT
        names = self.notes.done.setdefault((verb, where), [])
        self.notes.count += 1
        if target and target not in names:
            names.append(target)

    def look(self, name: str = "") -> None:
        self.notes.count += 1
        if name not in self.notes.looks:
            self.notes.looks.append(name)

    def file(self, verb: str, words: list[str]) -> None:
        """會動到的檔案。看不出檔名時照樣說出動作，另外記下「看不懂」。"""
        for given in words or [HIDDEN]:
            for word in braces(given):
                if word.lower().startswith("env:"):
                    self.say("改環境變數", "這次執行", word[4:].lstrip("/"))
                elif word.lower() not in shared.NOWHERE:
                    self.say(verb, *self.locate(word))

    def delete(self, words: list[str]) -> None:
        self.notes.deletes += 1
        self.file("刪除", words)

    def go(self, folder: str) -> None:
        folder = shared.expand_known(folder, self.cwd or Path("?"))
        known = "$" not in folder and folder != "-" and (self.cwd is not None or Path(folder).is_absolute())
        self.notes.unclear |= not known
        self.cwd = to_path(folder, self.cwd or Path("?")) if known else None

    def locate(self, word: str) -> tuple[str, File]:
        """（在哪裡, 完整路徑）。"""
        if word in self.found:
            return self.found[word]
        if self.ps and re.match(r"(hk\w+|registry|cert|function|alias|variable):", word, re.I):
            return OUTSIDE + "，電腦設定", File(word)
        word, tail = shared.expand_known(word, self.cwd or Path("?")), ""
        hidden = re.search(r"[$`]|@內文\d|\{.*\.\.", word)
        if hidden:
            self.notes.unclear = True
            word, tail = word[:hidden.start()].rpartition("/")[0], "/看不出檔名的檔案"
        if not word or (self.cwd is None and not (word.startswith("/") or Path(word).is_absolute())):
            self.notes.unclear = True
            return "看不出在哪裡", File("" if tail else word)
        path = Path(os.path.normpath(to_path(word, self.cwd or Path("/"))))
        shown, rel = path.as_posix(), relative(path, self.project)
        if rel == ".":
            return WIDE, File("整個專案" + tail)
        if rel is not None:
            wild = re.search(r"[*?[]", rel)
            base = rel[:wild.start()].rpartition("/")[0] if wild else rel     # 萬用字元前面的資料夾
            if not base:
                return MAYBE, File(rel + tail)
            kind = self.gate(base) or ("測試" if re.match(r"tests(/|$)", base) else "")
            return PROJECT + (f"的{kind}" if kind else ""), File(rel + tail)
        if shared.contains_project(path, self.project):
            return OUTSIDE + "，包含整個專案", File(shown + tail)
        temp = relative(path, Path(tempfile.gettempdir()))
        temp = temp or re.search(r"^(\w:)?/tmp(/|$)|/appdata/local/temp/", shown, re.I)
        return TEMP if temp else OUTSIDE, File(shown + tail)

    def here(self) -> str:
        where, _ = self.locate(".")
        return PROJECT if where.startswith(PROJECT) and not where.startswith(OUTSIDE) else where


def braces(word: str) -> list[str]:
    """{a,b}.md 就是 a.md 和 b.md。"""
    m = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", word)
    if not m or len(word) > 500:
        return [word]
    return [w for one in m.group(1).split(",") for w in braces(word[:m.start()] + one + word[m.end():])]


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
            options[key] = args.pop(0) if key in takes and not eq and args else value
        else:
            for n, letter in enumerate(word[1:], 2):
                options["-" + letter] = ""
                if "-" + letter in takes:
                    options["-" + letter] = word[n:] or (args.pop(0) if args else "")
                    break
    return options, words


def pick(options: dict[str, str], names: str) -> list[str]:
    return [options[n] for n in names.split() if n in options]


# ---- 改檔案的程式 ----

DELETES = {"rm", "rmdir", "unlink", "del", "erase", "rd", "ri", "remove-item"}
PS_NAMES = {
    **dict.fromkeys(("copy-item", "copy", "cpi"), "cp"), **dict.fromkeys(("move-item", "move", "mi"), "mv"),
    **dict.fromkeys(("rni", "ren"), "rename-item"), "ni": "new-item", "md": "mkdir",
    **dict.fromkeys(("sc", "add-content", "ac", "out-file", "clear-content", "clc", "set-itemproperty", "sp",
                     "tee-object", "tee"), "set-content")}
PS_PATHS = ("path", "literalpath", "filepath", "name", "newname", "destination")
PS_SWITCHES = {"force", "recurse", "append", "nonewline", "passthru", "whatif", "confirm", "verbose", "noclobber"}
PS_VALUES = {"value", "encoding", "itemtype", "type", "erroraction", "ea", "warningaction", "filter", "include",
             "exclude", "inputobject", "width", "target"}


def ps_words(args: list[str], notes: Notes) -> tuple[dict[str, list[str]], list[list[str]]]:
    """PowerShell 的參數：（有名稱的路徑, 沒有名稱的字，用逗號隔開的算同一組）。參數名稱可以縮寫。"""
    named, groups = {}, []
    args = re.sub(r",\0", ",", "\0".join(args)).split("\0") if args else []
    every = {*PS_PATHS, *PS_SWITCHES, *PS_VALUES}
    while args:
        word = args.pop(0)
        if not re.match(r"-[a-z]", word, re.I):
            groups.append([w for w in word.split(",") if w])
            continue
        key, _, value = word[1:].lower().partition(":")
        hits = {key} if key in every else {n for n in every if n.startswith(key)}
        if hits and hits <= PS_SWITCHES:
            continue
        value = value or (args.pop(0) if args else "")
        if len(hits) == 1 and hits <= set(PS_PATHS):
            named[hits.pop()] = [w for w in value.split(",") if w]
        elif not hits or not hits <= PS_VALUES:
            notes.unclear = True             # 不認得的參數
    return named, groups


def ps_change(name: str, args: list[str], spot: Spot) -> None:
    named, groups = ps_words(args, spot.notes)
    path = next((named[n] for n in PS_PATHS[:3] if n in named), None) or (groups.pop(0) if groups else [])
    second = groups[0] if groups else []
    if name in DELETES:
        spot.delete(path + sum(groups, []))
    elif name in ("cp", "mv"):
        spot.file("寫入", named.get("destination") or second)
    elif name == "rename-item":
        folder = "".join(path[:1]).rpartition("/")[0]
        spot.file("寫入", [f"{folder}/{new}".lstrip("/") for new in named.get("newname") or second])
    elif name == "new-item":
        spot.file("寫入", ["/".join([p, *named.get("name", [])]) for p in path] or named.get("name", []))
    elif name in ("mkdir", "set-content"):
        spot.file("建立" if name == "mkdir" else "寫入", path)
    else:
        raise Unclear
    if name in ("mv", "rename-item"):
        spot.file("搬走", path)


def change_files(name: str, args: list[str], spot: Spot) -> None:
    if spot.ps:
        return ps_change(name, args, spot)
    options, words = parse(args, {"touch": "-d -r -t", "truncate": "-s -r --size", "mkdir": "-m"}.get(
        name, "-t --target-directory -S" if name in ("cp", "mv", "ln") else ""))
    if name in DELETES:
        spot.delete(words)
    elif name in ("cp", "mv", "ln"):
        into = pick(options, "-t --target-directory")
        spot.file("寫入", into or words[1:][-1:])
        if name == "mv":
            spot.file("搬走", words if into else words[:-1])
    elif name in ("chmod", "chown"):
        spot.file("修改", words[1:])
    elif name in ("mkdir", "tee", "touch", "truncate"):
        spot.file("建立" if name == "mkdir" else "寫入", words)
    else:
        raise Unclear                        # dd、patch、rsync、robocopy……：看不出改哪裡


SED_PART = re.compile(r"s([^\w\s\\])(?:\\.|(?!\1)[^\\])*\1(?:\\.|(?!\1)[^\\])*\1[gpI\d]*|/(?:\\.|[^/\\])*/I?")


def do_sed(name: str, args: list[str], spot: Spot) -> None:
    options, words = parse([re.sub(r"^(--in-place|-i).*", "-i", a) for a in args], "-e -f")
    scripts = pick(options, "-e") or [words.pop(0) if words else HIDDEN]
    if "-i" in options:
        spot.file("修改", words)
    if "-f" in options or not re.fullmatch(r"[\d$,!{};\s=pPdDnNgGhHxq]*", SED_PART.sub("", ";".join(scripts))):
        raise Unclear                        # sed 也有寫檔案、執行程式的寫法
    spot.look("sed")


def do_find(name: str, args: list[str], spot: Spot) -> None:
    split = next((n for n, a in enumerate(args) if a.startswith(("-", "(", "!"))), len(args))
    if any(a.startswith(("-ok", "-fprint", "-fls", "-execdir")) for a in args) or args.count("-exec") > 1:
        spot.notes.unclear = True
    for number, root in enumerate(args[:split] or ["."]):
        where, path = spot.locate(root)
        where = MAYBE if where == WIDE and "-name" in args else where
        spot.found[f"找到的檔案#{number}"] = (where, File(f"{path}/找到的檔案"))
        if "-exec" in args:
            inner = [w.replace("{}", f"找到的檔案#{number}") for w in args[args.index("-exec") + 1:]]
            end = next((n for n, w in enumerate(inner) if w in (";", "+", "\\")), len(inner))
            run(inner[:end] or [HIDDEN], spot)
    if "-delete" in args:
        spot.delete(list(spot.found))
    spot.look("find")


# ---- 檢查工具、執行程式、安裝套件 ----

CHECKERS = {"pytest", "ruff", "mutmut", "bandit", "pip-audit", "zizmor", "gitleaks", "semgrep"}
OUTS = ("--out --output -o --output-file --report-path --junitxml --junit-xml --cucumberjson --log-file --html "
        "--json-output")
CHECK_VALUED = OUTS + " -k -m -p -c -f -x --tb --rootdir --basetemp --config --format --select --cov-report"
CHECK_ACTS = re.compile(r"--([\w-]*(update|rewrite|regen)|add-noqa|inline-snapshot|cache-clear|basetemp)")
CHECK_SUBS = {"ruff": ("check", "format"), "mutmut": ("run", "results", "show", "export-cicd-stats")}


def do_check(name: str, args: list[str], spot: Spot) -> None:
    options, words = parse(args, CHECK_VALUED)
    if name == "pytest" and ({"-o", "--override-ini"} & set(options) or options.get("-p", "no:")[:3] != "no:"
                             or options.get("-c", "") not in ("", "pyproject.toml", "/dev/null")):
        raise Unclear                        # 會載入別的程式
    if words[:1] and words[0] not in CHECK_SUBS.get(name, words):
        raise Unclear
    spot.notes.unclear |= any(CHECK_ACTS.fullmatch(o) for o in options)
    if shared.FIX_OPTIONS & set(options) or (words[:1] == ["format"] and not {"--check", "--diff"} & set(options)):
        spot.file("修改", words[1:] or ["."])
    for path in [w.split("::")[0] for w in words if re.search(r"[/.]", w)] or ["."]:
        spot.say("跑檢查", re.split("，|的", spot.locate(path)[0])[0], name)
    reports = re.findall(r"--cov-report[= ]\w+:(\S+)", " ".join(args))
    spot.file("寫入", [*pick(options, OUTS), *reports] or NOTHING)


def only_reads(code: str) -> bool:
    """一小段 Python 程式：叫到的每個動作都認得，而且只有讀取、計算、印出來。"""
    code = re.sub(r"\bstd(out|err)\.write\(", "print(", code)
    modules = {m.split(".")[0] for m in re.findall(r"\b(?:import|from)\s+([\w.]+)", code)}
    called = {name.lower() for name in re.findall(r"(\w+)\s*\(", code)}
    unsure = re.search(r"\bopen\s*\(|\.replace\s*\(|\bimport\b[^;\n]*,|[)\]]\s*\(", code)      # 也可能是寫入、改名
    return not (unsure or shared.CODE_WRITES.search(code) or modules - sys.stdlib_module_names - {"yaml"}
                or called - set(shared.READ_CALLS) or set(re.findall(r"\w+", code)) & set(shared.WRITE_CALLS))


def do_interpreter(name: str, args: list[str], spot: Spot) -> None:
    """python、node、bash、pwsh……：執行一支程式檔，或寫在指令裡的一小段。"""
    while args and re.fullmatch(r"-[BIuXW]|-Xutf8|-3(\.\d+)?|-NoProfile", args[0]):
        args = args[2 if args[0] in ("-X", "-W") else 1:]
    first, inner = args[0] if args else "-", copy(spot)
    inner.ps = name in ("pwsh", "powershell")
    code = spot.fed if first == "-" else " ".join(args[1:] if inner.ps else args[1:2])
    if name == "cmd":
        raise Unclear
    if first == "-m" and "".join(args[1:2]) in CHECKERS:
        run(args[1:], spot)
    elif re.fullmatch(r"-|-[a-z]*[cep]|-command", first, re.I) and name in shared.SHELLS and code:
        read(code, inner)
    elif re.fullmatch(r"-|-[cep]", first) and code:
        python = name.startswith("py")
        spot.say("執行程式", "寫在指令裡", f"一小段 {'Python' if python else name} 程式")
        spot.notes.unclear |= not python or (first != "-" and "$" in code) or not only_reads(code)
    elif re.fullmatch("-|-[cep]", first):
        spot.say("執行程式", "從別處接進來", "看不到內容的程式")
        spot.notes.unclear = True
    elif not first.startswith(("-", "/")) or "/" in first[1:]:
        spot.file("執行程式", [first])
        spot.file("寫入", pick(parse(args, "--out")[0], "--out") or NOTHING)
    else:
        raise Unclear


UV_FLAGS = {"--no-project", "--isolated", "--quiet", "-q", "-v", "--no-sync", "--locked", "--frozen", "--all-groups"}


def do_uv(name: str, args: list[str], spot: Spot) -> None:
    sub, args = ("run", args) if name == "uvx" else ("".join(args[:1]), args[1:])
    if sub == "run":
        spot = copy(spot)
        while args and args[0].startswith("-") and args[0] != "-":
            option, value = args[0], "".join(args[1:2])
            known = option in UV_FLAGS | {"--group", "--only-group", "--python"}
            if option in ("--with", "--from", "--with-requirements"):
                spot.say("安裝套件", "uv 的暫存區", value)
            elif option == "--directory":
                spot.go(value)
            else:
                spot.notes.unclear |= not known          # 不認得的選項：先跳過，後面執行什麼還是要說
            args = args[1 if option in UV_FLAGS or "=" in option else 2:]
        run(["python", *args] if args and re.search(r"^-$|\.py$", args[0]) else args or [HIDDEN], spot)
    elif sub in ("lock", "export"):
        spot.file("寫入", ["uv.lock"] if sub == "lock" else pick(parse(args, "-o")[0], "-o") or NOTHING)
        spot.look("uv " + sub)
    elif [sub, *args][:1 + (sub == "pip")] in (["sync"], ["pip", "install"]) and not re.search(
            "--(target|prefix|system|directory|project)", " ".join(args)):       # 這幾種會裝到別的地方
        spot.say("安裝套件", spot.here())
    else:
        raise Unclear


# ---- git 和 GitHub ----

GIT_READS = set("""status log show blame ls-files ls-tree ls-remote rev-parse check-ignore merge-base cat-file
    shortlog describe rev-list for-each-ref show-ref diff grep version count-objects check-attr diff-tree""".split())
GIT_READ_PAIRS = {"stash list", "stash show", "worktree list", "remote", "remote -v", "clean -n", "clean --dry-run"}
GIT_SAFE = re.compile(r"(core\.(quotepath|autocrlf|eol|safecrlf)|user\.(name|email)|color\.\w+)=")
GIT_ODD = re.compile(r"(^| )--(ou(?!tput( |$))|ext-diff|textconv|upload|receive|exec|op)|(^| )\$|\{.*,")
GIT_LISTS = {"-a", "-r", "-v", "-l", "-n", "--list", "--show-current", "--merged", "--no-merged", "--all", "--sort"}
GIT_REPO = {"pull": "併入目前的分支", "cherry-pick": "併入目前的分支", "merge": "合併到目前的分支",
            "revert": "撤銷提交", "commit": "提交", "switch": "切換分支", "checkout": "切換分支",
            "stash": "收起或放回修改", "rebase": "改寫提交紀錄", "reset": "改寫提交紀錄", "fetch": "抓取遠端紀錄"}
GIT_FILES = {"add": "選進下次提交", "update-index": "選進下次提交", "rm": "刪除", "restore": "丟掉沒提交的修改"}
GIT_TEXT = "-m -F --message --file --author"               # 後面接的是說明文字，不是檔名或指令
GIT_VALUED = {"restore": " -s --source", "checkout": " -b -B", "switch": " -c -C", "commit": " -c -C --date",
              "merge": " -s -X", "clone": " -b --branch --depth", "worktree": " -b -B"}


def do_git(name: str, args: list[str], spot: Spot) -> None:
    spot = copy(spot)
    while args and args[0].startswith("-"):
        value = "".join(args[1:2])
        if args[0] == "-C" and value:
            spot.go(value)
        elif args[0] == "-c" and re.match(r"core\.hookspath=", value, re.I):
            spot.say("跳過提交前的檢查", spot.here())
        elif not (args[0] == "--no-pager" or args[0] == "-c" and GIT_SAFE.match(value)):
            raise Unclear
        args = args[1 if args[0] == "--no-pager" else 2:]
    sub, rest = args[0] if args else "", args[1:]
    options, words = parse(rest, GIT_TEXT + GIT_VALUED.get(sub, "") + " --output")
    values = [v for k, v in options.items() if k not in GIT_TEXT.split()]
    if GIT_ODD.search(" ".join([*options, *values, *words])) or (sub == "grep" and "-O" in options):
        spot.notes.unclear = True            # 可能會寫檔案、執行別的程式
    if sub in GIT_READS or " ".join(args[:2]) in GIT_READ_PAIRS:
        spot.file("寫入", pick(options, "--output") or NOTHING)
        return spot.look("git " + sub)
    here, named = spot.here(), " ".join(words)
    if "--no-verify" in options or (sub == "commit" and "-n" in options):
        spot.say("跳過提交前的檢查", here)
    if sub in ("merge", "rebase", "cherry-pick", "revert") and {"--abort", "--quit"} & set(options):
        spot.say("取消做到一半的", here, sub)
    elif sub == "push":
        git_push(options, words, spot)
    elif sub in ("branch", "tag"):
        kind = "分支 " if sub == "branch" else "標籤 "
        if {"-d", "-D", "--delete"} & set(options):
            spot.notes.deletes += "--delete" in options
            spot.say("刪除", here, kind + named)
        elif set(options) <= GIT_LISTS and (options or not words):
            spot.look("git " + sub)
        elif words and set(options) <= ({"-a", "-m"} if sub == "tag" else set()):
            spot.say("建立", here, kind + words[0])
        else:
            raise Unclear
    elif sub == "clean" or (sub == "stash" and words[:1] in (["drop"], ["clear"])):
        spot.notes.deletes += sub == "clean"
        spot.say("刪除", here, "沒有加入 git 的檔案" if sub == "clean" else "收起來的修改")
    elif sub == "worktree" and words[:1] == ["remove"]:
        spot.delete(words[1:2])
    elif sub == "clone" or (sub == "worktree" and words[:1] == ["add"]):
        spot.file("寫入", words[1:2] or ["下載的專案"])
    elif sub == "config":
        git_config(options, words, spot)
    elif sub in GIT_FILES:
        git_files(sub, options, words, spot)
    elif sub in ("reset", "switch", "checkout"):
        git_move(sub, options, words, rest[rest.index("--") + 1:] if "--" in rest else [], spot)
    elif sub in GIT_REPO and "-x" not in options:
        spot.say("改寫提交紀錄" if "--amend" in options else GIT_REPO[sub], here, "" if sub == "commit" else named)
    else:
        raise Unclear


def git_push(options: dict, words: list[str], spot: Spot) -> None:
    gone = {"-d", "--delete"} & set(options) or any(w.startswith(":") for w in words[1:])
    forced = {"-f", "--force", "--force-with-lease"} & set(options) or any(w.startswith("+") for w in words)
    where = "遠端" + (f" {short(words[0])}" if words and words[0] != "origin" else "")
    every = "全部分支" if "--all" in options else "標籤" if "--tags" in options else "目前的分支"
    target = " ".join(words[1:]) or every
    if {"--mirror", "--prune"} & set(options):
        spot.say("刪除", where, "多出來的分支")
    spot.notes.deletes += len({"--delete", "--prune"} & set(options))
    spot.say("刪除" if gone else "強制推送" if forced else "推送", where, ("分支 " if gone else "") + target)


def git_config(options: dict, words: list[str], spot: Spot) -> None:
    asks = len(words) == 1 and "." in words[0] and set(options) <= {"--global", "--local"}       # 只寫名稱是查詢
    if asks or {"--get", "--list", "-l", "--get-all"} & set(options) or words[:1] in (["get"], ["list"]):
        return spot.look("git config")
    words = words[words[:1] in (["set"], ["unset"]):] or [HIDDEN]
    everywhere = {"--global", "--system"} & set(options)
    verb = "改提交前的檢查設定" if words[0].lower() == "core.hookspath" else "改 git 設定"
    spot.say(verb, OUTSIDE + "，整台電腦" if everywhere else spot.here(), words[0])
    # 其他的設定，有些可以指定要執行的程式
    spot.notes.unclear |= not re.match(r"core\.(hookspath|autocrlf)$|user\.", words[0], re.I)


def git_files(sub: str, options: dict, files: list[str], spot: Spot) -> None:
    verb, given = GIT_FILES[sub], set(options)
    if "--cached" in given or ({"--staged", "-S"} & given and not {"--worktree", "-W"} & given):
        verb = "從下次提交拿掉"
    if sub == "rm":
        spot.notes.deletes += 1
    if sub == "update-index" and {"--assume-unchanged", "--skip-worktree"} & given:
        verb = "讓 git 不再檢查"
    elif sub == "update-index" and not given <= {"--chmod", "--add"}:
        raise Unclear
    spot.file(verb, files or ["."])


def git_move(sub: str, options: dict, words: list[str], files: list[str], spot: Spot) -> None:
    """reset、switch、checkout：換位置、丟掉修改，或只是從下次提交拿掉。"""
    given, target = set(options), " ".join(pick(options, "-c -C -b -B") or words)
    new = bool({"-c", "-C", "-b", "-B"} & given)
    if {"--hard", "--merge"} & given or (sub != "reset" and {"-f", "--force", "--discard-changes"} & given):
        return spot.say("丟掉沒提交的修改", spot.here(), "全部" + (f"，換到 {target}" if target else ""))
    if sub == "reset" and not {"--soft", "--keep"} & given:
        files = files or (words[1:] if words[:1] == ["HEAD"] else [])
        if files or words in ([], ["HEAD"]):
            return spot.file("從下次提交拿掉", files or ["."])
    if sub == "checkout" and not new:
        if spot.cwd is None or (not words and options):
            raise Unclear
        files = files or (words if words and (spot.cwd / words[0]).exists() else words[1:])
        if files:
            return spot.file("丟掉沒提交的修改", files)
    spot.say(GIT_REPO[sub], spot.here(), target)


GH_READS = re.compile(r"\w+ (view|list|checks|diff|status|watch|check|get)|search \w+|auth token")
GH_GROUPS = re.compile(r"(pr|issue|release|workflow|run|repo|label|secret|variable) (?!clone|checkout|download)\w+")
GH_VALUED = ("-R --repo -q --jq --json -t --title -b --body -F --body-file -B --base -H --head -L --limit -s --state "
             "-j --job --match-head-commit -X --method -f --field --raw-field --input --header")


def do_gh(name: str, args: list[str], spot: Spot) -> None:
    options, words = parse(args, GH_VALUED)
    sub, target, given = " ".join(words[:2]), " ".join(words[2:3]), set(options)
    where = SITE + "".join(f" 的 {short(r)}" for r in pick(options, "-R --repo"))
    if words[:1] == ["api"]:
        sends = {"-f", "-F", "--field", "--raw-field", "--input"} & given
        method = "".join(pick(options, "-X --method")).upper() or ("POST" if sends else "GET")
        changes = method != "GET" and (sub != "api graphql" or "--input" in given
                                       or re.search("mutation|query=@", " ".join(args)))
        merges = re.search(r"/merges?$", sub) or (changes and "mergePullRequest" in " ".join(args))
        return spot.say("合併 PR" if merges else "改 GitHub", SITE, f"{method} {sub[4:]}") if changes else spot.look(
            "gh api")
    if GH_READS.fullmatch(sub):
        return spot.look("gh " + sub)
    if not GH_GROUPS.fullmatch(sub):
        raise Unclear
    spot.notes.unclear |= "$" in target
    branch = "，並刪掉分支" if {"-d", "--delete-branch"} & given else ""
    if sub == "pr merge":
        rule = "，跳過規定" if "--admin" in given else "，檢查過了自動合併" if "--auto" in given else ""
        return spot.say("合併 PR", where, (target or "目前分支的 PR") + branch + rule)
    what = {"pr create": "開 PR", "pr comment": f"在 PR {target} 留言", "pr close": f"關掉 PR {target}{branch}",
            "pr review": f"{'核准' if {'-a', '--approve'} & given else '審查'} PR {target}"}.get(sub, f"{sub} {target}")
    if "--delete-last" in given:
        what = f"刪掉 {words[0]} {target} 的留言"
    spot.say("刪除" if sub.endswith("delete") else "改 GitHub", where, what)


# ---- 一段一段看 ----

LOOKS = shared.LOOK - {"cd", "pushd", "popd", "foreach", "foreach-object", "%", "set-location", "sl"} | {"sort", "awk"}
LOOKS_ACT = re.compile(r"awk\b.*(system|getline|print[^;}]*[>|]| -[fi])|hostname .|printf -v|date .*(-s|--set)", re.S)
PS_LOOKS = re.compile(r"(get|test|convertfrom|convertto|measure|select|sort|resolve|join|split)-\w+|"
                      r"format-(table|list|wide|custom|hex)|write-(host|output|error|warning|verbose|information)|"
                      r"try|catch|finally|elseif|in|sort|select")
PS_PROPS = set("""name basename fullname extension length count value key keys values line linenumber path directory
    lastwritetime mode exists message exception matches groups index text status id processname exitcode trim trimstart
    trimend split replace substring tostring startswith endswith contains indexof toupper tolower gettype""".split())
PS_VALUE = re.compile(r"[,@+]|@內文\d+|-(not|join|split)|-?\d[\d.]*[kmg]?b?,?|(\[[\w.\[\]]+\])*(\$[\w:]+|\$\{\w+\})?"
                      r"((\.\w+|\[[^\]]*\]|::\w+)*)(\+\+|--)?,?", re.I)
RISKY_ENV = re.compile(r"(?!PYTHON(UTF8|IOENCODING|DONTWRITEBYTECODE)=|GIT_(TERMINAL_PROMPT|OPTIONAL_LOCKS)=|"
                       r"GH_TOKEN=|PATH=\$PATH:)"
                       r"(PATH|HOME|IFS|ENV|HUSKY|SKIP|LEFTHOOK\w*|\w*(PAGER|EDITOR)|(BASH|GIT|GH|PY|NODE|LD|UV|PIP|NPM)\w*)=")
HANDLERS = {"find": do_find, "sed": do_sed, "git": do_git, "gh": do_gh, "uv": do_uv, "uvx": do_uv,
            **dict.fromkeys(CHECKERS, do_check), **dict.fromkeys(shared.SHELLS, do_interpreter)}


def ps_value(args: list[str], spot: Spot) -> None:
    """PowerShell 的算式（$x.Name -like …）：只認得取值和比較。"""
    names = re.findall(r"(?<!:)\.([A-Za-z]\w*)", re.sub(r"^\[[^\]]*\]", "", args[0]))
    if (not PS_VALUE.fullmatch(args[0]) or {n.lower() for n in names} - PS_PROPS
            or (args[1:] and not re.match(r"[-+*/%?=,.<>]|in$|\d", args[1]))):
        raise Unclear
    spot.look()


def run(args: list[str], spot: Spot) -> None:
    """一個程式和它的參數。"""
    if " " in args[0] and not args[0].lower().endswith(".exe"):
        args = [*args[0].split(), *args[1:]]             # 變數裡放了整個指令
    name, rest = program(args[0]), args[1:]
    name = PS_NAMES.get(name, name) if spot.ps else name
    if args[0] in (".", "source"):
        spot.file("執行程式", rest[:1])
    elif spot.ps and re.match(r"[$\-\[\]@\"',+\d]|\.\w", args[0]):
        ps_value(args, spot)
    elif "$" in args[0]:
        raise Unclear
    elif "/" in args[0] and not re.search(r"/\.venv/scripts/\w+(\.exe)?$|^/(usr/)?bin/", shared.norm(args[0])):
        spot.file("執行程式", [args[0]])
    elif rest in (["--version"], ["-V"], ["version"], ["--help"]):
        spot.look(name)
    elif name in ("cd", "pushd", "set-location", "sl"):
        spot.go(next((a for a in rest if a == "-" or not a.startswith("-")), "~"))
        spot.maybe = spot.cwd is not None and not spot.cwd.is_dir()
        spot.look()
    elif name == "curl":
        options, words = parse(rest, "-o -w -D")
        spot.file("寫入", [f for f in pick(options, "-o -D") if f != "-"] or NOTHING)
        if set(options) - set("-s -S -L -f -I -o -w -D".split()):
            raise Unclear                    # 可能會把資料送出去，不細分
        spot.say("連到網路", "讀取資料", re.sub(r"^\w+://", "", "".join(words[:1])).partition("/")[0])
    elif shared.also_writes(name, rest):
        spot.file("寫入", shared.also_writes(name, rest))
    elif name in HANDLERS or shared.INTERPRETER.match(name):
        HANDLERS.get(name, do_interpreter)(name, rest, spot)
    elif name in shared.WRITERS | shared.COPIERS | {"mkdir", "rename-item", "new-item"}:
        change_files(name, rest, spot)
    elif name == "xargs":
        placed = "{}" in " ".join(rest)      # -I{}：檔名放在寫了 {} 的地方，不是最後面
        inner = [w.replace("{}", HIDDEN) for w in shared.after_options(rest, shared.XARGS_OPTIONS_WITH_VALUE)]
        run([*inner, *[HIDDEN] * (not placed or not inner)], spot)
    elif spot.ps and name in ("foreach", "foreach-object", "%"):          # % Delete：用名稱叫出動作
        if any(not re.match(r"-(process|begin|end)$", a, re.I) and a.lower() not in PS_PROPS for a in rest):
            raise Unclear
        spot.look()
    elif (name in LOOKS or (spot.ps and PS_LOOKS.fullmatch(name))) and not LOOKS_ACT.match(" ".join([name, *rest])):
        spot.look(name)
    else:
        raise Unclear


# 看不見、容易看錯，或 Bash 和 PowerShell 解讀不同的字；Bash 的函式定義；PowerShell 的區塊註解
ODD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\xa0\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\ue000-\uf8ff"
                 "\ufeff]|\\\\\r|\r(?!\n)")
ODD_FOR = {False: re.compile(r"(^|[\s;])\w+\s*\(\)\s*\{|(^|[\s=])\$'"),
           True: re.compile("[\u2018-\u201e]|(^|\\s)[\u2013-\u2015]\\S|--%|<#")}
NET_READS = re.compile(r"(read|exists|get|utf|ascii|min|max|round|join|combine|parse|now|isnull|outputencoding)", re.I)
# 提交訊息常見的寫法："$(cat <<'EOF' … EOF)"。結尾的字有加引號，裡面全部只是文字
LONG_TEXT = re.compile(r"\"\$\(cat <<-?[ \t]*(['\"])(\w+)\1\n((?:(?![ \t]*\2[ \t]*\n).*\n)*)\2\n\s*\)\"")


def without_text(cmd: str) -> str:
    return LONG_TEXT.sub('"文字"', cmd.replace("\r\n", "\n"))


def ps_text(found: re.Match) -> str:
    """PowerShell 引號裡的字，在一句話的開頭或等號後面時只是文字，不是要執行的程式。"""
    before = found.string[:found.start()].rstrip()
    starts = before[-1:] in ("", ";", "(", "|", "=") or re.search(r"(^|[\s;{(])return$", before, re.I)
    return ("echo " if starts else "") + found.group()


def read(cmd: str, spot: Spot, depth: int = 0) -> None:
    """一整段指令：某一段看不懂就記下來，其他的照樣看。"""
    notes, cmd = spot.notes, cmd if spot.ps else without_text(cmd)
    notes.unclear |= bool(ODD.search(cmd) or ODD_FOR[spot.ps].search(cmd))
    text, bodies = shared.flatten(re.sub(r"<#.*?#>", " ", cmd, flags=re.S) if spot.ps else cmd, spot.ps)
    if spot.ps:
        text = re.sub(r"(\$[\w:]+) *\+?=(?!=)", r"\1 = ", re.sub("`.", "_", text.replace("\\", "/")))
        text = re.sub(r"'[^']*'|\"[^\"]*\"", ps_text, text)
        notes.unclear |= any(not NET_READS.match(m) for m in re.findall(r"::(\w+)", text))
    else:
        text = re.sub(r"[<>]\(", "$(", text)
    inner = dict(enumerate(shared.substitutions(text)))
    for n, piece in inner.items():           # $( ) 和反引號裡的指令，執行到那一段時另外看
        text = text.replace(f"$({piece})", f"{HIDDEN}{n}").replace(f"`{piece}`", f"{HIDDEN}{n}")
    pieces = shared.split(text)
    if depth > 4 or pieces is None:
        notes.unclear = True
        return
    pieces = [(sign, shared.program_first(part, spot.ps)) for sign, part in pieces]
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
        for i in {int(i) for i in re.findall(r"@內文(\d+)", words) if int(i) < len(bodies)}:
            hidden += shared.substitutions(bodies[i][0]) if bodies[i][1] else []
        for piece in hidden:
            if not re.fullmatch(r"\([\w\s$+*/%-]*\)", piece):            # $((1+2)) 只是算術
                read(piece, copy(spot), depth + 1)
        # 符號和寫入檔案黏在一起，或 PowerShell 的 & $x：看不出實際做什麼
        called = spot.ps and re.search(r"(^|[^&])&$", sign) and words.startswith("$")
        notes.unclear |= bool(re.search("[<>]", sign) or called)
        if part and re.search(r"\)\d?>+$", sign):
            spot.file("寫入", part[:1])      # ( … )>檔案
        elif part:
            keep = part[1:2] == ["="]        # $x = …：左邊是變數的名稱，不要換成內容
            part = part[:keep] + [shared.fill(w, known) for w in part[keep:]]
            try:
                segment(part, bodies, spot, "|" in (sign[:1], pieces[n + 1][0]) and not spot.ps)
            except Unclear:
                notes.unclear = True
    notes.unclear |= bool(inner)             # 有沒看到的，就不能說看懂了


def segment(part: list[str], bodies: list, spot: Spot, piped: bool) -> None:
    given, count = part[:len(part) - len(shared.command_part(part))], spot.notes.count
    if spot.ps and part[1:2] == ["="]:       # $x = 指令
        given = [part[0].removeprefix("$env:") + "=" if part[0].startswith("$env:") else ""]
        part = part[2:] if part[2:3] != ["echo"] else []             # 右邊只是文字
    args, outs, ins = shared.redirects(shared.command_part(part))
    spot.file("寫入", outs or NOTHING)
    given += args[1:] if args[:1] == ["export"] else []
    if any(RISKY_ENV.match(w) for w in given):
        spot.notes.unclear = True            # 環境變數不是檔案；但這幾種會換掉後面要執行的程式
    if not args or args[0] in ("for", "select", "}", "{", "1", "2"):
        return spot.look() if given or args else None
    inner = copy(spot)
    fed = [int(i[3:]) for i in ins if re.fullmatch(r"@內文\d+", i)]
    inner.fed = bodies[fed[0]][0] if fed and fed[0] < len(bodies) else None
    run(args, inner)
    if not piped:                            # 管線裡換資料夾不算
        spot.cwd, spot.maybe = inner.cwd, inner.maybe
    spot.notes.unclear |= spot.notes.count == count      # 什麼都沒認出來


# ---- 寫成給人看的一行 ----

# 看不懂的時候，出現這些字就是 🔴。刪除的字比說明列出來的多，也算
DELETE_WORDS = re.compile(
    r"(?<![\w.-])(rm|rmdir|unlink|shred|remove-item|clean)(?=[\s\"'`;)]|$)|"          # 指令
    r"(?:^|[;&|({\"'/]|/[ck]\s)\s*(?:del|erase|rd|ri)\s|"                             # 太短的字，只看一句話的開頭
    r"(?<![\w.-])(remove-itemproperty|clear-(item|recyclebin))(?![\w-])|"
    r"(?<![\w-])--?(clear|remove-(source-)?files|basetemp)(?![\w-])|/(mir|purge)\b|"  # 選項
    r"(?<![\w])(delete|remove|uninstall|purge|prune|destroy|format-volume)(?![\w-])|"
    r"rmtree|unlink(sync)?\(|rmsync|rmdir\(", re.I | re.M)
DANGERS = (
    ("可能會推送", re.compile(r"(?<![\w.-])(?<!stash )push(?![\w-])", re.I), ("推送", "強制推送")),
    ("可能會合併", re.compile(r"(?<![\w-])merge(?![\w-])", re.I), ("合併 PR", "合併到目前的分支")),
    ("可能會用到憑證",
     re.compile(r"(auth|access|api|gh|github|oauth)[ _-]?token|credential|password|secret", re.I), ()))


def short(target: str) -> str:
    """檔名只留最後一段，太長就留結尾。檔名是 AI 取的：說明用到的符號要換掉，不可以假裝成說明的其他部分。"""
    room = 40                                # 分支、專案名稱
    if isinstance(target, File):
        target, room = target.rstrip("/").rpartition("/")[2] or target, 24
    target = " ".join(re.sub("[｜；（）🔴🟡🟢❓]", "_", ODD.sub("", target)).split())
    return target if len(target) <= room else "…" + target[1 - room:]


def is_red(key: tuple[str, str]) -> bool:
    verb, where = key
    special = where.startswith((PROJECT + "的", PROJECT + "，", OUTSIDE))
    return verb in RED_VERBS or (special and verb not in NOT_CHANGING)


def item(notes: Notes, key: tuple[str, str], shown: int) -> str:
    """一個動作：做什麼 對象（位置）。shown 是最多列幾個名字。"""
    verb, where = key
    names, count = list(dict.fromkeys(short(t) for t in notes.done[key] if t)), len(notes.done[key])
    text = "、".join(names[:shown]) + (f" 等 {count} 個" if shown and count > min(shown, len(names)) else "")
    if verb == "改 GitHub":
        return f"{verb}（{text.strip()}{where.removeprefix(SITE).replace(' 的 ', '，')}）"
    return f"{verb} {text.strip()}".strip() + f"（{where}）"


def warnings(notes: Notes, cmd: str) -> list[str]:
    """有看不懂的部分時：出現哪些危險的字（說明已經寫過的不重複），最後一定是「看不懂」。"""
    if not notes.unclear and notes.count:
        return []
    said = {verb for verb, _ in notes.done}
    found = ["可能會刪除檔案"] if len(DELETE_WORDS.findall(cmd)) > notes.deletes else []
    found += [text for text, words, verbs in DANGERS
              if words.search(cmd) and not said & set(verbs) and (verbs or not notes.secret)]
    return [*found, "有一段看不懂會做什麼" if said or notes.secret else "看不懂會做什麼"]


def first_line(notes: Notes, cmd: str, room: int = LIMIT) -> str:
    """盡量放進 room 個字。危險的（🔴）全部要寫，放不下時可以超過；其他的放不下就寫「另外 N 件」。"""
    keys = sorted(notes.done, key=lambda key: ORDER.index(key[0]))
    red, rest = [k for k in keys if is_red(k)], [k for k in keys if not is_red(k)]
    head, maybe = ["會讀出你的登入憑證"] * notes.secret, warnings(notes, cmd)
    if not head and not keys and not maybe:
        names = [n for n in notes.looks if n]
        texts = [f"{YELLOW}查詢或顯示資料（{'、'.join(names[:n])}{f' 等 {len(names)} 種' * (n < len(names))}）"
                 for n in range(min(3, len(names)), 0, -1)]
        texts.append(YELLOW + ("查詢或顯示資料" if names else "設定變數或換資料夾"))
        return next((text for text in texts if len(text) <= room), texts[-1])
    mark, longest = RED if head or red or len(maybe) > 1 else UNSURE if maybe else YELLOW, ""
    for shown in (2, 1, 0):
        must = head + [item(notes, k, max(shown, 1)) for k in red] + maybe
        extra = [item(notes, k, shown) for k in rest]
        for n in range(len(extra), -1 if must else 0, -1):
            text = mark + "；".join([*must, *extra[:n], *[f"另外 {len(extra) - n} 件"] * (n < len(extra))])
            if len(text) <= room:
                return text
        longest = longest if must and longest else text  # 都放不下：🔴 用名字比較多的那一種
    return longest


def window(cmd: str, shell: str, cwd: Path, project: Path, protected: set[str], why: list[str], secret: bool) -> str:
    """整段說明：記號＋做什麼（位置）｜問你是因為：一句話。"""
    notes, powershell = Notes(secret), shell == "PowerShell"
    read(cmd, Spot(project, notes, lambda rel: gate_kind(rel, protected), cwd, powershell))
    cmd, why = cmd if powershell else without_text(cmd), [SECRET_WHY] * secret + why
    no_line = [re.sub(r"（第 \d+ 行）", "", w) for w in why]
    no_name = [re.sub(r"改到 .*", "改到規格或關卡", re.sub(r"改到測試 [^，]*", "改到測試", w)) for w in no_line]
    texts = [first_line(notes, cmd, LIMIT - len(because(w))) + because(w) for w in (why, no_line, no_name)]
    fits = [text for text in texts if len(text) <= LIMIT]                  # 放不下時，先省略第幾行，再省略檔名
    return fits[0] if fits else texts[1]


if __name__ == "__main__":
    asked = json.loads(sys.stdin.buffer.read())
    print(json.dumps(window(asked["cmd"], asked["shell"], Path(asked["cwd"]), Path(asked["project"]),
                            set(asked["protected"]), asked["why"], asked["secret"])))
