# 審查官管線統一 CLI 規格與操作手冊（`scripts/aud_pipeline.py`）

- 版本：`TOOL_VERSION="1.0.0"`、`SCHEMA_VERSION=1`（`TD-144b`＋`TD-138`＋`TD-092`＋`TD-147`＋`TD-150`＋`TD-153`＋`TD-127`＋`TD-157 R1a/R1b/R2a/R2b`＋`TD-031`＋`D5/TD-037`＋`TD-172 T2c`＋`TD-177a`＋`TD-177b`＋`TD-180a`＋`TD-195`）
- 權威約束：對 `--repo` 嚴格唯讀；全部子行程一律透過 `scripts/bounded_process.py::run_bounded` 執行（禁止裸用 `subprocess.run`/`Popen`、`os.chdir`，亦絕不讀取或引用 `KILL_TREE_SIGNALLED`）。

---

## 一、十個子命令與核心契約

### 1. `preflight-lint`
- **最小成本優先（R2）**：依序先跑秒級唯讀與 AST 檢查，再進隔離複本狀態閘門：
  1. `ensure_safe_temp_dir`（`TD-157 R2a`）：統一取代四個子命令／守衛中的暫存建立前檢查，嚴格依序通過 C0 控制字元檢核（`TEMP_INVALID_CHARS`）、`validate_temp_dir_max_path`（純 ASCII、絕對路徑、依 pytest 9.1.1 `MAXVAL = 30` 取 `<max_node>=30` 滿足三層巢狀 `<= 240`，涵蓋 `TEMP=12` 回歸）、`validate_external_dir`（禁一般檔案、symlink／`0x400` reparse、落於 `--repo` 內）與解析後真實路徑二次 `MAX_PATH` 檢核，全過後始 `mkdir(parents=True, exist_ok=True)`（`OSError` 轉 exit `2` `TEMP_DIR_CREATE_FAILED`），並於建夾後複檢一次 `_has_reparse_or_symlink_ancestor`（`N1`）；拒絕路徑保證不建立任何目錄。
  2. `lint_file_hygiene`：檢查 UTF-8 無 BOM、純 LF、無新增或 ESC C0 控制字元（以「含非 ESC C0 行內容多重集合」比對 Base 基準以容許受保護歷史既有非 ESC 原樣保留，對任何 ESC `\x1b` 及任何新增或搬移 C0 fail-closed 並回報新位置）、`TASKBOARD` 單行日期與 40/64-hex 格式，及副檔名限定 Tab 規則（`.md`/`.json`/`.yml`/`.yaml`/`.toml` 全禁 Tab；`.py` 縮排及非字串註解禁 Tab；`.tsv`/`Makefile`/`*.mk`/二進位檔與 `--tab-allowlist` 排除）。未指定 `--patch`／`--files` 時 `git status --porcelain=v1 --untracked-files=all -z` 展開未追蹤資料夾內檔案並正確略過 rename/copy 兩段原路徑。
  3. **靜態 AST 守衛前置預檢**：透過 `bounded_process.run_bounded` 執行 `python -m pytest -q -p no:cacheprovider scripts/tests/test_gate_runner.py -k "deadline_guard or encoded"`（涵蓋 `test_gate_runner.py::_tree_signal_timeout_violations` 與 `_ENCODED_WRAPPERS` 規則，預設逾時 `30s`），攔截 `launcher_alias` / `launcher_alias_assign` 等違規，命中即 fail-closed 回 exit `1`（`AST_GUARD_VIOLATION`）。
  4. **共用 `--fast` 狀態閘門（B-3／N-5）**：提供 `--patch`／`--plan`／`--definition`／`--prompt` 時，直接在隔離複本執行 `scripts/draft_precheck.py --fast`（`execute_fast`／`fast_validate_stage`），絕不另造重複檢查腳本。
- 支援 `--cache-dir`（`TD-150` opt-in），快取鍵強制納入套用補丁後整棵樹 OID `tested_tree_oid`（`B-M3`）。

### 2. `env-matrix`
支援四種模式：
- **本機模式隔離執行與環境清除（`TD-157 R2b`：`N4`＋`M2`＋`S1`＋`S2`＋`S5`）**：
  - 傳入 `--patch <p>` 時，`_prepare_local_env_matrix_exec_dir` 與 `compute_tested_tree_oid` 共用同一個隔離 clone（`hhai-emx-XXXXXXXX\c`，`S5` 將 `max_rel_len` 預算擴為 `146`），依序切離 `base_oid`、套用 `--patch`（失敗 exit `2` `PATCH_APPLY_FAILED`）、計算 `write-tree` 並於同一份 `work_clone` 上執行 `output-form`、Win `min-env` 或原生 Linux `min-env`（`isolated_clone=True`、`exec_tree_oid`），全程零改動 `--repo`。
  - 未傳 `--patch` 時采純唯讀檢查（`S2`）：驗證 `rev-parse HEAD^{tree} == base_oid^{tree}` 且 `git --no-optional-locks status --porcelain=v1 --untracked-files=all` 為空（不符即於執行 pytest 前 exit `1` `ENV_MATRIX_TREE_MISMATCH`），絕不寫入 `repo/.git/index` 或 `objects`。
  - 本機三種模式（`output-form`、Win `min-env`、Linux 原生 `min-env`）執行 pytest 前，一律透過 `_scrub_local_pytest_env` 移除 `ABLATE_SCRUB_ENV_KEYS`（含 `PYTHONPATH` 與 `PYTEST_ADDOPTS`）（`M2`）。
- `--mode min-env`：
  - Linux 嚴格 `env -i` 白名單：僅保留 `PATH`、`HOME`、`LANG=C.UTF-8`、`CI=true`、`GITHUB_ACTIONS=true` 與 `PYTHONDONTWRITEBYTECODE=1`（防止無 `--patch` 唯讀檢查於 `--repo` 寫入 `__pycache__/*.pyc`，同時絕不設定 `LC_ALL`、`PYTHONUTF8`、`PYTHONIOENCODING`、`TEMP`、`TMP`、`TMPDIR`）。
  - Windows 原生環境另記於獨立 `windows_analogue` 欄（移除 `TEMP`/`TMP`/`TMPDIR`/`USERPROFILE`/`APPDATA`/`LOCALAPPDATA`/`HOMEDRIVE`/`HOMEPATH`），絕不冒充 Linux。
  - **非靜默 `NOT_RUN_PLATFORM`（B-M2）**：非 Linux 無可用 Docker 時**預設回 exit `1`（`CHECK_FAIL`）**；僅當明確傳入 `--allow-not-run-platform` 且未傳 `--require-linux` 時回 exit `0`（`overall_status="NOT_RUN_PLATFORM"`）。D-SO 流程固定帶 `--require-linux`。
- `--mode docker-linux`（**B-M1／N-2／Q1／TD-177a Option A**）：
  - `--docker-image` 強制經 `validate_docker_image_ref` 驗證，同時接受 registry digest 釘選（`<name>@sha256:<64-hex>`，靜態回報 `repo_digest` 且 `image_id=None`，實際執行時再以 `docker image inspect` 補齊 `image_id`）或離線本機精確 image ID（`sha256:<64-hex>`，`image_id=ref`），拒絕可變 tag（exit `2`）。報告記錄 `docker_image_digest`（`repo_digest` 與 `image_id`）。
  - **嚴禁掛載 Windows 工作區**：主機先對乾淨/套補丁樹以 `git archive --format=tar` 打包為 `/work_in/work.tar`（`Option A` 只讀 bind `/work_in`），送入 `--network=none` 容器（`--cpus=2 --cpuset-cpus=0,1 -e PYTHON_CPU_COUNT=2`），於容器內 `/tmp/work` 展開並以 `git init -q && git config core.autocrlf false && git add -A && git write-tree` 驗證容器 `tested_tree_oid` 與主機 `tested_tree_oid` **逐字一致**（證明零 CRLF 漂移）。
  - 支援 `--prepare-deps-volume`＋`--deps-volume`＋`--uv-lock` 兩階段鎖定依賴機制並核對 `uv_lock_sha256`。
  - **Option A 唯讀根與無 `docker cp`（`TD-177a`/`TD-177b`）**：`_docker_run_isolated` 委派 `scripts/docker_verify.py::run_isolated_container` 統一生命週期：於共用主機重型鎖 `host_heavy_lock` 下依序執行 `C4(a)` `check_host_executor_busy` → `wait_docker_ready` → `verify_image_id` → `C1` 先清掃（`sweep_stale_bench_containers`，僅限 `hhai.bench=1`）後判忙（`check_busy_bench_containers`）→ `#3` 時鐘偏移 `<= 5.0s` → `--read-only`＋雙非軟連結 bind（`/work_in:readonly` 與 `/work_out`）＋雙 `tmpfs`（`/tmp` 1536m 與 `/home/tester` 128m）、容器內 `timeout -k 30`＋`/work_out/_probe_metrics.json` 探針及先 `docker rm -f` 與 `OBS #1` 清理 `run_dir` 再釋放鎖，完全棄用 `docker cp` 寫入／讀回並支援 `--docker-artifact-json-out <path>` 取回 `/work_out/env_matrix_result.json`。
- `--mode docker-verify-all`（`TD-177b` / Slip `#10` ＋ `R2`；`TD-180a` `N1`/`N2`/`C2`/`R3(a)` 強化）：
  - 以 `--verify-mode {sequential,grouped}`（預設 `sequential`）與 `--node-track {nvmrc,lts,both}`（預設 `both`）執行完整 `scripts/verify_all.py`；預設讀取 `--image-manifest`（`scripts/verify-runner-image-manifest.json`）與 `cpus=4`，`--tests` 於此模式為選用。
  - **`N1` ＋ `R3(a)` `audited-*` 標籤強制納入與交叉比對**：打包 `/work_in/repo.bundle` 前列出 `git tag -l "audited-*"`；若數量為 `0` 一律 fail-closed 回 `DOCKER_VERIFY_ALL_NO_AUDITED_TAGS`；不採 `--tags` 全量導入（避免帶入無關標籤），只將 `refs/tags/<audited-*>` 隨 `HEAD`、`refs/heads/main` 納入 bundle。容器內記錄 `container_audited_tag_count` 與各 Node 軸 `CHECK 18` 解析欄 `check18_audited_tag_count`（識別 `audited-* tag 共 N 個` 與 `repo 中無 audited-* tag`），由 `validate_verify_all_result` 強制核對與主機 `expected_audited_tag_count` 全等（不符回 exit `1` `DOCKER_VERIFY_ALL_TAG_MISMATCH`）。
  - **`N2` ＋ `C2` 未摺疊 nodeid 跳過追蹤**：每個 Node 軸（`.nvmrc` 與 `.node-lts-version`）於 `sequential`（`CI=true`）與 `grouped`（設 `HHAI_REPORT_SKIPPED=1`）皆觸發 `scripts/verify_all.py` 為標準 `unit_tests` 附加 `SKIP_REPORT_ARGS = ("-rfEs", "--no-fold-skipped")`（`webapp_tests`、`collect-only` 與一般本機執行維持原命令），強制列出每筆 `SKIPPED <nodeid> - <reason>`；軸間清空 `/tmp/bt`、`/tmp/g4dur*`、`/tmp/hhai-gate4-*`、`/tmp/pyc`，寫出 `pytest_summary`、`skipped_entries`（Sorted Dict `<nodeid> -> count`）與 `skipped_entries_count`。
- `--mode output-form`：
  - 分別在 `CLEAN`、`CI=true`、`FORCE_COLOR=1`、`PY_COLORS=1` 下以獨立 `--basetemp` 執行測試。預設平行執行，若出現非逾時失敗則依序重跑並記錄雙結果（皆通過時回 exit `0`、`overall_status="PASS_WITH_PARALLEL_INTERFERENCE"` 且禁止寫入快取）。

### 3. `dso-pack`
- **`TD-157 R2a/R2b` `dso_stage` 自動收集（`collect_dso_stage`／`--collect-from-pb-out`）**：可搭配 `--plan`、`--definition`、`--patch`、選用 `--e24-discover` 與可重複 `--evidence-file` 自動組裝乾淨暫存目錄；嚴格只接受「不存在或空的」`--stage-dir`（否則 exit `2` `STAGE_DIR_NOT_EMPTY`，杜絕前批 `evidence/` 或 `authors/` 殘留混入新包）；交叉驗證 `plan.json`、`definition.json`、`pb_out` 提示詞與 CLI `task_id`/`base_oid` 一致；將 `prompt_builder` 扁平 `authors.json` 轉為 `dso_verify` 結構化 `authors.json` 並對 `authored/` 每檔實算原始 SHA-256（不符 exit `1` `STAGE_AUTHOR_SHA_MISMATCH`）；當 `e24=true` 卻缺 `e24_discover.json` 時回 exit `2` `STAGE_E24_DISCOVER_MISSING`。`dso_stage_collect` 步驟以模組層級時鐘（`_STAGE_COLLECT_MONOTONIC`／`stage_collect_monotonic`，`N2`＋`S7`）實測 `elapsed_sec`（不再硬編碼 `0.0`）。
- **`TD-153`（3）`SPEC_TABLES` 門檻（`check_spec_review_gate`）**：當變更檔案或補丁觸及 `scripts/` 且未帶 `--closed-loop-exempt <reason>` 時，強制要求 `--spec-review-ref`（`M-YYMMDD-HHMM-...`）與 `--spec-file-sha256`（64-hex），缺者回 exit `1`（`MISSING_SPEC_REVIEW_GATE`）。
- **`TD-153`（1）＋`TD-157 (4)` 突變前檢核**：執行 `check_test_order_fast_first`（以 `name.lower().split("_")` 依底線區段精準比對 `FAST_NAME_HINTS`／`SLOW_NAME_HINTS`，避免 `junit`/`breakfast`/`helpful` 子字串誤判，同時保留 `fast_names` 覆寫）確保快速單元測試位於慢速整合測試之前，並在需要時先以相同 `--max-mutants`／`--qualname` 執行 Base `diff_ast_mutate.py --list`，寫入 `mutant_list_count`。
- **`TD-157 (7)` ＋ `TD-177b` `NB #2` `--test-map` 基準時間守衛（預設 `120.0s`）與入包**：傳入 `--test-map <json>` 時無任何繞過旗標，直接複用 `diff_ast_mutate.load_test_map`／`resolve_tests_for_file` 檢查變動非測試 `.py` 覆蓋（缺映射立即回 exit `1` `TEST_MAP_UNMAPPED`）；於隔離複本執行基準計時守衛（逾時 `3` `TEST_MAP_BASELINE_TIMEOUT`、失敗 `1` `TEST_MAP_BASELINE_FAILED`、超時 `1` `TEST_MAP_BASELINE_EXCEEDED`）；通過後自動將 `--test-map` 原位元組寫入 `<stage_dir>/evidence/mutate_test_map.json`（若與既有檔案衝突則 fail-closed 回 exit `2` `TEST_MAP_CONFLICT`），同步納入 `EVIDENCE_MANIFEST.json`、`SHA256SUMS.txt` 與 `test_map_baseline_guard`。
- **`TD-127` 雙環境矩陣核對**：檢查 `--base-matrix-json` 與 `--cand-matrix-json`；若任一為 `NOT_RUN_PLATFORM` 且允許免除時，強制於 `EVIDENCE_MANIFEST.json` 寫入 `linux_evidence="PENDING_SO"`；若未帶 `--allow-not-run-platform` 則回 exit `1`。
- **`D5／TD-037`＋`TD-176`＋`TD-177a` `d5_provenance`、`VERIFIER_TOOLS` 機械閉包與 `d5_eligibility`（`C1`＋`C5`＋`S3`）**：`VERIFIER_TOOLS` 由 `compute_verifier_tools` 以 `VERIFIER_TOOL_ROOTS`（7 支）與 `draft_precheck.FINGERPRINT_TOOLS` 之現有 `scripts/*.py` 工具為種子，透過 `_collect_verifier_deps` 對閉包 BFS 拜訪到之每支 `scripts/*.py` 同時解析 AST `Import`/`ImportFrom`、`^scripts/[A-Za-z0-9_]+\.py$` 與裸 `<name>.py` 字串常值引用（`include_string_refs=True`），外加 `ast.Div` 子行程路徑（全閉包隨 `scripts/docker_verify.py` 納入為 `46/54` 支），並由 `check_verifier_tools_closure` 強制驗證 `{f"scripts/{x}" for x in draft_precheck.FINGERPRINT_TOOLS} <= compute_verifier_tools(repo_root)`；因閉包涵蓋約 46/54 支，幾乎所有修改 `scripts/` 之批次依保守設計皆不符 D5 抽驗資格而採完整 D-SO 重跑。`runs[]` 每筆附 `tool`/`tool_version`/`result`，頂層寫入 `d5_provenance`（含 `command`/`tool`/`tool_version`/`tool_sha256`/`input_shas`/`output_sha256 == _canonical_sha256(files)`/`result`）與 `d5_eligibility`（路徑先經 `_normalize_repo_relpath` 正規化；任中 `TOUCHES_VERIFIER_TOOL`、`RUNNER_UPDATE`、`LINUX_EVIDENCE_NOT_VERIFIED` 或 `SPEC_REVIEW_NOT_VERIFIED`［允許 `VERIFIED`/`EXEMPT`/`NOT_APPLICABLE`］即 `eligible=false`，並標註 `so_cadence_check="SO_RESPONSIBILITY_EVERY_5TH"` 供第二意見第 5 次輪迴與疑點覆寫判定）。
- **可重現 ZIP（`build_reproducible_pack`）**：POSIX 字典序、`0o644` 權限、預設固定時間戳 `(1980, 1, 1, 0, 0, 0)`（`--zip-entry-time taiwan` 可切換為台灣時間戳以相容 `files_ready_v6.py` 之 Downloads 檢查），產出 `EVIDENCE_MANIFEST.json` 與 `SHA256SUMS.txt`；對 `..`/反斜線/冒號/symlink/Windows 保留字 fail-closed 回 exit `2`。
- **`TD-153`（2）＋`A1`＋`TD-157 (6)/R2b`＋`TD-177a` 雙環境 Step D**：當 `--run-dual-dso-verify` 啟用時，透過 `_run_host_dso_verify`（先取得 `docker_verify.host_heavy_lock`，再帶 `--work-parent`）與 `_run_docker_dso_verify`（透過 `git bundle` 掛載 `/work_in/base.bundle` 精確保留 `base_oid`，並由 `/work_out/dso_out.json` Option A 雙掛載產出）各自執行 Base `scripts/dso_verify.py`，預設循序執行（`--parallel-dual` 為 opt-in），並由 `_check_dual_dso_parity` 驗證兩者皆 `VERIFIED`、`SURVIVED == 0`、`caught_timeout == 0`、`canonical_sha256`、`content_canonical_sha256` 與非空 `inputs` 全等。

### 4. `ablate`（`TD-157 (2)+(3)`）
- **CLI 與 Schema v1（`validate_ablation_spec`）**：接收 `--spec <ablate.json>`（`schema_version == 1`、`1 <= len(cases) <= 64`、`id` 符合 `^[A-Za-z0-9._-]+$` 且唯一、`file` 經 `_validate_pack_relpath` 驗證並禁止 `.git`、`old != ""`、`new != old`、`test` 為非空目標且禁 `-` 開頭旗標注入、選用 `env` 為 ASCII key dict，值為 `str` 設定／覆寫或 `null` 從清潔基底環境移除，且禁止 `TEMP`/`TMP`/`=`/`\x00`）。
- **對照組與單點隔離（`run_declarative_ablations`）**：於 `_clone_isolated` 複本按 canonical `env` 群組先跑對照組（任一失敗即停回 exit `1` `ABLATE_BASELINE_FAILED` 或 exit `3` `ABLATE_BASELINE_TIMEOUT`）；再逐點驗證 `count(old) == 1` 與 `.py` 語法（`ast.parse`，`SyntaxError` 回 exit `2` `ABLATE_SYNTAX_ERROR`），`try:` 寫入與執行、`finally:` 強制還原並比對 SHA-256。
- **閉鎖判定集合與 `--color=no`**：子程序 pytest 命令列尾端固定附加 `--color=no`（位於所有 pytest 參數之後），不剥除 ANSI 色碼直接檢查原始輸出 `FAILED <target>`；未逾時且無 `launch_error` 時，`rc == 0` 判 `SURVIVED`（exit `1` `ABLATE_SURVIVED`）、`rc == 1` 且目標測試 `FAILED` 判 `KILLED`，`timed_out` 判 `TIMEOUT`（exit `3` `ABLATE_CASE_TIMEOUT`），其餘（含 `rc == 1` 但非目標失敗、`rc` 2–5、負值、`> 5` 如 `os._exit(9)`、`launch_error`）一律判 `INVALID`（exit `1` `ABLATE_INVALID_KILL`）。與 `dso-pack`／`template-init` 同列入禁寫快取。

### 5. `ci-parse`（`B-5`＋`TD-180a` `R1`）
- 嚴格僅接收 GitHub Actions REST API 原始 JSON（`--run-json`、`--jobs-json`）與雙 job 原始日誌（`--verify-log`、`--gateway-log`），零引用 repo 外任何腳本。
- **`R1` `parse_ci_artifacts` 跳過列濾除與 UTC 時間戳剝除**：掃描原始日誌前先逐行剝除前綴 GitHub UTC 時間戳（`CI_TS_PREFIX_RE`），排除以 `SKIPPED ` 開頭之跳過明細列（避免跳過理由中含 `[Errno 1] 1 error ...` 等字樣觸發 `PYTEST_FAIL_LINE_RE` 誤判），同時使帶時間戳之 `FAILED <nodeid>`／`ERROR <nodeid>` 無論是否附帶摘要統計均確實由 `CI_LOG_HAS_FAILURE` 攔下。
- 從 `--repo`（或 `--ref`）動態讀取 `.nvmrc` 與 `.node-lts-version`，驗證 `status=completed`、`conclusion=success`、雙 Node 版本、`ALL 5 GATES PASSED` × 2、`gateway-windows` `passed >= 1`（兩次）及零 `FAILED`/`ERROR`，輸出 `ci_input.json`（完全相容 `scripts/audit_packet.py --ci`）與 `ci_extract.json`。

### 6. `template-init`（`TD-092`）
- 支援 `--template test-fix` 與 `--template state-only` 產生 `definition.json`、`plan.json`、`author_checklist.json`。
- `--out-dir` 經 `validate_external_dir`（`os.path.realpath(..., strict=False)`＋Windows `.casefold()`＋reparse point/junction 檢查）驗證嚴格位於 `--repo` 之外（違規回 exit `2`）。

### 7. `gate1`（`TD-157 R2b`：第①關整合入口，禁寫快取）
- **雙模式轉移契約（`_resolve_gate1_plan`／`_gate1_exec`）**：
  - `--mode linux-fast-screen`（快速預檢）：必帶 `--out-dir` 且禁止同時傳 `--out-zip`（否則 exit `2` `SCREEN_CANNOT_WRITE_DELIVERY_ZIP`、`M1`）或 `--require-delivery-ready`（exit `2` `SCREEN_CANNOT_BE_DELIVERY_READY`）；暫存包固定寫為 `<out_dir>/screen-<task_id>.zip`；僅跑 Docker Linux 矩陣與 Docker Step D（絕不呼叫 Host `_run_host_dso_verify`），通過時固定回 `exit 0` `SCREEN_PASS_NOT_DELIVERY_READY` 且 `delivery_ready=False`、`screen_zip=<path>`；失敗時保留 `<out_dir>/dso_linux_screen.json` 並附 `json_path`/`survived_ids` 回 exit `1` `CHECK_FAIL`。
  - `--mode full`（正式交付前閘門）：必帶 `--out-zip`，依序執行 `preflight-lint`（`fast_timeout=DEFAULT_PYTEST_TIMEOUT`） → 選用 `affected_fast`（`TD-195`：`--affected-timeout` 與 `draft_precheck` 統一採用 `affected_tests.DEFAULT_AFFECTED_TIMEOUT_SEC = 300.0`，較原 `600s` 統一收斂；`gate4_timings.json` 估時超過 `60%`［`180.0s`］時不啟動 pytest 並直接以 `reason_code=NOT_APPLICABLE_OVER_BUDGET` 續行而不顯示成 `PASS`；`AffectedSelectError`［`TIMINGS_FILE_INVALID`／`AFFECTED_SELECT_SYNTAX_ERROR`］轉 `FAIL` 止步；`_default_cleanup` 以 `onexc=_remove_readonly` 清唯讀檔且 `cleanup_error` 不掩蓋主結果） → 選用 `ablate` → Windows 上 `output-form`＋`min-env`（驗 `windows_analogue.status == "PASS"`）＋`docker-linux`（POSIX 上 `output-form`＋原生 `min-env --require-linux`）→ Linux 零跳過守衛 → `_dso_pack_exec` → **先 Docker DSO（fail-fast，失敗不跑 Host）** → 後 Host DSO → `_check_dual_dso_parity`，全過始回 `exit 0` `PASS`（`delivery_ready=True`）。
- **Linux 跳過守衛（`N2`＋`S3`＋`S6`）**：兩種模式皆預設禁止 Linux 輸出出現 `skipped > 0`（`LINUX_SKIPS_FORBIDDEN` exit `1`）；僅當顯式提供非空 `--allow-linux-skips-reason` 且未同時傳 `--forbid-linux-skips`（互斥回 exit `2` `CONFLICTING_LINUX_SKIP_FLAGS`；空白回 `INVALID_SKIP_ALLOW_REASON`）始放行，並於檢查信封 `details` 記錄 `allow_linux_skips_reason` 與 `skipped_count`。
- **快取禁忌**：`store_stage_cache` 禁存 `"gate1"`，且 `NO_CACHE_STATUSES` 禁存 `"SCREEN_PASS_NOT_DELIVERY_READY"`。

### 8. `postmain-verify`（`TD-031`：POST-MAIN 查證離線單一命令，禁寫快取）
- **八件輸入唯一真實來源跨層綁定**：強制接收 `--prod-prompt`、`--promote-prompt`、`--promote-reply`、`--remote-refs`、`--run-json`、`--jobs-json`、`--verify-log`、`--gateway-log`（經 `_require_safe_source_file` 禁 symlink/`0x400`），嚴禁聯網或引用 repo 外腳本，對 `--repo` 嚴格唯讀。
- **依序執行、遇第一個失敗即停（`exit_code` 由該失敗步決定）**：
  1. `_parse_and_bind_postmain_prompts`：使用 `batch_runner.promotion_task_for_branch(prod.branch)` 與 `base_oid`/`branch` 雙提示詞綁定。
  2. `_run_postmain_reply_check`＋`_extract_reply_postmain_ci`：不把 `rc==2`（區分 `POSTMAIN_REPLY_PENDING`／`POSTMAIN_REPLY_FAILED`）判 PASS，驗證 `OUTCOME=MAIN=<promoted_sha>` 與唯一 `CI_RUN phase=postmain` 行。
  3. 唯讀 `--repo` 檢查：非淺層、`base_oid`／`promoted_sha` 存在；啟用 `--require-repo-head` 時強制 `HEAD == promoted_sha` 且工作樹乾淨。
  4. `_verify_postmain_ci_bindings`：呼叫 `parse_ci_artifacts` 並驗證 `run_json`（`head_sha`、`head_branch=="main"`、`event=="push"`、`name=="Verify"` 且 `path==".github/workflows/verify.yml"`、`id`/`run_attempt`）、兩 job 必存在相等（`id`/`run_id`/`run_attempt`/`head_sha`/`head_branch`/`workflow_name`）與兩份原始日誌皆含完整 40 碼 SHA 三行 checkout 形式（`ref:`、`rev-parse --verify --quiet <sha40>^{object}`、`checkout --progress --force <sha40>`）。
  5. `_run_postmain_audit_packet`：於隔離暫存執行 `audit_packet.py --checks --ci-branch main --expect-main candidate`，動態比對 `len(facts) == len(audit_packet.FACT_IDS)` 且全數 `MATCH`（`all_match`）與 `R_MAIN`/`I_RUN` 明細。
  6. `_run_postmain_cap_count`：執行 `cap_count.py --from-git --ref <promoted_sha> --json`，驗 `d6.match is True`。
  7. 收尾產出與安全清理：`postmain_summary.json` 收錄 8 輸入檔 `sha256`/`bytes`、`next_warm_cmd`（`TD-172 T2c`：`['python', 'scripts/draft_precheck.py', '--warm-base-cache', '--source', str(repo_p), '--base-cache-dir', '<BASE_CACHE_DIR>', '--workdir', '<WARM_WORKDIR>', '--gate4-mode', 'grouped']`，無不存在之 `--uv-cache-dir` 旗標）與 `authority="MECHANICAL_POSTMAIN_CHECK_NOT_SOLE_VERDICT"`；通過時亦於回報 stdout 輸出 `POSTMAIN_NEXT_WARM_CMD=...` 並寫入信封與 `closeout_stage`；支援原子寫入 `--out-dir`、可重現 `--out-zip`（附 `EVIDENCE_MANIFEST.json`＋`SHA256SUMS.txt`）及需明確 `--temp-dir` 且以原子 `os.rename` 測忙之 `--cleanup-stale-temp`（僅清 `hhai-postmain-*`、預設 `3600s` 年齡與 `0x400`/symlink 拒刪）。

### 9. `d5-check`（`D5／TD-037`＋`C2`：DSO-PACK 離線唯讀抽驗與溯源驗算，禁寫快取）
- **嚴格唯讀隔離設計（`C2` 實測定案）**：Windows 上若以 `git clone --shared --no-checkout` 在暫存複本執行 `apply --index`/`write-tree`，Git 的 `freshen_loose_object()` 會對 `--repo/.git/objects` 內鬆散物件呼叫 `utime` 推進 `st_mtime_ns`；因此 `_default_d5_clone` 固定呼叫 `_clone_isolated(..., extra_args=("--no-checkout",))`（`git clone -q --no-local --no-checkout --template=`），實測前後 `--repo/.git` 逐檔 SHA-256、大小與 `st_mtime_ns` 零差異（`NOLOCAL_DIFF_COUNT=0`）。
- **五段 Fail-Closed 檢核**：(1) `safe_archive`（複用 `dso_verify.safe_extract_zip`＋額外阻擋 `.pyo` 回 `BYTECODE_IN_PACK`）；(2) `sha256sums`（複用 `dso_verify._check_pack_integrity`＋缺 manifest 回 `MANIFEST_MISSING`）；(3) `manifest_provenance`（`_verify_d5_manifest_and_provenance` 驗 `schema_version`、`files` 位元組、64-hex `tool_sha256`、`input_shas` 與 `output_sha256 == _canonical_sha256(files)`）；(4) `patch_authors_parity`（於 `--no-local` 隔離 clone 檢出 `base_oid`、套用 `author.patch`、`write-tree` 並逐位元組比對 `authors/` 與 `authors.json`）；(5) `d5_eligibility`（以 `VERIFIER_TOOLS | compute_verifier_tools(repo_p)` 重算並核對一致性，不符回 `ELIGIBILITY_MISMATCH`）。`store_stage_cache` 禁存 `"d5-check"`。

### 10. `ci-parity`（`TD-180a` `C1`/`C2`/`N1`/`N2`/`R2`：Docker-vs-CI 三條機械對齊判定）
- **輸入與 SHA／Tree 雙重綁定（`C1(a)`–`(c)`）**：強制接收 `--docker-result <verify_all_result.json>`、`--ci-verify-log <raw_log>` 與必填 `--ci-head-sha <40-hex>`（可選 `--allow-skip-delta <nodeid>=<n>`、`--expected-audited-tag-count <n>`）：
  1. 以 `parse_ci_verify_log_tracks` 解析原始 CI 日誌中唯一 checkout 行 `git checkout --progress --force <sha>`，去重後必須恰等於 `[ci_head_sha]`（否則 `PARITY_SHA_MISMATCH`）。
  2. 以 `git rev-parse <ci_head_sha>^{tree}` 取得預期 tree OID，並驗證 `docker_doc["tested_tree_oid"] == expected_tree_oid`（否則 `PARITY_TREE_MISMATCH`）。
  3. 先以 `_validate_verify_all_doc` 驗過 `docker_doc`（非空 `runs`、`rc == 0`、`attempt_count == 1`、`ALL 5 GATES PASSED` 與 `--expected-audited-tag-count`）。
- **逐 Node 軸（`v24.21.0`／`v26.13.0`）Fail-Closed 五項檢核**：雙方無 `failed`/`errors` 且 CI 具 `ALL 5 GATES PASSED`（`PARITY_GATES_FAILED`）；`CHECK 18` `audited-*` 標籤數相等（`PARITY_TAG_COUNT_MISMATCH`）；**規則 1**：`docker_passed + docker_skipped == ci_passed + ci_skipped`（`PARITY_TOTAL_MISMATCH`）；**規則 2**：雙方 `sum(skipped_entries.values()) == skipped`（`PARITY_SKIPPED_ENTRIES_INCOMPLETE`）且 `Counter(docker_skipped_entries) - Counter(ci_skipped_entries) == expected_skip_delta` 與反向差集為空（`PARITY_SKIP_SET_MISMATCH`；納入 `N1` tag 後 `DEFAULT_EXPECTED_SKIP_DELTA = {}` 完全零差集對齊，如 `test_uv_admission.py::test_admission_version_from_actual_uv_cli_is_recognized` 雙方皆跳過；如有預期差異須顯式傳入 `--allow-skip-delta`，隨 `pytest 9.1.1 --no-fold-skipped` 對測試檔行號位移免疫）；**規則 3**：`docker_webapp_passed >= 1` 且等於 `ci_webapp_passed`（`PARITY_WEBAPP_MISMATCH`）。
- **`TD-180` 連 3 批計數規範（`C1(d)`＋`R2`）**：不另開純累積次數批；自 `TD-180a` 晉級起，於往後每批正常晉級後在該批晉級後的 **`main` SHA** 上執行 `docker-verify-all`（grouped）與 `ci-parity`（作者化期間候選 tree 不計入）；任一 `PARITY_*` FAIL 一律計數歸零並依協定 §10.1 登錄 finding；連續 3 批 PASS 即完成階段 4 切換驗證。

---

## 二、統一 4 態退出碼與 JSON Schema v1

| 退出碼 | 名稱 | 說明 |
|---|---|---|
| `0` | `PASS` | 全部通過（含 `PASS_WITH_PARALLEL_INTERFERENCE`，及明確 `--allow-not-run-platform` 時之 `NOT_RUN_PLATFORM`） |
| `1` | `CHECK_FAIL` | Lint、`AST_GUARD_VIOLATION`、`MISSING_SPEC_REVIEW_GATE`、`TEST_ORDER_VIOLATION`、`NOT_RUN_PLATFORM`（預設）、測試失敗、Step D 不通過、`ci-parse` 失敗、`ABLATE_BASELINE_FAILED`／`ABLATE_SURVIVED`／`ABLATE_INVALID_KILL`／`DOCKER_OOM_KILLED`／`DOCKER_INNER_TIMEOUT`／`HOST_HEAVY_VERIFY_BUSY`／`HOST_EXECUTOR_BUSY`／`DOCKER_VERIFY_BUSY`／`DOCKER_CLOCK_SKEW`／`DOCKER_IMAGE_ID_MISMATCH`／`DOCKER_TARBALL_SHA_MISMATCH`／`DOCKER_OUTPUT_MISSING`／`DOCKER_VERIFY_ALL_FAILED`／`DOCKER_VERIFY_ALL_MARKER_MISSING`／`DOCKER_VERIFY_ALL_NO_AUDITED_TAGS`／`DOCKER_VERIFY_ALL_TAG_MISMATCH`／`PARITY_SHA_MISMATCH`／`PARITY_TREE_MISMATCH`／`PARITY_TRACK_MISMATCH`／`PARITY_GATES_FAILED`／`PARITY_TAG_COUNT_MISMATCH`／`PARITY_TOTAL_MISMATCH`／`PARITY_SKIPPED_ENTRIES_INCOMPLETE`／`PARITY_SKIP_SET_MISMATCH`／`PARITY_WEBAPP_MISMATCH`／`PARITY_CI_LOG_INVALID` |
| `2` | `INVALID_ARGS_OR_UNSAFE_INPUT` | 參數錯誤、逾時 `<= 0`、`TEST_MAP_CONFLICT`、`DOCKER_TIMEOUT_TOO_SMALL`、`DOCKER_UNSAFE_MOUNT`、`DOCKER_IMAGE_MANIFEST_INVALID`、`--temp-dir` 非 ASCII 或 `MAX_PATH > 240`、`--cache-dir`/`--out-dir` 落於受禁路徑、無效 Docker 參考、不安全 ZIP 項目、`ABLATE_*` 規格／語法／anchor 錯誤 |
| `3` | `INTERNAL_ERROR_OR_TIMEOUT` | 子行程啟動失敗（`launch_error`）、逾時（`timed_out`）、Docker daemon 不可用（`DOCKER_UNAVAILABLE`，輪詢 `<= 30s` 且絕不自動重啟）、`DOCKER_TIMEOUT`、`DOCKER_PROBE_FAILED`、`DOCKER_CONTAINER_VANISHED`、`ABLATE_BASELINE_TIMEOUT`／`ABLATE_CASE_TIMEOUT`／`ABLATE_RESTORE_FAILED` 或未預期內部錯誤 |

JSON 報告強制包含 15 項頂層欄位（無值填 `null`）：
`schema_version`、`tool` (`"aud_pipeline.py"`)、`tool_version` (`"1.0.0"`)、`tool_sha256`、`subcommand`、`base_oid`、`candidate_sha`、`platform`、`python_version`、`overall_status`、`exit_code`、`elapsed_sec`、`failures_count`、`cache`、`checks`。

---

## 三、`TD-150` 階段快取（Unified Cache Contract v1）、Windows 短路徑與 `B3` 運作守則

- 複用 `scripts/draft_precheck.py` 之信封格式：`schema_version=1`、`cache_kind="aud_pipeline:<subcommand>"`、`cache_key`、`source_payload_sha256`、`created_at_utc`、`payload`（`mkstemp`＋`fsync`＋`os.replace` 原子寫入）。
- **候選端強制綁定 `tested_tree_oid`（B-M3／B-M5）**：以 `git apply --index`（確保修改與新增檔案皆入 index）＋`git write-tree` 取得全樹 `tested_tree_oid` 並納入 `cache_key`，消除任何跨檔 import 假綠。
- **禁快取規則**：`--cache-dir` 預設關閉且不得位於 `--repo`／`--workdir`／`W2`／`PACK` 內；`dso-pack`、`d5-check`、`template-init`、`ablate`、`gate1`、`postmain-verify`、任一 `exit_code != 0`、`NOT_RUN_PLATFORM`、`PASS_WITH_PARALLEL_INTERFERENCE` 或 `SCREEN_PASS_NOT_DELIVERY_READY` 一律禁寫快取。
- **`S1` Docker 突變前置非 root 規範（`M-261207-1546-SO-1` 第三節／`TD-144`）**：於 Docker 執行 `diff_ast_mutate.py` 前置突變檢核時固定使用非 root 身分（`--user <uid>:<gid> -e PYTHONPYCACHEPREFIX=/tmp/pyc -e HOME=/home/tester`），因 root 可讀取 `chmod 000` 目錄會觸發 gateway 測試自 skip；設 `PYTHONPYCACHEPREFIX=/tmp/pyc` 亦可避免非 root 無法寫入系統 `.pyc` 目錄造成的 47% 慢化。正式交付證據仍嚴格以最終雙環境 Base `dso_verify.py` 為準。
- **Windows `--work-parent`／`--temp-dir` 長度提醒**：Windows `MAX_PATH=240` 三層巢狀路徑守衛要求呼叫端提供短純 ASCII `--work-parent`／`--temp-dir`（建議 `<= 35` 字元，例如 `C:\tmp\work`）；`scripts/tests/test_aud_pipeline.py` 之相關測試改以獨立於呼叫端 `TEMP`/`TMP` 之自建短 ASCII 根目錄執行，即使環境 `TEMP`/`TMP` 長達 150 字元仍可穩定通過。
- **`B3` 執行紀律**：長時驗證命令（如 `pytest`、雙環境 `dso_verify.py`）一律於審查官主對話直接透過背景任務＋完成通知執行，不使用 Swarm helper 輪詢，嚴守審查官與執行端資源隔離規範。

---

## 四、Option A Docker 硬體隔離沙盒（`TD-177a`／`scripts/docker_verify.py` 與 `scripts/verify-runner.Dockerfile`）

- **映像配方進版控（`scripts/verify-runner.Dockerfile`＋`scripts/verify-runner-image-manifest.json`，`D-TD177-BUILD-IMAGE=A`）**：因 Base `scripts/batch_runner.py` 之 `author_target`（含 `draft_precheck.py`）要求新增作者檔之父目錄已存在（且本批 `runner_update=false`），映像配方收斂於既有 `scripts/` 目錄：
  - `scripts/verify-runner.Dockerfile`：以摘要釘選之官方 `python:3.14-slim@sha256:...` 為基底；多階段建置由 builder 執行 `uv export --frozen --no-emit-project`、runtime 以 `pip install --no-deps --require-hashes` 安裝，執行階段映像不含 `uv`；雙版本 Node（`.nvmrc` `24.21.0` 與 `.node-lts-version` `26.13.0`）於建置期依 `C2(b)` 固定 SHA-256 校驗 `.tar.xz` 並記錄 `/etc/hhai-image-packages.txt`（`S2`），不依賴 `.asc`/`gpgv`。
  - `scripts/verify-runner-image-manifest.json`：鎖定 `base_image_ref`、實際建置之 `verify_runner.image_id`（`sha256:7c8df7a39136f37fd34263042baa2544fc863c93474815fbb6da28e9ea0599d9`）、Node 版本與 tarball SHA-256 及 repo `pyproject.toml`/`uv.lock`/`requirements.txt` SHA-256 錨點。
- **Option A 容器安全邊界（`scripts/docker_verify.py`）**：
  - 唯讀根（`--read-only`）、`--init`、`--network=none`、`--cap-drop=ALL`、`--security-opt=no-new-privileges`、`--memory=3g --memory-swap=3g`、`--pids-limit=512`，雙 `tmpfs`（`/tmp` 與 `/home/tester`）與雙 `--mount`（`/work_in:readonly` 與 `/work_out`）。
  - **POSIX 非 root UID/GID 對齊（`C1`）**：Windows 採 `1000:1000`；POSIX `uid==0` 採 `1000:1000`（`run_dir` `0o711`、`in/` `0o755`、`out/` `chown 1000:1000`＋`0o700`）；POSIX 非 root（`uid != 0`，含本機 `uid=1000` 與 GitHub `ubuntu-latest` `uid=1001`）改以 `--user <uid>:<gid>` 並將 `/home/tester` `tmpfs` 設為同 `uid/gid`，使 `out/` 維持 `0o700`（零 `0o777`／零 `0o1777`），確保主機端清理可刪除容器寫出檔案。
  - **雙層逾時不等式與失敗後探針（`C3`／#4–#9）**：強制 `inner_timeout + 30 + 10 <= host_timeout`；容器內以 `timeout -k 30 <inner>` 包裝，退出即寫 `/work_out/_probe_metrics.json`（必需欄位為整數 `memory_events.oom_kill`，`memory_peak_bytes`/`pids_peak` 允許 `null` 並附 `*_reason`）；主機 `docker inspect {{json .State}}` 檢查 `OOMKilled` 與 `No such object`，無論正常或 `DOCKER_TIMEOUT` 一律先 `docker rm -f <cname>` 再釋放共用主機非阻塞 OS 鎖 `host_heavy_lock`（`msvcrt.locking`/`fcntl.flock`，由 `_run_docker_dso_verify` 與 `_run_host_dso_verify` 共用）。
- **`TD-177a`／`TD-177b` 自動拆批與 `TD-177` 結案**：`TD-177a` 已完成映像配方建置、Option A 核心與遷移；`TD-177b` 接續完成 `C1` 先清掃（`sweep_stale_bench_containers`，僅限 `hhai.bench=1`）後判忙（`check_busy_bench_containers`）、`#3` 區間時鐘偏移（`<= 5.0s`）、`C4(a)` `HOST_EXECUTOR_BUSY`（`run_isolated_container` 與 `_run_host_dso_verify` 雙方攔截）、`NB #1`（僅 `_flock_op(fd, True)` 進 `try/except OSError`）、`OBS #1`（`run_dir` 自動清理）、`NB #2`（`dso-pack` 收錄並雜湊 `evidence/mutate_test_map.json`）與 `Slip #10`＋`R2` `env-matrix --mode docker-verify-all`（不設 `TMPDIR` 以對齊 `ubuntu-latest` 避免子 pytest `tempfile.gettempdir()` 誤取固定暫存路徑；因 `verify-runner.Dockerfile` 執行期映像不含 `uv`，Base `47a2877c` 實機固定比 CI Run `48138698117` 多 1 項 `scripts/tests/test_uv_admission.py:291` 跳過，即 `4100 passed, 29 skipped`＋`13 webapp passed`、`total=4129` 一致，並結構化記錄 `pytest_summary` 供 `TD-180` 比對）後正式結案 `TD-177`。


## 五、`TD-158` 獨立 RUN-REPORT 閘門（`scripts/run_report_gate.py check`；`TD-156` 單一權威指針）

- **單一權威指針**：`TD-156` 八項負例邊界固定檢核清單之權威全文位於 `docs/ops/q2-draft-precheck.md`；本節僅記錄 `TD-158` 之 `scripts/run_report_gate.py` 契約，不重複清單內容。
- **獨立模組與 D5 資格（`M-261211-2202-SO-1 R1`）**：`scripts/run_report_gate.py` 僅依賴標準庫，**不被** `aud_pipeline.VERIFIER_TOOL_ROOTS` 任何閉包 import 或以字串引用，故不在 `aud_pipeline.VERIFIER_TOOLS`（46 檔）內；`scripts/delivery_pack.py` 維持原樣（`render-reply`／`verify-reply` 不增 `--recv-time`）。本批驗收須實跑 `compute_verifier_tools` 結果不含本檔，並以 `evaluate_d5_eligibility` 實算 `eligible=True`；若日後有閉包引用本檔，須回到完整雙方 D-SO。
- **呼叫方式**：`python scripts/run_report_gate.py check --recv-time <ISO 含秒與時區> [--reply-time <ISO>] [--reply <回覆.md>] [--run-report <RUN-REPORT.md>]`；審查官於 repo 外之交付腳本，固定在 `scripts/delivery_pack.py render-reply` 之後另行呼叫本命令。結果 exit `0` 印 `RUN_REPORT_GATE PASS status=<OK|APPROACHING|OVERDUE_OK> elapsed_sec=<n>`；exit `1` 印 `RUN_REPORT_GATE FAIL <CODE>`；從不印出檔案內容。
- **時間門檻（秒，以收件時間為起點）**：`-1` 起算前即 `RECV_TIME_AFTER_REPLY`；`0`–`5399` 為 `OK`；`5400`–`7200`（含兩端）為 `APPROACHING` 並印 `RUN_REPORT_GATE WARN RUN_REPORT_APPROACHING elapsed_sec=<n> remaining_sec=<n>`；`7201` 以上須具合法 `RUN-REPORT`，否則 `RUN_REPORT_REQUIRED_OVER_2H`。`--reply` 存在而無 `--reply-time` 時，取回覆第 1 行 `產出時間：YYYY-MM-DD HH:MM:SS（台灣，UTC+8）`，兩者皆無則取當下台灣時鐘。
- **`RUN-REPORT` 檢核**：檔名須符合 `HHAI_<代號>_RUN-REPORT_RECV-YYMMDD-HHMM_YYMMDD-HHMM.md`，內容須為 UTF-8 LF、無 BOM、無隱藏 HTML 註解、首行有 `產出時間：`、圍欄外具四個 `## ` 核心段（步驟起訖時間／最耗時步驟與原因／未完成與預估／第二意見協助）且依序、各段非空；傳入 `--run-report` 時不論是否逾 2 小時皆先驗檔。符號連結與 Windows reparse point（本體或任一祖先）一律拒絕（`RUN_REPORT_UNREADABLE`）。
- **綁定本輪（`R2`）**：檔名 `RECV-YYMMDD-HHMM` 須等於收件時間換算台灣時間取至分鐘，且檔名末段產出時間不得早於收件分鐘，否則 `RUN_REPORT_NOT_THIS_ROUND`（前輪舊報告重傳必 FAIL）。
- **逾 2 小時聲明（`Q2`）**：逾時回覆之 `# 第一層：` 至 `# 第二層：` 之間（圍欄外）第一條 `- ` 項目須為 `本輪工作超過 2 小時（約 N 分鐘）` 且 `N >= 120`，與實際經過時間之差須 `<= 5` 分鐘（否則 `RUN_REPORT_NOTICE_DURATION_MISMATCH`），且回覆須含 `RUN-REPORT` 檔名（`RUN_REPORT_NOT_REFERENCED_IN_REPLY`）；缺聲明為 `RUN_REPORT_NOTICE_MISSING`。
