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


# ---- 第 1 輪審查：訊息教的那一行照抄要有用；說不要的，不可以記成同意 ----

ODD_NAMES = ["tests/my data.json", "tests/資料(1).py", "tests/資料（1）.py", "tests/Makefile", "tests/a,b.py",
             "tests/a，b.py", "tests/it's.py", "tests/「引號」.py", "tests/a b c", "tests/a 和 b.py", "tests/、x.py"]


def taught(message, *words):
    """訊息裡教使用者打的那一行（有這些字的）。"""
    lines = [line.strip() for line in message.splitlines() if line.strip().startswith("#")]
    found = [line for line in lines if all(w in line for w in words)]
    assert found, message
    return found[0]


def agree_line(message):
    return next(line for line in reversed([x.strip() for x in message.splitlines()]) if line.endswith("#解鎖測試"))


def spoil(steps, names, kind="改了"):
    """使用者同意過的檔案，被一個指令偷改（或刪掉、新增）；回傳停下來的訊息。"""
    if kind != "新增了":
        steps.project.say("#解鎖測試")
        for name in names:
            steps.before("Write", file_path=str(steps.root / name), content="x = 1\n")
            steps.write(name, "x = 1\n")
            assert steps.after() == ""
        steps.project.end_turn()
    steps.before(command="python x.py")
    for name in names:
        if kind == "刪掉":
            (steps.root / name).unlink()
        else:
            steps.write(name, "x = '壞'\n")
    return steps.after()


@pytest.mark.parametrize("kind", ["改了", "新增了", "刪掉"])
@pytest.mark.parametrize("name", ODD_NAMES)
def test_檔名特殊_照抄還原那一行_可以改回來(steps, name, kind):
    message = steps.project.say(taught(spoil(steps, [name], kind), name))
    assert "已記住你同意" not in message
    assert steps.edit(name)[0] == "放行"
    if kind == "新增了":
        (steps.root / name).unlink()
    else:
        steps.write(name, "x = 1\n")
    assert steps.after() == ""
    steps.project.end_turn()
    assert not steps.stopped()


@pytest.mark.parametrize("name", ODD_NAMES)
def test_檔名特殊_照抄了卻沒改回來_繼續停著(steps, name):
    message = spoil(steps, [name, "tests/test_b.py"])
    steps.project.say(taught(message, name))
    ended = steps.project.end_turn()
    assert "還沒還原" in ended
    assert name in ended
    assert steps.stopped()


def test_一次改到很多檔案_照抄還原那一行也要有用(steps):
    names = [f"tests/資料 {n}.py" for n in range(30)]
    steps.project.say(taught(spoil(steps, names), names[0]))
    for name in names:
        assert steps.edit(name)[0] == "放行"
        steps.write(name, "x = 1\n")
        steps.after()
    steps.project.end_turn()
    assert not steps.stopped()


@pytest.mark.parametrize(("words", "unread"), [
    ("不要這些修改", "不要這些修改"), ("改回來", "改回來"), ("請把 tests/test_b.py 改回來", "請把"),
    ("tests/沒有副檔名的別的檔", "tests/沒有副檔名的別的檔"),
    ("tests/test_b.py 不要動", "不要動"),
    ("繼續", "繼續"), ("\n繼續做", "繼續做"), ("？", "？"),
    ('<pasted_content id="1">請修正</pasted_content id="1">', "貼上"), ("#還原關卡", "#還原關卡"),
])
def test_停下來時_後面接了別的字_不算同意_要說讀不懂哪裡(stopped, words, unread):
    message = stopped.project.say(f"#解鎖測試 {words}")
    assert "不算同意" in message
    assert unread in message.split("不算同意", 1)[1]
    assert "已記住你同意" not in message
    assert taught(message, "tests/test_b.py")            # 告訴使用者該怎麼打
    assert agree_line(message)
    assert stopped.stopped()
    stopped.project.end_turn()
    assert stopped.stopped()


@pytest.mark.parametrize("prompt", ["#解鎖測試", " #解鎖測試 \n", "#解鎖測試。", "#同意關卡 #解鎖測試",
                                    "#解鎖測試 #同意關卡",
                                    "#同意關卡\n#解鎖測試"])
def test_停下來時_單獨打或和同意關卡連著打_才算同意(stopped, prompt):
    assert "已記住你同意" in stopped.project.say(prompt)
    assert not stopped.stopped()


@pytest.mark.parametrize("words", ["test_b.py", "tests/test_b.py", "./tests/test_b.py", "tests\\test_b.py",
                                   "「test_b.py」",
                                   "tests/test_b.py 請改回來", "tests/test_b.py，不要動 tests/test_a.py"])
@pytest.mark.parametrize("kind", ["改了", "刪掉"])
def test_停下來時_寫出檔名_是要還原_不是同意(steps, words, kind):
    spoil(steps, ["tests/test_b.py"], kind)
    message = steps.project.say(f"#解鎖測試 {words}")
    assert "已記住你同意" not in message
    assert steps.edit("tests/test_b.py")[0] == "放行"
    assert "還沒還原" in steps.project.end_turn()
    assert steps.stopped()


def test_停下來時_只寫出一部分檔案_沒寫的繼續停_並說出讀不懂哪裡(steps):
    spoil(steps, ["tests/test_a.py", "tests/test_b.py"])
    message = steps.project.say("#解鎖測試 tests/test_a.py 還有另一個也要")
    assert "還有另一個也要" in message
    assert "tests/test_b.py" in message
    assert steps.stopped()


# ---- 解鎖要還原的那一輪，結束時的三種結果 ----

@pytest.mark.parametrize("kind", ["改了", "刪掉", "新增了"])
@pytest.mark.parametrize("ending", ["改回原本", "沒有改", "改成別的", "改成別的又變回壞的"])
def test_解鎖要還原的那一輪_結束時的結果(steps, kind, ending):
    name = "tests/web/test_新的.py" if kind == "新增了" else "tests/test_b.py"
    steps.project.say(taught(spoil(steps, [name], kind), name))
    path, bad = steps.root / name, None if kind == "刪掉" else "x = '壞'\n"

    def put(text):
        steps.before("Write", file_path=str(path), content="x")
        if text is None:
            path.unlink(missing_ok=True)
        else:
            steps.write(name, text)
        assert steps.after() == ""
    if ending.startswith("改成別的"):
        put("x = '另一種'\n")
    if ending == "改成別的又變回壞的":
        put(bad)
    if ending == "改回原本":
        put(None if kind == "新增了" else "x = 1\n")
    message = steps.project.end_turn()
    if ending in ("沒有改", "改成別的又變回壞的"):
        assert "還沒還原" in message
        assert taught(message, name)
        assert steps.stopped()
        assert "已記住你同意" in steps.project.say("#解鎖測試")            # 不會卡死
        assert not steps.stopped()
        return
    assert "還沒還原" not in message
    assert ("別的內容" in message) == (ending == "改成別的")
    if ending == "改成別的":
        assert name in message
    assert not steps.stopped()


def test_解鎖要還原的那一輪_中斷沒有正常結束_壞的內容也不算同意(stopped):
    stopped.project.say("#解鎖測試 tests/test_b.py")
    assert "還沒還原" in stopped.project.say("繼續")
    assert stopped.stopped()


def test_解鎖的紀錄中途不見了_壞的內容照樣停_記號不會留到下一次(stopped):
    stopped.project.say("#解鎖測試 tests/test_b.py")
    (stopped.root / ".claude/test-lock/unlocked").unlink()
    assert stopped.stopped()
    stopped.project.end_turn()
    stopped.write("tests/test_b.py", "x = 1\n")
    stopped.project.say("#解鎖測試 tests/test_b.py")          # 已經正常了：這次是平常的解鎖
    stopped.edit("tests/test_b.py")
    stopped.write("tests/test_b.py")
    assert stopped.after() == ""
    assert "還沒還原" not in stopped.project.end_turn()
    assert not stopped.stopped()


def test_還沒還原_可以再解鎖一次改回來(stopped):
    for _ in range(2):
        stopped.project.say("#解鎖測試 tests/test_b.py")
        assert "還沒還原" in stopped.project.end_turn()
    stopped.project.say("#解鎖測試 tests/test_b.py")
    stopped.edit("tests/test_b.py")
    stopped.write("tests/test_b.py", "x = 1\n")
    stopped.after()
    assert "還沒還原" not in stopped.project.end_turn()
    assert not stopped.stopped()


# ---- 沒有停下來時，#解鎖測試 的用法和以前一樣 ----

@pytest.mark.parametrize(("prompt", "opened"), [
    ("#解鎖測試", []), ("#解鎖測試 修正錯誤", []), ("#解鎖測試 tests/test_a.py", ["tests/test_a.py"]),
    ('#解鎖測試 test_a.py\n<pasted_content id="1">做這件事，不要動 tests/test_b.py</pasted_content id="1">',
     ["tests/test_a.py"]),
    ('#解鎖測試\n<pasted_content id="1">做這件事</pasted_content id="1">', []),
    ("#解鎖測試 tests/test_a.py 不要動", []),
])
def test_沒有停下來時_用法和以前一樣(steps, prompt, opened):
    message = steps.project.say(prompt)
    assert "已解鎖" in message
    assert "不算同意" not in message
    for name in ("tests/test_a.py", "tests/test_b.py"):
        assert steps.edit(name)[0] == ("放行" if name in opened else "問人")


# ---- 規格、關卡和測試檔同時停下來 ----

class Both:
    """守門員和測試鎖一起執行：每個事件兩支程式都收到，和 Claude Code 一樣。"""

    def __init__(self, steps, capsys, monkeypatch):
        self.steps, self.root, self.capsys, self.monkeypatch = steps, steps.root, capsys, monkeypatch
        self.guard = sys.modules["guard"]

    def gate(self, event):
        data = json.dumps({"cwd": str(self.root), "session_id": "s1", "permission_mode": "auto", **event}).encode()
        self.monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
        self.capsys.readouterr()
        self.guard.main()
        printed = self.capsys.readouterr().out.strip()
        return json.loads(printed) if printed else {}

    def say(self, prompt):
        return (self.gate({"hook_event_name": "UserPromptSubmit", "prompt": prompt}).get("systemMessage", ""),
                self.steps.project.say(prompt))

    def end_turn(self):
        return self.gate({"hook_event_name": "Stop"}).get("systemMessage", ""), self.steps.project.end_turn()

    def before(self, tool="Bash", **data):
        level, _ = self.steps.before(tool, **data)
        hook = self.gate({"hook_event_name": "PreToolUse", **self.steps.last}).get("hookSpecificOutput", {})
        mine = {None: "放行", "ask": "問人", "deny": "擋下"}[hook.get("permissionDecision")]
        return max(level, mine, key=["放行", "問人", "擋下"].index)

    def after(self):
        gate = self.gate({"hook_event_name": "PostToolUse", **self.steps.last}).get("systemMessage", "")
        return gate, self.steps.after()

    def put(self, name, text):
        """AI 用編輯工具改一個檔案；被擋下就不會改到。"""
        level = self.before("Write", file_path=str(self.root / name), content=text)
        if level != "擋下":
            self.steps.write(name, text)
            self.after()
        return level

    def stopped(self):
        return self.before("Write", file_path=str(self.root / "app/a.py"), content="y") == "擋下"


@pytest.fixture
def pair(steps, capsys, monkeypatch):
    made = Both(steps, capsys, monkeypatch)
    steps.write("CLAUDE.md", "# 規則\n")
    made.say("#同意關卡")
    assert not made.stopped()
    return made


def break_both(pair, names=("tests/test_b.py",)):
    pair.before(command="python x.py")
    pair.steps.write("CLAUDE.md", "# 壞\n")
    for name in names:
        pair.steps.write(name, "x = '壞'\n")
    return pair.after()


def test_只有測試檔停下來_訊息只教測試檔的打法(pair):
    pair.before(command="python x.py")
    pair.steps.write("tests/test_b.py")
    gate, lock = pair.after()
    assert gate == ""
    assert taught(lock, "tests/test_b.py") == "#解鎖測試 tests/test_b.py"
    assert agree_line(lock) == "#解鎖測試"
    assert "關卡" not in lock


def test_只有關卡停下來_訊息和以前一樣(pair):
    pair.before(command="python x.py")
    pair.steps.write("CLAUDE.md", "# 壞\n")
    gate, lock = pair.after()
    assert lock == ""
    assert pair.guard.HOW in gate


@pytest.mark.parametrize("name", ["tests/test_b.py", "tests/my data.json", "tests/a b c"])
def test_同時停下來_兩邊的訊息都有一次處理的那一行(pair, name):
    for message in (*break_both(pair, [name]), *pair.say("怎麼了？"), *pair.end_turn()):
        assert taught(message, name) == f"#還原關卡 #解鎖測試 {name}"
        assert agree_line(message) == "#同意關卡 #解鎖測試"


def test_同時停下來_照抄同意那一行_兩邊都恢復(pair):
    _, message = break_both(pair)
    pair.say(agree_line(message))
    assert not pair.stopped()
    pair.end_turn()
    assert not pair.stopped()


@pytest.mark.parametrize("name", ["tests/test_b.py", "tests/my data.json", "tests/a b c"])
def test_同時停下來_照抄還原那一行_兩邊都可以改回來(pair, name):
    _, message = break_both(pair, [name])
    new = name != "tests/test_b.py"
    pair.say(taught(message, name))
    assert pair.put("CLAUDE.md", "# 規則\n") == "問人"
    if new:
        assert pair.before("Write", file_path=str(pair.root / name), content="") == "放行"
        (pair.root / name).unlink()
        pair.after()
    else:
        assert pair.put(name, "x = 1\n") == "放行"
    assert not any("停下來" in text for text in pair.end_turn())
    assert not pair.stopped()


@pytest.mark.parametrize("prompt", ["#解鎖測試 tests/test_b.py\n#還原關卡", "#解鎖測試 tests/test_b.py #還原關卡",
                                    "#解鎖測試 #還原關卡 tests/test_b.py", "#還原關卡\n#解鎖測試 test_b.py"])
def test_同時停下來_兩個關鍵字誰先誰後都有用(pair, prompt):
    break_both(pair)
    pair.say(prompt)
    assert pair.put("CLAUDE.md", "# 規則\n") == "問人"
    assert pair.put("tests/test_b.py", "x = 1\n") == "放行"
    pair.end_turn()
    assert not pair.stopped()


def test_先寫檔名再同意關卡_關卡算同意_測試檔可以改回來(pair):
    break_both(pair)
    pair.say("#解鎖測試 tests/test_b.py #同意關卡")
    assert pair.put("tests/test_b.py", "x = 1\n") == "放行"
    pair.end_turn()
    assert not pair.stopped()


def test_檔名太特別_後面的關鍵字認不出來_要說正確的順序(pair):
    break_both(pair, ["tests/a b c"])
    _, message = pair.say("#解鎖測試 tests/a b c #還原關卡")
    assert "放在最前面" in message
    assert "#還原關卡" in message


@pytest.mark.parametrize("words", ["tests/test_a.py 說明：不要打 #同意關卡", "tests/test_a.py #同意關卡嗎？",
                                   "tests/test_a.py 他說\n#同意關卡", "修正 tests/test_a.py #同意關卡",
                                   "tests/test_a.py #同意關卡 是什麼意思"])
def test_句子裡提到同意關卡_不算同意(pair, words):
    pair.before(command="python x.py")
    pair.steps.write("CLAUDE.md", "# 壞\n")
    pair.after()
    pair.say(f"#解鎖測試 {words}")
    assert pair.before("Write", file_path=str(pair.root / "app/a.py"), content="y") == "擋下"


def test_同時停下來_分兩則訊息還原_壞內容不可以記成同意(pair):
    break_both(pair)
    pair.say("#還原關卡")
    assert pair.put("CLAUDE.md", "# 規則\n") == "擋下"
    pair.end_turn()
    pair.say("#解鎖測試 tests/test_b.py")
    assert pair.put("tests/test_b.py", "x = 1\n") == "擋下"
    assert "還沒還原" in pair.end_turn()[1]
    _, message = pair.say("#還原關卡")
    assert "tests/test_b.py" in message
    assert pair.stopped()
    pair.end_turn()
    pair.say(taught(message, "tests/test_b.py"))         # 照訊息打，兩邊都改得回來
    assert pair.put("CLAUDE.md", "# 規則\n") == "問人"
    assert pair.put("tests/test_b.py", "x = 1\n") == "放行"
    pair.end_turn()
    assert not pair.stopped()


@pytest.mark.parametrize(("first", "second"), [("#同意關卡", "#解鎖測試"), ("#解鎖測試", "#同意關卡")])
def test_同時停下來_分兩則訊息同意_也可以(pair, first, second):
    break_both(pair)
    pair.say(first)
    pair.end_turn()
    assert pair.stopped()
    pair.say(second)
    assert not pair.stopped()


def test_測試檔沒問題_關卡要改回來_分兩則打(pair):
    break_both(pair)
    pair.say("#解鎖測試")
    pair.end_turn()
    pair.say("#還原關卡")
    assert pair.put("CLAUDE.md", "# 規則\n") == "問人"
    pair.end_turn()
    assert not pair.stopped()
    assert "壞" in (pair.root / "tests/test_b.py").read_text(encoding="utf-8")


def test_測試鎖的紀錄壞了_關卡也停下來_照訊息的順序可以還原(pair):
    (pair.root / ".claude/test-lock/state.json").write_text("壞掉", encoding="utf-8")
    pair.steps.write("CLAUDE.md", "# 壞\n")
    pair.before(command="python x.py")
    _, message = pair.say("怎麼了？")
    assert "先打 #解鎖測試，下一則再打 #還原關卡" in message
    pair.say("#解鎖測試")
    pair.end_turn()
    pair.say("#還原關卡")
    assert pair.put("CLAUDE.md", "# 規則\n") == "問人"
    assert not pair.stopped()


def test_守門員的紀錄壞了_測試檔也停下來_不可以叫使用者打沒用的還原(pair):
    break_both(pair)
    pair.guard.state_file(pair.root).unlink()
    pair.guard.approved_file(pair.root).unlink()
    for message in pair.say("怎麼了？"):
        assert "#還原關卡" not in message
        assert agree_line(message) == "#同意關卡 #解鎖測試"
    pair.say("#同意關卡 #解鎖測試 tests/test_b.py")
    assert pair.put("tests/test_b.py", "x = 1\n") == "放行"


def test_一邊看另一邊有沒有停下來_不會改到對方的紀錄(pair, monkeypatch):
    break_both(pair)
    folders = [pair.root / ".claude/guard", pair.root / ".claude/test-lock"]
    lock = sys.modules.get("test_lock") or importlib.import_module("test_lock")
    before = {p: p.read_bytes() for folder in folders for p in folder.iterdir()}
    assert pair.guard.review(pair.root, write=False).problem
    assert lock.review(pair.root, write=False).problem
    assert {p: p.read_bytes() for folder in folders for p in folder.iterdir()} == before


def test_測試鎖的紀錄壞了_寫檔名也沒辦法還原_要說清楚(steps):
    (steps.root / ".claude/test-lock/state.json").write_text("壞掉", encoding="utf-8")
    steps.edit("app/a.py")
    message = steps.project.say("#解鎖測試 tests/test_b.py")
    assert "不算同意" in message
    assert "已解鎖" not in message
    assert steps.stopped()


def test_要改回來的檔案_也要告訴_AI_改回什麼內容(stopped):
    out = stopped.project.send({"hook_event_name": "UserPromptSubmit", "prompt": "#解鎖測試 tests/test_b.py"})
    context = out["hookSpecificOutput"]["additionalContext"]
    for words in ("改回原本的內容", "tests/test_b.py", "先改規格和關卡"):
        assert words in context


def test_看不出另一邊有沒有停下來時_自己照樣擋下(pair, monkeypatch):
    break_both(pair)
    monkeypatch.setitem(sys.modules, "test_lock", None)          # 守門員載入不了測試鎖
    out = pair.gate({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "z",
                     "tool_input": {"command": "python x.py"}})
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert pair.guard.HOW in out["hookSpecificOutput"]["permissionDecisionReason"]


# ---- 第 2 輪審查：看過的清單才算數、沒看過不解鎖、沒存到的版本不可以亂改、還原以前先備份 ----

BOTH = ["tests/test_a.py", "tests/test_b.py"]


def told(steps, prompt):
    """使用者送出一則訊息：回傳（使用者看到的, AI 收到的）。"""
    out = steps.project.send({"hook_event_name": "UserPromptSubmit", "prompt": prompt})
    return out.get("systemMessage", ""), out.get("hookSpecificOutput", {}).get("additionalContext", "")


def backups(steps):
    return sorted((steps.root / ".claude/test-lock").glob("backup-*"))


@pytest.mark.parametrize("first", BOTH)
def test_先說不要一個_被中斷_再同意另一個_不可以連不要的一起同意(steps, first):
    spoil(steps, BOTH)
    message = steps.project.say(f"#解鎖測試 {first}")           # 這時的清單只列另一個檔案
    assert f"改了：{first}" not in message
    message = steps.project.say("#解鎖測試")                    # 上一輪沒有正常結束
    assert "已記住你同意" not in message
    for name in BOTH:
        assert f"改了：{name}" in message                       # 重新列出全部
    assert steps.stopped()
    assert "已記住你同意" in steps.project.say("#解鎖測試")      # 看過完整的清單再打，才算同意
    assert not steps.stopped()


def test_同時停下來_先說不要一個_被中斷_再照打同意那一行_也一樣(pair):
    break_both(pair, BOTH)
    _, message = pair.say("#解鎖測試 tests/test_a.py")
    _, message = pair.say(agree_line(message))
    assert "已記住你同意" not in message
    assert pair.stopped()


def test_看過清單以後_又多停了一個檔案_同意不算(steps):
    spoil(steps, ["tests/test_b.py"])
    steps.write("tests/test_a.py", "x = '也壞'\n")
    assert "已記住你同意" not in steps.project.say("#解鎖測試")
    assert steps.stopped()


def test_看過清單以後_有一個自己變回來了_清單多列也不算(steps):
    spoil(steps, BOTH)
    steps.write("tests/test_a.py", "x = 1\n")
    assert "已記住你同意" not in steps.project.say("#解鎖測試")
    assert steps.stopped()


def test_檔案變了還沒看過清單_照平常解鎖_不解鎖也不叫_AI_改(steps):
    steps.write("tests/test_b.py", "x = '使用者自己寫的'\n")
    steps.write("tests/test_new.py", "x = '使用者自己新增的'\n")
    prompt = "#解鎖測試 tests/test_b.py tests/test_new.py 請接著補步驟"
    message, context = told(steps, prompt)
    assert "還沒看過" in message
    assert "已解鎖" not in message
    assert "改了：tests/test_b.py" in message
    assert "新增了：tests/test_new.py" in message
    assert "改回" not in context.split("怎麼辦", 1)[0]
    assert "已用 #解鎖測試 解鎖" not in context
    assert steps.edit("tests/test_b.py")[0] == "擋下"
    assert not backups(steps)
    steps.project.say("#解鎖測試")                              # 看過了：是我自己改的，同意
    assert not steps.stopped()


def test_切到有新測試檔的分支_直接解鎖那個檔案_先列出來(branches):
    branches.git("switch", "-q", "-c", "feat")
    branches.write("tests/test_new.py")
    branches.git("add", "-A")
    branches.git("commit", "-q", "-m", "new")
    message, context = told(branches, "#解鎖測試 tests/test_new.py")
    assert "還沒看過" in message
    assert "已解鎖" not in message
    assert "刪掉" not in context
    assert "已記住你同意" in branches.project.say("#解鎖測試")
    assert "已解鎖" in branches.project.say("#解鎖測試 tests/test_new.py")
    assert branches.edit("tests/test_new.py")[0] == "放行"


def test_看過清單以後內容又變了_寫檔名也先不解鎖(stopped):
    stopped.write("tests/test_b.py", "x = 3\n")
    message = stopped.project.say("#解鎖測試 tests/test_b.py")
    assert "已解鎖" not in message
    assert not backups(stopped)
    assert "已解鎖" in stopped.project.say("#解鎖測試 tests/test_b.py")


@pytest.mark.parametrize("name", ["tests/test_b.py", "tests/test_new.py"])
def test_同意過的內容又被改壞_測試鎖沒存到那一版_叫_AI_不要改也不要刪(steps, name):
    steps.project.say("#解鎖測試")
    assert steps.edit(name)[0] == "問人"                        # 使用者在視窗同意了這一版
    steps.write(name, "x = '同意過的'\n")
    assert steps.after() == ""
    steps.before(command="python x.py")
    steps.write(name, "x = '壞'\n")
    steps.after()
    message, context = told(steps, taught(steps.project.end_turn(), name))
    assert "沒有存到" in message
    assert name in message
    assert "不要改、也不要刪" in context
    assert "改回原本的內容（在" not in context
    assert "那裡沒有的檔案就刪掉" not in context


def test_兩個檔案_只有一個存到同意的那一版_分開說(steps):
    steps.project.say("#解鎖測試")
    steps.edit("tests/test_b.py")
    steps.write("tests/test_b.py", "x = '同意過的'\n")
    steps.after()
    steps.before(command="python x.py")
    for name in BOTH:
        steps.write(name, "x = '壞'\n")
    steps.after()
    _, context = told(steps, taught(steps.project.end_turn(), *BOTH))
    back, keep = context.split("沒有存到", 1)
    assert "tests/test_a.py" in back
    assert "tests/test_b.py" not in back
    assert "tests/test_b.py" in keep.split("使用者已用", 1)[0]


def test_還原以前_先把現在的內容原封不動備份(steps):
    picture = bytes(range(256)) + b"\r\n\x89PNG\n\r"
    spoil(steps, ["tests/my data.json"], "新增了")
    (steps.root / "tests/圖片.png").write_bytes(picture)
    steps.before(command="python x.py")
    message, context = told(steps, taught(steps.after() or steps.project.end_turn(), "tests/my data.json"))
    folder, = backups(steps)
    assert (folder / "tests/圖片.png").read_bytes() == picture
    assert (folder / "tests/my data.json").read_text(encoding="utf-8") == "x = '壞'\n"
    for text in (message, context):
        assert folder.relative_to(steps.root).as_posix() in text


def test_同意過的圖片被改掉_存的是亂碼_不可以叫_AI_照著還原(steps):
    path = steps.root / "tests/圖片.png"
    steps.project.say("#解鎖測試 tests/圖片.png")
    path.write_bytes(b"\x89PNG\xff\xfe")
    steps.project.end_turn()
    path.write_bytes(b"\x89PNG\x00")
    steps.before(command="python x.py")
    _, context = told(steps, "#解鎖測試 tests/圖片.png")
    assert "不要改、也不要刪" in context


@pytest.mark.parametrize("problem", ["寫不進去", "寫進去的不一樣"])
def test_備份沒成功_不可以開始還原(stopped, monkeypatch, problem):
    real = Path.write_bytes

    def broken(path, content):
        if "backup-" in path.as_posix():
            if problem == "寫不進去":
                raise PermissionError("被占用")
            content = content[:-1]
        return real(path, content)
    monkeypatch.setattr(Path, "write_bytes", broken)
    message, context = told(stopped, "#解鎖測試 tests/test_b.py")
    assert "備份沒有成功" in message
    assert "已解鎖" not in message
    assert "改回原本的內容（在" not in context
    assert stopped.edit("tests/test_b.py")[0] == "擋下"
    monkeypatch.setattr(Path, "write_bytes", real)
    assert "已解鎖" in stopped.project.say("#解鎖測試 tests/test_b.py")          # 之後再打一次就可以


def test_沒有停下來的解鎖_不用備份(steps):
    steps.project.say("#解鎖測試 tests/test_a.py")
    assert not backups(steps)


@pytest.mark.parametrize("kind", ["改了", "新增了", "刪掉"])
def test_還沒還原的壞內容_不可以存成原本的內容(steps, kind):
    name = "tests/web/test_新的.py" if kind == "新增了" else "tests/test_b.py"
    message = spoil(steps, [name], kind)
    record = steps.root / ".claude/test-lock/baseline.json"
    before = json.loads(record.read_text(encoding="utf-8"))
    for _ in range(2):
        steps.project.say(taught(message, name))
        message = steps.project.end_turn()
        assert "還沒還原" in message
        assert json.loads(record.read_text(encoding="utf-8")) == before


def test_不要的修改是刪掉檔案_訊息寫的備份資料夾也要真的存在(steps):
    message = spoil(steps, ["tests/test_b.py"], "刪掉")
    message = steps.project.say(taught(message, "tests/test_b.py"))
    folder, = backups(steps)
    assert folder.relative_to(steps.root).as_posix() in message
