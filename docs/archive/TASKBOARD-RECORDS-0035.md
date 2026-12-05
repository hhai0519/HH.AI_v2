# 任務看板批次紀錄封存 0035

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD162-WARM-BASE-CACHE-R2-261205；封存當時 checkpoint：`39552e175013fcb87cbea59c4540951974135570`；看板保留數：5

## 封存紀錄

### B117-TD135-R2-CAPTURE-GATE4-R1-261202

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-135 R2 失敗組保留＋未追蹤檔安全收集、前批 R1 POST-MAIN（D6 4/20）與 TD-135 結案（2026-12-02；本批 B117-TD135-R2-CAPTURE-GATE4-R1-261202）**：一句話：完成 gate4 失敗組保留與 s1_full_capture 允許範圍未追蹤檔並結案 TD-135。（一）同步前批 B117-TD135-CHILD-PYTEST-R1-261202（main=cb015e948e21bd13d2ffa0675f118d35a0f42d0f，parent c479dabe7e2e03916905c6a3f779168c10dd5594，14 檔含 12 作者檔一致，Run 46822084224 verify `143258030640` 雙 Node 各 `3900 passed, 16 skipped`＋`13 passed` `ALL 5 GATES PASSED`、gateway-windows `143258031201` 各 `61 passed`、`audit_packet` `17/17 MATCH`、SO `M-261202-1429-SO-1` 共識）為 POST-MAIN VERIFIED，D6 `3/20→4/20`。（二）依 `SPEC-TABLES-TD135-R2`（`03536DEA…`）暨 `M-261202-1511-SO-1`（B-1(b)／B-2／Q1–Q5 直接開工）：`s1_full_capture.py` 新增允許範圍未追蹤檔驗證並打包為決定性巢狀 `{task}-s1-untracked.zip`（`1MiB/4MiB/32檔`、硬黑名單、逐層 `lstat` 禁 symlink/`0x400`、`secret_scan` fail-closed）；`gate4_groups.py` 新增失敗組 `.xml/.out`＋`manifest.json` 保留至 `%TEMP%\hhai-gate4-failed\hhai-g4fail-<ts>-<pid>-<seq>\`（W2 `AppData\Local\Temp`）、禁落 `tmp_parent`、`8` 次/`16MiB`/`64MiB` 淘汰、`OSError` 不反轉判定；補齊雙平台 0 skip 回歸與 B-1(b) `gate_report` 相容測試。（三）結案 `TD-135`，登錄 `D-SO-AUTOCHECK-261202`、`D-BASE-WARM-261202`（`TD-162`）、`D-TD162-ORDER-261202=方案 A` 與 `B-1(b)` 後續 `TD-163`（累計 `163` 項：結案 `69`、承接 `41`、開放 `53`），搬移 `B117-AUD-TAKEOVER-STATE-R1-261128` 至 `docs/archive/TASKBOARD-RECORDS-0029.md`。新增待辦：TD-162、TD-163。
````
