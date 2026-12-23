# 任務看板批次紀錄封存 0069

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-G6-WIN-CI-TESTS-SHARD-R1-261222；封存當時 checkpoint：`3bcd389529d4d993887936ab41d79a8af46b05ef`；看板保留數：5

## 封存紀錄

### B117-TD206-MUTATE-TIMEOUT-AST-GUARD-R1-261220

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／工具批 1（`TD-206` Stryker 動態逾時＋機械化 §5.3 `#33`）暨 `b7be1800` 同步（2026-12-20；本批 B117-TD206-MUTATE-TIMEOUT-AST-GUARD-R1-261220）**：一句話：以動態單突變逾時與統一逾時確認結案 TD-206 並將全庫精確 nodeid AST 與 ASCII 防護前移至雙入口。（一）獨立核對前批 `B117-SEC03-INC2-SETUP-PS1-E2E-R1-261220`（`main=b7be1800b686756a6e90b3f185eb32d5b65fa262`，Candidate Run `50596019258`、Post-Main Run `50599960807` 雙 job 雙 Node `v24.21.0`/`v26.13.0` 各 `66 passed`、`postmain-verify PASS` `290.092s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `4/20`（`match=YES`、`CAP2=7/20`，本批屬 `VERIFIER_TOOLS` 不計產品批）。（二）依 `SPEC_TABLES` `874E87C7…` 與 `M-261220-1650-SO-1`（`SPEC 0/2` 條件式 `0/0` 原文採納 `N1`、`N2`）實作 `3` 驗證器與 `3` 測試檔：`scripts/diff_ast_mutate.py`（`resolve_timeout_policy`、`compute_dynamic_mutant_timeout`、`compute_confirm_timeout`、`CONFIRM_MULTIPLIER=2.0`、`ENV_SLOW_RATIO_THRESHOLD=2.5`、多組唯一 tuple 基線、seq/pool 統一逾時確認與 `env_slow`），`scripts/dso_verify.py`（`--mutate-timeout-*` 驗證透傳、`CONTRACT_QUALNAMES_BY_FILE` 註冊、`compute_canonical_payload` 維持不變），`scripts/aud_pipeline.py`（`FULL_REPO_AST_GUARD_SPECS` `4` 組 `9` 筆精確 nodeid、`DEFAULT_AST_GUARD_TIMEOUT=120.0` 每組上限、`rc=4`→`AST_GUARD_MISSING`、`rc=5`→`AST_GUARD_EMPTY`、計數比對、`preflight-lint` 與 `dso-pack` 雙處自動接線及選填旗標向下相容透傳），通過 `#1`–`#18`、`A1`–`A15` 單點消融與雙環境 Base `dso_verify.py --qualname "*"`（`DSO_SEQ=4/5`、`D5 eligible=False`）。（三）結案 `TD-206`、將 §5.3 `#33` 標為工具強制（晉級後退場手動 `default` 約定），新立 `TD-208`/`TD-209`（`M-261220-1033-SO-1` `N1`/`N2`，`209`：`146`/`21`/`42`），搬移 `1` 則至 `TASKBOARD-RECORDS-0063.md`。新增待辦：TD-208、TD-209。
````
