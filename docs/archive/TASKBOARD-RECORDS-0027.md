# 任務看板批次紀錄封存 0027

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD124-COLOR-ISOLATION-R1-261201；封存當時 checkpoint：`d97ef8bc5d7b6ee5cc02d72a5ea98a0e5385394a`；看板保留數：5

## 封存紀錄

### B117-STATE-TD142-ORDER-R1-261127

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／前批 TD-140 結案與第 16 樣本、TD-142（s1-registry 3a–3g）結案、D-ORDER-261127B=A 與 TD-144 至 TD-145 登錄（2026-11-27；本批 B117-STATE-TD142-ORDER-R1-261127）**：一句話：同步前批結案與電源第 16 樣本並結案 TD-142 及更新排序與新增兩項待辦。一、前批結案、D6 12/20 與第 16 個第 4 關插電樣本：獨立 Macro PASS／POST-MAIN VERIFIED 前批 B117-TD140-CI-RATELIMIT-R1-261127（main=6ed62c47697c953a5d74f8265b6076ed4d5bcc22，唯一 parent 3b93b6c7b0d312b328cc778bcb029708691d0632，17 路徑／15/15 作者檔一致；candidate Run 45980995135 與 post-main Run 45985296840 雙 job 各雙 Node 全過；實機限流 waits=0、min_remaining 54／52／46、晉級 640.8 秒［對比 PROMOTE-TD136B 1720.3 秒］；production 2316.4 秒含第 4 關 1020.3 秒［phase1=399.1／groups=603.8，collected=3832 counted=3832 passed=3781 skipped=51］，Dashboard el=1037.4 秒沿用 total_sec 口徑）；D6 治理凍結由 11 更新為 12/20；電源（Dashboard site/status/power-log.json via 第二意見 2026-11-27）：production 17:50:02–18:28:38 99.5% 皆 ac 最低 100%（17:49:55–18:07:19／18:07:31–19:11:37，12 秒未回報前後皆 ac）、晉級 18:48:37–18:59:18 100% ac 最低 100%，為第 16 個第 4 關插電樣本。二、執行並結案 TD-142（TD-141 維持開放）：於 docs/governance/s1-registry.json 落實 3a–3g（3a S1C-019 補 outcomes；3b S1C-016 補 todoIds ["TD-001", "TD-002"]；3c S1C-017 改 accepted 寫明 reason 且保留 watch／followUp；3d S1C-013 補 outcomes；3e about 去除「既有 21 筆 confirmed=false」；3f S1C-001..023 各自具體 verified.basis，S1C-023 reverseVerification 逐字不變；3g distinctBy 去除「待審查官確認」；confirmed=25/25、fixed=17／planned=4／unplanned=0／accepted=4）並同步 scripts/tests/test_s1_registry.py（依 TD-028 附帶 focused），TD-142 結案、TD-141（逾 7 天規則統一含 followUp）維持開放。三、USER D-ORDER-261127B=A 與登錄兩項開放待辦：依 2026-11-26 預設本批不送第二意見（審查官自核＋A1 並行 4 矩陣＋batch_sim＋完整 6 步定稿）；登錄排序 TD-144 → TD-132 → TD-097（NEXT_SLICE 推向 TD-144），新增 TD-144（審查官管線加速 4c(1)–(6)＋4a 與 SPEC_TABLES 5 項前置，釐清與 TD-138／TD-139／TD-092 分工）與 TD-145（4b 次級限流 403+Retry-After）。四、搬移與清冊：以 records-apply（keep 5）搬移最舊 1 則（B117-TD134-DIFF-AST-MUTATE-R2-261125）至 docs/archive/TASKBOARD-RECORDS-0021.md；於 TD-097／117／141 尾端追加，累計 145 項（結案 55、承接 41、開放 49）。新增待辦：TD-144、TD-145。
````
