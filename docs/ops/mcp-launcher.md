# MCP 金鑰啟動隔離操作指南（`SEC-04 INC-1`）

本檔描述 `SEC-04 INC-1` 落地之純 Node MCP Launcher 核心（`runtime/channel-gateway/core/mcp-launcher.js`）與 CLI（`runtime/channel-gateway/bin/mcp-launcher-cli.js`）。本批尚未建立互動精靈 `setup-mcp.ps1`（屬 `INC-2`），亦尚未切換既有文件與移除 `CHECK 27` 例外（須待 USER 本機 `doctor` 確認後於 `INC-3` 辦理）。

## 1. 支援伺服器與固定上游版本（`N1`／`N3`）

| 伺服器 | 認證來源 | 注入環境變數 | 啟動方式（`shell: false`） | 固定上游版本 |
| --- | --- | --- | --- | --- |
| `notion` | Windows Credential Manager `HH.AI_v2/mcp-launcher/v1/notion/api-token` | 僅 `NOTION_TOKEN`（不組裝 `OPENAPI_MCP_HEADERS`、不注入 `NOTION_API_TOKEN`） | `node <npx-cli.js> -y @notionhq/notion-mcp-server@2.7.0` | `@notionhq/notion-mcp-server@2.7.0` |
| `github` | `gh auth token --hostname github.com`（白名單隔離環境） | 僅 `GITHUB_PERSONAL_ACCESS_TOKEN`（`-e` 僅傳變數名，不進 argv） | `docker run -i --rm -e GITHUB_PERSONAL_ACCESS_TOKEN <image>` | `ghcr.io/github/github-mcp-server:v2.4.1@sha256:7eae7f2c66ead4304e5695676cdcb17469fbf3eaa557c1fcb664adb934af7bf6` |

- **`jules`／`google-jules` 已退役**：一律 fail-closed 回 `RETIRED_SERVER_FORBIDDEN`。
- **上游版本升級規則（`N3`）**：禁止改用 `latest` 或無版本套件名；任何版本或 digest 升級**必須走正常審計批次**（重新查詢版本／OCI index digest、更新常數與測試並經 D-SO 與 CI 驗證）。

## 2. 環境隔離與 `gh` 防回吐（`N2`）

- 子程序環境嚴格取自封閉 31 鍵 `ISOLATED_BASE_ENV_KEYS`（不含 `NODE_OPTIONS`、`GH_*`、`GITHUB_*`、`XDG_CONFIG_HOME`、`NOTION_*`、`OPENAPI_MCP_HEADERS`、`JULES_*`、`GEMINI_*`）。
- 呼叫 `gh auth token --hostname github.com` 與 `gh auth status --hostname github.com` 時僅在白名單基礎上加設 `GH_PROMPT_DISABLED=1` 與 `NO_COLOR=1`，避免 `gh` 靜默回吐既有使用者層級環境變數或切換主機。

## 3. 子命令與非機密設定片段

```text
node runtime/channel-gateway/bin/mcp-launcher-cli.js launch --server notion
node runtime/channel-gateway/bin/mcp-launcher-cli.js launch --server github
node runtime/channel-gateway/bin/mcp-launcher-cli.js doctor
node runtime/channel-gateway/bin/mcp-launcher-cli.js print-config
node runtime/channel-gateway/bin/mcp-launcher-cli.js cleanup-plan
```

- `launch` 對 `stdout` 零輸出（保護 MCP JSON-RPC）；啟動前錯誤僅輸出單行脫敏 JSON 至 `stderr`。
- `set-notion-token`／`rotate-notion-token` 僅從 stdin 讀取密鑰，拒絕任何密鑰命令列旗標（`SECRET_IN_ARGV_FORBIDDEN`）；`rotate-notion-token` 先驗證與編碼新值再執行 `deleteExact`，重建失敗時回 `state: "DELETED_NOT_RECREATED"`。
- `doctor` 僅輸出 `PRESENT`／`ABSENT` 與 `%USERPROFILE%`／`%LOCALAPPDATA%` 遮蔽路徑；`GEMINI_API_KEY` 維持 `SEC-05` 延後且永不自動列為可清理。

## 4. 訊號轉送與強制終止孤兒程序清理（`NB1`）

- 啟動器會將 `SIGINT`、`SIGTERM` 與 `SIGBREAK` 轉送至子程序，並於子程序結束時移除監聽。
- 正常關閉 stdin 時子程序可自行讀到 EOF 結束；**若 IDE／用戶端直接以 `TerminateProcess` 強制終止啟動器行程**，Windows 不保證連帶終止底層 `node`（Notion MCP）或 `docker run` 容器。
- 手動檢查與清理方式：
  - Notion MCP：於工作管理員／`Get-CimInstance Win32_Process` 檢查殘留之 `@notionhq/notion-mcp-server` `node.exe` 行程並手動結束。
  - GitHub MCP：執行 `docker ps` 找出映像 `ghcr.io/github/github-mcp-server:v2.4.1@sha256:7eae7f2c66ead4304e5695676cdcb17469fbf3eaa557c1fcb664adb934af7bf6` 之殘留容器，再以 `docker stop <container-id>` 結束（因帶有 `--rm`，停止後會自動移除）。
