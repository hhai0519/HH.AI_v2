# 任務看板批次紀錄封存 0030

> 本檔由 `scripts/taskboard_archive.py records-apply` 產生，寫成後不得修改。清單與每則的 SHA-256 在 `TASKBOARD-ARCHIVE-MANIFEST.json` 的 `record_archives`，由 CHECK 29 逐位元組核對，並以 git 在封存當時 checkpoint 的 `docs/TASKBOARD.md` 逐行比對原文。
> 封存不是刪除：下列各則是封存當時 `docs/TASKBOARD.md` 批次紀錄的原文（含續行），逐字保留。
> 封存批次：B117-TD157-R1A-GUARDS-DOCKER-R1-261202；封存當時 checkpoint：`670a6c8fbdd91ac55d02a5f48145b4f3a52cf209`；看板保留數：5

## 封存紀錄

### B117-TD151-DRAFT-PRECHECK-SPEEDUP-R3-261129

- 原位置：`docs/TASKBOARD.md` 第 132 行起，共 1 行（封存前）

````text
**B-117／TD-151 draft_precheck 預查加速、前批 R1 POST-MAIN VERIFIED（D6 2/20）與 TD-121／TD-128／TD-152／TD-153 同步（2026-11-29；本批 B117-TD151-DRAFT-PRECHECK-SPEEDUP-R3-261129）**：一句話：為 draft_precheck 加入 Base 快取、隔離分組與動態逾時，並同步前批結案、固定流程與待辦清冊。一、前批 R1 POST-MAIN VERIFIED 與 D6 2/20：獨立核對前批 B117-AUD-TAKEOVER-STATE-R1-261128（main=ea21b3e6ccea557c5e3028f49b2657e8b44bddc4，parent 7203501631ec3b055dfc928f8b7c76a5d91ab4b0，12 路徑全符）candidate Run 46205091242 與 post-main Run 46208250602（run_number=593、attempt 1、verify job 141175809702 雙 Node 各 3833 passed／16 skipped＋13 passed ALL 5 GATES PASSED，gateway-windows job 141175809390 各 61 passed），audit_packet 16/17 MATCH（僅保留分支 batch/b117-aud-takeover-state-r1-261126 0eb69586 R_SIBLINGS），Executor production 48 分（2896.96s）／promotion 11 分（697.229s）全程 ac 最低 82%（未重跑第 4 關）；§13.1 過渡期權威結束，D6 推進 2/20。二、USER 2026-11-29 裁決：落地 D-D5-261128=A（延續 D5 第二意見工作方式）、D-ORDER-261129=A（TD-151 → TD-144b［＋TD-138＋TD-092＋TD-147＋TD-153］→ TD-123 方向二［納入保留分支 batch/b117-alpha1-gate-diag-r3-261122 與 batch/b117-td144a-td139-pipeline-r2-261127］→ TD-144c［TD-152］→ TD-132 → TD-097）、D-TD144C-261128=A（TD-152 限審查官預查加速、嚴禁取代完整 6 步）與 D-PROC-261129=A（2026-11-29 16:06「同意固定流程」：含程式批突變測試前先 --list 且快測置前、寫碼前先送 SPEC_TABLES 0/0、Step D 原環境＋離線 Docker Linux --cpus 2 雙環境 Base dso_verify canonical_sha256 一致且 0 SURVIVED，機械化進 TD-144b 立為 TD-153）。三、本批程式（TD-151，D-SO／E24 REQUIRED／E27 適用，SPEC_TABLES 通過第二意見短複核並依 R1 意見修正 B-1／B-2／N-1 並依 R2 完整六步修正 test_draft_precheck 別名賦值，保留 verify_all／gate4_groups／gate_runner／gate_durations 不變）：scripts/draft_precheck.py 實作 T-1..T-7（validate_base_cache_dir 安全路徑檢查、compute_base_cache_key 8 維雜湊、try_load_base_cache 驗證還原日誌、store_base_cache 原子寫入與 32 筆上限且寫入失敗只發警告、--base-cache-dir／--no-cache／--resume 檢查、resolve_gate4_mode 與 W2 隔離清除 -p scripts.gate_durations 並設 HHAI_GATE_DURATIONS_PREFIX 至 --workdir、resolve_effective_timeout 依 gate4_timings.json 計算 grouped 3600s 下限／sequential 1800s 下限／7200s 上限、_run_verify_clone 與 classify_base_candidate 嚴格驗證 .gate4-groups.json 雙標記且僅 SEQUENTIAL 退回免診斷檔），同步 dso_verify.py CONTRACT_QUALNAMES_BY_FILE、test_draft_precheck.py（補齊不依 CPU 數之 B-1／B-2 回歸測試且快測置前）與 docs/ops/q2-draft-precheck.md（補 N-1 與 D-PROC-261129=A）。四、清冊與搬移：s1-registry.json S1C-026.distinctFrom 補列 S1C-009／020／022（class A vs class C）並更新 distinctBy 與 about 26 筆（N-3）；keep 5 搬移 B117-TD136B-DSO-VERIFY-R2-261126 至 TASKBOARD-RECORDS-0024.md；結案 TD-121／128／151、追加 TD-144、新增開放 TD-152 與 TD-153（複查日 2026-12-31，累計 153 項：結案 59、承接 41、開放 53）。新增待辦：TD-151、TD-152、TD-153。
````
