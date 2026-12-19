# 任務看板批次紀錄封存 0059

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-S1C030-BOUNDED-KILL-GATE4-SLOW-R1-261218；封存當時 checkpoint：`23288baeed382cffbbb216c8b7ec3ffb8065415a`；看板保留數：5

## 封存紀錄

### B117-TD185-REPLY-SHA-GUARD-R1-261215

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／`TD-185`（`reply_check` 尾碼漂移＋`postmain-verify` `--executor-reply-file` `C1`）暨 `a6bb1d70` 同步（2026-12-15；本批 B117-TD185-REPLY-SHA-GUARD-R1-261215）**：一句話：修正回覆雜湊轉抄漂移並支援改用實體回覆檔驗收。（一）獨立核對前批 `B117-TD195-AFFECTED-WIN-BUDGET-R1-261215`（`main=a6bb1d70a4ee4c2625ed0e645f7e64d806f699ad`，tree `fb0f58d44a68b596ee7caafe56c0725ef11c3d03`，Candidate Run `49488319769`，Post-Main Run `49492114337`：`verify` `152361068190` `4194/32`＋`13`／`21` tags、`gateway-windows` `152361068557` 各 `61 passed`，`postmain-verify` `7/7` `249.73s`；Executor 對話等候期間出現 7 次 HTTP 503 暫態錯誤但 runner 無 `S1` 完整收斂 `halted=None`/`15` 分）`POST-MAIN VERIFIED`，依 `M-261215-1424-SO-1`（`VERIFIED 0/1`，`103/103`）採納白話「一句話」規範（`§10.8 #4`）；`D6` 推進 `3/20`（`CAP2=3/20`、`DSO_SEQ=4/5`）。（二）依 `D-TD195-SCOPE-261215=B` 換基至 `a6bb1d70`（`14` 路徑，`_norm_rel` 與 `A9` 已於 `TD-195` 落地故移出）與 `M-261215-0306-SO-1`（`SPEC 0/1`＋`C1`），完成 `scripts/reply_check.py`、`scripts/aud_pipeline.py`、`scripts/tests/test_td185_reply_sha_guard.py`（0 skip）、`test_td190_td191_affected_fast.py`（`s3` 不變量）與 `docs/ops/aud-pipeline.md`，改採未改動標準 Windows `gate1 --mode full`（D-SO 前）＋交付前標準 6 步 `draft_precheck.py` 完成 `D-TD195-BOOTSTRAP-261215=A` 到期驗收，並採 `A1`–`A8`＋`A10` 消融與雙環境 Base `dso_verify` 零存活。（三）結案 `TD-185`（累計 `195` 項：`104/33/58`）並歸檔 `TASKBOARD-RECORDS-0053.md`；`M-261214-2257-SO-1` 與 `M-261215-0306-SO-1` §三/§四交接下一筆純文件／狀態整併批。新增待辦：無。
````
