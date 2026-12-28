"""把資安工具的結果整理成白話，交給中文報表（tools/report.py --security）。

用法（CI 先執行各個工具、把結果存成 JSON，再交給這支程式）：
    python tools/security.py --out security.json
        [--gitleaks gitleaks.json] [--env] [--bandit bandit.json] [--semgrep semgrep.json]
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
WEB_FILES = ("*.html", "*.htm", "*.js", "*.mjs", "*.cjs")    # Semgrep 一定要檢查到的檔案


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


def semgrep(path: str) -> dict:
    name, tool = "網頁與 JavaScript 寫法", "Semgrep 社群版"
    data = load(path)
    if not isinstance(data, dict) or "results" not in data:
        return incomplete(name, tool)
    if data.get("errors"):
        return check(name, tool, INCOMPLETE, f"**Semgrep 有 {len(data['errors'])} 個錯誤**，檢查不完整，算沒通過")
    findings = [{
        "where": f"`{r.get('path', '?')}` 第 {r.get('start', {}).get('line', '?')} 行",
        "what": f"{r.get('check_id', '')}：{r.get('extra', {}).get('message', '')}",
        "risk": "網頁可能被塞進別人的程式（例如偷看進度或冒充網站）",
        "fix": "請 AI 說明並修正；是誤報的話由你決定，只排除那一行並寫原因",
    } for r in data["results"]]
    # Semgrep 不會說它跳過了哪些檔案，所以拿 git 裡的網頁檔逐一比對；少一個就算沒跑完
    web = git_lines("ls-files", *WEB_FILES)
    if web is None:
        return check(name, tool, INCOMPLETE, "**拿不到網頁檔的清單**：不知道有沒有漏掉，算沒通過", findings)
    scanned = {p.replace("\\", "/").removeprefix("./") for p in data.get("paths", {}).get("scanned", [])}
    missed = [p for p in web if p not in scanned]
    if missed:
        files = "、".join(f"`{p}`" for p in missed)
        return check(name, tool, INCOMPLETE, f"**有 {len(missed)} 個網頁檔沒檢查到**：{files}，算沒通過", findings)
    if findings:
        return check(name, tool, FAILED, f"發現 {len(findings)} 個警告等級以上的問題", findings)
    return check(name, tool, PASSED,
                 f"檢查了 {len(scanned)} 個檔案，其中網頁和 JavaScript {len(web)} 個，沒有警告等級以上的問題")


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


def semgrep_upgrade(path: str, latest: str, accept_path: str) -> dict:
    """每週檢查：Semgrep 有新版、而且新版已經沒有暫時接受的漏洞時，擋下並提醒升級。"""
    name, tool = "Semgrep 有沒有新版已修正", "pip-audit"
    accept = load_accept(accept_path)
    data = load(path)
    if accept is None or not isinstance(data, dict) or "dependencies" not in data or not latest:
        return incomplete(name, tool)
    pinned = str(accept.get("semgrep", {}).get("version", ""))
    if latest == pinned:
        return check(name, tool, PASSED, f"Semgrep {pinned} 還是最新版，暫時接受的漏洞還沒有修正")
    ids = {i for e in accept.get("accept", []) if e.get("scope") == "Semgrep 環境" for i in e.get("ids", [])}
    still = [v.get("id") for d in data["dependencies"] for v in d.get("vulns", [])
             if {v.get("id", ""), *v.get("aliases", [])} & ids]
    if still:
        return check(name, tool, PASSED, f"Semgrep 新版 {latest} 還沒有修正暫時接受的漏洞（{len(still)} 個還在）")
    return check(name, tool, FAILED, f"**Semgrep 新版 {latest} 已經修正暫時接受的漏洞，請升級**", [{
        "where": "`security-accept.toml` 的 `[semgrep] version`",
        "what": f"目前固定在 {pinned}，新版 {latest} 已經沒有這些漏洞",
        "risk": "繼續用舊版，漏洞就一直在",
        "fix": f"請 AI 把版本改成 {latest}、刪掉已經不需要的暫時接受項目（改這個檔案會先問你）",
    }])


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
    ap.add_argument("--semgrep")
    ap.add_argument("--pip-audit", action="append", default=[], metavar="名稱=結果.json")
    ap.add_argument("--npm-audit")
    ap.add_argument("--zizmor")
    ap.add_argument("--site", action="store_true")
    ap.add_argument("--accept", help="暫時接受清單（security-accept.toml）")
    ap.add_argument("--semgrep-latest", help="Semgrep 最新版環境的 pip-audit 結果（每週檢查用）")
    ap.add_argument("--semgrep-latest-version")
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
    if args.semgrep:
        checks.append(semgrep(args.semgrep))
    if args.pip_audit:
        checks.append(pip_audit(args.pip_audit, args.accept))
    if args.npm_audit:
        checks.append(npm_audit(args.npm_audit))
    if args.semgrep_latest:
        checks.append(semgrep_upgrade(args.semgrep_latest, args.semgrep_latest_version or "",
                                      args.accept or "security-accept.toml"))
    if args.zizmor:
        checks.append(zizmor(args.zizmor))
    if args.site:
        checks.append(site_protection())
    Path(args.out).write_text(json.dumps({"checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(render(checks))
    return 1 if blocking(checks) else 0


if __name__ == "__main__":
    sys.exit(main())
