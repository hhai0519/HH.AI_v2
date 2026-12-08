# 任務看板批次紀錄封存 0042

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-AUD261208-TAKEOVER-STATE-R1-261208；封存當時 checkpoint：`a43975c218e577918f4de1d1c551a737b6565102`；看板保留數：5

## 封存紀錄

### B117-TD031-POSTMAIN-VERIFY-R1-261205

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-031 `aud_pipeline.py postmain-verify` 單一命令（`M1`–`M3`/`S1`–`S4`）及 `TD-031` 結案（2026-12-05；本批 B117-TD031-POSTMAIN-VERIFY-R1-261205）**：一句話：完成 postmain-verify POST-MAIN 單一命令並結案 TD-031。（一）同步前批 `B117-TD162-WARM-BASE-CACHE-R2-261205`（`main=18bb5b821c786f38b3d7a86d4754ee80ce53101b`，candidate Run `47490892521`、post-main Run `47492934526` 雙 job 雙 Node 全過，第二意見 `M-261205-1546-SO-1` 共識；含 `M-261205-1301-SO-1 S2`「`R1 預演第⑥步攔截 L781（0.001≠0.0），R2 只改該行`」）為 POST-MAIN VERIFIED，D6 `10/20→11/20`（`cap2=3/20`）、`§5.1 checkpoint` 推至 `18bb5b82`；登錄 USER `2026-12-05 13:26` 直接確認（`BACKLOG-TRIAGE` §3 排序、`D-MACRO-1` 停止條件、`D5` 抽驗暨同日上午環境檢測通過）。（二）依 `M-261205-1546-SO-1` 條件式 SPEC 0/0 與 `SPEC-TABLES-TD031-AMENDED` 原文落實 `M1`–`M3` 與 `S1`–`S4`：於 `scripts/aud_pipeline.py` 新增 `postmain-verify`（依序 8 步遇第一失敗即停、強制 `--run-json` `name=="Verify"`/`path==".github/workflows/verify.yml"` 與 6 欄位齊全逐 job 綁定、兩日誌完整 40 碼 3 行 checkout SHA、區分 `reply_check rc==2` `CI_PENDING`/`NOT_VERIFIED`、沿用 `batch_runner.promotion_task_for_branch`、串接 `audit_packet`＋`cap_count --from-git`、`postmain_summary.json` 收錄 8 輸入檔雜湊、僅清 `hhai-postmain-*` 先改名測忙、`store_stage_cache` 禁寫 `"postmain-verify"`）。（三）更新 `docs/ops/aud-pipeline.md` 與新建 `scripts/tests/test_postmain_verify.py`（18 項頂端快測含 864 組窮舉、`M1`–`M3`/`S1`–`S4` 與 `150` 字元 `TEMP` 回歸），通過 `P1`–`P13` 單點消融（`13/13 KILLED`）、`env-matrix` 與雙環境 Base `dso_verify.py`。（四）結案 `TD-031`、追加 `TD-156`／`TD-165` 備忘、依 `S3` 新立 `TD-168`，並依 `M-261205-1622-SO-1`：登錄 USER `2026-12-05` 決定更換第二意見對話（新任完成 D5 環境檢測並經 USER 同意前 D-SO 一律完整重跑）；判定 `HHAI_SO_MACRO-REVIEW`（`F93B5830…`）§3 `P1`–`P4` `FINDING_DISPOSITION`（`P1` 同 tree `verify_all` 重用→`TD-169` `NEW`、`P2` diff 行突變與 Windows 分工→`TD-170` `NEW`、`P3` 驗證分級→不登錄：實質執行與 `TD-170` 重疊且依 `D-MACRO-1` 完成前 7 順位前不另開政策調整、`P4` 引用實測估時→不登錄：屬審查官估時紀律已採行無程式碼/工具待辦）；並於 `docs/governance/s1-registry.json` 完成 `S1C-001`/`002`/`004`/`007`/`008`/`016`/`020`/`021`/`022`/`023` 暨 `S1C-026` 共 11 筆 `2026-12-05` 7 天複核（無同症再發並逐筆載明維持理由，`stale_7d=0`）（累計 170 項：結案 72、承接 40、開放 58），`records-apply --keep 5` 搬移 `B117-TD157-R1A-GUARDS-DOCKER-R1-261202` 至 `docs/archive/TASKBOARD-RECORDS-0036.md`。新增待辦：TD-168、TD-169、TD-170。
````
