# 任務看板批次紀錄封存 0070

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD219-GATEWAY-PRE-E2E-FIX-R1-261223；封存當時 checkpoint：`5347c91c340e81540cc443187664570930681c20`；看板保留數：5

## 封存紀錄

### B117-G6-WIN32-JOB-OBJECT-R1-261221

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／工具批 2（`G6` Windows Job Object＋`N1`–`N6`＋併入 `TD-210`）暨 `55f01b26` 同步（2026-12-21；本批 B117-G6-WIN32-JOB-OBJECT-R1-261221）**：一句話：實作 Win32 Job Object 結案 TD-081 與 TD-096 並修 TD-210 假干擾。（一）獨立核對前批 `B117-TD206-MUTATE-TIMEOUT-AST-GUARD-R1-261220`（`main=55f01b2699bd8f7b613a42540b518ecadf1938b0`，Candidate Run `50697083708`、Post-Main Run `50703395994` 雙 job 雙 Node `v24.21.0`/`v26.13.0` 各 `66 passed`、`postmain-verify PASS` `250.931s`）為 `POST-MAIN VERIFIED`；`D6` 推進為 `5/20`（`match=YES`、`CAP2=7/20`，本批屬 `VERIFIER_TOOLS` 不計產品批）。（二）依 `SPEC_TABLES R2`（`23C728F9…`）與 `M-261221-0928-SO-1` 原文採納 `N1`–`N6`：`scripts/bounded_process.py` 新增固定寬度 `ctypes` 結構（`28/48/64/144/48`）、`CREATE_SUSPENDED`→`AssignProcessToJobObject`（`KILL_ON_JOB_CLOSE`，禁用 `BREAKAWAY_OK`）→`TH32CS_SNAPTHREAD`/`ResumeThread`、`except BaseException:` 暫停空窗清理（`N3`）、normal-exit `win32_job_sweep` 孤兒清除（`N5`）、`BoundedResult.kill_method`（`N6` 保留 `kill_tree_detail` 2-tuple）；`scripts/tests/test_bounded_process.py` 快測置頂涵蓋 `#1`–`#14`（Linux `0` skip 除 `#12` 兩支實機 Win32 測試；Windows 實機 4 項 nodeid 全須 `passed`）；`scripts/tests/test_aud_pipeline.py` 修復 `_fake_of_rb` 並補 `par_ctl` 反例（`N4`/`TD-210`）；通過 `A1`–`A13` 單點消融與雙環境 Base `dso_verify.py`（`DSO_SEQ=5/5`、`D5 eligible=False`）。（三）結案 `TD-081`/`TD-096`/`TD-210`（看板 `G6` 列保持 `OPEN` 待 Windows CI `scripts/tests`），新立 `TD-211`/`TD-212`（`212`：`149`/`19`/`44`），搬移 `1` 則至 `TASKBOARD-RECORDS-0064.md`。新增待辦：TD-210、TD-211、TD-212。
````
