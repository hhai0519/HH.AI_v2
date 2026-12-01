# 任務看板批次紀錄封存 0026

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-STATE-TD123-B-M1M4-R1-261201；封存當時 checkpoint：`1aeae379a3b01c13ba117a0eecd1b86df6030f94`；看板保留數：5

## 封存紀錄

### B117-TD140-CI-RATELIMIT-R1-261127

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-140 ci-status 速率限制避讓、配額預查與等待觀測（2026-11-27；本批 B117-TD140-CI-RATELIMIT-R1-261127）**：一句話：為 ci-status 加入延遲首查、配額預查與等待觀測，並同步前批結案與新增待辦。一、前批結案、D6 11/20 與第 15 個第 4 關插電樣本：獨立 Macro PASS／POST-MAIN VERIFIED 前批 B117-STATE-DECISIONS-S1-R1-261127（3b93b6c7b0d312b328cc778bcb029708691d0632，唯一 parent 90a95955fe549795d6d6ab0c66b332d1dbe0743d，12 路徑／10/10 作者檔 LF SHA-256 相符；candidate Run 45918660916 與 post-main Run 45921788975 雙 job 各雙 Node 全過、12 項隔離檢查 PASS、audit_packet 17/17 MATCH）；第二意見 2026-11-27 獨立核對共識同意 POST-MAIN VERIFIED；D6 治理凍結由 10 更新為 11/20（起算仍為 B117-ALPHA1-GATE-DIAG-R3-261122（不含））。電源（來源：Dashboard site/status/power-log.json via 第二意見 2026-11-27）：前批 production（08:18:41–08:56:47，2286.3 秒；第 4 關 total_sec=1084.1 秒［seq 451.4／g1 557.5／g2 595.7／g3 597.8／g4 609.5，collected=3780 counted=3780 passed=3729 skipped=51］，Dashboard 牆鐘 el=1131.0 秒，沿用前 14 樣本 total_sec 口徑）與 promotion（09:17:40–09:29:55，735.8 秒）100% 落於同一 ac 區段（2026-11-26 17:03:10 至 2026-11-27 09:39:19，整段最低 62%），為第 15 個第 4 關插電樣本。二、本批實作（TD-140，runner_update=true／D-SO／E24 REQUIRED／E27 適用；依 P0 第 2 點先完成第二意見 SPEC_TABLES 短複核並全面納入 4 點定案）：（一）R1＋配額無 S1 等候：scripts/verification_primitives.py ci-status 新增 --initial-delay-seconds（0..600，預設 0）、--interval-seconds 放寬至 0..120、--phase 與 --rate-limit-wait-budget（0..3660）；於預算 > 0 時先匿名 GET https://api.github.com/rate_limit（fullmatch 白名單、不送 Authorization），remaining < 12 且 reset+5s 超出餘時即動態延長 total_deadline；do_get_json 遇限流未逾總配額預算亦動態延長；rate_limit_waits 計數與寫入原子診斷檔 WAITING_RATE_LIMIT 皆嚴格移至實際 sleep 前同一點；（二）Runner 與回覆契約：scripts/batch_runner.py step_push／step_postmain 改傳 (360, 24, 60, budget=3660)，step_verify 維持 (0, 3, 10, budget=3660)；保留 subprocess.run，事後驗證 JSON rate_limit_wait_events 與 min_rate_limit_remaining 並印出上限 10 行 CI_RATE_LIMIT_WAIT 與 CI_RATE_LIMIT_SUMMARY（CI_RUN 不變、容忍 CI_STUB 缺席）；scripts/reply_check.py 新增 check_ci_rate_limit（支援 promotion 雙 phase 同時列報、真實日期／+08:00 與交叉計數驗證）；scripts/production_template.py／promotion_template.py 同步手動回退段落；（三）測試與不採納項：scripts/tests/test_verification_primitives.py、test_b119_ci_run.py、test_reply_check.py 覆蓋假時鐘過預算與真實 sleep=0 反例，diff_ast_mutate.py 0 SURVIVED；不採 R4 憑證與不動 batch_sim.py／s1-registry.json。三、搬移與清冊：以 records-apply（keep 5）搬移最舊 1 則（B117-POSTB3B3-STATE-MATRIX-R1-261125）至 docs/archive/TASKBOARD-RECORDS-0020.md（看板維持 6 則）；TD-140 結案，新增開放待辦 TD-142（s1-registry 3a–3g 精細整理，期限 2026-12-04）與 TD-143（runner 第 4 關 GetSystemPowerStatus 電源列報），累計 143 項（結案 54、承接 41、開放 48），NEXT_SLICE 推向 TD-132。新增待辦：TD-142、TD-143。
````
