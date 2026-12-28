"""tools/security.py 整理 npm audit 結果的判斷（單元測試，由 AI 維護）。不執行 npm，也不連網路：結果都用假的。"""
import importlib.util
import json
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/security.py"
spec = importlib.util.spec_from_file_location("security_tool", TOOL)
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)


def package(advisory_range, fix):
    advisory = {"title": "可能被塞進別人的程式", "url": "https://github.com/advisories/GHSA-aaaa",
                "range": advisory_range}
    return {"via": [advisory], "fixAvailable": fix}


@pytest.fixture
def audit(tmp_path):
    def run(vulnerabilities, total=205):
        file = tmp_path / "npm-audit.json"
        file.write_text(json.dumps({"vulnerabilities": vulnerabilities,
                                    "metadata": {"dependencies": {"total": total}}}), encoding="utf-8")
        return security.npm_audit(str(file))
    return run


def test_沒有漏洞就通過_並寫出檢查幾個套件(audit):
    result = audit({})
    assert result["status"] == security.PASSED
    assert "檢查了 205 個套件" in result["summary"]


@pytest.mark.parametrize("fix", [True, {"name": "demo", "version": "2.5.6"}, False])
def test_有修正版就擋下_就算_npm_說不能自動修(audit, fix):
    result = audit({"demo": package(">=2.0.0 <2.5.6", fix)})
    assert result["status"] == security.FAILED
    [found] = result["findings"]
    assert found["where"] == "`demo`（GHSA-aaaa）"
    assert "2.5.6" in found["fix"]
    assert ("overrides" in found["fix"]) == (fix is False)


def test_看不出修正版但_npm_說能修_也擋下(audit):
    assert audit({"demo": package("<=2.88.2", True)})["status"] == security.FAILED


@pytest.mark.parametrize("advisory_range", ["<=2.88.2", "*", ">=1.0.0", ""])
def test_沒有修正版就列出來由使用者決定_不擋(audit, advisory_range):
    result = audit({"demo": package(advisory_range, False)})
    assert result["status"] == security.PASSED
    assert "1 個還沒有修正版" in result["summary"]
    assert len(result["notes"]) == 1


def test_因為用到別的套件而列出的_不重複算(audit):
    parent = {"via": ["demo"], "fixAvailable": True}
    assert len(audit({"parent": parent, "demo": package("<2.5.6", True)})["findings"]) == 1


def test_說有漏洞卻找不到是哪一個_算沒跑完(audit):
    assert audit({"parent": {"via": ["demo"], "fixAvailable": True}})["status"] == security.INCOMPLETE


def test_一個套件都沒檢查到_算沒跑完(audit):
    assert audit({}, total=0)["status"] == security.INCOMPLETE


@pytest.mark.parametrize("text", [None, "", "不是 JSON", "[]",
                                  '{"message": "request failed", "error": {"summary": ""}}'])
def test_連不上網或結果看不懂_算沒跑完(tmp_path, text):
    file = tmp_path / "npm-audit.json"
    if text is not None:
        file.write_text(text, encoding="utf-8")
    assert security.npm_audit(str(file))["status"] == security.INCOMPLETE


def test_指令有接上_沒通過時結束碼是_1(tmp_path, capsys):
    out = tmp_path / "security.json"
    assert security.main(["--out", str(out), "--npm-audit", str(tmp_path / "沒有這個檔案.json")]) == 1
    [found] = json.loads(out.read_text(encoding="utf-8"))["checks"]
    assert found["name"] == "JavaScript 套件漏洞"
    assert "npm audit 沒有跑完" in capsys.readouterr().out
