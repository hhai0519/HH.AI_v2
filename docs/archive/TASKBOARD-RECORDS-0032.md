# 任務看板批次紀錄封存 0032

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD157-R2A-STAGE-TEMP-R1-261203；封存當時 checkpoint：`1e8661d3809a8cb6a3c0730d9eebf4dcf5956c16`；看板保留數：5

## 封存紀錄

### B117-STATE-TD123-B-M1M4-R1-261201

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-123 方案 B 結案、前批 TD-144b R3 POST-MAIN（D6 1/20）、TD-124 根因與 M1–M3／(a)(b)(c)(g) 登錄（2026-12-01；本批 B117-STATE-TD123-B-M1M4-R1-261201）**：一句話：完成兩筆事故分支轉標籤結案，同步前批與登錄七項待辦。一、前批 B117-TD144B-AUD-PIPELINE-R3-261201（main=1aeae379a3b01c13ba117a0eecd1b86df6030f94，parent c36ed1786aed8cfecfae5127780a59447cb747bf，22 檔／20 作者檔一致；candidate Run 46592609817、post-main Run 46596504521 verify 142466836965［B3AC7A49…］雙 Node 各 3880 passed, 16 skipped＋13 passed ALL 5 GATES PASSED、gateway-windows 142466837360［3E262874…］雙 Node 各 61 passed；audit_packet 17/17 MATCH、K_FOCUSED 398 passed, 7 skipped；第二意見 M-261201-1548-SO-1 共識同意 POST-MAIN VERIFIED）推進 D6 0/20→1/20，補記第 21 樣本（total_sec=1116.7s／el=1133.865s、pwp.ac=1157s、production 2874.5s、promotion 767.5s 全程 ac）。二、TD-123 方案 B 結案：依 USER D-TD123-261201=B（改變 D-TD123／D-TD123-R2 不作遠端刪除），候選 (g) 兩步驟命令經 M-261201-1614-SO-1 C1–C3 與 7/7 PowerShell 5.1 隔離模擬，USER 於 2026-12-01 約 16:20 在 W2 完成 STEP1_TAGS_VERIFIED_OK 與 STEP2_BRANCHES_DELETED_VERIFIED_OK（單次授權 D-TD123-261201-B 已消耗），經 M-261201-1623-SO-1 與審查官 ls-remote 雙重核實 refs/tags/evidence-s1/b117-alpha1-gate-diag-r3-261122=f186d1e871fbf2e545fc3ab1f110b2e602db99f3、refs/tags/evidence-s1/b117-td144a-td139-pipeline-r2-261127=72fa0464020c03ecd28b7648caeda7cfc2122353 且兩條 batch/* 分支消失，同步補註 s1-registry.json S1C-025／S1C-026 followUp.note；不動 audit_packet.py。三、TD-124 產品根因與後續：scripts/audit_packet.py:259 僅剔除 GIT_* 且第 462 行子 pytest 缺 --color=no，另開獨立驗證器小批（D-SO）修正並設為 NEXT_SLICE。四、清冊與搬移：純狀態批零 scripts/ 變更（預設 E27=N/A）；keep 5 搬移 B117-TD140-CI-RATELIMIT-R1-261127 至 docs/archive/TASKBOARD-RECORDS-0026.md；結案 TD-123、追加 TD-097／117／124、登錄 M1–M3 與 (a)(b)(c)(g)（含 M-261201-1623-SO-1 第三節兩步驟轉標籤刪分支工具化實例），累計 160 項（結案 67、承接 41、開放 52）。新增待辦：TD-154、TD-155、TD-156、TD-157、TD-158、TD-159、TD-160。
````
