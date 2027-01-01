"""Claude Code 的守門員：AI 要動「規格」或「關卡」時，一定先經過人；沒經過人就被動到了，後面的修改全部先停下來。

規格（*.feature、ux/ 底下的設計檔）是人寫的合約；關卡（CI 設定、覆蓋率門檻、測試設定、套件清單、中文報表、
CLAUDE.md、這個守門員本身）是防止改 A 壞 B 的機制。AI 如果可以自己改這兩種檔案，就能「改測試讓測試通過」。

一、動作之前（PreToolUse）
  - 用編輯工具改規格或關卡 → 問人，視窗裡看得到改了什麼。
  - 用指令改規格或關卡 → 直接擋下（視窗看不清楚指令會改成什麼樣子），請 AI 改用編輯工具。
  - 更新套件鎖定檔（uv lock、npm install）→ 先在暫存資料夾試跑，列出套件增減，再問人。
  - 不確定會不會改到的程式，指令裡又提到規格或關卡 → 問人。
  - 合併 PR、一次改掉整個資料夾的 git 指令 → 問人。
  - 救不回來的動作、關掉保護、改 GitHub 的設定和金鑰（見 outward）→ 問人，不管有沒有提到規格或關卡。
  - 用指令、排程或別的對話送出使用者的關鍵字，或用指令另開 Claude → 直接擋下。
  - 在設定檔寫入「關掉所有守門員」、拿掉守門員的設定，或把設定檔改成壞掉的格式 → 直接擋下。
二、比對內容（每個動作的前後、動作失敗時、使用者送出訊息時、這一輪結束時）
  - 記得「使用者同意過的版本」。內容不一樣就擋住後續的修改，直到使用者自己打 #同意關卡 或 #還原關卡。
    所以不管用什麼方式改（先寫一支程式再執行、背景程式……），都會被發現，後面也做不下去。
  - 切換分支、合併以後，每個檔案都是同意過的版本 → 放行，顯示一行通知（列出檔名）。
    自己把檔案改回舊版本再提交，不算切換分支，一樣停下來。

同意只有三種來源：確認視窗（只算那一個檔案）、列出套件增減的視窗（結果要和列出來的一樣）、使用者自己打的 #同意關卡。
紀錄放在 .git/claude-guard/（同意過的版本）和 .claude/guard/（目前的狀態），都有檢查碼，被改過就當成沒有同意過。

擋不住的事（老實說）：AI 和使用者用的是同一個電腦帳號，刻意寫程式偽造整份紀錄和檢查碼，技術上做得到；
Claude Code 也沒有告訴守門員「這則訊息是誰送的」。完整清單在 CLAUDE.md〈守門員故障或誤擋時〉。
所以 PR 的中文報表仍然會列出改到哪些關卡，合併前要看。

守門員自己出狀況（看不懂收到的資料、程式出錯）時，一律當成「要問人」；連 Python 都跑不起來時，
由 settings.json 的指令以結束碼 2 擋下。使用者怎麼自己恢復，寫在 CLAUDE.md〈守門員故障或誤擋時〉。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from shared import (
    AGREE,
    ASK,
    BLOCK,
    EDIT_TOOLS,
    KEYWORD,
    OK,
    RESTORE,
    SHELLS,
    UNLOCK_TESTS,
    BadRecord,
    Scope,
    as_written,
    command_part,
    covers,
    expand_known,
    flatten,
    git_parts,
    judge_text,
    keywords,
    load_record,
    norm,
    only_looks,
    pre,
    program,
    program_first,
    redirects,
    relative,
    save_record,
    seal,
    segments,
    shell_of,
    substitutions,
    tell,
    tests_scope,
    to_path,
)

# ---- 哪些檔案是規格或關卡（路徑一律先轉小寫、反斜線換成 /）----
# 規格和設計：.feature、ux/ 底下的設計檔，
# 加上這個專案的設計文件（docs/UX設計.md、docs/網站規格.md、docs/ux/、docs/題庫.json）
SPEC = re.compile(r"(\.feature$|(^|/)ux/.+\.json$|(^|/)docs/(ux設計\.md$|網站規格\.md$|ux/|題庫\.json$))")
TEST_CONFIG = r"\.coveragerc|\.?pytest\.(ini|toml)|\.?ruff\.toml|setup\.cfg|tox\.ini|conftest\.py"
# 資安檢查的設定檔：提交前的檢查、整理結果的程式、各工具的排除設定
SECURITY_CONFIG = (r"\.githooks/|tools/(security\.py|eslint\.checks\.mjs)$|security-accept\.toml$|\.gitleaks\.toml$|"
                   r"\.gitleaksignore$|\.semgrepignore$|zizmor\.ya?ml$")
# 套件清單和鎖定檔、JavaScript 檢查（Biome、StrykerJS）的設定、哪些檔案不提交
PACKAGE_CONFIG = (r"package\.json|package-lock\.json|npm-shrinkwrap\.json|\.npmrc|uv\.lock|\.gitignore|"
                  r"biome\.jsonc?|\.?stryker\.(conf|config)\.(json|js|mjs|cjs)")
GATES = re.compile(
    r"(^|/)(\.github/workflows/|\.claude/|pyproject\.toml$|tools/report\.py$|tools/spec_mutation\.py$|"
    r"tools/eol_check\.py$|claude\.md$|" + SECURITY_CONFIG
    + r"|(" + TEST_CONFIG + r"|" + PACKAGE_CONFIG + r")$)"
)
# 守門員和測試鎖自己的紀錄：AI 用任何工具都不可以改，同意也不行
RECORD = re.compile(r"(^|/)(\.claude/(guard|test-lock)|claude-guard)(/|$)")
# 指令裡提到這些字，就當成「可能動到規格或關卡」
MENTION = re.compile(
    r"\.feature|(^|[^a-z0-9])ux/|\.github|\.claude|pyproject\.toml|report\.py|spec_mutation\.py|eol_check\.py|"
    r"guard\.py|test_lock\.py|claude-guard|settings(\.local)?\.json|claude\.md|"
    r"ux設計|網站規格|題庫\.json|\.githooks|security\.py|eslint\.checks|security-accept|\.gitleaks|\.semgrepignore|zizmor\.ya?ml|"
    + TEST_CONFIG + "|" + PACKAGE_CONFIG
)


def is_protected(path: str) -> bool:
    p = norm(path)
    return bool(SPEC.search(p) or GATES.search(p))


def gate_scope(project: Path, protected: set[str], restoring: bool = False, lock: bool = False) -> Scope:
    """lock：測試鎖的紀錄也列進清單。"""
    records = {".git/claude-guard/approved.json", ".claude/guard/state.json"}
    if lock:
        records |= {f".claude/test-lock/{name}" for name in ("unlocked", "baseline.json", "state.json")}
        records |= {f".claude/test-lock/{p.name}" for p in (project / ".claude/test-lock").glob("unlock-*.diff")}
    return Scope(project, set(protected) | records, lambda p: is_protected(p) or bool(RECORD.search(norm(p))), MENTION,
                 restoring=restoring)


def judge_gates(cmd: str, shell: str, cwd: Path, project: Path, protected: set[str], restoring: bool
                ) -> tuple[int, Scope]:
    """清單有沒有測試鎖的紀錄，結果可能不同（檔名藏在變數裡時，列進去反而比較鬆）：兩種都看，取比較嚴的。"""
    found = []
    for lock in (False, True):
        scope = gate_scope(project, protected, restoring, lock)
        found.append((judge_text(cmd, shell, cwd, scope), scope))
        if found[-1][0] == BLOCK:
            break
    return max(found, key=lambda pair: pair[0])


# ---- 套件鎖定檔：先試跑，列出套件增減 ----

LOCKS = {"uv.lock": ("pyproject.toml", ".python-version"), "package-lock.json": ("package.json", ".npmrc")}
LOCK_OPTIONS = {"uv": {"--upgrade", "-U", "--quiet", "-q", "--upgrade-package", "-P"},
                "npm": {"--ignore-scripts", "--package-lock-only", "--no-audit", "--no-fund"}}


def packages(text: str, name: str) -> dict[str, set[str]]:
    """鎖定檔裡有哪些套件、哪些版本。"""
    found: dict[str, set[str]] = {}
    if name == "uv.lock":
        pairs = [(p["name"], p.get("version", "")) for p in tomllib.loads(text).get("package", [])]
    else:
        pairs = [(key.rsplit("node_modules/", 1)[-1], info.get("version", ""))
                 for key, info in json.loads(text).get("packages", {}).items() if key]
    for package, version in pairs:
        found.setdefault(package, set()).add(version)
    return found


def package_changes(before: str, now: str, name: str) -> str:
    try:
        old, new = packages(before, name) if before.strip() else {}, packages(now, name)
    except (ValueError, KeyError, AttributeError, TypeError):
        return "看不懂新的內容，沒辦法列出套件增減。不確定就拒絕。"
    lines = []
    for package in sorted(old.keys() | new.keys()):
        a, b = "、".join(sorted(old.get(package, ()))), "、".join(sorted(new.get(package, ())))
        if package not in old:
            lines.append(f"- 新增 {package} {b}")
        elif package not in new:
            lines.append(f"- 移除 {package} {a}")
        elif a != b:
            lines.append(f"- 換版本 {package} {a} → {b}")
    return "\n".join(lines) or "- 套件和版本都沒有增減（只有其他內容改變）"


def run_tool(args: list[str], folder: str) -> None:
    subprocess.run([shutil.which(args[0]) or args[0], *args[1:]], cwd=folder, check=True, capture_output=True,
                   timeout=100)


def lock_command(cmd: str, shell: str, cwd: Path, project: Path) -> tuple[str, list[str], Path] | None:
    """單純更新鎖定檔的指令（uv lock、npm install，不指定套件名稱）：回傳（鎖定檔, 試跑的指令, 資料夾）。"""
    text, _ = flatten(cmd, shell == "PowerShell")
    parts = segments(text.replace("\\", "/") if shell == "PowerShell" else text) or []
    if len(parts) == 2 and parts[0][0] == "cd" and len(parts[0]) == 2:
        cwd, parts = to_path(expand_known(parts[0][1], cwd), cwd), parts[1:]
    if len(parts) != 1 or relative(cwd, project) is None:
        return None
    args, outs, _ = redirects(parts[0])
    name, rest = program(args[0]) if args else "", args[1:]
    if outs or name not in LOCK_OPTIONS or rest[:1] not in ([["lock"]] if name == "uv" else [["install"], ["i"]]):
        return None
    options = [a for i, a in enumerate(rest[1:], start=1) if rest[i - 1] not in ("--upgrade-package", "-P")]
    if not set(options) <= LOCK_OPTIONS[name]:
        return None
    if name == "uv":
        return "uv.lock", ["uv", *rest], cwd
    return "package-lock.json", ["npm", "install", "--package-lock-only", "--ignore-scripts"], cwd


def try_lock(name: str, args: list[str], folder: Path) -> tuple[str, str]:
    """在暫存資料夾試跑，不動到專案：回傳（套件增減, 新內容的指紋）。"""
    with tempfile.TemporaryDirectory() as temp:
        for file in (name, *LOCKS[name]):
            if (folder / file).is_file():
                shutil.copy(folder / file, temp)
        before = (folder / name).read_text(encoding="utf-8") if (folder / name).is_file() else ""
        run_tool(args, temp)
        now = (Path(temp) / name).read_bytes()
    return package_changes(before, now.decode("utf-8"), name), fingerprint(now)


# ---- 視窗裡的說明 ----

def excerpt(cmd: str) -> str:
    """指令裡提到規格或關卡的那幾行（標出第幾行），不是開頭的一小段：讓藏在後面的也看得到。"""
    lines = cmd.splitlines() or [""]
    shown = [(n, line) for n, line in enumerate(lines, 1) if MENTION.search(norm(line))]
    title = "提到規格或關卡的地方"
    if not shown:
        title, shown = "指令的開頭", list(enumerate(lines, 1))[:5]
    text = "\n".join(f"第 {n} 行：{clip(line)}" for n, line in shown[:20])
    more = f"\n……還有 {len(shown) - 20} 行也提到。" if len(shown) > 20 else ""
    return f"{title}（指令一共 {len(lines)} 行）：\n{text}{more}"


def clip(line: str) -> str:
    """一行太長時，留下提到規格或關卡的那一段。"""
    line = line.strip()
    if len(line) <= 200:
        return line
    found = MENTION.search(norm(line))
    start = max(0, found.start() - 80) if found else 0
    return ("……" if start else "") + line[start:start + 200] + ("……" if start + 200 < len(line) else "")


# ---- 會不會讀出登入憑證：認得的寫法一定問人（這是「決定」的一部分，不靠說明程式）----

SECRET_FILE = re.compile(
    r"(\.git-credentials|/\.claude/\.credentials\.json|/\.aws/credentials|/[._]netrc|/\.pypirc|/\.cred[^/]*\*|"
    r"/(\.config/gh|github cli)/hosts\.yml|/\.docker/config\.json|/\.ssh/id_[^./]+)$", re.I)
SECRET_VAR = re.compile(r"\$(env:)?\{?(GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN)\b")
SECRET_TEXT = re.compile(r"auth\s+token|--show-token|credential\s+fill|\.git-credentials|\.credentials\.json", re.I)
PRINTS = {"echo", "printf", "printenv", "write-output", "write-host"}
NOT_READING = re.compile(r"ls|echo|printf|test|\[+|stat|find|rm|cd|wc|touch|mkdir|(test|write|remove)-.*|"
                         r"get-(child)?item")


def reads_secret(cmd: str, shell: str, depth: int = 0) -> bool:
    powershell = shell == "PowerShell"
    text, bodies = flatten(cmd.replace("\r\n", "\n"), powershell)
    if powershell:
        text = re.sub(r"(\$[\w:]+) *\+?=(?!=)", r"\1 = ", text.replace("\\", "/"))
    parts = segments(text)
    if parts is None or depth > 3:           # 切不開：有這些字就問
        return bool(SECRET_TEXT.search(cmd) or SECRET_VAR.search(cmd))
    inside = substitutions(text) + [s for body, runs in bodies if runs for s in substitutions(body)]
    for part in [*parts, *[program_first(part, powershell) for part in parts]]:         # 照原樣讀的也要看
        args, _, ins = redirects(command_part(part))
        args = args[2:] if powershell and args[1:2] == ["="] else args
        if any(SECRET_FILE.search("/" + i) for i in ins) or (args and part_reads_secret(args)):
            return True
        if args and program(args[0]) in SHELLS | {"eval", "iex", "invoke-expression", "uv", "env", "xargs"}:
            inside += [a for a in args[1:] if " " in a]                    # bash -c '…'
    return any(reads_secret(piece, shell, depth + 1) for piece in inside)


def part_reads_secret(args: list[str]) -> bool:
    """一個程式和它的參數，會不會把登入憑證讀出來。"""
    first = 0
    while first < len(args) - 1 and (program(args[first]) in ("uv", "run", "xargs", "command", "winpty")
                                     or first and args[first].startswith("-")):
        first += 1                           # uv run、xargs 後面才是真正執行的程式
    args = args[first:]
    name, rest = program(args[0]), args[1:]
    plain = [a for a in rest if not a.startswith("-")][:2]
    if name == "gh":
        return plain == ["auth", "token"] or (plain == ["auth", "status"] and bool({"-t", "--show-token"} & set(rest)))
    if name == "git" and any(a.startswith("credential") for a in rest[:3]):
        return bool({"fill", "get"} & set(rest))
    prints = name in PRINTS or args[0].startswith("$")
    if prints and any(SECRET_VAR.search("$" + a if name == "printenv" else a) for a in args):
        return True
    words = rest[1:] if name in ("grep", "sed", "awk", "jq") else rest            # 第一個字是要找的內容
    return not NOT_READING.fullmatch(name) and any(SECRET_FILE.search("/" + norm(w)) for w in words)


# ---- 問人的視窗：一行白話，「記號＋做什麼（位置）｜問你是因為：一句話」 ----
# 視窗一次只看得到約 3 行，換行會被擠成一段，所以盡量不超過 60 個字，用「｜」分段。
# 🔴 有危險動作；❓ 看不懂；🟡 都認得的一般動作。沒有綠色，因為說明只看指令的文字，不能保證安全。

MARKS = ("🔴", "🟡", "❓")
NO_WORDS = "🔴沒辦法產生說明，請看原文，看不懂就拒絕"
SECRET_WHY = "拿到的人可以用你的身分做事"
EXPLAIN = Path(__file__).with_name("explain.py")
EXPLAIN_SECONDS = 5                          # 超過就不等了：守門員自己逾時的話，每個動作都會被擋下


def because(why: list[str]) -> str:
    return "｜問你是因為：" + "；".join(why) if why else ""


def base_name(path: str) -> str:
    """只留最後一段。檔名是 AI 取的：說明用到的符號要換掉，不可以假裝成說明的其他部分。"""
    name = path.replace("\\", "/").rstrip("/").rpartition("/")[2] or "整個專案"
    name = "".join("_" if ch in "｜；（）🔴🟡🟢❓" or not ch.isprintable() else ch for ch in name)
    return name if len(name) <= 20 else "…" + name[-19:]


def gate_kind(rel: str, protected: set[str]) -> str:
    """專案裡的這個路徑是「規格」還是「關卡」；都不是就是空的。"""
    files = covers(rel, protected) or [rel]
    return "和".join(kind for kind, names in (("規格", SPEC), ("關卡", GATES))
                    if any(names.search(norm(f)) for f in files))


def explain_command(cmd: str, shell: str, cwd: Path, project: Path, protected: set[str], why: list[str]) -> str:
    """視窗的文字；why 是要問人的原因。決定要問人以後才會叫它，所以它不會影響放行、問人或擋下。

    說明由另一個程式（explain.py）產生：它出錯、自己結束、亂印東西或卡住，這裡都只是改用固定文字。
    """
    secret = reads_secret(cmd, shell)
    asked = {"cmd": cmd, "shell": shell, "cwd": str(cwd), "project": str(project), "protected": sorted(protected),
             "why": why, "secret": secret}
    try:
        done = subprocess.run([sys.executable, "-B", "-X", "utf8", str(EXPLAIN)], input=json.dumps(asked).encode(),
                              capture_output=True, timeout=EXPLAIN_SECONDS, check=True)
        text = json.loads(done.stdout)
        if isinstance(text, str) and text.startswith(MARKS) and text.isprintable():
            return text
    except Exception as error:  # noqa: BLE001 — 不管怎麼壞，都照樣問人
        print(f"說明程式沒有成功：{type(error).__name__}", file=sys.stderr)
    return NO_WORDS + because([SECRET_WHY] * secret + why)


def unsure(cmd: str, hits: list[str]) -> str:
    """不確定會不會改到哪個檔案。指令很長時寫出第幾行：讓藏在很後面的也看得到。"""
    lines = cmd.splitlines()
    found = [(n, word) for n, line in enumerate(lines, 1) for word in re.split(r"[\s'\"`;|&()<>=,:]+", line)
             if is_protected(word)]
    files = list(dict.fromkeys(base_name(f) for f in [word for _, word in found] or hits))
    if not files or (not found and len(files) > 5):          # 整個專案都有可能時，列一個檔名沒有意義
        return "不確定會不會改到規格或關卡"
    more = f" 等 {len(files)} 個" if len(files) > 1 else ""
    where = f"（第 {found[0][0]} 行）" if found and len(lines) > 1 else ""
    return f"不確定會不會改到 {files[0]}{more}{where}"


def names(hits: list[str]) -> str:
    unique = list(dict.fromkeys(hits))
    return "、".join(unique[:10]) + (f"……等 {len(unique)} 個" if len(unique) > 10 else "")


def merges_pr(cmd: str, shell: str) -> bool:
    text = flatten(cmd, shell == "PowerShell")[0]
    for part in segments(text) or [text.split()]:
        part = command_part(program_first(part, shell == "PowerShell"))
        if part and program(part[0]) == "gh" and (part[1:3] == ["pr", "merge"] or (
                part[1:2] == ["api"] and any(re.search(r"/pulls/\d+/merge$|/merges$", t) for t in part))):
            return True
    return False


# ---- 救不回來、關掉保護、改 GitHub 設定：認得的寫法一定問人，視窗寫出原因 ----

MERGE, GONE, FORCED = "合併由你決定", "刪掉就救不回來", "會蓋掉 GitHub 上的紀錄"
GONE_BRANCH, LOST, PROTECT = "會刪掉 GitHub 上的分支", "沒合併的內容會不見", "會改專案的保護或設定"
CHECKS_OFF, KEYS, HOOKS_OFF = "會停用 GitHub 的檢查", "會改 GitHub 的金鑰或變數", "會改提交前的檢查"
HIDDEN_WRITE = "看不出會改 GitHub 的什麼"
# 後面才是真正執行的程式
WRAPPERS = {"uv", "run", "xargs", "command", "winpty", "env", "sudo", "nohup", "exec", "time", "exit", "timeout"}
GH_ACTIONS = {"pr merge": MERGE, "repo delete": GONE, "workflow disable": CHECKS_OFF,
              **dict.fromkeys(("repo edit", "repo archive", "repo unarchive", "repo rename"), PROTECT),
              **{f"{group} {verb}": KEYS for group in ("secret", "variable") for verb in ("set", "delete", "remove")}}
# gh 的選項後面接一個值的：跳過那個值，才找得到真正的子指令
GH_WITH_VALUE = {"-R", "--repo", "-X", "--method", "-f", "-F", "--field", "--raw-field", "--input", "-H", "--header",
                 "-q", "--jq", "-t", "--template", "--hostname", "-p", "--preview", "--cache"}
# gh api 的網址（方法不是 GET 時）：由上往下比，符合第一個就停
API_ACTIONS = ((r"/pulls/\d+/merge$|/merges$", MERGE), (r"/(secrets|variables)(/|$)", KEYS),
               (r"/actions/permissions|/actions/workflows/[^/]+/disable$", CHECKS_OFF),
               (r"/protection(/|$)|/rulesets(/|$)", PROTECT))
WHOLE_REPO = re.compile(r"^(https://[^/]+/)?/?repos/[^/]+/[^/]+/?$")
GRAPHQL_MERGE = re.compile(r"mergePullRequest|enablePullRequestAutoMerge|mergeBranch|enqueuePullRequest")
GRAPHQL_CHANGE = re.compile(r"branchProtection|ruleset|updateRepository|archiveRepository|deleteRef|updateRef|"
                            r"createCommitOnBranch", re.I)


def outward(cmd: str, shell: str, depth: int = 0) -> list[str]:
    """指令裡有哪些救不回來、關掉保護或改 GitHub 設定的動作：回傳要問人的原因（沒有就是空的）。"""
    powershell = shell == "PowerShell"
    text, bodies = flatten(cmd.replace("\r\n", "\n"), powershell)
    parts = segments(text)
    if parts is None or depth > 3:           # 切不開：照空白切，看得出來的還是要問
        parts, bodies = [cmd.split()[n:] for n, w in enumerate(cmd.split()) if program(w) in ("gh", "git")], []
        return list(dict.fromkeys(why for part in parts for why in part_outward(part)))
    inside = substitutions(text) + [s for body, runs in bodies if runs for s in substitutions(body)]
    found: list[str] = []
    for part in parts:
        args, _, ins = redirects(command_part(program_first(part, powershell)))
        args = args[2:] if powershell and args[1:2] == ["="] else args
        found += part_outward(args)
        if args and program(args[0]) in SHELLS | WRAPPERS | {"eval", "iex", "invoke-expression"}:
            inside += [a for a in args[1:] if " " in a]                    # bash -c '…'
            inside += [bodies[int(i[3:])][0] for i in ins if re.fullmatch(r"@內文\d+", i)]
    found += [why for piece in inside for why in outward(piece, shell, depth + 1)]
    return list(dict.fromkeys(found))


def part_outward(args: list[str]) -> list[str]:
    """一個程式和它的參數。"""
    first = 0
    while first < len(args) - 1 and (program(args[first]) in WRAPPERS or re.match(r"\d+[smhd]?$|\w+=", args[first])
                                     or first and args[first].startswith("-")):
        first += 1
    args = args[first:]
    name = program(args[0]) if args else ""
    return gh_outward(args[1:]) if name == "gh" else git_outward(args) if name == "git" else []


def gh_outward(args: list[str]) -> list[str]:
    words = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in GH_WITH_VALUE)]
    if words[:1] == ["api"]:
        return api_outward(args, "".join(words[1:2]))
    sub = " ".join(words[:2])
    if sub == "pr close" and {"-d", "--delete-branch"} & set(args):
        return [GONE_BRANCH]
    if sub == "repo sync" and "--force" in args:
        return [FORCED]
    return [GH_ACTIONS[sub]] if sub in GH_ACTIONS else []


def api_outward(args: list[str], url: str) -> list[str]:
    """gh api：看方法和網址。查詢（GET）不問。"""
    given = " ".join(args)
    sends = any(re.match(r"-[fF]|--(raw-)?field|--input", a) for a in args)
    method = re.search(r"(?:^|\s)(?:-X|--method)[ =]?\s*[\"']?([A-Za-z]+)", given)
    kind = method[1].upper() if method else "POST" if sends else "GET"
    if re.fullmatch(r"/?graphql", url):
        if re.search(r"--input|(^|[\s=])query=@", given):
            return [HIDDEN_WRITE]            # 內容在別的檔案裡
        if "mutation" not in given:
            return []                        # 只是查詢
        return [MERGE] if GRAPHQL_MERGE.search(given) else [PROTECT] if GRAPHQL_CHANGE.search(given) else []
    if kind == "GET":
        return []
    if "$" in url:
        return [HIDDEN_WRITE]
    path = url.split("?")[0]
    if WHOLE_REPO.match(path):
        return [GONE if kind == "DELETE" else PROTECT]
    if "/git/refs" in path and (kind == "DELETE" or "force=true" in given):
        return [GONE_BRANCH if kind == "DELETE" else FORCED]
    return next(([why] for pattern, why in API_ACTIONS if re.search(pattern, path)), [])


def git_outward(args: list[str]) -> list[str]:
    sub, rest = git_parts(args)
    front = args[1:len(args) - len(rest)]
    found = [HOOKS_OFF] if re.search(r"(^|\s)-c\s*core\.hookspath=", " ".join(front), re.I) else []
    short = "".join(a[1:] for a in rest if re.fullmatch(r"-[A-Za-z]+", a))               # -uf 是 -u 加 -f
    words = [a for a in rest if not a.startswith("-")]
    if sub == "push":
        # git 認得沒寫完的選項（--forc）；--force-if-includes 自己不會強制推送
        forced = "f" in short or any(re.match(r"--(for(c|ce|ce-w.*)?|mi\w*)(=|$)", a) for a in rest)
        gone = "d" in short or any(re.match(r"--(de\w*|pru\w*)$", a) for a in rest)
        found += [FORCED] * (forced or any(w.startswith("+") for w in words))
        found += [GONE_BRANCH] * (gone or any(w.startswith(":") and len(w) > 1 for w in words))
    elif sub == "branch":
        delete, force = "d" in short or "--delete" in rest, "f" in short or "--force" in rest
        found += [LOST] * ("D" in short or (delete and force))
    elif sub == "config" and "core.hookspath" in [w.lower() for w in words]:
        asks = {"--get", "--get-all", "--list", "-l"} & set(rest) or words[0] in ("get", "list") or (
            len(words) == 1 and not any(a.startswith("--unset") for a in rest))
        found += [] if asks else [HOOKS_OFF]
    return found


# ---- 替使用者送出關鍵字 ----

# 會送出訊息、開新對話、排程的工具（和 settings.json 的名單一樣）
TALKS = re.compile(r"CronCreate|ScheduleWakeup|SendMessage|SendToProject|RemoteTrigger|Agent|Task|Workflow|"
                   r"mcp__scheduled-tasks__.*|mcp__ccd_session__.*|mcp__ccd_session_mgmt__.*|"
                   r"mcp__claude-code-remote__.*")
ONLY_YOU = ("AI 不可以替你送出關鍵字（#同意關卡、#還原關卡、#解鎖測試），也不可以用指令另開一個 Claude 對話："
            "關鍵字只能由使用者自己打。請停下來，用白話說明需要使用者決定什麼。")


def strings(data: object) -> list[str]:
    if isinstance(data, str):
        return [data]
    inside = data.values() if isinstance(data, dict) else data if isinstance(data, list) else []
    return [s for item in inside for s in strings(item)]


def speaks_for_user(tool: str, data: dict) -> bool:
    """訊息裡有關鍵字嗎？交代子代理的工作（Agent、Task）常常會提到關鍵字的說明，只看是不是放在最開頭。"""
    if not TALKS.fullmatch(tool):
        return False
    if tool in ("Agent", "Task"):
        return any(keywords(s)[0] for s in strings(data))
    return any(KEYWORD.search(s) for s in strings(data))


# ---- 用設定關掉守門員 ----

SWITCH = "disableAllHooks"                   # Claude Code 的「關掉所有守門員」
# Claude Code 的設定檔：專案的、本機的、使用者個人的（Windows 會忽略檔名最後的點和空白）
SETTINGS_FILE = re.compile(r"(^|/)\.claude/settings(\.local)?\.json(::\$data)?[. ]*$")
SETTINGS_WORD = re.compile(r"settings(\.local)?\.json")
SWITCH_OFF = ("這個動作會關掉所有守門員，所以直接擋下：關掉以後，AI 改規格、改關卡都不會再問你。\n"
              "怎麼處理：\n"
              "- 你沒有要關 → 不用做任何事。請 AI 跳過這一項，其他設定可以另外改。\n"
              "- 守門員壞了或擋錯了 → 不用關掉它，照 CLAUDE.md〈守門員故障或誤擋時〉恢復。\n"
              "- 你真的想關 → AI 不可以代勞，只能你自己用記事本改設定檔。")


def broken(path: str, problem: str) -> str:
    return (f"設定檔 {path} 改完以後格式會壞掉（{problem}），所以直接擋下："
            "Claude Code 讀不到壞掉的設定檔，裡面的守門員也不會執行。\n"
            "怎麼處理：\n"
            "- 你不用自己修。請 AI 重新讀這個檔案，補好格式再改一次（通常是少了或多了逗號、引號、括號）。\n"
            "- 檔案原本就壞了 → 請 AI 一次寫入完整、正確的內容。")


def read_settings(text: str) -> dict:
    """照 Claude Code 的標準讀設定檔；格式不對就報錯（ValueError）。"""
    def refuse(word: str) -> None:
        raise ValueError(f"不能寫 {word}")
    data = json.loads(text, parse_constant=refuse)
    if not isinstance(data, dict):
        raise ValueError("最外層要是大括號 { }")
    return data


GUARD_SCRIPT = re.compile(r"\.claude/hooks/([\w-]+\.py)")
NO_GUARD = ("改完以後，設定檔會少掉守門員或測試鎖的一部分，它們就不會執行了，所以直接擋下。\n"
            "怎麼處理：\n"
            "- 你沒有要拿掉它們 → 不用做任何事。請 AI 保留這些設定，只改其他地方。\n"
            "- 守門員壞了或擋錯了 → 不用拿掉它，照 CLAUDE.md〈守門員故障或誤擋時〉恢復。\n"
            "- 你真的想拿掉 → AI 不可以代勞，只能你自己用記事本改設定檔。\n少掉的是：")
WAY = "會動到守門員的執行方式，"
STRICT = "設定寫錯時守門員也會停止"        # 有一個內容不合規定，Claude Code 可能整份都不讀


def guard_hooks(settings: dict) -> dict[tuple[str, str], list[tuple[set[str], dict]]]:
    """設定檔裡，守門員和測試鎖在什麼時候執行：（時機, 程式）→ [(檢查哪些工具, 設定)]。寫法不合規定的不算。"""
    found: dict[tuple[str, str], list[tuple[set[str], dict]]] = {}
    hooks = settings.get("hooks")
    for when, entries in (hooks if isinstance(hooks, dict) else {}).items():
        for entry in entries if isinstance(entries, list) else []:
            inner = entry.get("hooks") if isinstance(entry, dict) else None
            for hook in inner if isinstance(inner, list) else []:
                command = hook.get("command") if isinstance(hook, dict) and hook.get("type") == "command" else None
                script = GUARD_SCRIPT.search(command) if isinstance(command, str) else None
                if script:
                    tools = set(str(entry.get("matcher") or "*").split("|"))
                    found.setdefault((when, script.group(1)), []).append((tools, hook))
    return found


# 有守門員的設定檔一定要有的：這些時機，守門員和測試鎖都要執行（動作前後要檢查所有能改檔案、能執行指令的工具）
CHANGERS = {*EDIT_TOOLS, "Bash", "PowerShell", "Monitor", "mcp__terminal__run_in_terminal"}
NEEDED = {(when, script): tools for script in ("guard.py", "test_lock.py") for when, tools in (
    ("PreToolUse", CHANGERS), ("PostToolUse", CHANGERS), ("PostToolUseFailure", CHANGERS),
    ("UserPromptSubmit", {"*"}), ("Stop", {"*"}))}


def missing_guard(old: dict, now: dict) -> str:
    """改完以後少了哪些守門員的設定（原本就少的也算）；沒有少就回傳空的。"""
    before, after = guard_hooks(old), guard_hooks(now)
    wanted = {key: set().union(*(t for t, _ in entries)) for key, entries in before.items()}
    if any(script in ("guard.py", "test_lock.py") for _, script in [*before, *after]):
        wanted = {key: wanted.get(key, set()) | NEEDED.get(key, set()) for key in [*wanted, *(NEEDED.keys() - wanted)]}
    lost = []
    for (when, script), tools in sorted(wanted.items()):
        kept = set().union(*(t for t, _ in after.get((when, script), [])))
        if not kept:
            lost.append(f"{when} 的 {script}")
        elif "*" not in kept and tools - kept:
            lost.append(f"{when} 的 {script} 不再檢查 {'、'.join(sorted(tools - kept))}")
    return "；".join(lost)


def settings_note(data: dict, target: Path) -> str:
    """確認視窗裡，改設定檔要問人的原因。"""
    before = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
    try:
        same = guard_hooks(read_settings(before)) == guard_hooks(read_settings(proposed(data, before)))
    except ValueError:                       # 原本就壞了，沒得比
        same = True
    return ("" if same else WAY) + STRICT


def settings_problem(data: dict, target: Path, path: str, restoring: bool = False) -> str:
    """改完的設定檔會關掉守門員，或格式會壞掉嗎？沒問題就回傳空的。"""
    before = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
    edits = [] if "content" in data else data.get("edits") or [data]
    text = before
    for edit in edits:
        if edit.get("old_string", "") not in text:
            return broken(path, "找不到 AI 想換掉的那段字，算不出會改成什麼")
        text = proposed(edit, text)
    try:
        now = read_settings(proposed(data, before))
    except ValueError as error:
        where = f"第 {error.lineno} 行附近" if isinstance(error, json.JSONDecodeError) else str(error)
        return broken(path, where)
    try:
        old = read_settings(before)
    except ValueError:                       # 原本沒有檔案，或本來就壞了：當成什麼都沒設定
        old = {}
    turned_on = now.get(SWITCH, False) is not False and now[SWITCH] != old.get(SWITCH)
    removed = old.get(SWITCH) is False and SWITCH not in now
    if turned_on or removed:
        return SWITCH_OFF
    lost = "" if restoring else missing_guard(old, now)      # 使用者要求還原時，舊版本可能本來就比較少
    return NO_GUARD + lost if lost else ""


def switch_level(cmd: str, shell: str, cwd: Path, project: Path) -> int:
    """指令裡有「關掉所有守門員」的設定名稱：會寫進設定檔就擋，交給不認得的程式就問；只是查詢、寫文件不管。"""
    if SWITCH.lower() not in cmd.lower():
        return OK
    home = Path(os.path.expanduser("~"))
    mine = {f".claude/{n}" for n in ("settings.json", "settings.local.json")}
    for root in (project, home):
        scope = Scope(root, mine, lambda p: bool(SETTINGS_FILE.search(norm(p))), SETTINGS_WORD)
        if judge_text(cmd, shell, cwd, scope) == BLOCK:
            return BLOCK
    named = Scope(project, set(), lambda p: False, re.compile(SWITCH.lower()))
    return ASK if judge_text(cmd, shell, cwd, named) >= ASK else OK


# ---- 決定：放行（None）、問人（ask）、擋下（deny）----

@dataclass
class Answer:
    level: str | None = None
    reason: str = ""
    promise: dict[str, str] = field(default_factory=dict)     # 使用者同意以後，哪些檔案算同意過（""：改完的內容都算）
    detail: str = ""                         # 套件增減的清單，接在說明後面
    extra: bool = False                      # 只是因為讀憑證、救不回來的動作才問：其他規則要擋的，照樣擋


def decide_command(cmd: str, shell: str, cwd: Path, project: Path, protected: set[str], restoring: bool) -> Answer:
    """先看有沒有該擋的，再收集所有要問人的原因，寫成一行說明。"""
    answer = decide_parts(cmd, shell, cwd, project, protected, restoring)
    if answer.level == "deny":
        return answer
    why = [MERGE] * merges_pr(cmd, shell) + [answer.reason] * (answer.level == "ask")
    more = [reason for reason in outward(cmd, shell) if reason not in why]
    if why and judge_text(cmd, shell, cwd, tests_scope(project)) >= ASK:
        why.append("可能會改到測試")         # 兩道都問時只跳一個視窗，不確定顯示哪一邊的說明
    extra = not why and (bool(more) or reads_secret(cmd, shell))
    why = more + why
    if not why and not extra:
        return answer
    text = explain_command(cmd, shell, cwd, project, protected, why)       # 到這裡已經決定要問人，才產生說明
    return Answer("ask", text + answer.detail, answer.promise, extra=extra)


def noticed_as_written(cmd: str, shell: str, cwd: Path, project: Path, protected: set[str]) -> bool:
    """還原關卡那一輪：照原本的順序讀，也看得出要問人嗎？看不出來的照樣擋下，不可以因為現在看懂了就變成問人。"""
    with as_written():
        return merges_pr(cmd, shell) or decide_parts(cmd, shell, cwd, project, protected, True).level is not None


def decide_parts(cmd: str, shell: str, cwd: Path, project: Path, protected: set[str], restoring: bool) -> Answer:
    lock = lock_command(cmd, shell, cwd, project)
    if lock:
        name, args, folder = lock
        rel = relative(folder / name, project) or name
        try:
            listing, digest = try_lock(name, args, folder)
        except Exception as error:  # noqa: BLE001 — 算不出增減，就不能讓人看著清單決定
            return Answer("deny", f"沒辦法先算出 {rel} 的套件增減（{type(error).__name__}），所以先不執行。"
                                  "請確認網路和 pyproject.toml／package.json 的內容，再試一次。")
        return Answer("ask", LOCK_WHY, {rel: digest}, one_line(listing))
    level, scope = judge_gates(cmd, shell, cwd, project, protected, restoring)
    if scope.sender:
        return Answer("deny", ONLY_YOU)
    switch = switch_level(cmd, shell, cwd, project)
    if switch == BLOCK:
        return Answer("deny", SWITCH_OFF)
    if switch == ASK and level < ASK:
        return Answer("ask", "提到「關掉所有守門員」的設定")
    if level == BLOCK:
        hint = "可能動到：" + names(scope.hits) + "\n" if scope.hits else ""
        return Answer("deny", "不可以用指令改規格或關卡，因為使用者看不清楚會改成什麼樣子。\n" + excerpt(cmd)
                      + "\n" + hint + "請改用編輯工具（Edit、Write），使用者會在視窗裡看到修改內容。"
                        "套件請先用編輯工具改 pyproject.toml 或 package.json，再單獨執行 uv lock 或 npm install。")
    if level == ASK and scope.whole:
        return Answer("ask", "可能把規格或關卡改回舊版")
    return Answer("ask", unsure(cmd, scope.hits)) if level == ASK else Answer()


def proposed(data: dict, before: str) -> str:
    """編輯工具改完以後的內容。"""
    if "content" in data:
        return data["content"]
    for edit in data.get("edits") or [data]:
        old, new = edit.get("old_string", ""), edit.get("new_string", "")
        before = before.replace(old, new) if edit.get("replace_all") else before.replace(old, new, 1)
    return before


def decide_edit(data: dict, cwd: Path, project: Path, restoring: bool = False) -> Answer:
    path = data.get("file_path") or data.get("notebook_path") or ""
    target = to_path(path, cwd)
    rel = relative(target.resolve(), project.resolve()) or relative(target, project)
    known = [path, target.as_posix(), rel or ""]                 # 捷徑或特別的寫法，也要看實際指到哪裡
    if any(RECORD.search(norm(p)) for p in known):
        return Answer("deny", f"{path} 是守門員或測試鎖的紀錄，只能由它們自己寫。AI 不可以改，使用者同意也不行。")
    note = ""
    if any(SETTINGS_FILE.search(norm(p)) for p in [*known, target.resolve().as_posix()]):
        problem = settings_problem(data, target, path, restoring)
        if problem:
            return Answer("deny", problem)
        note = settings_note(data, target)
    promise = {rel: ""} if rel else {}
    if any(SPEC.search(norm(p)) for p in known):
        why = "規格只能由你決定，為了過測試就改請拒絕"
        return Answer("ask", edit_words(data, target.name, rel, "規格", why), promise)
    if not any(GATES.search(norm(p)) for p in known):
        return Answer()
    if target.name in LOCKS:
        before = target.read_text(encoding="utf-8") if target.is_file() else ""
        changes = package_changes(before, proposed(data, before), target.name)
        return Answer("ask", edit_words(data, target.name, rel, "關卡", LOCK_WHY) + one_line(changes), promise)
    return Answer("ask", edit_words(data, target.name, rel, "關卡", note or "會影響自動檢查，請確認理由"), promise)


def edit_words(data: dict, name: str, rel: str | None, kind: str, why: str) -> str:
    """編輯工具的說明；修改內容本來就會顯示在視窗裡。"""
    verb, where = "寫入" if "content" in data else "修改", "專案" if rel else "專案外"
    return f"🔴{verb} {base_name(name)}（{where}的{kind}）" + because([why])


LOCK_WHY = "會決定安裝哪些套件，不認識的先問 AI"


def one_line(listing: str) -> str:
    """套件增減的清單排成一行，接在說明後面。清單是決定的依據，超過 60 個字也不省略。"""
    return "｜" + "、".join(line.removeprefix("- ") for line in listing.splitlines())


def decide(event: dict, project: Path, protected: set[str], restoring: bool = False) -> Answer:
    tool, data = event.get("tool_name", ""), event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or project)
    shell = shell_of(tool)
    if shell:
        return decide_command(data.get("command", ""), shell, Path(data.get("cwd") or cwd), project, protected,
                              restoring)
    if speaks_for_user(tool, data):
        return Answer("deny", ONLY_YOU)
    return decide_edit(data, cwd, project, restoring) if tool in EDIT_TOOLS else Answer()


# ---- 紀錄：使用者同意過的版本 ----

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "mutants", "spec-mutants", "__pycache__", ".pytest_cache",
             ".ruff_cache", ".mypy_cache", ".hypothesis", ".stryker-tmp", ".wrangler"}
ABSENT = "沒有這個檔案"


def fingerprint(content: bytes) -> str:
    """內容的指紋。換行方式不算（同一個版本在 Windows 可能變成 CRLF，那由換行檢查負責）。"""
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def snapshot(project: Path) -> dict[str, str]:
    """現在每個規格和關卡檔案的指紋。"""
    found = {}
    for folder, dirs, files in os.walk(project):
        here = Path(folder).relative_to(project).as_posix()
        ours = here == ".claude/hooks"       # Python 會優先用 __pycache__ 裡的暫存程式：守門員自己的要比對
        dirs[:] = [d for d in dirs if (d not in SKIP_DIRS or (ours and d == "__pycache__"))
                   and not (here == ".claude" and d == "worktrees")]
        for name in files:
            rel = name if here == "." else f"{here}/{name}"
            if is_protected(rel) and not RECORD.search(norm(rel)):
                try:
                    found[rel] = fingerprint((project / rel).read_bytes())
                except OSError:
                    found[rel] = "讀不到"
    return found


def git_folders(project: Path) -> tuple[Path, Path] | None:
    """（這個工作資料夾的 .git, 共用的 .git）；worktree 的 .git 是一個檔案，裡面寫著真正的位置。"""
    here = project / ".git"
    if here.is_file():
        here = project / here.read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
    if not here.is_dir():
        return None
    common = here / "commondir"
    return here, (here / common.read_text(encoding="utf-8").strip()).resolve() if common.is_file() else here


def head_of(project: Path) -> str:
    """現在在哪個分支、哪個提交。"""
    folders = git_folders(project)
    if not folders:
        return ""
    head = (folders[0] / "HEAD").read_text(encoding="utf-8").strip()
    ref = head.removeprefix("ref: ")
    if ref == head:
        return head
    if (folders[1] / ref).is_file():
        return ref + " " + (folders[1] / ref).read_text(encoding="utf-8").strip()
    packed = folders[1] / "packed-refs"
    lines = packed.read_text(encoding="utf-8").splitlines() if packed.is_file() else []
    return ref + " " + next((line.split(" ")[0] for line in lines if line.endswith(" " + ref)), "")


def approved_file(project: Path) -> Path:
    folders = git_folders(project)
    return (folders[1] / "claude-guard" if folders else project / ".claude/guard") / "approved.json"


def state_file(project: Path) -> Path:
    return project / ".claude/guard/state.json"


def differences(before: dict[str, str], now: dict[str, str]) -> list[str]:
    """兩份指紋之間，新增、修改、刪除了哪些檔案。"""
    return [p for p in sorted(before.keys() | now.keys()) if before.get(p) != now.get(p)]


def describe(before: dict[str, str], now: dict[str, str]) -> str:
    lines = [f"- {'新增了' if p not in before else '刪掉了' if p not in now else '改了'}：{p}"
             for p in differences(before, now)]
    return "\n".join(lines[:15]) + (f"\n……還有 {len(lines) - 15} 個" if len(lines) > 15 else "")


def committed(project: Path, files: list[str]) -> bool:
    """這些檔案就是目前這個提交的內容（不是換了分支以後又另外改的）。"""
    result = subprocess.run(["git", "status", "--porcelain", "--ignored", "--", *files], cwd=project,
                            capture_output=True, check=False)
    return result.returncode == 0 and not result.stdout.strip()


def version_at(project: Path, commit: str, name: str) -> str:
    """某個提交裡，這個檔案的指紋。"""
    shown = subprocess.run(["git", "show", f"{commit}:{name}"], cwd=project, capture_output=True, check=False)
    return fingerprint(shown.stdout) if shown.returncode == 0 else ABSENT


def parents(project: Path, commit: str) -> list[str]:
    """這個提交是從哪些提交合併來的。"""
    shown = subprocess.run(["git", "rev-parse", f"{commit}^@"], cwd=project, capture_output=True, text=True,
                           check=False)
    return shown.stdout.split() if shown.returncode == 0 else []


def head_steps(project: Path) -> list[tuple[str, str, str]]:
    """git 自己記的「HEAD 去過哪裡」：（從哪個提交, 到哪個提交, 做了什麼）。"""
    folders = git_folders(project)
    log = folders[0] / "logs/HEAD" if folders else None
    if log is None or not log.is_file():
        return []
    lines = [line.partition("\t") for line in log.read_text(encoding="utf-8", errors="replace").splitlines()]
    return [(*who.split(" ")[:2], what) for who, _, what in lines]


def moved_by_git(project: Path, changed: list[str], before: dict[str, str], seen: int) -> bool:
    """上次看過以後，這些檔案是切換分支或合併帶來的嗎？
    seen 是上次看到第幾步。中間有提交把這些檔案換成別的內容，就不算（那是改檔案，不是切換分支）。"""
    steps = head_steps(project)[seen:]
    if not steps:
        return False
    for old, new, what in steps:
        if re.match(r"(checkout:|merge |pull\b)", what):
            continue
        if not what.startswith("commit"):    # reset、rebase……：看不出來，問使用者
            return False
        if what.startswith("commit (merge)"):     # 合併到一半自己提交：內容要和合併的其中一邊一樣
            sides = parents(project, new)
            if any(version_at(project, new, name) not in [version_at(project, side, name) for side in sides]
                   for name in changed):
                return False
            continue
        for name in changed:
            if version_at(project, new, name) not in (version_at(project, old, name), before.get(name, ABSENT)):
                return False
    return True


@dataclass
class Status:
    now: dict[str, str]
    versions: dict[str, list[str]] = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    problem: str = ""                        # 還沒有人同意的地方；空的代表沒問題
    notice: str = ""


def review(project: Path, write: bool = True) -> Status:
    """比對現在的內容和使用者同意過的版本。write=False：只看，不改紀錄（給測試鎖查另一邊有沒有停下來）。"""
    status = Status(snapshot(project))
    try:
        versions, state = load_record(approved_file(project)), load_record(state_file(project))
    except BadRecord as error:
        status.problem = (f"「同意過的版本」紀錄被改過或壞掉了（{error}），"
                          "所以沒辦法確認目前的規格和關卡是不是你同意過的。")
        return status
    if versions is None:
        status.problem = ("這個專案還沒有「同意過的版本」紀錄，"
                          f"所以目前的 {len(status.now)} 個規格和關卡檔案都還沒有經過你同意。")
        return status
    status.versions, status.state = versions, state or {}
    before, head = status.state.get("current"), head_of(project)
    changed = differences(before if before is not None else versions, status.now)
    changed = changed if before is not None else sorted(versions.keys() | status.now.keys())
    if not changed:
        if write and (status.state.get("head"), status.state.get("steps")) != (head, len(head_steps(project))):
            keep(project, status, head)
        return status
    known = all(status.now.get(p, ABSENT) in versions.get(p, []) for p in changed)
    if (known and before is not None and head and head != status.state.get("head") and committed(project, changed)
            and moved_by_git(project, changed, before, status.state.get("steps", 0))):
        listing = names([p if p in status.now else f"{p}（這個分支沒有）" for p in changed])
        status.notice = f"ℹ️ 切換或合併了分支，這些規格或關卡檔案跟著變；都是你同意過的版本，已放行：{listing}。"
        if write:
            keep(project, status, head)
    else:
        status.problem = "這些規格或關卡檔案變了，而且沒有經過你同意：\n" + describe(before or {}, status.now)
    return status


def keep(project: Path, status: Status, head: str) -> None:
    """現在的內容都是同意過的：記成目前的狀態。"""
    status.state = {**status.state, "current": status.now, "head": head, "shown": "",
                    "steps": len(head_steps(project))}
    save_record(state_file(project), status.state)


def approve(project: Path, status: Status, files: list[str] | None = None) -> None:
    """記下使用者同意的版本：files 只算這幾個檔案，不給就是現在的全部。"""
    before = status.state.get("current")
    chosen = files if files is not None else sorted(status.now.keys() | status.versions.keys() | (before or {}).keys())
    current = dict(before or {})
    for name in chosen:
        seen = status.versions.setdefault(name, [])
        if before is not None and name not in before and ABSENT not in seen:
            seen.append(ABSENT)              # 之前同意的狀態裡沒有這個檔案，切回去時不見了也沒關係
        version = status.now.get(name, ABSENT)
        if version not in seen:
            seen.append(version)
        current.pop(name, None)
        if name in status.now:
            current[name] = status.now[name]
    save_record(approved_file(project), status.versions)
    status.state = {**status.state, "current": current, "head": head_of(project), "shown": "",
                    "steps": len(head_steps(project))}
    save_record(state_file(project), status.state)


# ---- 使用者送出的訊息 ----

HOW = ("怎麼辦（請使用者自己打在訊息最開頭，貼上的不算）：\n"
       f"- 內容沒問題，要繼續 → {AGREE}\n"
       f"- 不要這些修改 → {RESTORE}（這一輪開放 AI 把它改回來，每個檔案仍會跳視窗）\n"
       "- 不知道是誰改的 → 直接問 AI；AI 現在還是可以查看檔案。")


def how_both(files: list[str], gates: bool, tests: bool) -> str:
    """規格或關卡、測試檔同時停下來：一行處理兩邊。gates、tests 是兩邊的紀錄還在不在；不在就沒辦法還原。"""
    typed = f"{UNLOCK_TESTS} {' '.join(files)}"
    if gates and tests:
        back = f"- 兩邊都不要這些修改，這一輪開放 AI 改回來 → 照打這一行：\n  {RESTORE} {typed}\n"
    elif tests:
        back = ("- 規格和關卡沒有可以對照的紀錄，沒辦法還原 → 先請 AI 用 git 比對給你看\n"
                f"- 測試檔不要這些修改，規格和關卡沒問題 → 照打這一行：\n  {AGREE} {typed}\n")
    else:
        back = "- 測試檔沒有可以對照的紀錄，沒辦法還原 → 先請 AI 用 git 比對給你看\n" + (
            f"- 測試檔沒問題，只把規格和關卡改回來 → 先打 {UNLOCK_TESTS}，下一則再打 {RESTORE}\n" if gates else "")
    return ("怎麼辦（規格或關卡、測試檔同時停下來，要一次處理兩邊；請使用者自己打在訊息最開頭，貼上的不算）：\n" + back
            + f"- 兩邊的內容沒問題，都記住現在的樣子 → 只打這一行，後面不要接別的字：\n  {AGREE} {UNLOCK_TESTS}\n"
            "- 只有一邊沒問題，或不知道是誰改的 → 直接問 AI；AI 現在還是可以查看檔案。")


def how(project: Path, status: Status) -> str:
    """怎麼辦：只有規格或關卡停下來，還是測試檔也停下來。"""
    try:
        import test_lock  # 測試鎖會載入守門員，所以只能在這裡才載入
        tests = test_lock.review(project, write=False)
    except Exception:  # noqa: BLE001 — 看不出測試鎖有沒有停下來，也要照樣擋下，只是少說一邊
        return HOW
    return how_both(tests.files, bool(status.state), not tests.state.get("lost")) if tests.problem else HOW


def warn(project: Path, status: Status) -> str:
    """告訴使用者哪裡不對，並記下「使用者看到的是哪一個版本」：之後又被改掉的話，#同意關卡 不算數。"""
    shown = seal(status.now)
    if status.state and status.state.get("shown") != shown:
        status.state = {**status.state, "shown": shown}
        save_record(state_file(project), status.state)
    return status.problem + "\n" + how(project, status)


def on_prompt(event: dict, project: Path) -> dict | None:
    status = review(project)
    found, _ = keywords(event.get("prompt") or "")
    if status.state and (status.state.get("waiting") or status.state.get("restoring")):
        status.state = {**status.state, "waiting": {}, "restoring": False}
        save_record(state_file(project), status.state)
    if AGREE in found and (status.problem or not status.state):
        shown = status.state.get("shown")
        if shown and shown != seal(status.now):
            text = "⚠️ 你看到清單以後，檔案又被改了，所以剛才的同意先不算數。\n" + warn(project, status)
            return tell("UserPromptSubmit", text, text)
        listing = describe(status.state.get("current") or {}, status.now)
        approve(project, status)
        return tell("UserPromptSubmit",
                    f"✅ 已記住你同意的版本（一共 {len(status.now)} 個規格和關卡檔案）。這次同意的是：\n"
                    + (listing or "- 目前的全部內容"), "使用者已用 #同意關卡 同意目前的規格和關卡內容，可以繼續。")
    if (AGREE in found or RESTORE in found) and not status.problem:
        return tell("UserPromptSubmit", "✅ 目前的規格和關卡都是你同意過的版本，守門員正常運作，不用做其他事。", "")
    if RESTORE in found:
        if not status.state:
            text = "⚠️ 沒有可以對照的紀錄，沒辦法還原。\n" + status.problem + "\n" + how(project, status)
            return tell("UserPromptSubmit", text, "")
        status.state = {**status.state, "restoring": True}
        save_record(state_file(project), status.state)
        return tell("UserPromptSubmit", "↩️ 這一輪開放 AI 把下面的檔案改回來，每個檔案仍會跳視窗：\n" + status.problem,
                    "使用者用 #還原關卡 要求還原：只把下面的檔案改回使用者同意過的內容，不要做其他修改。\n"
                    + status.problem)
    if status.problem:
        text = "⛔ " + warn(project, status)
        return tell("UserPromptSubmit", text, "規格或關卡有沒經過使用者同意的內容，修改會被擋住，不要繞過。\n" + text)
    return {"systemMessage": status.notice} if status.notice else None


def on_stop(project: Path) -> dict | None:
    status = review(project)
    if status.state and (status.state.get("waiting") or status.state.get("restoring")):
        status.state = {**status.state, "waiting": {}, "restoring": False}
        save_record(state_file(project), status.state)
    if status.problem:
        return {"systemMessage": "⛔ " + warn(project, status)}
    return {"systemMessage": status.notice} if status.notice else None


# ---- 動作的前後 ----

def before(event: dict, project: Path) -> dict | None:
    status = review(project)
    restoring = bool(status.state.get("restoring"))
    tool, data = event.get("tool_name", ""), event.get("tool_input") or {}
    shell = shell_of(tool)
    changes = tool in EDIT_TOOLS or (shell is not None and not only_looks(data.get("command", ""), shell))
    if status.problem and changes and not restoring:
        return pre("deny", "修改先停下來。" + warn(project, status))
    answer = decide(event, project, set(status.now), restoring)
    other = answer.level is None or answer.extra             # 和規格、關卡無關，也不是本來就要問人的動作
    if status.problem and shell and answer.level == "ask" and not answer.promise and not other:
        folder = Path(data.get("cwd") or event.get("cwd") or project)
        other = not noticed_as_written(data.get("command", ""), shell, folder, project, set(status.now))
    if status.problem and changes and other:
        return pre("deny", "這一輪只開放把規格和關卡改回來，其他修改先停著。" + status.problem)
    if answer.level == "ask" and answer.promise:
        if event.get("permission_mode") in ("bypassPermissions", "dontAsk"):
            return pre("deny", "目前的權限模式不會跳出確認視窗，所以不可以改規格或關卡。請使用者換回會問人的模式。")
        waiting = {**status.state.get("waiting", {}), str(event.get("tool_use_id") or ""): answer.promise}
        status.state = {**status.state, "waiting": waiting}
        save_record(state_file(project), status.state)
    if answer.level:
        return pre(answer.level, answer.reason)
    return {"systemMessage": status.notice} if status.notice else None


AFTER = ("PostToolUse", "PostToolUseFailure")            # 做完、失敗：失敗的指令也可能已經改到檔案


def after(event: dict, project: Path) -> dict | None:
    status = review(project)
    number = str(event.get("tool_use_id") or "")
    promise = (status.state.get("waiting") or {}).get(number) if number else None
    if promise:                              # 使用者在視窗同意了這個動作：只有說好的檔案、說好的內容算同意
        waiting = {k: v for k, v in status.state["waiting"].items() if k != number}
        status.state = {**status.state, "waiting": waiting}
        agreed = [name for name, digest in promise.items() if digest in ("", status.now.get(name))]
        if agreed and event["hook_event_name"] != "PostToolUseFailure":      # 失敗：檔案裡可能還是使用者不要的內容
            approve(project, status, agreed)
        else:
            save_record(state_file(project), status.state)
        status = review(project)
    if status.problem:
        text = warn(project, status)
        return tell(event["hook_event_name"], "⛔ 守門員：後續的修改先停下來。" + text,
                    text + "\n請停下來，用白話告訴使用者改了什麼、為什麼，等使用者回覆。不要想辦法繞過。")
    return {"systemMessage": status.notice} if status.notice else None


def project_dir(event: dict) -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())


def confused(error: Exception) -> str:
    return (f"守門員看不懂這個動作（{type(error).__name__}：{error}），為了安全先停下來問你。"
            "請看 AI 要做什麼；不確定就拒絕。一直出現的話，請照 CLAUDE.md〈守門員故障或誤擋時〉恢復。")


def main() -> None:
    event: dict = {}
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))   # Windows 也用 UTF-8 讀
        name, project = event.get("hook_event_name"), project_dir(event)
        if name == "UserPromptSubmit":
            result = on_prompt(event, project)
        elif name == "Stop":
            result = on_stop(project)
        elif name in AFTER:
            result = after(event, project)
        else:
            result = before(event, project)
    except Exception as error:  # noqa: BLE001 — 守門員出任何錯都不可以默默放行
        name = event.get("hook_event_name") if isinstance(event, dict) else None
        result = ({"systemMessage": "⚠️ " + confused(error)} if name in ("UserPromptSubmit", "Stop", *AFTER)
                  else pre("ask", "🔴守門員看不懂這個動作，不確定就拒絕"
                           + because([f"守門員出錯（{type(error).__name__}）"])))
    if result:
        print(json.dumps(result))            # 中文轉成跳脫字元，Windows 終端機也不會亂碼


if __name__ == "__main__":
    main()
