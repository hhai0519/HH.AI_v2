# MCP 環境設定與重建指南

> **CURRENT STATUS／2026-11-03（B-127 J1）**：下列 2026-08-29 Jules 安裝、金鑰與六個 MCP server 的資訊屬歷史快照，**不得據此重裝、啟用或調用 `google-jules`**；Jules 已依 USER 2026-11-01 決定退役，見 [ADR-0028](adr/0028-jules-retirement.md)。Jules 相關的 2026 年舊環境說明僅供查證，不代表目前仍有任何金鑰、CLI、MCP 或 GitHub App 授權。2026-12-22 現況：`SEC-04` 已結案（`CHECK 27` 掃描命中 `0`、例外 `0`），5 個 MCP server 全部 `SUSPENDED`、`google-jules` 已永久 `RETIRED`（見 [ADR-0028](adr/0028-jules-retirement.md)），現行權威狀態與恢復前置條件一律以 [`docs/governance/mcp-registry.json`](governance/mcp-registry.json) 為準。

> 建立日期：2026-08-26
> 用途：記錄 Antigravity IDE 的 MCP 設定結構，供環境重建時還原。若需開發新 MCP 伺服器或排錯，請參閱 [`skills/execution/mcp-engineer`](../skills/execution/mcp-engineer/SKILL.md) 技能。
> 背景：2026-07-26 曾發生系統崩潰需重建 OS 使用者帳號，當時 MCP 設定
> 完全不在版控中，無從還原。本文件即為補上這個缺口。

## 設定檔位置

`C:\Users\<USER>\.gemini\config\mcp_config.json`

**注意：此檔案位於 IDE 的個人設定目錄，不在專案資料夾內，因此不受 git
版控保護。環境重建時不會自動還原，必須依本指南手動重建。**

## 架構：兩層 MCP

系統的 MCP 分為兩層，目前共 5 個 server（不含已依 `ADR-0028` 退役且經 U1 確認不在設定檔內之 `google-jules`），只看設定檔會遺漏 Gateway 動態層：

1. **直接設定層**（寫在 `mcp_config.json` 的 4 個）：
   chrome-devtools-mcp、github-mcp-server、notion-mcp-server、notebooklm
2. **Gateway 動態層**（透過 `docker mcp gateway run` 管理）：
   Docker 官方的 MCP Gateway，提供 mcp-add / mcp-find / mcp-exec /
   mcp-config-set 等 8 個管理工具，可在執行期動態載入其他 MCP server。
   透過它載入的 server 不會出現在 `mcp_config.json` 中。

## MCP Server 狀態與重建方式（單一權威總表）

所有 MCP server（含 `direct` 與 `docker-gateway` 動態層）之現行狀態、啟動方式、固定版本、憑證綁定、工具限制、恢復前置條件與唯讀健康檢查，**一律以 [`docs/governance/mcp-registry.json`](governance/mcp-registry.json) 為唯一權威來源**；本指南不再維護第二份狀態表。

- **目前狀態（USER 2026-12-22 決定）**：`chrome-devtools-mcp`、`docker`、`github-mcp-server`、`notebooklm`、`notion-mcp-server` **五個全部停用（`SUSPENDED`）**；`google-jules` 已永久退役（`RETIRED`，見 [ADR-0028](adr/0028-jules-retirement.md)）。
- **恢復與新增規則**：任何停用項目恢復或新增 server（含 Docker Gateway 動態加入者），均須先登記於 `docs/governance/mcp-registry.json` 並經審查，再依總表 `recovery_common_steps` 7 步於獨立 detached `POST-MAIN VERIFIED` 執行副本辦理（嚴禁指向 Executor 工作區 W2）。

> **歷史備註**：`notebooklm` 曾於 2026-08-29 升級至 v0.10.0（48 個工具／14 個功能群組）；`google-jules` 歷史 8 組工具已隨 `ADR-0028` 退役，不得據此重裝或啟用。

## 金鑰存放方式（`SEC-04` 起）

受管 MCP 憑證依 [ADR-0027](adr/0027-managed-secret-inventory-and-storage-policy.md) 與 [`docs/ops/mcp-launcher.md`](ops/mcp-launcher.md) 管理，**嚴禁於 `mcp_config.json` 或 repo 設定檔存放明文金鑰**：

- **Notion（`notion-mcp-server`，目前 `SUSPENDED`）**：恢復時以 `setup-mcp.ps1` 存入 Windows Credential Manager（`HH.AI_v2/mcp-launcher/v1/notion/api-token`），啟動時由 `mcp-launcher` 僅對該子程序短暫注入 `NOTION_TOKEN`（不組裝 `OPENAPI_MCP_HEADERS`）。
- **GitHub（`github-mcp-server`，目前 `SUSPENDED`）**：依 USER 2026-12-22 決定不安裝 `gh` CLI（`ADR-0027` 2026-12-22 補充）；日後恢復前須完成 `TD-215`，改以限定本 repo 之唯讀 fine-grained PAT 存入 Windows Credential Manager。
- **Jules（`google-jules`，`RETIRED`）**：已依 `ADR-0028` 永久退役，`mcp-launcher` fail-closed 拒絕。
- **`notebooklm`（目前 `SUSPENDED`）**：由原工具管理（`~/.notebooklm-mcp-cli/`）；`NLM_USER_AGENT` 非機密。
- **舊電腦未完成殘留（owner：`B-114`）**：三個舊持久環境變數已於 2026-12-22 清除為 `ABSENT`；惟舊 `mcp_config.json` 仍殘留 `github-mcp-server` 之 classic 權杖欄位（原權杖已過期並刪除，推論失效但未實測）、Notion 尚未按 Refresh、且本次未建立備份檔，均列於 `B-114` 換機／汰除舊機前處理。

歷史背景：2026-08-29 實測與 ADR-0016／ADR-0019 原敘事保全於各 ADR 原文，現行契約以本節與 `docs/governance/mcp-registry.json` 為準。

## 已知風險與待改善項目

### 1. 歷史雙處存放與命名差異（已由 `SEC-04` 政策取代）

2026-08-26 曾觀察到 GitHub 與 Notion 憑證名稱分散於不同位置（歷史風險紀錄）。

**現行處置（`SEC-04`）**：受管 MCP 憑證統一收斂至 Windows Credential Manager 並僅於啟動時由 `mcp-launcher` 短暫注入子程序（見 [ADR-0027](adr/0027-managed-secret-inventory-and-storage-policy.md) 與 `docs/governance/mcp-registry.json`），不再採用舊有檔案作單一來源。舊電腦 `mcp_config.json` 殘留之 classic 權杖欄位與 Notion Refresh 由 `B-114` 處理；其餘舊專案殘留檔案清理歸 `SEC-05`。

### 2. notebooklm 的絕對路徑含 Python 版本號（中風險）

目前設定為：
`C:\Users\<USER>\AppData\Local\Python\pythoncore-3.14-64\Scripts\notebooklm-mcp.exe`

**風險**：Python 升級到 3.15 後此路徑失效；換電腦或換使用者名稱亦然。

**2026-08-29 已評估，決定維持絕對路徑。**

兩個替代方案都經實測否決：

- **加入 PATH**：該 `Scripts` 目錄含 26 個執行檔，其中 `pytest.exe`、
  `py.test.exe`、`uv.exe`、`uvx.exe`、`mcp.exe`、`fastmcp.exe`、`keyring.exe`
  等都是通用開發工具。把它推進 PATH 等於讓某個 Python 3.14 環境搶佔全域
  指令名稱，失效方式會從「找不到指令」變成「跑到錯的指令」，比原本的風險更糟。
- **`python -m` 呼叫**：實測 `python -m notebooklm_tools` 回報
  `'notebooklm_tools' is a package and cannot be directly executed`，
  該套件沒有 `__main__`，不支援模組模式。

因此 Python 升級到 3.15 時仍須手動更新此路徑，這是已知且已接受的成本。
升級 Python 後若 notebooklm MCP 啟動失敗，第一個要檢查的就是這條路徑。

### 認證重建：`nlm login` 的正確流程

**執行 `nlm login` 前，必須完全關閉所有 Chromium 系列瀏覽器行程。**

原因：`nlm login` 會啟動一個**專屬 profile** 的瀏覽器
（`~/.notebooklm-mcp-cli/chrome-profiles/<name>/`），不是使用者日常使用的
profile。若日常瀏覽器正在執行，新實例會被既有行程接手，CDP 連不上，
指令會停在 `Waiting for sign-in in browser window` 直到 300 秒逾時。

正確流程：

1. 工作管理員確認 Edge（或設定的偏好瀏覽器）行程完全結束，含背景行程
2. 執行 `nlm login`（本專案需用絕對路徑，見上方已知風險 2）
3. 等一個**乾淨的**瀏覽器視窗跳出——沒有書籤、沒有擴充套件、未登入任何帳號
4. 在**那個視窗**登入 Google 帳號並進入 Gemini Notebook
5. 終端機出現 `Successfully authenticated!` 即完成

★ 這一步無法交由 Agent 代跑 ★ —— 需要人在瀏覽器互動，Agent 執行只會等到逾時。

**已知陷阱**：在自己日常的瀏覽器登入 NotebookLM 對此無效，
CLI 讀的是它自己那個 profile。`nlm doctor` 顯示的
`Headless auth: available (saved Google login)` 指的是「有這個機制可用」，
不代表該 profile 目前的登入有效。

憑證存放位置：`~/.notebooklm-mcp-cli/profiles/<name>/auth.json`。
可用 `nlm login --check` 驗證，成功時會實際查詢並回報筆記本數量。

**偏好瀏覽器**可用 `nlm config set auth.browser chrome` 指定
（支援 chrome、edge、brave、chromium、vivaldi、opera），找不到會自動偵測。

### 3. Gateway 動態載入的 server 無紀錄（中風險）

透過 `docker mcp gateway` 動態載入的 MCP server 不會寫入
`mcp_config.json`，環境重建時無從得知原本載入過哪些。

**待改善**：定期匯出 Gateway 的 profile（`mcp-create-profile` 可建立
當前狀態快照），並將 profile 清單（不含憑證）納入本文件。

## 環境重建檢查清單

重建環境或換電腦（`B-114`）時依序執行：

- [ ] 安裝 Node `24.21.0`（依 `.nvmrc`）、Python `3.14`、Git for Windows 與 WSL Ubuntu-24.04（見 `docs/ops/antigravity-environment-baseline.md` §10.4）
- [ ] **嚴禁複製舊電腦 `mcp_config.json`**；依 [`docs/governance/mcp-registry.json`](governance/mcp-registry.json) 從零建立所需條目，**預設全部停用（`disabled=true`）**
- [ ] 若未來決定恢復特定 MCP，依 `docs/governance/mcp-registry.json` 之 `recovery_common_steps` 7 步辦理（獨立 detached `POST-MAIN VERIFIED` 副本、7 天版本規則、CredMan 重建憑證、修改前先備份不含金鑰之設定檔、終端機先完成下載、跑唯讀健康檢查）
- [ ] IDE 與 Antigravity App 分別完成環境檢查表，並檢視 App 既有 GitHub plugin 權限（決定停用或登記總表）
- [ ] 依 repo 規範安裝 Python 相依套件（`uv`／`requirements.txt`）
