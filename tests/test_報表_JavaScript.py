"""tools/report.py 對 JavaScript 兩項檢查的判斷（單元測試，由 AI 維護）。不執行 StrykerJS 和 Biome：結果都用假的。"""
import importlib.util
import json
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/report.py"
spec = importlib.util.spec_from_file_location("report_tool", TOOL)
report_tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report_tool)

STEP = {"keyword": "當", "name": "做一件事", "result": {"status": "passed"}}
RESULTS = [{"name": "範例", "uri": "specs/範例.feature", "elements": [{"id": "a", "name": "場景", "steps": [STEP]}]}]


@pytest.fixture
def report(tmp_path, monkeypatch, capsys):
    """用一個通過的場景產生報表，回傳（結束碼, 報表文字）。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)    # 在 GitHub 上跑測試時，不要寫進真的摘要頁
    Path("report.json").write_text(json.dumps(RESULTS), encoding="utf-8")

    def run(*options):
        code = report_tool.main(["report.json", *options])
        return code, capsys.readouterr().out
    return run


def stryker(*statuses):
    mutants = [{"status": status, "mutatorName": "StringLiteral", "location": {"start": {"line": line, "column": 1}}}
               for line, status in enumerate(statuses, 1)]
    text = json.dumps({"files": {"site/js/rules.js": {"mutants": mutants}}})
    Path("js.json").write_text(text, encoding="utf-8")
    return "--js-mutation", "js.json"


def test_沒指定就不列_也不擋(report):
    code, text = report()
    assert code == 0
    assert "JavaScript" not in text


def test_全部抓到就通過_跑不完也算抓到(report):
    code, text = report(*stryker("Killed", "Timeout", "Killed"))
    assert code == 0
    assert "✅ JavaScript 變異測試 | 故意把程式改壞 3 次，測試抓到 3 次" in text


@pytest.mark.parametrize("status", ["Survived", "NoCoverage", "Ignored", "CompileError", "RuntimeError", "Pending"])
def test_有一次沒抓到就擋下_並列出是哪一行(report, status):
    code, text = report(*stryker("Killed", status))
    assert code == 1
    assert "測試抓到 1 次，**有 1 次沒抓到**" in text
    assert f"- `site/js/rules.js` 第 2 行（StringLiteral，{status}）" in text


def test_一次都沒改壞就擋下(report):
    code, text = report(*stryker())
    assert code == 1
    assert "一次都沒有把程式改壞" in text


@pytest.mark.parametrize("content", [None, "", "不是 JSON", "[]", "{}", '{"files": []}', '{"files": {"a.js": {}}}'])
def test_結果不在或看不懂_算沒跑完(report, content):
    if content is not None:
        Path("js.json").write_text(content, encoding="utf-8")
    code, text = report("--js-mutation", "js.json")
    assert code == 1
    assert "StrykerJS 沒有跑完" in text


@pytest.mark.parametrize("outcome, expected", [
    ("success", 0), ("failure", 1), ("skipped", 1), ("cancelled", 1), ("", 1)])
def test_寫法檢查只有成功才算通過(report, outcome, expected):
    code, text = report("--js-lint", outcome)
    assert code == expected
    assert ("✅" if expected == 0 else "❌") + " JavaScript 寫法" in text


def test_變異測試沒過_寫法通過_還是擋下(report):
    code, _ = report(*stryker("Survived"), "--js-lint", "success")
    assert code == 1
