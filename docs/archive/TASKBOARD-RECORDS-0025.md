# 任務看板批次紀錄封存 0025

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD144B-AUD-PIPELINE-R3-261201；封存當時 checkpoint：`c36ed1786aed8cfecfae5127780a59447cb747bf`；看板保留數：5

## 封存紀錄

### B117-STATE-DECISIONS-S1-R1-261127

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／前批 TD-136b 結案、USER 2026-11-27 裁決、S1 清冊 25/25 重核與 TD-138 至 TD-141 登錄（2026-11-27；本批 B117-STATE-DECISIONS-S1-R1-261127）**：一句話：登錄前批結案與使用者裁決並重核全清冊與新增四項待辦。一、前批結案、D6 10/20 與第 14 樣本觸發 TD-097：獨立 Macro PASS／POST-MAIN VERIFIED 前批 B117-TD136B-DSO-VERIFY-R2-261126（main=90a95955fe549795d6d6ab0c66b332d1dbe0743d，唯一 parent 9d76f907bfa81e43c12feadabef82464a41d8e46，17/17 作者檔一致；candidate Run 45836105268 與 post-main Run 45841474878 雙 job 各雙 Node 全過；production 2972.7 秒含第 4 關 1337.4 秒［phase1=590.5／groups=720.1，collected=3780 passed=3729 skipped=51］、晉級 1720.3 秒含約 16 分 35 秒未認證 GitHub 速率限制等候［INFERENCE，立為 TD-140］）；D6 治理凍結由 9 更新為 10/20；電源（HHAI_SO_TD136B-POSTMAIN-HANDOFF_RECV-261126-2314_261126-2321.zip 之 03_POWER_AND_STEPS_TD136B.json，收集器 v1.11）：production 2973s／PRECOMMIT 1412s／晉級 1720s 全程插電（ac 區段 17:03:10–23:19:18 最低 62%），第 14 樣本插電 1337.4 秒超過 1200 秒門檻正式觸發 TD-097。二、USER 2026-11-26／2026-11-27 裁決：（一）D-G4N1-261126=A：撤回舊 N1 重做並解除 G4 N1 Gate4 HOLD（實質已由 TD-024 落地，ADR-0021 餘項歸既有開放待辦 TD-045）；（二）D-B124-261126=A：不追查 10/26 舊根因並結案 B-124，S1C-019 改為 accepted 且保留 followUp（HH.AI_v2 凍結區與 hhai-archive\temp-20261101 唯讀保存、不刪除，至治理封頂或換機時由 USER 單次決定）；（三）D-ORDER-261127=A：待辦順序為本寫狀態批 → TD-140 → TD-132 → TD-097，NEXT_SLICE 推向 TD-140；（四）A1–A4 審查官作業工作方式（不改驗收）與純寫狀態批預設不送第二意見（本批依 USER 2026-11-27 裁決第 4 點不送第二意見，直接以審查官自核、A1 並行 4 環境矩陣、batch_sim 與完整 6 步預查 SIX_STEPS_PASS 定稿）登錄於 docs/ops/q2-draft-precheck.md、docs/refactor-backlog.md §5.3 與本檔。三、S1 清冊重核與測試同步：依 repo 實況重核 docs/governance/s1-registry.json（updated=2026-11-27），將原 21 筆 confirmed=false 逐一補齊為 true（25/25 全數 confirmed=true，S1C-023 reverseVerification 逐字不變）、S1C-001..023 之 verified.date 更新為 2026-11-27 歸零 7 天未重核提醒，S1C-018 補列 todoIds TD-089，S1C-019 轉 accepted 並保留唯讀 followUp（fixed=17／planned=4／unplanned=1／accepted=3），並同步 scripts/tests/test_s1_registry.py（依 TD-028 附帶 focused）。四、搬移與清冊：以 records-apply（keep 5）搬移最舊 1 則（B117-G7B3B3-ROWLEN-LEDGER-R3-261125）至 docs/archive/TASKBOARD-RECORDS-0019.md；於 TD-092／097／117／128 尾端補記，累計 141 項（結案 53、承接 41、開放 47）。新增待辦：TD-138、TD-139、TD-140、TD-141。
````
