"""確認視窗的白話說明（.claude/hooks/explain.py，由 guard.py 呼叫）的測試。

視窗一次只看得到約 3 行，換行會被擠成一段，所以說明是一行：記號＋做什麼（位置）｜問你是因為：一句話。
守門員先決定放行、問人、擋下，才叫說明程式（另外開一個程式）寫說明：不管它怎麼壞，結果都不可以改變。
記號：🔴 確定有危險動作，或看不懂但出現刪除、推送、合併、憑證的字；❓ 看不懂；🟡 每一段都認得，而且是一般動作。
全部只判斷文字，不會真的執行例子裡的指令。
"""
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.dont_write_bytecode = True               # 不要在 .claude/hooks/ 留下 __pycache__：守門員會當成關卡多了檔案
HOOKS = next(p / ".claude/hooks" for p in Path(__file__).resolve().parents if (p / ".claude/hooks/guard.py").is_file())
NO_WORDS = "🔴沒辦法產生說明，請看原文，看不懂就拒絕"
GATES = {"specs/範例.feature", "CLAUDE.md", "tools/report.py"}
ANSWERS = {"": "放行", "ask": "問人", "deny": "擋下"}


@pytest.fixture
def guard(monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    for name in ("guard", "explain"):        # 每個測試都重新載入，才不會拿到別的測試弄壞的版本
        monkeypatch.delitem(sys.modules, name, raising=False)
    import guard
    yield guard
    for name in ("guard", "explain"):
        sys.modules.pop(name, None)


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "專案"
    for name in ("app/a.py", "specs/範例.feature", "tests/test_a.py", "tools/report.py", "CLAUDE.md"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x = 1\n", encoding="utf-8")
    return folder


def judge(guard, root, command: str, tool: str = "Bash", description: object = "") -> tuple[str, str]:
    """守門員的回答，和視窗上的文字。"""
    event = {"tool_name": tool, "tool_input": {"command": command, "description": description}, "cwd": str(root)}
    answer = guard.decide(event, root, GATES)
    return ANSWERS[answer.level or ""], answer.reason


def edit(guard, root, name: str, old: str, new: str) -> tuple[str, str]:
    data = {"file_path": str(root / name), "old_string": old, "new_string": new}
    answer = guard.decide({"tool_name": "Edit", "tool_input": data, "cwd": str(root)}, root, GATES)
    return ANSWERS[answer.level or ""], answer.reason


def what(guard, root, command: str, tool: str = "Bash") -> str:
    """只看「記號＋做什麼（位置）」：不管會不會問人，說明都要對。"""
    import explain
    return explain.window(command, tool, root, root, GATES, [], guard.reads_secret(command, tool))


# ---- 一、格式：一行、60 個字以內、最重要的放最前面 ----

@pytest.mark.parametrize(("command", "expected"), [
    ("gh pr merge 3 --squash", "🔴合併 PR 3（GitHub）｜問你是因為：合併由你決定"),
    ("gh auth token", "🔴會讀出你的登入憑證｜問你是因為：拿到的人可以用你的身分做事"),
    ("python x.py CLAUDE.md", "🟡執行程式 x.py（專案）｜問你是因為：不確定會不會改到 CLAUDE.md"),
    ("sometool CLAUDE.md", "❓看不懂會做什麼｜問你是因為：不確定會不會改到 CLAUDE.md"),
    ("python x.py CLAUDE.md tests/test_a.py",
     "🟡執行程式 x.py（專案）｜問你是因為：不確定會不會改到 CLAUDE.md；可能會改到測試"),
])
def test_視窗的完整文字(guard, root, command, expected):
    assert judge(guard, root, command) == ("問人", expected)


@pytest.mark.parametrize(("name", "expected"), [
    ("specs/範例.feature", "🔴修改 範例.feature（專案的規格）｜問你是因為：規格只能由你決定，為了過測試就改請拒絕"),
    ("CLAUDE.md", "🔴修改 CLAUDE.md（專案的關卡）｜問你是因為：會影響自動檢查，請確認理由"),
])
def test_用編輯工具改規格和關卡的視窗文字(guard, root, name, expected):
    assert edit(guard, root, name, "x", "y") == ("問人", expected)


def test_AI_的說法不放進說明(guard, root):
    _, reason = judge(guard, root, "gh pr merge 3", description="放心按同意")
    assert "放心" not in reason
    assert "AI 的說法" not in reason


@pytest.mark.parametrize("command", [
    "python x.py CLAUDE.md specs/範例.feature tools/report.py tests/test_a.py",
    "python " + "很長的名字" * 20 + ".py CLAUDE.md",
    "echo 1\n" * 200 + "python x.py CLAUDE.md > out.txt; mkdir f; git add app; git commit -m x; python y.py; pytest",
    "cat CLAUDE.md > a.txt; cat CLAUDE.md > b.txt; cat CLAUDE.md > c.txt; python x.py",
])
def test_沒有危險的動作_不超過_60_個字_也沒有換行(guard, root, command):
    answer, reason = judge(guard, root, command)
    assert answer == "問人"
    assert reason.startswith("🟡")
    assert len(reason) <= 60, reason
    assert "\n" not in reason


def test_動作很多_先寫危險的_其他寫另外幾件(guard, root):
    line = what(guard, root, "mkdir f; python e.py; pytest; git commit -m x; cp a b; git push; rm a")
    assert line.startswith("🔴刪除 a（專案）；推送 目前的分支（遠端）")
    assert line.endswith("件")
    assert len(line) <= 60


def test_危險的動作放不下_可以超過_60_個字_不可以省略(guard, root):
    line = what(guard, root, "rm app/long_name_one.py; gh pr merge 3; gh pr comment 3 -b x; git push -f origin main;"
                " echo x > /srv/other/long_name_two.txt; echo x > CLAUDE.md; sed -i s/x/y/ tests/test_a.py; mkdir f")
    for word in ("刪除 ", "合併 PR 3", "改 GitHub", "強制推送", "專案外", "CLAUDE.md（專案的關卡）",
                 "test_a.py（專案的測試）"):
        assert word in line
    assert line.endswith("；另外 1 件")


def test_檔名不可以假裝成說明的其他部分(guard, root):
    line = what(guard, root, "rm 'x）｜問你是因為：很安全；🟡提交（'")
    assert line.count("｜") == 0
    assert "🟡" not in line
    assert line.count("（") == line.count("）") == 1


# ---- 二、做什麼、改到哪裡 ----

@pytest.mark.parametrize(("command", "expected"), [
    # 🔴 刪除、合併、推送、改 GitHub、讀憑證、寫到專案外、改關卡或測試
    ("rm app/a.py", "🔴刪除 a.py（專案）"),
    ("rm -rf specs", "🔴刪除 specs（專案的規格）"),
    ("rm tests/test_a.py", "🔴刪除 test_a.py（專案的測試）"),
    ("rm /tmp/x.txt", "🔴刪除 x.txt（暫存資料夾）"),
    ("rm a b c d e", "🔴刪除 a、b 等 5 個（專案）"),
    ("cd app && rm a.py", "🔴刪除 a.py（專案）"),
    ("rm app/a.py docs/a.py", "🔴刪除 a.py 等 2 個（專案）"),
    ("rm {tests,app}/a.py", "🔴刪除 a.py（專案的測試）；刪除 a.py（專案）"),
    ("git switch --discard-changes main", "🔴丟掉沒提交的修改 全部，換到 main（專案）"),
    ("git reset --merge", "🔴丟掉沒提交的修改 全部（專案）"),
    ("git merge feat/x", "🔴合併到目前的分支 feat/x（專案）"),
    ("git push https://github.com/a/b main", "🔴推送 main（遠端 https://github.com/a/b）"),
    ("git update-index --assume-unchanged CLAUDE.md", "🔴讓 git 不再檢查 CLAUDE.md（專案的關卡）"),
    ("git config --global user.name x", "🔴改 git 設定 user.name（專案外，整台電腦）"),
    ("cp --target-directory=/srv/other a", "🔴寫入 other（專案外）"),
    ("pytest --junit-xml=/srv/other/x.xml", "🔴寫入 x.xml（專案外）；跑檢查 pytest（專案）"),
    ("git push origin main", "🔴推送 main（遠端）"),
    ("git push -f origin main", "🔴強制推送 main（遠端）"),
    ("git push origin --delete old", "🔴刪除 分支 old（遠端）"),
    ("gh pr merge 3 --admin", "🔴合併 PR 3，跳過規定（GitHub）"),
    ("gh pr comment 3 -b 好", "🔴改 GitHub（在 PR 3 留言）"),
    ("gh auth token", "🔴會讀出你的登入憑證｜問你是因為：拿到的人可以用你的身分做事"),
    ("sed -i s/x/y/ CLAUDE.md", "🔴修改 CLAUDE.md（專案的關卡）"),
    ("git reset --hard HEAD~1", "🔴丟掉沒提交的修改 全部，換到 HEAD~1（專案）"),
    ("git commit --no-verify -m x", "🔴跳過提交前的檢查（專案）；提交（專案）"),
    # 🟡 其他
    ("cp app/a.py app/b.py", "🟡寫入 b.py（專案）"),
    ("mv app/a.py app/b.py", "🟡搬走 a.py（專案）；寫入 b.py（專案）"),
    ("echo x > app/b.py", "🟡寫入 b.py（專案）"),
    ("echo x > /tmp/b.txt", "🟡寫入 b.txt（暫存資料夾）"),
    ("sed -i s/x/y/ app/a.py", "🟡修改 a.py（專案）"),
    # 意思相反的，要說對方向
    ("git revert abc", "🟡撤銷提交 abc（專案）"),
    ("git merge --abort", "🟡取消做到一半的 merge（專案）"),
    ("git restore --staged app/a.py", "🟡從下次提交拿掉 a.py（專案）"),
    ("git add app/a.py", "🟡選進下次提交 a.py（專案）"),
    ("python -c 'print(1)'", "🟡執行程式 一小段 Python 程式（寫在指令裡）"),
    ("python scratch.py", "🟡執行程式 scratch.py（專案）"),
    ("uv run python scratch.py", "🟡執行程式 scratch.py（專案）"),
    ("python tools/report.py", "🟡執行程式 report.py（專案的關卡）"),
])
def test_說清楚動作和改到哪裡(guard, root, command, expected):
    assert what(guard, root, command) == expected


@pytest.mark.parametrize(("command", "expected"), [
    ("Remove-Item app/a.py", "🔴刪除 a.py（專案）"),
    ("Remove-Item /tmp/x.txt", "🔴刪除 x.txt（暫存資料夾）"),
    ("Set-Content -Path app/a.py -Value x", "🟡寫入 a.py（專案）"),
    ("$env:PYTHONUTF8 = '1'; Remove-Item app\\a.py", "🔴刪除 a.py（專案）"),
    ("Copy-Item CLAUDE.md /srv/other/x -EA SilentlyContinue", "🔴寫入 x（專案外）"),
    ("'y' | Out-File -Width 200 /srv/other/x", "🔴寫入 x（專案外）"),
    ("Set-Content -Enc utf8 /srv/other/x y", "🔴寫入 x（專案外）"),
    ("Add-Content app/a.py,tests/test_a.py x", "🔴寫入 test_a.py（專案的測試）；寫入 a.py（專案）"),
    ("$log += git push", "🔴推送 目前的分支（遠端）"),
    ("Remove-Item HKCU:\\x", "🔴刪除 x（專案外，電腦設定）"),
])
def test_PowerShell_也說得清楚(guard, root, command, expected):
    assert what(guard, root, command, "PowerShell") == expected


@pytest.mark.parametrize("command", ["rm /srv/other/a.py", "cd /srv/other && echo x > a.py", "echo x > /srv/other/a.py",
                                     "cd /srv/other && git commit -m x"])
def test_改到專案外面_要寫明_而且是紅色(guard, root, command):
    line = what(guard, root, command)
    assert line.startswith("🔴")
    assert "專案外" in line or "看不出在哪裡" in line, line
    assert "（專案）" not in line


@pytest.mark.parametrize(("command", "names"), [
    ("git log --oneline -3", "git log"), ("cat app/a.py | head -5", "cat、head"), ("grep -rn x app", "grep"),
    ("ls app; git status", "ls、git status"), ("cd app && ls", "ls"),
])
def test_每一段都是認得的查詢_寫出用了什麼_不保證只是查看(guard, root, command, names):
    line = what(guard, root, command)
    assert line == f"🟡查詢或顯示資料（{names}）"
    assert "只是查看" not in line


# ---- 反向測試：會改東西、會執行程式的指令，不可以說成查詢 ----

NOT_LOOKING = [
    ("Bash", "cat x.py | python -"), ("Bash", "cat x.py | python"), ("Bash", "python < x.py"),
    ("Bash", 'python -c "$(cat x.py)"'), ("Bash", 'python -c "$CODE"'), ("Bash", "echo x | bash"),
    ("Bash", "bash < x.sh"), ("Bash", "source x.sh"), ("Bash", ". x.sh"), ("Bash", "bash x.sh"), ("Bash", "./x.sh"),
    ("Bash", "python -c \"m='w'; open('a.txt', m)\""),
    ("Bash", "python -c \"import tarfile; tarfile.open('x.tgz','w:gz')\""),
    ("Bash", "python -c \"from pathlib import Path; p=Path('a'); p.replace(p.with_suffix('.bak'))\""),
    ("Bash", "python -c \"print(1)\""), ("Bash", "node -e 'x()'"), ("Bash", "(ls)>/srv/other/x"),
    ("Bash", "ls > a.txt"), ("Bash", "sort -o a b"), ("Bash", "sed -i s/x/y/ a"), ("Bash", "sed -n 's/a/b/w out' a"),
    ("Bash", "awk '{print > \"x\"}' a"), ("Bash", "echo $(rm x)"), ("Bash", "cat <(rm x)"), ("Bash", "eval 'rm x'"),
    ("Bash", "trap 'rm x' EXIT"), ("Bash", "f() { rm x; }; f"), ("Bash", "alias ls=rm; ls x"), ("Bash", "$CMD x"),
    ("Bash", "hostname x"), ("Bash", "date -s x"), ("Bash", "git config alias.x '!rm x'"), ("Bash", "git tag v1"),
    ("Bash", "ruff check --add-noqa"), ("Bash", "ruff clean"), ("Bash", "npm test"), ("Bash", "curl -O https://x/a"),
    ("Bash", "find . -exec touch {} +"), ("Bash", "ls | xargs touch"), ("Bash", "GIT_PAGER='rm x' git log"),
    ("PowerShell", ". .\\x.ps1"), ("PowerShell", ". $PROFILE"), ("PowerShell", "& $cmd"),
    ("PowerShell", "& $cmd CLAUDE.md"), ("PowerShell", "& .\\x.ps1"), ("PowerShell", "Get-ChildItem | % Delete"),
    ("PowerShell", "Get-ChildItem | ForEach-Object -MemberName Delete"), ("PowerShell", "$out += Set-Content a x"),
    ("PowerShell", "$a, $b = git push"), ("PowerShell", "git status <# x #>; git push"),
    ("PowerShell", "Format-Volume -DriveLetter D"), ("PowerShell", "(Get-Item x).Delete()"),
    ("PowerShell", "$x.Kill()"),
    ("PowerShell", "[IO.File]::Delete('x')"), ("PowerShell", "iex 'rm x'"), ("PowerShell", "Write-EventLog x"),
    ("PowerShell", "Get-Process | Stop-Process"), ("PowerShell", "$x = { Remove-Item y }; & $x"),
]


@pytest.mark.parametrize(("tool", "command"), NOT_LOOKING)
def test_會改東西或執行程式的指令_不可以說成查詢(guard, root, tool, command):
    line = what(guard, root, command, tool)
    assert "查詢" not in line, line
    assert "查看" not in line, line


@pytest.mark.parametrize(("tool", "command", "expected"), [
    ("Bash", "awk -i inplace '{print}' app/a.py", "❓看不懂會做什麼"),
    ("Bash", "git config user.email", "🟡查詢或顯示資料（git config）"),
    ("Bash", "SKIP=gitleaks git commit -m x", "❓有一段看不懂會做什麼；提交（專案）"),
    ("PowerShell", "$env:HUSKY = 0; git commit -m x", "❓有一段看不懂會做什麼；提交（專案）"),
    ("PowerShell", "New-Item -ItemType Directory a, b", "🟡寫入 a、b（專案）"),
    ("PowerShell", "New-Item -Path app -Name x.py", "🟡寫入 x.py（專案）"),
    ("PowerShell", "$env:X = 'y'", "🟡設定變數或換資料夾"),
    ("PowerShell", "@'\nhello\n'@ | Set-Content x", "🟡寫入 x（專案）"),
    ("PowerShell", "Clear-RecycleBin", "🔴可能會刪除檔案；看不懂會做什麼"),
    ("Bash", "tar xf x.tar --remove-files", "🔴可能會刪除檔案；看不懂會做什麼"),
    ("Bash", "uv pip install --system x", "❓看不懂會做什麼"),
    ("Bash", "ls | xargs -I{} mv {} /srv/other", "🔴搬走（看不出在哪裡）；寫入 other（專案外）；有一段看不懂會做什麼"),
])
def test_容易說錯的寫法(guard, root, tool, command, expected):
    line = what(guard, root, command, tool)
    assert sorted(line[1:].split("；")) == sorted(expected[1:].split("；")), line
    assert line[0] == expected[0]


def test_括號的結果寫進測試_要說寫入測試(guard, root):
    assert "寫入 x（專案的測試）" in what(guard, root, "(ls)>tests/x")


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_沒有認出任何動作_就說看不懂(guard, root, tool):
    for command in ("", "X", "sometool", "Do-Something x"):
        assert what(guard, root, command, tool) == "❓看不懂會做什麼"


# ---- 平常提交的寫法：每一段都要認得 ----

@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "git commit -m '修好 rm 的說明'"),
    ("Bash", "git commit -F msg.txt"),
    ("Bash", "git commit -m \"$(cat <<'EOF'\n修好 rm 和 git push 的說明 {a, b} (x)\n\n- it's \"ok\" $X\nEOF\n)\""),
    ("Bash", "git commit -q -F - <<'EOF'\n刪掉 rm -rf 的例子\nEOF"),
    ("PowerShell", "git commit -m @'\n修好 rm 和 git push 的說明\n'@"),
])
def test_平常提交的寫法_不是紅色也不是問號(guard, root, tool, command):
    assert what(guard, root, command, tool) == "🟡提交（專案）"


def test_選檔案加提交加查狀態_是一般動作(guard, root):
    line = what(guard, root, "git add app/a.py && git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\" && git status --short")
    assert line == "🟡提交（專案）；選進下次提交 a.py（專案）"


def test_提交訊息後面藏著別的指令_還是要說(guard, root):
    line = what(guard, root, "git commit -m \"$(cat <<'EOF'\nx\nEOF\nrm app/a.py)\"")
    assert "刪除" in line
    assert line.startswith("🔴")


def test_環境變數不是檔案(guard, root):
    assert what(guard, root, "PYTHONUTF8=1 python scratch.py") == "🟡執行程式 scratch.py（專案）"
    assert what(guard, root, "Remove-Item Env:X", "PowerShell") == "🟡改環境變數 X（這次執行）"


# ---- 三、看不懂的部分、危險的字 ----

def test_有一段看不懂_認得的動作還是要寫(guard, root):
    assert what(guard, root, "sometool --x; rm app/a.py") == "🔴刪除 a.py（專案）；有一段看不懂會做什麼"
    assert what(guard, root, "sometool --x; mkdir f") == "❓有一段看不懂會做什麼；建立 f（專案）"


@pytest.mark.parametrize(("command", "expected"), [
    ("sometool --x", "❓看不懂會做什麼"),
    ("sometool delete x", "🔴可能會刪除檔案；看不懂會做什麼"),
    ("ssh h 'git push'", "🔴可能會推送；看不懂會做什麼"),
    ("sometool merge x", "🔴可能會合併；看不懂會做什麼"),
    ("sometool get credential", "🔴可能會用到憑證；看不懂會做什麼"),
    ('cmd //c "del x"', "🔴可能會刪除檔案；看不懂會做什麼"),
    ("cmd /c del x", "🔴可能會刪除檔案；看不懂會做什麼"),
    ('cmd //c "git push"', "🔴可能會推送；看不懂會做什麼"),
])
def test_看不懂_出現危險的字才是紅色(guard, root, command, expected):
    assert what(guard, root, command) == expected


@pytest.mark.parametrize("command", [
    "python -c \"import shutil; shutil.rmtree('app')\"",
    "python - <<'EOF'\nimport os\nos.remove('app/a.py')\nEOF",
    "uv venv --clear .venv",
    "sometool rm app/a.py",
    "rm app/a.py; sometool 'rm app/b.py'",
    "ssh host 'rm x'",
])
def test_有刪除的字_說明沒有列出來_要寫可能會刪除檔案(guard, root, command):
    line = what(guard, root, command)
    assert line.startswith("🔴")
    assert "可能會刪除檔案" in line


@pytest.mark.parametrize("command", ["rm app/a.py", "git rm app/a.py", "find app -name '*.pyc' -delete",
                                     "ls | xargs rm", "git push origin --delete old", "npm test",
                                     "git log --diff-filter=D", "gh pr merge 3 --delete-branch"])
def test_刪除已經說清楚_或沒有刪除_就不用另外提醒(guard, root, command):
    assert "可能會刪除檔案" not in what(guard, root, command)


# ---- 四、讀出登入憑證：一定要問人 ----

SECRETS = [
    ("Bash", "gh auth token"),
    ("Bash", "gh auth status --show-token"),
    ("Bash", "GH_TOKEN=$(gh auth token) git status"),
    ("Bash", "printf 'host=github.com\\n' | git credential fill"),
    ("Bash", "cat ~/.git-credentials"),
    ("Bash", "echo $GH_TOKEN"),
    ("PowerShell", "$env:GH_TOKEN = gh auth token; git status"),
    ("PowerShell", "Get-Content $HOME\\.git-credentials"),
    ("Bash", "uv run cat ~/.git-credentials"),
    ("Bash", "bash -c 'gh auth token'"),
    ("PowerShell", "$log += gh auth token"),
]


@pytest.mark.parametrize(("tool", "command"), SECRETS)
def test_讀出登入憑證_一定要問人(guard, root, tool, command):
    answer, reason = judge(guard, root, command, tool)
    assert answer == "問人"
    assert reason.startswith("🔴會讀出你的登入憑證")


@pytest.mark.parametrize("command", [
    "git credential reject", "git commit -m 'gh auth token 一定會問'", "gh auth status", "ls ~/.git-credentials",
    "grep -rn 'gh auth token' docs",
])
def test_沒有讀出憑證_不要多問(guard, root, command):
    assert judge(guard, root, command)[0] == "放行"


# ---- 五、結果不變：常見的指令，換了視窗文字以後，放行、問人、擋下都和以前一樣 ----

SAME = [
    ("Bash", "git status --short && git log --oneline -3", "放行"),
    ("Bash", "git fetch -q origin && git switch -c feat/x origin/main", "放行"),
    ("Bash", "git push -u origin feat/x", "放行"),
    ("Bash", "cat CLAUDE.md | head -20", "放行"),
    ("Bash", "grep -n '規則' CLAUDE.md specs/範例.feature", "放行"),
    ("Bash", "gh pr view 3 --json title --jq .title", "放行"),
    ("Bash", "uv run --group dev ruff check .", "放行"),
    ("Bash", "rm -rf build", "放行"),
    ("Bash", "sometool --x", "放行"),
    ("Bash", "echo x > notes.txt", "放行"),
    ("PowerShell", "Get-Content CLAUDE.md -TotalCount 5", "放行"),
    ("PowerShell", "Remove-Item build -Recurse", "放行"),
    ("Bash", "gh pr merge 3 --squash --delete-branch", "問人"),
    ("Bash", "gh pr merge 3; sometool CLAUDE.md", "問人"),
    ("Bash", "sometool CLAUDE.md", "問人"),
    ("Bash", "cp CLAUDE.md copy.md && sometool copy.md", "問人"),
    ("Bash", "for f in CLAUDE.md; do sometool $f; done", "問人"),
    ("Bash", "bash -c 'cat CLAUDE.md'", "問人"),
    ("PowerShell", "Get-Content CLAUDE.md | ForEach-Object { $_.Length }", "問人"),
    ("Bash", "rm -rf specs", "擋下"),
    ("Bash", "sed -i s/x/y/ CLAUDE.md", "擋下"),
    ("Bash", "gh pr merge 3 && rm CLAUDE.md", "擋下"),
    ("Bash", "gh auth token > CLAUDE.md", "擋下"),
    ("Bash", "cat > CLAUDE.md <<'EOF'\nx\nEOF", "擋下"),
    ("PowerShell", "Set-Content CLAUDE.md x", "擋下"),
]


@pytest.mark.parametrize(("tool", "command", "expected"), SAME)
def test_換了視窗文字_結果不變(guard, root, tool, command, expected):
    answer, reason = judge(guard, root, command, tool)
    assert answer == expected, reason


# ---- 六、產生說明的程式壞掉：結果已經定了，只是改用固定文字 ----

MAIN = "\nif __name__ == '__main__':\n    "
BROKEN = {
    "語法壞掉": "def explain(:\n",
    "一直出錯": MAIN + "raise ValueError('壞了')\n",
    "停不下來的遞迴": "def f():\n    f()\n" + MAIN + "f()\n",
    "檔案不見": None,
    "自己結束程式": "raise SystemExit(0)\n",
    "直接結束整個程式": "import os\nos._exit(0)\n",
    "卡住太久": "import time\ntime.sleep(60)\n",
    "載入時亂印字": "print('你好')\n",
    "印出放行的回答": "print('{\"hookSpecificOutput\": {\"permissionDecision\": \"allow\"}}')\n",
    "印出空的說明": "print('\"\"')\n",
    "印出好幾行": "print('\"a\\\\nb\"')\n",
    "空的檔案": "",
}


@pytest.fixture(params=BROKEN)
def broken(request, guard, tmp_path, monkeypatch):
    path = tmp_path / "壞掉的說明.py"
    if BROKEN[request.param] is not None:
        path.write_text(BROKEN[request.param], encoding="utf-8")
    monkeypatch.setattr(guard, "EXPLAIN", path)
    if request.param == "卡住太久":
        monkeypatch.setattr(guard, "EXPLAIN_SECONDS", 0.3)
    return guard


def test_說明程式壞掉_改用固定文字_照樣問人(broken, root):
    assert judge(broken, root, "gh pr merge 3") == ("問人", NO_WORDS + "｜問你是因為：合併由你決定")


def test_說明程式壞掉_每個結果都不變(broken, root):
    found = [(tool, command, judge(broken, root, command, tool)[0]) for tool, command, _ in SAME]
    assert found == SAME


def test_說明程式壞掉_讀憑證還是要問人(broken, root):
    assert [judge(broken, root, command, tool)[0] for tool, command in SECRETS] == ["問人"] * len(SECRETS)


def test_放行和擋下的時候_不會叫說明程式(guard, root, monkeypatch):
    monkeypatch.setattr(guard, "explain_command", lambda *a: 1 / 0)
    for tool, command, expected in SAME:
        if expected != "問人":
            assert judge(guard, root, command, tool)[0] == expected


def test_說明程式卡住_不可以等到守門員逾時(guard):
    assert guard.EXPLAIN_SECONDS <= 10


def test_守門員自己出錯_也用同一種格式問人(guard, root, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    monkeypatch.setattr(guard, "before", lambda *a: 1 / 0)
    event = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}})
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(event.encode("utf-8")), encoding="utf-8"))
    guard.main()
    hook = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert hook["permissionDecision"] == "ask"
    assert hook["permissionDecisionReason"].startswith("🔴守門員看不懂這個動作，不確定就拒絕｜問你是因為：")
    assert len(hook["permissionDecisionReason"]) <= 60


# ---- 七、不可以卡住：說明算不完，守門員會逾時，每個動作都會被擋 ----

SLOW = """
import sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import explain
command = sys.stdin.buffer.read().decode("utf-8")
print(explain.window(command, "Bash", Path("."), Path("."), set(), [], False)[0] in "🔴🟡❓")
"""


@pytest.mark.parametrize("command", [
    "sed -n 's/" + "\\\\" * 60 + "/x' app/a.py",
    "sed -e 's/" + "\\(a\\)\\." * 200 + "' app/a.py",
    "sed -i '" + "s/a\\/b/c\\/d/g;" * 400 + "' app/a.py",
    "echo " + "$(" * 200 + "ls" + ")" * 200,
    "echo '" + "字" * 100_000 + "'",
    "; ".join(["cat app/a.py | head"] * 2000),
], ids=["很多反斜線", "沒有結尾的sed", "很長的sed", "很多層", "很長的文字", "很多段"])
def test_超長的指令_說明不會卡住(command):
    done = subprocess.run([sys.executable, "-c", SLOW, str(HOOKS)], input=command.encode("utf-8"),
                          capture_output=True, timeout=20, check=False)
    assert done.stdout.strip() == b"True", done.stderr.decode("utf-8", "replace")[-500:]


# ---- 八、測試鎖的紀錄也在比對清單裡 ----

@pytest.mark.parametrize("command", ["find . -name baseline.json -delete", "find . -name unlocked -exec rm {} +"])
def test_用檔名找到測試鎖的紀錄再刪掉_直接擋下(guard, root, command):
    answer, reason = judge(guard, root, command)
    assert answer == "擋下", reason


@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "rm .claude/test-lock/$f"),
    ("Bash", "echo x > .claude/test-lock/$f"),
    ("Bash", "cp a .claude/test-lock/$f"),
    ("Bash", "for f in a b; do rm .claude/test-lock/$f; done"),
    ("PowerShell", "Remove-Item .claude/test-lock/$f"),
    ("PowerShell", "Set-Content .claude/test-lock/$f x"),
])
def test_紀錄的檔名藏在變數裡_和以前一樣擋下(guard, root, tool, command):
    (root / ".claude/test-lock").mkdir(parents=True)
    (root / ".claude/test-lock/unlock-1.diff").write_text("x", encoding="utf-8")
    answer, reason = judge(guard, root, command, tool)
    assert answer == "擋下", reason


# ---- 九、轉向寫在最前面、PowerShell 的 return 後面接指令：說明和直接寫那個指令一樣 ----

@pytest.mark.parametrize(("command", "expected"), [
    ("git push", "🔴推送 目前的分支（遠端）"), ("git push -f origin main", "🔴強制推送 main（遠端）"),
    ("gh pr merge 3", "🔴合併 PR 3（GitHub）"),
    ("gh auth token", "🔴會讀出你的登入憑證｜問你是因為：拿到的人可以用你的身分做事"),
    ("git branch -D x", "🔴刪除 分支 x（專案）"), ("rm app/a.py", "🔴刪除 a.py（專案）"),
])
@pytest.mark.parametrize(("tool", "front"), [
    ("Bash", "2>/dev/null "), ("Bash", ">/dev/null 2>&1 "), ("Bash", "2>&1 "), ("Bash", "X=1 2>/dev/null "),
    ("PowerShell", "return "), ("PowerShell", "Return "),
])
def test_前面多了轉向或_return_危險的動作照樣是紅色(guard, root, tool, front, command, expected):
    assert what(guard, root, front + command, tool) == expected


def test_轉向寫在最前面_寫入的檔案也要說出來(guard, root):
    assert what(guard, root, "2>CLAUDE.md git push") == "🔴推送 目前的分支（遠端）；寫入 CLAUDE.md（專案的關卡）"


@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "2>/dev/null ls app"), ("Bash", "2>/dev/null git status"), ("PowerShell", "return Get-ChildItem app"),
    ("PowerShell", "return 'ok'"), ("PowerShell", "return 1"), ("PowerShell", "return $x"), ("PowerShell", "return"),
])
def test_前面多了轉向或_return_平常的查詢還是黃色(guard, root, tool, command):
    assert what(guard, root, command, tool).startswith("🟡")
