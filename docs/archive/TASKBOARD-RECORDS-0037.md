# 任務看板批次紀錄封存 0037

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-G3-DELIVERY-CORE-R1-261205；封存當時 checkpoint：`4ff6a782e3a56046ee6a22f03ee431565433229b`；看板保留數：5

## 封存紀錄

### B117-TD157-R1B-ABLATE-ENV-R2-261203

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-157 R1b 宣告式消融＋每案例 `env`＋閉鎖判定與 `--color=no`、前批 R1a POST-MAIN（D6 6/20）與 `S1C-027` 轉正（2026-12-03；本批 B117-TD157-R1B-ABLATE-ENV-R2-261203）**：一句話：實作宣告式消融子命令 `ablate` 與每案例環境隔離，並結案 S1C-027 及落地狀態登錄。（一）同步前批 B117-TD157-R1A-GUARDS-DOCKER-R1-261202（main=813c0774760567f99b4721ddd490196a300961ad，parent 670a6c8fbdd91ac55d02a5f48145b4f3a52cf209，10 作者檔一致，Run 47005407370 verify `143909081966` 雙 Node 各 `3929 passed, 16 skipped`＋`13 passed` `ALL 5 GATES PASSED`、gateway-windows `143909082462` 各 `61 passed`、`audit_packet` `17/17 MATCH`、SO `M-261203-1120-SO-1` 共識）為 POST-MAIN VERIFIED，D6 `5/20→6/20`。（二）依 `SPEC-TABLES-TD157`（`7DCC9FC7…`）與 `M-261203-1120-SO-1` 條件式 `SPEC 0/0` 原文採納 `B-1`＋`B-3`＋`B-4`：於 `scripts/aud_pipeline.py` 新增 `ablate`（`validate_ablation_spec` Schema v1、per-case `env` 設值與 `None` 移除＋禁 `TEMP`/`TMP`、canonical env 對照群組、單點隔離與 `finally:` SHA-256 還原、`--color=no` 置於子 pytest 命令列最尾端、不剥除 ANSI 檢查 `FAILED <target>`、`B-1`/`B-3` 閉鎖判定含 `rc==9`/`<0`/`launch_error` 皆 `INVALID`、禁寫快取），完成 `scripts/tests/test_aud_pipeline.py`（含 `NameError`、`os._exit(9)`、`FORCE_COLOR=1`＋`PY_COLORS=1`、依 `M-261203-0039-SO-1` §3 自建短根＋`150` 字元 `TEMP` 回歸）與 `docs/ops/aud-pipeline.md`，完成 7 點消融（`A2/A3/A4/A8/A9/A10/A11` `7/7 KILLED`）及雙環境 Base `dso_verify.py`。（三）依 `M-261203-1120-SO-1` §3／§5.2 及 `M-261203-1303-SO-1`：`docs/HANDOVER.md` 補寫 Dashboard／通訊中樞本機路徑線索（USER 2026-11-30 09:36 決定）；`s1-registry.json` 將 `S1C-027` 轉為 `fixed`（`not_injectable`＋`TD-135` 三回歸測試）、完成 `S1C-024`/`S1C-025` 7 天複核結案追蹤並同步 `test_s1_registry.py`（58 passed）；登錄 USER 2026-12-03 新任第二意見 D5 雜湊抽驗與優先減額減重複排序決定；依 `TD-108` 追加 `TD-031`（§5.2）與 `TD-157`（留 R2 `(1)(5)`＋`dso_stage` 自動收集／`--temp-dir` 守衛）並新立 `TD-164`（靜態 AST 守衛動態查表格式變體繞過缺口；累計 `164` 項：結案 `69`、承接 `41`、開放 `54`）；搬移 `B117-TD144B-AUD-PIPELINE-R3-261201` 至 `docs/archive/TASKBOARD-RECORDS-0031.md`。新增待辦：TD-164。
````
