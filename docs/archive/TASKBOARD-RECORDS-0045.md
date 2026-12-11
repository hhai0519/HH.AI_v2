# 任務看板批次紀錄封存 0045

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD180A-PARITY-TD184-R1-261211；封存當時 checkpoint：`4db16b736cfcece459534e63aaedf1c4eb8372fa`；看板保留數：5

## 封存紀錄

### B117-G3-DELIVERY-HARDEN-R3-261206

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／Rank 3 交付工具批 R3 TASK_ID 格式與歷史唯一＋HEAD 漂移明細＋回覆雜湊驗證＋驗後回滾（`C1`–`C4`/`S2`）及 `TD-087` 等四項結案（2026-12-06；本批 B117-G3-DELIVERY-HARDEN-R3-261206）**：一句話：完成提示詞編號格式與歷史唯一檢核、漂移明細、回覆雜湊驗證與驗後回滾。（一）雙軌獨立驗證前批 `B117-G3-DELIVERY-STAGE-R2-261206`（`main=f85e61ca367c46ecbbc231f6a3216623515d009c`，Run `47605929741`/`47608663362` 雙 job 各雙 Node 全過，`postmain-verify` `182.936s` 與 `audit_packet` `17/17 MATCH`）為 POST-MAIN VERIFIED，D6 `13/20->14/20`；依 `M-261206-1301-SO-1` `C4` 更正前批 Defender 措辭（只排除排程／快速掃描，即時防護開檔掃描未排除）並補記 R2 Dashboard FACT（步驟間隔中位 21 秒／最長 33 秒、CPU 42–49%）。（二）依 `M-261206-1301-SO-1` 條件式 SPEC `0/0` 原文落實 `C1`–`C4` 與 `S2`：`scripts/prompt_builder.py`（`TD-087` `PROD_TASK_ID_RE`/`PROM_TASK_ID_RE`、為 `production`/`promotion` 設 `reply_block_sha=required`、`TD-171` `--is-shallow-repository`＋`git log --format=%s <base_oid>` 檢核 `production` 歷史唯一性並維持 `check()` 冪等）、`scripts/delivery_pack.py`（`TD-087` 建立端檢核、`parse_delivery`/`rebuild_pack`/`verify_reply`/`stage_pack` 非追溯、`S2` `verify_staged_dir` 納入回滾 `try` 塊）、`scripts/batch_runner.py`（`TASK_RE.fullmatch`、全 4 處 `*_HEAD_DRIFT` 附 `S1_DETAIL`、共用 `canonical_reply_block_sha256` 於 `timing()` 加 `REPLY_BLOCK_SHA256=` 與 `EXECUTOR_REPLY_FILE=`）與 `scripts/reply_check.py`（`verify_block_sha256`、`reply_block_sha=required` `(1, 1)`／舊 `(0, 1)`、`REPLY_TRANSCRIPTION_DRIFT`/`REPLY_CR`）。（三）同步 `docs/ops/reply-check-override.md`、`test_g3_r3.py`（雙平台 `0 skipped`）與 5 支既有測試夾具最小更新（無旁路），通過 `E1`–`E12` 消融（`12/12 KILLED`）、`env-matrix` 與雙環境 Base `f85e61ca` `dso_verify.py`（`runner_update=true` 雙方完整重跑）。（四）結案 `TD-087`/`TD-089`/`TD-132`/`TD-171`、追加 `TD-149`，搬移 `B117-AUD261204-TAKEOVER-STATE-R1-261204` 至 `TASKBOARD-RECORDS-0039.md`。新增待辦：無。
````
