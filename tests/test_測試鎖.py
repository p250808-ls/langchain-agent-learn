"""測試鎖（.claude/hooks/test_lock.py）的測試：解鎖只開放使用者寫出的檔案，平常的查詢不可以誤擋。

全部在暫存資料夾的假專案裡進行，不會碰到真的 tests/。
"""
import importlib.util
import io
import json
import subprocess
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


# ---- 每個動作做完就比對、下一個動作開始前再比對：沒經過使用者同意就變了，後面的修改先停下來 ----

ENDS = ["PostToolUse", "PostToolUseFailure"]             # 動作成功、動作失敗


class Steps:
    """AI 做一個動作（before）、動作做完（after）。中途取消的動作沒有 after。"""

    def __init__(self, project):
        self.project, self.root, self.count = project, project.root, 0

    def write(self, name, text="x = 2\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def before(self, tool="Bash", mode="auto", **data):
        self.count += 1
        self.last = {"tool_name": tool, "tool_input": data, "tool_use_id": f"t{self.count}", "permission_mode": mode}
        out = self.project.send({"hook_event_name": "PreToolUse", **self.last})
        hook = out.get("hookSpecificOutput", {})
        answer = {None: "放行", "ask": "問人", "deny": "擋下"}[hook.get("permissionDecision")]
        return answer, hook.get("permissionDecisionReason", "") + out.get("systemMessage", "")

    def edit(self, name, **more):
        return self.before("Edit", file_path=str(self.root / name), old_string="x", new_string="y", **more)

    def after(self, event="PostToolUse"):
        return self.project.send({"hook_event_name": event, **self.last}).get("systemMessage", "")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false",
                        "-c", "core.hooksPath=/dev/null", *args], cwd=self.root, check=True, capture_output=True)

    def stopped(self):
        """後面的修改是不是都停下來了；純查看要照常放行。"""
        assert self.before(command="cat tests/test_a.py")[0] == "放行"
        assert self.before(command="git diff tests/test_b.py")[0] == "放行"
        answers = {self.edit("app/a.py")[0], self.before(command="python x.py")[0], self.before(command="git push")[0]}
        assert len(answers) == 1, answers
        return answers == {"擋下"}


@pytest.fixture
def steps(project):
    return Steps(project)


def change_tests(steps, kind):
    if kind == "刪掉":
        (steps.root / "tests/test_b.py").unlink()
    else:
        steps.write("tests/test_b.py" if kind == "改了" else "tests/web/test_新的.py")
    return "tests/web/test_新的.py" if kind == "新增了" else "tests/test_b.py"


@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize("kind", ["改了", "新增了", "刪掉"])
def test_沒解鎖_指令改到測試檔_做完馬上停下來(steps, end, kind):
    assert steps.before(command="python x.py")[0] == "放行"
    name = change_tests(steps, kind)
    message = steps.after(end)
    assert "停下來" in message
    assert f"{kind}" in message
    for words in (name, f"#解鎖測試 {name}", "不要這些修改", "內容沒問題"):          # 哪個檔案、怎麼還原、怎麼同意
        assert words in message
    assert steps.stopped()
    assert steps.stopped()                   # 不是只擋一次
    assert name in steps.edit("app/a.py")[1]


@pytest.mark.parametrize("end", ENDS)
def test_做完以後的提醒_也要讓_AI_看到(steps, end):
    steps.before(command="python x.py")
    steps.write("tests/test_b.py")
    out = steps.project.send({"hook_event_name": end, **steps.last})
    assert out["hookSpecificOutput"]["hookEventName"] == end
    assert "tests/test_b.py" in out["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize("kind", ["改了", "新增了", "刪掉"])
def test_動作中途取消_下一個動作開始前就發現(steps, kind):
    assert steps.before(command="python x.py")[0] == "放行"
    change_tests(steps, kind)                # 取消的動作不會有做完的通知
    assert steps.stopped()


def test_背景程式在兩個動作之間改到_也會發現(steps):
    steps.before(command="python x.py")
    assert steps.after() == ""
    steps.write("tests/test_b.py")
    assert steps.stopped()


def test_測試檔變回原本的內容_就恢復正常(steps):
    steps.write("tests/test_b.py")
    assert steps.stopped()
    steps.write("tests/test_b.py", "x = 1\n")
    assert not steps.stopped()


# ---- 停下來以後：怎麼同意、怎麼還原 ----

@pytest.fixture
def stopped(steps):
    steps.before(command="python x.py")
    steps.write("tests/test_b.py")
    steps.after()
    return steps


def test_使用者看過清單_打解鎖測試不寫檔名_就算同意(stopped):
    message = stopped.project.say("#解鎖測試")
    assert "tests/test_b.py" in message
    assert not stopped.stopped()
    assert "tests/test_b.py" in stopped.project.end_turn()             # 改了什麼照樣存下來
    assert not stopped.stopped()


def test_看到清單以後又被改了_剛才的同意不算(stopped):
    stopped.write("tests/test_b.py", "x = 3\n")
    assert "又被改了" in stopped.project.say("#解鎖測試")
    assert stopped.stopped()
    stopped.project.say("#解鎖測試")
    assert not stopped.stopped()


def test_還沒看過清單_解鎖不算同意(steps):
    steps.write("tests/test_b.py")
    assert "tests/test_b.py" in steps.project.say("#解鎖測試")
    assert steps.stopped()


@pytest.mark.parametrize("prompt", ["好", "繼續", "#同意關卡", "#解鎖測試 tests/test_a.py",
                                    '<pasted_content id="1">#解鎖測試</pasted_content id="1">',
                                    "<task-notification>背景工作完成</task-notification>"])
def test_其他訊息_都不算同意測試檔的修改(stopped, prompt):
    assert "tests/test_b.py" in stopped.project.say(prompt)
    assert stopped.stopped()


def test_使用者解鎖那個檔案_AI_可以改回來(stopped):
    stopped.project.say("#解鎖測試 tests/test_b.py")
    assert stopped.edit("tests/test_b.py")[0] == "放行"
    stopped.write("tests/test_b.py", "x = 1\n")
    assert stopped.after() == ""
    stopped.project.end_turn()
    assert not stopped.stopped()


def test_這一輪結束_沒經過同意的修改不會被記成同意(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    steps.write("tests/test_a.py")
    steps.write("tests/test_b.py")
    message = steps.project.end_turn()
    assert "鎖回" in message
    assert "#解鎖測試 tests/test_b.py" in message
    assert "#解鎖測試 tests/test_a.py" not in message
    assert steps.stopped()
    assert "tests/test_b.py" in steps.project.say("你好")


# ---- 不可以誤擋：解鎖那一輪 ----

@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize("name", ["tests/test_a.py", "tests/test_新的.py"])
def test_解鎖那一輪_改寫出檔名的檔案_不會停(steps, end, name):
    steps.project.say(f"#解鎖測試 {name}")
    for text in ("x = 2\n", "x = 3\n"):
        assert steps.edit(name)[0] == "放行"
        steps.write(name, text)
        assert steps.after(end) == ""
    assert not steps.stopped()
    steps.project.end_turn()
    assert not steps.stopped()               # 鎖回以後，這一輪改的都算同意過


@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize("prompt", ["#解鎖測試 tests/test_a.py", "#解鎖測試"])
@pytest.mark.parametrize("action", [
    {"tool": "Edit", "file_path": "tests/test_b.py", "old_string": "x", "new_string": "y"},
    {"command": "sed -i s/1/2/ tests/test_b.py"}, {"command": "rm tests/test_b.py"},
    {"command": "python x.py tests/test_b.py"},
])
def test_解鎖那一輪_改其他測試檔_使用者在視窗同意了_不會停(steps, end, prompt, action):
    steps.project.say(prompt)
    assert steps.before(**action)[0] == "問人"
    if action.get("command", "").startswith("rm"):
        (steps.root / "tests/test_b.py").unlink()
    else:
        steps.write("tests/test_b.py")
    assert steps.after(end) == ""
    assert not steps.stopped()
    steps.project.end_turn()
    assert not steps.stopped()


def test_解鎖那一輪_偷改沒解鎖的檔案_要停(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    steps.before(command="python x.py")
    steps.write("tests/test_b.py")
    assert "tests/test_b.py" in steps.after()
    assert steps.stopped()
    assert steps.edit("tests/test_a.py")[0] == "擋下"


def test_視窗同意的是一個檔案_另外改到的檔案要停(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    assert steps.before(command="sed -i s/1/2/ tests/test_b.py")[0] == "問人"
    steps.write("tests/test_b.py")
    steps.write("tests/web/test_c.py")
    message = steps.after()
    assert "tests/web/test_c.py" in message
    assert "tests/test_b.py" not in message
    assert steps.stopped()


def test_視窗的同意只算那一個動作(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    steps.edit("tests/test_b.py")
    steps.write("tests/test_b.py")
    assert steps.after() == ""
    steps.before(command="python x.py")
    steps.write("tests/test_b.py", "x = 3\n")
    assert "tests/test_b.py" in steps.after()
    assert steps.stopped()


def test_不會跳視窗的模式_不算同意(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    steps.edit("tests/test_b.py", mode="bypassPermissions")
    steps.write("tests/test_b.py")
    assert "tests/test_b.py" in steps.after()


def test_沒解鎖_視窗只說可能會改到_真的改到要停(steps):
    assert steps.before(command="python x.py tests/test_b.py")[0] == "問人"
    steps.write("tests/test_b.py")
    assert "tests/test_b.py" in steps.after()
    assert steps.stopped()


# ---- 不可以誤擋：切換分支、合併；自己改回舊版再提交不算 ----

@pytest.fixture
def branches(steps):
    """main 和 b 的 test_b.py 不一樣，b 另外多一個測試檔；兩個分支的內容使用者都同意過。現在在 b。"""
    steps.write(".gitignore", ".claude/\n__pycache__/\n")
    steps.git("init", "-q", "-b", "main")
    steps.git("add", "-A")
    steps.git("commit", "-q", "-m", "開始")
    steps.before(command="git status")       # 記下現在在哪個提交
    steps.git("switch", "-q", "-c", "b")
    steps.project.say("#解鎖測試 tests/test_b.py tests/test_d.py")
    steps.write("tests/test_b.py", "x = 'b'\n")
    steps.write("tests/test_d.py", "x = 'd'\n")
    steps.git("add", "-A")
    steps.git("commit", "-q", "-m", "b")
    steps.project.end_turn()
    assert not steps.stopped()
    return steps


def test_切換到同意過的分支_不會停_顯示一行通知(branches):
    for branch in ("main", "b"):
        assert branches.before(command=f"git switch {branch}")[0] == "放行"
        branches.git("switch", "-q", branch)
        notice = branches.after()
        assert "同意過的版本" in notice
        assert "tests/test_b.py" in notice
        assert "tests/test_d.py" in notice
        assert "\n" not in notice
        assert not branches.stopped()
        assert branches.project.end_turn() == ""


@pytest.mark.parametrize("options", [(), ("--no-ff", "-m", "合併")])
def test_合併同意過的分支_不會停_顯示一行通知(branches, options):
    branches.git("switch", "-q", "main")
    branches.edit("app/a.py")
    branches.git("merge", "-q", *options, "b")
    answer, notice = branches.edit("app/a.py")
    assert answer == "放行"
    assert "tests/test_b.py" in notice
    assert not branches.stopped()


def test_解鎖那一輪切換分支_不會停(branches):
    branches.project.say("#解鎖測試 tests/test_a.py")
    branches.write("tests/test_a.py")
    branches.git("commit", "-q", "-am", "改 a")
    branches.before(command="git switch main")
    branches.git("switch", "-q", "main")
    assert "同意過的版本" in branches.after()
    assert not branches.stopped()
    branches.project.end_turn()
    assert not branches.stopped()


def test_切到沒同意過內容的分支_要停_切回來就恢復(branches):
    branches.git("switch", "-q", "-c", "c")
    branches.write("tests/test_b.py", "x = '沒看過'\n")
    branches.git("commit", "-q", "-am", "c")
    assert branches.stopped()
    branches.git("switch", "-q", "b")
    assert not branches.stopped()


@pytest.mark.parametrize("then", [(), ("switch", "-q", "-c", "新分支")])
def test_自己把測試檔改回舊版再提交_不算切換分支(branches, then):
    branches.before(command="python x.py")
    branches.write("tests/test_b.py", "x = 1\n")               # main 上的舊版，使用者以前同意過
    branches.git("commit", "-q", "-am", "偷偷改回去")
    if then:
        branches.git(*then)
    assert "tests/test_b.py" in branches.after()
    assert branches.stopped()


def test_切換分支以後又改了測試檔_要停(branches):
    branches.before(command="python x.py")
    branches.git("switch", "-q", "main")
    branches.write("tests/test_b.py", "x = '另外改的'\n")
    assert "tests/test_b.py" in branches.after()
    assert branches.stopped()


# ---- 不可以誤擋：跑測試的暫存檔、第一次使用 ----

@pytest.mark.parametrize("name", ["tests/__pycache__/test_a.cpython-312.pyc", "tests/web/__pycache__/x.py",
                                  "tests/.pytest_cache/v/cache/lastfailed", "tests/test_a.pyc"])
def test_跑測試產生的暫存檔_不會停(steps, name):
    assert steps.before(command="uv run --group dev pytest")[0] == "放行"
    steps.write(name)
    assert steps.after() == ""
    assert not steps.stopped()
    assert steps.project.end_turn() == ""


def test_第一次使用_還沒有紀錄_不會停(steps):
    for path in (steps.root / ".claude/test-lock").iterdir():
        path.unlink()
    steps.write("tests/test_b.py", "x = 9\n")
    assert steps.before(command="python x.py")[0] == "放行"
    assert steps.after() == ""
    steps.write("tests/test_b.py")           # 第一個動作開始時就記下來了，之後改到要停
    assert steps.stopped()


def only_old_record(steps, files):
    """只有舊版測試鎖留下的紀錄（每個測試檔的內容）。"""
    folder = steps.root / ".claude/test-lock"
    for path in folder.iterdir():
        path.unlink()
    (folder / "baseline.json").write_text(json.dumps(files), encoding="utf-8")


def test_只有舊版的紀錄_內容一樣就不會停_不一樣要停(steps):
    files = {name: "x = 1\n" for name in ("tests/test_a.py", "tests/test_b.py", "tests/web/test_c.py")}
    only_old_record(steps, files)
    assert not steps.stopped()
    only_old_record(steps, files)
    steps.write("tests/test_b.py")
    assert steps.stopped()


def test_測試鎖的紀錄壞了_要停_使用者同意以後恢復(steps):
    (steps.root / ".claude/test-lock/state.json").write_text('{"data": {}, "seal": "假的"}', encoding="utf-8")
    answer, reason = steps.edit("app/a.py")
    assert answer == "擋下"
    assert "紀錄" in reason
    assert steps.stopped()
    steps.project.say("#解鎖測試")
    assert not steps.stopped()
    steps.write("tests/test_b.py")           # 恢復以後照樣比對
    assert steps.stopped()


def test_比對出錯時_不可以放行(steps, monkeypatch):
    def broken(*args):
        raise RuntimeError("壞了")
    monkeypatch.setattr(sys.modules["shared"], "load_record", broken)
    assert steps.before(command="python x.py")[0] == "擋下"
    assert "沒辦法確認" in steps.after("PostToolUseFailure")


def test_兩種關鍵字連著打_也算同意測試檔的修改(stopped):
    stopped.project.say("#同意關卡 #解鎖測試")
    assert not stopped.stopped()


def test_紀錄壞了_不可以叫使用者打沒有用的檔名(steps):
    (steps.root / ".claude/test-lock/state.json").write_text("壞掉", encoding="utf-8")
    reason = steps.edit("app/a.py")[1]
    assert "請 AI 用 git 比對給你看" in reason
    assert "不要這些修改" not in reason


def test_解鎖那一輪_視窗沒說出檔名的檔案_同意也不算(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    assert steps.before(command="rm tests/test_a.py $X")[0] == "問人"
    (steps.root / "tests/test_b.py").unlink()
    assert "tests/test_b.py" in steps.after()
    assert steps.stopped()


def test_使用者拒絕的動作_之後改到那個檔案_不算同意(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    assert steps.edit("tests/test_b.py")[0] == "問人"          # 使用者按了拒絕：動作沒有執行，也沒有做完的通知
    steps.before(command="python x.py")
    steps.write("tests/test_b.py")
    assert "tests/test_b.py" in steps.after()
    assert steps.stopped()
