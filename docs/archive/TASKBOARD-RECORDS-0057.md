# 任務看板批次紀錄封存 0057

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-S1C021-TD095-BACKUP-CLOCK-R1-261217；封存當時 checkpoint：`7ccf1f3950a40e37ba59dc9a3a1e38605b328eb6`；看板保留數：5

## 封存紀錄

### B117-TD190-TD191-AFFECTED-FAST-R1-261214

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-190`＋`TD-191`（實庫不變量守衛與第一層快速受影響測試）、`S1C-029` 轉 `fixed`、`35` 項延後暨 `295c3236` 同步（2026-12-14；本批 B117-TD190-TD191-AFFECTED-FAST-R1-261214）**：一句話：落地TD-190實庫不變量守衛與TD-191第一層快速受影響測試及S1C-029轉正暨35項複查日機械延後。（一）獨立核對前批 `B117-S1C029-CI-JOBS-SETTLE-R1-261214`（`main=295c32362f0a2e38b77384cdb53b0f021f1e1184`，Candidate Run `49209761400`，Post-Main Run `49212639845`：`verify` `151395704737` `4179/32`＋`13`／`21` tags、`gateway-windows` `151395704344` 各 `61 passed`）`POST-MAIN VERIFIED`，`D6` 推進 `1/20`（`CAP2=3/20`）。（二）依 `M-261214-1443-SO-1`／`M-261214-1500-SO-1`（`SPEC 0/2`＋B1/B2/N3/N4）新增 `scripts/affected_tests.py` 與 `scripts/tests/test_td190_td191_affected_fast.py`，改造 `test_s1_registry.py`、`draft_precheck.py`（Gate 4 前 `affected_fast`＋`_stage_entry` 具名查找）與 `aud_pipeline.py`（`gate1` `--no-hardlinks` `affected_fast`），通過 `A1`–`A11` 消融與雙環境 Base `dso_verify` 零存活。（三）完成 `S1C-029` 實機 D4 `reverse-verify` 轉 `fixed`，機械追加 `35` 項複查日至 `2027-01-31`（前批 `c36e9827a7a7…` 其餘零變動），結案 `TD-190`/`191` 並登錄六點分流調整與 `TASKBOARD-RECORDS-0051.md`。新增待辦：無。
````
