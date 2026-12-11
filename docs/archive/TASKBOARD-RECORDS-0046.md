# 任務看板批次紀錄封存 0046

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD156-TD158-RUNREPORT-GATE-R1-261211；封存當時 checkpoint：`fd2e8d8c049059bc68939877158791772ad091fa`；看板保留數：5

## 封存紀錄

### B117-D5-TD037-MANIFEST-HARDEN-R1-261207

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／Rank 4 審查管線硬化批 D5 證據清單與抽驗＋TD-172 磁碟機正規化與預熱提示＋TD-175 帳本原子發佈（`C1`–`C4`）及 `TD-037` 等三項結案（2026-12-07；本批 B117-D5-TD037-MANIFEST-HARDEN-R1-261207）**：一句話：完成 D5 證據清單與抽驗檢核、TD-172 磁碟機正規化與預熱提示，以及 TD-175 帳本原子發佈修復。（一）雙軌獨立驗證前批 `B117-G3-DELIVERY-HARDEN-R3-261206`（`main=873f4bb01075587b88e0c5ec7ff5d4ebd2e5f1bf`，Run `47646081070`/`47648782353` 雙 job 各雙 Node 全過，`postmain-verify` `506.158s` `7/7 PASS`，`audit_packet` `17/17 MATCH`）為 POST-MAIN VERIFIED，D6 `14/20->15/20`（`CAP2=3/20`）。（二）依 `M-261207-1546-SO-1` 條件式 SPEC `0/0` 原文落實 `C1`–`C4`：`scripts/aud_pipeline.py`（`VERIFIER_TOOLS` AST＋`dso_verify` 子行程 30 支閉包、`check_verifier_tools_closure`、路徑正規化、`evaluate_d5_eligibility`、`d5_provenance`、`--no-local --no-checkout` 唯讀 `d5-check` 與 `postmain-verify` `POSTMAIN_NEXT_WARM_CMD=`）、`scripts/draft_precheck.py`（`_normalize_python_executable` 不呼叫 `Path.resolve()`、`RUNTIME_ENV_SAFE_DIFF_KEYS` 9 鍵含 `clone_git_config`/`env_vars`、`runtime_env_summary`、`BASE_CACHE_RUNTIME_ENV_DIFF` 與 `BASE_CACHE_HINT`）與 `scripts/delivery_pack.py`（`record_delivery_ledger` `temp(xb)+flush+fsync+os.link`＋5×50ms 清理重試，exFAT 非 `FileExistsError` 報 `LEDGER_CORRUPT`，孤兒 `.tmp` 無害，保留 `CONTRACT_QUALNAMES_BY_FILE`）。（三）同步 `docs/ops/aud-pipeline.md`/`q2-draft-precheck.md`/`g5-native-preview.md`（含 0 位元組帳本檔人工處置與 `S1` 非 root Docker 前置）、`test_delivery_pack_r1.py:620` 與新建 `scripts/tests/test_d5_td037_harden.py`（雙平台 `0 skipped` 含 16＋12 組矩陣、`Barrier(8)`＋寫前延遲競態與 8 類負例），通過 `E1`–`E13` 14 點消融（`14/14 KILLED`）、`env-matrix` 與雙環境 Base `873f4bb0` `dso_verify.py`（第 5 次＋驗證器工具修改雙方完整重跑）。（四）結案 `TD-037`/`TD-172`/`TD-175`（`S2` 與 USER Dev Drive 裁示追加 `TD-149`，已結案 `TD-144` 列依 CHECK 29 逐字不變；累計 175 項），搬移 `B117-TD157-R2B-GATE1-SCREEN-R1-261204` 至 `TASKBOARD-RECORDS-0040.md`。新增待辦：TD-175。
````
