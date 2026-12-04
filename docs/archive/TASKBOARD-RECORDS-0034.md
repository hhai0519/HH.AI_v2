# 任務看板批次紀錄封存 0034

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD157-R2B-GATE1-SCREEN-R1-261204；封存當時 checkpoint：`fb6a223c5b42ec6a71caf5a61fcd4ad075cffdc2`；看板保留數：5

## 封存紀錄

### B117-TD135-CHILD-PYTEST-R1-261202

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-135 R1 子 pytest 隔離強化與前批 TD-124 POST-MAIN／D-ORDER-261202／D-TD135-SCOPE-261202 同步（2026-12-02；本批 B117-TD135-CHILD-PYTEST-R1-261202）**：一句話：強化子 pytest 隔離助手並遷移剩餘呼叫端，登錄排序與縮減範圍。（一）同步前批 B117-TD124-COLOR-ISOLATION-R1-261201（main=c479dabe7e2e03916905c6a3f779168c10dd5594，parent d97ef8bc5d7b6ee5cc02d72a5ea98a0e5385394a，12 檔，Run 46723069898 verify `142913464117` 雙 Node 各 `3891 passed, 16 skipped`＋`13 passed` `ALL 5 GATES PASSED`、gateway-windows `142913465071` 雙 Node 各 `61 passed`；`audit_packet` `17/17 MATCH` `K_FOCUSED=132 passed, 1 skipped`；第二意見 `M-261202-0843-SO-1` 共識）為 POST-MAIN VERIFIED，D6 推進 `2/20→3/20`。（二）依 M-261202-0854-AUD-1 `SPEC_TABLES` 與第二意見 `M-261202-0909-SO-1`（B-1 (a)–(d) 補正及 Q1–Q5 共識）強化 `scripts/tests/test_child_pytest_helper.py`（抽出 `_prepare_child_pytest` 與 `_configure_child_temp_env`，新增 `popen_child_pytest`，支援單檔父目錄 `--rootdir/--confcutdir`，無論 `env` 是否為 `None` 一律大小寫無關剔除 `FORCE_COLOR`/`PY_COLORS`/`CLICOLOR`/`CLICOLOR_FORCE` 並設 `keep_color_env=False` 例外入口，`env=None` 另剔除 `PYTEST_ADDOPTS`/`HHAI_GATE_DURATIONS_PREFIX`，清空 `_LEGACY_DIRECT_CHILD_PYTEST_FILES`、移除 `test_gate_report.py` 出 `_LEGACY_BARE_RETURNCODE_COUNTS` 並納入 `zero_required`，加入 8.3 短長混用、未設 `TEMP`、顯式 `env` 色彩與 `keep_color_env=True` 例外、非 ASCII、平行 smoke 回歸測試），遷移 `test_batch_sim.py:486-488` 與 `test_gate_report.py:362,391,393,406,431,433` 並為 `test_gate4_groups.py:396,630` 及 `test_gate_output_form.py:85` 補齊 `normalize_path()` 與暫存環境隔離，稽核確認另 3 檔 N/A。（三）登錄 USER 裁示 `D-ORDER-261202`（`TD-135 -> TD-157 -> TD-144c`）與 `D-TD135-SCOPE-261202`（`M-261202-0912-SO-1`）：將 `143` 處裸斷言移出 `TD-135` 另立 `TD-161`【Executor 機械執行】，`TD-157` 追加宣告式消融子命令，`TD-152` 補列三前提，`TD-158` 加註 CHECK 29 事項欄限制，搬移 `B117-TD144A-TD139-PIPELINE-R3-261127` 至 `docs/archive/TASKBOARD-RECORDS-0028.md`。新增待辦：TD-161。
````
