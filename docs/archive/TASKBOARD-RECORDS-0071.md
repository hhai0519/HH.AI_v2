# 任務看板批次紀錄封存 0071

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-G6-SLICE2-WINFULL-S1-AUTO-R1-261224；封存當時 checkpoint：`4eec7bdda3762a4d3fc7f1c251aa57bec15632f0`；看板保留數：5

## 封存紀錄

### B117-SEC04-INC1-MCP-LAUNCHER-CORE-R1-261221

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`SEC-04 INC-1` 隔離式 MCP Launcher 核心與 CLI 暨 `3cf95a5e` 同步（2026-12-21；本批 B117-SEC04-INC1-MCP-LAUNCHER-CORE-R1-261221）**：一句話：建立隔離式 MCP 金鑰啟動核心與 CLI 並擴充 Notion 單目標讀取橋接。（一）獨立核對前批 `B117-G6-WIN32-JOB-OBJECT-R1-261221`（`main=3cf95a5e3e7de6f509c4831ae7a75382d001f91e`，Candidate Run `50739099986`、Post-Main Run `50742721681` 雙 job 雙 Node `v24.21.0`/`v26.13.0` 各 `66 passed`、Win32 `N2` 實機 `4/4 passed`、`postmain-verify PASS` `171.621s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `6/20`（`CAP2=7/20`，本批晉級後計 `8/20`）。（二）依 `SPEC_TABLES R2`（`566BE949…`）與 `M-261221-1501-SO-1` 原文採納 `N1`–`N3`/`NB1`–`NB2` 實作 `8` 份產品／測試／文件檔（零 `scripts/**` 變更）：`read.ps1` 擴充精確 `mcp-launcher/v1/notion/api-token`、`provider.js` 新增封閉 `getManagedSecret(ref)`（`NB2`）、`core/mcp-launcher.js`（`N1` 僅注 `NOTION_TOKEN`、`N2` 31 鍵白名單＋`gh --hostname github.com`、`N3` 釘版常數、`NB1` 訊號轉送）、`bin/mcp-launcher-cli.js`、`docs/ops/mcp-launcher.md`、`AGENTS.md` §21 與雙平台測試（通過 `13/13` 單點 JS 消融與雙環境 Base `dso_verify.py`，`DSO_SEQ=1/5`、`D5 eligible=True`）。（三）`SEC-04` 轉 `進行中`（6 筆 `CHECK 27` 例外暫留 `INC-3`）、`TD-207` 維持開放暫緩，合併 `M-261221-1121-SO-1` `NB1`–`NB3` 新立 `TD-213`（`213`：`149`/`19`/`45`），登錄 §5.3 `#35` 並搬移 `1` 則至 `TASKBOARD-RECORDS-0065.md`。新增待辦：TD-213。
````
