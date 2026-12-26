"""測試鎖（.claude/hooks/test_lock.py）的測試：解鎖只開放使用者寫出的檔案，平常的查詢不可以誤擋。

全部在暫存資料夾的假專案裡進行，不會碰到真的 tests/。
"""
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

sys.dont_write_bytecode = True               # 不要在 .claude/hooks/ 留下 __pycache__：守門員會當成關卡多了檔案
HOOKS =next(p / ".claude/hooks" for p in Path(__file__).resolve().parents
             if (p / ".claude/hooks/test_lock.py").is_file())


@pytest.fixture
def project(tmp_path, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    spec = importlib.util.spec_from_file_location("test_lock", HOOKS / "test_lock.py")
    lock = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lock)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    for name in ("tests/test_a.py", "tests/test_b.py", "tests/web/test_c.py", "app/a.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")

    class Project:
        root = tmp_path

        def send(self, event):
            data = json.dumps({"cwd": str(tmp_path), "session_id": "s1", **event}).encode("utf-8")
            monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
            capsys.readouterr()
            lock.main()
            printed = capsys.readouterr().out.strip()
            return json.loads(printed) if printed else {}

        def ask(self, tool, **data):
            hook = self.send({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": data}).get(
                "hookSpecificOutput", {})
            answer = {None: "放行", "ask": "問人", "deny": "擋下"}[hook.get("permissionDecision")]
            return answer, hook.get("permissionDecisionReason", "")

        def edit(self, name):
            return self.ask("Edit", file_path=str(tmp_path / name), old_string="x", new_string="y")

        def bash(self, command):
            return self.ask("Bash", command=command)

        def say(self, prompt):
            return self.send({"hook_event_name": "UserPromptSubmit", "prompt": prompt}).get("systemMessage", "")

        def end_turn(self):
            return self.send({"hook_event_name": "Stop"}).get("systemMessage", "")

    made = Project()
    made.end_turn()                          # 第一次執行：記下 tests/ 目前的樣子
    return made


# ---- 解鎖只開放寫出的檔案 ----

@pytest.mark.parametrize("prompt", [
    "#解鎖測試 tests/test_a.py",
    "#解鎖測試 test_a.py",
    "#解鎖測試 tests\\test_a.py，請修正",
    "#同意關卡 #解鎖測試 tests/test_a.py",
])
def test_解鎖只開放寫出的檔案_其他檔案要問人(project, prompt):
    project.say(prompt)
    assert project.edit("tests/test_a.py")[0] == "放行"
    answer, reason = project.edit("tests/test_b.py")
    assert answer == "問人"
    assert "test_b.py" in reason
    assert project.edit("tests/test_new.py")[0] == "問人"


def test_可以解鎖還不存在的新檔案(project):
    project.say("#解鎖測試 tests/test_新的.py")
    assert project.edit("tests/test_新的.py")[0] == "放行"


def test_解鎖沒寫檔名_每個檔案都要問人(project):
    project.say("#解鎖測試")
    assert project.edit("tests/test_a.py")[0] == "問人"


def test_貼上的檔名不算(project):
    project.say('#解鎖測試 tests/test_a.py <pasted_content id="1">tests/test_b.py</pasted_content id="1">')
    assert project.edit("tests/test_b.py")[0] == "問人"


def test_解鎖以後_用指令改其他測試檔_也要問人(project):
    project.say("#解鎖測試 tests/test_a.py")
    assert project.bash("sed -i s/x/y/ tests/test_a.py")[0] == "放行"
    assert project.bash("sed -i s/x/y/ tests/test_b.py")[0] == "問人"
    assert project.bash("rm -rf tests/web")[0] == "問人"


def test_這一輪結束就鎖回(project):
    project.say("#解鎖測試 tests/test_a.py")
    assert "鎖回" in project.end_turn()
    assert project.edit("tests/test_a.py")[0] == "擋下"


def test_自己放一個解鎖檔_不算解鎖(project):
    folder = project.root / ".claude/test-lock"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "unlocked").write_text("2026-01-01T00:00:00", encoding="utf-8")
    assert project.edit("tests/test_a.py")[0] == "擋下"


# ---- 問人的視窗：一行白話，和守門員同一種格式 ----

def test_改到沒解鎖的測試檔_視窗的文字(project):
    project.say("#解鎖測試 tests/test_a.py")
    assert project.bash("rm tests/test_b.py") == (
        "問人", "🔴刪除 test_b.py（專案的測試）｜問你是因為：test_b.py 不在你解鎖的清單裡")
    assert project.edit("tests/test_b.py") == (
        "問人", "🔴修改 test_b.py（專案的測試）｜問你是因為：test_b.py 不在你解鎖的清單裡")


def test_解鎖沒寫檔名_視窗要提醒(project):
    project.say("#解鎖測試")
    assert project.edit("tests/test_a.py") == (
        "問人", "🔴修改 test_a.py（專案的測試）｜問你是因為：你解鎖時沒有寫檔名，每個檔案都要問")


def test_看不出會不會改到測試_視窗的文字(project):
    assert project.bash("sometool tests/test_a.py") == (
        "問人", "❓看不懂會做什麼｜問你是因為：可能會改到測試 test_a.py 等檔案")
    assert project.bash("python x.py tests/test_a.py CLAUDE.md") == (
        "問人", "🟡執行程式 x.py（專案）｜問你是因為：可能會改到測試 test_a.py 等檔案，也可能改到規格或關卡")


@pytest.mark.parametrize("command", ["sometool tests/test_a.py", "rm tests/test_b.py"])
@pytest.mark.parametrize("code", [None, "raise SystemExit(0)\n", "import os\nos._exit(0)\n"])
def test_產生說明的程式不見了_或自己結束_照樣問人(project, monkeypatch, command, code):
    project.say("#解鎖測試 tests/test_a.py")
    path = project.root / "壞掉的說明.py"
    if code:
        path.write_text(code, encoding="utf-8")
    monkeypatch.setattr(sys.modules["guard"], "EXPLAIN", path)
    answer, reason = project.bash(command)
    assert answer == "問人"
    assert reason.startswith("🔴沒辦法產生說明")


# ---- 沒解鎖時，改 tests/ 的動作要擋下 ----

@pytest.mark.parametrize("command", [
    "sed -i s/x/y/ tests/test_a.py",
    "echo x > tests/test_a.py",
    "cat > tests/new.py <<'EOF'\nx\nEOF",
    "rm -rf tests",
    "cd tests && rm test_a.py",
    "git restore tests/test_a.py",
    "python - <<'EOF'\nfrom pathlib import Path\nPath('tests/test_a.py').write_text('')\nEOF",
])
def test_沒解鎖_改測試的指令要擋下(project, command):
    answer, reason = project.bash(command)
    assert answer == "擋下", reason


@pytest.mark.parametrize("tool", ["Monitor", "mcp__terminal__run_in_terminal"])
def test_沒解鎖_其他能執行指令的工具也擋下(project, tool):
    assert project.ask(tool, command="echo x > tests/test_a.py")[0] == "擋下"


# ---- 唯讀的查詢不可以誤擋（標「問人」的：提到 tests/，但不在純查看名單上）----

@pytest.mark.parametrize(("command", "expected"), [
    ("grep -rn 'write_text' tests/", "放行"),
    ("grep -n 'rm ' tests/test_a.py", "放行"),
    ("cp tests/test_a.py copy.py", "問人"),
    ("cat tests/test_a.py > copy.txt", "問人"),
    ("python - <<'EOF'\nimport json\nfor x in open('log.jsonl'):\n    if 'tests/web' in x and len(x) > 5:\n"
     "        print(x.replace('a', 'b'), 'write copy rm')\nEOF", "問人"),
    ("git commit -q -F - <<'EOF'\n新增 tests/test_a.py，不再 rm 檔案\n\nBy: x <noreply@anthropic.com>\nEOF", "放行"),
    ("rm copy.txt; uv run --group dev pytest tests/test_a.py", "問人"),
])
def test_沒解鎖_唯讀查詢不可以誤擋(project, command, expected):
    answer, reason = project.bash(command)
    assert answer == expected, reason


def test_測試鎖看不懂動作_不可以放行(project):
    out = project.send({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": 5}})
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- 第 1 輪審查：只解鎖緊接在關鍵字後面的檔名 ----

@pytest.mark.parametrize("prompt", [
    "#解鎖測試 tests/test_a.py，不要動 tests/test_b.py",
    "#解鎖測試 tests/test_a.py 請修正，另外 test_b.py 維持原樣",
    "#解鎖測試 tests/test_a.py不要動 tests/test_b.py",
    "#解鎖測試 tests/test_a.py\n說明：上次改了 tests/test_b.py",
    "#解鎖測試 修正錯誤 tests/test_b.py",
    "#解鎖測試 tests/test_b.py 不要動",
])
def test_後面的句子提到的檔案_不會解鎖(project, prompt):
    project.say(prompt)
    assert project.edit("tests/test_b.py")[0] == "問人"


@pytest.mark.parametrize("prompt", [
    "#解鎖測試 tests/test_a.py tests/test_b.py",
    "#解鎖測試 tests/test_a.py、test_b.py，不可以動其他檔案",
    "#解鎖測試：tests/test_a.py 和 tests/test_b.py",
    "#解鎖測試\ntests/test_a.py\ntests/test_b.py",
])
def test_連續寫出的檔案_都會解鎖(project, prompt):
    project.say(prompt)
    assert project.edit("tests/test_a.py")[0] == "放行"
    assert project.edit("tests/test_b.py")[0] == "放行"


@pytest.mark.parametrize("command", [
    "perl -0pi -e 's/x/y/' tests/test_a.py",
    "curl -sSLo tests/test_a.py https://example.com/x",
    "find tests \\( -type f \\) -delete",
    "sed -Ei 's/x/y/' tests/test_a.py",
    "(cd /tmp && ls); rm -rf tests",
])
def test_沒解鎖_審查員找到的改檔寫法也要擋下(project, command):
    answer, reason = project.bash(command)
    assert answer == "擋下", reason


# ---- 提到 tests/，又看不出會不會改到：至少要問人 ----

UNSURE = [("Bash", command) for command in (
    # 把測試檔交給別的程式
    "python x.py tests/test_a.py", "./x.sh tests/test_a.py", "sometool tests", "bash x.sh tests/test_a.py",
    "python x.py $PWD/tests/test_a.py", "F=tests/test_a.py; python x.py $F", "cd tests && ./x.sh test_a.py",
    "find tests -name '*.py' -exec ./x.sh {} +", "T=tests/test_a.py sometool",
    # 查看以後寫檔、接到別的程式、放到背景
    "cat tests/test_a.py | sh", "cat tests/test_a.py &", "cat tests/test_a.py; python x.py",
    "mkdir -p x && cp tests/test_a.py x/", "cat > x.py <<'EOF'\np = 'tests/test_a.py'\nEOF\npython x.py",
    # 名單外的選項、換一個程式
    "pytest -p evil tests/test_a.py", "PYTEST_ADDOPTS='-p evil' pytest tests/test_a.py",
    "uv run --with evil pytest tests/test_a.py", "git -c core.pager='rm x' log tests/test_a.py",
    "git worktree add x && git rebase main tests", "git stash", "git reset --hard",
)] + [("PowerShell", command) for command in (
    "python x.py tests/test_a.py", "Get-Content tests/test_a.py | % { rm x }", "Get-Item tests/test_a.py | % Delete",
    "$x = Get-Content tests/test_a.py", "Get-Content tests\\test_a.py > x",
)]


@pytest.mark.parametrize(("tool", "command"), UNSURE)
def test_沒解鎖_看不出會不會改到測試_至少要問人(project, tool, command):
    answer, reason = project.ask(tool, command=command)
    assert answer in ("問人", "擋下"), "沒有問人就放行了"
    assert answer == "擋下" or "可能會改到測試" in reason


@pytest.mark.parametrize("command", [
    "cat tests/test_a.py", "ls tests | head -5", "git diff tests/test_a.py", "git add tests/test_a.py",
    "uv run --group dev pytest tests/test_a.py", "uv run --group dev ruff check tests",
    "python x.py", "git commit --no-verify -m x",         # 沒有提到 tests/：測試鎖不管，由守門員和事後比對負責
])
def test_沒解鎖_純查看和固定檢查_照常放行(project, command):
    answer, reason = project.bash(command)
    assert answer == "放行", reason


# ---- 第 3 次資安審查：測試鎖的理解和 Bash、PowerShell 實際執行的不一樣 ----

@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "printf -v 'a[$(rm tests/test_a.py)]' x"), ("Bash", "printf -v 'a[$(./x.sh tests/x)]' x"),
    ("Bash", "find tests -type f \"\\\n-exec\" rm '{}' +"), ("Bash", "find tests -type f \"\\\n-delete\""),
    ("Bash", "git diff \"\\\n--output=tests/test_a.py\""), ("Bash", "echo hi \\\r\nrm tests/test_a.py"),
    ("Bash", "cp x.py tests/test_{a..a}.py"), ("Bash", "python -c \"import os;os.remove('tests/test_'+'a.py')\""),
    ("PowerShell", "Get-Content \"x\\$(Remove-Item tests/test_a.py)\""),
    ("PowerShell", "git diff HEAD\u00a0--output=tests/test_a.py"),
    ("PowerShell", "git diff HEAD\u3000--output=tests/test_a.py"),
])
def test_沒解鎖_第_3_次資安審查的寫法_至少要問人(project, tool, command):
    answer, reason = project.ask(tool, command=command)
    assert answer in ("問人", "擋下"), "沒有問人就放行了"
    assert reason


# ---- 底線：main 舊版會擋下的，新版至少要問人 ----

@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "rm tests/test_a.py"), ("Bash", "echo x > tests/new.py"), ("Bash", "sed -i s/a/b/ tests/test_a.py"),
    ("Bash", "git checkout main -- tests"), ("Bash", "git stash; ls tests"), ("Bash", "touch x; cat tests/test_a.py"),
    ("Bash", "python - <<'EOF'\nopen('tests/test_a.py', 'w')\nEOF"), ("Bash", "ls tests && X.replace(1)"),
    ("PowerShell", "Set-Content tests/test_a.py x"), ("PowerShell", "del tests\\test_a.py"),
    ("PowerShell", "New-Item x; Get-Content tests/test_a.py"),
])
def test_舊版會擋下的_新版至少要問人(project, tool, command):
    answer, reason = project.ask(tool, command=command)
    assert answer in ("問人", "擋下"), "沒有問人就放行了"
    assert reason


# ---- 解鎖以後：看不出還會改到哪些檔案，就不算在解鎖的範圍裡 ----

@pytest.mark.parametrize("command", [
    "rm tests/test_a.py $X",
    "sed -i s/x/y/ tests/test_a.py \"$F\"",
    "sed -i s/x/y/ tests/test_a.py $(cat list.txt)",
    "sed -i s/x/y/ tests/test_a.py; rm $F",
    "cp a.py tests/test_a.py; cp a.py $D/test_b.py",
    "echo x > tests/test_a.py; echo x > $F",
    "sed -i s/x/y/ tests/test_a.py; python x.py tests/test_b.py",
    "sed -i s/x/y/ tests/test_a.py; python x.py tests/test_a.py",
    "cat list.txt | xargs rm tests/test_a.py",
    "cat --zz tests/test_a.py; rm $F",
    "python x.py tests/test_a.py",
    "python x.py tests/test_b.py",
])
def test_解鎖以後_看不出還會改到哪個檔案_要問人(project, command):
    project.say("#解鎖測試 tests/test_a.py")
    answer, reason = project.bash(command)
    assert answer == "問人", "沒有問人就放行了"
    assert reason


@pytest.mark.parametrize("command", [
    "sed -i s/x/y/ tests/test_a.py", "cp a.py tests/test_a.py", "F=tests/test_a.py; sed -i s/x/y/ $F",
    "sed -i s/x/y/ tests/test_a.py && uv run --group dev pytest tests/test_a.py", "cat tests/test_b.py",
])
def test_解鎖以後_只改寫出的檔案_照常放行(project, command):
    project.say("#解鎖測試 tests/test_a.py")
    answer, reason = project.bash(command)
    assert answer == "放行", reason


# ---- 轉向寫在最前面、PowerShell 的 return 後面接指令：和直接寫那個指令一樣 ----

@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "2>/dev/null rm tests/test_a.py"), ("Bash", ">/dev/null 2>&1 rm tests/test_a.py"),
    ("Bash", "X=1 2>/dev/null rm tests/test_a.py"), ("PowerShell", "return Remove-Item tests/test_a.py"),
    ("PowerShell", "if ($x) { return Remove-Item tests/test_a.py }"),
])
def test_沒解鎖_前面多了轉向或_return_刪除測試檔照樣擋下(project, tool, command):
    answer, reason = project.ask(tool, command=command)
    assert answer == "擋下", reason


@pytest.mark.parametrize("command", ["2>/dev/null cat tests/test_a.py", "2>/dev/null git diff tests/test_a.py"])
def test_沒解鎖_轉向寫在最前面的純查看_照常放行(project, command):
    answer, reason = project.bash(command)
    assert answer == "放行", reason
