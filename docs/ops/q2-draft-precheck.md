# Q2 審查官草稿預查（含 α-2 快速模式與純狀態處置）

> 本工具僅供 Auditor 使用。Q2 R3 已於 2026-10-17 通過 exact-SHA Macro 審查，α-2（`B117-ALPHA2-FAST-PRECHECK-R2-261123`）新增 `--fast` 快速預查模式（D3／TD-115）、純狀態 `focused: null` 明確不適用（TD-028）與工具指紋納入 `taskboard_archive.py`（TD-055）；β-1（`B117-BETA1-S1-REGISTRY-R2-261124`）將 `s1_registry.py` 納入工具指紋清冊並於存在 `docs/governance/s1-registry.json` 時輸出 `S1_REGISTRY_SUMMARY` 摘要提醒；β-2（`B117-BETA2-D4-CAP-S1DRAFT-R4-261124`）將 `s1_draft.py` 與 `cap_count.py` 納入工具指紋清冊並於存在 `docs/TASKBOARD.md` 與 `docs/AUDIT-LOG.md` 時輸出非阻擋 `CAP_COUNT_D6`／`CAP_COUNT_CAP2` 摘要與寫入 `CAP_COUNT_SUMMARY`；b3b3-2（`B117-G7B3B3-ROWLEN-LEDGER-R3-261125`）於存在 `docs/TODO-LEDGER.md` 與 `scripts/taskboard_archive.py` 時新增非阻擋 `TODO_LEDGER_REVIEW`（及逾期／近期到期／缺日期提示）摘要與寫入 `TODO_LEDGER_REVIEW` 欄位；`TD-134`（`B117-TD134-DIFF-AST-MUTATE-R2-261125`）將差異行確定性 AST 突變工具 `diff_ast_mutate.py` 納入 `FINGERPRINT_TOOLS`（詳見 `docs/ops/td134-diff-ast-mutate.md`）；`TD-136b`（`B117-TD136B-DSO-VERIFY-R2-261126`）將 D-SO 一鍵複核工具 `dso_verify.py` 納入 `FINGERPRINT_TOOLS`（詳見 `docs/ops/dso-verify.md`）；原始 `9191cb4` 文件逐位元組快照見 `docs/archive/RETENTION-S5-Q2-DRAFT-PRE-9191cb4.md`；本工具不得以此替代 Windows 原生驗證、GitHub CI、Macro verdict 或 canonical runner 的 MINISIM。

```text
python scripts/draft_precheck.py --warm-base-cache --source <exact-clean-full-base-clone> --base-cache-dir <outside-dir> --workdir <new-empty-disposable-directory> [--gate4-mode grouped|sequential] [--timeout <1..14400>] [--lock-wait <0..14400>]
python scripts/draft_precheck.py --fast --source <exact-clean-full-base-clone> --patch <reviewed-author.patch> --plan <exact-plan.json> --definition <canonical-definition.json> --prompt <canonical-prompt.txt> --workdir <new-empty-disposable-directory>
python scripts/draft_precheck.py --source <exact-clean-full-base-clone> --patch <reviewed-author.patch> --plan <exact-plan.json> --definition <canonical-definition.json> --prompt <canonical-prompt.txt> --workdir <new-empty-disposable-directory> [--base-cache-dir <outside-dir>] [--gate4-mode grouped|sequential] [--timeout <1..14400>]
python scripts/draft_precheck.py --source <same-base> --patch <same-patch> --plan <same-plan> --definition <same-definition> --prompt <same-prompt> --workdir <same-disposable-directory> --resume
```

## 快速模式（`--fast`，D3／TD-115）

快速模式定位為「60 秒內預檢閘」，供作者化與改版期間先篩除可預期失敗，**絕不取代**完整六步預查、D-SO 複核或 `batch_sim`／MINISIM：

- 事前防護與完整預查完全一致：單一隔離 `candclone`、`validate_author_targets`（套用前後）、`git apply --check --whitespace=error`、`lint_added_sha_labels`、`AUTHOR_SCOPE_MISMATCH` 與 `lint_python_newlines`（以唯讀 `source` 為基線）。
- 五個快速階段依序為：`generate`、`as_if`、`traceability`、`check20`、`fast_validate`；省略 `base_diff_verify_all` 與 `winemu_base_diff`。其中 `fast_validate` 在真實倉庫執行 `scripts/validate_skills.py`、共用之 `validate_focused_binding`（含 `TD-028` 純狀態與程式／workflow 必帶 `focused` 檢查）及 `pytest -p no:cacheprovider --color=no --collect-only -q` 確認每個聚焦測試檔皆收集 ≥ 1 項。
- 防替代保證：禁止 `--fast --resume`（固定失敗代碼 `FAST_RESUME_NOT_ALLOWED`）；絕不產生 `draft-result.json` 或 `draft-state.json`；僅輸出 `fast-result.json`（含 `"mode": "FAST_ONLY_NOT_FULL_PRECHECK"`、`"replaces_full_precheck": false`、`"overall": "FAST_PRECHECK_PASS"`、`"skipped_full_stages": ["base_diff_verify_all", "winemu_base_diff"]`）；標準輸出為 `FAST_PRECHECK STEP ...`、`FAST_PRECHECK PASS`／`FAST_PRECHECK FAIL <CODE>`、`FAST_RESULT_JSON_SHA256=...`、`FAST_ELAPSED_SEC=...`，絕不印出 `SIX_STEPS_PASS`。

## TD-162 Base 預熱模式（`--warm-base-cache`）與每鍵作業系統層級鎖

- **用途與不放寬契約**：於上一批 `POST-MAIN` 確認後對新 `main` 預先單獨執行隔離 `baseclone` 第 4 關（共用 `_clone_isolated_clones`、`resolve_gate4_mode`、`resolve_effective_timeout`、`_build_verify_all_env` 與 `compute_base_cache_key`）並寫入 `--base-cache-dir`；僅產出 `base-warm-result.json`（含 `mode="BASE_WARM_ONLY_NOT_PRECHECK"`、`replaces_full_precheck=false`、`overall="BASE_WARM_PASS"`），絕不建立 `draft-state.json`／`draft-result.json`／`fast-result.json`，亦絕不替代完整 6 步預查、`candclone` 比對、`batch_sim` 或 CI。嚴禁同時傳入 `--fast`、`--resume`、`--no-cache`、`--patch`、`--plan`、`--definition` 或 `--prompt`（`WARM_MODE_CONFLICT`）；未提供 `--base-cache-dir` 即 fail-closed 回 `WARM_CACHE_DIR_REQUIRED`；非零或缺乏通過標記之 Base 一律失敗（`BASE_WARM_VERIFY_FAILED`）且不寫快取。
- **每鍵 OS 層級鎖與原子替換（`M1`／`M2` 做法 A）**：每鍵鎖使用作業系統層級非阻塞鎖（Windows `msvcrt.locking`／POSIX `fcntl.flock`）鎖定 `<cache_dir>/<cache_key>.lock`（行程結束或中斷由 OS 自動釋鎖、保留 `.lock` 檔且驅逐規則 `BASE_CACHE_ENTRY_RX` 不刪 `.lock`）。**每鍵鎖僅用於去重（避免重複跑 `verify_all`），快取正確性不依賴鎖**：寫入仍依賴 `store_base_cache` 之 `mkstemp + flush + fsync + os.replace`（遇 `PermissionError` 最多重試 5 次×50ms，`S2`）與 `try_load_base_cache` 嚴格重驗。預設等待上限 `--lock-wait`：預熱預設 `0`（遇活鎖立即停報 `BASE_CACHE_LOCKED`），正式 6 步預設 `min(effective_timeout, 1800)`；等候期間若持有者完成寫入則直接命中（`WAITED_CACHE_HIT`），逾時未取得則正式預查退回本機跑 `baseclone`、不呼叫 `store_base_cache` 並輸出 `BASE_CACHE_WARNING=BASE_CACHE_LOCK_BUSY waited_sec=...`（`S4`）。
- **同直譯器／同參數、Windows 磁碟機正規化與 `runtime_env` 差異診斷（`S3`／`TD-172`／`C3`）**：`compute_base_cache_key` 納入經 `_normalize_python_executable`（只對 Windows `^[a-z]:` 字首正規化大寫，絕不呼叫 `Path.resolve()`，確保不存在路徑與跨 Python 版本皆確定同鍵）正規化之 `python_executable`、環境變數、`gate4_mode`、`effective_timeout` 等欄位；任一項不符一律判 MISS 並輸出 `BASE_CACHE_MISS_REASON=...`。`_run_or_load_base_verify` 寫入快取 payload 時一併保存嚴格白名單 `runtime_env_summary`（僅含 `RUNTIME_ENV_SAFE_DIFF_KEYS` 共 `9` 鍵：`os`、`sys_platform`、`python_version`、`python_executable`、`git_version`、`node_version`、`encoding_env`、`env_vars`、`clone_git_config`，絕不含機敏字元）；當 MISS 原因含 `runtime_env` 時由 `_diagnose_runtime_env_diffs` 與 `_format_runtime_env_diff_lines` 印出 `BASE_CACHE_RUNTIME_ENV_DIFF key=<subkey> cached=<val> current=<val>`；遇 `NO_MATCHING_BASE_TREE` 時另印非阻擋 `BASE_CACHE_HINT=NO_WARM_CACHE_FOR_BASE_TREE`。

## 完整六步預查

本命令六步依序為 canonical fingerprint／execution-record generate、as-if check_consistency（現行 32 項 CHECK，含 CHECK 28 受保護歷史守衛、CHECK 29 任務看板封存守衛、CHECK 30 任務看板指標單行守衛、CHECK 31 S1 根因登記檔守衛、CHECK 32 任務看板列長守衛）＋record verify、完整 Base 和候選 verify_all 同環境比對、rule traceability --check、重用 CHECK20 欄數邏輯（含唯一歷史列例外）。 `base_diff_verify_all` 緊接著跑完整 `verify_all`，故不再重複執行受影響測試（`NB5`）：傳入 `--affected-receipt` 時嚴格核對 `base_oid`／`author_tree_oid`／`author_paths` 與 `PASS` 狀態後沿用（`REUSED_RECEIPT`），未傳入則直接標記 `COVERED_BY_FULL_VERIFY_ALL`；第六步 `winemu_base_diff` 沿用 `gate4_groups.plan_groups` 先單獨執行 `SEQUENTIAL_FILES` 再最多 4 組並行並嚴格合併 JUnit（`B4`），於 `CANDIDATE` 通過且零錯誤時產出 `winemu-candidate-receipt.json` 供 `batch_sim.py production --winemu-receipt` 沿用（`Q2` 方案 A，跳過時印 `BATCH_SIM FOCUSED_REUSED_RECEIPT`，絕不印 `STEP_PASS`）。任何階段結束才將結果、日誌雜湊與 candidate diff SHA 儲存於 workdir，必要輸出 `draft-result.json` 及獨立的 SHA256 欄位；失敗時不會跳過當前失敗階段。第六步 `winemu_base_diff`：在隔離 Base／候選 clone 使用同一份 canonical focused 定義（B-123b-lite 起必含 `-rs`，變更的 `scripts/tests/*.py` 均要列入）及 Windows Git profile／`sim_windows_emulation`，藉由可解析的 JUnit XML 取得失敗及錯誤 node ID；只容許候選失敗集合減去 Base 失敗集合為空。純狀態／文件批採用 Fail-Closed 白名單：僅當 `allowed_paths` 全部位於 `docs/` 之下且副檔名為 `.md`、`.json` 或 `.txt`（`PURE_STATE_PREFIX='docs/'`、`PURE_STATE_SUFFIXES=('.md', '.json', '.txt')`），並設 `canonical_focused` 為 `null` 時，明示回傳 `NOT_APPLICABLE_NO_FOCUSED` 且 `STAGE6=NOT_APPLICABLE`，不對 Base／候選呼叫 `winemu_collect`；任何白名單外路徑卻為 `focused: null` 一律以 `WINEMU_FOCUSED_REQUIRED_FOR_CODE` 拒絕（TD-028）。每端 rc=0 必須 XML tests>0 且 failures+errors=0；rc=1 必須 failures+errors>=1 且每項有唯一 ID，其他 rc fail-closed。Base 僅剔除 Base 不存在、但在候選 definition／plan／prompt 三方證明為新增的測試路徑；只剩合法新增測試時標 `AUTHORIZED_EMPTY_NEW_FILES_ONLY`，不對空 Base 呼叫 pytest；候選每一份本批變更測試檔必須至少實際執行一項。測試輸出附 `EMULATION_SCOPE`，目前不模擬 `os.name`、`os.symlink`、`os.mkfifo`，不可代替 Windows native D-10。測試新增或變更的 Python 文字寫入先經差異行 AST newline lint；`os.open` 為 fd API 不判 text mode、`io.open`／builtins `open` mode 在第二參數，Path.open 在第一參數。

非 production 的合成測試 fixture 若合法略過第六步，結果 JSON 必須標示 `STAGE6=SYNTHETIC`，不得拿它宣稱真正的六步 Windows 模擬已通過。

完成本命令後仍需另外使用 canonical `batch_sim.py production` 或 runner MINISIM 驗證 stage／commit／postcommit；兩者不互相替代。

續跑重用條件：Base 完整 Git commit、原作者 patch SHA256、plan SHA256、工具組 SHA256（`FINGERPRINT_TOOLS`，含 `taskboard_archive.py`、`s1_registry.py`、`s1_draft.py`、`cap_count.py`、`diff_ast_mutate.py` 與 `dso_verify.py`）、OS／Python／Git／Node／路徑長度／UID 指紋、候選 Git diff、生成檔 SHA、已完成階段日誌 SHA **全部相同**。任一不同，立即 `RESUME_*` STOP，不沿用舊結果；使用新空工作目錄重跑。未完成階段從頭執行，不偽稱已完成。

Gate 4 非零只有在 Base 和候選返回碼一致、失敗 gate 類別完全相同、候選未新增 test failure ID 且 Base 本來存在明確失敗 ID 才標 `BASE_EQUIVALENT_NONZERO`，**不是 verify_all PASS**。無法辨識失敗 ID、測試逾時／啟動失敗（124/125/127）、非 pytest 閘門失敗、無完整 ALL 5 GATES PASSED 標記、工具或依賴漂移一律停機。只有 unit_tests 或 webapp_tests 的單一 pytest 閘門且具有真實 node ID 時才可比對等價；多閘門無法逐一歸屬者亦拒絕。

E24 規則衍生依賴：`impact_scan --query q:path:.agents/rules/one.md` 若該檔被 Git 追蹤，必定把 `docs/generated/rule-traceability.md` 列為衍生依賴（matched lines [0] 表示 derived edge，而非真實文字行號）。在 allowed scope 及 E24 dispositions 裡漏列此生成物會 fail-closed。

SHA 格式 lint：只掃作者 patch **新增的四份狀態文件行**；`SHA256` 等明確 label 之 token 必須 64 hex，`main=`、`BASE_OID=` 等 Git OID 欄位必須 40 hex。舊歷史不可追溯列不改寫，不以全庫歷史例子濫報。負例包含 62 碼的 Jules bundle SHA。此規則並非獨立攔截所有自由文體 SHA 的全域檢查，後續可依 E27 建議擴充。新增狀態列不得縮寫 SHA；標示 SHA-256 的數值須 64 hex、Git OID 須 40 hex，支援半形／全形冒號、空白及引號或反引號。

隔離限制：只接受本機 full、clean Base clone，不接收遠端 URL；不在來源工作樹寫入、不 commit、不 push、不刪遠端 ref。此工具不具 OS 層網路或沙箱權限隔離；執行的 repo tests 需視為受信任的 reviewed code。日誌可能含測試機敏輸出，不直接刊載原始 stdout 到聊天；附件應先遵守 secret-output safety。

待辦清冊複查提醒（G7-b3b3-2 / TD-107）：當 `docs/TODO-LEDGER.md` 與 `scripts/taskboard_archive.py` 存在時，`draft_precheck.py`（含 `--fast` 與完整六步）於最後一併呼叫唯讀 `ledger-review --json`，摘要輸出非阻擋之 `TODO_LEDGER_REVIEW as_of=... open=... overdue=... due_soon=... missing=...` 及 `TODO_LEDGER_OVERDUE`／`TODO_LEDGER_DUE_SOON`／`TODO_LEDGER_MISSING_DATE` 列，提醒作者或審查官於當批處置逾期或即將到期之開放待辦；此摘要絕不阻塞預查 PASS 或 CI。

## 送件與預查順序（P0 流程與規格前置，2026-11-25 起適用）

依 USER 2026-11-25 澄清之目標導向準則（降低審查官額度、機械化推進、不放寬驗收）與第二意見宏觀建議（P0 第 1、2 點），自 2026-11-25 起適用下列流程規定：

1. **預查順序改為「快→複核→完整」與 `S1` Docker 突變前置（`P0 第 1 點`＋`M-261207-1546-SO-1`）**：審查官作者化後先執行 `scripts/draft_precheck.py --fast`、相關測試與非 root 離線 Docker `scripts/diff_ast_mutate.py`（`--user 1000:1000 -e PYTHONPYCACHEPREFIX=/tmp/pyc -e HOME=/tmp --network=none --cpus=2`），確認 `0` 存活／`0` 逾時後才進行 `audit_packet --preissue`、`ablate`、`batch_sim`、`dso-pack` 與雙環境完整 Base `dso_verify.py`（詳見 `docs/ops/td134-diff-ast-mutate.md`）；交付 Executor 前仍嚴格執行完整六步預查（`SIX_STEPS_PASS`），不放寬任何驗收；`docs/refactor-backlog.md` §5.3 第 21 項之條件式交付維持「SO 0/0 → 審查官完整 6 步 PASS → 交付」。
2. **驗證器類批作者化前先送規格表 `SPEC_TABLES`（P0 第 2 點）**：凡涉及驗證器規則、狀態轉移或結構拆解之批次，作者化寫程式前先送決策表／狀態轉移表（`SPEC_TABLES`）給第二意見做一次短複核，確認無設計層缺口後才寫程式；若修改狀態轉移規則，須依 `TD-133` 於當批檢附規格表與確定性 `itertools` 窮舉測試。
3. **改版閉環複核與使用者最終裁量權（USER 常設決定，2026-11-25；純寫狀態批預設規則 2026-11-26／2026-11-27）**：因執行前複核發現而換新 `TASK_ID` 改版重送（R2 以上）時，後續複核聚焦前輪發現之閉環驗證與回歸檢核，避免無止境新開討論輪次；且是否啟用第二意見或閉環複核，USER 保留最終裁量權（D-SO 任何情況下皆不成為不可取消之強制關卡；純寫狀態批預設不送第二意見，USER 亦可明示任一批不啟用並改以審查官獨立自核加完整六步預查定稿，並於交付固定五欄與狀態紀錄註明）。
4. **審查官作業效率工作方式（A1／A2／A3，USER 決定 2026-11-26；不放寬驗收）**：
   - **A1 輸出形式矩陣並行**：第三步四環境矩陣改為同時執行，每個 `pytest` 行程指定獨立 `--basetemp`；僅於並行執行才出現之失敗，該輪改回依序執行並將競爭情形登錄待辦。
   - **A2 試錯成本排序與快慢分離**：作者化試錯依成本遞增排列並失敗即停（語法／lint → `prompt_builder` → `--fast` → 只跑本批變更測試檔 `-x` → 矩陣 → 自我突變 → `batch_sim`）；`--sw`／`--lf` 僅用於試錯階段並指定獨立暫存快取目錄，正式交付證據仍以 `-p no:cacheprovider` 完整重跑，且交付包與提示詞內之證據命令不得含 `--sw`／`--lf`。
   - **A3 主控台精簡與日誌落盤**：長任務僅輸出簡短進度／結果摘要行，完整細節寫入檔案並納入證據包雜湊核對。
5. **含程式批次三項固定流程（USER 常設決定，2026-11-29，D-PROC-261129=A）**：
   - **突變測試前先列清單**：執行 `diff_ast_mutate.py` 或 `dso_verify.py` 前，先以相同 `--max-mutants` 與 `--qualname` 範圍執行 `--list` 確認突變總數與涵蓋質名再跑全量；新增的快速單元測試固定置於慢速整合測試之前，以配合 `-x` 快速擊殺突變。
   - **先送規格短複核再寫程式**：凡含程式或規格調整之批次，寫程式前先送 `SPEC_TABLES` 短複核並取得 `0/0`（前輪複核已明確界定修復範圍之閉環 R2+ 修正批得依上輪清單免重送）。
   - **Step D 雙環境 `canonical_sha256` 一致性**：交付 D-SO 前，Base `scripts/dso_verify.py` 須在本機原環境與離線 Docker Linux 2-CPU（`--network=none --cpus=2 --cpuset-cpus=0,1 -e PYTHON_CPU_COUNT=2` 等效 2 核心環境）各執行一次，兩份 `canonical_sha256` 必須完全一致且 `0 SURVIVED` 始得送件。

## TD-151 預查加速契約（Base `verify_all` 快取、隔離分組第 4 關與動態逾時）

- **Base `verify_all` 外置選用快取（`--base-cache-dir`／`--no-cache`）**：預設關閉；啟用時以 `validate_base_cache_dir` 嚴格禁止符號連結、非目錄、`.git` 目錄以及與 `--source`、`--workdir` 或含 `authors.json`／`author.patch` 之套件目錄重疊（`realpath`＋`normcase`＋`commonpath` 失敗即阻斷 `BASE_CACHE_UNSAFE_PATH`）。快取鍵依 Unified Cache Contract v1（`schema_version=1`、`cache_kind="base_verify_all"`）綁定 `base_oid`、`base_tree_oid`、執行中之 `draft_precheck.py` 與同目錄 `bounded_process.py` LF SHA-256、lockfiles（`uv.lock`／`pyproject.toml`／`requirements.txt`／`.nvmrc`／`.node-lts-version`）、`importlib.metadata` 套件清單、`runtime_env`（OS／Python／Git／Node／編碼環境／環境變數與 `has_TEMP`/`has_TMP`/`has_TMPDIR`／`clone_git_config`）及 `gate4_mode`／`gate4_groups_n`／`effective_timeout_sec`；快取鍵不含 UTC／本機日期（若 `verify_all` 含依當天日期判斷之檢查，跨日舊快取僅可能導致 Base PASS／Candidate FAIL 之安全方向誤判失敗，絕不誤放行，遇此情況加 `--no-cache` 重跑即可）。僅在 `baseclone` 通過（`rc==0`、`ALL 5 GATES PASSED`、無失敗閘門與節點、分組模式具群組通過標記）時以 `mkstemp`＋`flush`＋`os.fsync`＋`os.replace` 原子寫入並維持最多 32 筆（上限 32 MiB／解碼日誌 16 MiB），絕不快取 `candclone` 或非零 Base；讀取驗證任一失敗靜默回退重跑，寫入／驅逐失敗僅印 `BASE_CACHE_WARNING=...` 不中斷預查。命中時將驗證後之完整 Base 日誌寫回 `base_diff_verify_all-baseclone.log`，完整相容 `--resume`（續跑並核對 `GATE4_MODE` 一致）。
- **與 CI 隔離之分組平行第 4 關（`--gate4-mode grouped|sequential`）**：非 CI 環境依 `gate4_groups.group_count(cpu_count)` 自動選擇（`>=2` 採 `grouped`，否則 `sequential`）；CI／`GITHUB_ACTIONS` 下強制 `sequential` 並禁止 `--gate4-mode grouped`（`GATE4_MODE_FORBIDDEN_IN_CI`）。執行 `verify_all.py` 前自子行程環境移除 `HHAI_BATCH_SIM_ROOT`、`HHAI_GATE_DURATIONS_PREFIX` 與 `PYTEST_ADDOPTS` 之 `-p scripts.gate_durations`，分組模式改將 `HHAI_GATE_DURATIONS_PREFIX` 指向 `--workdir` 內，避免污染任何 W2 執行器期間記錄；分組綠燈須同時具備 stdout 之 `GATE4_GROUPS_RESULT status=PASS` 與磁碟診斷檔 `base_diff_verify_all-<clone>.gate4.gate4-groups.json`（`status=PASS`），唯有 stdout 明示 `GATE4_GROUPS mode=SEQUENTIAL reason=...` 退回循序時才允許免附診斷檔，其餘分組通過若缺診斷檔或內容非 `status=PASS` 一律以 `VERIFY_GATE4_GROUPED_MARKER_MISSING` 失敗。
- **動態逾時預算（`--timeout 1..14400`）**：未指定 `--timeout` 時，依據 `scripts/gate4_timings.json` 計算預期總時長並乘以 `2.5`、夾於 `[floor, 7200]`（`grouped` 下限 `3600`、`sequential` 下限 `1800`；無表或 `--fast` 回退 `3600`／`1800`）；顯式 `--timeout` 須為 `1..14400` 整數（非布林），否則 `INVALID_TIMEOUT`。`draft-state.json`、`draft-result.json`（及 `--fast` 之 `fast-result.json`）與標準輸出皆固定記錄 `EFFECTIVE_TIMEOUT_SEC`、`TIMEOUT_SOURCE`、`GATE4_MODE` 與 `BASE_CACHE` 狀態。

後續待辦（E27 N2–N6，NON_BLOCKING／NOT IMPLEMENTED）：N2 E24 衍生來源直接取用 `generate_rule_traceability.SCAN_SCOPE_PATTERNS`；N3 workdir 排他鎖；N4 環境指紋加 pytest／套件版本；N5 canonical MINISIM 可選 `--minisim` 階段；N6 CHECK20 `_c20_column_failures` 公開穩定 API。以上不得在本批報作已完成。


## TD-156 負例邊界固定檢核清單（`SPEC_TABLES` 送審必核八項；`B117-TD156-TD158-RUNREPORT-GATE-R1-261211` 落地）

凡驗證器類批次於作者化前送審之 `SPEC_TABLES`，固定逐項核對下列八項負例邊界，並於規格表逐項寫明「適用或不適用＋理由」與對應負例測試名稱，以減少 D-SO 往返與 W2 首次踩雷。本清單為單一權威；`TD-158` 之 `scripts/run_report_gate.py` 測試（`scripts/tests/test_td158_run_report.py`）為首次逐項落地範例。

1. **環境變數隔離**：子行程與工具輸出須在 `FORCE_COLOR`／`PY_COLORS`／`CLICOLOR_FORCE`／`CI` 被污染下仍穩定（斷言輸出不含 ANSI 跳脫字元），且不得依賴預設 `TEMP`／`TMP`（必要時以專屬短 ASCII 路徑隔離）。
2. **Windows 短路徑與長路徑**：涉及路徑長度之規則須含 8.3 短路徑與超長路徑兩類負例，並確認不以 `Path.resolve()` 改寫使用者輸入。
3. **CRLF 與 BOM**：被解析的文字檔須含 CRLF、UTF-8 BOM、無效 UTF-8 三類負例，且各自回固定錯誤碼；寫檔一律明確指定換行（`newline="\n"` 或位元組寫入）。
4. **非 ASCII**：路徑、檔名與內容須含中文目錄名稱等非 ASCII 負例，確認讀寫與比對不因編碼而誤判。
5. **逾時與子行程輸出完整性**：呼叫子行程須有逾時；失敗時 `stdout`／`stderr` 須完整保留供斷言（斷言失敗訊息不得被截斷，退出碼斷言使用 `assert_child_returncode`，禁止裸 `returncode` 斷言）。
6. **浮點計時斷言改用區間**：計時類斷言一律使用區間（例如 `0.0 <= waited_sec < poll_sec`），不得精確比較 `== 0.0`；時間邊界另須含 `-1`、`0`、閾值前一秒、閾值、閾值後一秒（本批：`5399`／`5400`／`7200`／`7201` 秒）。
7. **原始日誌素材須擬真**：以原始日誌為輸入之解析器，測試素材須含真實 ISO 時間戳與 Windows 帶引號 git 路徑，不得僅用簡化字串。
8. **必要 API 欄位禁設預設值**：驗證器之必要欄位（例如收件時間）不得設預設值而默默放行；缺漏或格式錯誤一律 fail-closed 並回固定錯誤碼。
