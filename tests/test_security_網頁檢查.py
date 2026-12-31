"""tools/security.py 整理 ESLint 結果的判斷，和 tools/eslint.checks.mjs 的規則（單元測試，由 AI 維護）。

曾經發生過：工具完全沒看網頁的程式，報表卻寫 ✅。這裡確認沒檢查到就一定會擋下。
前半用假的結果，不執行 ESLint，也不讀真的 git；後半真的執行 ESLint，要先 npm ci --ignore-scripts。
"""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

# 變異測試會把測試複製到 mutants/ 裡執行，那裡沒有 tools/，所以往上找到專案裡的那一份
TOOL = next(p / "tools/security.py" for p in Path(__file__).resolve().parents if (p / "tools/security.py").is_file())
ROOT = TOOL.parents[1]
spec = importlib.util.spec_from_file_location("security_tool", TOOL)
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)
EVAL = {"ruleId": "no-eval", "line": 4, "message": "`eval` can be harmful"}


@pytest.fixture
def report(tmp_path, monkeypatch):
    """results：{檔名: ESLint 對這個檔案說的事}。檔案內容預設是空的，用 texts 換掉。"""
    monkeypatch.chdir(tmp_path)

    def run(results, scripts, texts=None):
        for name in results:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text((texts or {}).get(name, ""), encoding="utf-8")
        data = [{"filePath": str(tmp_path / name), "messages": [], "suppressedMessages": [], **said}
                for name, said in results.items()]
        (tmp_path / "eslint.json").write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(security, "git_lines", lambda *args: scripts)
        return security.web_code("eslint.json")
    return run


def test_程式檔都檢查到就通過_並寫出數量(report):
    result = report({"site/app.js": {}, "tools/a.mjs": {}}, ["site/app.js", "tools/a.mjs"])
    assert not security.blocking([result])
    assert "檢查了 2 個 JavaScript 檔" in result["summary"]


def test_有程式檔沒檢查到就擋下_並列出是哪一個(report):
    result = report({"site/a.js": {}}, ["site/a.js", "site/b.js"])
    assert security.blocking([result])
    assert "`site/b.js`" in result["summary"]
    assert "`site/a.js`" not in result["summary"]


def test_拿不到程式檔清單就擋下(report):
    assert security.blocking([report({"site/a.js": {}}, None)])


@pytest.mark.parametrize("text", [None, "", "{}", "[{}]", '[{"filePath": "沒有這個檔.js", "messages": []}]'])
def test_ESLint_沒跑完或結果看不懂就擋下(tmp_path, monkeypatch, text):
    monkeypatch.chdir(tmp_path)
    if text is not None:
        (tmp_path / "eslint.json").write_text(text, encoding="utf-8")
    result = security.web_code("eslint.json")
    assert security.blocking([result])
    assert "沒有跑完" in result["summary"]


def test_ESLint_讀不懂的檔案_算沒檢查(report):
    broken = {"ruleId": None, "fatal": True, "line": 1, "message": "Parsing error"}
    result = report({"site/a.js": {"messages": [broken]}}, ["site/a.js"])
    assert security.blocking([result])
    assert "讀不懂**：`site/a.js`" in result["summary"]


def test_危險寫法擋下_並寫出在哪一行(report):
    result = report({"site/a.js": {"messages": [EVAL]}}, ["site/a.js"])
    assert security.blocking([result])
    assert result["findings"][0]["where"] == "`site/a.js` 第 4 行"
    assert "no-eval" in result["findings"][0]["what"]


def test_只排除一行又寫了原因_不擋但每次列出來(report):
    skipped = EVAL | {"suppressions": [{"kind": "directive", "justification": "教材示範用"}]}
    result = report({"site/a.js": {"suppressedMessages": [skipped]}}, ["site/a.js"])
    assert not security.blocking([result])
    assert "1 個地方寫了原因" in result["summary"]
    assert "教材示範用" in result["notes"][0]["what"]


def test_排除了卻沒寫原因就擋下(report):
    skipped = EVAL | {"suppressions": [{"kind": "directive", "justification": ""}]}
    result = report({"site/a.js": {"suppressedMessages": [skipped]}}, ["site/a.js"])
    assert security.blocking([result])
    assert "沒有寫原因" in result["findings"][0]["what"]


@pytest.mark.parametrize("comment, blocked", [
    ("/* eslint-disable */", True), ("/*eslint-disable no-eval -- 原因 */", True), ("/* eslint no-eval: off */", True),
    ("/* eslint-disable-next-line no-eval -- 原因 */", False), ("// eslint-disable-line no-eval -- 原因", False),
    ("/* 用 eslint 檢查 */", False)])
def test_不可以一次關掉一整段的檢查(report, comment, blocked):
    result = report({"site/a.js": {}}, ["site/a.js"], {"site/a.js": f"let a;\n{comment}\n"})
    assert security.blocking([result]) is blocked


@pytest.fixture
def lint(tmp_path, monkeypatch):
    """真的執行 ESLint，用專案的規則檢查一段程式。"""
    def run(code):
        (tmp_path / "a.js").write_text(code, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        subprocess.run(["node", str(ROOT / "node_modules/eslint/bin/eslint.js"), "--config",
                        str(ROOT / "tools/eslint.checks.mjs"), "--format", "json", "--output-file", "eslint.json", "."],
                       check=False)
        monkeypatch.setattr(security, "git_lines", lambda *args: ["a.js"])
        return security.web_code("eslint.json")
    return run


@pytest.mark.parametrize("code, rule", [
    ("box.innerHTML = text;", "no-unsanitized/property"),
    ("box.insertAdjacentHTML('beforeend', text);", "no-unsanitized/method"),
    ("document.write(text);", "no-unsanitized/method"),
    ("eval(text);", "no-eval"),
    ("setTimeout('go()', 10);", "no-implied-eval"),
    ("new Function(text);", "no-new-func"),
    ("location.href = 'javascript:go()';", "no-script-url")])
def test_真的執行_危險寫法都抓得到(lint, code, rule):
    result = lint(code)
    assert result["status"] == security.FAILED
    assert rule in result["findings"][0]["what"]


def test_真的執行_安全的寫法不會誤擋(lint):
    result = lint("export const show = (box, text) => { box.textContent = text; setTimeout(() => box.focus(), 10); };")
    assert result["status"] == security.PASSED


def test_真的執行_只排除一行要寫原因(lint):
    assert lint("eval(text); // eslint-disable-line no-eval -- 教材示範用")["status"] == security.PASSED
    assert lint("eval(text); // eslint-disable-line no-eval")["status"] == security.FAILED


def test_CI_用專案的規則執行_結果交給資安檢查():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "eslint.js --config tools/eslint.checks.mjs" in text
    assert '--eslint "$RUNNER_TEMP/eslint.json"' in text
