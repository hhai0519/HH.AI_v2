# 任務看板批次紀錄封存 0043

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD177A-DOCKER-SANDBOX-R1-261208；封存當時 checkpoint：`f6d50811680ad95cbf9a4c5e248de72dbdb31450`；看板保留數：5

## 封存紀錄

### B117-G3-DELIVERY-CORE-R1-261205

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／Rank 3 交付工具批 R1 唯一性帳本＋單一唯讀 PRESTART_READY（`M1`/`M2A`/`M3` 與 `S1`–`S8`）及 `TD-001` 等五項結案（2026-12-05；本批 B117-G3-DELIVERY-CORE-R1-261205）**：一句話：完成交付包唯一性帳本與單一唯讀檢查並結案五項。（一）雙軌驗證前批 `B117-TD031-POSTMAIN-VERIFY-R1-261205`（`main=4ff6a782e3a56046ee6a22f03ee431565433229b`，Run `47522774485`/`47524968409` 雙 job 各雙 Node 全過，`postmain-verify` `104.882s` 與人工 `17/17 MATCH` 100% 一致）為 POST-MAIN VERIFIED，D6 `11/20->12/20`；登錄 USER `19:39` 同意新任第二意見 `SO-261205-13` D5 抽驗授權。（二）依 `M-261205-2202-SO-1` 條件式 SPEC `0/0` 原文納入 `M1`/`M2A`/`M3` 與 `S1`/`S3`/`S5`/`S6`，於 `scripts/delivery_pack.py` 實作 `build` 強制 `--ledger` 獨占建立（寫包前建 `<TASK_ID>.sha256`、`TASK_ID_SHA_CONFLICT`、路徑安全/reparse/repo 守衛；`--no-ledger` 顯式例外）、`EXECUTOR-START.txt`、`assemble` 區塊三自檢、`PRESTART_READY` 單一唯讀 PowerShell 區塊（無 `git switch`，報 `W2_HEAD_MISMATCH expected=… actual=…`）＋`TD-026` 提醒與 6 處 `.fullmatch()`；同步 `g5-native-preview.md`、`test_delivery_pack_r1.py`/`test_delivery_pack.py`，完成 `D1–D12` 消融、`env-matrix` 與雙環境 Base `4ff6a782` `dso_verify.py`。（三）處置 `S1–S8`（`S1/S3/S5/S6 EXISTING`、`S4 不採用`、`S8 EXISTING->TD-169/170`）；結案 `TD-001`/`002`/`026`/`084`/`131`；搬移 `B117-TD157-R1B-ABLATE-ENV-R2-261203` 至 `TASKBOARD-RECORDS-0037.md`。新增待辦：TD-171、TD-172。
````
