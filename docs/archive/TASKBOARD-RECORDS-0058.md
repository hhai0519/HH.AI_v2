# 任務看板批次紀錄封存 0058

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-AUD261217-TAKEOVER-STATE-R1-261217；封存當時 checkpoint：`d39ade10c2b5f00753ce3ed9915869e9b0be6142`；看板保留數：5

## 封存紀錄

### B117-TD195-AFFECTED-WIN-BUDGET-R1-261215

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-195`（Windows 唯讀清理＋`execution-record` 映射＋時間預算守衛＋`_norm_rel` 熱修）暨 `389bc4a4` 同步（2026-12-15；本批 B117-TD195-AFFECTED-WIN-BUDGET-R1-261215）**：一句話：修復快速受影響測試視窗唯讀清理與時間預算及前導點並同步前批。（一）獨立核對前批 `B117-TD190-TD191-AFFECTED-FAST-R1-261214`（`main=389bc4a4452e1337802b6f4bfae44fb4e78e2fee`，tree `d3fa37f26db31f6d1d9ee91b76255ca7d3df6cd7`，Candidate Run `49301550297`，Post-Main Run `49310849052`：`verify` `151727669820` `4185/32`＋`13`／`21` tags、`gateway-windows` `151727669495` 各 `61 passed`）`POST-MAIN VERIFIED`，`D6` 推進 `2/20`（`CAP2=3/20`、`DSO_SEQ=3/5`）。（二）登錄 **USER 2026-12-15 11:10 授權第二意見代為裁決**（`M-261215-1111-SO-1`）：`D-TD195-SCOPE-261215=B`（`TD-195` 獨立熱修先行、`_norm_rel` 移入本批、`TD-185` 換新 Base 後接）與 `D-TD195-BOOTSTRAP-261215=A`（限本批採 `M-261215-1053-SO-1` §三 5 項條件，於 `AUDIT-LOG` 單列到期銷案，下批 `TD-185` 必於 Windows 實跑標準 `gate1`／6 步預查驗收）。（三）依 `M-261215-1111-SO-1` `SPEC 0/5`（`C1`–`C5`＋`S1`–`S3`）落地 `affected_tests.py`、`aud_pipeline.py`、`draft_precheck.py`、`test_td190_td191_affected_fast.py`（0 skip、`A1`–`A9`＋103/103 突變＋同台 Windows 正反對照）與 `docs/ops/aud-pipeline.md`，結案 `TD-195`（195：`103/33/59`）、補記 `TD-097`/`TD-192`（`B-123`）並歸檔 `TASKBOARD-RECORDS-0052.md`。新增待辦：TD-195。
````
