# 任務看板批次紀錄封存 0044

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD177B-DOCKER-GUARD-MATRIX-R1-261211；封存當時 checkpoint：`47a2877c7843b9c9879c03038105e021dc101d50`；看板保留數：5

## 封存紀錄

### B117-G3-DELIVERY-STAGE-R2-261206

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／Rank 3 交付工具批 R2 Downloads 安全放置＋兩層回覆產生檢核＋只讀可用性預檢（`C1`–`C6`）及 `TD-103` 等三項結案（2026-12-06；本批 B117-G3-DELIVERY-STAGE-R2-261206）**：一句話：完成 Downloads 安全放置、兩層回覆產生檢核與唯讀可用性預檢並結案三項。（一）雙軌獨立驗證前批 `B117-G3-DELIVERY-CORE-R1-261205`（`main=85ee779ae9d197680ba22cc4b3c881c958cd6b51`，Run `47575092320`/`47579210072` 雙 job 各雙 Node 全過，`postmain-verify` `164.26s` 與 `audit_packet` `17/17 MATCH`；前批 R1 production 165 分鐘原因 UNKNOWN：已排除程式改動、Defender 掃描、Windows Update、電源與維護事件；記憶體假設因診斷 2 承諾記憶體僅 40% 而削弱）為 POST-MAIN VERIFIED，D6 `12/20->13/20`。（二）依 `M-261206-0806-SO-1` 條件式 SPEC `0/0` 原文納入 `C1`–`C6`，於 `scripts/delivery_pack.py` 實作 `TD-103`（`precopy_plan`/`precopy_pack`/`stage_pack`/`verify_staged_dir`/`format_files_ready_section`/`format_forward_files`/`set_id`＋`C3` 先 `rebuild_pack` 與固定優先序＋`C4` 僅刪除 `xb` 新建檔不刪 `SKIP_SAME`／既有檔與 `STAGE_PARTIAL`）、`TD-036`（`validate_reply_meta`/`compose_delivery_reply`/`verify_reply_structure`/`render-reply`/`verify-reply --strict-structure`＋`C5` `files_ready.py v6` `4e25e60a95ba010e` 規則＋`C6` `qualname 存在且既有呼叫相容`）與 `C1` `F2/TD-173` 只讀可用性預檢（無 Docker 檢查、先印 `MACHINE_INFO free_mb=<n>`、`MIN_FREE_MEM_MB=1024`＋`AUDITOR_PYTHON`；`MACHINE_BUSY` 僅防已知同時負載）。（三）同步 `g5-native-preview.md`、`test_delivery_pack_r2.py`（72+96=168 組窮舉、`C4/E13` 回滾、`C5` 夾具、`F2/C1` 純 Python 守衛）／`test_delivery_pack.py`（PS 5.1 4 例），通過 `E1`–`E13` 消融（`13/13`）、`env-matrix` 與雙環境 Base `85ee779a` `dso_verify.py`。（四）處置 `F1`–`F4`（`F1->TD-172` 明確轉大寫、`F2->TD-173` 結案、`F3->TD-174` `NEW`、`F4->TD-149`＋兩事實），結案 `TD-103`/`TD-036`/`TD-173`；搬移 `B117-TD157-R2A-STAGE-TEMP-R1-261203` 至 `TASKBOARD-RECORDS-0038.md`。新增待辦：TD-173、TD-174。
````
