# 任務看板批次紀錄封存 0067

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-SEC04-INC3-MCP-DOCS-C27-CLOSE-R1-261222；封存當時 checkpoint：`f25f254c173a83fb035b67a2f1a10c75c9e47051`；看板保留數：5

## 封存紀錄

### B117-SEC03-INC1-SETUP-CORE-R1-261219

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`SEC-03 INC-1` 純 Node 安全配置核心與非互動 CLI 暨 `f45cfb0e` 同步（2026-12-19；本批 B117-SEC03-INC1-SETUP-CORE-R1-261219）**：一句話：建立純 Node 安全配置核心、非互動 CLI 與 createNew 複製例外正規化並完成 N1-N5 防護。（一）獨立核對前批 `B117-TGMVP15-PREE2E-GATEWAY-OBS-R2-261219`（`main=f45cfb0ef16507f863ef437889a2230c68f965a9`，Candidate Run `50451957515`、Post-Main Run `50455346405` 雙 job 雙 Node 全過、`postmain-verify PASS` `160.405s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `2/20`（`match=YES`、`CAP2=5/20`，本批晉級後計 `6/20`）。（二）依 `SPEC_TABLES` `0C28D703…` 與 `M-261219-2001-SO-1`（`N1`–`N5` 全文採納）實作 `7` 份 `runtime/channel-gateway/**`：`createNew` 複製例外正規化（`D-S1`）、`core/setup-engine.js`（`D-S2`–`D-S9`、`N1`–`N3`、`N5`，共用 `topic-manager.js::validatePathBudget`）、`bin/setup-cli.js`（`D-S10`、`N4`）、`AGENTS.md` §19（含 HMAC 輪替須重啟註記）及雙平台 `0` skip 測試（零 `child_process` 新增匯入），通過 `16/16` 單點 JS 消融（`A1`–`A9`/`A10a`/`A10b`/`A11`–`A15`）與雙環境 Base `dso_verify.py`（`DSO_SEQ=2/5`、`D5 eligible=True`）。（三）依 `M-261219-1153-SO-1` §二.4／`M-261219-2001-SO-1` `Q2` 新立 `TD-207`（`207`：`145`/`21`/`41`，`open=41`、`overdue=0`）並登錄 `docs/refactor-backlog.md` §5.3 `#34` 共識順序，搬移 `1` 則至 `TASKBOARD-RECORDS-0061.md`。新增待辦：TD-207。
````
