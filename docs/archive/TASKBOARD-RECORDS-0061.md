# 任務看板批次紀錄封存 0061

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-SEC03-INC1-SETUP-CORE-R1-261219；封存當時 checkpoint：`f45cfb0ef16507f863ef437889a2230c68f965a9`；看板保留數：5

## 封存紀錄

### B117-TD167-DOCKER-HISTORY-NO-MUTANTS-R1-261216

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-167`＋`NO_MUTANTS`（`git bundle` 歷史＋`N1`–`N4`＋§三狀態更正）暨 `d11ef7bf` 同步（2026-12-16；本批 B117-TD167-DOCKER-HISTORY-NO-MUTANTS-R1-261216）**：一句話：以完整歷史與負例檢核強化容器與無突變驗證。（一）獨立核對前批 `B117-STATE-TODO-INVENTORY-R1-261215`（`main=d11ef7bf2824221f6085e9389c69e8adf2c85e1a`，tree `356e5517e8e2d43eac70d6f3855597328862ef85`，Candidate Run `49599369610`，Post-Main Run `49670762839`：`verify` `152993954430` 雙 Node `4204/32`＋`13`／`21` tags `ALL 5 GATES PASSED`、`gateway-windows` `152993955066` 各 `61 passed`，`postmain-verify` `7/7` `136.272s`，`reply_source=dual_exact_match`，promotion `962.2s`、`S1=NONE`）`POST-MAIN VERIFIED`，`D6` 推進 `5/20`（`CAP2=3/20`、`DSO_SEQ=1/5`）；登錄 USER 2026-12-16 四項裁決（`D-MACRO1-DONE-261216`／`D-GOV-ENTRY-261216`／`D-B108-261216`／`D-RISK-CRED-261216`）於 `refactor-backlog` §5.3 `#29`（`D-GOV-ENTRY(a)` 現值 `7398` 秒：`batch_sim 2495s + draft_precheck 4903s`；依 `M-261216-0939-SO-1` §四(1) 本批屬治理收尾，目標根除 `TD-167` 手動補跑與 `NO_MUTANTS` 假失敗）。（二）依 `M-261216-0939-SO-1` `SPEC 0/4`（規格 SHA-256 `B543D6146A4E6199CDC57191668083872381D1481F59881C93DE36F0B524F8D8`）完成 `scripts/aud_pipeline.py`（`_stage_docker_repo_bundle`＋N1 容器三重檢核、N2 `_is_no_mutants_dso_doc` 沿用 `dso_verify._is_test_rel`＋`_dso_verified_ok`/`_check_dual_dso_parity`）、`test_docker_verify.py`、`test_td167_docker_history_no_mutants.py`（0 skip）與 `docs/ops/aud-pipeline.md`，通過 N3 候選補丁實測 `docker-linux` vs 原生一致、`A1`–`A12` 消融與雙環境 Base `dso_verify.py` 零存活。（三）前向更正 `TD-168`（`PYTEST_FAIL_LINE_RE`/`CI_TS_PREFIX_RE` 已於 `fd2e8d8` 完成，見 `aud_pipeline.py:96-108`、`test_docker_verify.py:428`；不改已結案原列改於 `TD-165` 補記）；結案 `TD-167` 等 `8` 項（累計 `197`：`140`/`22`/`35`，`ledger-review open=35`）、補記 `7` 項、完成 `TASKBOARD` §三.5 六處對齊、`S1C-016` 列 `EXISTING` 留待下次觸及 `s1-registry.json` 之批轉 `fixed`，並搬移 `1` 則至 `TASKBOARD-RECORDS-0055.md`。新增待辦：TD-196、TD-197。
````
