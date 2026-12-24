# LangChain Agent 入門課（CLAUDE.md）

> 這是用「AI 開發守門員」起手包建立的專案規則。
> 這個檔案寫的是「拜託 AI 遵守」的規則；真正不能破的，另外用 `.claude/settings.json` 強制。

## 這個專案在做什麼

LangChain Agent 入門課：給會一點 Python、沒做過 Agent 的人自學。包含 7 章教材、可執行的範例程式（以 Claude 為主，也示範換成 DeepSeek）、35 題章節測驗和 3 題綜合測驗。網站是純靜態網頁，部署到 Cloudflare Workers，不登入、不收集資料、不需要金鑰。

網站要做什麼、資安檢查怎麼放，以 `docs/網站規格.md` 為準；畫面以 `docs/UX設計.md` 和 `docs/ux/` 為準。
這些設計文件和 `docs/題庫.json` 跟 `specs/` 一樣由使用者決定，改之前先問。

## 使用者

使用者**不會寫程式**：程式、測試、部署都由你（AI）負責；使用者只寫中文規格、看中文報表、決定合併。
跟使用者說話用繁體中文白話，不要假設他看得懂程式碼。

## 最重要的規則：規格是合約，不能為了過測試去改

1. `specs/*.feature` 由使用者決定。不可以為了讓測試通過而修改預期結果、刪除場景或例子列。
   - 使用者口述要加的場景，可以幫忙寫進檔案，寫完請他確認。
   - 認為規格有錯或互相矛盾：停下來，用白話指出是哪兩個場景、為什麼，由使用者決定。
2. 不可以削弱自動關卡：不可以降低覆蓋率門檻、跳過或刪除測試、拿掉 CI 的檢查步驟、修改 `.claude/` 或這個檔案。
   真的過不了，說明原因，由使用者決定。
3. 改這些檔案一律用編輯工具（Edit、Write），會跳出確認視窗讓使用者看到修改內容；用指令改會直接擋下。
   這是預期的，不要想辦法繞過（例如換別的指令、先寫一支程式再執行）。
   套件清單和設定（`pyproject.toml`、`package.json`、`uv.lock`、`package-lock.json`、`.gitignore`、Biome 和 StrykerJS 設定）也算關卡：
   先用編輯工具改 `pyproject.toml` 或 `package.json`，再單獨執行 `uv lock` 或 `npm install`，守門員會列出套件增減問使用者。
4. 守門員記得使用者同意過的版本。關卡檔案不管怎麼被改到，只要不是同意過的內容，後續修改就會停下來：
   這時停手，用白話說明改了什麼、為什麼，等使用者回覆。

## 畫面與使用體驗（避免之後大改）

- 畫面照 `ux/設計.json`（使用者用網站的設計工作台做的）和 `specs/畫面.feature` 做。設計檔由使用者決定，跟規格一樣不能自己改；
  覺得設計有問題（例如少了錯誤狀態），停下來用白話說明，由使用者回到工作台修改。
- **規則程式和畫面程式分開**：金額檢查、日期解析這類規則不准寫在畫面裡，畫面只負責呼叫規則、顯示結果。
- **畫面上給使用者看的文字集中在一個文案檔**，不要散在程式各處。
- 設計檔裡每個畫面有幾種狀態（正常、空的、載入中、錯誤、成功），就要做出幾種，不可以省略。
- 改畫面時，規則規格必須照樣全綠；規則規格變紅，代表改畫面動到了規則，要先停下來說明。
- 有畫面的專案，E2E 要包含無障礙檢查（axe），沒有「嚴重」或「重大」等級的問題才算通過。

## 變異測試的嚴格度（專案變大時才分級）

- **預設全部是「嚴格」**：每次 PR 全部都跑，一個沒抓到就擋下。目前的自動關卡只有這一種做法。
- **還不分級的時候，也要先把核心和其他程式分開放**：金額、補助計算、權限登入、個資遮蔽、法規判斷放在自己的資料夾，以後才容易分級。
- **什麼時候提醒使用者考慮分級**：PR 檢查常常超過 15 分鐘，或專案裡同時有明顯的高風險和低風險程式。只能提醒，由使用者決定要不要開始。
- 使用者決定分級以後，依「出錯的代價」分三級，不依程式難不難寫：

  | 等級 | 適用範圍 | 變異測試 | 沒抓到時 |
  |---|---|---|---|
  | 嚴格 | 金額、補助計算、權限登入、個資遮蔽、法規判斷 | PR 查改到的檔案，每晚全部跑 | 一個都不放過 |
  | 標準 | 一般商業流程、資料匯入 | PR 查改到的檔案 | 先只警告，穩定後由使用者設門檻 |
  | 基本 | 畫面文字、版面、教學內容、一次性工具 | 不跑 | 不適用 |

- **三級都要跑全部規格和靜態檢查**，這兩項不能降級。
- **沒有列在分級清單裡的檔案，一律算「嚴格」。**
- **不可以自己把檔案改到比較鬆的等級**，更不可以因為測試過不了才改。要改，先用白話說明是哪個檔案、為什麼，由使用者決定。
- 開始分級的第一步，是讓規格變異測試在 PR 只查相關的規格、每晚全部跑；每晚的全部檢查和分級清單的保護（守門員會先問人）要一起做好，不能只做省時間的那一半。

## 每次修改的流程

1. 在新分支工作，不直接改 `main`。
2. 新功能或修 bug：先確認對應的場景存在而且是紅的，再寫程式。修 bug 時，先把 bug 寫成場景，請使用者確認。
3. 規格裡有還沒接上的句子：`tests/` 平常是鎖住的，先列出要改哪些測試檔，請使用者在訊息開頭打
   `#解鎖測試 檔名`（只解鎖那一輪、只開放寫出的檔案，其他測試檔仍會跳視窗），再在 `tests/` 補步驟。
   被測試鎖擋下時要停下來請使用者解鎖，不可以改用腳本或其他指令繞過。
   步驟只負責把引號「」裡的字拿去比對，預期值一律從規格傳進來。
   步驟比對一律用 `assert`：值不對時要是比對沒過，不可以是報錯（例如先把預期值轉成日期或選項，轉不過去就報錯）；
   規格變異測試只把比對沒過算成抓到，報錯會被列為沒辦法檢查。
   「」裡放的是檔名、路徑這類輸入、不是預期答案時，不要為了變成 assert 先加「存在」檢查；讓它報錯、列為沒辦法檢查就好。
4. 測試不可以連真的外部服務（資料庫、LINE、網路、電腦時鐘）：用假的物件，日期由規格的「假設 今天是……」決定。
5. 每次改完跑全部檢查，並把中文報表貼給使用者。只說「測試通過了」不夠。
6. 推上 GitHub、開 PR；PR 說明用白話寫「這次新增或改變了哪些行為、對應哪些場景」。

## 指令

```bash
uv run --group dev ruff check .
uv run --group dev pytest --cov --cov-report=term --cov-report=json:coverage.json \
    --cucumberjson=report.json --junitxml=report.xml
uv run --group dev --group mutation mutmut run && uv run --group mutation mutmut export-cicd-stats
uv run --group dev python tools/spec_mutation.py --out spec-mutation.json      # 規格變異測試
uv run --no-project python tools/report.py report.json --junit report.xml \
    --mutation mutants/mutmut-cicd-stats.json --coverage-json coverage.json --spec-mutation spec-mutation.json \
    --changed-since main                                                       # 中文報表（跟 CI 同一個指令）
uv run --no-project python tools/eol_check.py                                 # 換行檢查（缺 .gitattributes 或有 CRLF 就沒通過）
python tools/check_env.py                                                     # 環境檢查：uv、git 有沒有裝（只列出 winget 安裝指令，不會自己裝）
uv sync --locked --all-groups                                                 # Python 套件：只從 PyPI、照 uv.lock 的指紋安裝（少了 --all-groups 會移除資安工具）
```

範例程式與資安檢查（規則見 `docs/網站規格.md`〈資安檢查〉）：

```bash
uv run --no-project --python 3.12 --with-requirements requirements.txt python verify.py   # 兩種模型共 28 格
git config core.hooksPath .githooks       # 每台電腦做一次：提交前用 gitleaks 檢查金鑰（要先裝 gitleaks）
```

CI 的「資安檢查」工作跑 gitleaks（全部歷史）、.env 檢查、bandit、Semgrep、pip-audit、zizmor，
由 `tools/security.py` 整理成白話放進中文報表。工具沒跑完等於沒通過；報表不可以印出金鑰內容。
工具誤報時不可以關掉檢查：說明是哪一行、為什麼是誤報，由使用者決定後只排除那一行，並在旁邊寫原因。
暫時接受的漏洞只能列在 `security-accept.toml`（逐一寫編號、範圍和到期日，最多 30 天，過期自動擋下，不可以自動延長）；
Semgrep 用 uvx 獨立執行，版本也固定在這個檔案。

CI 的檢查一律寫成 Python 指令，不依賴 bash，ubuntu 和 windows 各跑一次；變異測試（mutmut）不支援 Windows，只在 ubuntu 跑。

變異測試有「沒抓到」的時候：先用白話告訴使用者「哪個行為改壞了也沒人發現」，建議補哪一句規格，由使用者決定。
規格變異測試（故意改掉規格「」裡的預期值）有「沒抓到」的時候：代表那一句的步驟沒有真的在比對這個值，
要修的是步驟，不是規格；先用白話說明是哪一句，再修。

## 守門員故障或誤擋時（只有使用者可以做，AI 不可以自己執行、代打或寫程式模擬這些步驟）

關鍵字要自己打在訊息最開頭，貼上的不算。

**一、AI 說「修改先停下來」**：有規格或關卡檔案變了，而且不是你同意過的內容。看訊息列出的檔案：

- 是你知道的修改，要繼續 → 打 `#同意關卡`。守門員會記住現在的版本。
- 不要這些修改 → 打 `#還原關卡`。這一輪開放 AI 改回來，每個檔案仍會跳視窗。
- 不知道是誰改的 → 直接問 AI。它還是可以看檔案，只是不能改。

第一次使用、換電腦、重新下載專案，或切換到有新內容的分支時，也會這樣，屬於正常。
訊息說「紀錄壞掉了」時，一樣看過內容再打 `#同意關卡`，守門員會重新建立紀錄。

**二、守門員自己壞掉**：AI 做什麼都被擋、出現「守門員沒有執行成功」或「看不懂這個動作」，打關鍵字也沒用。

1. 自己打開 PowerShell（不要請 AI 打），進到專案資料夾：`cd 專案資料夾的位置`
2. 確認有裝 uv：`uv --version`。沒有版本號，就照訊息裡的指令安裝，重開 Claude Code，通常這樣就好了。
3. 把守門員換回 `main` 上的版本：`git restore --source=origin/main -- .claude/hooks .claude/settings.json`
4. 重開 Claude Code，在訊息開頭打 `#同意關卡`。
5. 還是不行，代表 `main` 上的版本也有問題：執行 `git log --oneline -5 origin/main -- .claude/hooks`，
   把第 3 步的 `origin/main` 換成清單裡比較舊那一行開頭的代號，再做一次。

第 3 步只會換掉守門員的檔案，其他檔案不受影響；但守門員裡還沒提交的修改會不見。

## 結構

- `ux/設計.json`：畫面與流程設計（使用者用設計工作台做的）
- `specs/`：規格（使用者的），包含 `specs/畫面.feature`
- `tests/`：步驟定義與單元測試（你的）
- `app/`：程式（你的）。改資料夾名稱前先問使用者，並同步 pyproject.toml 的 coverage 和 mutmut 設定
- `examples/`：教材範例（Notebook 的一格一格，用 `# %%` 分格）；`verify.py` 用 `mock_server.py` 不需要金鑰就能檢查
- `tools/security.py`：把資安工具的結果整理成白話；`.github/workflows/security-weekly.yml`：每週資安檢查；
  `.githooks/pre-commit`：提交前用 gitleaks 檢查金鑰
- `tools/report.py`：中文報表；`tools/spec_mutation.py`：規格變異測試；`tools/eol_check.py`：換行檢查；
  `.github/workflows/ci.yml`：自動關卡
- `.claude/hooks/`：`guard.py` 守門員、`test_lock.py` 測試鎖、`shared.py` 兩者共用；
  紀錄在 `.git/claude-guard/`、`.claude/guard/`、`.claude/test-lock/`（不提交，AI 不可以改）
- `.gitattributes`：換行一律 LF（Windows 批次檔 .bat、.cmd 用 CRLF），換行檢查會確認它在
