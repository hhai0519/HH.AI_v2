# 任務看板批次紀錄封存 0041

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-B111-TD021-TD043-TD176-R1-261208；封存當時 checkpoint：`9eda306faf86c60d5d270e45a6a95a752f8791b7`；看板保留數：5

## 封存紀錄

### B117-TD162-WARM-BASE-CACHE-R2-261205

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-162 `draft_precheck --warm-base-cache`＋每鍵 OS 層級鎖（`M1`/`M2` 做法 A／`S1–S4`）及 `TD-162` 結案（2026-12-05；本批 B117-TD162-WARM-BASE-CACHE-R2-261205）**：一句話：完成 draft_precheck Base 預熱模式與每鍵 OS 鎖並結案 TD-162。（一）同步前批 `B117-TD157-R2B-GATE1-SCREEN-R1-261204`（`main=39552e175013fcb87cbea59c4540951974135570`，candidate Run `47326825335`、post-main Run `47330147750` 雙 job 各雙 Node 全過，第二意見 `M-261204-2033-SO-1` 共識）為 POST-MAIN VERIFIED，D6 `9/20→10/20`（`cap2=3/20`）、`§5.1 checkpoint` 推至 `39552e17`。（二）依 `M-261204-2033-SO-1` 條件式 SPEC 0/0 與 `SPEC-TABLES-TD162-AMENDED`（`13B6B640…`）於 `scripts/draft_precheck.py` 原文落實 `M1` 去重＋原子替換語意、`M2` 做法 A（OS 層級鎖 `msvcrt.locking`／`fcntl.flock` 自動釋鎖，刪 `_is_pid_alive` 與墓碑寬限）、`S2` `os.replace` 重試（5×50ms）、`S3` `BASE_CACHE_MISS_REASON` 與 `S4` `waited_sec` 輸出，並嚴格沿用 `compute_base_cache_key` 與 `try_load_base_cache`。（三）更新 `docs/ops/q2-draft-precheck.md`（含同直譯器與參數要求）與 `scripts/tests/test_draft_precheck.py`（5 負例、144 組窮舉含不變式 5、`M1` 並發、`M2` 殘留鎖、`S2` 重試與 `L616` 改 `*.json`），完成 10 點消融（`W1–W6,W10–W13` `10/10 KILLED`）、`env-matrix` 與雙環境 Base `dso_verify.py`。（四）結案 `TD-162`（累計 167 項：結案 71、承接 41、開放 55），`records-apply --keep 5` 搬移 `B117-TD135-R2-CAPTURE-GATE4-R1-261202` 至 `docs/archive/TASKBOARD-RECORDS-0035.md`。新增待辦：TD-165、TD-166、TD-167。
````
