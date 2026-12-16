# 任務看板批次紀錄封存 0055

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD167-DOCKER-HISTORY-NO-MUTANTS-R1-261216；封存當時 checkpoint：`d11ef7bf2824221f6085e9389c69e8adf2c85e1a`；看板保留數：5

## 封存紀錄

### B117-TD161-BARE-RETURNCODE-R2-261213

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-161`（新 `TASK_ID` 重出清零 143 處裸 `returncode`）暨 `TD-186`、`TD-180`（`3/3`）結案與 `eb1a2a9f` 同步（2026-12-13；本批 B117-TD161-BARE-RETURNCODE-R2-261213）**：一句話：清零14檔143處裸returncode並結案TD-161、186、180。（一）獨立完成前批 `B117-TD188-S1C028-SYNC-GUARD-R1-261213`（`main=eb1a2a9fbd082c7c26fd6d4d769ffa4c69c75aa1`，Run `49089555599`：`verify` `151002727969` 雙 Node `4144/32`＋`13`、`21` tags；`gateway-windows` `151002727762` 各 `61 passed`；`postmain-verify` `502.771s` `7/7`、`check_consistency` `32/32`、`s1_registry` `28/28`）`POST-MAIN VERIFIED`（`D6` `2/20`、`CAP2=3/20`），並於關閉 GoogleDriveFS 下實測 `TD-180` `3/3` PASS（`docker-verify-all` `578.647s` `oom_kill=0`＋`ci-parity` `0.114s` 零差集）。（二）承接 `M-261212-1240-SO-1` 與 `M-261212-1728-SO-1`（19 份程式／測試檔與 R1 逐位元組相同）：`scripts/rewrite_bare_returncode.py`、`test_child_pytest_helper.py`（清空清單、19 檔 `zero_required`、`Popen` 支援）、14 檔 143 處清零，及 `run_report_gate.py` `S_ISREG` 修復（`A1`–`A9`、`DSO_SEQ=3/5` D5 抽驗）。（三）結案 `TD-161`／`TD-186`／`TD-180`（維持 `D-D5-261208=A`，另列 `D-TD180-SWITCH-261213` 與 `D-S1-PRECOND-261213` 待 USER 裁決），`M-261213-1210-SO-1` `N1->TD-193`、`N3->TD-191`（`N2->NONE`），搬移 1 則至 `TASKBOARD-RECORDS-0049.md`。新增待辦：無。
````
