# 任務看板批次紀錄封存 0063

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD206-MUTATE-TIMEOUT-AST-GUARD-R1-261220；封存當時 checkpoint：`b7be1800b686756a6e90b3f185eb32d5b65fa262`；看板保留數：5

## 封存紀錄

### B117-S1C021-TD095-BACKUP-CLOCK-R1-261217

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／產品首批 `S1C-021`＋`TD-095`（`backup-scheduler.js` 同毫秒比較與 `lastSuccessAt` 上界修正）暨 `7ccf1f39` 同步（2026-12-17；本批 B117-S1C021-TD095-BACKUP-CLOCK-R1-261217）**：一句話：修正備份排程同毫秒誤判未來檔並維持健康時間不變量。（一）獨立核對前批 `B117-VERIFIER-L10-L8-TD145-L5-R2-261216`（`main=7ccf1f3950a40e37ba59dc9a3a1e38605b328eb6`，tree `792e723679380919c61a9d3d97fedc2fee5bf1f8`，Candidate Run `49821264098`，Post-Main Run `49828038309`：`verify` `153528211169` 雙 Node `4219/32`＋`13`／`21` tags `ALL 5 GATES PASSED`、`gateway-windows` `153528211986` 各 `61 passed`，`postmain-verify` `7/7` `188.089s`，`reply_source=dual_exact_match`，promotion `1256.5s`、`S1=NONE`）`POST-MAIN VERIFIED`，`D6` 推進 `7/20`（`CAP2=3/20`，晉級本批後計 `4/20`；`DSO_SEQ=4/5`），並登錄 `M-261217-1057-SO-1` `N2` 環境觀察（前批第 4 關重負載平均 `66.6%` vs `70.7%`、Defender `17.4%` vs `18.6%`、SearchIndexer `1.1%` vs 約 `7%`、待機 `19.1%` vs `26.7%`，Temp 資料夾排除成效待下批續錄 `2` 分鐘複核）。（二）依 `M-261217-1057-SO-1`（`SPEC 0/2`，定稿規格 SHA-256 `BA47214F341FCEA74A3307414E215B59B7C96D2F730978BC23E94EC314EF81B1`）採方案 A2 修正 `runtime/channel-gateway/core/backup-scheduler.js`（`L459` `Math.floor(mtimeMs) > nowMs`＋`L472` `Math.min(latestBackupMtimeMs, nowMs)`、保留 `L467` 原始浮點），新增 `backup-scheduler.test.js` Tests `66`–`68` 與 `backup-runtime-owner.test.js` 實庫真檔 Tests `15d`–`15e`（含 `T`/`T+0.625`/`T+0.999` 與 `lastSuccessAt <= updatedAt`，Node `98/98` 全過 `0` skip），通過 `A1`–`A8` 宣告式 JS 消融、雙環境全量 Gateway 測試與雙環境 Base `dso_verify.py`（`NO_MUTANTS`、`D5 eligible=True`）；`docs/governance/s1-registry.json` 依 `Q2` 維持 `S1C-021=planned` 待晉級後轉正。（三）依 CHECK 32 `ROW_LEN_LEGACY_CAPS['G6']=5814` 原封保留 `G6` 列原文；結案 `TD-095`（`TD-096` 維持承接）、登錄 `TD-199`/`TD-200`（`M-261216-1858-SO-1` `N1`/`N2`）與 `TD-201`（`M-261217-1057-SO-1` `N1`；累計 `201`：`144`/`21`/`36`，`ledger-review open=36`），搬移 `1` 則至 `TASKBOARD-RECORDS-0057.md` 並於 `NEXT_SLICE` 指向下一順位 `TG-MVP-15` pre-E2E。新增待辦：TD-199、TD-200、TD-201。
````
