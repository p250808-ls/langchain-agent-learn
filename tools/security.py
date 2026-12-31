"""把資安工具的結果整理成白話，交給中文報表（tools/report.py --security）。

用法（CI 先執行各個工具、把結果存成 JSON，再交給這支程式）：
    python tools/security.py --out security.json
        [--gitleaks gitleaks.json] [--env] [--bandit bandit.json] [--eslint eslint.json]
        [--npm-audit npm-audit.json]
        [--pip-audit 課程套件=a.json --pip-audit 開發套件=b.json] [--zizmor zizmor.json] [--site]

規則（docs/網站規格.md〈資安檢查〉）：
- 有指定、結果檔卻不在或看不懂：等於工具沒跑完，算沒通過，不可以當作沒問題。
- 絕不印出金鑰內容：gitleaks 只取檔案、行數、哪一次提交、哪一種金鑰，不碰 Secret、Match 這些欄位。
- 沒有修正版的套件漏洞只列出來、由使用者決定，不擋合併；有修正版的擋下。
- --site：網站防護（specs/資安.feature）。還沒有測試接上它時寫「尚未開始」，不算通過、也不擋。

結果印在畫面上（白話），也寫進 --out 指定的 JSON。有任何一項沒通過或沒跑完，結束碼是 1。
"""
import argparse
import json
import re
import subprocess
import sys
import tomllib
from datetime import date
from pathlib import Path

PASSED, FAILED, INCOMPLETE, NOT_STARTED = "passed", "failed", "incomplete", "not_started"
MARK = {PASSED: "✅", FAILED: "❌", INCOMPLETE: "❌", NOT_STARTED: "⏸️"}
ENV_FILE = re.compile(r"(^|/)\.env(\.[^/]+)?$")
ENV_EXAMPLES = re.compile(r"\.(example|sample|template)$")
SCRIPT_FILES = ("*.js", "*.mjs", "*.cjs")    # ESLint 一定要檢查到的檔案
WIDE_OFF = re.compile(r"/\*\s*eslint(-disable)?(\s|\*|$)")    # 不是只排除一行的 ESLint 註解


def load(path: str):
    """讀工具的 JSON 結果；檔案不在或不是 JSON 就回傳 None（代表工具沒跑完）。"""
    file = Path(path)
    if not file.is_file():
        return None
    try:
        return json.loads(file.read_text(encoding="utf-8") or "null")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def check(name: str, tool: str, status: str, summary: str, findings: list[dict] | None = None,
          notes: list[dict] | None = None) -> dict:
    return {"name": name, "tool": tool, "status": status, "summary": summary,
            "findings": findings or [], "notes": notes or []}


def incomplete(name: str, tool: str) -> dict:
    return check(name, tool, INCOMPLETE,
                 f"**{tool} 沒有跑完**（沒有產生結果，或結果看不懂）：不知道有沒有問題，算沒通過")


def gitleaks(path: str) -> dict:
    name, tool = "金鑰外流（全部提交歷史）", "gitleaks"
    data = load(path)
    if not isinstance(data, list):
        return incomplete(name, tool)
    findings = [{
        # 只放位置和種類；Secret、Match、Line 這些欄位有金鑰內容，一律不拿
        "where": f"`{f.get('File', '?')}` 第 {f.get('StartLine', '?')} 行"
                 f"（提交 {str(f.get('Commit', ''))[:8] or '尚未提交'}）",
        "what": f"看起來像金鑰（{f.get('RuleID', '未知種類')}）",
        "risk": "別人拿到這把金鑰，就能用你的帳號花錢或讀資料",
        "fix": "已經推上 GitHub 的話，先到該服務的後台停用這把金鑰，再從檔案和歷史中移除；只刪檔案不夠",
    } for f in data if isinstance(f, dict)]
    if findings:
        return check(name, tool, FAILED, f"發現 {len(findings)} 處疑似金鑰", findings)
    return check(name, tool, PASSED, "全部提交歷史裡沒有發現金鑰")


def git_lines(*args: str) -> list[str] | None:
    try:
        out = subprocess.run(["git", "-c", "core.quotepath=false", *args], capture_output=True, text=True,
                             encoding="utf-8", check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [line for line in out.splitlines() if line.strip()]


def env_committed() -> dict:
    name, tool = ".env 沒有被提交", "git"
    now = git_lines("ls-files")
    history = git_lines("log", "--all", "--diff-filter=A", "--name-only", "--format=")
    if now is None or history is None:
        return incomplete(name, tool)

    def is_env(path: str) -> bool:
        return bool(ENV_FILE.search(path)) and not ENV_EXAMPLES.search(path)

    found = sorted({p for p in now + history if is_env(p)})
    if found:
        return check(name, tool, FAILED, f"有 {len(found)} 個 .env 檔被提交過", [{
            "where": f"`{p}`" + ("（現在還在）" if p in now else "（只在歷史裡）"),
            "what": ".env 是放金鑰的檔案，不應該進 git",
            "risk": "裡面的金鑰會跟著程式碼被別人看到",
            "fix": "先到後台停用裡面的金鑰，再從 git 移除，並確認 .gitignore 有 .env",
        } for p in found])
    return check(name, tool, PASSED, "現在和歷史裡都沒有 .env 檔")


def bandit(path: str) -> dict:
    name, tool = "Python 寫法", "bandit"
    data = load(path)
    if not isinstance(data, dict) or "results" not in data:
        return incomplete(name, tool)
    if data.get("errors"):
        files = "、".join(f"`{e.get('filename', '?')}`" for e in data["errors"])
        return check(name, tool, INCOMPLETE, f"**bandit 有檔案沒檢查到**：{files}，算沒通過")
    bad = [r for r in data["results"] if r.get("issue_severity") in ("MEDIUM", "HIGH")]
    findings = [{
        "where": f"`{r.get('filename', '?')}` 第 {r.get('line_number', '?')} 行",
        "what": f"{r.get('test_id', '')}：{r.get('issue_text', '')}（嚴重度 {r.get('issue_severity')}）",
        "risk": "這種寫法可能被人利用來執行不該執行的程式或讀到不該讀的資料",
        "fix": "請 AI 說明這一行為什麼被判定、建議改法；是誤報的話由你決定，只排除那一行並寫原因",
    } for r in bad]
    files = len(data.get("metrics", {})) - 1 if data.get("metrics") else 0
    if findings:
        return check(name, tool, FAILED, f"發現 {len(findings)} 個中度以上的問題", findings)
    return check(name, tool, PASSED, f"檢查了 {max(files, 0)} 個檔案，沒有中度以上的問題")


def web_code(path: str) -> dict:
    """會讓別人的程式混進網頁的寫法。寫在 HTML 裡的程式由 specs/資安.feature 檢查。"""
    name, tool = "JavaScript 寫法", "ESLint"
    data = load(path)
    if not isinstance(data, list):
        return incomplete(name, tool)
    try:
        findings, notes, checked, unread = eslint_results(data)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return incomplete(name, tool)
    if unread:
        files = "、".join(f"`{p}`" for p in sorted(unread))
        return check(name, tool, INCOMPLETE, f"**有 {len(unread)} 個檔案 ESLint 讀不懂**：{files}，算沒通過",
                     findings, notes)
    # ESLint 不會說它跳過了哪些檔案，所以拿 git 裡的程式檔逐一比對；少一個就算沒跑完
    scripts = git_lines("ls-files", *SCRIPT_FILES)
    if scripts is None:
        return check(name, tool, INCOMPLETE, "**拿不到 JavaScript 檔的清單**：不知道有沒有漏掉，算沒通過",
                     findings, notes)
    missed = [p for p in scripts if p not in checked]
    if missed:
        files = "、".join(f"`{p}`" for p in missed)
        return check(name, tool, INCOMPLETE, f"**有 {len(missed)} 個 JavaScript 檔沒檢查到**：{files}，算沒通過",
                     findings, notes)
    if findings:
        return check(name, tool, FAILED, f"發現 {len(findings)} 個危險寫法", findings, notes)
    summary = f"檢查了 {len(scripts)} 個 JavaScript 檔，沒有危險寫法"
    if notes:
        summary += f"；有 {len(notes)} 個地方寫了原因、不檢查，列在下面"
    return check(name, tool, PASSED, summary, notes=notes)


def eslint_results(data: list[dict]) -> tuple[list[dict], list[dict], set[str], set[str]]:
    """回傳（危險寫法, 寫了原因而不檢查的, 檢查過的檔案, 讀不懂的檔案）。路徑換成從專案算起。"""
    findings, notes, checked, unread = [], [], set(), set()

    def row(line: int | str, what: str, fix: str) -> dict:
        return {"where": f"`{file}` 第 {line} 行", "what": what,
                "risk": "網頁可能被塞進別人的程式（例如偷看進度或冒充網站）", "fix": fix}

    for result in data:
        path = Path(result["filePath"])
        file = (path.resolve().relative_to(Path.cwd().resolve()) if path.is_absolute() else path).as_posix()
        checked.add(file)
        if any(m.get("fatal") for m in result["messages"]):
            unread.add(file)
            continue
        findings += [row(m.get("line", "?"), f"{m.get('ruleId') or 'ESLint'}：{short(m['message'])}",
                         "請 AI 說明並修正；是誤報的話由你決定，只排除那一行並寫原因") for m in result["messages"]]
        for m in result.get("suppressedMessages", []):
            reason = "；".join(s["justification"] for s in m["suppressions"] if s.get("justification"))
            if reason:
                notes.append(row(m.get("line", "?"), f"{m['ruleId']}：這一行不檢查，原因：{short(reason)}",
                                 "確認這是你同意過的"))
            else:
                findings.append(row(m.get("line", "?"), f"{m['ruleId']}：這一行關掉了檢查，卻沒有寫原因",
                                    "修正寫法；是誤報的話由你決定，在 -- 後面寫原因"))
        # 用註解改規則、或一次關掉一整段，都不會留下紀錄，所以一律不接受
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if WIDE_OFF.search(line):
                findings.append(row(number, "用註解關掉一整段或整個檔案的檢查",
                                    "只能排除那一行（eslint-disable-next-line）並寫原因"))
    return findings, notes, checked, unread


def short(text: str | None, limit: int = 120) -> str:
    """漏洞說明的開頭一段：拿掉 Markdown 標題（### Summary）、換行和表格用的 |。"""
    text = re.sub(r"#+\s*summary\s*", "", text or "", flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).replace("|", "／").strip()
    return text[:limit] + ("……" if len(text) > limit else "")


def load_accept(path: str | None) -> dict | None:
    """暫時接受清單（security-accept.toml）；沒指定就是空的，指定了卻讀不到回傳 None（當成沒跑完）。"""
    if not path:
        return {"accept": []}
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None


def accepted_until(accept: dict, label: str, package: str, vuln: dict) -> str | None:
    """這個漏洞在暫時接受清單裡嗎？在的話回傳到期日（YYYY-MM-DD）。只認清單上的範圍、套件和編號。"""
    names = {vuln.get("id", ""), *vuln.get("aliases", [])}
    for entry in accept.get("accept", []):
        if (entry.get("scope") == label and entry.get("package", "").lower() == package.lower()
                and names & set(entry.get("ids", []))):
            return str(entry.get("until", ""))
    return None


def pip_audit(specs: list[str], accept_path: str | None = None, today: date | None = None) -> dict:
    name, tool = "套件漏洞", "pip-audit"
    today = today or date.today()
    accept = load_accept(accept_path)
    if accept is None:
        return check(name, tool, INCOMPLETE, f"**讀不到暫時接受清單 `{accept_path}`**，算沒通過")
    findings, notes, total = [], [], 0
    accepted: list[str] = []
    for spec in specs:
        label, _, path = spec.partition("=")
        data = load(path)
        if not isinstance(data, dict) or "dependencies" not in data:
            return check(name, tool, INCOMPLETE, f"**pip-audit 檢查「{label}」沒有跑完**：不知道有沒有漏洞，算沒通過")
        skipped = [d.get("name", "?") for d in data["dependencies"] if d.get("skip_reason")]
        if skipped:
            return check(name, tool, INCOMPLETE,
                         f"**pip-audit 有套件沒檢查到**（{label}：{'、'.join(skipped)}），算沒通過")
        total += len(data["dependencies"])
        for dep in data["dependencies"]:
            for vuln in dep.get("vulns", []):
                where = f"{label}：`{dep.get('name')}` {dep.get('version')}（{vuln.get('id', '')}）"
                until = accepted_until(accept, label, dep.get("name", ""), vuln)
                if until is not None:
                    try:
                        expired = date.fromisoformat(until) < today
                    except ValueError:       # 到期日寫錯：不能當成接受
                        expired = True
                    if expired:
                        findings.append({"where": where, "what": f"暫時接受的期限（{until}）已經過了，自動變回擋下",
                                         "risk": "照著漏洞說明，別人可能利用這個套件攻擊",
                                         "fix": "升級，或由你決定是否再延長（最多 30 天）"})
                    else:
                        accepted.append(until)
                        notes.append({"where": where, "what": f"暫時接受，到 {until}",
                                      "risk": short(vuln.get("description")),
                                      "fix": "到期前升級；到期後自動變回擋下"})
                    continue
                if vuln.get("fix_versions"):
                    findings.append({"where": where, "what": "這個版本有已知漏洞，而且已經有修正版",
                                     "risk": "照著漏洞說明，別人可能利用這個套件攻擊",
                                     "fix": f"升級到 {'、'.join(vuln['fix_versions'])} 以上"})
                else:
                    notes.append({"where": where, "what": "有已知漏洞，但還沒有修正版",
                                  "risk": short(vuln.get("description")) or "請 AI 說明影響",
                                  "fix": "由你決定：換掉、等待，或接受（接受要寫期限，最多 30 天）"})
    listed = sum(len(e.get("ids", [])) for e in accept.get("accept", []))
    accept_text = ""
    if listed:
        dates = "、".join(sorted(set(accepted))) or "、".join(sorted({str(e.get("until")) for e in accept["accept"]}))
        accept_text = f"；**暫時接受 {len(accepted)} 個，到期日 {dates}**（清單上共 {listed} 個編號）"
    unfixed = len(notes) - len(accepted)
    if findings:
        return check(name, tool, FAILED, f"有 {len(findings)} 個漏洞要處理（有修正版或接受已到期）{accept_text}",
                     findings, notes)
    summary = f"檢查了 {total} 個套件，沒有可以修正的漏洞{accept_text}"
    if unfixed:
        summary += f"；有 {unfixed} 個還沒有修正版的漏洞，列在下面由你決定"
    return check(name, tool, PASSED, summary, notes=notes)


def patched_version(advisory_range: str) -> str | None:
    """受影響的範圍寫「<2.5.6」，代表 2.5.6 已經修好；寫「<=2.88.2」或「*」，代表還沒有修正版。"""
    found = re.findall(r"<\s*(\d[^\s|]*)", advisory_range)
    return found[-1] if found else None


def npm_audit(path: str) -> dict:
    """npm audit --json 的結果。連不上網時它也會寫出 JSON，但沒有漏洞清單，不可以當成 0 個漏洞。"""
    name, tool = "JavaScript 套件漏洞", "npm audit"
    data = load(path)
    if not isinstance(data, dict) or not isinstance(data.get("vulnerabilities"), dict):
        return incomplete(name, tool)
    total = data.get("metadata", {}).get("dependencies", {}).get("total", 0)
    if not total:
        return check(name, tool, INCOMPLETE, "**npm audit 沒有檢查到任何套件**，算沒通過")
    findings, notes = [], []
    for package, entry in data["vulnerabilities"].items():
        # via 裡的文字是「因為用了哪個套件」，那個套件自己會另外列一筆；有內容的才是漏洞本身
        for advisory in [via for via in entry.get("via", []) if isinstance(via, dict)]:
            row = {"where": f"`{package}`（{advisory.get('url', '').rsplit('/', 1)[-1]}）",
                   "risk": short(advisory.get("title")) or "請 AI 說明影響"}
            # npm 說不能修，常常只是上層套件鎖住舊版；修正版已經有了，就要擋下
            patched, fix = patched_version(advisory.get("range", "")), entry.get("fixAvailable")
            if patched or fix:
                how = f"升級到 {patched} 以上" if patched else "請 AI 用 npm audit 查看要升級哪個套件"
                if not fix:
                    how += "；上層套件鎖住舊版時，在 package.json 的 overrides 指定版本"
                findings.append(row | {"what": "這個版本有已知漏洞，而且已經有修正版", "fix": how})
            else:
                notes.append(row | {"what": "有已知漏洞，但還沒有修正版",
                                    "fix": "由你決定：換掉、等待，或接受（接受要寫期限，最多 30 天）"})
    if data["vulnerabilities"] and not findings and not notes:
        return check(name, tool, INCOMPLETE, "**npm audit 說有漏洞，卻找不到是哪一個**，算沒通過")
    if findings:
        return check(name, tool, FAILED, f"有 {len(findings)} 個漏洞要處理（已經有修正版）", findings, notes)
    summary = f"檢查了 {total} 個套件，沒有可以修正的漏洞"
    if notes:
        summary += f"；有 {len(notes)} 個還沒有修正版的漏洞，列在下面由你決定"
    return check(name, tool, PASSED, summary, notes=notes)


def zizmor_where(finding: dict) -> str:
    """zizmor 的位置欄位版本間會變，盡量找出檔名和行數，找不到就寫 ?。"""
    for loc in finding.get("locations", []):
        text = json.dumps(loc, ensure_ascii=False)
        path = re.search(r'"given_path":\s*"([^"]+)"', text)
        row = re.search(r'"start_point":\s*\{\s*"row":\s*(\d+)', text)
        if path:
            return f"`{path[1]}` 第 {int(row[1]) + 1 if row else '?'} 行"
    return "`.github/workflows/`"


def zizmor(path: str) -> dict:
    name, tool = "自動化設定（.github/workflows/）", "zizmor"
    data = load(path)
    if not isinstance(data, list):
        return incomplete(name, tool)
    findings = [{
        "where": zizmor_where(f),
        "what": f"{f.get('ident', '')}：{f.get('desc', '')}"
                f"（嚴重度 {f.get('determinations', {}).get('severity', '?')}）",
        "risk": "自動化流程可能被人利用，拿到 repo 的權限或改掉檢查結果",
        "fix": "請 AI 依 zizmor 的說明修正；是誤報的話由你決定，只排除那一行並寫原因",
    } for f in data if isinstance(f, dict)]
    if findings:
        return check(name, tool, FAILED, f"發現 {len(findings)} 個中度以上的問題", findings)
    return check(name, tool, PASSED, "沒有中度以上的問題")


def site_protection(root: Path = Path(".")) -> dict:
    """specs/資安.feature 有沒有被測試接上：沒有就是「尚未開始」（不算通過、也不擋）。"""
    name, tool = "網站防護（specs/資安.feature）", "自己的規格"
    tests = root / "tests"
    bound = any("資安.feature" in p.read_text(encoding="utf-8", errors="ignore")
                or re.search(r"scenarios\(\s*[\"'][./]*specs/?[\"']", p.read_text(encoding="utf-8", errors="ignore"))
                for p in tests.rglob("*.py")) if tests.is_dir() else False
    if not bound:
        return check(name, tool, NOT_STARTED, "**尚未開始**：還沒有網頁，等有網頁的階段再接上。這一項不是通過")
    return check(name, tool, PASSED, "已接上測試，結果看上面的規格場景")


def render(checks: list[dict]) -> str:
    out = ["### 資安檢查", "", "| 檢查 | 工具 | 結果 |", "|---|---|---|"]
    out += [f"| {MARK[c['status']]} {c['name']} | {c['tool']} | {c['summary']} |" for c in checks]
    out.append("")
    for c in checks:
        if c["findings"]:
            out += [f"#### ❌ {c['name']}：發現的問題", "", "| 在哪裡 | 發現什麼 | 可能發生什麼事 | 怎麼修 |",
                    "|---|---|---|---|"]
            out += [f"| {f['where']} | {f['what']} | {f['risk']} | {f['fix']} |" for f in c["findings"]]
            out.append("")
        if c["notes"]:
            out += [f"#### ⚠️ {c['name']}：暫時接受或需要你決定（不擋合併）", "", "| 在哪裡 | 狀況 | 影響 | 怎麼處理 |",
                    "|---|---|---|---|"]
            out += [f"| {f['where']} | {f['what']} | {f['risk']} | {f['fix']} |" for f in c["notes"]]
            out.append("")
    return "\n".join(out)


def blocking(checks: list[dict]) -> bool:
    return any(c["status"] in (FAILED, INCOMPLETE) for c in checks)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--gitleaks")
    ap.add_argument("--env", action="store_true")
    ap.add_argument("--bandit")
    ap.add_argument("--eslint")
    ap.add_argument("--pip-audit", action="append", default=[], metavar="名稱=結果.json")
    ap.add_argument("--npm-audit")
    ap.add_argument("--zizmor")
    ap.add_argument("--site", action="store_true")
    ap.add_argument("--accept", help="暫時接受清單（security-accept.toml）")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):     # Windows 導出輸出時預設不是 UTF-8，印不出 ✅、❌
        sys.stdout.reconfigure(encoding="utf-8")
    checks = []
    if args.gitleaks:
        checks.append(gitleaks(args.gitleaks))
    if args.env:
        checks.append(env_committed())
    if args.bandit:
        checks.append(bandit(args.bandit))
    if args.eslint:
        checks.append(web_code(args.eslint))
    if args.pip_audit:
        checks.append(pip_audit(args.pip_audit, args.accept))
    if args.npm_audit:
        checks.append(npm_audit(args.npm_audit))
    if args.zizmor:
        checks.append(zizmor(args.zizmor))
    if args.site:
        checks.append(site_protection())
    Path(args.out).write_text(json.dumps({"checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(render(checks))
    return 1 if blocking(checks) else 0


if __name__ == "__main__":
    sys.exit(main())
