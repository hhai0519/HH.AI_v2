# 任務看板批次紀錄封存 0040

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-D5-TD037-MANIFEST-HARDEN-R1-261207；封存當時 checkpoint：`873f4bb01075587b88e0c5ec7ff5d4ebd2e5f1bf`；看板保留數：5

## 封存紀錄

### B117-TD157-R2B-GATE1-SCREEN-R1-261204

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-157 R2b 第①關整合 `gate1` 與 `N1`/`N2`/`N4`/`M1`/`M2`/`S1`–`S7` 落地及 `TD-157` 結案（2026-12-04；本批 B117-TD157-R2B-GATE1-SCREEN-R1-261204）**：一句話：完成第①關整合 gate1、本機隔離安全守衛與實測收集計時並結案 TD-157。（一）同步前批 `B117-AUD261204-TAKEOVER-STATE-R1-261204`（`main=fb6a223c5b42ec6a71caf5a61fcd4ad075cffdc2`，candidate Run `47260269342`、post-main Run `47264442107` 雙 job 各雙 Node 全過，第二意見 `M-261204-1303-SO-1` 共識）為 POST-MAIN VERIFIED，§13.1 過渡期結束、D6 `8/20→9/20`（`cap2=3/20`）、`§5.1 checkpoint` 推至 `fb6a223c`。（二）依 `M-261204-1303-SO-1` 條件式 SPEC 0/0 與 `SPEC-TABLES-TD157-R2B-AMENDED`（`DA81BDD5…`）於 `scripts/aud_pipeline.py` 實作 `M1`/`M2`/`S1`–`S7`＋`N1`/`N2`/`N4` 與 `(1)+(5)` `gate1`（`--mode full`／`linux-fast-screen`，`--out-zip` 限 `full`、`screen-<task_id>.zip`、`SCREEN_PASS_NOT_DELIVERY_READY` 禁快取、`--allow-linux-skips-reason` 預設禁 Linux 跳過、`env-matrix` 共用隔離 clone＋唯讀 tree mismatch 守衛＋移除 `PYTHONPATH`/`PYTEST_ADDOPTS`＋`PYTHONDONTWRITEBYTECODE=1`＋`EMX_PATCH_MAX_REL_LEN=146`＋`min-env` `allowed and w_ok`、`dso_stage_collect` 實測計時）；更新 `docs/ops/aud-pipeline.md` 與 `scripts/tests/test_aud_pipeline.py`（55 passed 0 skipped，含 768 組合窮舉與雙層 0 skip）。（三）完成 `N1a`–`B8` 17 點消融（17/17 KILLED）、`env-matrix` 與雙環境 Base `dso_verify.py`（`288 < 300` 突變、0 SURVIVED、`canonical_sha256` 一致）。（四）結案 `TD-157`（累計 164 項：結案 70、承接 41、開放 53），`records-apply --keep 5` 搬移 `B117-TD135-CHILD-PYTEST-R1-261202` 至 `docs/archive/TASKBOARD-RECORDS-0034.md`。新增待辦：無。
````
