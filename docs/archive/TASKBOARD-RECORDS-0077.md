# 任務看板批次紀錄封存 0077

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD226-TD214-ADR0022-SECRET-SYNC-R1-261228；封存當時 checkpoint：`511f97f9a485c2c8239ed6dc912924b3697910d8`；看板保留數：5

## 封存紀錄

### B117-G6-SLICE2-WINFULL-S1-AUTO-R1-261224

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`G6` 第二切片：`windows-full` 既有 4 項修復與 S1 自動比對機械化暨 `4eec7bdd` 同步（2026-12-24；本批 B117-G6-SLICE2-WINFULL-S1-AUTO-R1-261224）**：一句話：修復 windows-full 既有 4 項失敗並機械化 S1 判定與草稿流程。（一）獨立核對前批 `B117-TD219-GATEWAY-PRE-E2E-FIX-R1-261223`（`main=4eec7bdda3762a4d3fc7f1c251aa57bec15632f0`，Run `51520324626`/`51524881364` 雙 job 雙 Node 各 `72 passed`、`postmain-verify PASS` `201.124s`；`windows-full` Run `51520324225`/`51524881396` 為同 4 項 `S1C-031`/`032`）為 `POST-MAIN VERIFIED`；`D6` 更新為 **`1/20`**（`CAP2=11/20`）。（二）依 `SPEC_TABLES R1`（`4B463549…`）與 `M-261224-1458-SO-1`（`B1`–`B3`、`NB1`–`NB6`、§七、§八）完成精確 `21` 路徑（`19` 作者檔＋`2` 生成檔，零 `runtime/**`、零 `.github/workflows/**`；修改 `VERIFIER_TOOLS`，`DSO_SEQ=2/5`、`D5 eligible=false`）：`draft_precheck.py` `validate_patch_modes`＋`NB1`、`test_d5_td037_harden.py` 動態 `validate_temp_dir_max_path`（34/35 邊界）、`ci_windows_shard.py` `failed_nodeids`／`raw`／類別段／截斷守衛、`s1_registry.py` 選填 `failedNodeids`、`aud_pipeline.py` `postmain-verify` `--wf-*`（`WF_INFRA_FAILURE`/`git show`/聯集去重/`run_attempt==1`）；`s1-registry.json` 依 `B1` 維持 `S1C-031`/`032` 為 `planned` 僅填 `failedNodeids` 與修 `about`（D4 證據入包，待 GitHub `windows-full` PASS 後於下一批轉 `fixed`）。（三）結案 `TD-225`、`TD-222`/`223` 維持開放；`TD-212` 尾端補記突變防 OOM 預防（`M-261224-1657-SO-1` §一，本批不實作）；依 USER `2026-12-24 14:55` 與 `M-261224-1657-SO-1` §四登錄 §5.3 `#41`（暫停適用 2:1 產品／治理比例直到 USER 另外指示，`D-GOV-ENTRY-261216` 節省基準照舊）並調整 `NEXT_SLICE`；搬移 `1` 則至 `TASKBOARD-RECORDS-0071.md`；候選 SHA 之 `Windows Full Tests` 必須為 `PASS` 始得交付晉級提示詞。新增待辦：TD-226。
````
