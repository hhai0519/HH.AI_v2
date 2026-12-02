# 任務看板批次紀錄封存 0028

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD135-CHILD-PYTEST-R1-261202；封存當時 checkpoint：`c479dabe7e2e03916905c6a3f779168c10dd5594`；看板保留數：5

## 封存紀錄

### B117-TD144A-TD139-PIPELINE-R3-261127

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-144a 審查官管線加速、4a、TD-139 與 S1C-026 修復（2026-11-28；本批 B117-TD144A-TD139-PIPELINE-R3-261127）**：一句話：修復 S1C-026 循序暫存環境並登錄 D6 歸零與 TD-147，完成 TD-144a 與 TD-139。一、前批與 R2 S1C-026：POST-MAIN VERIFIED 前批 B117-STATE-TD142-ORDER-R1-261127（main=16cc185d77a886d7c674552ff6980fd25c74b3ee，Run 46006808560，第 17 樣本 1090.0s／el=1142.9s，ac 最低 82%）；R2（72fa0464）候選 Run 46112563633 verify job 140879131595 唯一失敗 test_td144a_parallel_workers_windows_isolation_and_order（S1C-026，class C，第 18 插電樣本 1319.9s，ac 最低 82%），依 D6（二）凍結 13/20→0/20（最後歸零 R2），依 D-TD123-R2=A 保留 R2 分支 72fa0464。二、本批實作（Batch 1＋S1C-026）：（1）diff_ast_mutate.py v1.2.0：--only-survived-from＋S5／full_run、--workers 獨立複本＋M2 等時限重測、M3 15 維快取、touched_qualnames；R3 修 S1C-026（循序建 hhai-mutate-tmp-* 設 TEMP／TMP／TMPDIR／PYTHONDONTWRITEBYTECODE=1，平行補 TMPDIR），test_diff_ast_mutate.py 去恆真 or True 並增 stripped-env 等價測試＋D4 反向驗證。（2）dso_verify.py v1.1.0：M1／M4、4a、TD-139 有界 _dir_prefixes_for_casefold；TD-140 366/366 還原 69917e2b。三、搬移與清冊：keep 5 搬 1 則至 TASKBOARD-RECORDS-0022.md；TD-139 結案、追加 TD-097／117／123／144、增 TD-146 與 TD-147（最小白名單 Linux 類環境），累計 147 項（結案 56、承接 41、開放 50）。新增待辦：TD-146、TD-147。
````
