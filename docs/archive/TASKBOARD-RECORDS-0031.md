# 任務看板批次紀錄封存 0031

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD157-R1B-ABLATE-ENV-R2-261203；封存當時 checkpoint：`813c0774760567f99b4721ddd490196a300961ad`；看板保留數：5

## 封存紀錄

### B117-TD144B-AUD-PIPELINE-R3-261201

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-144b 審查官管線收編、diff_ast_mutate A2／A3 與前批 POST-MAIN／W2 R2 S1（S1C-027／TD-135／D6 0/20）（2026-12-01；本批 B117-TD144B-AUD-PIPELINE-R3-261201）**：一句話：收編審查官管線並修復 W2 S1 子 pytest 非隔離缺陷，結案七項待辦與同步前批／S1C-027。一、前批 POST-MAIN VERIFIED（D6 3/20）與 R2 W2 S1（D6 歸零 0/20）：獨立核對 B117-TD151-DRAFT-PRECHECK-SPEEDUP-R3-261129（main=c36ed1786aed8cfecfae5127780a59447cb747bf，Run 46273806061 雙 job 各雙 Node 全過，production 2599.9s／第 4 關 1140.6s／pw.ac=2600s, pwp.ac=1182s，第 20 樣本）。其後 R2（B117-TD144B-AUD-PIPELINE-R2-261130，82799bd0…）於 W2 production PRECOMMIT g4（全程 ac 最低 91%）偶發 test_gate_durations.py::test_records_every_test_and_keeps_the_exit_status 子 pytest 收集 rc=2（3891 唯一失敗，裸 assert 截斷原文，0 commit／0 push，證據 FBF75678…）；W2 經 s1_recover preserve（79c54c49…）與 restore 回乾淨 Base（WORKSPACE_AT_BASE_READY）；因與 TODO-LEDGER 第 193 行 TD-135（b3b3-2 R3 rc=2）同類第二次，登記 S1C-027（class F、planned、D6 3/20→0/20）並升級 TD-135 為類別待辦。本機 Windows 隔離實測 Wave 0 證實無 --rootdir／--confcutdir 時因 8.3 短路徑與長路徑混用使 rootdir 退至 C:\Users（7.70s vs 隔離後 0.01s），Wave 1 80/80 PASS 故兩次原始例外維持 UNKNOWN。二、本批程式（依 USER 裁決 5A 採 R2＋測試隔離，保留 R2 九檔逐位元組不變及 gate4_groups.py 等產品閘門零變更）：（1）aud_pipeline.py（v1.0.0、5 子命令、0/1/2/3、15 欄 JSON、run_bounded、B-M1..B-M5、TD-150／153、NB-1/2/5、A1 --parallel-dual）、test_aud_pipeline.py、ops/aud-pipeline.md；（2）diff_ast_mutate.py v1.3.0（R3 §5、A2／B-M4／NB-4／N-1、A3／NB-3）、test_diff_ast_mutate.py、ops/dso-verify.md、ops/td134-diff-ast-mutate.md，同步 dso_verify.py 與 draft_precheck.py；（3）新增 scripts/tests/test_child_pytest_helper.py（normalize_path Path.resolve 展開短路徑、run_child_pytest 固定 cwd=tmp_path／PYTHONPATH=REPO_ROOT／--rootdir／--confcutdir／-p no:cacheprovider／--basetemp／PYTHONDONTWRITEBYTECODE=1、assert_child_returncode 完整解碼輸出與雙重 AST 遞減白名單守衛＋R2 實寫負例與無 ~ rootdir 機械證明）、遷移 test_gate_durations.py 並同步 test_s1_registry.py（causes=27／planned=5／F=3）。三、清冊與搬移：結案 TD-092／127／138／144／147／150／153、尾端追加 TD-097／117／123／135（累計 153 項：結案 66、承接 41、開放 46）；keep 5 搬移 B117-STATE-DECISIONS-S1-R1-261127 至 TASKBOARD-RECORDS-0025.md，NEXT_SLICE 推向 TD-123 方向二。新增待辦：無。
````
