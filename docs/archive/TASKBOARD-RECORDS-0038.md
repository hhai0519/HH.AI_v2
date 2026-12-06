# 任務看板批次紀錄封存 0038

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-G3-DELIVERY-STAGE-R2-261206；封存當時 checkpoint：`85ee779ae9d197680ba22cc4b3c881c958cd6b51`；看板保留數：5

## 封存紀錄

### B117-TD157-R2A-STAGE-TEMP-R1-261203

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-157 R2a `--temp-dir` 安全自動建立＋`dso_stage` 自動收集（`C1`/`C2(a)`/`C3`/`N1`）與前批 R1b POST-MAIN（D6 7/20）（2026-12-03；本批 B117-TD157-R2A-STAGE-TEMP-R1-261203）**：一句話：落地雙層暫存目錄安全守衛與自動階段收集，並同步前批晉級。（一）同步前批 `B117-TD157-R1B-ABLATE-ENV-R2-261203`（`main=1e8661d3809a8cb6a3c0730d9eebf4dcf5956c16`，parent `813c0774760567f99b4721ddd490196a300961ad`，13 作者檔 LF SHA-256 與定稿逐檔吻合，candidate Run `47063111950`、post-main Run `47066821975` verify `144115853099` 雙 Node 各 `3937 passed, 16 skipped`＋`13 passed` `ALL 5 GATES PASSED`、gateway-windows `144115852665` 各 `61 passed`、`audit_packet` `17/17 MATCH`、`K_FOCUSED=86 passed in 58.65s`；依 `D-R1B-NB3-261203=C` 免送 D-SO 閉環）為 POST-MAIN VERIFIED，D6 `6/20→7/20`。（二）依 `M-261203-1723-SO-1` 條件式 SPEC 0/0（`C1`/`C2(a)`/`C3`/`N1`/`N2`）暨 `SPEC-TABLES-TD157-R2-AMENDED`（`F791CAB3…`）拆批並實作 `TD-157 R2a`：於 `scripts/aud_pipeline.py` 新增 `ensure_safe_temp_dir`（C0/ASCII/MAX_PATH/external/reparse 檢核→`mkdir`→N1 建立後 `_has_reparse_or_symlink_ancestor` 複檢，接線 `preflight-lint`/`env-matrix` `max_rel_len=60`/`check_test_map_baseline_budget`/`ablate`）與 `collect_dso_stage`（C1 禁非空 `--stage-dir` 回 exit 2 `STAGE_DIR_NOT_EMPTY`、相容扁平與結構化 `authors.json`＋SHA-256 核對、條件收集 `e24_discover.json`、重複 `evidence` 檢核），並擴充 `dso-pack --collect-from-pb-out`/`--plan`/`--definition`/`--e24-discover`/`--evidence-file`；補齊 `docs/ops/aud-pipeline.md` 與 `scripts/tests/test_aud_pipeline.py` 8 項頂端快測、`A1`–`A7` 嚴格單點消融（`7/7 KILLED`）及雙環境 Base `1e8661d3` `dso_verify.py`。（三）`TD-157` 維持開放留下一批 `R2b (1)(5)+N2` 結案（累計 `164` 項：結案 `69`、承接 `41`、開放 `54`）；`records-apply --keep 5` 搬移 `B117-STATE-TD123-B-M1M4-R1-261201` 至 `docs/archive/TASKBOARD-RECORDS-0032.md`。新增待辦：無。
````
