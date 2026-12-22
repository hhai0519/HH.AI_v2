# MCP 金鑰啟動隔離操作指南（`SEC-04`：`INC-1 + INC-2 + INC-3`）

本檔描述 `SEC-04` 落地之純 Node MCP Launcher 核心（`runtime/channel-gateway/core/mcp-launcher.js`）、CLI（`runtime/channel-gateway/bin/mcp-launcher-cli.js`）與根目錄純 ASCII 互動精靈 `setup-mcp.ps1`（繁中資源 `runtime/channel-gateway/mcp-setup.zh-TW.json`）。

> **現行狀態（USER 2026-12-22 決定）**：全部 5 個 MCP server（`chrome-devtools-mcp`、`docker`、`github-mcp-server`、`notebooklm`、`notion-mcp-server`）目前皆為停用（`SUSPENDED`），`google-jules` 為 `RETIRED`。**唯一權威狀態與恢復總表見 [`docs/governance/mcp-registry.json`](../governance/mcp-registry.json)**。`SEC-04` 已依「launcher 已交付並驗證；使用受管金鑰之 MCP 已停用；三個舊環境變數已清除；恢復時再切換至 launcher」結案（不宣稱「已改由 launcher 注入」）；舊 `mcp_config.json` 殘留 classic 權杖欄位、Notion 尚未 Refresh 與無備份檔三項殘留由 `B-114` 承接。不安裝 `gh` CLI；GitHub 日後恢復改採 CredMan 唯讀 fine-grained PAT（`TD-215`）。

## 1. 支援伺服器、固定上游版本與 7 天規則（`N1`／`N3`／`NB2`）

| 伺服器 | 認證來源 | 注入環境變數 | 啟動方式（`shell: false`） | 固定上游版本 |
| --- | --- | --- | --- | --- |
| `notion` | Windows Credential Manager `HH.AI_v2/mcp-launcher/v1/notion/api-token` | `NOTION_TOKEN`、`npm_config_ignore_scripts=true`、`npm_config_before=2026-12-14T00:00:00Z`（不組裝 `OPENAPI_MCP_HEADERS`、不注入 `NOTION_API_TOKEN`） | `node <npx-cli.js> -y @notionhq/notion-mcp-server@2.6.2` | `@notionhq/notion-mcp-server@2.6.2`（發布於 `2026-12-10T15:30:04.834Z`，`dist.integrity=sha512-q+jlnQwWu8pc/FhjpOyTBxtQJ0jqQCJiVGkM0qFo1I6IpdIXDM+44j4zfzARtq5vW7xtWY1fZd7ABxPe53143g==`） |
| `github` | `gh auth token --hostname github.com`（白名單隔離環境） | 僅 `GITHUB_PERSONAL_ACCESS_TOKEN`（`-e` 僅傳變數名，不進 argv） | `docker run -i --rm -e GITHUB_PERSONAL_ACCESS_TOKEN <image>` | `ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6`（發布於 `2026-11-24T15:31:54Z`，OCI index 雙平台核實） |

- **`jules`／`google-jules` 已退役**：一律 fail-closed 回 `RETIRED_SERVER_FORBIDDEN`。
- **機械化上游版本升級規則（`N1(c)`／`N3`／`NB2`）**：
  - 禁止改用 `latest` 或無版本套件名；任何版本、`PINNED_NPM_BEFORE` 或 digest 升級**必須走正常審計批次**。
  - Notion MCP 升級必須滿足機械條件：**`新版本的發布日 <= PINNED_NPM_BEFORE <= 升級當日減 7 天`**，且 `PINNED_NOTION_MCP_PACKAGE` 與 `PINNED_NPM_BEFORE` 兩個常數**必須在同一批一起改**（使整棵遞移依賴樹皆發布滿 7 天以上）。
  - GitHub MCP Docker 映像升級亦須選用已發布滿 7 天以上之 release，並重新驗證完整 OCI index digest 與測試。
- **既有 `_npx` 快取更新說明（`N1(f)`）**：
  - 若本機 `%LOCALAPPDATA%\npm-cache\_npx`（或 `$HOME/.npm/_npx`）在加上或更新 `PINNED_NPM_BEFORE` 之前就已經安裝過 Notion MCP，`npx` 會直接沿用舊快取內的遞移依賴樹。
  - 請先以 `doctor` 檢視 `npxCache.dependencies`，必要時由 USER **手動刪除 `_npx` 底下對應之雜湊子目錄**，下次啟動時即會依 `npm_config_before` 重新安裝。

## 2. 環境隔離與 `gh` 防回吐（`N2`）

- 子程序環境嚴格取自封閉 31 鍵 `ISOLATED_BASE_ENV_KEYS`（不含 `NODE_OPTIONS`、`GH_*`、`GITHUB_*`、`XDG_CONFIG_HOME`、`NOTION_*`、`OPENAPI_MCP_HEADERS`、`JULES_*`、`GEMINI_*`）。
- 呼叫 `gh auth token --hostname github.com` 與 `gh auth status --hostname github.com` 時僅在白名單基礎上加設 `GH_PROMPT_DISABLED=1` 與 `NO_COLOR=1`，避免 `gh` 靜默回吐既有使用者層級環境變數或切換主機。

## 3. 互動精靈 `setup-mcp.ps1`、CLI 與舊環境變數清理（`NB1`）

```text
powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-mcp.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-mcp.ps1 -Action doctor -JsonOutput
powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-mcp.ps1 -Action cleanup-plan -JsonOutput
powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-mcp.ps1 -Action cleanup-env -ConfirmCleanup -JsonOutput
powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-mcp.ps1 -Action print-config -JsonOutput
```

亦可直接呼叫底層 CLI：

```text
node runtime/channel-gateway/bin/mcp-launcher-cli.js launch --server notion
node runtime/channel-gateway/bin/mcp-launcher-cli.js launch --server github
node runtime/channel-gateway/bin/mcp-launcher-cli.js doctor
node runtime/channel-gateway/bin/mcp-launcher-cli.js print-config
node runtime/channel-gateway/bin/mcp-launcher-cli.js cleanup-plan
```

- `launch` 對 `stdout` 零輸出（保護 MCP JSON-RPC）；啟動前錯誤僅輸出單行脫敏 JSON 至 `stderr`。
- `setup-mcp.ps1` 拒絕任何密鑰旗標或疑似 token 形狀出現於命令列（涵蓋剩餘參數與 `-I18nPath` 等已綁定字串參數，回 `SECRET_IN_ARGV_FORBIDDEN`）；`set-notion-token`／`rotate-notion-token` 僅從 stdin 讀取密鑰（禁止 UTF-8 BOM、上限 `5122` B）；`rotate-notion-token` 先驗證與編碼新值再執行 `deleteExact`，重建失敗時回 `state: "DELETED_NOT_RECREATED"`。
- `doctor` 僅輸出 `PRESENT`／`ABSENT`／`UNKNOWN`、`npxCache` 版本與 `%USERPROFILE%`／`%LOCALAPPDATA%` 遮蔽路徑；`GEMINI_API_KEY` 維持 `SEC-05` 延後且永不自動列為可清理。
- **三層級偵測與 `Machine` 層級提醒（`NB1`）**：
  - `doctor` 與 `cleanup-plan` 分別回報 `process`、`user`、`machine` 三個層級是否存在（只回報有無，絕不讀取或輸出值）。
  - `cleanup-env`（須顯式加 `-ConfirmCleanup`）**只清除使用者層級（`User`）環境變數**，並回報 `machinePresentNames`。若 `machinePresentNames` 非空，電腦層級（`Machine`）變數**必須由 USER 以系統管理員身分自行處理**。
  - **重新啟動提醒**：已在執行中的 IDE 或終端機必須**重新啟動**，才會停止看到已移除的舊環境變數。

## 4. 訊號轉送與強制終止孤兒程序清理（`NB2`）

- 啟動器會監聽 `SIGINT`、`SIGTERM` 與 `SIGBREAK`，並於子程序結束時單次移除監聽。
- **Windows 實際行為**：在 `win32` 上，`SIGBREAK` 直接呼叫無參數 `child.kill()`（其餘訊號若拋例外或回傳 `false` 時亦 fallback 呼叫無參數 `child.kill()`）。Windows 上訊號轉送對直接子程序屬**強制終止（`TerminateProcess`），並非 POSIX 優雅關閉**；孫程序或 Docker 容器仍可能殘留。
- 手動檢查與清理方式：
  - Notion MCP：於工作管理員／`Get-CimInstance Win32_Process` 檢查殘留之 `@notionhq/notion-mcp-server` `node.exe` 行程並手動結束。
  - GitHub MCP：執行 `docker ps` 找出映像 `ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6` 之殘留容器，再以 `docker stop <container-id>` 結束（因帶有 `--rm`，停止後會自動移除）。

## 5. `INC-3` `inspectNpxCacheForNotion` 多子目錄與固定版比對契約（`M-261221-2032-SO-1 NB1`）

- `inspectNpxCacheForNotion` 掃描 `_npx` 底下**所有**非 `.` 開頭之子目錄（略過不含 `@notionhq/notion-mcp-server/package.json` 之目錄），回報決定性排序的 `entries: [{ packageVersion, isActivePinnedVersion, dependencies }]`（不含任何本機路徑或使用者名稱）。
- 頂層 `installedInNpxCache`、`packageVersion`、`dependencies` **僅反映符合 `PINNED_NOTION_MCP_VERSION`（現為 `2.6.2`）之項目**；若快取僅有非固定版本（例如實機 U1 曾觀測到之 `2.7.0`），頂層回傳 `false`／`null`／`{}`，並仍於 `entries` 列出該項目供診斷。
