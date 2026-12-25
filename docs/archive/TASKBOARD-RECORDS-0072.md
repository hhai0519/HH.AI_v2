# 任務看板批次紀錄封存 0072

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD211-TD212-MUTATE-OOM-ANNOT-R1-261225；封存當時 checkpoint：`a698f2dd49c389c451b8a2c3e06cedf077dbdb95`；看板保留數：5

## 封存紀錄

### B117-SEC04-INC2-MCP-PS1-E2E-R1-261221

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`SEC-04 INC-2` 根目錄純 ASCII `setup-mcp.ps1`、`N1` 依賴樹釘時、`NB1`／`NB2` 暨 `21ef7f43` 同步（2026-12-21；本批 B117-SEC04-INC2-MCP-PS1-E2E-R1-261221）**：一句話：建立純 ASCII MCP 設定精靈並補齊依賴樹釘時與三層級偵測。（一）獨立核對前批 `B117-SEC04-INC1-MCP-LAUNCHER-CORE-R1-261221`（`main=21ef7f4372f324670a40ccc217a68a0fe194efaf`，Candidate Run `50780673549`、Post-Main Run `50784467171` 雙 job 雙 Node `v24.21.0`/`v26.13.0` 各 `67 passed`、`postmain-verify PASS` `250.605s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `7/20`（`CAP2=8/20`，本批晉級後計 `9/20`）。（二）依 `SPEC_TABLES R2`（`3A9F108D…`）與 `M-261221-1941-SO-1` 原文採納 `N1(a)–(f)`、`NB1`、`NB2` 與 `Q1`/`Q4` 實作 `9` 份產品／測試／文件／盤點檔（零 `scripts/aud_*` 驗證器變更）：`PINNED_NOTION_MCP_PACKAGE=@notionhq/notion-mcp-server@2.6.2`、`PINNED_NPM_BEFORE=2026-12-14T00:00:00Z`、`PINNED_GITHUB_MCP_IMAGE=ghcr.io/github/github-mcp-server:v2.3.0@sha256:f8ee4dedc7d5c8cb32854ab91cc92a31c55a8a5510708cf8742e9f9427588ca6`（滿 27 天）、`mcp-launcher.js` 補 `npm_config_before`／`inspectNpxCacheForNotion`／`inspectLegacyEnvPresenceByScope`／`win32 && SIGBREAK` 無參 `child.kill()` 與 `normalizeRedactionHints`、`mcp-launcher-cli.js` 白名單 `--user-env-present`／`--machine-env-present`、根目錄純 ASCII `setup-mcp.ps1`（首日 `TD-208`／`TD-209`）、`mcp-setup.zh-TW.json`、`secret-inventory.json` 現況更新、`docs/ops/mcp-launcher.md`、`AGENTS.md` §21–§22 與 `test_channel_gateway_core.py`（5 檔 PS1 ASCII 守衛＋雙入口禁 API＋Windows prefix-sliced `N1`/`TD-209` 實測；通過 `15/15` 單點消融與雙環境 Base `dso_verify.py`，`DSO_SEQ=2/5`、`D5 eligible=True`）。（三）`SEC-04` 維持 `進行中`（`INC-3` 待 USER 本機確認）、`TD-208`/`TD-209` 維持 `開放`、登錄 §5.3 `#36` 並搬移 `1` 則至 `TASKBOARD-RECORDS-0066.md`。新增待辦：無。
````
