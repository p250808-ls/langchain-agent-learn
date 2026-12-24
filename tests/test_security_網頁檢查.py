"""tools/security.py 整理 Semgrep 結果的判斷（單元測試，由 AI 維護）。

曾經發生過：Semgrep 完全沒看網頁檔，報表卻寫 ✅。這裡確認沒掃到就一定會擋下。
不執行 Semgrep，也不讀真的 git：結果和檔案清單都用假的。
"""
import importlib.util
import json
from pathlib import Path

import pytest

# 變異測試會把測試複製到 mutants/ 裡執行，那裡沒有 tools/，所以往上找到專案裡的那一份
TOOL = next(p / "tools/security.py" for p in Path(__file__).resolve().parents if (p / "tools/security.py").is_file())
spec = importlib.util.spec_from_file_location("security_tool", TOOL)
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)


@pytest.fixture
def report(tmp_path, monkeypatch):
    def run(scanned, web, results=()):
        file = tmp_path / "semgrep.json"
        file.write_text(json.dumps({"results": list(results), "errors": [], "paths": {"scanned": scanned}}),
                        encoding="utf-8")
        monkeypatch.setattr(security, "git_lines", lambda *args: web)
        return security.semgrep(str(file))
    return run


def test_網頁檔都有掃到就通過_並寫出數量(report):
    result = report(["app/a.py", "site/index.html", "site/app.js"], ["site/index.html", "site/app.js"])
    assert not security.blocking([result])
    assert "檢查了 3 個檔案，其中網頁和 JavaScript 2 個" in result["summary"]


def test_有網頁檔沒掃到就擋下_並列出是哪一個(report):
    result = report(["app/a.py", "site/index.html"], ["site/index.html", "site/app.js"])
    assert security.blocking([result])
    assert "`site/app.js`" in result["summary"]
    assert "`site/index.html`" not in result["summary"]


def test_Windows_的路徑寫法也認得(report):
    assert not security.blocking([report([r".\site\index.html"], ["site/index.html"])])


def test_拿不到網頁檔清單就擋下(report):
    assert security.blocking([report(["site/index.html"], None)])


def test_專案沒有網頁檔時說明清楚(report):
    result = report(["app/a.py"], [])
    assert not security.blocking([result])
    assert "其中網頁和 JavaScript 0 個" in result["summary"]


@pytest.mark.parametrize("severity", ["WARNING", "ERROR"])
def test_警告和錯誤都擋下(report, severity):
    finding = {"path": "site/app.js", "start": {"line": 4}, "check_id": "eval-detected",
               "extra": {"severity": severity, "message": "eval"}}
    result = report(["site/app.js"], ["site/app.js"], [finding])
    assert security.blocking([result])
    assert result["findings"][0]["where"] == "`site/app.js` 第 4 行"


def test_CI_有看網頁的規則_也算警告等級():
    text = (TOOL.parents[1] / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    for option in ("--config r/html.security", "--config r/javascript.browser.security",
                   "--severity ERROR", "--severity WARNING"):
        assert option in text
