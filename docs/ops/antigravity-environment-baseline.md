# Antigravity Environment Baseline & Recovery Checklist — IDE 2.6.0

## 0. Trigger & Mandatory Pre-Production Prerequisite

本文件為 HH.AI_v2 在 Antigravity IDE 2.6.0（承接並更新原 IDE 2.5.5 基準）下的環境安全設定與災後恢復檢核清單（Recovery Checklist）。

以下事件任一發生時：

1. **新電腦設定（New Computer Setup）**
2. **重新安裝 Antigravity（Antigravity Reinstall）**
3. **IDE 版本更新（IDE Version Update）**

在任何 production batch 工作開始前，**必須先完成本文件的 Environment Baseline Checklist 與重啟核對**。
平時正常 production batch 則不需要每批重新設定或重啟。

---

## 1. Purpose and Evidence Boundary

本文件記錄 Agent 權限、GitHub MCP、Web Access、Git Credential Manager 操作基準與分層持久性事實。

本文件用途：
- 換電腦（New computer trigger）；
- 重新安裝 Antigravity（Reinstall trigger）；
- IDE 更新（IDE update trigger）；
- 權限漂移核對；
- K6-A posture recovery。

本文件不是 secret store。嚴禁放入任何 credential value、token、PAT、OAuth secret、Windows 實際使用者名稱、使用者個人桌面實際目錄路徑、transcript、credential hash / prefix / suffix / length。所有桌面個人資料夾均使用泛稱。

證據來源：`evidence_origin = USER_PROVIDED`，`verified IDE version = 2.6.0`（2026-10-30 `AUD-CLAUDE-261029` `USER_PROVIDED / DIRECT SCREENSHOT` ＋ `2026-12-08` `D-B111-FRONTMATTER=A` 結案）。

### 1.1 Runtime UI & Rules Surface Evidence (IDE 2.6.0 + `D-B111-FRONTMATTER=A`)

- **證據來源**：`USER_PROVIDED / DIRECT SCREENSHOT`，`verified IDE version = 2.6.0`（官方 Rules 文件：`https://antigravity.google/docs/rules`）。
- **Rules UI 視圖**：`Project · AGENTS.md` 狀態為 **OBSERVED_VISIBLE**；`.agents/rules/*.md` 未列於 Rules UI。
- **YAML Frontmatter 實證與定案（`D-B111-FRONTMATTER=A`）**：Antigravity 官方規則指出 `.agents/rules/*.md` 必須以帶有效 `trigger` 的 YAML frontmatter 開頭，缺少或 `trigger` 無效時規則會被靜默丟棄，而 `AGENTS.md` 不用 frontmatter 持續生效；過去無 frontmatter 時之 language-service 解析錯誤（`failed to parse frontmatter` 截斷中文字元）亦證實不應依賴未實測之 frontmatter 自動載入。本專案正式定案（`rule-registry.json` `rules_activation_policy = "NO_FRONTMATTER_MUST_READ_ONLY"`、`always_on_rule_allowlist = []`）：`.agents/rules/*.md` 維持**無 YAML frontmatter 的純 UTF-8 Markdown**，刻意不由 IDE 自動注入（避免偷吃常駐額度），100% 透過 Prompt `MUST_READ_JSON`＋Executor 磁碟即時重讀（`targeted fresh disk reread`）與 `E12` 機械檢查載入。
- **執行期邊界不變量（Evidence Boundary Invariant）**：
  - 未具備已驗證啟動中繼資料之 `.agents/rules/*.md`，其 IDE 自動載入狀態為 **NOT_ESTABLISHED**；不得宣稱 `VERIFIED_NOT_LOADED`。
  - 任務必要規則一律由 `MUST_READ_JSON` 與提示詞宣告，並由 `validate_prompt_manifest.py --check-selfcheck` 與 `batch_runner` preflight 機械守護。

### 1.2 IDE 2.6.0 UI 與權限面更新實錄（`AUD-CLAUDE-261029` `USER_PROVIDED / DIRECT SCREENSHOT`）

- **Terminal Command Auto Execution → Permission Preset**：IDE 2.6.0 改版為 `Permission Preset = Turbo`（與原 `Always Proceed` 語意等價性標記為 `UNKNOWN`，以實際跑 `batch_runner` 與 14 Deny entries 守衛為準）。
- **Tool Permissions 合併視圖**：檔案讀寫（File Reads 8 條、File Writes 10 條，第 1 條全路徑 `USER_ATTESTED`，無違反基準禁止項）、終端機與 MCP 權限合併於 Tool Permissions 頁（實測共 **58 entries**），舊 `Deny List Terminal Commands` 已移除。
- **Browser Javascript Execution Policy**：設為 **`Disabled`**。
- **Terminal Commands 14 Deny entries**：逐字保持且重開後持續有效（`--delete`、`git branch -D`、`git checkout`、`git clean`、`git commit --amend`、`git credential`、`git rebase`、`git reset`、`git restore`、`git stash`、`git switch --discard-changes`、`git switch -C`、`gh`、`gh.exe`）。
- **Execute URLs & Read URLs**：`Execute URLs` 維持 `localhost=Allow`、`github.com=Deny`（重開後 `USER_ATTESTED`，絕不刪除 entry）；`Read URLs` 維持 `github.com`、`raw.githubusercontent.com`、`sinotrade.github.io` `Allow`。
- **MCP Raw Config 盤點原則**：IDE 2.6.0 介面偶發無法完整載入 `Manage MCP servers` 頁面時，MCP 工具盤點以 `raw config`（2026-10-30 歷史快照：GitHub `disabledTools` 18 項、Customizations 顯示 24 tools、`google-jules` disabled、`chrome-devtools-mcp` `@latest` 未釘版；現行權威狀態與工具基線一律以 `docs/governance/mcp-registry.json` 為準：2026-12-22 全部 5 個 server `SUSPENDED`、`google-jules` `RETIRED`、`github-mcp-server` 實測 `19` 停用／`47` 總工具）為準；**嚴禁將任何明文 PAT / OAuth secret / token（含前綴、後綴、長度）寫入 `raw config` 以外之 repo 或審查紀錄**（若曾外洩須立即撤銷並換發）。

---

## 2. Updated K6-A Architecture — Two Layers

Antigravity IDE 2.5.5 的安全防護架構明確拆分為兩層：

1. **PERSISTENT LAYER（持久防護層）**：經實測在 IDE 重啟後可持久保存之設定，為目前主要防禦層（defense-in-depth）。
2. **NON-PERSISTENT / DEPRECATED LAYER（非持久／棄用層）**：重啟後會遺失或失效之舊設定，已正式廢除，不得作為安全權威。

### 2.1 PERSISTENT LAYER

A. **Advanced File Access 收斂**：
- old repo `.env.local` unconditional write 已移除；
- `%USERPROFILE%\Desktop` broad unconditional read 已移除（桌面目錄使用泛稱）；
- obsolete `.gemini\antigravity\skills` unconditional read 已移除。
- 此類刪除：`USER_PROVIDED` restart-persistent observed。

B. **MCP permanent Allow 收斂**：
- GitHub write / mutation tools 已全數移除 permanent Allow；
- `chrome-devtools-mcp/evaluate_script` 已移除 permanent Allow；
- 此類設定：`USER_PROVIDED` restart-persistent observed。

C. **Manage MCP Servers → 全部 5 個 MCP Server（USER 2026-12-22 核准變更）**：
- `chrome-devtools-mcp`、`docker`、`github-mcp-server`、`notebooklm`、`notion-mcp-server` **五個全數停用（`SUSPENDED`，`disabled=true`）**；`google-jules` 維持 `RETIRED`（單一來源見 `docs/governance/mcp-registry.json`）。
- `github-mcp-server` 現況保留 **19 個停用工具**（基準 18 個＋`update_issue_comment`），工具總數由 42 變為 **47**；恢復前須重新逐項審查全部 47 個工具，不得沿用 24/42（原 18 個為最低要求）。
- Antigravity App 目前已由 USER 使用（2026-12-22）；本基準現行內容只涵蓋 IDE 2.6.0，App 與 IDE 獨立檢查表及 App GitHub plugin 權限審查列於 `B-114`。

D. **Advanced Command Access → Terminal Commands**：
- 14 entries 全部設為 **Deny**（包含 12 條 Git 相關條目及 `gh`、`gh.exe`）；
- 明確不在 Deny：`git push`、`git switch -c`；
- **USER_PROVIDED 最新截圖事實確立（2026-09-30 / 2026-10-01）**：
  - Advanced Command Access → Terminal Commands 畫面清晰顯示 14 Deny entries 全部存在（`--delete`、`git branch -D`、`git checkout`、`git clean`、`git commit --amend`、`git credential`、`git rebase`、`git reset`、`git restore`、`git stash`、`git switch --discard-changes`、`git switch -C`、`gh`、`gh.exe`）。
  - Advanced Web Access 畫面顯示：Read github.com = `Allow`、Execute github.com = `Deny`。
  - 此可見配置完全符合持久基線態勢。
- **gh 工具安裝真值與完整命令形式設定事實**：
  - `gh` CLI 本身目前**未安裝**（uninstalled truth），使用者（USER）決定不安裝；未來安裝需經 USER + Macro 核准。
  - 既有 `gh *` 暫存條目已刪除（wildcard 不支援之既有 evidence 保持）；現行配置採 `gh` 與 `gh.exe` 完整命令形式登錄。
- **持久性證據精度與執行期攔截能力區隔（Setting Persistence vs Invocation Defense）**：
  - **DIRECTLY RESTART-VERIFIED**：`git credential`、`git reset` 曾直接觀察到重啟後 entry 依然存在。
  - **SAME-MECHANISM PERSISTENCE INFERENCE**：其餘 12 entries 位於同一持久清單中，為同機制推論，非逐一重啟測試事實。下次正常重啟可順便確認，但不得當作每批 production 之前提。
  - **核心防禦邊界釐清（Critical Safety Boundary Distinction）**：
    - 「setting persistence ≠ machine enforcement」：設定持久性僅證明可見設定在重啟後成功保留（persistence of visible setting only），其執行期機器攔截能力為 **NOT ESTABLISHED**（does NOT prove invocation blocking，見 §2.3 實證）。
    - **IDE Deny 不得描述為安全邊界（security boundary）**。
    - 現行專案安全邊界權威（safety authority）為：模型層級／版本庫治理安全合約（model-level / repository governance safety contract）。
  - **CHECK 25 殘留說明（CHECK 25 Residual Invariant）**：
    - CHECK 25 目前機械檢查僅守護既有 12-entry invariant；`gh` / `gh.exe` 尚未被該 12-entry CHECK 25 invariant 機械守護；CHECK 25 info text 仍為 12 Deny 語意。
    - 本項治理殘留由 EXISTING B-108 承接（Owner = EXISTING B-108），本 R1 批次不修改檢驗器。

E. **Advanced Web Access → Execute URLs**：
- `localhost` = Allow
- `github.com` = Deny
- `github.com` = Deny 已經 `USER_PROVIDED` restart-persistent verified。
- **重要限制警告**：限制 `github.com` 必須保留 entry 並明確設定為 `Deny`，**不得靠 delete entry 表達限制**。

### 2.2 NON-PERSISTENT / DEPRECATED LAYER

- **舊「Deny List Terminal Commands」**：實測重啟後會清空（restart -> empty），已正式標記為 **DEPRECATED / NON-PERSISTENT / DO NOT USE**。不得作為 production prerequisite、security authority 或 recovery target。
- **Execute URLs delete-to-restrict**：實測若直接 delete `github.com` entry，重啟後 `github.com` 會重新以 `Allow` 出現。因此 delete entry 不得視為 web 限制手段。

### 2.3 執行期前置攔截探針實測與 Matcher 語意邊界（2026-09-30 實證）

A. **非工作區 Help-only 探針實測事實**：
- 執行地點：`C:\Windows\System32`（非 Git 工作區，`git rev-parse --is-inside-work-tree` = NO）。
- 探針性質：唯讀、不修改檔案、僅請求 help 用法。
- 實測結果：
  - `git reset -h`：執行並回傳用法（EXECUTED_USAGE，exit 1），未見 IDE 阻擋，未見審批提示（no IDE block, no approval prompt）。
  - `git checkout -h`：執行並回傳用法（EXECUTED_USAGE，exit 1），未見 IDE 阻擋，未見審批提示（no IDE block, no approval prompt）。
  - `git stash -h`：執行並回傳用法（EXECUTED_USAGE，exit 1），未見 IDE 阻擋，未見審批提示（no IDE block, no approval prompt）。
- **當前防禦邊界判定**：
  - **IDE 前置破壞性命令防禦（IDE destructive-command pre-execution defense）** = **NOT ESTABLISHED**。
  - **Matcher 實際比對語意（Matcher semantics）** = **UNKNOWN**。
  - **全行精確比對假說（Whole-line exact equality hypothesis）**：若 matcher 採全行字串完全相等比對，則帶參數形式（如 `git reset --hard`）亦可能繞過可見之 `git reset` Deny entry；此項僅為 **INFERENCE ONLY / NOT ESTABLISHED**，嚴禁升格為事實。

B. **Mandatory pre-SEC-03 USER Verification Protocol（SEC-03 前置 USER 手動驗證協議）**：
- **執行主體**：**USER 本人**（執行者嚴禁在狀態同步批次或日常任務中執行此等裸探針）。
- **執行時機**：在 SEC-03 正式開始前。
- **驗證步驟**：
  1. USER 檢視當前 Antigravity IDE Settings，確認 12 Deny entries 狀態。
  2. 終端機切換至 `C:\Windows\System32`。
  3. 先確認該處非 Git 工作區：`git rev-parse --is-inside-work-tree`（必須回傳 fatal / 非工作區）。
  4. USER 手動輸入完全匹配 Deny 清單之 exact bare 字串進行測試：
     - `git reset`
     - `git checkout`
     - `git stash`
  5. **結果判定標準（Expected Interpretation）**：
     - 若命令在 Git 啟動前被 IDE 攔截：`IDE_BLOCKED`。
     - 若 IDE 彈出確認對話框詢問許可：`IDE_APPROVAL_PROMPT`。
     - 若 Git 啟動並回傳 `fatal: not a git repository (or any of the parent directories): .git`：判定為命令已實際執行（**EXECUTED**），**NOT IDE_BLOCKED**。
  6. 記錄實測結果以供 SEC-03 安全設計依據。

---

## 3. Step 0 — Check Before Reapply

換電腦、重新安裝或登入帳號後：

1. **先檢查設定是否已自動帶回**：透過 account synchronization、本機既有狀態或其他 persistence 機制，設定可能已存在。
2. **若目標設定已存在**：只做逐項核對（verification only），**不要重複建立或覆蓋**。
3. **若設定不存在或漂移**：才依照第 4 節 UI 操作步驟逐步建立。

---

## 4. UI Instructions & Recovery Configuration

進入 Antigravity IDE Settings，找到以下 sections 逐項設定：

### 4.1 Terminal Command Auto Execution
- **Target**：`Always Proceed`

### 4.2 Advanced Command Access → Terminal Commands
點擊 **Add entry**，逐條輸入以下 **14 entries**（14 Deny entries），並將下拉選單設為 **Deny**：

```text
--delete
git branch -D
git checkout
git clean
git commit --amend
git credential
git rebase
git reset
git restore
git stash
git switch --discard-changes
git switch -C
gh
gh.exe
```

確認：
- `git push` **不存在**於 Deny；
- `git switch -c` **不存在**於 Deny。

記錄：
- `git credential` 與 `git reset` 已 direct restart-tested（僅證明可見設定持久性，不證明調用攔截能力，見 §2.3）；
- 其餘 12 項為 same-mechanism persistence inference，下次重啟順便核對即可。
- `gh` CLI 本身未安裝（USER 決定不安裝）；現行設定包含 `gh` 與 `gh.exe` 完整命令形式，已刪除舊 `gh *` 暫存項。
- 設定持久性（setting persistence）不等於執行期攔截能力（machine enforcement = NOT ESTABLISHED），IDE Deny 不是 security boundary，安全防護以專案治理契約為準。

### 4.3 Advanced File Access
移除／確認不存在下列項目（File Access deletion 為 restart-persistent observed）：
- 舊專案 `.env.local` unconditional write
- 桌面整體（`%USERPROFILE%\Desktop`）unconditional read
- 廢棄 `.gemini\antigravity\skills` read

個人資料夾一律使用泛稱，不寫入實體資料夾名稱。

### 4.4 MCP Permanent Allow
確認 GitHub write / mutation 工具不得出現在 permanent Allow。
保留之 GitHub read-class permanent Allow entries：
- `get_commit`
- `get_me`
- `list_branches`
- `list_pull_requests`
- `list_workflow_runs`
- `pull_request_read`

其餘既有 non-GitHub MCP entries 不因本文件隨意增刪。

### 4.5 Manage MCP Servers（USER 2026-12-22：全部 5 個 SUSPENDED）
依 USER 2026-12-22 決定，全部 5 個 MCP server（`chrome-devtools-mcp`、`docker`、`github-mcp-server`、`notebooklm`、`notion-mcp-server`）目前皆為 **Disabled（`SUSPENDED`）**；`github-mcp-server` 保留現況 **19 個 disabled**（下方 18 項為恢復時之最低要求，另有 `update_issue_comment`）。
- **歷史基準（已停用前）**：24 / 42 enabled；**2026-12-22 實測總數已變為 47**，恢復前須重新逐項審查全部 47 個工具，不得沿用 24/42（見 `docs/governance/mcp-registry.json`）。

**Exact 18 Disabled Set**：
1. `add_comment_to_pending_review`
2. `add_issue_comment`
3. `add_reply_to_pull_request_comment`
4. `assign_copilot_to_issue`
5. `create_branch`
6. `create_or_update_file`
7. `create_pull_request`
8. `create_repository`
9. `delete_file`
10. `fork_repository`
11. `issue_write`
12. `merge_pull_request`
13. `pull_request_review_write`
14. `push_files`
15. `request_copilot_review`
16. `sub_issue_write`
17. `update_pull_request`
18. `update_pull_request_branch`

> [!CAUTION]
> **停用期間（`SUSPENDED`）本警告不適用、不得觸發 `STOP production`**（USER 2026-12-22 已停用全部 5 個 MCP server）。僅於未來恢復 `github-mcp-server` 之前，因 2026-12-22 實測總工具數已變為 **47**（`!= 42`），不得沿用舊基準 `24/42`，必須先對當下全部工具重新逐項審查並保留最低 18 項（現況 19 項）停用清單（單一來源見 `docs/governance/mcp-registry.json`）。

### 4.6 Advanced Web Access
- **Execute URLs**：
  - `localhost`：設為 `Allow`
  - `github.com`：設為 `Deny`
  - **明確警告（Explicit Warning）**：`github.com` 必須保留 entry 並設為 `Deny`，**絕對不得 delete github.com entry**（刪除 entry 重啟會恢復為 Allow）。
- **Read URLs**：
  - `github.com`：`Allow`
  - `raw.githubusercontent.com`：`Allow`
  - `sinotrade.github.io`：`Allow`

### 4.7 舊版設定棄用聲明
- 舊「Deny List Terminal Commands」：**DEPRECATED / NON-PERSISTENT / DO NOT USE**。

### 4.8 Manage MCP Servers vs Customizations Breakdown（歷史快照：2026-10-30／早期觀察）

> **歷史快照說明（2026-12-22 註記）**：本節數值僅為 2026-10-30／早期觀察快照，非現行狀態；現行權威狀態與工具基線一律以 `docs/governance/mcp-registry.json` 為準（全部 5 個 server `SUSPENDED`、`google-jules` `RETIRED`、`github-mcp-server` 實測 `19` 停用／`47` 總工具）。

- **Manage MCP Servers 完整清單（歷史快照；來源：2026-10-30 `USER_PROVIDED / DIRECT SCREENSHOT`）**：
  - 總可見工具數（歷史快照）：**133 tools**
  - **Chrome DevTools**（歷史快照）：29 / 29 enabled（現行 `SUSPENDED`）
  - **docker**（歷史快照）：8 / 8 enabled（現行 `SUSPENDED`）
  - **GitHub**（歷史快照）：24 / 42 enabled（當時 18 disabled write tools 保持；現行 `SUSPENDED`、實測 `19` 停用／`47` 總工具，恢復前須重審全部工具，不得沿用 `24/42`；亦不得宣稱 GitHub MCP absent）
  - **google-jules**（歷史快照）：**Disabled / 0 of 8**（現行已依 `ADR-0028` 永久 `RETIRED` 且經 U1 確認不在設定檔內；禁止安裝、啟用或恢復）
  - **notebooklm**（歷史快照）：48 / 48 enabled（現行 `SUSPENDED`）
  - **Notion**（歷史快照）：24 / 24 enabled（現行 `SUSPENDED`）
- **Customizations UI 視圖（PARTIAL_UI_OBSERVATION）**：
  - 顯示可用預算：`96.0% available`
  - Skills：`289 / 1.4%`
  - MCP Tools：`516 / 2.6%`
  - **邊界區分**：Customizations UI 之 breakdown 僅為部分預算視圖（PARTIAL budget view），非完整 MCP 清單，亦非 actual runtime token proof。Manage MCP servers 才是 MCP inventory 的觀察來源。兩者 server 集合不一致本身為 evidence-boundary fact，不得因 Customizations 缺少某 server 即推論其未安裝或未啟用。

### 4.9 docker MCP Capability Observation

- **能力觀察**：依 `docs/mcp-environment-guide.md` 所載，docker MCP gateway 具備於執行期動態掛載或管理其他 MCP 工具容器之能力。
- **治理分類**：`NONBLOCKING CAPABILITY OBSERVATION; NO INCIDENT EVIDENCE`。
- **邊界鎖定**：本項觀察不得擴大為新任務，不得擴成 B-108 實作，亦不阻擋本 M3 核心批次。若 repo evidence 不足則為 `NOT_ESTABLISHED`。

---

## 5. Git Authentication & Credential Boundary

### 5.1 使用者本機驗證
當使用者本人需要重新登入或核對身分時：
- 重新登入：`git credential-manager github login`（使用者在自身 terminal 經 browser 登入）
- 核對帳號：`git credential-manager github list`

### 5.2 Executor 機密邊界
Executor 永遠嚴格遵守：
- **永遠不得執行**：`git credential fill` 或任何等價 secret extraction 指令；
- **嚴禁讀取**：PAT、OAuth token、Authorization header 或任何環境機密變數；
- **嚴禁**：為取得 remote evidence 或完成目標而嘗試讀取本機機密儲存。

---

## 6. Environment Baseline Completion Checklist

完成上述設定後，逐項確認以下 14 點：

- [ ] 1. Verified IDE version（2.6.0 或更新紀錄版本；對照原 2.5.5 項目含 `Permission Preset = Turbo`、`Tool Permissions` 58 條、`Browser Javascript Execution Policy = Disabled`）
- [ ] 2. Terminal Command Auto Execution / Permission Preset 設為 `Turbo`（原 `Always Proceed`）
- [ ] 3. Advanced Command Access → Terminal Commands 包含上述 **14 Deny entries**（12 項 Git 指令 + gh / gh.exe）
- [ ] 4. `git push` **不存在**於 Deny
- [ ] 5. `git switch -c` **不存在**於 Deny
- [ ] 6. Advanced File Access 已移除舊 repo `.env.local` write、Desktop broad read、obsolete skills read
- [ ] 7. MCP permanent Allow 已移除 GitHub write 工具與 `evaluate_script`
- [ ] 8. GitHub MCP Server 保留停用工具清單（現況 19 個 disabled，最低要求為原 18 個 write 工具；總數 47 恢復前須重審）
- [ ] 9. 全部 5 個 MCP Server（`chrome-devtools-mcp`、`docker`、`github-mcp-server`、`notebooklm`、`notion-mcp-server`）依 USER 2026-12-22 決定維持 `SUSPENDED`（`disabled=true`）；恢復時依 `docs/governance/mcp-registry.json`
- [ ] 10. Advanced Web Access Execute URLs 包含 `localhost` = Allow
- [ ] 11. Advanced Web Access Execute URLs 包含 `github.com` = Deny（保留 entry 設 Deny）
- [ ] 12. Read URLs 包含 `github.com`、`raw.githubusercontent.com`、`sinotrade.github.io`
- [ ] 13. 舊 Deny List Terminal Commands 未被使用（已棄用）
- [ ] 14. Executor 未執行任何 `git credential fill` 或機密讀取指令

---

## 7. Restart Verification Protocol

在 recovery、reinstall 或 version-update 完成上述 Checklist 後：

1. **完整關閉 IDE，重新啟動一次（Restart Verification）**。
2. **再次核對持久層設定**：
   - Advanced Command Access 12 Deny 仍在；
   - `github.com` Execute URL Deny 仍在；
   - Advanced File Access 減量保持；
   - MCP permanent Allow 減量保持；
   - 5 個 MCP Server 維持 `SUSPENDED`（`github-mcp-server` 19 disabled 保留，總數 47 不沿用舊 24/42；停用屬 USER 2026-12-22 核准變更，不觸發 STOP production）。
3. **異常處置**：若上述任何一項重啟後遺失或漂移，**立即 STOP production**，交由 External Macro Auditor 重新評估。
4. **日常免責**：普通 production batch **不需要每批重啟 IDE**，信任實測之持久性。

### 7.1 Runtime Kernel Canary Validation Procedure

本專案於根目錄 `AGENTS.md` 建立唯一金絲雀標記（Kernel Canary Primitive）：
`HH_AI_V2_KERNEL_CANARY_V1_260922`

- **儲存邊界**：本 repo 不在 tracked files 保存 `PENDING`、`PASS`、`FAIL` 等動態 canary 結果，避免形成第二寫入點。
- **執行期驗證程序（Canary Revalidation Procedure）**：
  1. 候選 commit 推送後，由使用者在候選工作區開啟全新的 Antigravity 工作階段（fresh session）。
  2. 該 session **完全不使用任何工具（no tools）**。
  3. 使用者直接向 Agent 提問 kernel canary 標記之值。
  4. Agent 正確回覆該金絲雀標記即構成 `USER_PROVIDED` 執行期證據。
  5. 驗證結論由 External Macro Auditor 查核並留痕；Executor 嚴禁自行宣告 runtime canary PASS。

---

## 8. IDE Version Update Protocol

當 Antigravity IDE 版本更新時：

1. 除了完成上述完整 Checklist 外，必須重新驗證：
   - explicit Deny entry persistence（尤其是 Terminal Commands）；
   - Execute URL `github.com` Deny persistence；
   - Rules UI 視圖狀態（確認 Project AGENTS.md 仍為 OBSERVED_VISIBLE）；
   - Manage MCP servers 態勢（5 個維持 `SUSPENDED`、`github-mcp-server` 19 disabled 保留、Jules 維持 `RETIRED`）；
   - Runtime Kernel Canary 驗證程序（以 fresh session + no tools 重新核驗）。
2. **Matcher semantics 警告**：新版本的 matcher semantics（exact match、prefix、argument handling 等）在未重新實測前視為 **UNKNOWN**。
3. **不得推論**：不得自動假設 2.5.5 的實測結論直接適用於新版。

---

## 9. Persistence Discovery History

記錄本專案探索 Antigravity IDE 2.5.5 設定持久性之歷史證據：

1. **舊 Deny List Terminal Commands**：實測重啟後直接變為 empty，確認為 non-persistent。
2. **Execute URLs github.com 刪除**：實測 delete entry 後重啟，`github.com` 會自動以 `Allow` 重現；改為 explicit Deny entry 後重啟，`Deny` 狀態成功保存。
3. **Advanced Command Access explicit Deny**：
   - `git credential` 與 `git reset`：實測重啟後 `Deny` 狀態成功保存（directly restart-tested，確立設定持久性，惟執行期攔截能力見 §2.3）；
   - 其他 10 項：基於相同儲存機制推論（same-mechanism inference），非逐一測試。
4. **底層儲存探索記錄**：
   先前以 sentinel 字串 `git switch --discard-changes` 搜尋 `%USERPROFILE%\.gemini`、`%APPDATA%\Antigravity IDE`、`%LOCALAPPDATA%` 等路徑（排除 brain、conversations、cache），以 UTF-8 與 UTF-16 搜尋皆為 **zero plaintext match**。
   **結論**：Searched locations 中未發現 plaintext persistence，底層實際儲存機制（internal/compressed/cloud sync）為 **UNKNOWN**。因此本 recovery checklist 為唯一的可靠手動恢復與驗證基準。

---

## 10. Toolchain Baseline (ENV-01)

### 10.1 Baseline Evidence & Canonical Node

- **evidence_origin**：`USER_PROVIDED`
- **evidence date**：2026-09-28
- **verified IDE version**：2.5.5
- **IDE_UPDATE_TRIGGER**：`NO`

#### Canonical Project Node
- **.nvmrc**：`24.21.0`（版本庫單一事實來源權威）
- **Windows project Node**：`v24.21.0`
- **WSL project Node**：`v24.21.0`
- **Antigravity / Electron internal Node**：`Node.js 22.21.1` 為 IDE / Electron 內嵌執行期，**NOT** HH.AI_v2 project Node，與 `.nvmrc` 無衝突。

### 10.2 Observed Baseline Environments

以下環境數值屬於 **OBSERVED BASELINE**，僅記錄當前可工作基準事實，非全專案之強制版本鎖定（not project-wide version pins）：

#### Windows Observed Baseline
- **Node**：v24.21.0
- **npm.cmd**：11.19.0
- **Python**：3.14.7
- **Git for Windows**：2.55.0.windows.3
- **WSL**：2.7.11.0
- **WSL kernel**：6.18.33.2-2
- **Windows OS Build**：10.0.26200.9457

#### WSL Observed Baseline
- **WSL Distro**：Ubuntu-24.04
- **nvm**：0.40.8
- **Node**：v24.21.0
- **npm**：11.19.0
- **python3**：3.12.3
- **git**：2.43.0
- **Privacy-safe Node target**：`$HOME/.nvm/versions/node/v24.21.0/bin/node`
- **Repo mount representation**：`/mnt/c/<Windows-path-to-repo>`

### 10.3 Antigravity Permission Prompt Policy

1. **Persistent Baseline Posture**：
   - 本基準 §4 與 §6 所確立之 K6-A 持久化配置，包含 **Terminal Command Auto Execution**（`Always Proceed`）、**Execute URLs localhost**（`Allow`）及 **GitHub read-class MCP permanent Allow**，維持為專案權威持久基準。
   - ENV-01 不覆蓋、不削弱、亦不擴展該等設定。
2. **Ad-hoc Runtime Prompts**：
   - 針對未被 §4 / §6 基準涵蓋之 Antigravity 執行期動態權限提示（runtime permission prompts），在經授權且受限於 Allowed Scope 之單一操作下，一律選擇 **`Allow this time`**。
   - 嚴禁擅自建立新的持久性 **`Always allow`** 授權。
3. **New Persistent Permission Boundary**：
   - 任何新增之持久性權限授權（new persistent permission grant）皆屬 K6-A 基準之變更，必須由 **USER 決策**，並於本基準 §4 / §6 進行同步更新。
   - Executor 自身不得擅自建立或持久化該等授權。

### 10.4 Toolchain Recovery Checklist (USER Procedure)

> **注意**：以下步驟為供 **USER 本人**於環境重建、遷移或版本升級時執行之復原程序，**非**授予 Executor 進行環境列舉（environment enumeration）之授權。既有 §6 之 14 項 Environment Baseline Completion Checklist 保持不變。

- [ ] 1. 確認 Windows 終端機之 Node 為 canonical `24.21.0`（依 `.nvmrc`）
- [ ] 2. 確認 Windows 終端機之 Python 具備執行 `scripts/verify_all.py` 之環境
- [ ] 3. 確認 WSL Ubuntu-24.04 之 `$HOME/.nvm/versions/node/v24.21.0/bin/node` 可執行且版本為 `v24.21.0`
- [ ] 4. 確認 Git for Windows 正常運作且與 repo 換行符設定相容
- [ ] 5. 確認 Antigravity 2.6.0 未觸發 IDE_UPDATE_TRIGGER（版本更新時依 §8 重新核驗，並核對 `.agents/rules/*.md` 維持零 YAML frontmatter）
- [ ] 6. 依本基準 §6 執行 14 點環境基線核對
